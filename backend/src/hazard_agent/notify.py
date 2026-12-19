"""Deliver alerts to the console, a digest file and an optional webhook."""

from __future__ import annotations

import logging
from datetime import datetime

import httpx

from .config import Notify
from .models import Alert, Severity

log = logging.getLogger(__name__)


def _time(value: datetime | None) -> str:
    return value.astimezone().strftime("%a %b %d %H:%M") if value else "not stated"


def _one_line(text: str) -> str:
    """Feed text is untrusted: keep it to one printable line."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())


def precaution(alert: Alert) -> str | None:
    """First sentence of the issuer's own instructions."""
    sentence, more, _ = _one_line(alert.instruction).partition(". ")
    return sentence + ("." if more else "") if sentence else None


def format_alert(location: str, alert: Alert) -> str:
    lines = [
        f"[{alert.severity.upper()}] {location}: {_one_line(alert.headline)}",
        f"  Area: {_one_line(alert.area) or 'not stated'}",
        f"  Issued: {_time(alert.issued_at)} | Expires: {_time(alert.expires_at)} "
        f"| Source: {alert.source}",
    ]
    if advice := precaution(alert):
        lines.append(f"  Advice: {advice}")
    if alert.severity is Severity.EXTREME:
        lines.append("  Follow NWS and local emergency officials. In an emergency call 911.")
    return "\n".join(lines)


class Notifier:
    def __init__(self, config: Notify):
        self._config = config

    async def send_now(self, location: str, alert: Alert) -> bool:
        """Return True once delivered. A failed webhook is retried on the next poll."""
        text = format_alert(location, alert)
        if self._config.console:
            print(text, flush=True)
        if not self._config.webhook_url:
            return True
        payload = {
            "location": location,
            "text": text,
            "alert": alert.model_dump(mode="json", exclude={"raw"}),
        }
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                (await client.post(self._config.webhook_url, json=payload)).raise_for_status()
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            # The URL can hold a secret, so log only the kind of failure.
            log.error("Webhook delivery failed: %s", type(exc).__name__)
            return False
        return True

    def add_to_digest(self, location: str, alert: Alert) -> None:
        self._append(format_alert(location, alert))

    def add_summary(self, location: str, text: str) -> None:
        self._append(f"{location} fire summary: {_one_line(text)}")

    def _append(self, text: str) -> None:
        path = self._config.digest_file
        path.parent.mkdir(parents=True, exist_ok=True)
        current = path.read_text(encoding="utf-8") if path.exists() else "# Hazard digest\n"
        day = datetime.now().strftime("## %Y-%m-%d")
        heading = "" if day in current.splitlines() else f"\n{day}\n"
        with path.open("w", encoding="utf-8") as file:
            file.write(f"{current}{heading}\n- {text}\n")
