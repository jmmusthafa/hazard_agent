"""SQLite history, dedupe and latest check results."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .models import Alert, CheckResult

# The dedupe key includes the location: one alert can matter to two places.
SCHEMA = """
CREATE TABLE IF NOT EXISTS alerts (
    location   TEXT NOT NULL,
    alert_id   TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    routed_to  TEXT NOT NULL,
    body       TEXT NOT NULL,
    PRIMARY KEY (location, alert_id, expires_at)
);
CREATE INDEX IF NOT EXISTS alerts_by_time ON alerts (first_seen);
CREATE TABLE IF NOT EXISTS checks (
    location TEXT NOT NULL,
    hazard   TEXT NOT NULL,
    body     TEXT NOT NULL,
    PRIMARY KEY (location, hazard)
);
"""


def _expiry(alert: Alert) -> str:
    return alert.expires_at.astimezone(UTC).isoformat() if alert.expires_at else ""


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._path = path
        with self._db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self._path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def is_new(self, location: str, alert: Alert) -> bool:
        with self._db() as db:
            row = db.execute(
                "SELECT 1 FROM alerts WHERE location=? AND alert_id=? AND expires_at=?",
                (location, alert.id, _expiry(alert)),
            ).fetchone()
        return row is None

    def record(self, location: str, alert: Alert, routed_to: str) -> None:
        now = datetime.now(UTC).isoformat()
        with self._db() as db:
            db.execute(
                "INSERT OR IGNORE INTO alerts VALUES (?, ?, ?, ?, ?, ?)",
                (location, alert.id, _expiry(alert), now, routed_to, alert.model_dump_json()),
            )

    def history(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._db() as db:
            rows = db.execute(
                "SELECT location, first_seen, routed_to, body FROM alerts "
                "ORDER BY first_seen DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {
                "location": location,
                "first_seen": first_seen,
                "routed_to": routed_to,
                "alert": Alert.model_validate_json(body),
            }
            for location, first_seen, routed_to, body in rows
        ]

    def save_check(self, result: CheckResult) -> None:
        with self._db() as db:
            db.execute(
                "INSERT OR REPLACE INTO checks VALUES (?, ?, ?)",
                (result.location, result.hazard.value, result.model_dump_json()),
            )

    def latest_checks(self) -> list[CheckResult]:
        with self._db() as db:
            rows = db.execute("SELECT body FROM checks").fetchall()
        return [CheckResult.model_validate_json(body) for (body,) in rows]
