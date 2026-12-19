import pytest
from conftest import envelope, nws_item, recorded

from hazard_agent.mcp_client import ToolOutcome, interpret
from hazard_agent.models import Hazard, Location, Severity
from hazard_agent.normalize import nws_severity, severity_of, to_check_result

HOME = Location(name="Home", lat=37.77, lon=-122.42, state="CA", hazards=list(Hazard))


def check(hazard, data):
    return to_check_result(HOME, hazard, ToolOutcome(True, "", data))


@pytest.mark.parametrize("hazard", list(Hazard))
def test_recorded_output_normalizes(hazard):
    data = recorded(hazard)
    result = check(hazard, data)
    assert result.status == "ok", result.errors
    if hazard is not Hazard.AIR_QUALITY:  # normal AQI readings are dropped
        assert len(result.alerts) == len(data["alerts"])
    ranks = [a.severity.rank for a in result.alerts]
    assert ranks == sorted(ranks, reverse=True)


@pytest.mark.parametrize(
    ("event", "severity", "expected"),
    [
        ("Tornado Warning", "Extreme", Severity.EXTREME),
        ("Tsunami Warning", "Severe", Severity.EXTREME),
        ("Winter Storm Warning", "Moderate", Severity.WARNING),
        ("Flood Watch", "Severe", Severity.WARNING),
        ("High Wind Watch", "Moderate", Severity.WATCH),
        ("Wind Advisory", "Moderate", Severity.ADVISORY),
        ("Air Quality Alert", "Unknown", Severity.ADVISORY),
    ],
)
def test_nws_severity(event, severity, expected):
    assert nws_severity(event, severity) is expected


@pytest.mark.parametrize(
    ("hazard", "term", "extra", "expected"),
    [
        (Hazard.EARTHQUAKE, None, {"magnitude": 4.4}, Severity.INFO),
        (Hazard.EARTHQUAKE, None, {"magnitude": 5.5}, Severity.WARNING),
        (Hazard.EARTHQUAKE, None, {"magnitude": 5.0, "pager": "red"}, Severity.EXTREME),
        (Hazard.WILDFIRE, None, {"acres": 5000, "percent_contained": None}, Severity.WARNING),
        (Hazard.WILDFIRE, None, {"acres": 5000, "percent_contained": 80}, Severity.WATCH),
        (Hazard.WILDFIRE, None, {"acres": None}, Severity.ADVISORY),
        (Hazard.AIR_QUALITY, "Unhealthy", {"aqi": 151}, Severity.WARNING),
        (Hazard.AIR_QUALITY, "Hazardous", {"aqi": 301}, Severity.EXTREME),
        (Hazard.TSUNAMI, "Information", {}, Severity.INFO),
        (Hazard.TSUNAMI, "Something new", {}, Severity.WARNING),
        (Hazard.VOLCANO, "WARNING", {}, Severity.EXTREME),
        (Hazard.SPACE_WEATHER, "G5", {"scale": "G5"}, Severity.EXTREME),
        (Hazard.SPACE_WEATHER, None, {"scale": None}, Severity.ADVISORY),
    ],
)
def test_other_severity(hazard, term, extra, expected):
    item = nws_item(severity=term, extra=extra, source="Other")
    assert severity_of(hazard, item) is expected


def test_empty_success_is_the_only_all_clear():
    assert check(Hazard.WILDFIRE, envelope()).summary.startswith("No active alerts found from")
    for result in (
        check(Hazard.WILDFIRE, envelope(status="partial", failed="NIFC")),
        check(Hazard.AIR_QUALITY, envelope(status="no_data")),
        check(Hazard.WILDFIRE, {"status": "ok"}),
        to_check_result(HOME, Hazard.WILDFIRE, ToolOutcome(False, error="timed out")),
    ):
        assert "No active alerts" not in result.summary


def test_interpret_finds_failures_in_text():
    for text in ("", "❌ Error fetching", "🔒 requires Premium", "🚫 Rate limit"):
        assert not interpret(text).ok
    assert interpret("K=2.1 - QUIET").ok
    failed = '{"status": "error", "sources": [{"name": "USGS", "error": "HTTP 503"}]}'
    assert interpret(failed).error == "USGS: HTTP 503"
