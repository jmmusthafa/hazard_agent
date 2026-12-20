# Native deploy on a Hostinger VPS (nginx + systemd)

This is the setup running at `https://srv1672852.hstgr.cloud`. Use it instead of `compose.yaml` when
the VPS already runs nginx on ports 80 and 443 for other sites, or when it has no Docker.

| Part | Where it runs | Login |
|---|---|---|
| Dashboard (Next.js) | `hazard-frontend` service, 127.0.0.1:3100 | nginx basic auth |
| API (FastAPI + agent) | `hazard-backend` service, 127.0.0.1:8100 | bearer token or the dashboard login |
| MCP servers | child processes of the backend (stdio) | not on the network |
| `/openapi.json` | static file, for ChatGPT plugins and GPT Actions | public, no data |

## Files

- `hazard-backend.service`, `hazard-frontend.service`: copy to `/etc/systemd/system/`.
- `nginx-hazard.conf`: copy to `/etc/nginx/sites-available/hazard` and link it into
  `sites-enabled`. Replace `<API_TOKEN>` and `<BASE64_OF_USER:PASSWORD>`, and the origin in the first
  map, which allows one ChatGPT-hosted site to call the API from a browser.
- `openapi.json`: copy to `/var/www/hazard/openapi.json`.

## Setup

```
git clone --recurse-submodules https://github.com/jmmusthafa/hazard_agent.git /root/apps/hazard_agent
cd /root/apps/hazard_agent
(cd mcp-server && uv sync --frozen --no-dev)
(cd backend && uv sync --frozen --no-dev && cp .env.example .env && chmod 600 .env)
(cd frontend && npm ci && NEXT_PUBLIC_API_URL= npm run build)
```

In `backend/.env`, set `OPENAI_API_KEY`, `OPENAI_MODEL`, `HAZARD_CORS_ORIGINS=https://<host>` and,
for your own places, `HAZARD_WATCHLIST=config/watchlist.local.yaml` (git ignores that file).

Secrets, kept outside git:

```
openssl rand -hex 32 > .gpt-api-token                      # bearer token for ChatGPT / Dot
printf 'user:%s\n' "$(openssl passwd -apr1 'PASSWORD')" > /etc/nginx/hazard.htpasswd
printf 'user:PASSWORD' | base64 -w0                         # value for <BASE64_OF_USER:PASSWORD>
```

Then:

```
systemctl daemon-reload && systemctl enable --now hazard-backend hazard-frontend
nginx -t && systemctl reload nginx
certbot --nginx -d <host>
```

The `map_hash_bucket_size 128;` line is needed because the token strings are longer than nginx's
default map limit.

## Update

```
cd /root/apps/hazard_agent && git pull --recurse-submodules && systemctl restart hazard-backend \
  && cd frontend && npm ci && NEXT_PUBLIC_API_URL= npm run build && systemctl restart hazard-frontend
```

## Rotate the API token

```
NEW=$(openssl rand -hex 32); OLD=$(cat .gpt-api-token)
sed -i "s/Bearer $OLD/Bearer $NEW/" /etc/nginx/sites-available/hazard \
  && nginx -t && systemctl reload nginx && echo "$NEW" > .gpt-api-token
```

Then update the secret in the ChatGPT plugin (`HAZARD_API_TOKEN`).
