"""Disposable Python worker for the cross-process Homebridge test."""

import asyncio
import os
import signal
import sys
from pathlib import Path

from conftest import FixtureHood

from zephyr_bridge import service as service_module
from zephyr_bridge.protocol import MAX_REQUEST_BYTES
from zephyr_bridge.service import HoodService


async def run(runtime: Path) -> None:
    service_module.READBACK_INTERVAL_SECONDS = 0
    service = HoodService(FixtureHood(), runtime, allow_control=True)
    await service.read()
    path = runtime / "hood.sock"
    server = await asyncio.start_unix_server(service.handle, path, limit=MAX_REQUEST_BYTES)
    os.chmod(path, 0o600)
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, service.stop.set)
    print("FIXTURE_READY", flush=True)
    try:
        await service.stop.wait()
    finally:
        server.close()
        await server.wait_closed()
        await service.drain_connections()


if __name__ == "__main__":
    asyncio.run(run(Path(sys.argv[1])))
