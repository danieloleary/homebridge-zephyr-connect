"""The versioned, identifier-free state and command response contract."""

from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

ReadOperation = Literal["status", "read", "recovery_status"]
WriteOperation = Literal["fan", "light", "delay"]
Operation = ReadOperation | WriteOperation | Literal["acknowledge", "receipt"]
Outcome = Literal["status", "read", "confirmed", "unchanged", "refused", "uncertain"]
Level = Annotated[int, Field(ge=0)]
CommandId = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Positive = Annotated[int, Field(gt=0)]
Percentage = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]
ModelName = Annotated[
    str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._-]*$")
]
FRESH_SECONDS = 150
MAX_DELAY_SECONDS = 600


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Capabilities(Contract):
    max_fan_speed: Positive | None = None
    max_light_level: Positive | None = None
    max_grease_filter_hours: Positive | None = None
    max_charcoal_filter_hours: Positive | None = None


class HoodState(Contract):
    power_on: bool | None = None
    fan_speed: Level | None = None
    light_level: Level | None = None
    delay_remaining_s: Level | None = None
    delay_set_s: Level | None = None
    grease_used_min: Level | None = None
    grease_life_pct: Percentage | None = None
    charcoal_used_min: Level | None = None
    charcoal_life_pct: Percentage | None = None
    recirculating: bool | None = None


class Snapshot(Contract):
    schema_version: Literal[1] = 1
    model: ModelName
    observed_at: AwareDatetime
    cloud_online: bool | None
    mqtt_connected: bool
    capabilities: Capabilities
    state: HoodState

    def fresh_and_online(self) -> bool:
        age = (datetime.now(UTC) - self.observed_at).total_seconds()
        return self.cloud_online is True and 0 <= age <= FRESH_SECONDS


class PendingCommand(Contract):
    id: CommandId
    operation: Literal["fan", "light", "delay", "unknown"]
    value: Level | None = None
    confirmed: bool = False


class Result(Contract):
    schema_version: Literal[1] = 1
    ok: bool
    outcome: Outcome
    available: bool = False
    control_enabled: bool = False
    needs_read: bool = False
    written: bool | None = False
    confirmed: bool = False
    snapshot: Snapshot | None = None
    error: str | None = None
    pending: PendingCommand | None = None
