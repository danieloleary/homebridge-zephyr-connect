"""Own the account session and the private socket for one bound hood."""

import asyncio
import os
import signal
import stat
from pathlib import Path

import aiohttp
from pyzephyrconnect import ZephyrClient, ZephyrTokens

from .protocol import MAX_REQUEST_BYTES
from .runtime import Refused, atomic_json, read_session
from .service import HoodService
from .vendor import RefreshOnlyAuth, select_hood


async def serve(runtime: Path, *, allow_control: bool) -> None:
    saved = read_session(runtime)
    try:
        tokens = ZephyrTokens.from_dict(saved.tokens)
    except (ValueError, TypeError, KeyError):
        raise Refused("The saved account session is invalid. Reauthorize locally.") from None
    path = runtime / "hood.sock"
    if path.exists() or path.is_symlink():
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise Refused("Unexpected file at the worker socket path.")
        path.unlink()
    if len(os.fsencode(path)) >= 104:
        raise Refused("Use a shorter runtime directory for the Unix socket.")

    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:

        def persist(fresh: ZephyrTokens) -> None:
            saved.tokens = fresh.as_dict()
            atomic_json(runtime / "session.json", saved.model_dump(mode="json"))

        client = ZephyrClient(RefreshOnlyAuth(tokens, session, persist))
        try:
            hood = select_hood(await client.async_setup(), previous=saved.binding)
            service = HoodService(hood, runtime, allow_control=allow_control)
            service.needs_mqtt_start = True
            async with service.lock:
                await service.start_mqtt_if_needed()
                # Startup polling must preserve an uncertain-write barrier.
                await service.poll_locked()
            remove_listener = hood.add_listener(service.on_push)
            server: asyncio.Server | None = None
            reconcile: asyncio.Task[None] | None = None
            loop = asyncio.get_running_loop()
            try:
                server = await asyncio.start_unix_server(
                    service.handle, path, limit=MAX_REQUEST_BYTES
                )
                os.chmod(path, 0o600)
                for sig in (signal.SIGINT, signal.SIGTERM):
                    loop.add_signal_handler(sig, service.stop.set)
                reconcile = asyncio.create_task(service.reconcile())
                print(f"Zephyr worker listening on {path}", flush=True)
                await service.stop.wait()
                if service.error:
                    raise Refused(service.error)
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
                for sig in (signal.SIGINT, signal.SIGTERM):
                    loop.remove_signal_handler(sig)
        finally:
            await client.async_stop()
