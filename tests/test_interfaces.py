import asyncio
import json
import os
import sys

import pytest
from aiohttp.test_utils import TestClient, TestServer
from mcp import Client, StdioServerParameters

from zephyr_bridge.dashboard import create_app
from zephyr_bridge.protocol import request


async def raw_request(runtime, payload):
    reader, writer = await asyncio.open_unix_connection(runtime / "hood.sock")
    try:
        writer.write(payload)
        await writer.drain()
        return json.loads(await reader.readline())
    finally:
        writer.close()
        await writer.wait_closed()


async def test_socket_contract_and_confirmation_gate(socket_service, runtime, hood):
    assert (await request(runtime, "read")).available
    status = await request(runtime, "status")
    assert status.ok and status.snapshot.state.fan_speed == 2
    for payload in (
        b'{"op":"fan","value":3}\n',
        b'{"op":"fan","value":3,"confirm":false}\n',
        b'{"op":"fan","value":3,"confirm":1}\n',
        b'{"op":"light","value":true,"confirm":true}\n',
        b'{"op":"reset","value":1,"confirm":true}\n',
        b'{"op":"fan","op":"light","value":2,"confirm":true}\n',
        b"[]\n",
        b"{}\n",
        b'{"op":"read","extra":"a"}\n',
        b"x" * 5000 + b"\n",
    ):
        assert (await raw_request(runtime, payload))["outcome"] == "refused"
    assert not hood.writes
    assert (await request(runtime, "fan", 3)).confirmed
    assert hood.writes == [("fan", 3)]


async def test_socket_lost_reply_is_uncertain_and_never_retried(runtime):
    calls = []

    async def disconnect(reader, writer):
        calls.append(await reader.readline())
        writer.close()
        await writer.wait_closed()

    path = runtime / "hood.sock"
    server = await asyncio.start_unix_server(disconnect, path)
    os.chmod(path, 0o600)
    try:
        response = await request(runtime, "delay", 300)
        assert response.outcome == "uncertain"
        assert response.written is None
        assert len(calls) == 1
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_real_stdio_mcp_tools_use_private_fixture(socket_service, runtime, hood, mode):
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "zephyr_bridge.mcp_server", "--runtime-dir", str(runtime)],
    )
    async with Client(parameters, mode=mode, read_timeout_seconds=15) as client:
        capabilities = await client.list_tools()
        assert {tool.name for tool in capabilities.tools} == {
            "get_hood_status",
            "read_hood",
            "get_command_recovery",
            "acknowledge_hood_command",
            "set_fan_speed",
            "set_light_level",
            "set_delay_off",
        }
        read = await client.call_tool("read_hood", {})
        assert read.structured_content["available"] is True
        for arguments in (
            {"level": 3, "confirm": False},
            {"level": 3},
            {"level": True, "confirm": True},
        ):
            response = await client.call_tool("set_fan_speed", arguments)
            assert response.is_error or response.structured_content["ok"] is False
        assert not hood.writes
        response = await client.call_tool("set_fan_speed", {"level": 3, "confirm": True})
        assert response.structured_content["confirmed"] is True
        hood.apply = False
        response = await client.call_tool("set_delay_off", {"minutes": 5, "confirm": True})
        assert response.structured_content["outcome"] == "uncertain"
        blocked = await client.call_tool("set_delay_off", {"minutes": 5, "confirm": True})
        assert blocked.structured_content["outcome"] == "refused"
        assert hood.writes == [("fan", 3), ("delay", 300)]


async def test_dashboard_demo_is_local_read_only(runtime):
    app = create_app(runtime, port=8765, demo=True)
    async with TestClient(TestServer(app)) as client:
        host = {"Host": "127.0.0.1:8765"}
        response = await client.get("/api/status", headers=host)
        assert response.status == 200
        body = await response.json()
        assert body["demo"] and body["result"]["available"]
        assert body["result"]["snapshot"]["model"] == "Demo hood"
        assert response.headers["Cache-Control"] == "no-store"
        assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
        assert response.headers.get("Access-Control-Allow-Origin") is None
        assert (await client.get("/api/status", headers={"Host": "example.test"})).status == 403
        assert (await client.post("/api/status", headers=host)).status == 405
        assert (await client.get("/session.json", headers=host)).status == 404
        assert (await client.get("/", headers=host)).status == 200
