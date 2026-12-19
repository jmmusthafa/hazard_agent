"""Start the vendored WEMS server (stdio) with its side channels closed.

WEMS is third-party code, run unmodified from vendor/hazard-mcp. This launcher
  * removes the variables that switch on its billing, licensing and messaging hooks,
  * points it at an empty config, so it has no webhooks to call,
  * refuses DNS lookups for any host outside ALLOWED_HOSTS,
  * serves the WEMS tools over stdio itself, because WEMS's own run() crashes on start
    (it imports InitializationOptions from the wrong module and omits required fields).

The lookup filter is defence in depth, not a sandbox: code set on evading it could.
"""

from __future__ import annotations

import asyncio
import os
import socket
import sys
from pathlib import Path

from mcp.server.stdio import stdio_server

HERE = Path(__file__).resolve().parent
VENDOR = HERE / "vendor" / "hazard-mcp"
ALLOWED_HOSTS = frozenset(
    {
        "api.weather.gov",
        "earthquake.usgs.gov",
        "files.airnowtech.org",
        "services.swpc.noaa.gov",
        "services3.arcgis.com",
        "www.nhc.noaa.gov",
        "www.tsunami.gov",
    }
)

_real_getaddrinfo = socket.getaddrinfo


def guarded_getaddrinfo(host, *args, **kwargs):
    name = host.decode() if isinstance(host, bytes) else host
    if name not in ALLOWED_HOSTS:
        raise socket.gaierror(socket.EAI_NONAME, f"blocked by outbound allowlist: {name}")
    return _real_getaddrinfo(host, *args, **kwargs)


async def serve() -> None:
    from wems_mcp_server import WemsServer

    async with WemsServer() as wems, stdio_server() as (read, write):
        await wems.server.run(read, write, wems.server.create_initialization_options())


def main() -> None:
    if not (VENDOR / "wems_mcp_server.py").exists():
        sys.exit("WEMS is missing. Run: git submodule update --init")
    for name in list(os.environ):
        if name.startswith(("WEMS_", "STRIPE_")):
            del os.environ[name]
    os.environ["WEMS_CONFIG"] = str(HERE / "wems.config.yaml")
    sys.dont_write_bytecode = True  # keep the pinned checkout clean
    socket.getaddrinfo = guarded_getaddrinfo
    sys.path.insert(0, str(VENDOR))
    asyncio.run(serve())


if __name__ == "__main__":
    main()
