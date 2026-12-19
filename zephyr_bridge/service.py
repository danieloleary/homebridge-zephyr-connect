"""Single-hood command admission, reconciliation, and local socket server."""

import asyncio
from collections.abc import Callable
from pathlib import Path

from pyzephyrconnect.exceptions import ZephyrTransportError

from .models import MAX_DELAY_SECONDS, Outcome, Result, Snapshot, WriteOperation
from .protocol import MAX_REQUEST_BYTES, ReadRequest, decode_request
from .runtime import Refused, atomic_json, clear_pending, mark_pending, pending_exists
from .vendor import TERMINAL_ERRORS, HoodDevice, snapshot_for

POLL_SECONDS = 60
POLL_TIMEOUT_SECONDS = 20
WRITE_TIMEOUT_SECONDS = 10
READBACK_ATTEMPTS = 3
READBACK_INTERVAL_SECONDS = 1.0
UNCERTAIN = "Command outcome uncertain. Read current state before making another request."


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
    def __init__(self, hood: HoodDevice, runtime: Path, *, allow_control: bool = False) -> None:
        self.hood = hood
        self.runtime = runtime
        self.allow_control = allow_control
        self.lock = asyncio.Lock()
        self.wake = asyncio.Event()
        self.stop = asyncio.Event()
        self.latest: Snapshot | None = None
        self.error: str | None = None
        self.pending = pending_exists(runtime)
        self.needs_mqtt_start = self.pending
        self.connections: set[asyncio.Task[None]] = set()

    @property
    def needs_read(self) -> bool:
        return self.pending or pending_exists(self.runtime)

    def result(
        self,
        outcome: Outcome,
        *,
        error: str | None = None,
        written: bool | None = False,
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
        )

    def on_push(self, _state: object) -> None:
        # Push callbacks may include optimistic writes. Use them only to wake a REST read.
        if not self.lock.locked():
            self.wake.set()

    def record_error(self, error: Exception) -> None:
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
        return snapshot

    async def read(self, *, requester_connected: Callable[[], bool] = lambda: True) -> Result:
        if self.lock.locked():
            return self.result(
                "refused", error="The worker is busy. Request a fresh read again when it is ready."
            )
        async with self.lock:
            if self.stop.is_set():
                return self.result("refused", error="The worker is stopping.")
            try:
                current = await self.poll_locked()
                if current.fresh_and_online() and self.needs_read and requester_connected():
                    self.finish_pending()
                    if self.needs_mqtt_start:
                        await self.start_mqtt_if_needed()
                        if self.hood.connected:
                            await self.poll_locked()
            except Exception as error:
                self.record_error(error)
                return self.result("refused")
            return self.result("read")

    def finish_pending(self) -> None:
        clear_pending(self.runtime)
        self.pending = False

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
        requester_connected: Callable[[], bool] = lambda: True,
    ) -> Result:
        if not self.allow_control:
            return self.result(
                "refused", error="Control is disabled. Start the worker with --allow-control."
            )
        if type(value) is not int or value < 0 or operation not in ("fan", "light", "delay"):
            return self.result("refused", error="Use a supported nonnegative integer setting.")
        # A slow read or command must never turn into a queue of eventual hardware writes.
        if self.lock.locked():
            return self.result(
                "refused", error="The worker is busy. Read state before another request."
            )
        async with self.lock:
            if self.stop.is_set():
                return self.result("refused", error="The worker is stopping.")
            if self.needs_read:
                return self.result(
                    "refused", error="An earlier command needs an explicit fresh read first."
                )
            try:
                current = await self.poll_locked()
                self.validate_setting(current, operation, value)
                if matches(current, operation, value):
                    return self.result("unchanged")
                if not self.hood.connected:
                    raise Refused("The hood's MQTT control channel is unavailable.")
                if self.stop.is_set() or not requester_connected():
                    raise Refused("The command requester disconnected or the worker is stopping.")
                # Persist the barrier before invoking the vendor. Polling never clears it.
                self.pending = True
                mark_pending(self.runtime)
            except Refused as error:
                return self.result("refused", error=str(error))
            except Exception as error:
                self.record_error(error)
                return self.result("refused")

            setter = {
                "fan": self.hood.async_set_fan,
                "light": self.hood.async_set_light,
                "delay": self.hood.async_set_delay_timer,
            }[operation]
            try:
                try:
                    async with asyncio.timeout(WRITE_TIMEOUT_SECONDS):
                        await setter(value)
                except Exception as error:
                    self.record_error(error)
                    await self.retire_control_channel()
                    return self.result("uncertain", error=UNCERTAIN, written=None)

                for _ in range(READBACK_ATTEMPTS):
                    await asyncio.sleep(READBACK_INTERVAL_SECONDS)
                    try:
                        current = await self.poll_locked()
                        if matches(current, operation, value):
                            self.finish_pending()
                            return self.result("confirmed", written=True)
                    except Exception as error:
                        self.record_error(error)
                        break
                await self.retire_control_channel()
                return self.result("uncertain", error=UNCERTAIN, written=True)
            except asyncio.CancelledError:
                # A canceled caller leaves its durable barrier and retires the current MQTT session.
                await self.retire_control_channel()
                raise

    async def retire_control_channel(self) -> None:
        # The pinned library discards its paho client and pending writes in async_stop.
        # Keeping that client after uncertainty could allow an automatic reconnect to deliver a queue.
        self.needs_mqtt_start = True
        try:
            await self.hood.async_stop()
        except Exception:
            self.error = "Unable to retire the uncertain MQTT session. Stop and restart the worker."
            self.stop.set()

    async def start_mqtt_if_needed(self) -> None:
        if self.needs_mqtt_start and not self.needs_read and not self.stop.is_set():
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
                if isinstance(command, ReadRequest):
                    if command.op == "status":
                        result = self.result("status")
                    else:
                        result = await self.read(
                            requester_connected=lambda: (
                                not reader.at_eof() and not writer.is_closing()
                            )
                        )
                else:
                    result = await self.set(
                        command.op,
                        command.value,
                        requester_connected=lambda: not reader.at_eof() and not writer.is_closing(),
                    )
            except Refused as error:
                result = self.result("refused", error=str(error))
            except (TimeoutError, ValueError):
                result = self.result(
                    "refused",
                    error=f"Invalid or oversized request (limit {MAX_REQUEST_BYTES} bytes).",
                )
            writer.write(result.model_dump_json().encode() + b"\n")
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
            _, pending = await asyncio.wait(self.connections, timeout=100)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
