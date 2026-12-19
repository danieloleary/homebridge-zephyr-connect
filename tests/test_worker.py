import asyncio
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from pyzephyrconnect import HoodState as VendorState
from pyzephyrconnect.exceptions import ZephyrAuthError

from zephyr_bridge.runtime import (
    Refused,
    Session,
    atomic_json,
    pending_exists,
    read_pending,
    read_session,
    runtime_lock,
)
from zephyr_bridge.service import HoodService
from zephyr_bridge.vendor import RefreshOnlyAuth, binding_for, select_hood, snapshot_for


def test_binding_is_unique_and_pinned(hood):
    assert select_hood([hood], "test-600") is hood
    binding = binding_for(hood)
    assert select_hood([hood], previous=binding) is hood
    with pytest.raises(Refused):
        select_hood([hood, hood])
    with pytest.raises(Refused):
        select_hood([hood], mac="02:00:00:00:00:02")
    hood.capabilities = replace(hood.capabilities, mac="02:00:00:00:00:02")
    with pytest.raises(Refused):
        select_hood([hood], previous=binding)


def test_state_uses_raw_values_and_omits_identity(hood):
    snapshot = snapshot_for(hood, VendorState.from_reported(hood.raw))
    assert snapshot.state.fan_speed == 2
    assert snapshot.state.grease_life_pct == 82.2
    assert snapshot.state.charcoal_life_pct == 100
    assert snapshot.fresh_and_online()
    serialized = snapshot.model_dump_json()
    assert hood.thing_name not in serialized
    assert hood.capabilities.mac not in serialized
    assert '"serial"' not in serialized
    hood.raw.pop("usegreasefiltertime")
    hood.raw.update({"fan": True, "light": 9, "isOnline": "not-a-flag"})
    snapshot = snapshot_for(hood, VendorState.from_reported(hood.raw))
    assert snapshot.state.grease_life_pct is None
    assert snapshot.state.fan_speed is None
    assert snapshot.state.light_level is None
    assert not snapshot.fresh_and_online()
    hood.raw["usegreasefiltertime"] = 100000
    assert snapshot_for(hood, VendorState.from_reported(hood.raw)).state.grease_life_pct == 0


def test_refresh_only_auth_never_uses_an_empty_password():
    auth = object.__new__(RefreshOnlyAuth)
    with pytest.raises(ZephyrAuthError):
        auth._srp_login()


def test_private_runtime_and_lock(runtime, hood):
    with runtime_lock(runtime):
        with pytest.raises(Refused):
            with runtime_lock(runtime):
                pytest.fail("Unexpected second owner")
        saved = Session(binding=binding_for(hood), tokens={})
        session = runtime / "session.json"
        atomic_json(session, saved.model_dump(mode="json"))
        assert session.stat().st_mode & 0o777 == 0o600
        assert read_session(runtime) == saved
        session.chmod(0o644)
        with pytest.raises(Refused):
            read_session(runtime)
        session.chmod(0o600)
        session.rename(runtime / "other.json")
        session.symlink_to(runtime / "other.json")
        with pytest.raises(Refused):
            read_session(runtime)


def test_worker_without_session_exits_without_socket_or_directory(tmp_path):
    root = tmp_path / "unconfigured"
    result = subprocess.run(
        [sys.executable, "-m", "zephyr_bridge", "--runtime-dir", str(root), "serve"],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 1
    assert "Homebridge plugin settings" in result.stderr
    assert not root.exists()


async def test_readonly_and_invalid_or_unknown_state_refuse_without_write(hood, runtime, service):
    readonly = HoodService(hood, runtime)
    assert (await readonly.set("fan", 3)).outcome == "refused"
    for op, value in (("fan", 7), ("light", -1), ("fan", True), ("delay", 601), ("delay", 31)):
        assert (await service.set(op, value)).outcome == "refused"
    for online in (0, None):
        hood.raw["isOnline"] = online
        assert (await service.set("fan", 3)).outcome == "refused"
    hood.raw["isOnline"] = 1
    hood.connected = False
    assert (await service.set("fan", 3)).outcome == "refused"
    hood.connected = True
    hood.raw.pop("fan")
    assert (await service.set("fan", 3)).outcome == "refused"
    hood.raw.pop("delaytimer")
    assert (await service.set("delay", 300)).outcome == "refused"
    assert hood.writes == []


async def test_confirmed_write_and_already_set_delay_are_single_dispatch(hood, service, runtime):
    for op, value in (("fan", 3), ("light", 2), ("delay", 300)):
        polls_before = hood.polls
        result = await service.set(op, value)
        assert result.outcome == "confirmed" and result.written and result.confirmed
        assert hood.polls >= polls_before + 2
        pending = read_pending(runtime)
        assert pending and pending.confirmed
        assert (
            await service.recover(pending.id, receipt=True, requester_connected=lambda: True)
        ).ok
        assert not pending_exists(runtime)
        unchanged = await service.set(op, value)
        assert unchanged.outcome == "unchanged" and not unchanged.written
    assert (await service.set("delay", 0)).confirmed
    pending = read_pending(runtime)
    assert (await service.recover(pending.id, receipt=True, requester_connected=lambda: True)).ok
    assert hood.writes == [("fan", 3), ("light", 2), ("delay", 300), ("delay", 0)]


@pytest.mark.parametrize("failure", ["mismatch", "setter_error", "readback_error"])
async def test_uncertainty_survives_poll_and_restart_until_fresh_explicit_read(
    hood, service, runtime, failure
):
    hood.apply = failure != "mismatch"
    hood.write_error = failure == "setter_error"
    hood.fail_readback = failure == "readback_error"
    result = await service.set("delay", 300)
    assert result.outcome == "uncertain" and result.needs_read and not result.confirmed
    assert result.written is (None if hood.write_error else True)
    assert pending_exists(runtime)
    assert hood.writes == [("delay", 300)]
    assert hood.stops == 1 and not hood.connected
    hood.fail_readback = False
    hood.write_error = False
    await service.poll_locked()
    assert service.result("status").needs_read
    await service.start_mqtt_if_needed()
    assert hood.starts == 0
    restarted = HoodService(hood, runtime, allow_control=True)
    assert (await restarted.set("fan", 5)).outcome == "refused"
    hood.raw["isOnline"] = 0
    await restarted.read()
    assert restarted.needs_read
    hood.raw["isOnline"] = 1
    fresh = await restarted.read()
    assert fresh.available and fresh.needs_read
    pending = read_pending(runtime)
    fresh = await restarted.recover(pending.id, receipt=False, requester_connected=lambda: True)
    assert fresh.available and not fresh.needs_read
    assert hood.starts == 1 and hood.connected
    assert hood.writes == [("delay", 300)]
    hood.apply = True
    assert (await restarted.set("fan", 5)).confirmed


async def test_canceled_and_concurrent_commands_are_not_replayed(hood, service, runtime):
    hood.setter_entered = asyncio.Event()
    hood.release_setter = asyncio.Event()
    first = asyncio.create_task(service.set("fan", 4))
    await hood.setter_entered.wait()
    assert (await service.set("light", 2)).outcome == "refused"
    assert (await service.read()).outcome == "refused"
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert pending_exists(runtime)
    assert hood.writes == [("fan", 4)]
    assert hood.stops == 1 and not hood.connected
    assert (await service.set("fan", 4)).outcome == "refused"


async def test_disconnected_request_is_not_dispatched(hood, service):
    reply = await service.set("fan", 4, requester_connected=lambda: False)
    assert reply.outcome == "refused"
    assert not hood.writes


async def test_stale_observation_and_private_state_file(hood, service, runtime):
    await service.read()
    assert (runtime / "state.json").stat().st_mode & 0o777 == 0o600
    assert service.latest is not None
    service.latest.observed_at = datetime.now(UTC) - timedelta(seconds=151)
    assert not service.result("status").available
    service.latest.observed_at = datetime.now(UTC) + timedelta(seconds=60)
    assert not service.result("status").available


async def test_recovery_requires_exact_pending_generation_and_affected_field(
    hood, service, runtime
):
    hood.apply = False
    assert (await service.set("fan", 4)).outcome == "uncertain"
    first = read_pending(runtime)
    hood.raw.pop("fan")
    assert not (await service.recover(first.id, receipt=False, requester_connected=lambda: True)).ok
    assert pending_exists(runtime)
    hood.raw["fan"] = 2
    assert (await service.recover(first.id, receipt=False, requester_connected=lambda: True)).ok
    await service.set("light", 3)
    second = read_pending(runtime)
    assert second.id != first.id
    assert not (await service.recover(first.id, receipt=False, requester_connected=lambda: True)).ok
    assert read_pending(runtime) == second


async def test_slow_pre_read_never_dispatches_after_deadline(hood, service, monkeypatch):
    from zephyr_bridge import service as service_module

    original = hood.async_poll

    async def slow():
        await asyncio.sleep(0.08)
        return await original()

    monkeypatch.setattr(hood, "async_poll", slow)
    monkeypatch.setattr(service_module, "COMMAND_SECONDS", 0.04)
    monkeypatch.setattr(service_module, "MIN_DISPATCH_SECONDS", 0.01)
    assert (await service.set("fan", 4)).outcome == "refused"
    assert hood.writes == []
    assert not service.needs_read


async def test_confirmed_but_unreceived_reply_preserves_durable_barrier(hood, service, runtime):
    result = await service.set("fan", 4)
    assert result.confirmed and result.needs_read
    pending = read_pending(runtime)
    restarted = HoodService(hood, runtime, allow_control=True)
    assert (await restarted.read()).needs_read
    assert (await restarted.set("light", 2)).outcome == "refused"
    assert (await restarted.recover(pending.id, receipt=True, requester_connected=lambda: True)).ok
    assert not pending_exists(runtime)
    assert hood.writes == [("fan", 4)]
