# Pinned third-party code

| Path | Repository | Commit | Upstream version |
|---|---|---|---|
| `hazard-mcp/` | https://github.com/heliosarchitect/wems-mcp-server | `19414329ee015ee70069860c94acc02cb926a365` (2026-02-24) | 1.13.9 |

It is a git submodule, so git enforces the commit. Nothing in it is modified.

To move the pin: check out the new commit inside `hazard-mcp/`, redo `../docs/server-review.md`
against the diff, then commit the submodule and this file together.
