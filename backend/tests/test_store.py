from datetime import timedelta

from conftest import nws_item

from hazard_agent.models import CheckResult, Hazard
from hazard_agent.normalize import to_alert
from hazard_agent.store import Store


def test_dedupe_key(tmp_path):
    store = Store(tmp_path / "x.db")
    alert = to_alert(Hazard.SEVERE_WEATHER, nws_item())
    assert store.is_new("Home", alert)
    store.record("Home", alert, "digest")
    assert not Store(tmp_path / "x.db").is_new("Home", alert)  # survives a restart
    assert store.is_new("Cabin", alert)
    extended = alert.model_copy(update={"expires_at": alert.expires_at + timedelta(hours=1)})
    assert store.is_new("Home", extended)


def test_alert_without_expiry(tmp_path):
    store = Store(tmp_path / "x.db")
    alert = to_alert(Hazard.EARTHQUAKE, nws_item(expires_at=None))
    store.record("Home", alert, "notify")
    store.record("Home", alert, "notify")
    assert not store.is_new("Home", alert)
    assert len(store.history()) == 1


def test_latest_check_replaces_the_previous_one(tmp_path):
    store = Store(tmp_path / "x.db")
    for status in ("error", "ok"):
        store.save_check(CheckResult(location="Home", hazard=Hazard.WILDFIRE, status=status))
    assert [c.status for c in store.latest_checks()] == ["ok"]
