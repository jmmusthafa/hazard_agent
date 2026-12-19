"""Local MCP server over public, keyless US hazard feeds.

Every tool returns the same JSON envelope so a caller can always tell "nothing is
active" apart from "could not check":

    status      ok       every source answered
                partial  some sources failed; `alerts` covers the others
                no_data  sources answered but nothing measures this area
                error    no source answered
    sources     [{name, url, ok, error}]
    alerts      [{id, event, severity, headline, description, instruction, area,
                  lat, lon, issued_at, expires_at, source, url, extra}]
    scope       the area searched; "no alerts" holds only for it
    note        optional caveat or reading summary
    clock_warning  set when this computer's clock disagrees with the sources

Run:  python hazard_feeds.py                    stdio (default)
      python hazard_feeds.py --http [--port N]  streamable HTTP on 127.0.0.1
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import xml.etree.ElementTree as ET
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Annotated, Any
from urllib.parse import urlencode, urlsplit

import httpx
from mcp.server.fastmcp import FastMCP
from pydantic import Field

ALLOWED_HOSTS = frozenset(
    {
        "api.weather.gov",
        "earthquake.usgs.gov",
        "volcanoes.usgs.gov",
        "services3.arcgis.com",  # NIFC open data
        "files.airnowtech.org",
        "www.tsunami.gov",
        "www.nhc.noaa.gov",
        "services.swpc.noaa.gov",
        "usdmdataservices.unl.edu",
    }
)
# Below the client's 20s per-call limit, so an upstream stall is reported by source.
HTTP_TIMEOUT = 12.0
MAX_TEXT = 1500
USER_AGENT = "hazard-watch/0.1"

NIFC_URL = (
    "https://services3.arcgis.com/T4QMspbfLg3qTGWY/arcgis/rest/services/"
    "WFIGS_Incident_Locations_Current/FeatureServer/0/query"
)
FIRE_EVENTS = "Red Flag Warning,Fire Weather Watch,Fire Warning,Extreme Fire Danger"
TSUNAMI_EVENTS = "Tsunami Warning,Tsunami Advisory,Tsunami Watch"

STATE_FIPS = dict(
    pair.split(":")
    for pair in (
        "AL:01 AK:02 AZ:04 AR:05 CA:06 CO:08 CT:09 DE:10 DC:11 FL:12 GA:13 HI:15 ID:16 IL:17 "
        "IN:18 IA:19 KS:20 KY:21 LA:22 ME:23 MD:24 MA:25 MI:26 MN:27 MS:28 MO:29 MT:30 NE:31 "
        "NV:32 NH:33 NJ:34 NM:35 NY:36 NC:37 ND:38 OH:39 OK:40 OR:41 PA:42 RI:44 SC:45 SD:46 "
        "TN:47 TX:48 UT:49 VT:50 VA:51 WA:53 WV:54 WI:55 WY:56 PR:72"
    ).split()
)

Alerts = list[dict[str, Any]]
Lat = Annotated[float, Field(ge=-90, le=90, description="Latitude in decimal degrees")]
Lon = Annotated[float, Field(ge=-180, le=180, description="Longitude, negative for the US")]
Radius = Annotated[float, Field(gt=0, le=20000, description="Search radius in km")]
State = Annotated[str, Field(pattern="^[A-Za-z]{2}$", description="Two-letter state code")]

mcp = FastMCP("hazard-feeds")


# --- helpers ---------------------------------------------------------------


class SourceError(Exception):
    """A source could not be read. The message is shown to users."""


async def fetch(url: str) -> httpx.Response:
    if urlsplit(url).hostname not in ALLOWED_HOSTS:
        raise SourceError("host is not on the outbound allowlist")
    try:
        # Redirects stay off: they could leave the allowlist.
        async with httpx.AsyncClient(
            timeout=HTTP_TIMEOUT, headers={"User-Agent": USER_AGENT}
        ) as client:
            response = await client.get(url)
    except httpx.TimeoutException as exc:
        raise SourceError("timed out") from exc
    except httpx.HTTPError as exc:
        raise SourceError(f"network error ({type(exc).__name__})") from exc
    note_clock(response.headers)
    if response.status_code != 200:
        raise SourceError(f"HTTP {response.status_code}")
    return response


clock_offset = timedelta()  # source time minus local time, from the last response


def note_clock(headers: httpx.Headers) -> None:
    global clock_offset
    try:
        sent = parsedate_to_datetime(headers["date"])
        # A cached response keeps its original Date; Age says how old it is.
        sent += timedelta(seconds=int(headers.get("age", 0)))
        clock_offset = sent - datetime.now(UTC)
    except (KeyError, ValueError, TypeError):
        pass


def clock_warning() -> str | None:
    minutes = round(clock_offset.total_seconds() / 60)
    if abs(minutes) < 5:
        return None
    hours, rest = divmod(abs(minutes), 60)
    side = "behind" if minutes > 0 else "ahead of"
    return (
        f"This computer's clock is about {hours}h {rest}m {side} the data sources. "
        "Check times shown may be wrong. Correct the system clock."
    )


def clip(text: str | None) -> str:
    text = (text or "").strip()
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + " [truncated]"


def iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat(timespec="seconds") if value else None


def from_ms(ms: float | None) -> str | None:
    return iso(datetime.fromtimestamp(ms / 1000, UTC)) if ms else None


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (
        math.sin((p2 - p1) / 2) ** 2
        + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    )
    return 12742 * math.asin(math.sqrt(min(1.0, a)))


def make_alert(id: str, event: str, source: str, **fields: Any) -> dict[str, Any]:
    alert = {
        "id": id,
        "event": event,
        "severity": None,
        "headline": event,
        "description": "",
        "instruction": "",
        "area": "",
        "lat": None,
        "lon": None,
        "issued_at": None,
        "expires_at": None,
        "source": source,
        "url": None,
        "extra": {},
    }
    return alert | fields


def within(lat: float | None, lon: float | None, radius_km: float, everywhere: str) -> str:
    if lat is None or lon is None:
        return everywhere
    return f"Only within {radius_km:g} km of {lat:g}, {lon:g}"


def split_by_distance(
    alerts: Alerts, lat: float | None, lon: float | None, radius_km: float
) -> tuple[Alerts, Alerts]:
    """Add distances and return (inside, outside) the radius."""
    if lat is None or lon is None:
        return alerts, []
    for a in alerts:
        a["extra"]["distance_km"] = round(distance_km(lat, lon, a["lat"], a["lon"]), 1)
    inside = [a for a in alerts if a["extra"]["distance_km"] <= radius_km]
    return inside, [a for a in alerts if a["extra"]["distance_km"] > radius_km]


def outside_note(outside: Alerts) -> str | None:
    """Name what the radius left out, so a local search is not read as a national one."""
    if not outside:
        return None
    return "Active outside this area: " + "; ".join(a["headline"] for a in outside)


async def collect(
    *jobs: tuple[str, str, Callable[[str], Awaitable[Alerts]]],
    scope: str,
    note: str | None = None,
) -> dict[str, Any]:
    """Run each (name, url, loader) and record per-source success or failure."""

    async def run(name: str, url: str, load: Callable[[str], Awaitable[Alerts]]):
        try:
            return {"name": name, "url": url, "ok": True, "error": None}, await load(url)
        except SourceError as exc:
            error = str(exc)
        except Exception as exc:  # a changed feed format must not read as "no alerts"
            error = f"unexpected response format ({type(exc).__name__})"
        return {"name": name, "url": url, "ok": False, "error": error}, []

    results = await asyncio.gather(*(run(*job) for job in jobs))
    good = sum(source["ok"] for source, _ in results)
    alerts = [alert for _, found in results for alert in found]
    return {
        "status": "ok" if good == len(results) else "partial" if good else "error",
        "checked_at": iso(datetime.now(UTC)),
        "sources": [source for source, _ in results],
        "count": len(alerts),
        "alerts": alerts,
        "scope": scope,
        "note": note,
        "clock_warning": clock_warning(),
    }


# --- parsers (pure, unit tested) -------------------------------------------


def parse_nws(data: dict[str, Any]) -> Alerts:
    alerts = []
    for feature in data["features"]:
        p = feature["properties"]
        if p.get("status") != "Actual" or p.get("messageType") == "Cancel":
            continue
        alerts.append(
            make_alert(
                p["id"],
                p["event"],
                "National Weather Service",
                severity=p.get("severity"),
                headline=p.get("headline") or p["event"],
                description=clip(p.get("description")),
                instruction=clip(p.get("instruction")),
                area=p.get("areaDesc") or "",
                issued_at=p.get("sent"),
                # `expires` is when the message lapses; `ends` is when the event does.
                expires_at=p.get("ends") or p.get("expires"),
                url=feature.get("id"),
                extra={
                    "onset": p.get("onset"),
                    "urgency": p.get("urgency"),
                    "certainty": p.get("certainty"),
                    "issued_by": p.get("senderName"),
                },
            )
        )
    return alerts


def parse_quakes(data: dict[str, Any], lat: float | None, lon: float | None) -> Alerts:
    alerts = []
    for feature in data["features"]:
        p = feature["properties"]
        q_lon, q_lat, depth = feature["geometry"]["coordinates"]
        extra = {"magnitude": p["mag"], "depth_km": depth, "pager": p.get("alert")}
        if lat is not None and lon is not None:
            extra["distance_km"] = round(distance_km(lat, lon, q_lat, q_lon), 1)
        alerts.append(
            make_alert(
                feature["id"],
                "Earthquake",
                "USGS Earthquake Hazards Program",
                headline=f"M{p['mag']:.1f} earthquake, {p['place']}",
                description=f"Depth {depth:.1f} km. Review status: {p.get('status')}.",
                area=p["place"] or "",
                lat=q_lat,
                lon=q_lon,
                issued_at=from_ms(p["time"]),
                url=p.get("url"),
                extra=extra,
            )
        )
    return alerts


def parse_nifc(data: dict[str, Any], lat: float, lon: float) -> Alerts:
    if "error" in data:  # ArcGIS reports failures with HTTP 200
        raise SourceError(f"service error {data['error'].get('code')}")
    alerts = []
    for feature in data["features"]:
        a, g = feature["attributes"], feature["geometry"]
        acres, contained = a.get("IncidentSize"), a.get("PercentContained")
        if contained is not None and contained >= 100:
            continue
        size = f"{acres:,.0f} acres" if acres is not None else "size not reported"
        held = f"{contained:.0f}% contained" if contained is not None else "containment unknown"
        alerts.append(
            make_alert(
                a["UniqueFireIdentifier"],
                "Wildfire",
                "National Interagency Fire Center",
                headline=f"{a['IncidentName']} fire: {size}, {held}",
                description=f"Last updated {from_ms(a.get('ModifiedOnDateTime_dt'))}.",
                area=f"{a.get('POOCounty') or 'Unknown'} County, "
                f"{(a.get('POOState') or '').removeprefix('US-')}",
                lat=g["y"],
                lon=g["x"],
                issued_at=from_ms(a.get("FireDiscoveryDateTime")),
                extra={
                    "acres": acres,
                    "percent_contained": contained,
                    "distance_km": round(distance_km(lat, lon, g["y"], g["x"]), 1),
                },
            )
        )
    return alerts


def parse_airnow(text: str, lat: float, lon: float, radius_km: float) -> Alerts:
    """Keep only current observations ("O"); the file also holds forecasts and yesterday."""
    alerts, rows = [], 0
    for line in text.splitlines():
        f = [part.strip() for part in line.split("|")]
        if len(f) < 14:
            continue
        rows += 1
        if f[5] != "O" or not f[12].isdigit():
            continue
        s_lat, s_lon = float(f[9]), float(f[10])
        away = distance_km(lat, lon, s_lat, s_lon)
        if away > radius_km:
            continue
        pollutant, aqi = f[11], int(f[12])
        alerts.append(
            make_alert(
                # One id per area, pollutant, category and day: hourly readings do not re-alert.
                f"airnow:{f[7]}:{f[8]}:{pollutant}:{f[13]}:{f[1]}",
                "Air Quality",
                "EPA AirNow",
                severity=f[13],
                headline=f"{pollutant} AQI {aqi} ({f[13]}) in {f[7]}, {f[8]}",
                description=f"Observed {f[1]} {f[2]} {f[3]} (local time).",
                area=f"{f[7]}, {f[8]}",
                lat=s_lat,
                lon=s_lon,
                extra={
                    "aqi": aqi,
                    "pollutant": pollutant,
                    "observed_local": f"{f[1]} {f[2]} {f[3]}",
                    "distance_km": round(away, 1),
                },
            )
        )
    if not rows:
        raise SourceError("file had no readable rows")
    return sorted(alerts, key=lambda a: -a["extra"]["aqi"])


def parse_tsunami(xml: str, now: datetime, hours: float = 24) -> Alerts:
    """These feeds always hold the latest bulletin, so old ones are dropped by age."""
    atom = "{http://www.w3.org/2005/Atom}"
    geo = "{http://www.w3.org/2003/01/geo/wgs84_pos#}"
    root = ET.fromstring(xml)
    if root.tag != f"{atom}feed":
        raise SourceError("not an Atom feed")
    center = root.findtext(f"{atom}author/{atom}name", "Tsunami Warning Center").strip()
    alerts = []
    for entry in root.findall(f"{atom}entry"):
        issued = datetime.fromisoformat(entry.findtext(f"{atom}updated", "").strip())
        if now - issued > timedelta(hours=hours):
            continue
        summary_el = entry.find(f"{atom}summary")
        summary = "" if summary_el is None else " ".join(" ".join(summary_el.itertext()).split())
        found = re.search(r"Category:\s*(\w+)", summary)
        category = found.group(1) if found else "Unknown"
        lat, lon = entry.findtext(f"{geo}lat"), entry.findtext(f"{geo}long")
        links = [x for x in entry.findall(f"{atom}link") if x.get("title") == "Bulletin"]
        area = entry.findtext(f"{atom}title", "Unknown").strip()
        alerts.append(
            make_alert(
                entry.findtext(f"{atom}id", "").strip(),
                f"Tsunami {category}",
                center,
                severity=category,
                headline=f"Tsunami {category} bulletin: {area}",
                description=clip(
                    "Information only: this bulletin is not a tsunami warning, advisory or watch. "
                    + summary
                    if category == "Information"
                    else summary
                ),
                area=area,
                lat=float(lat) if lat else None,
                lon=float(lon) if lon else None,
                issued_at=iso(issued),
                url=links[0].get("href") if links else "https://www.tsunami.gov/",
            )
        )
    return alerts


def parse_volcanoes(data: list[dict[str, Any]]) -> Alerts:
    return [
        make_alert(
            v["notice_identifier"],
            f"Volcano {v['alert_level'].title()}",
            v["obs_fullname"],
            severity=v["alert_level"],
            headline=f"{v['volcano_name']}: alert level {v['alert_level']}, "
            f"aviation color {v['color_code']}",
            area=v["volcano_name"],
            issued_at=iso(datetime.fromtimestamp(v["sent_unixtime"], UTC)),
            url=v.get("notice_url"),
            extra={"vnum": v["vnum"], "color_code": v["color_code"]},
        )
        for v in data
    ]


STORM_CLASS = {
    "HU": "Hurricane",
    "TS": "Tropical Storm",
    "TD": "Tropical Depression",
    "STS": "Subtropical Storm",
    "STD": "Subtropical Depression",
    "PTC": "Post-Tropical Cyclone",
    "PC": "Potential Tropical Cyclone",
}


def parse_storms(data: dict[str, Any]) -> Alerts:
    alerts = []
    for s in data["activeStorms"]:
        kind = STORM_CLASS.get(s["classification"], s["classification"])
        s_lat, s_lon = s["latitudeNumeric"], s["longitudeNumeric"]
        extra = {"classification": s["classification"], "wind_kt": s.get("intensity")}
        alerts.append(
            make_alert(
                # Include the class so a storm that strengthens alerts again.
                f"{s['id']}:{s['classification']}",
                kind,
                "National Hurricane Center",
                headline=f"{kind} {s['name']}: winds {s.get('intensity')} kt",
                area=f"Near {s_lat}, {s_lon}",
                lat=s_lat,
                lon=s_lon,
                issued_at=s.get("lastUpdate"),
                url=(s.get("publicAdvisory") or {}).get("url"),
                extra=extra,
            )
        )
    return alerts


def parse_space_weather(data: list[dict[str, Any]], now: datetime, hours: float) -> Alerts:
    """Drop cancelled, lapsed and superseded messages, which the feed keeps listing."""

    def when(text: str) -> datetime:
        return datetime.strptime(text.strip(), "%Y %b %d %H%M UTC").replace(tzinfo=UTC)

    def serials(pattern: str, message: str) -> list[str]:
        return re.findall(pattern + r":\s*(\d+)", message)

    items = sorted(data, key=lambda item: item["issue_datetime"], reverse=True)
    closed: set[tuple[str, str]] = set()
    seen_watches: set[str] = set()
    alerts = []
    for item in items:
        message = item["message"].replace("\r", "")
        code_found = re.search(r"Message Code:\s*(\w+)", message)
        code = code_found.group(1) if code_found else item["product_id"]
        for serial in serials("Cancel Serial Number", message) + serials(
            "(?:Extension to|Continuation of) Serial Number", message
        ):
            closed.add((code, serial))
        headline_found = re.search(
            r"^((?:EXTENDED |CONTINUED |CANCEL )?(?:WATCH|WARNING|ALERT|SUMMARY):.*)$",
            message,
            re.M,
        )
        headline = headline_found.group(1).strip() if headline_found else code
        serial = next(iter(serials(r"\nSerial Number", message)), "")
        issued = datetime.fromisoformat(item["issue_datetime"]).replace(tzinfo=UTC)
        valid = re.search(r"(?:Now Valid Until|Valid To):\s*(\d{4} \w{3} \d+ \d{4} UTC)", message)
        expires = when(valid.group(1)) if valid else None
        if (
            headline.startswith("CANCEL")
            or (code, serial) in closed
            or now - issued > timedelta(hours=hours)
            or (expires and expires < now)
        ):
            continue
        if headline.startswith("WATCH"):  # a newer watch supersedes older ones
            if code in seen_watches:
                continue
            seen_watches.add(code)
        scales = re.findall(r"\b([GRS][1-5])\b", message.split("NOAA Space Weather Scale desc")[0])
        scale = max(scales, key=lambda s: s[1], default=None)
        alerts.append(
            make_alert(
                f"swpc:{code}:{serial}",
                headline.split(":")[0].title(),
                "NOAA Space Weather Prediction Center",
                severity=scale,
                headline=headline,
                description=clip(message),
                area="Global",
                issued_at=iso(issued),
                expires_at=iso(expires),
                url="https://www.swpc.noaa.gov/products/alerts-watches-and-warnings",
                extra={"scale": scale},
            )
        )
    return alerts


def parse_drought(text: str, state: str) -> Alerts:
    lines = [line.split(",") for line in text.strip().splitlines()]
    if len(lines) < 2 or lines[0][0] != "MapDate":
        raise SourceError("no drought data returned")
    # Values are cumulative: D1 is the share of the state in D1 or worse.
    row = max(
        (dict(zip(lines[0], line, strict=True)) for line in lines[1:]), key=lambda r: r["MapDate"]
    )
    share = {level: float(row[level]) for level in ("D0", "D1", "D2", "D3", "D4")}
    worst = next((level for level in ("D4", "D3", "D2", "D1", "D0") if share[level] > 0), None)
    if worst is None:
        return []
    return [
        make_alert(
            f"usdm:{state}:{worst}:{row['MapDate']}",
            "Drought",
            "U.S. Drought Monitor",
            severity=worst,
            headline=f"{state}: {share['D1']:.0f}% of the state in drought (D1 or worse), "
            f"highest level {worst}",
            area=state,
            issued_at=row["ValidStart"] + "T00:00:00+00:00",
            expires_at=row["ValidEnd"] + "T23:59:59+00:00",
            url=f"https://droughtmonitor.unl.edu/CurrentMap/StateDroughtMonitor.aspx?{state}",
            extra={"percent_area": share},
        )
    ]


# --- tools -----------------------------------------------------------------


def nws_job(params: dict[str, str]):
    async def load(url: str) -> Alerts:
        return parse_nws((await fetch(url)).json())

    return (
        "National Weather Service",
        "https://api.weather.gov/alerts/active?" + urlencode(params, safe=","),
        load,
    )


def nws_area(lat: float | None, lon: float | None, state: str | None) -> dict[str, str]:
    if lat is not None and lon is not None:
        return {"point": f"{lat:.4f},{lon:.4f}"}
    if state:
        return {"area": state.upper()}
    raise ValueError("Give latitude and longitude, or a state.")


@mcp.tool()
async def get_weather_alerts(
    latitude: Lat | None = None, longitude: Lon | None = None, state: State | None = None
) -> dict[str, Any]:
    """Active NWS watches, warnings and advisories (tornado, flood, wind, winter, heat, ...).

    Give latitude and longitude for alerts covering that exact point, or a state for all of
    it. US only.
    """
    area = nws_area(latitude, longitude, state)
    scope = f"Only the point {area['point']}" if "point" in area else f"State of {area['area']}"
    return await collect(nws_job(area), scope=scope)


@mcp.tool()
async def get_earthquakes(
    latitude: Lat | None = None,
    longitude: Lon | None = None,
    radius_km: Radius = 100,
    min_magnitude: Annotated[float, Field(ge=0, le=10)] = 4.5,
    hours: Annotated[float, Field(gt=0, le=720)] = 24,
) -> dict[str, Any]:
    """Recent USGS earthquakes, newest first, up to 50. Omit coordinates for worldwide."""
    params: dict[str, Any] = {
        "format": "geojson",
        "minmagnitude": min_magnitude,
        "starttime": (datetime.now(UTC) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S"),
        "orderby": "time",
        "limit": 50,
    }
    if latitude is not None and longitude is not None:
        params |= {"latitude": latitude, "longitude": longitude, "maxradiuskm": radius_km}

    async def load(url: str) -> Alerts:
        return parse_quakes((await fetch(url)).json(), latitude, longitude)

    url = "https://earthquake.usgs.gov/fdsnws/event/1/query?" + urlencode(params)
    return await collect(
        ("USGS", url, load),
        scope=within(latitude, longitude, radius_km, "Worldwide"),
        note=f"Searched M{min_magnitude}+ over the past {hours:g} hours.",
    )


@mcp.tool()
async def get_wildfires(latitude: Lat, longitude: Lon, radius_km: Radius = 100) -> dict[str, Any]:
    """Uncontained wildfires (NIFC) within a radius, plus NWS fire weather alerts at the point."""
    params = {
        "where": "IncidentTypeCategory='WF' AND FireOutDateTime IS NULL",
        "geometry": f"{longitude},{latitude}",
        "geometryType": "esriGeometryPoint",
        "inSR": 4326,
        "outSR": 4326,
        "spatialRel": "esriSpatialRelIntersects",
        "distance": radius_km,
        "units": "esriSRUnit_Kilometer",
        "outFields": "IncidentName,IncidentSize,PercentContained,POOState,POOCounty,"
        "FireDiscoveryDateTime,ModifiedOnDateTime_dt,UniqueFireIdentifier",
        "orderByFields": "IncidentSize DESC",
        "resultRecordCount": 50,
        "f": "json",
    }

    async def load(url: str) -> Alerts:
        return parse_nifc((await fetch(url)).json(), latitude, longitude)

    return await collect(
        ("NIFC", f"{NIFC_URL}?{urlencode(params)}", load),
        nws_job(nws_area(latitude, longitude, None) | {"event": FIRE_EVENTS}),
        scope=within(latitude, longitude, radius_km, "")
        + "; fire weather alerts only for that point",
        note="New fires can take hours to appear. Follow local officials for evacuations.",
    )


@mcp.tool()
async def get_air_quality(latitude: Lat, longitude: Lon, radius_km: Radius = 50) -> dict[str, Any]:
    """Current observed AQI by reporting area from EPA AirNow, worst first. US only."""

    async def load(url: str) -> Alerts:
        return parse_airnow((await fetch(url)).text, latitude, longitude, radius_km)

    result = await collect(
        ("EPA AirNow", "https://files.airnowtech.org/airnow/today/reportingarea.dat", load),
        scope=within(latitude, longitude, radius_km, ""),
    )
    if result["status"] == "ok":
        if result["alerts"]:
            result["note"] = "Highest reading: " + result["alerts"][0]["headline"]
        else:
            result["status"] = "no_data"
            result["note"] = f"No AirNow area is reporting within {radius_km:g} km."
    return result


@mcp.tool()
async def get_tsunamis(latitude: Lat | None = None, longitude: Lon | None = None) -> dict[str, Any]:
    """Tsunami bulletins from both US warning centers (last 24h) and active NWS tsunami alerts.

    Information bulletins are not threats. With coordinates, NWS alerts are limited to that
    point; otherwise they are nationwide.
    """

    async def load(url: str) -> Alerts:
        return parse_tsunami((await fetch(url)).text, datetime.now(UTC))

    area = nws_area(latitude, longitude, None) if None not in (latitude, longitude) else {}
    base = "https://www.tsunami.gov/events/xml/"
    return await collect(
        ("National Tsunami Warning Center", base + "PAAQAtom.xml", load),
        ("Pacific Tsunami Warning Center", base + "PHEBAtom.xml", load),
        nws_job(area | {"event": TSUNAMI_EVENTS}),
        scope="Bulletins: all US coasts. NWS alerts: "
        + (f"only the point {area['point']}" if area else "nationwide"),
    )


@mcp.tool()
async def get_volcanoes(
    latitude: Lat | None = None, longitude: Lon | None = None, radius_km: Radius = 300
) -> dict[str, Any]:
    """US volcanoes above normal alert level (USGS).

    Omit coordinates for all US volcanoes. Give them only to ask about one place.
    """
    base = "https://volcanoes.usgs.gov/hans-public/api/volcano/"
    outside: Alerts = []

    async def load(url: str) -> Alerts:
        alerts = parse_volcanoes((await fetch(url)).json())
        places = await asyncio.gather(
            *(fetch(f"{base}getVolcano/{a['extra']['vnum']}") for a in alerts)
        )
        for alert, place in zip(alerts, (p.json() for p in places), strict=True):
            alert["lat"], alert["lon"] = place["latitude"], place["longitude"]
            alert["area"] = f"{place['volcano_name']}, {place['region']}"
        inside, outside[:] = split_by_distance(alerts, latitude, longitude, radius_km)
        return inside

    result = await collect(
        ("USGS Volcano Hazards Program", base + "getElevatedVolcanoes", load),
        scope=within(latitude, longitude, radius_km, "All US volcanoes"),
    )
    result["note"] = outside_note(outside)
    return result


@mcp.tool()
async def get_hurricanes(
    latitude: Lat | None = None, longitude: Lon | None = None, radius_km: Radius = 1500
) -> dict[str, Any]:
    """Active Atlantic and eastern/central Pacific tropical cyclones (NHC).

    Omit coordinates for all storms. Give them only to ask about one place. Local watches and
    warnings come from get_weather_alerts.
    """

    outside: Alerts = []

    async def load(url: str) -> Alerts:
        alerts = parse_storms((await fetch(url)).json())
        inside, outside[:] = split_by_distance(alerts, latitude, longitude, radius_km)
        return inside

    result = await collect(
        ("National Hurricane Center", "https://www.nhc.noaa.gov/CurrentStorms.json", load),
        scope=within(latitude, longitude, radius_km, "Atlantic and eastern/central Pacific"),
    )
    result["note"] = outside_note(outside)
    return result


@mcp.tool()
async def get_space_weather(
    hours: Annotated[float, Field(gt=0, le=720)] = 24,
) -> dict[str, Any]:
    """NOAA space weather watches, warnings and alerts still in force (G, S and R scales)."""

    async def load(url: str) -> Alerts:
        return parse_space_weather((await fetch(url)).json(), datetime.now(UTC), hours)

    return await collect(
        ("NOAA SWPC", "https://services.swpc.noaa.gov/products/alerts.json", load), scope="Global"
    )


@mcp.tool()
async def get_drought(state: State) -> dict[str, Any]:
    """Latest weekly U.S. Drought Monitor summary for a state (D0 to D4)."""
    state = state.upper()
    if state not in STATE_FIPS:
        raise ValueError(f"No drought data for '{state}'.")
    today = datetime.now(UTC)
    params = {
        "aoi": STATE_FIPS[state],
        "startdate": (today - timedelta(days=21)).strftime("%m/%d/%Y"),
        "enddate": today.strftime("%m/%d/%Y"),
        "statisticsType": 1,
    }

    async def load(url: str) -> Alerts:
        return parse_drought((await fetch(url)).text, state)

    url = (
        "https://usdmdataservices.unl.edu/api/StateStatistics/"
        "GetDroughtSeverityStatisticsByAreaPercent?" + urlencode(params, safe="/")
    )
    return await collect(("U.S. Drought Monitor", url, load), scope=f"State of {state}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Public hazard feeds MCP server")
    parser.add_argument("--http", action="store_true", help="streamable HTTP on 127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--demo", metavar="LAT,LON", help="print every feed for a point and exit")
    args = parser.parse_args()
    if args.demo:
        asyncio.run(demo(*(float(part) for part in args.demo.split(","))))
    elif args.http:
        mcp.settings.host, mcp.settings.port = "127.0.0.1", args.port
        mcp.run(transport="streamable-http")
    else:
        mcp.run(transport="stdio")


async def demo(lat: float, lon: float) -> None:
    for name, call in {
        "weather": get_weather_alerts(lat, lon),
        "earthquakes": get_earthquakes(lat, lon, 300, 2.5, 72),
        "wildfires": get_wildfires(lat, lon, 300),
        "air quality": get_air_quality(lat, lon, 50),
        "tsunamis": get_tsunamis(lat, lon),
        "volcanoes": get_volcanoes(),
        "hurricanes": get_hurricanes(),
        "space weather": get_space_weather(72),
        "drought": get_drought("CA"),
    }.items():
        print(json.dumps({name: await call}, indent=1))


if __name__ == "__main__":
    main()
