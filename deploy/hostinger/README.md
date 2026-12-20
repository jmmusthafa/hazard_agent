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
  `sites-enabled`. Replace `<API_TOKEN>`, `<BASE64_OF_USER:PASSWORD>` and the host name. The first two
  maps list the sites whose pages may call the API: the dashboard and one ChatGPT-hosted site. All
  others get 403. Change both maps together.
- `openapi.json`: copy to `/var/www/hazard/openapi.json`.

## Setup

Run as root. The app itself runs as `hazard`, a user with no login and no access to other sites'
files, so a break-in does not hand over the whole server.

```
useradd --system --create-home --home-dir /opt/hazard --shell /usr/sbin/nologin hazard
install -m 755 "$(command -v uv)" /usr/local/bin/uv        # so that user can run it too
cd /opt/hazard
sudo -u hazard -H git clone --recurse-submodules https://github.com/jmmusthafa/hazard_agent.git
cd hazard_agent
sudo -u hazard -H bash deploy/hostinger/build.sh
sudo -u hazard -H install -m 600 backend/.env.example backend/.env
```

Already installed in `/root/apps`? Use "Move an existing install" below instead.

In `backend/.env`, set `OPENAI_API_KEY`, `OPENAI_MODEL`, `HAZARD_CORS_ORIGINS=https://<host>` and,
for your own places, `HAZARD_WATCHLIST=config/watchlist.local.yaml` (git ignores that file).

Secrets, kept outside git:

```
(umask 077; openssl rand -hex 32 > /root/hazard-api-token)  # bearer token for ChatGPT / Dot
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
cd /opt/hazard/hazard_agent
sudo -u hazard -H git pull --recurse-submodules \
  && sudo -u hazard -H bash deploy/hostinger/build.sh \
  && systemctl restart hazard-backend hazard-frontend
```

Changes to the service or nginx files must be copied by hand.

## Move an existing install out of /root

Earlier versions ran as root from `/root/apps/hazard_agent`. Run as root. The site is down for a few
minutes. If a step fails, stop and fix it before going on.

```
systemctl stop hazard-frontend hazard-backend
useradd --system --create-home --home-dir /opt/hazard --shell /usr/sbin/nologin hazard
install -m 755 "$(command -v uv)" /usr/local/bin/uv
mv /root/apps/hazard_agent /opt/hazard/hazard_agent
cd /opt/hazard/hazard_agent
[ -f .gpt-api-token ] && mv .gpt-api-token /root/hazard-api-token && chmod 600 /root/hazard-api-token
rm -rf backend/.venv mcp-server/.venv                      # they point at the old path
chown -R hazard:hazard /opt/hazard && chmod 600 backend/.env
sudo -u hazard -H git pull --recurse-submodules
sudo -u hazard -H bash deploy/hostinger/build.sh
cp deploy/hostinger/hazard-*.service /etc/systemd/system/
systemctl daemon-reload && systemctl start hazard-backend hazard-frontend
```

Then edit the live `/etc/nginx/sites-available/hazard`. Do not overwrite it, because it holds your
token and login. Copy in the `$hazard_origin_ok` map and the `if ($hazard_origin_ok = 0)` line from
`nginx-hazard.conf`, then run `nginx -t && systemctl reload nginx`.

## Check it

```
systemctl show -p User hazard-backend hazard-frontend       # both say User=hazard
curl -s -o /dev/null -w '%{http_code}\n' -X POST -H 'Origin: https://evil.example' https://<host>/api/check   # 403
curl -s -o /dev/null -w '%{http_code}\n' https://<host>/api/status                                           # 401
```

## Rotate the API token

```
NEW=$(openssl rand -hex 32); OLD=$(cat /root/hazard-api-token)
sed -i "s/Bearer $OLD/Bearer $NEW/" /etc/nginx/sites-available/hazard \
  && nginx -t && systemctl reload nginx && echo "$NEW" > /root/hazard-api-token
```

Then update the secret in the ChatGPT plugin (`HAZARD_API_TOKEN`).
