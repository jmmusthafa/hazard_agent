"""Map feeds-server output to Alert models and one severity scale."""

from __future__ import annotations

from typing import Any

from .mcp_client import ToolOutcome
from .models import Alert, CheckResult, Hazard, Location, Severity

INFO, ADVISORY, WATCH, WARNING, EXTREME = Severity

# An unrecognised NWS severity becomes ADVISORY, so it is never hidden as plain info.
NWS = {"Extreme": EXTREME, "Severe": WARNING, "Moderate": ADVISORY, "Minor": ADVISORY}
NWS_EVENT = {"Warning": WARNING, "Emergency": EXTREME, "Watch": WATCH, "Advisory": ADVISORY}
VOLCANO = {"WARNING": EXTREME, "WATCH": WARNING, "ADVISORY": WATCH}
TSUNAMI = {"Warning": EXTREME, "Advisory": WARNING, "Watch": WARNING, "Information": INFO}
DROUGHT = {"D4": WATCH, "D3": ADVISORY}
STORM = {"HU": WARNING, "TS": WATCH, "STS": WATCH}
SPACE_LEVEL = {"1": ADVISORY, "2": ADVISORY, "3": WATCH, "4": WARNING, "5": EXTREME}


def nws_severity(event: str, severity: str | None) -> Severity:
    if event == "Tsunami Warning":
        return EXTREME
    by_event = NWS_EVENT.get(event.split()[-1], INFO)
    return max(NWS.get(severity or "", ADVISORY), by_event, key=lambda s: s.rank)


def severity_of(hazard: Hazard, item: dict[str, Any]) -> Severity:
    extra, term = item["extra"], item["severity"] or ""
    if item["source"] == "National Weather Service":
        return nws_severity(item["event"], term)
    match hazard:
        case Hazard.EARTHQUAKE:
            magnitude, pager = extra["magnitude"], extra.get("pager")
            if magnitude >= 7 or pager == "red":
                return EXTREME
            if magnitude >= 5.5 or pager in {"orange", "yellow"}:
                return WARNING
            return WATCH if magnitude >= 4.5 else INFO
        case Hazard.WILDFIRE:
            acres = extra.get("acres")
            if acres is None:
                return ADVISORY
            if acres >= 1000:
                return WARNING if (extra.get("percent_contained") or 0) < 50 else WATCH
            return WATCH if acres >= 100 else ADVISORY if acres >= 10 else INFO
        case Hazard.AIR_QUALITY:
            aqi = extra["aqi"]
            if aqi > 300:
                return EXTREME
            return WARNING if aqi > 150 else ADVISORY if aqi > 100 else INFO
        case Hazard.TSUNAMI:
            return TSUNAMI.get(term, WARNING)
        case Hazard.VOLCANO:
            return VOLCANO.get(term, WATCH)
        case Hazard.HURRICANE:
            return STORM.get(extra.get("classification"), ADVISORY)
        case Hazard.SPACE_WEATHER:
            return SPACE_LEVEL.get((extra.get("scale") or "")[-1:], ADVISORY)
        case Hazard.DROUGHT:
            return DROUGHT.get(term, INFO)
        case _:
            return ADVISORY


ALERT_FIELDS = (
    "id",
    "headline",
    "description",
    "instruction",
    "area",
    "lat",
    "lon",
    "issued_at",
    "expires_at",
    "source",
    "url",
)


def to_alert(hazard: Hazard, item: dict[str, Any]) -> Alert:
    return Alert(
        hazard=hazard,
        severity=severity_of(hazard, item),
        raw=item,
        **{name: item[name] for name in ALERT_FIELDS},
    )


def is_reportable(alert: Alert) -> bool:
    """AQI of 100 or less is a normal reading, not an alert. The note still shows it."""
    return alert.hazard is not Hazard.AIR_QUALITY or alert.severity is not INFO


def to_check_result(location: Location, hazard: Hazard, outcome: ToolOutcome) -> CheckResult:
    base = {"location": location.name, "hazard": hazard}
    if not outcome.ok or outcome.data is None:
        return CheckResult(**base, status="error", errors=[outcome.error or "unreadable response"])
    data = outcome.data
    try:
        alerts = [to_alert(hazard, item) for item in data["alerts"]]
        alerts = [alert for alert in alerts if is_reportable(alert)]
        alerts.sort(key=lambda a: a.severity.rank, reverse=True)
        return CheckResult(
            **base,
            status=data["status"],
            checked_at=data["checked_at"],
            sources=[s["name"] for s in data["sources"] if s["ok"]],
            errors=[f"{s['name']}: {s['error']}" for s in data["sources"] if not s["ok"]],
            note=data["note"],
            clock_warning=data.get("clock_warning"),
            alerts=alerts,
        )
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        return CheckResult(
            **base, status="error", errors=[f"unexpected tool output ({type(exc).__name__})"]
        )
