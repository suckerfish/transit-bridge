# transit-bridge

Keyless JSON proxy for Muni (511.org StopMonitoring) and BART (legacy ETD) departures,
for a client that cannot hold API keys. Contract: [API.md](API.md).

## How it protects the 511 quota

- 511 allows 60 calls per hour per key (default; checked Dec 2026 on 511.org/open-data/transit).
- Each stop is cached 90 s and fetched only on demand, one call at a time per stop.
- A global budget caps 511 calls at 55 per rolling hour. When it is used up, cached data is served as `stale`.
- Only allowlisted stops and stations are served; per-IP limit is 20 requests/min.

## Config

- `config.toml` — allowlist, TTLs, budget, per-IP limit. Mount over `/app/config.toml` to change without a rebuild.
- Secrets (env var, or `<NAME>_FILE` pointing to a Docker secret):
  - `API_511_KEY` — required. Get one at https://511.org/open-data/token.
  - `BART_API_KEY` — optional. Defaults to BART's shared public key.

The key never appears in responses or logs (tested; client URL logging is off and
any `key=` value is masked in log lines).

## Develop

```bash
uv sync
uv run pytest
set -a; . ./.env; set +a; uv run uvicorn bridge.main:app --port 8086
```

Tests use recorded responses in `tests/fixtures/` (real 511 and BART recordings, plus a
synthetic 511 file that covers the UTF-8 BOM, line filtering and missing predictions).

## Deploy (ampere, Komodo, NPM)

Compose: `compose.yaml`. Stack environment in Komodo:

| Variable | Value |
| --- | --- |
| `API_511_KEY` | Komodo secret |
| `BIND_IP` | ampere Tailscale IP |
| `HOST_PORT` | `8086` |
| `FORWARDED_ALLOW_IPS` | `172.16.0.0/12` (Docker bridges; makes the per-IP limit use the real client IP) |

NPM proxy host `transit.unit-02.com` → `http://<ampere tailscale ip>:8086`, Let's Encrypt, force SSL.

## Logs

One JSON object per line on stdout: `ts`, `level`, `logger`, `msg`, plus fields such as
`path`, `status`, `ip`, `dur_ms`, `source`, `cache`, `error`, `budget_left`.
