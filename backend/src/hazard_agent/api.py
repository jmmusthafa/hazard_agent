"""FastAPI app for the dashboard. For this machine only: it has no login."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .agent import ask
from .config import Settings
from .mcp_client import HazardMCP
from .models import CheckResult
from .monitor import Monitor, fire_summary
from .notify import Notifier
from .store import Store

log = logging.getLogger(__name__)


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


def status_body(settings: Settings, checks: list[CheckResult]) -> dict[str, Any]:
    by_key = {(c.location, c.hazard): c for c in checks}
    locations = []
    for place in settings.watchlist.locations:
        mine = [by_key[key] for h in place.hazards if (key := (place.name, h)) in by_key]
        locations.append(
            place.model_dump(mode="json")
            | {
                "fire_summary": fire_summary(place, mine),
                "checks": [
                    c.model_dump(mode="json", exclude={"alerts": {"__all__": {"raw"}}})
                    | {"summary": c.summary}
                    for c in mine
                ],
            }
        )
    return {
        "poll_interval_minutes": settings.watchlist.poll_interval_minutes,
        "watching": settings.watch_enabled,
        "clock_warning": next((c.clock_warning for c in checks if c.clock_warning), None),
        "locations": locations,
    }


def create_app(settings: Settings, mcp: HazardMCP) -> FastAPI:
    store = Store(settings.db_path)
    monitor = Monitor(mcp, settings.watchlist, store, Notifier(settings.watchlist.notify))

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        async with mcp:
            watcher = asyncio.create_task(monitor.run_forever()) if settings.watch_enabled else None
            yield
            if watcher:
                watcher.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await watcher

    def check_origin(request: Request) -> None:
        """Stop other websites from triggering polls or paid questions."""
        origin = request.headers.get("origin")
        if origin and origin not in settings.cors_origins:
            raise HTTPException(403, "Origin not allowed")

    app = FastAPI(title="Hazard agent", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/status")
    async def status() -> dict[str, Any]:
        """Latest saved result for every watched hazard."""
        return status_body(settings, store.latest_checks())

    @app.post("/api/check", dependencies=[Depends(check_origin)])
    async def check() -> dict[str, Any]:
        """Poll the whole watchlist now."""
        return status_body(settings, await monitor.poll_once())

    @app.get("/api/history")
    async def history(limit: Annotated[int, Query(ge=1, le=500)] = 50) -> list[dict[str, Any]]:
        """Alerts already delivered, newest first."""
        return [
            row | {"alert": row["alert"].model_dump(mode="json", exclude={"raw"})}
            for row in store.history(limit)
        ]

    @app.get("/api/tools")
    async def tools() -> dict[str, Any]:
        """Tools per MCP server, and whether the agent may call them."""

        def describe(server: str, found: Any) -> dict[str, Any]:
            if isinstance(found, str):
                return {"error": found, "tools": []}
            rows = [
                {
                    "name": t.name,
                    "description": t.description,
                    "allowed": mcp.allows(server, t.name),
                }
                for t in found
            ]
            return {"error": None, "tools": rows}

        return {name: describe(name, found) for name, found in (await mcp.list_tools()).items()}

    @app.post("/api/ask", dependencies=[Depends(check_origin)])
    async def ask_question(body: Question) -> StreamingResponse:
        """Newline-delimited JSON events, so the page can show progress."""

        async def events() -> AsyncIterator[str]:
            try:
                async for event in ask(body.question, mcp, settings):
                    yield json.dumps(event) + "\n"
            except Exception:
                log.exception("Question failed")
                yield json.dumps({"type": "error", "text": "The agent failed. See the log."}) + "\n"

        return StreamingResponse(events(), media_type="application/x-ndjson")

    @app.post("/api/answer", dependencies=[Depends(check_origin)])
    async def answer_question(body: Question) -> dict[str, Any]:
        """Same as /api/ask, but one JSON object, for callers that cannot read a stream."""
        result: dict[str, Any] = {"answer": None, "tools_used": [], "notices": [], "error": None}
        try:
            async for event in ask(body.question, mcp, settings):
                kind, text = event.get("type"), event.get("text")
                if kind == "answer":
                    result["answer"] = text
                elif kind == "tool":
                    result["tools_used"].append(text)
                elif kind == "notice":
                    result["notices"].append(text)
                elif kind == "error":
                    result["error"] = text
        except Exception:
            log.exception("Question failed")
            result["error"] = "The agent failed. See the log."
        return result

    return app
