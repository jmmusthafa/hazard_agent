"""MCP server that misbehaves on request, for client tests."""

import asyncio
import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("flaky")
OK = {"status": "ok", "sources": [], "alerts": [], "note": None}


@mcp.tool()
async def fine() -> dict:
    return OK


@mcp.tool()
async def crash() -> dict:
    os._exit(1)


@mcp.tool()
async def crash_once(marker: str) -> dict:
    if not Path(marker).exists():
        Path(marker).touch()
        os._exit(1)
    return OK


@mcp.tool()
async def hang() -> dict:
    await asyncio.sleep(60)
    return OK


mcp.run()
