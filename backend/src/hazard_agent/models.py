"""Shared data types."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Hazard(StrEnum):
    EARTHQUAKE = "earthquake"
    TSUNAMI = "tsunami"
    VOLCANO = "volcano"
    HURRICANE = "hurricane"
    WILDFIRE = "wildfire"
    SEVERE_WEATHER = "severe_weather"
    SPACE_WEATHER = "space_weather"
    AIR_QUALITY = "air_quality"
    DROUGHT = "drought"


class Severity(StrEnum):
    INFO = "info"
    ADVISORY = "advisory"
    WATCH = "watch"
    WARNING = "warning"
    EXTREME = "extreme"

    @property
    def rank(self) -> int:
        return list(Severity).index(self)


class Alert(BaseModel):
    id: str
    hazard: Hazard
    severity: Severity
    headline: str
    description: str = ""
    instruction: str = ""
    area: str = ""
    lat: float | None = None
    lon: float | None = None
    issued_at: datetime | None = None
    expires_at: datetime | None = None
    source: str
    url: str | None = None
    raw: dict[str, Any] = Field(default_factory=dict)


class Location(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    state: str | None = Field(default=None, pattern="^[A-Z]{2}$")
    radius_km: float = Field(default=100, gt=0)
    hazards: list[Hazard] = Field(min_length=1)

    @model_validator(mode="after")
    def drought_needs_state(self) -> Location:
        if Hazard.DROUGHT in self.hazards and not self.state:
            raise ValueError(f"{self.name}: 'drought' needs a state")
        return self


CheckStatus = Literal["ok", "partial", "no_data", "error"]


class CheckResult(BaseModel):
    """One hazard checked at one location."""

    location: str
    hazard: Hazard
    status: CheckStatus
    checked_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    sources: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    note: str | None = None
    clock_warning: str | None = None
    alerts: list[Alert] = Field(default_factory=list)

    @property
    def summary(self) -> str:
        """Plain statement of the outcome. Only a full success may say "no active alerts"."""
        failed = "; ".join(self.errors) or "unknown reason"
        if self.status == "error":
            return f"Could not check: {failed}"
        if self.status == "no_data":
            return f"No data for this area. {self.note or ''}".strip()
        count = len(self.alerts)
        found = f"{count} active alert{'' if count == 1 else 's'}"
        if self.status == "partial":
            return f"{found} found, but some sources could not be checked: {failed}"
        if count:
            return f"{found} from {', '.join(self.sources)}"
        when = self.checked_at.astimezone().strftime("%Y-%m-%d %H:%M")
        return f"No active alerts found from {', '.join(self.sources)} as of {when}."
