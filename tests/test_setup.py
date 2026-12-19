"""Settings account lifecycle against synthetic vendor responses and the pinned client."""

import asyncio
import json
import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from botocore.exceptions import ClientError
from pyzephyrconnect import ZephyrTokens
from pyzephyrconnect.auth import Credentials
from pyzephyrconnect.exceptions import ZephyrAuthError, ZephyrTransportError

from zephyr_bridge import setup, vendor
from zephyr_bridge.private_files import Refused, runtime_lock, setup_active
from zephyr_bridge.runtime import (
    binding_owner,
    mark_pending,
    pending_exists,
    read_pending,
    read_session,
)
from zephyr_bridge.service import HoodService
from zephyr_bridge.vendor import RefreshOnlyAuth, connection_error

EMAIL = "test-user@example.invalid"
PASSWORD = "fixture-only-private-value"
TOKENS = ZephyrTokens("fixture-user", "fixture-id-token", "fixture-refresh", "fixture-identity", 0)


class FixtureClient:
    def __init__(self, hoods, updater, error=None):
        self.hoods = hoods
        self.updater = updater
        self.error = error
        self.closed = False

    async def async_setup(self):
        if self.error:
            raise self.error
        self.updater(TOKENS)
        return self.hoods

    async def async_stop(self):
        self.closed = True


def install_client(monkeypatch, hoods, error=None):
    clients = []

    def create(email, password, _session, *, token_updater, client_id_suffix):
        assert email == EMAIL and password == PASSWORD
        client = FixtureClient(hoods, token_updater, error)
        clients.append(client)
        return client

    monkeypatch.setattr(vendor.ZephyrClient, "from_credentials", create)
    return clients


async def test_ui_confirmation_is_required_and_session_is_private(
    hood, runtime, monkeypatch, capsys
):
    other = type(hood)()
    other.thing_name = "fixture-other-hood"
    other.capabilities = replace(other.capabilities, mac="02:00:00:00:00:02")
    clients = install_client(monkeypatch, [hood, other])
    messages = iter([{"email": EMAIL, "password": PASSWORD}, {"id": 1, "confirm": True}])

    def read_message():
        value = next(messages)
        if "id" in value:
            assert not (runtime / "session.json").exists()
        return value

    monkeypatch.setattr(setup, "read_message", read_message)
    await setup.authorize_ui(runtime)
    output = capsys.readouterr()
    events = [json.loads(line) for line in output.out.splitlines()]
    assert events == [
        {
            "event": "choices",
            "choices": [
                {"id": 0, "model": "TEST-600", "mac_suffix": "00:00:01"},
                {"id": 1, "model": "TEST-600", "mac_suffix": "00:00:02"},
            ],
        },
        {"event": "authorized"},
    ]
    assert output.err == ""
    assert all(
        value not in output.out
        for value in [
            EMAIL,
            PASSWORD,
            TOKENS.refresh_token,
            other.thing_name,
            other.capabilities.mac,
        ]
    )
    saved = read_session(runtime)
    assert saved.binding.thing_name == other.thing_name
    assert saved.tokens == TOKENS.as_dict()
    path = runtime / "session.json"
    assert path.stat().st_mode & 0o777 == 0o600
    assert runtime.stat().st_mode & 0o777 == 0o700
    assert PASSWORD not in path.read_text()
    assert clients[0].closed
    # Closing/reopening settings reuses the same session until explicit sign-out.
    assert read_session(runtime) == saved
    with runtime_lock(runtime, name="setup.lock"), runtime_lock(runtime):
        setup.sign_out(runtime)
        assert not path.exists()
    assert not (runtime / "health.json").exists()


async def test_cancel_and_wrong_device_do_not_replace_existing_session(hood, runtime, monkeypatch):
    install_client(monkeypatch, [hood])

    async def accept(bindings):
        return bindings[0]

    await vendor.authorize(runtime, EMAIL, PASSWORD, accept)
    before = (runtime / "session.json").read_bytes()
    messages = iter([{"email": EMAIL, "password": PASSWORD}, {"id": 0, "confirm": False}])
    monkeypatch.setattr(setup, "read_message", lambda: next(messages))
    with pytest.raises(Refused) as canceled:
        await setup.authorize_ui(runtime)
    assert canceled.value.code == "cancelled"
    assert (runtime / "session.json").read_bytes() == before
    hood.capabilities = replace(hood.capabilities, mac="02:00:00:00:00:09")
    with pytest.raises(Refused) as changed:
        await vendor.authorize(runtime, EMAIL, PASSWORD, accept)
    assert changed.value.code == "identity_changed"
    assert (runtime / "session.json").read_bytes() == before


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (ZephyrAuthError("credentials rejected: UserNotFoundException"), "account_not_found"),
        (ZephyrAuthError("credentials rejected: NotAuthorizedException"), "wrong_credentials"),
        (
            ZephyrAuthError("credentials rejected: PasswordResetRequiredException"),
            "account_action_required",
        ),
        (ZephyrTransportError("fixture-only-private-value"), "network"),
        (ZephyrAuthError("fixture-only-private-value"), "wrong_credentials"),
        (None, "no_hood"),
    ],
)
def test_ui_error_events_are_fixed_and_never_save_or_log_credentials(
    runtime, monkeypatch, capsys, caplog, error, code
):
    install_client(monkeypatch, [], error)
    monkeypatch.setattr(setup, "read_message", lambda: {"email": EMAIL, "password": PASSWORD})
    monkeypatch.setattr("sys.argv", ["setup", "--runtime", str(runtime), "authorize"])
    try:
        assert setup.main() == 1
    finally:
        logging.disable(logging.NOTSET)
    output = capsys.readouterr()
    assert json.loads(output.out) == {"event": "error", "code": code}
    assert not (runtime / "session.json").exists()
    assert all(
        x not in output.out + output.err + caplog.text
        for x in [EMAIL, PASSWORD, TOKENS.refresh_token]
    )


async def test_actual_refresh_classifier_and_token_renewal():
    auth = RefreshOnlyAuth(TOKENS, None, Mock())
    with (
        patch.object(
            auth,
            "_refresh",
            side_effect=ClientError({"Error": {"Code": "NotAuthorizedException"}}, "fixture"),
        ),
        patch.object(auth, "_exchange") as exchange,
    ):
        with pytest.raises(ZephyrAuthError) as terminal:
            await auth.async_get_tokens()
        assert connection_error(terminal.value) == "authorization_expired"
        exchange.assert_not_called()
    with (
        patch.object(auth, "_refresh", side_effect=TimeoutError()),
        patch.object(auth, "_srp_login") as login,
    ):
        with pytest.raises(ZephyrTransportError):
            await auth.async_get_tokens()
        login.assert_not_called()
    updater = Mock()
    auth = RefreshOnlyAuth(TOKENS, None, updater)
    creds = Credentials("fixture", "fixture", "fixture", datetime.now(UTC) + timedelta(hours=1))
    with (
        patch.object(
            auth, "_refresh", return_value=SimpleNamespace(id_token="renewed", refresh_token=None)
        ) as refresh,
        patch.object(auth, "_exchange", return_value=("fixture", creds)),
    ):
        first, second = await asyncio.gather(auth.async_get_tokens(), auth.async_get_tokens())
        assert first is second and not first.expired
        refresh.assert_called_once()
        updater.assert_called_once_with(first)


def test_setup_lease_and_one_binding_owner_preserve_journal(hood, runtime, tmp_path):
    binding = vendor.binding_for(hood)
    root = tmp_path / "owners"
    other = tmp_path / "other"
    other.mkdir(mode=0o700)
    with runtime_lock(runtime, name="setup.lock"):
        assert setup_active(runtime)
    assert not setup_active(runtime)
    with binding_owner(binding, runtime, root=root) as journal:
        mark_pending(journal, "fan", 3, "a" * 32)
        with pytest.raises(Refused) as competing:
            with binding_owner(binding, other, root=root):
                pytest.fail("competing control owner")
        assert competing.value.code == "binding_busy"
    with binding_owner(binding, other, root=root) as journal:
        assert pending_exists(journal)
        assert read_pending(journal).id == "a" * 32
        service = HoodService(hood, other, allow_control=True, journal=journal)
        assert service.needs_read


async def test_managed_worker_releases_owner_before_signout_and_rejects_stale_control_grant(
    hood, runtime, monkeypatch
):
    import os

    from zephyr_bridge import worker
    from zephyr_bridge.runtime import account_revision

    install_client(monkeypatch, [hood])

    async def choose(bindings):
        return bindings[0]

    await vendor.authorize(runtime, EMAIL, PASSWORD, choose)
    revision = account_revision(runtime)
    started = asyncio.Event()
    controls = []

    async def serve_fixture(_runtime, *, allow_control, shutdown):
        controls.append(allow_control)
        started.set()
        await shutdown.wait()
        # Simulate a refresh that finished as the settings lease requested stop.
        assert (runtime / "session.json").exists()

    monkeypatch.setattr(worker, "serve", serve_fixture)
    running = asyncio.create_task(
        worker.run(
            runtime,
            allow_control=True,
            managed_parent=os.getppid(),
            managed_control_revision="0" * 32,
        )
    )
    await asyncio.wait_for(started.wait(), 2)

    def disconnect():
        with runtime_lock(runtime, name="setup.lock"), runtime_lock(runtime, wait=5):
            setup.sign_out(runtime)

    await asyncio.wait_for(asyncio.to_thread(disconnect), 5)
    await running
    assert controls == [False]
    assert revision is not None and account_revision(runtime) is None
    assert not (runtime / "session.json").exists()
