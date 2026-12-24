# transit-bridge API — contract v1

Keyless, read-only JSON over HTTPS GET. Base URL: `https://transit.unit-02.com`.
Breaking changes bump `v` and get a new contract section; fields are only ever added within v1.

## Endpoints

| Endpoint | Params | Allowlist |
| --- | --- | --- |
| `GET /muni` | `stops` (optional): comma-separated 511 stop codes, max 10. Omitted = all allowlisted stops, in config order. | `17874` Union Square/Market St, T southbound (to Sunnydale) · `17355` 3rd St & 20th St, T northbound (to Chinatown) |
| `GET /bart` | `station` (optional, case-insensitive): BART station abbreviation. Omitted = `DUBL`. | `DUBL` Dublin/Pleasanton · `24TH` 24th St Mission · `16TH` 16th St Mission · `CIVC` Civic Center/UN Plaza · `POWL` Powell St |
| `GET /health` | — | — |

## Success shape (200)

```json
{
  "v": 1,
  "updated": 1797309060110,
  "stale": false,
  "stops": [
    {
      "id": "17874",
      "name": "Union Square/Market St (T southbound)",
      "arrivals": [
        {"line": "T", "dest": "Bayshore Blvd & Sunnydale Ave", "minutes": 0, "at": 1797309079000, "color": "#BF2B45"}
      ],
      "error": "upstream_timeout"
    }
  ]
}
```

| Field | Meaning |
| --- | --- |
| `v` | Contract version. Always `1` here. |
| `updated` | Epoch ms when the oldest upstream data in this response was fetched. |
| `stale` | `true` if any stop's data could not be refreshed and older cached data is shown. |
| `stops[].id` / `name` | Stop code (Muni) or station abbreviation (BART), and a display name. |
| `stops[].arrivals` | Sorted soonest first, all lines and directions. At most 6 (Muni) or 20 (BART). May be empty (no service). |
| `arrivals[].line` | Muni route (`T`) or BART line color name (`Blue`, `Yellow`, …). |
| `arrivals[].dest` | Destination text from the upstream. |
| `arrivals[].minutes` | Whole minutes until arrival, computed when the response is served. `0` = arriving/leaving. |
| `arrivals[].at` | Predicted arrival, epoch ms. Prefer this for countdowns between polls. |
| `arrivals[].color` | Optional. Line color as `#RRGGBB`. |
| `arrivals[].cars` | Optional, BART only. Train length in cars, as an integer. Absent when BART does not report it. |
| `stops[].error` | Optional. Present only when that stop failed to refresh (see codes). |

Data freshness: Muni is cached 90 s, BART 60 s. Polling faster returns the same data.
BART `at` is derived from BART's whole-minute estimates, so it is accurate to about ±1 min.

## Stale and error behavior

- Upstream fails, cache exists → **200**, `stale: true`, last good arrivals, `stops[].error` set.
  `minutes` keeps counting down from the cached `at` values; arrivals already past are dropped.
- Upstream fails, no cache for that stop → that stop appears with `arrivals: []` and `error`.
  If **every** requested stop has no data → error response below.
- Error responses are JSON: `{"v": 1, "error": "<code>", "message": "<text>"}`

| Status | `error` | When |
| --- | --- | --- |
| 400 | `too_many_stops` | More than 10 stops requested. |
| 403 | `stop_not_allowed` / `station_not_allowed` | ID not in the allowlist. |
| 429 | `rate_limited` | More than 20 requests/min from one IP. `Retry-After: 60`. |
| 502 | `upstream_http_<code>` / `upstream_unreachable` / `upstream_parse_error` / `upstream_rate_limited` | Upstream failed, no cache. |
| 503 | `upstream_budget_exhausted` | Bridge's own 511 call budget (55/h) used up, no cache. |
| 503 | `not_configured` | 511 key missing on the server. |
| 504 | `upstream_timeout` | Upstream took more than 8 s, no cache. |
