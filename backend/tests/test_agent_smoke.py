import json

import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, ToolUseBlock
from conftest import FakeMCP
from fastapi.testclient import TestClient
from mcp.types import Tool

from hazard_agent import agent
from hazard_agent.api import create_app
from hazard_agent.mcp_client import ToolOutcome


class ToolMCP(FakeMCP):
    async def list_tools(self):
        schema = {"type": "object", "properties": {}}
        return {
            "feeds": [Tool(name="get_wildfires", description="Fires", inputSchema=schema)],
            "wems": [Tool(name="check_volcanoes", inputSchema=schema)],
        }

    def allows(self, server, tool):
        return server == "feeds"


def result(**fields):
    base = {"subtype": "success", "duration_ms": 1, "duration_api_ms": 1, "is_error": False}
    return ResultMessage(**base | {"num_turns": 1, "session_id": "s"} | fields)


def use_messages(monkeypatch, *messages):
    async def fake_query(*, prompt, options):
        for message in messages:
            yield message

    monkeypatch.setattr(agent, "query", fake_query)


async def collect(settings, mcp):
    return [event async for event in agent.ask("Any fires?", mcp, settings)]


async def test_answer_after_tool_use(monkeypatch, settings):
    use = ToolUseBlock(id="1", name="mcp__hazard__feeds_get_wildfires", input={})
    use_messages(
        monkeypatch, AssistantMessage(content=[use], model="m"), result(result="No active alerts.")
    )
    assert await collect(settings, ToolMCP()) == [
        {"type": "tool", "text": "feeds_get_wildfires"},
        {"type": "answer", "text": "No active alerts."},
    ]


async def test_answer_without_a_check_is_labelled(monkeypatch, settings):
    use_messages(monkeypatch, result(result="Which place?"))
    assert [e["type"] for e in await collect(settings, ToolMCP())] == ["notice", "answer"]


async def test_failures_are_errors(monkeypatch, settings):
    use_messages(monkeypatch, result(is_error=True, result="Not logged in"))
    (event,) = await collect(settings, ToolMCP())
    assert event["type"] == "error" and "ANTHROPIC_API_KEY" in event["text"]
    (event,) = await collect(settings, FakeMCP())
    assert "Could not check" in event["text"]
    settings.model = None
    (event,) = await collect(settings, ToolMCP())
    assert "HAZARD_AGENT_MODEL" in event["text"]


async def test_agent_has_only_approved_hazard_tools():
    tools = await agent.build_tools(ToolMCP())
    options = agent.build_options(tools, "m")
    assert options.tools == [] and options.setting_sources == []
    assert options.allowed_tools == ["mcp__hazard__feeds_get_wildfires"]
    assert options.strict_mcp_config and options.permission_mode == "dontAsk"


def test_failed_tool_tells_the_model_it_was_not_checked():
    reply = agent.to_tool_result(ToolOutcome(False, error="timed out"))
    assert reply["is_error"] and "not an all-clear" in reply["content"][0]["text"]


@pytest.fixture
def api(settings):
    replies = {"get_wildfires": "timed out"}
    with TestClient(create_app(settings, FakeMCP(replies)), base_url="http://127.0.0.1") as client:
        yield client


def test_api_check_and_status(api):
    assert api.get("/api/status").json()["locations"][0]["checks"] == []
    body = api.post("/api/check").json()
    checks = {c["hazard"]: c for c in body["locations"][0]["checks"]}
    assert checks["wildfire"]["summary"] == "Could not check: timed out"
    assert checks["earthquake"]["status"] == "ok"
    assert api.get("/api/status").json() == body


def test_api_rejects_other_sites(api):
    evil = {"Origin": "https://evil.example"}
    assert api.post("/api/check", headers=evil).status_code == 403
    assert api.post("/api/ask", headers=evil, json={"question": "hi"}).status_code == 403
    assert api.get("/api/status", headers={"Host": "evil.example"}).status_code == 400


def test_api_streams_answers(api, monkeypatch):
    use_messages(monkeypatch, result(result="hi"))
    monkeypatch.setattr(FakeMCP, "list_tools", ToolMCP.list_tools)
    response = api.post("/api/ask", json={"question": "Any fires?"})
    events = [json.loads(line) for line in response.text.splitlines()]
    assert events[-1] == {"type": "answer", "text": "hi"}
