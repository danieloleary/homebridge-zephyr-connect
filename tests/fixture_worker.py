"""Disposable Python worker for the cross-process Homebridge test."""

import asyncio
import json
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
    hood = FixtureHood()
    service = HoodService(hood, runtime, allow_control=True)
    await service.read()
    if "slow" in sys.argv:
        original = hood.async_poll

        async def slow_poll():
            await asyncio.sleep(9.5)
            return await original()

        hood.async_poll = slow_poll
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
        (runtime / "fixture-writes.json").write_text(json.dumps(hood.writes))


if __name__ == "__main__":
    asyncio.run(run(Path(sys.argv[1])))
