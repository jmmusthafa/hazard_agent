# WEMS source review

Commit `19414329ee015ee70069860c94acc02cb926a365`, reviewed and run on 2026-12-18.

**Verdict:** safe to run through `run_wems.py`, but most tools are not reliable enough for
safety information. The agent may call only `check_solar` and `check_earthquakes`. Everything
else comes from `hazard_feeds.py`.

## Security

| Area | Finding | What we do |
|---|---|---|
| Shell, `eval`, subprocess | None in the server modules | - |
| File access | Reads its YAML/JSON config. Writes `build/trial_lifecycle_state.json` only if trial messaging is on | Left off |
| Billing | `wems_stripe_billing.py` posts usage to `api.stripe.com` if `WEMS_STRIPE_BILLING_ENABLED` and a Stripe key are set | `WEMS_*` and `STRIPE_*` variables removed; host blocked |
| Messaging hooks | `wems_trial_messaging.py` posts the API key and last tool used to configured URLs, off by default | Same |
| Alert webhooks | Posts alerts to URLs from its config or from `configure_alerts` | Empty config; tool not exposed |
| Other hosts | CISA, DHS, State Dept, Smithsonian, USGS water, Drought Monitor | Blocked by the DNS allowlist |
| Opaque binary | `mcp-publisher`, an 18 MB stripped Linux executable | Never run |
| Install scripts | Scripts and systemd units for a relay and auto-update | Never run |

The allowlist works inside the WEMS process. It is not a sandbox. For stronger isolation, run
the server in a container with egress rules.

## Reliability

| Tool | Problem | Exposed to agent |
|---|---|---|
| `check_solar` | Reports errors properly | Yes |
| `check_earthquakes` | Reports errors properly. Free tier: M4.5+, 5 results, no radius search | Yes |
| `check_volcanoes` | **Always prints "No significant volcanic alerts"**; the response is never read. On review day USGS had Great Sitkin at WATCH | No |
| `check_tsunamis` | **A failed fetch prints "No active tsunami warnings".** "No danger" bulletins are listed as active warnings | No |
| `check_hurricanes` | **A failed fetch prints "No active hurricanes"** | No |
| `check_air_quality` | Uses the first row per area, which can be yesterday's value or a forecast. Missing values become AQI 0 | No |
| `check_wildfires` | Free tier has no region filter and no fire incidents, only 3 national weather alerts | No |
| `check_severe_weather` | Free tier refuses the state filter and returns 3 national alerts | No |
| `check_space_weather_alerts` | Shows cancelled and superseded messages as active | No |
| `check_floods`, `check_threat_advisories` | Not reviewed in depth; outside the hazard list | No |
| `check_drought_status`, `configure_alerts` | Premium only, so not listed | No |

WEMS accepts any well-formed string as a premium key. We do not use that: premium is a paid
product.

## Startup defect

`WemsServer.run()` cannot start. It imports `InitializationOptions` from `mcp.types`, where it
does not exist, and calls it without required fields. `run_wems.py` uses the same tool code but
starts the stdio transport itself. WEMS also needs `mcp<2`.

## Fallback considered

`msremigio/mcp-server-weather` is clean and small, but it omits alert ids, issue times and
expiry times, and returns the same text for "no alerts" and "could not fetch".
