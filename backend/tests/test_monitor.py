import httpx
import pytest
from conftest import FakeMCP, envelope, nws_item

from hazard_agent import notify
from hazard_agent.models import Hazard
from hazard_agent.monitor import Monitor, fire_summary, tool_call
from hazard_agent.notify import Notifier
from hazard_agent.store import Store


def make(tmp_path, watchlist, replies=None):
    mcp = FakeMCP(replies)
    store = Store(tmp_path / "hazard.db")
    return mcp, store, Monitor(mcp, watchlist, store, Notifier(watchlist.notify))


async def test_routes_by_severity_and_dedupes(tmp_path, watchlist, capsys):
    tornado = nws_item("Tornado Warning", "Extreme", id="nws-2")
    replies = {"get_weather_alerts": envelope(nws_item(), tornado)}
    _, store, monitor = make(tmp_path, watchlist, replies)

    await monitor.poll_once()
    out, digest = capsys.readouterr().out, watchlist.notify.digest_file.read_text()
    assert "[EXTREME] Home: Tornado Warning" in out and "call 911" in out
    assert "Advice: Secure loose objects." in out
    assert "Wind Advisory" not in out.split("Tornado")[0]
    assert "[ADVISORY] Home: Wind Advisory" in digest and "[EXTREME]" not in digest
    assert {row["routed_to"] for row in store.history()} == {"notify", "digest"}

    await monitor.poll_once()
    assert capsys.readouterr().out == ""
    assert watchlist.notify.digest_file.read_text() == digest


async def test_same_alert_from_two_tools_notifies_once(tmp_path, watchlist, capsys):
    flag = envelope(nws_item("Red Flag Warning", "Severe"))
    replies = {"get_weather_alerts": flag, "get_wildfires": flag}
    _, _, monitor = make(tmp_path, watchlist, replies)
    await monitor.poll_once()
    assert capsys.readouterr().out.count("Red Flag Warning") == 1


async def test_failed_source_does_not_stop_others(tmp_path, watchlist):
    replies = {"get_wildfires": "timed out", "get_weather_alerts": envelope(nws_item())}
    _, store, monitor = make(tmp_path, watchlist, replies)
    results = {r.hazard: r for r in await monitor.poll_once()}
    assert results[Hazard.WILDFIRE].summary == "Could not check: timed out"
    assert results[Hazard.SEVERE_WEATHER].alerts
    summary = fire_summary(watchlist.locations[0], list(results.values()))
    assert "wildfire: Could not check" in summary
    assert len(store.latest_checks()) == 4


async def test_crash_in_one_check_is_contained(tmp_path, watchlist, monkeypatch):
    mcp, _, monitor = make(tmp_path, watchlist)

    async def boom(*_):
        raise RuntimeError

    monkeypatch.setattr(mcp, "call", boom)
    assert {r.status for r in await monitor.poll_once()} == {"error"}


async def test_failed_webhook_is_retried(tmp_path, watchlist, monkeypatch):
    codes = [500, 200]
    sent = []

    def handler(request):
        sent.append(request)
        return httpx.Response(codes[len(sent) - 1])

    real = httpx.AsyncClient
    monkeypatch.setattr(
        notify.httpx,
        "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(handler), **kw),
    )
    watchlist.notify.webhook_url = "https://example.test/hook"
    replies = {"get_weather_alerts": envelope(nws_item("Tornado Warning", "Extreme"))}
    _, store, monitor = make(tmp_path, watchlist, replies)
    await monitor.poll_once()
    assert store.history() == []
    await monitor.poll_once()
    await monitor.poll_once()
    assert len(sent) == 2 and len(store.history()) == 1


@pytest.mark.parametrize("hazard", list(Hazard))
def test_every_hazard_has_a_tool(hazard, watchlist):
    tool, args = tool_call(watchlist.locations[0], hazard, watchlist)
    assert tool.startswith("get_") and None not in args.values()


def test_feed_text_cannot_forge_lines():
    assert notify._one_line("Calm\n[EXTREME] fake\x1b[2J") == "Calm [EXTREME] fake [2J"
