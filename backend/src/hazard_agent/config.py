"""Load the watchlist file and environment settings."""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from .models import Location, Severity

OPENAI_URL = "https://api.openai.com/v1"

BACKEND_DIR = Path(__file__).resolve().parents[2]
MCP_DIR = BACKEND_DIR.parent / "mcp-server"


class Thresholds(BaseModel):
    model_config = ConfigDict(extra="forbid")
    earthquake_min_magnitude: float = Field(default=4.5, ge=0, le=10)
    notify_min_severity: Severity = Severity.WARNING


class Notify(BaseModel):
    model_config = ConfigDict(extra="forbid")
    console: bool = True
    digest_file: Path = Path("./out/digest.md")
    webhook_url: str | None = None


class Watchlist(BaseModel):
    model_config = ConfigDict(extra="forbid")
    poll_interval_minutes: float = Field(default=15, ge=1)
    locations: list[Location] = Field(min_length=1)
    thresholds: Thresholds = Field(default_factory=Thresholds)
    notify: Notify = Field(default_factory=Notify)

    @field_validator("locations")
    @classmethod
    def unique_names(cls, value: list[Location]) -> list[Location]:
        if len({loc.name for loc in value}) != len(value):
            raise ValueError("location names must be unique")
        return value


class Settings(BaseModel):
    model: str | None
    api_key: SecretStr | None
    base_url: str = OPENAI_URL
    temperature: float | None = Field(default=None, ge=0, le=2)
    reasoning_effort: str | None = None
    watch_enabled: bool
    feeds_url: str | None
    cors_origins: list[str]
    db_path: Path
    watchlist: Watchlist


def load_watchlist(path: Path) -> Watchlist:
    watchlist = Watchlist.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    if not watchlist.notify.digest_file.is_absolute():
        watchlist.notify.digest_file = BACKEND_DIR / watchlist.notify.digest_file
    return watchlist


def load_settings() -> Settings:
    load_dotenv(BACKEND_DIR / ".env")
    env = os.environ.get
    watchlist = load_watchlist(
        Path(env("HAZARD_WATCHLIST") or BACKEND_DIR / "config" / "watchlist.yaml")
    )
    if env("HAZARD_WEBHOOK_URL"):
        watchlist.notify.webhook_url = env("HAZARD_WEBHOOK_URL")
    origins = env("HAZARD_CORS_ORIGINS") or "http://localhost:3100,http://127.0.0.1:3100"
    return Settings(
        model=env("OPENAI_MODEL") or None,
        api_key=env("OPENAI_API_KEY") or None,
        base_url=env("OPENAI_BASE_URL") or OPENAI_URL,
        temperature=env("OPENAI_TEMPERATURE") or None,
        reasoning_effort=env("OPENAI_REASONING_EFFORT") or None,
        watch_enabled=(env("HAZARD_WATCH_ENABLED") or "true").lower() in {"1", "true", "yes"},
        feeds_url=env("HAZARD_FEEDS_URL") or None,
        cors_origins=[o.strip() for o in origins.split(",") if o.strip()],
        db_path=Path(env("HAZARD_DB") or BACKEND_DIR / "data" / "hazard.db"),
        watchlist=watchlist,
    )
