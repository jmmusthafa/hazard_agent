#!/usr/bin/env bash
# Install dependencies and build the dashboard. Run as the hazard user.
set -euo pipefail
cd "$(dirname "$0")/../.."
[ "$(id -u)" -ne 0 ] || { echo "Run as the hazard user, not root."; exit 1; }
mkdir -p backend/data backend/out
(cd mcp-server && uv sync --frozen --no-dev)
(cd backend && uv sync --frozen --no-dev)
(cd frontend && npm ci && NEXT_PUBLIC_API_URL= npm run build)
