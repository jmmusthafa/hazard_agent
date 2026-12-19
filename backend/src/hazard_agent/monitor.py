"""Poll the watchlist, dedupe, and route alerts by severity."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from .config import Watchlist
from .mcp_client import HazardMCP
from .models import CheckResult, Hazard, Location
from .normalize import to_check_result
from .notify import Notifier
from .store import Store

log = logging.getLogger(__name__)

FIRE_HAZARDS = (Hazard.WILDFIRE, Hazard.SEVERE_WEATHER, Hazard.AIR_QUALITY)


def tool_call(
    location: Location, hazard: Hazard, watchlist: Watchlist
) -> tuple[str, dict[str, Any]]:
    """The feeds-server tool and arguments that check one hazard at one location."""
    point: dict[str, Any] = {"latitude": location.lat, "longitude": location.lon}
    area = point | {"radius_km": location.radius_km}
    match hazard:
        case Hazard.SEVERE_WEATHER:
            return "get_weather_alerts", point
        case Hazard.EARTHQUAKE:
            minimum = watchlist.thresholds.earthquake_min_magnitude
            return "get_earthquakes", area | {"min_magnitude": minimum}
        case Hazard.WILDFIRE:
            return "get_wildfires", area
        case Hazard.AIR_QUALITY:
            return "get_air_quality", area
        case Hazard.TSUNAMI:
            return "get_tsunamis", point
        case Hazard.VOLCANO:
            return "get_volcanoes", area
        case Hazard.HURRICANE:
            # Storms matter long before they are inside a local radius.
            return "get_hurricanes", point | {"radius_km": max(location.radius_km, 1500)}
        case Hazard.SPACE_WEATHER:
            return "get_space_weather", {}
        case Hazard.DROUGHT:
            return "get_drought", {"state": location.state}


def fire_summary(location: Location, results: list[CheckResult]) -> str | None:
    """One combined line for locations that watch wildfire, weather and air quality."""
    by_hazard = {r.hazard: r for r in results if r.location == location.name}
    if not all(hazard in by_hazard for hazard in FIRE_HAZARDS):
        return None
    parts = []
    for hazard in FIRE_HAZARDS:
        result = by_hazard[hazard]
        if result.alerts:
            text = f"{len(result.alerts)} active, most serious: {result.alerts[0].headline}"
            if result.errors:
                text += f" (could not check {'; '.join(result.errors)})"
        elif result.status == "ok":
            text = "no active alerts"
            if hazard is Hazard.AIR_QUALITY and result.note:
                text += f" ({result.note})"
        else:
            text = result.summary
        parts.append(f"{hazard.replace('_', ' ')}: {text}")
    return " | ".join(parts)


class Monitor:
    def __init__(self, mcp: HazardMCP, watchlist: Watchlist, store: Store, notifier: Notifier):
        self._mcp = mcp
        self._watchlist = watchlist
        self._store = store
        self._notifier = notifier
        self._lock = asyncio.Lock()  # the schedule and "check now" must not overlap

    async def poll_once(self) -> list[CheckResult]:
        async with self._lock:
            results = await asyncio.gather(
                *(
                    self._check(location, hazard)
                    for location in self._watchlist.locations
                    for hazard in dict.fromkeys(location.hazards)
                )
            )
            for location in self._watchlist.locations:
                mine = [r for r in results if r.location == location.name]
                fresh = 0
                for result in mine:
                    self._store.save_check(result)
                    fresh += await self._route(result)
                summary = fire_summary(location, mine)
                if summary and fresh:
                    self._notifier.add_summary(location.name, summary)
            return list(results)

    async def _check(self, location: Location, hazard: Hazard) -> CheckResult:
        try:
            tool, args = tool_call(location, hazard, self._watchlist)
            return to_check_result(location, hazard, await self._mcp.call("feeds", tool, args))
        except Exception as exc:  # one broken check must not stop the others
            log.exception("Check failed: %s %s", location.name, hazard)
            return CheckResult(
                location=location.name,
                hazard=hazard,
                status="error",
                errors=[f"internal error ({type(exc).__name__})"],
            )

    async def _route(self, result: CheckResult) -> int:
        """Deliver alerts not seen before. Returns how many there were."""
        fresh = 0
        minimum = self._watchlist.thresholds.notify_min_severity.rank
        for alert in result.alerts:
            if not self._store.is_new(result.location, alert):
                continue
            fresh += 1
            if alert.severity.rank >= minimum:
                if await self._notifier.send_now(result.location, alert):
                    self._store.record(result.location, alert, "notify")
            else:
                self._notifier.add_to_digest(result.location, alert)
                self._store.record(result.location, alert, "digest")
        return fresh

    async def run_forever(self) -> None:
        while True:
            try:
                for result in await self.poll_once():
                    if result.errors:
                        log.warning("%s %s: %s", result.location, result.hazard, result.summary)
            except Exception:
                log.exception("Poll failed; trying again next interval")
            await asyncio.sleep(self._watchlist.poll_interval_minutes * 60)
