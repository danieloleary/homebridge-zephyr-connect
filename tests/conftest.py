"""Synthetic hoods and runtimes. Tests never authorize an account."""

import asyncio
import os
import tempfile
from pathlib import Path

import pytest
import pytest_asyncio
from pyzephyrconnect import HoodCapabilities
from pyzephyrconnect import HoodState as VendorState
from pyzephyrconnect.exceptions import ZephyrTransportError

from zephyr_bridge import service as service_module
from zephyr_bridge.protocol import MAX_REQUEST_BYTES
from zephyr_bridge.service import HoodService


class FixtureHood:
    def __init__(self) -> None:
        self.thing_name = "synthetic-hood"
        self.connected = True
        self.capabilities = HoodCapabilities.from_discover(
            {
                "thingName": self.thing_name,
                "modelName": "TEST-600",
                "MAC": "02:00:00:00:00:01",
                "maxFanSpeed": 6,
                "maxLightLevel": 3,
                "maxGreasefilterTimer": 60,
                "maxCharcoalfilterTimer": 200,
            }
        )
        self.raw = {
            "power": 1,
            "fan": 2,
            "light": 1,
            "isOnline": 1,
            "delaytimer": 0,
            "setdelaytimer": 0,
            "usegreasefiltertime": 642,
            "usecharcoalfiltertime": 0,
            "setrecirculating": 0,
        }
        self.writes: list[tuple[str, int]] = []
        self.polls = 0
        self.stops = 0
        self.starts = 0
        self.apply = True
        self.write_error = False
        self.fail_readback = False
        self.setter_entered: asyncio.Event | None = None
        self.release_setter: asyncio.Event | None = None

    async def async_poll(self) -> VendorState:
        self.polls += 1
        if self.fail_readback and self.writes:
            raise ZephyrTransportError("synthetic failure")
        return VendorState.from_reported(self.raw)

    async def _write(self, op: str, value: int) -> None:
        self.writes.append((op, value))
        if self.setter_entered and self.release_setter:
            self.setter_entered.set()
            await self.release_setter.wait()
        if self.apply:
            if op == "delay":
                self.raw.update({"setdelaytimer": value, "delaytimer": value})
            else:
                self.raw[op] = value
        if self.write_error:
            raise ZephyrTransportError("synthetic failure after attempted write")

    async def async_set_fan(self, speed: int) -> None:
        await self._write("fan", speed)

    async def async_set_light(self, level: int) -> None:
        await self._write("light", level)

    async def async_set_delay_timer(self, value: int) -> None:
        await self._write("delay", value)

    async def async_start(self) -> None:
        self.starts += 1
        self.connected = True

    async def async_stop(self) -> None:
        self.stops += 1
        self.connected = False


@pytest.fixture
def hood() -> FixtureHood:
    return FixtureHood()


@pytest.fixture
def runtime():
    # macOS Unix socket paths are limited to 103 bytes.
    with tempfile.TemporaryDirectory(prefix="zephyr-test-", dir="/tmp") as directory:
        yield Path(directory)


@pytest.fixture
def service(hood: FixtureHood, runtime: Path, monkeypatch: pytest.MonkeyPatch) -> HoodService:
    monkeypatch.setattr(service_module, "READBACK_INTERVAL_SECONDS", 0)
    return HoodService(hood, runtime, allow_control=True)


@pytest_asyncio.fixture
async def socket_service(service: HoodService, runtime: Path):
    socket = runtime / "hood.sock"
    server = await asyncio.start_unix_server(service.handle, socket, limit=MAX_REQUEST_BYTES)
    os.chmod(socket, 0o600)
    try:
        yield service
    finally:
        server.close()
        await server.wait_closed()
        await service.drain_connections()
