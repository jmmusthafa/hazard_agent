"""Real client against a real child process that crashes or hangs."""

import sys
from pathlib import Path

import pytest

from hazard_agent import mcp_client
from hazard_agent.mcp_client import HazardMCP, ServerSpec

FLAKY = str(Path(__file__).parent / "fixtures" / "flaky_server.py")


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(mcp_client, "_server_python", lambda: Path(sys.executable))
    monkeypatch.setattr(mcp_client, "BACKOFF", 0.01)


async def test_call_and_allowlist():
    spec = ServerSpec("flaky", script=FLAKY, allowed=frozenset({"fine"}))
    async with HazardMCP([spec]) as mcp:
        assert (await mcp.call("flaky", "fine", {})).ok
        blocked = await mcp.call("flaky", "crash", {})
        assert not blocked.ok and "not an approved tool" in blocked.error


async def test_killed_server_is_an_error_then_recovers():
    async with HazardMCP([ServerSpec("flaky", script=FLAKY)]) as mcp:
        dead = await mcp.call("flaky", "crash", {})
        assert not dead.ok and "flaky" in dead.error
        assert (await mcp.call("flaky", "fine", {})).ok


async def test_reconnects_within_one_call(tmp_path):
    async with HazardMCP([ServerSpec("flaky", script=FLAKY)]) as mcp:
        assert (await mcp.call("flaky", "crash_once", {"marker": str(tmp_path / "m")})).ok


async def test_hang_times_out(monkeypatch):
    monkeypatch.setattr(mcp_client, "CALL_TIMEOUT", 0.3)
    monkeypatch.setattr(mcp_client, "RETRIES", 0)
    async with HazardMCP([ServerSpec("flaky", script=FLAKY)]) as mcp:
        assert not (await mcp.call("flaky", "hang", {})).ok


async def test_bad_arguments_are_reported():
    async with HazardMCP([ServerSpec("flaky", script=FLAKY)]) as mcp:
        assert "marker" in (await mcp.call("flaky", "crash_once", {})).error


async def test_server_that_cannot_start():
    async with HazardMCP([ServerSpec("gone", script="no_such_file.py")]) as mcp:
        assert not (await mcp.call("gone", "fine", {})).ok
        assert isinstance((await mcp.list_tools())["gone"], str)
