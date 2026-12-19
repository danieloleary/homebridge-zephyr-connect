"""Narrow, pinned pyzephyrconnect adapter. Only the worker uses the cloud."""

import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Never, Protocol, override
from uuid import uuid4

import aiohttp
from pydantic import ValidationError
from pyzephyrconnect import HoodCapabilities, ZephyrClient, ZephyrTokens
from pyzephyrconnect import HoodState as VendorState
from pyzephyrconnect.auth import CredentialsAuth
from pyzephyrconnect.exceptions import (
    ZephyrAuthError,
    ZephyrCertificateError,
    ZephyrError,
    ZephyrPolicyError,
    ZephyrTransportError,
)

from .models import Capabilities, HoodState, Snapshot
from .runtime import Binding, Refused, Session, atomic_json, read_session

CLIENT_SUFFIX = "-homebridge-zephyr"
TERMINAL_ERRORS = (ZephyrAuthError, ZephyrPolicyError, ZephyrCertificateError)
MAC_PATTERN = re.compile(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}")


class HoodDevice(Protocol):
    @property
    def thing_name(self) -> str: ...

    @property
    def capabilities(self) -> HoodCapabilities: ...

    @property
    def connected(self) -> bool: ...

    async def async_poll(self) -> VendorState: ...
    async def async_set_fan(self, speed: int) -> None: ...
    async def async_set_light(self, level: int) -> None: ...
    async def async_set_delay_timer(self, value: int) -> None: ...
    async def async_start(self) -> None: ...
    async def async_stop(self) -> None: ...
    def add_listener(self, listener: Callable[[object], None]) -> Callable[[], None]: ...


class RefreshOnlyAuth(CredentialsAuth):
    """Resume a renewable session. Password login requires interactive authorization."""

    def __init__(
        self,
        tokens: ZephyrTokens,
        session: aiohttp.ClientSession,
        updater: Callable[[ZephyrTokens], None],
    ) -> None:
        super().__init__(
            tokens.username,
            "",
            session,
            tokens=tokens,
            token_updater=updater,
            client_id_suffix=CLIENT_SUFFIX,
        )

    @staticmethod
    @override
    def _classify(err: Exception) -> ZephyrError:
        # The pinned client's _acquire classifies a terminal refresh refusal again.
        if isinstance(err, ZephyrAuthError):
            return err
        return CredentialsAuth._classify(err)

    @override
    def _srp_login(self) -> Never:
        # This protected boundary is verified against pyzephyrconnect 0.3.0.
        raise ZephyrAuthError("Local account reauthorization is required.")


def mac_address(value: str) -> str | None:
    if not isinstance(value, str):
        return None
    mac = value.strip().lower().replace("-", ":")
    if re.fullmatch(r"[0-9a-f]{12}", mac):
        mac = ":".join(mac[index : index + 2] for index in range(0, 12, 2))
    return mac if MAC_PATTERN.fullmatch(mac) else None


def binding_for(hood: HoodDevice) -> Binding:
    mac = mac_address(hood.capabilities.mac)
    if not mac or not hood.thing_name:
        raise Refused("The account did not return a complete hood identity.")
    try:
        return Binding(thing_name=hood.thing_name, model=hood.capabilities.model, mac=mac)
    except ValidationError:
        raise Refused("The account did not return a valid hood model.") from None


def select_hood[T: HoodDevice](
    hoods: Sequence[T],
    model: str | None = None,
    mac: str | None = None,
    previous: Binding | None = None,
) -> T:
    matches = [
        hood
        for hood in hoods
        if (model is None or hood.capabilities.model.casefold() == model.casefold())
        and (mac is None or mac_address(hood.capabilities.mac) == mac)
        and (previous is None or hood.thing_name == previous.thing_name)
    ]
    if len(matches) != 1:
        raise Refused(
            "The saved hood is missing from the account."
            if previous
            else "No unique hood matched the account.",
            "identity_changed" if previous else "no_hood",
        )
    binding = binding_for(matches[0])
    if previous is not None and binding != previous:
        raise Refused(
            "The hood identity differs from the saved account binding.", "identity_changed"
        )
    return matches[0]


def connection_error(error: Exception, *, signing_in: bool = False) -> str:
    if isinstance(error, Refused):
        return error.code
    if isinstance(error, ZephyrAuthError):
        if not signing_in:
            return "authorization_expired"
        # Compare the pinned client's fixed classification; never forward an
        # upstream message. Cognito can mask an unknown account as bad credentials.
        if str(error) == "credentials rejected: UserNotFoundException":
            return "account_not_found"
        if str(error) in {
            "credentials rejected: UserNotConfirmedException",
            "credentials rejected: PasswordResetRequiredException",
            "credentials rejected: ForceChangePasswordException",
            "credentials rejected: SoftwareTokenMFAChallengeException",
            "credentials rejected: SMSMFAChallengeException",
            "credentials rejected: MFAChallengeException",
        }:
            return "account_action_required"
        return "wrong_credentials"
    if isinstance(error, ZephyrPolicyError):
        return "permission_denied"
    if isinstance(error, ZephyrCertificateError):
        return "certificate"
    if isinstance(
        error, (ZephyrTransportError, aiohttp.ClientError, TimeoutError, ConnectionError)
    ):
        return "network"
    if isinstance(error, OSError):
        return "storage_error"
    return "service_error"


async def authorize(
    runtime: Path,
    email: str,
    password: str,
    choose: Callable[[Sequence[Binding]], Awaitable[Binding]],
) -> None:
    """Discover and confirm before replacing any stored session."""
    path = runtime / "session.json"
    previous = read_session(runtime).binding if path.exists() or path.is_symlink() else None
    tokens: list[ZephyrTokens] = []
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        client = ZephyrClient.from_credentials(
            email, password, session, token_updater=tokens.append, client_id_suffix=CLIENT_SUFFIX
        )
        try:
            hoods = await client.async_setup()
            candidates: list[Binding] = []
            for hood in hoods:
                try:
                    binding = binding_for(hood)
                except Refused:
                    continue
                if (previous is None or binding == previous) and binding not in candidates:
                    candidates.append(binding)
            if not candidates:
                raise Refused(
                    "No matching hood was found in the Connect account.",
                    "identity_changed" if previous else "no_hood",
                )
            if len(candidates) > 20:
                raise Refused("Too many hoods to confirm safely.", "too_many_hoods")
            binding = await choose(candidates)
            if binding not in candidates:
                raise Refused("Hood confirmation is invalid.", "invalid_request")
            if not tokens or not tokens[-1].refresh_token:
                raise Refused("Zephyr did not return a renewable session.", "session_invalid")
            saved = Session(binding=binding, tokens=tokens[-1].as_dict())
        finally:
            await client.async_stop()
        atomic_json(runtime / "authorization.json", {"revision": uuid4().hex})
        atomic_json(path, saved.model_dump(mode="json"))


def nonnegative(value: Any, maximum: int | None = None) -> int | None:
    if type(value) is int:
        number = value
    elif isinstance(value, str) and value.isascii() and value.isdecimal():
        try:
            number = int(value)
        except ValueError:
            return None
    else:
        return None
    if number < 0 or (maximum is not None and number > maximum):
        return None
    return number


def positive(value: Any) -> int | None:
    number = nonnegative(value)
    return number if number else None


def binary(value: Any) -> bool | None:
    if type(value) is bool:
        return value
    number = nonnegative(value, 1)
    return bool(number) if number is not None else None


def filter_state(
    raw: Mapping[str, Any], key: str, hours: int | None
) -> tuple[int | None, float | None]:
    # Library counters default to zero when absent. Only the actual wire value is evidence.
    used = nonnegative(raw.get(key))
    if used is None or hours is None:
        return used, None
    capacity = 60 * hours
    return used, 0.0 if used >= capacity else round(100 * (1 - used / capacity), 1)


def snapshot_for(hood: HoodDevice, reported: VendorState) -> Snapshot:
    cap = hood.capabilities
    raw = reported.raw
    capabilities = Capabilities(
        max_fan_speed=positive(cap.max_fan_speed),
        max_light_level=positive(cap.max_light_level),
        max_grease_filter_hours=positive(cap.max_grease_filter_hours),
        max_charcoal_filter_hours=positive(cap.max_charcoal_filter_hours),
    )
    grease_used, grease_life = filter_state(
        raw, "usegreasefiltertime", capabilities.max_grease_filter_hours
    )
    charcoal_used, charcoal_life = filter_state(
        raw, "usecharcoalfiltertime", capabilities.max_charcoal_filter_hours
    )
    return Snapshot(
        model=cap.model,
        observed_at=datetime.now(UTC),
        cloud_online=binary(raw.get("isOnline")),
        mqtt_connected=hood.connected,
        capabilities=capabilities,
        state=HoodState(
            power_on=binary(raw.get("power")),
            fan_speed=nonnegative(raw.get("fan"), capabilities.max_fan_speed),
            light_level=nonnegative(raw.get("light"), capabilities.max_light_level),
            delay_remaining_s=nonnegative(raw.get("delaytimer")),
            delay_set_s=nonnegative(raw.get("setdelaytimer")),
            grease_used_min=grease_used,
            grease_life_pct=grease_life,
            charcoal_used_min=charcoal_used,
            charcoal_life_pct=charcoal_life,
            recirculating=binary(raw.get("setrecirculating")),
        ),
    )
