"""Narrow, pinned pyzephyrconnect adapter. Only the worker uses the cloud."""

import asyncio
import getpass
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Never, Protocol, override

import aiohttp
from pydantic import ValidationError
from pyzephyrconnect import HoodCapabilities, ZephyrClient, ZephyrTokens
from pyzephyrconnect import HoodState as VendorState
from pyzephyrconnect.auth import CredentialsAuth
from pyzephyrconnect.exceptions import ZephyrAuthError, ZephyrCertificateError, ZephyrPolicyError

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

    @override
    def _srp_login(self) -> Never:
        # This protected boundary is verified against pyzephyrconnect 0.3.0.
        raise ZephyrAuthError("Local account reauthorization is required.")


def mac_address(value: str) -> str | None:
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
        raise Refused("Exactly one account hood must match. Verify its model and Wi-Fi MAC.")
    binding = binding_for(matches[0])
    if previous is not None and binding != previous:
        raise Refused("The hood identity differs from the saved account binding.")
    return matches[0]


async def authorize(runtime: Path, model: str | None) -> None:
    if not sys.stdin.isatty():
        raise Refused("Run authorization in a private interactive terminal.")
    previous = read_session(runtime).binding if (runtime / "session.json").exists() else None
    entered_mac = getpass.getpass("Wi-Fi MAC from the hood (blank if unique): ").strip()
    mac = mac_address(entered_mac) if entered_mac else None
    if entered_mac and mac is None:
        raise Refused("Enter a valid Wi-Fi MAC or leave it blank if the hood is unique.")
    username = getpass.getpass("Zephyr Connect account email: ").strip()
    password = getpass.getpass("Zephyr Connect password: ")
    if not username or not password:
        raise Refused("Authorization canceled.")
    tokens: list[ZephyrTokens] = []
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        client = ZephyrClient.from_credentials(
            username,
            password,
            session,
            token_updater=tokens.append,
            client_id_suffix=CLIENT_SUFFIX,
        )
        try:
            hood = select_hood(await client.async_setup(), model, mac, previous)
            binding = binding_for(hood)
            print(f"Account-reported model {binding.model}, Wi-Fi MAC {binding.mac}")
            confirmation = await asyncio.to_thread(input, "Confirm this is your hood (type yes): ")
            if confirmation.strip().lower() != "yes":
                raise Refused("Authorization canceled before saving the binding.")
            if not tokens:
                raise Refused("The account did not return a renewable session.")
            saved = Session(binding=binding, tokens=tokens[-1].as_dict())
            atomic_json(runtime / "session.json", saved.model_dump(mode="json"))
            print("Hood binding and renewable account session saved privately.")
        finally:
            await client.async_stop()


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
