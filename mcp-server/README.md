# MCP servers

Two local stdio servers. The backend starts both for you.

| Server | File | Purpose |
|---|---|---|
| feeds | `hazard_feeds.py` | Nine tools over public US feeds. Returns JSON with an explicit status |
| wems | `run_wems.py` | Pinned third-party WEMS server, two vetted tools |

```
git submodule update --init      # from the repo root, once
uv sync
uv run pytest
uv run python hazard_feeds.py --demo 37.77,-122.42   # print every feed for a point
uv run python hazard_feeds.py --http                 # http://127.0.0.1:8765/mcp
```

See `docs/server-review.md` for why WEMS is limited to two tools.
