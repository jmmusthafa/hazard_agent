# Hazard Watch

An agent that answers questions about natural hazards and watches places you choose. Data comes
from public US sources: NWS, USGS, NIFC, EPA AirNow, NOAA (tsunami centers, NHC, SWPC) and the
U.S. Drought Monitor. None of them needs a key.

This is not an official warning service. Follow NWS and local emergency officials.

```
frontend/     Next.js dashboard                     http://localhost:3100
backend/      FastAPI, agent, monitor, `hazard` CLI http://127.0.0.1:8100
mcp-server/   Local MCP servers, started by the backend
```

## Setup

Needs Python 3.11+, [uv](https://docs.astral.sh/uv/) and Node.js 20+.

```
git submodule update --init
cd mcp-server && uv sync && cd ..
cd backend && uv sync && cp .env.example .env && cd ..
cd frontend && npm install && cd ..
```

In `backend/.env`, set `OPENAI_API_KEY`. If the key is for an OpenAI-compatible gateway, also set
`OPENAI_BASE_URL`, and set `OPENAI_MODEL` to a model it offers that supports tool calling.
Only questions use the model; the dashboard and monitor work without it.

OpenAI retires `gpt-4o-mini` on 14 January 2027. To move to its replacement, set
`OPENAI_MODEL=gpt-6-luna`, `OPENAI_TEMPERATURE=` (empty) and `OPENAI_REASONING_EFFORT=none`.

Edit `backend/config/watchlist.yaml` to choose your places and hazards.

## Run

```
cd backend && uv run hazard serve      # terminal 1
cd frontend && npm run dev             # terminal 2, then open http://localhost:3100
```

Or use only the command line, from `backend/`:

```
uv run hazard ask "Any warnings near San Francisco today?"
uv run hazard watch            # poll until stopped
uv run hazard watch --once     # one cycle; exit code 1 if any source failed
uv run hazard tools            # tools and schemas from both MCP servers
```

`hazard serve` already polls the watchlist, so do not run `hazard watch` beside it.

## Deploy to a VPS (Hostinger)

Needs a VPS, because Hostinger's web hosting plans do not run Python. Choose the "Ubuntu with
Docker" template and point a domain or subdomain at the VPS with a DNS A record. Then, on the VPS:

```
git clone --recurse-submodules https://github.com/jmmusthafa/hazard_agent.git
cd hazard_agent
cp .env.example .env && chmod 600 .env
docker run --rm -it caddy:2 caddy hash-password    # choose the site password
nano .env                                          # domain, login, hash, OpenAI key
docker compose up -d --build
```

Open `https://<your domain>` and sign in. If the VPS already runs nginx, or has no Docker, use
`deploy/hostinger/README.md` instead.

Open `https://<your domain>` and sign in. Caddy gets the HTTPS certificate by itself; ports 80 and
443 must be open. To update: `git pull --recurse-submodules && docker compose up -d --build`.

The whole site is behind one login because each question costs money. Only Caddy is public. The
backend and frontend share its network namespace and stay on 127.0.0.1.

## How alerts are handled

- At or above `notify_min_severity`: printed at once, and posted to the webhook if one is set.
- Below it: added to `backend/out/digest.md`.
- Each alert is delivered once per place, keyed by place, alert id and expiry. If the webhook
  fails, the alert is sent again on the next poll.
- "No active alerts" appears only when every source answered. Otherwise you see "Could not check",
  "Partly checked" or "No data".

Severity levels are this project's own mapping, in `backend/src/hazard_agent/normalize.py`:

| Hazard | watch | warning | extreme |
|---|---|---|---|
| NWS alerts | Watch | Warning, or severity Severe | Severity Extreme, Tsunami Warning |
| Earthquake | M4.5 | M5.5, or PAGER yellow/orange | M7, or PAGER red |
| Wildfire | 100 acres | 1,000 acres and under 50% contained | - |
| Air quality | - | AQI 151 | AQI 301 |
| Volcano | Advisory | Watch | Warning |
| Space weather | Scale 3 | Scale 4 | Scale 5 |

## Design choices

- **Two MCP servers.** The plan named WEMS as the data source. Review showed that several of its
  tools report "no alerts" when a source fails, one always does, and the free tier refuses state
  filters. WEMS is still pinned and used for two vetted tools. Everything else comes from
  `mcp-server/hazard_feeds.py`. Details: `mcp-server/docs/server-review.md`.
- **OpenAI Chat Completions with only hazard tools.** The agent cannot run commands, read files or
  browse.
- **Weather alerts are for the exact point**, not the radius. The radius applies to earthquakes,
  wildfires, air quality and volcanoes. Hurricanes use at least 1,500 km.
- **Ports 3100 and 8100** avoid the common 3000 and 8000.

## Security

- Both web servers listen on 127.0.0.1 only. The API has no login, so do not expose it.
- The API rejects requests from other websites and unknown host names.
- Third-party code is pinned to a commit and was reviewed before it was run. Its outbound lookups
  are limited to an allowlist. That is a guard, not a sandbox.
- MCP servers do not receive your API key.
- Alert text is treated as untrusted data by the agent, the console and the dashboard.
- Secrets belong in `backend/.env`, which git ignores.

## Use another MCP server

1. Read its source and record the commit in `mcp-server/vendor/PINNED.md`.
2. Add a `ServerSpec` in `backend/src/hazard_agent/mcp_client.py` with the tools you allow. The agent
   can use them right away.
3. To use it for the watchlist too, map hazards to its tools in `monitor.py` and its output to
   alerts in `normalize.py`.

## Tests

```
cd mcp-server && uv run pytest && uv run ruff check .
cd backend && uv run pytest && uv run ruff check .
cd frontend && npm run lint && npm run build
```
