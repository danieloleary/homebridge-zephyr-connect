"""Single-hood command admission, reconciliation, and local socket server."""

import asyncio
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from pyzephyrconnect.exceptions import ZephyrTransportError

from .models import MAX_DELAY_SECONDS, Outcome, PendingCommand, Result, Snapshot, WriteOperation
from .protocol import MAX_REQUEST_BYTES, ReadRequest, RecoveryRequest, decode_request
from .runtime import (
    Refused,
    atomic_json,
    clear_pending,
    confirm_pending,
    mark_pending,
    pending_exists,
    read_pending,
)
from .vendor import TERMINAL_ERRORS, HoodDevice, connection_error, snapshot_for

POLL_SECONDS = 60
POLL_TIMEOUT_SECONDS = 20
COMMAND_SECONDS = 7
MIN_DISPATCH_SECONDS = 2
READBACK_ATTEMPTS = 3
READBACK_INTERVAL_SECONDS = 1.0
UNCERTAIN = "Command outcome uncertain. Review the hood in plugin settings before another request."


def matches(snapshot: Snapshot, operation: WriteOperation, value: int) -> bool:
    if not snapshot.fresh_and_online():
        return False
    if operation == "fan":
        return snapshot.state.fan_speed == value
    if operation == "light":
        return snapshot.state.light_level == value
    remaining = snapshot.state.delay_remaining_s
    return (
        snapshot.state.delay_set_s == value
        and remaining is not None
        and (remaining == 0 if value == 0 else 0 < remaining <= value)
    )


class HoodService:
    def __init__(
        self,
        hood: HoodDevice,
        runtime: Path,
        *,
        allow_control: bool = False,
        journal: Path | None = None,
    ) -> None:
        self.hood = hood
        self.runtime = runtime
        self.journal = journal or runtime
        self.allow_control = allow_control
        self.lock = asyncio.Lock()
        self.wake = asyncio.Event()
        self.stop = asyncio.Event()
        self.latest: Snapshot | None = None
        self.error: str | None = None
        self.error_code: str | None = None
        self.needs_mqtt_start = self.needs_read
        self.connections: set[asyncio.Task[None]] = set()

    @property
    def needs_read(self) -> bool:
        return pending_exists(self.journal)

    def result(
        self,
        outcome: Outcome,
        *,
        error: str | None = None,
        written: bool | None = False,
        include_pending: bool = False,
    ) -> Result:
        available = bool(
            self.latest
            and self.latest.fresh_and_online()
            and self.error is None
            and not self.stop.is_set()
        )
        return Result(
            ok=outcome not in ("refused", "uncertain"),
            outcome=outcome,
            available=available,
            control_enabled=self.allow_control,
            needs_read=self.needs_read,
            written=written,
            confirmed=outcome in ("confirmed", "unchanged"),
            snapshot=(
                self.latest.model_copy(update={"mqtt_connected": self.hood.connected})
                if self.latest is not None
                else None
            ),
            error=error if error is not None else self.error,
            pending=read_pending(self.journal) if include_pending else None,
        )

    def on_push(self, _state: object) -> None:
        # Push callbacks may include optimistic writes. Use them only to wake a REST read.
        if not self.lock.locked():
            self.wake.set()

    def record_error(self, error: Exception) -> None:
        self.error_code = connection_error(error)
        if isinstance(error, TERMINAL_ERRORS):
            self.error = "Cloud authentication, policy, or certificate check failed."
            self.stop.set()
        else:
            self.error = "Cloud state or local state storage is unavailable."

    async def poll_locked(self) -> Snapshot:
        try:
            async with asyncio.timeout(POLL_TIMEOUT_SECONDS):
                reported = await self.hood.async_poll()
            snapshot = snapshot_for(self.hood, reported)
            atomic_json(self.runtime / "state.json", snapshot.model_dump(mode="json"))
        except Exception as error:
            self.record_error(error)
            raise
        self.latest = snapshot
        self.error = None
        self.error_code = None
        return snapshot

    async def read(self) -> Result:
        if self.lock.locked():
            return self.result("refused", error="The worker is busy. Try again shortly.")
        async with self.lock:
            if self.stop.is_set():
                return self.result("refused", error="The worker is stopping.")
            try:
                await self.poll_locked()
            except Exception as error:
                self.record_error(error)
                return self.result("refused")
            return self.result("read")

    def affected_field_present(self, current: Snapshot, pending: PendingCommand) -> bool:
        state, capabilities = current.state, current.capabilities
        fan = state.fan_speed is not None
        light = state.light_level is not None
        delay = state.delay_set_s is not None and state.delay_remaining_s is not None
        if pending.operation == "fan":
            return fan
        if pending.operation == "light":
            return light
        if pending.operation == "delay":
            return delay
        # A legacy marker lacks its operation. Require all possible fields.
        return (
            (fan or capabilities.max_fan_speed is None)
            and (light or capabilities.max_light_level is None)
            and delay
        )

    async def recover(
        self, command_id: str, *, receipt: bool, requester_connected: Callable[[], bool]
    ) -> Result:
        if not self.allow_control or self.lock.locked() or self.stop.is_set():
            return self.result("refused", error="Control recovery is unavailable or busy.")
        async with self.lock:
            pending = read_pending(self.journal)
            if pending is None or pending.id != command_id:
                return self.result("refused", error="The pending command changed. Review it again.")
            if receipt:
                if not pending.confirmed or not requester_connected():
                    return self.result(
                        "refused", error="The earlier command has no confirmed receipt."
                    )
            else:
                try:
                    current = await self.poll_locked()
                    if (
                        not current.fresh_and_online()
                        or not self.affected_field_present(current, pending)
                        or not requester_connected()
                        or self.stop.is_set()
                    ):
                        return self.result(
                            "refused",
                            error="A fresh reading of the affected hood setting is required.",
                        )
                except Exception:
                    return self.result("refused")
            clear_pending(self.journal)
            if not receipt and self.needs_mqtt_start:
                await self.start_mqtt_if_needed()
            return self.result("read")

    def validate_setting(self, current: Snapshot, operation: WriteOperation, value: int) -> None:
        if not current.fresh_and_online():
            raise Refused("The hood must report fresh, online state before a command.")
        if operation == "fan":
            bound, actual = current.capabilities.max_fan_speed, current.state.fan_speed
        elif operation == "light":
            bound, actual = current.capabilities.max_light_level, current.state.light_level
        else:
            bound, actual = MAX_DELAY_SECONDS, current.state.delay_set_s
            if value % 60 or current.state.delay_remaining_s is None:
                raise Refused("Use a whole-minute delay from zero to ten with a reported timer.")
        if bound is None or actual is None or not 0 <= value <= bound:
            raise Refused("The requested setting is unavailable or outside the reported range.")

    async def set(
        self,
        operation: WriteOperation,
        value: int,
        *,
        command_id: str | None = None,
        requester_connected: Callable[[], bool] = lambda: True,
    ) -> Result:
        if not self.allow_control:
            return self.result("refused", error="Manual controls are disabled in Zephyr settings.")
        if type(value) is not int or value < 0 or operation not in ("fan", "light", "delay"):
            return self.result("refused", error="Use a supported nonnegative integer setting.")
        if self.lock.locked():
            return self.result(
                "refused", error="The worker is busy. Read state before another request."
            )
        async with self.lock:
            if self.stop.is_set():
                return self.result("refused", error="The worker is stopping.")
            if self.needs_read:
                return self.result(
                    "refused", error="An earlier command needs explicit recovery first."
                )
            loop = asyncio.get_running_loop()
            deadline = loop.time() + COMMAND_SECONDS
            invoked = False
            written: bool | None = None
            try:
                async with asyncio.timeout_at(deadline):
                    current = await self.poll_locked()
                    self.validate_setting(current, operation, value)
                    if matches(current, operation, value):
                        return self.result("unchanged")
                    if not self.hood.connected:
                        raise Refused("The hood's MQTT control channel is unavailable.")
                    if (
                        self.stop.is_set()
                        or not requester_connected()
                        or deadline - loop.time() < MIN_DISPATCH_SECONDS
                    ):
                        raise Refused(
                            "The command requester disconnected or the deadline is too close."
                        )
                    pending = mark_pending(
                        self.journal, operation, value, command_id or uuid4().hex
                    )
                    # Syncing the private marker may itself consume the remaining time.
                    await asyncio.sleep(0)
                    if (
                        self.stop.is_set()
                        or not requester_connected()
                        or deadline - loop.time() < MIN_DISPATCH_SECONDS
                    ):
                        clear_pending(self.journal)
                        raise Refused("The command deadline expired before dispatch.")
                    setter = {
                        "fan": self.hood.async_set_fan,
                        "light": self.hood.async_set_light,
                        "delay": self.hood.async_set_delay_timer,
                    }[operation]
                    invoked = True
                    await setter(value)
                    written = True
                    for _ in range(READBACK_ATTEMPTS):
                        await asyncio.sleep(READBACK_INTERVAL_SECONDS)
                        current = await self.poll_locked()
                        if matches(current, operation, value):
                            # Even a successful write stays interlocked until the
                            # requesting client receives the matching outcome.
                            confirm_pending(self.journal, pending)
                            return self.result("confirmed", written=True)
            except asyncio.CancelledError:
                if invoked:
                    await self.retire_control_channel()
                raise
            except Exception as error:
                if not invoked:
                    if isinstance(error, Refused):
                        return self.result("refused", error=str(error))
                    self.record_error(error)
                    return self.result("refused")
                self.record_error(error)
            await self.retire_control_channel()
            return self.result("uncertain", error=UNCERTAIN, written=written)

    async def retire_control_channel(self) -> None:
        # The pinned library discards its paho client and pending writes in async_stop.
        # Keeping that client after uncertainty could allow an automatic reconnect to deliver a queue.
        self.needs_mqtt_start = True
        try:
            async with asyncio.timeout(0.8):
                await self.hood.async_stop()
        except Exception:
            self.error = "Unable to retire the uncertain MQTT session. Stop and restart the worker."
            self.stop.set()

    async def start_mqtt_if_needed(self) -> None:
        if (
            self.allow_control
            and self.needs_mqtt_start
            and not self.needs_read
            and not self.stop.is_set()
        ):
            try:
                await self.hood.async_start()
                self.needs_mqtt_start = False
            except ZephyrTransportError:
                pass  # HTTPS state is independently useful.

    async def reconcile(self) -> None:
        while not self.stop.is_set():
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=POLL_SECONDS)
                await asyncio.sleep(3)
            except TimeoutError:
                pass
            self.wake.clear()
            async with self.lock:
                if self.stop.is_set():
                    return
                try:
                    await self.start_mqtt_if_needed()
                    await self.poll_locked()
                except Exception as error:
                    self.record_error(error)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self.connections.add(task)
        try:
            try:
                async with asyncio.timeout(3):
                    command = decode_request(await reader.readline())

                def connected() -> bool:
                    return not reader.at_eof() and not writer.is_closing()

                if isinstance(command, ReadRequest):
                    if command.op in ("status", "recovery_status"):
                        result = self.result(
                            "status", include_pending=command.op == "recovery_status"
                        )
                    else:
                        result = await self.read()
                elif isinstance(command, RecoveryRequest):
                    result = await self.recover(
                        command.command_id,
                        receipt=command.op == "receipt",
                        requester_connected=connected,
                    )
                else:
                    result = await self.set(
                        command.op,
                        command.value,
                        command_id=command.command_id,
                        requester_connected=connected,
                    )
            except Refused as error:
                result = self.result("refused", error=str(error))
            except (TimeoutError, ValueError):
                result = self.result(
                    "refused",
                    error=f"Invalid or oversized request (limit {MAX_REQUEST_BYTES} bytes).",
                )
            # The original status/read reply shape is preserved for older clients.
            exclude = {"pending"} if result.pending is None else set()
            writer.write(result.model_dump_json(exclude=exclude).encode() + b"\n")
            async with asyncio.timeout(3):
                await writer.drain()
        except (OSError, TimeoutError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            finally:
                self.connections.discard(task)

    async def drain_connections(self) -> None:
        if self.connections:
            _, pending = await asyncio.wait(self.connections, timeout=8)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
