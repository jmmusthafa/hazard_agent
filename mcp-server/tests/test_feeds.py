import json
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path

import httpx
import pytest

import hazard_feeds as feeds

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 19, 2, 0, tzinfo=UTC)


def load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_nws_has_times_and_skips_tests_and_cancellations():
    data = load("nws.json")
    (alert,) = feeds.parse_nws(data)
    assert alert["event"] == "Wind Advisory"
    assert alert["issued_at"] and alert["expires_at"] == data["features"][0]["properties"]["ends"]
    data["features"][0]["properties"]["status"] = "Test"
    assert feeds.parse_nws(data) == []
    data["features"][0]["properties"] |= {"status": "Actual", "messageType": "Cancel"}
    assert feeds.parse_nws(data) == []


def test_quakes_have_distance():
    quake = feeds.parse_quakes(load("usgs.json"), 37.77, -122.42)[0]
    assert quake["extra"]["magnitude"] == 3.93
    assert 200 < quake["extra"]["distance_km"] < 300


def test_airnow_uses_observations_only():
    text = (FIXTURES / "airnow.dat").read_text()
    alerts = feeds.parse_airnow(text, 37.77, -122.42, 50)
    # Fremont PM2.5 exists only as a forecast, so it must not appear as a reading.
    assert not [a for a in alerts if a["area"] == "Fremont, CA" and "PM2.5" in a["headline"]]
    assert alerts[0]["extra"]["aqi"] == max(a["extra"]["aqi"] for a in alerts)
    with pytest.raises(feeds.SourceError):
        feeds.parse_airnow("<html>maintenance</html>", 37.77, -122.42, 50)


def test_tsunami_category_and_age():
    xml = (FIXTURES / "tsunami.xml").read_text(encoding="utf-8")
    (bulletin,) = feeds.parse_tsunami(xml, NOW)
    assert bulletin["severity"] == "Information"
    assert "no tsunami danger" in bulletin["description"]
    assert feeds.parse_tsunami(xml, datetime(2026, 12, 25, tzinfo=UTC)) == []
    with pytest.raises(feeds.SourceError):
        feeds.parse_tsunami("<html></html>", NOW)


def test_space_weather_drops_cancelled_and_superseded():
    alerts = feeds.parse_space_weather(load("swpc.json"), NOW, 48)
    assert [a["id"] for a in alerts] == ["swpc:WATA20:1145"]
    assert alerts[0]["extra"]["scale"] == "G1"


def test_volcanoes():
    assert feeds.parse_volcanoes(load("volcanoes.json"))[0]["severity"] == "WATCH"


def test_nifc_error_body_and_contained_fires():
    with pytest.raises(feeds.SourceError):
        feeds.parse_nifc({"error": {"code": 400}}, 0, 0)
    fire = {
        "attributes": {
            "IncidentName": "OAK",
            "IncidentSize": 1500,
            "PercentContained": 10,
            "POOState": "US-CA",
            "POOCounty": "Alameda",
            "FireDiscoveryDateTime": 1787761560000,
            "ModifiedOnDateTime_dt": 1787761560000,
            "UniqueFireIdentifier": "2026-X-1",
        },
        "geometry": {"x": -121.9, "y": 37.7},
    }
    (alert,) = feeds.parse_nifc({"features": [fire]}, 37.77, -122.42)
    assert alert["headline"] == "OAK fire: 1,500 acres, 10% contained"
    fire["attributes"]["PercentContained"] = 100
    assert feeds.parse_nifc({"features": [fire]}, 37.77, -122.42) == []


async def test_distant_storms_are_named_not_hidden(monkeypatch):
    storm = {
        "id": "al012026",
        "name": "Test",
        "classification": "HU",
        "intensity": "90",
        "latitudeNumeric": 25.0,
        "longitudeNumeric": -80.0,
        "lastUpdate": "2026-09-01T00:00:00Z",
    }
    data = {"activeStorms": [storm]}
    use_transport(monkeypatch, lambda request: httpx.Response(200, json=data))
    assert (await feeds.get_hurricanes())["count"] == 1
    assert (await feeds.get_hurricanes(25.8, -80.2))["alerts"][0]["event"] == "Hurricane"
    far = await feeds.get_hurricanes(37.77, -122.42, 100)
    assert far["count"] == 0
    assert far["scope"] == "Only within 100 km of 37.77, -122.42"
    assert "Hurricane Test" in far["note"]


def test_drought():
    csv = (
        "MapDate,StateAbbreviation,None,D0,D1,D2,D3,D4,ValidStart,ValidEnd,StatisticFormatID\n"
        "20261208,CA,80.35,19.65,3.82,0.00,0.00,0.00,2026-12-08,2026-12-14,1\n"
        "20261215,CA,70,30,12.2,4.0,0.00,0.00,2026-12-15,2026-12-21,1\n"
    )
    (alert,) = feeds.parse_drought(csv, "CA")
    assert alert["severity"] == "D2" and "12%" in alert["headline"]
    with pytest.raises(feeds.SourceError):
        feeds.parse_drought("", "CA")


def use_transport(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(
        feeds.httpx,
        "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(handler), **kw),
    )


async def test_outage_is_never_all_clear(monkeypatch):
    use_transport(monkeypatch, lambda request: httpx.Response(503))
    for call in (
        feeds.get_weather_alerts(37.77, -122.42),
        feeds.get_earthquakes(),
        feeds.get_wildfires(37.77, -122.42),
        feeds.get_air_quality(37.77, -122.42),
        feeds.get_tsunamis(),
        feeds.get_volcanoes(),
        feeds.get_hurricanes(),
        feeds.get_space_weather(),
        feeds.get_drought("CA"),
    ):
        result = await call
        assert result["status"] == "error", result
        assert all(source["error"] == "HTTP 503" for source in result["sources"])


async def test_changed_format_is_an_error(monkeypatch):
    use_transport(monkeypatch, lambda request: httpx.Response(200, json={}))
    assert (await feeds.get_weather_alerts(state="CA"))["status"] == "error"


async def test_one_failed_source_is_partial(monkeypatch):
    def handler(request):
        ok = request.url.host == "api.weather.gov"
        return httpx.Response(200, json={"features": []}) if ok else httpx.Response(500)

    use_transport(monkeypatch, handler)
    assert (await feeds.get_wildfires(37.77, -122.42))["status"] == "partial"


async def test_no_monitor_nearby_is_no_data(monkeypatch):
    text = (FIXTURES / "airnow.dat").read_text()
    use_transport(monkeypatch, lambda request: httpx.Response(200, text=text))
    assert (await feeds.get_air_quality(0, 0))["status"] == "no_data"


async def test_wrong_local_clock_is_reported(monkeypatch):
    def handler(request):
        sent = datetime.now(UTC) + timedelta(hours=11)
        headers = {"Date": format_datetime(sent, usegmt=True), "Age": "3600"}
        return httpx.Response(200, json={"features": []}, headers=headers)

    use_transport(monkeypatch, handler)
    monkeypatch.setattr(feeds, "clock_offset", timedelta())
    assert feeds.clock_warning() is None
    result = await feeds.get_weather_alerts(state="CA")
    assert "12h 0m behind" in result["clock_warning"]


async def test_unlisted_host_is_refused():
    with pytest.raises(feeds.SourceError, match="allowlist"):
        await feeds.fetch("https://example.com/")
