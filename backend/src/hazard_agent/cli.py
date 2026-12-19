"""Command line: hazard ask | watch | tools | serve."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys

from .agent import ask
from .config import Settings, load_settings
from .mcp_client import HazardMCP, default_servers
from .monitor import Monitor, fire_summary
from .notify import Notifier
from .store import Store


async def run_ask(settings: Settings, question: str) -> int:
    failed = False
    async with HazardMCP(default_servers(settings)) as mcp:
        async for event in ask(question, mcp, settings):
            if event["type"] == "answer":
                print(event["text"])
            elif event["type"] == "tool":
                print(f"... {event['text']}", file=sys.stderr)
            else:
                failed = failed or event["type"] == "error"
                print(event["text"], file=sys.stderr)
    return int(failed)


async def run_watch(settings: Settings, once: bool) -> int:
    watchlist = settings.watchlist
    async with HazardMCP(default_servers(settings)) as mcp:
        monitor = Monitor(mcp, watchlist, Store(settings.db_path), Notifier(watchlist.notify))
        if not once:
            print(f"Checking every {watchlist.poll_interval_minutes:g} minutes. Ctrl+C to stop.")
            await monitor.run_forever()
        results = await monitor.poll_once()
    for result in results:
        print(f"{result.location} / {result.hazard}: {result.summary}")
    for location in watchlist.locations:
        if summary := fire_summary(location, results):
            print(f"{location.name} fire summary: {summary}")
    if warning := next((r.clock_warning for r in results if r.clock_warning), None):
        print(f"WARNING: {warning}")
    return int(any(result.errors for result in results))


async def run_tools(settings: Settings) -> int:
    async with HazardMCP(default_servers(settings)) as mcp:
        listing = await mcp.list_tools()
    specs = {spec.name: spec for spec in default_servers(settings)}
    for server, tools in listing.items():
        print(f"\n== {server} ==")
        if isinstance(tools, str):
            print(f"Could not connect: {tools}")
            continue
        for tool in tools:
            blocked = "" if specs[server].allows(tool.name) else "  [blocked, see server review]"
            print(f"\n{tool.name}{blocked}\n  {(tool.description or '').strip()}")
            print(f"  args: {json.dumps(tool.inputSchema.get('properties', {}))}")
    return int(any(isinstance(tools, str) for tools in listing.values()))


def run_serve(settings: Settings, port: int) -> int:
    import uvicorn

    from .api import create_app

    app = create_app(settings, HazardMCP(default_servers(settings)))
    uvicorn.run(app, host="127.0.0.1", port=port)
    return 0


def main() -> None:
    for stream in (sys.stdout, sys.stderr):  # Windows consoles may not be UTF-8
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="hazard", description="Natural hazard agent")
    commands = parser.add_subparsers(dest="command", required=True)
    ask_cmd = commands.add_parser("ask", help="ask a question")
    ask_cmd.add_argument("question")
    watch_cmd = commands.add_parser("watch", help="poll the watchlist")
    watch_cmd.add_argument("--once", action="store_true", help="run one cycle and exit")
    commands.add_parser("tools", help="list MCP tools and schemas")
    serve_cmd = commands.add_parser("serve", help="run the API for the dashboard")
    serve_cmd.add_argument("--port", type=int, default=8100)
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    settings = load_settings()
    try:
        match args.command:
            case "ask":
                code = asyncio.run(run_ask(settings, args.question))
            case "watch":
                code = asyncio.run(run_watch(settings, args.once))
            case "tools":
                code = asyncio.run(run_tools(settings))
            case _:
                code = run_serve(settings, args.port)
    except KeyboardInterrupt:
        code = 130
    sys.exit(code)


if __name__ == "__main__":
    main()
