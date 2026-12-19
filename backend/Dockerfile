# Build from the repository root: the backend starts the servers in mcp-server/.
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.21 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PYTHONUNBUFFERED=1
WORKDIR /app

COPY mcp-server/pyproject.toml mcp-server/uv.lock mcp-server/
RUN uv sync --frozen --no-dev --project mcp-server
COPY backend/pyproject.toml backend/uv.lock backend/
RUN uv sync --frozen --no-dev --no-install-project --project backend

COPY mcp-server mcp-server
COPY backend backend
RUN test -f mcp-server/vendor/hazard-mcp/wems_mcp_server.py \
      || { echo "Submodule missing. Run: git submodule update --init"; exit 1; } \
    && uv sync --frozen --no-dev --project backend \
    && useradd --create-home app \
    && mkdir -p backend/data backend/out \
    && chown app:app backend/data backend/out

USER app
WORKDIR /app/backend
CMD ["/app/backend/.venv/bin/hazard", "serve"]
