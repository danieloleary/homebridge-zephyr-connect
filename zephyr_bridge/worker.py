"""Own the account session and the private socket for one bound hood."""

import asyncio
import os
import signal
import stat
from contextlib import nullcontext
from pathlib import Path

import aiohttp
from pyzephyrconnect import ZephyrClient, ZephyrTokens
from pyzephyrconnect.exceptions import ZephyrDataError

from .private_files import setup_active
from .protocol import MAX_REQUEST_BYTES
from .runtime import (
    Refused,
    Session,
    account_revision,
    atomic_json,
    binding_owner,
    check_private,
    journal_for,
    read_session,
    runtime_lock,
    write_health,
)
from .service import HoodService
from .vendor import RefreshOnlyAuth, connection_error, select_hood


async def serve(runtime: Path, *, allow_control: bool, shutdown: asyncio.Event) -> None:
    saved = read_session(runtime)
    owner = (
        binding_owner(saved.binding, runtime)
        if allow_control
        else nullcontext(journal_for(saved.binding))
    )
    with owner as journal:
        await serve_bound(runtime, saved, journal, allow_control=allow_control, shutdown=shutdown)


async def serve_bound(
    runtime: Path, saved: Session, journal: Path, *, allow_control: bool, shutdown: asyncio.Event
) -> None:
    try:
        tokens = ZephyrTokens.from_dict(saved.tokens)
    except (ValueError, TypeError, KeyError, ZephyrDataError):
        raise Refused(
            "The saved account session is invalid. Reconnect in settings.", "session_invalid"
        ) from None
    path = runtime / "hood.sock"
    if path.exists() or path.is_symlink():
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise Refused("Unexpected file at the worker socket path.")
        check_private(path, kind="socket")
        path.unlink()
    if len(os.fsencode(path)) >= 104:
        raise Refused("Use a shorter runtime directory for the Unix socket.")

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:

        def persist(fresh: ZephyrTokens) -> None:
            saved.tokens = fresh.as_dict()
            atomic_json(runtime / "session.json", saved.model_dump(mode="json"))

        client = ZephyrClient(RefreshOnlyAuth(tokens, session, persist))
        try:

            async def initialize() -> HoodService:
                hood = select_hood(await client.async_setup(), previous=saved.binding)
                service = HoodService(hood, runtime, allow_control=allow_control, journal=journal)
                service.stop = shutdown
                service.needs_mqtt_start = allow_control
                async with service.lock:
                    await service.start_mqtt_if_needed()
                    await service.poll_locked()
                return service

            # Setup and shutdown may arrive even during cloud discovery. Keep
            # the owner lease until this startup task is canceled and drained.
            startup = asyncio.create_task(initialize())
            stopping = asyncio.create_task(shutdown.wait())
            try:
                done, _ = await asyncio.wait(
                    (startup, stopping), return_when=asyncio.FIRST_COMPLETED
                )
                if stopping in done:
                    return
                service = startup.result()
            finally:
                for task in (startup, stopping):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(startup, stopping, return_exceptions=True)
            hood = service.hood
            remove_listener = hood.add_listener(service.on_push)
            server: asyncio.Server | None = None
            reconcile: asyncio.Task[None] | None = None
            try:
                server = await asyncio.start_unix_server(
                    service.handle, path, limit=MAX_REQUEST_BYTES
                )
                os.chmod(path, 0o600)
                reconcile = asyncio.create_task(service.reconcile())
                write_health(runtime, "ready")
                print("Zephyr worker is ready.", flush=True)
                await service.stop.wait()
                if service.error:
                    raise Refused(service.error, service.error_code or "network")
            finally:
                service.stop.set()
                if server is not None:
                    server.close()
                if reconcile is not None:
                    reconcile.cancel()
                    await asyncio.gather(reconcile, return_exceptions=True)
                await service.drain_connections()
                if server is not None:
                    await server.wait_closed()
                    path.unlink(missing_ok=True)
                remove_listener()
        finally:
            await client.async_stop()


async def watch_setup(runtime: Path, shutdown: asyncio.Event, parent: int) -> None:
    while not shutdown.is_set():
        try:
            if os.getppid() == parent and not setup_active(runtime):
                await asyncio.sleep(0.3)
                continue
        except Exception:
            pass
        shutdown.set()
        return


async def run(
    runtime: Path,
    *,
    allow_control: bool,
    managed_parent: int | None = None,
    managed_control_revision: str | None = None,
) -> None:
    shutdown = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, shutdown.set)
    watcher: asyncio.Task[None] | None = None
    try:
        with runtime_lock(runtime):
            if managed_parent is not None:
                if setup_active(runtime) or os.getppid() != managed_parent:
                    return
                watcher = asyncio.create_task(watch_setup(runtime, shutdown, managed_parent))
                allow_control = bool(
                    allow_control
                    and managed_control_revision
                    and account_revision(runtime) == managed_control_revision
                )
            write_health(runtime, "starting")
            try:
                await serve(runtime, allow_control=allow_control, shutdown=shutdown)
            except Exception as error:
                write_health(runtime, connection_error(error))
                raise
            else:
                write_health(runtime, "stopped")
    finally:
        if watcher is not None:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)
