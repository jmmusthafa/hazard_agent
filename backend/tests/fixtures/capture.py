"""Refresh the recorded tool outputs. Run from backend/: uv run python tests/fixtures/capture.py"""

import asyncio
import json
from pathlib import Path

from hazard_agent.config import load_settings
from hazard_agent.mcp_client import HazardMCP, default_servers

HOME = {"latitude": 37.77, "longitude": -122.42}
CALLS = {
    "severe_weather": ("get_weather_alerts", {"state": "CA"}),
    "earthquake": ("get_earthquakes", {"min_magnitude": 5}),
    "wildfire": ("get_wildfires", HOME | {"radius_km": 1500}),
    "air_quality": ("get_air_quality", HOME | {"radius_km": 150}),
    "tsunami": ("get_tsunamis", {}),
    "volcano": ("get_volcanoes", {}),
    "hurricane": ("get_hurricanes", {}),
    "space_weather": ("get_space_weather", {"hours": 72}),
    "drought": ("get_drought", {"state": "CA"}),
}


async def main() -> None:
    async with HazardMCP(default_servers(load_settings())) as mcp:
        for hazard, (tool, args) in CALLS.items():
            outcome = await mcp.call("feeds", tool, args)
            assert outcome.ok, (hazard, outcome.error)
            outcome.data["alerts"] = outcome.data["alerts"][:8]
            path = Path(__file__).parent / f"{hazard}.json"
            path.write_text(json.dumps(outcome.data, indent=1), encoding="utf-8")


asyncio.run(main())
