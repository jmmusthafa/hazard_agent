"""Connect to the local MCP servers and call tools with timeouts and retries.

A failed call returns an outcome with ok=False. It never raises and never looks like an
empty result, so callers cannot mistake an outage for "no alerts".
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass, field
from datetime import timedelta
from functools import cache
from pathlib import Path
from typing import Any, TextIO

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamablehttp_client
from mcp.types import Tool

from .config import MCP_DIR, Settings

log = logging.getLogger(__name__)

CALL_TIMEOUT = 20.0
CONNECT_TIMEOUT = 30.0
RETRIES = 2
BACKOFF = 1.0


@dataclass(frozen=True)
class ServerSpec:
    name: str
    script: str = ""
    url: str | None = None
    # None allows every tool. Otherwise only these may be called.
    allowed: frozenset[str] | None = None

    def allows(self, tool: str) -> bool:
        return self.allowed is None or tool in self.allowed


def default_servers(settings: Settings) -> list[ServerSpec]:
    return [
        ServerSpec("feeds", script="hazard_feeds.py", url=settings.feeds_url),
        # See mcp-server/docs/server-review.md for why only these two.
        ServerSpec(
            "wems",
            script="run_wems.py",
            allowed=frozenset({"check_solar", "check_earthquakes"}),
        ),
    ]


@dataclass
class ToolOutcome:
    ok: bool
    text: str = ""
    data: dict[str, Any] | None = None
    error: str | None = None


@dataclass
class _Connection:
    """Owns one session. MCP sessions must be opened and closed by the same task."""

    spec: ServerSpec
    session: ClientSession | None = None
    task: asyncio.Task | None = None
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def get(self) -> ClientSession:
        async with self.lock:
            if self.session and self.task and not self.task.done():
                return self.session
            await self._shutdown()
            self.stop = asyncio.Event()
            ready: asyncio.Future[ClientSession] = asyncio.get_running_loop().create_future()
            self.task = asyncio.create_task(self._run(ready, self.stop))
            try:
                self.session = await asyncio.wait_for(ready, CONNECT_TIMEOUT)
            except BaseException:
                await self._shutdown()
                raise
            return self.session

    async def drop(self, session: ClientSession | None = None) -> None:
        """Close the connection, unless another caller already replaced `session`."""
        async with self.lock:
            if session is None or session is self.session:
                await self._shutdown()

    async def _shutdown(self) -> None:
        self.session = None
        task, self.task = self.task, None
        if task is None:
            return
        self.stop.set()
        done, _ = await asyncio.wait({task}, timeout=5)
        if not done:
            task.cancel()
            await asyncio.wait({task}, timeout=5)

    async def _run(self, ready: asyncio.Future[ClientSession], stop: asyncio.Event) -> None:
        try:
            async with self._transport() as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    await session.initialize()
                    if not ready.done():
                        ready.set_result(session)
                    await stop.wait()
        except Exception as exc:
            if not ready.done():
                ready.set_exception(ConnectionError(f"could not start: {_reason(exc)}"))
            else:
                log.warning("MCP server %s: connection closed: %s", self.spec.name, _reason(exc))

    def _transport(self):
        if self.spec.url:
            return streamablehttp_client(self.spec.url)
        # The SDK passes only a few safe variables to the child, so our API key stays here.
        return stdio_client(
            StdioServerParameters(
                command=str(_server_python()),
                args=[str(MCP_DIR / self.spec.script)],
                cwd=str(MCP_DIR),
            ),
            errlog=_null_stream(),
        )


def _server_python() -> Path:
    python = MCP_DIR / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.exists():
        raise FileNotFoundError("mcp-server is not installed; run 'uv sync' in mcp-server/")
    return python


@cache
def _null_stream() -> TextIO:
    return open(os.devnull, "w")


def _reason(exc: BaseException) -> str:
    while isinstance(exc, BaseExceptionGroup):
        exc = exc.exceptions[0]
    return str(exc) or type(exc).__name__


class HazardMCP:
    """Client for all configured servers. Connects on first use and reconnects on failure."""

    def __init__(self, servers: list[ServerSpec]):
        self._connections = {spec.name: _Connection(spec) for spec in servers}

    async def __aenter__(self) -> HazardMCP:
        return self

    async def __aexit__(self, *_: object) -> None:
        await asyncio.gather(*(c.drop() for c in self._connections.values()))

    async def list_tools(self) -> dict[str, list[Tool] | str]:
        """Tools per server, or an error message for a server that cannot be reached."""

        async def one(conn: _Connection) -> list[Tool] | str:
            error = ""
            for _ in range(2):  # the first try may find a connection that has since died
                session = None
                try:
                    session = await conn.get()
                    return (await asyncio.wait_for(session.list_tools(), CALL_TIMEOUT)).tools
                except Exception as exc:
                    error = _reason(exc)
                    await conn.drop(session)
            return error

        found = await asyncio.gather(*(one(c) for c in self._connections.values()))
        return dict(zip(self._connections, found, strict=True))

    def allows(self, server: str, tool: str) -> bool:
        return self._connections[server].spec.allows(tool)

    async def call(self, server: str, tool: str, args: dict[str, Any]) -> ToolOutcome:
        conn = self._connections[server]
        if not conn.spec.allows(tool):
            return ToolOutcome(False, error=f"{tool} is not an approved tool")
        outcome = ToolOutcome(False, error="not attempted")
        for attempt in range(RETRIES + 1):
            if attempt:
                await asyncio.sleep(BACKOFF * 2 ** (attempt - 1))
            session = None
            try:
                session = await conn.get()
                result = await session.call_tool(
                    tool, args, read_timeout_seconds=timedelta(seconds=CALL_TIMEOUT)
                )
            except Exception as exc:
                outcome = ToolOutcome(False, error=f"MCP server '{server}': {_reason(exc)}")
                await conn.drop(session)
            else:
                text = "\n".join(c.text for c in result.content if c.type == "text")
                if result.isError:  # bad arguments: retrying cannot help
                    return ToolOutcome(False, text=text, error=text or "tool error")
                outcome = interpret(text)
                if outcome.ok:
                    return outcome
            log.warning("%s.%s attempt %d: %s", server, tool, attempt + 1, outcome.error)
        return outcome


def interpret(text: str) -> ToolOutcome:
    """Find failures that a tool reported inside a normal-looking result."""
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict) and "status" in data:
        if data["status"] == "error":
            errors = [f"{s['name']}: {s['error']}" for s in data.get("sources", [])]
            return ToolOutcome(False, text, data, "; ".join(errors) or "source unavailable")
        return ToolOutcome(True, text, data)
    if not text.strip():
        return ToolOutcome(False, error="empty response")
    if text.lstrip().startswith(("❌", "🔒", "🚫")):  # WEMS error, paywall, rate limit
        return ToolOutcome(False, text, error=text.strip().splitlines()[0])
    return ToolOutcome(True, text)
