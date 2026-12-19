import json
from pathlib import Path

import pytest

from hazard_agent.config import Notify, Settings, Watchlist
from hazard_agent.mcp_client import ToolOutcome
from hazard_agent.models import Hazard

FIXTURES = Path(__file__).parent / "fixtures"


def recorded(hazard: str) -> dict:
    return json.loads((FIXTURES / f"{hazard}.json").read_text(encoding="utf-8"))


def envelope(*alerts: dict, status: str = "ok", failed: str | None = None) -> dict:
    sources = [{"name": "Test source", "url": "", "ok": True, "error": None}]
    if failed:
        sources.append({"name": failed, "url": "", "ok": False, "error": "timed out"})
    return {
        "status": status,
        "checked_at": "2026-12-19T18:00:00+00:00",
        "sources": sources,
        "count": len(alerts),
        "alerts": list(alerts),
        "note": None,
        "clock_warning": None,
    }


def nws_item(event="Wind Advisory", severity="Moderate", id="nws-1", **fields) -> dict:
    return {
        "id": id,
        "event": event,
        "severity": severity,
        "headline": f"{event} for the valley",
        "description": "",
        "instruction": "Secure loose objects. Then stay inside.",
        "area": "Valley",
        "lat": None,
        "lon": None,
        "issued_at": "2026-12-19T08:00:00-08:00",
        "expires_at": "2026-12-20T08:00:00-08:00",
        "source": "National Weather Service",
        "url": None,
        "extra": {},
    } | fields


class FakeMCP:
    """Stands in for HazardMCP. `replies` maps a tool name to a payload or an error string."""

    def __init__(self, replies=None):
        self.replies = replies or {}
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass

    async def list_tools(self):
        return {"feeds": "server is down"}

    def allows(self, server, tool):
        return True

    async def call(self, server, tool, args):
        self.calls.append((tool, args))
        reply = self.replies.get(tool, envelope())
        if isinstance(reply, str):
            return ToolOutcome(False, error=reply)
        return ToolOutcome(True, json.dumps(reply), reply)


@pytest.fixture
def watchlist(tmp_path):
    return Watchlist(
        locations=[
            {
                "name": "Home",
                "lat": 37.77,
                "lon": -122.42,
                "state": "CA",
                "hazards": [
                    Hazard.SEVERE_WEATHER,
                    Hazard.WILDFIRE,
                    Hazard.EARTHQUAKE,
                    Hazard.AIR_QUALITY,
                ],
            }
        ],
        notify=Notify(digest_file=tmp_path / "digest.md"),
    )


@pytest.fixture
def settings(tmp_path, watchlist):
    return Settings(
        model="test-model",
        api_key="test-key",
        watch_enabled=False,
        feeds_url=None,
        cors_origins=["http://localhost:3000"],
        db_path=tmp_path / "hazard.db",
        watchlist=watchlist,
    )
