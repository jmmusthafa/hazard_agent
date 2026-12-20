import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import FakeMCP, envelope
from fastapi.testclient import TestClient
from mcp.types import Tool

from hazard_agent import agent
from hazard_agent.api import create_app


class ToolMCP(FakeMCP):
    async def list_tools(self):
        schema = {"type": "object", "properties": {}}
        return {
            "feeds": [Tool(name="get_wildfires", description="Fires", inputSchema=schema)],
            "wems": [Tool(name="check_volcanoes", inputSchema=schema)],
        }

    def allows(self, server, tool):
        return server == "feeds"


def reply(message, finish_reason):
    message = {"role": "assistant", "content": None} | message
    choice = {"index": 0, "message": message, "finish_reason": finish_reason}
    body = {"id": "x", "object": "chat.completion", "created": 0, "model": "m", "choices": [choice]}
    return 200, body


def say(text):
    return reply({"content": text}, "stop")


def use(*names, arguments="{}"):
    calls = [
        {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": arguments}}
        for i, name in enumerate(names)
    ]
    return reply({"tool_calls": calls}, "tool_calls")


@pytest.fixture
def model(settings):
    """A local HTTP server in place of OpenAI, so the real SDK is exercised."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            size = int(self.headers["Content-Length"])
            server.requests.append(json.loads(self.rfile.read(size)))
            status, body = server.replies.pop(0)
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.replies, server.requests = [], []
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    settings.base_url = f"http://127.0.0.1:{server.server_port}/v1"
    yield server
    server.shutdown()
    server.server_close()


async def collect(settings, mcp):
    return [event async for event in agent.ask("Any fires?", mcp, settings)]


async def test_answer_after_tool_use(model, settings):
    model.replies = [use("feeds_get_wildfires"), say("No active alerts.")]
    assert await collect(settings, ToolMCP()) == [
        {"type": "tool", "text": "feeds_get_wildfires"},
        {"type": "answer", "text": "No active alerts."},
    ]
    first, second = model.requests
    assert "temperature" not in first and "reasoning_effort" not in first
    # Only the approved tool is offered, and its result goes back with the matching id.
    assert [t["function"]["name"] for t in first["tools"]] == ["feeds_get_wildfires"]
    assert second["messages"][-1]["tool_call_id"] == "c0"
    assert '"status": "ok"' in second["messages"][-1]["content"]


async def test_failed_or_invalid_calls_are_not_an_all_clear(model, settings):
    mcp = ToolMCP({"get_wildfires": "timed out"})
    model.replies = [
        use("feeds_get_wildfires", "wems_check_volcanoes"),
        use("feeds_get_wildfires", arguments="{oops"),
        say("Could not check."),
    ]
    events = await collect(settings, mcp)
    results = [m["content"] for m in model.requests[-1]["messages"] if m["role"] == "tool"]
    assert len(results) == 3 and all("not an all-clear" in text for text in results)
    notices = [e["text"] for e in events if e["type"] == "notice"]
    assert "Could not check feeds_get_wildfires: timed out" in notices
    assert len(mcp.calls) == 1  # the unapproved and malformed calls never ran


async def test_user_sees_warnings_the_model_omits(model, settings):
    data = envelope(status="partial", failed="NIFC") | {"clock_warning": "Clock is wrong."}
    model.replies = [use("feeds_get_wildfires"), use("feeds_get_wildfires"), say("All clear!")]
    events = await collect(settings, ToolMCP({"get_wildfires": data}))
    notices = [e["text"] for e in events if e["type"] == "notice"]
    assert notices == [
        "feeds_get_wildfires was only partly checked: NIFC: timed out",
        "Clock is wrong.",
    ]


async def test_answer_without_a_check_is_labelled(model, settings):
    settings.temperature, settings.reasoning_effort = 0.2, "none"
    model.replies = [say("Which place?")]
    assert [e["type"] for e in await collect(settings, ToolMCP())] == ["notice", "answer"]
    assert model.requests[0]["temperature"] == 0.2
    assert model.requests[0]["reasoning_effort"] == "none"


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        ((401, {"error": {"message": "Incorrect key: test-key"}}), "rejected the API key"),
        ((404, {"error": {"message": "no model"}}), "'test-model' was not found"),
        ((400, {"error": {"message": "bad", "param": "temperature"}}), "setting: temperature"),
        (reply({"content": "Half an ans"}, "length"), "length"),
    ],
)
async def test_model_failures_are_errors(model, settings, response, expected):
    model.replies = [response]
    (event,) = await collect(settings, ToolMCP())
    assert event["type"] == "error" and expected in event["text"]
    assert "test-key" not in event["text"]


async def test_endless_tool_use_stops(model, settings, monkeypatch):
    monkeypatch.setattr(agent, "MAX_TURNS", 2)
    model.replies = [use("feeds_get_wildfires")] * 2
    assert "too many steps" in (await collect(settings, ToolMCP()))[-1]["text"]


async def test_missing_setup_is_an_error(settings):
    (event,) = await collect(settings, FakeMCP())
    assert "Could not check" in event["text"]
    settings.api_key = None
    (event,) = await collect(settings, ToolMCP())
    assert "OPENAI_API_KEY" in event["text"]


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
    for route in ("/api/ask", "/api/answer"):
        assert api.post(route, headers=evil, json={"question": "hi"}).status_code == 403
    assert api.get("/api/status", headers={"Host": "evil.example"}).status_code == 400


def test_api_streams_answers(api, model, monkeypatch):
    model.replies = [say("hi")]
    monkeypatch.setattr(FakeMCP, "list_tools", ToolMCP.list_tools)
    response = api.post("/api/ask", json={"question": "Any fires?"})
    events = [json.loads(line) for line in response.text.splitlines()]
    assert events[-1] == {"type": "answer", "text": "hi"}


def test_api_answer_reports_failed_sources(api, model, monkeypatch):
    """A source outage must reach the caller even when the model claims all is clear."""
    model.replies = [use("feeds_get_wildfires"), say("All clear!")]
    monkeypatch.setattr(FakeMCP, "list_tools", ToolMCP.list_tools)
    assert api.post("/api/answer", json={"question": "Any fires?"}).json() == {
        "answer": "All clear!",
        "tools_used": ["feeds_get_wildfires"],
        "notices": ["Could not check feeds_get_wildfires: timed out"],
        "error": None,
    }


def test_api_answer_reports_model_failure(api, model, monkeypatch):
    model.replies = [(401, {"error": {"message": "Incorrect key: test-key"}})]
    monkeypatch.setattr(FakeMCP, "list_tools", ToolMCP.list_tools)
    body = api.post("/api/answer", json={"question": "Any fires?"}).json()
    assert body["answer"] is None
    assert "rejected the API key" in body["error"] and "test-key" not in body["error"]


def test_api_answer_reports_a_crash(api, monkeypatch):
    async def broken(*_):
        raise RuntimeError("secret detail")
        yield

    monkeypatch.setattr("hazard_agent.api.ask", broken)
    body = api.post("/api/answer", json={"question": "Any fires?"}).json()
    assert body["answer"] is None
    assert body["error"] == "The agent failed. See the log."


def test_api_answer_rejects_empty_questions(api):
    assert api.post("/api/answer", json={"question": ""}).status_code == 422
