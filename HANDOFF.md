## Transit bridge — handoff for the widget

**Base URL:** `https://transit.unit-02.com` (allowlist host: `transit.unit-02.com`)
Keyless, plain HTTPS GET, JSON. No headers needed. Contract version `v: 1`.

### Endpoints
- `GET /muni?stops=17874,17355` — `stops` optional (omit = both, in this order).
  - `17874` Union Square/Market St, T **southbound** (to Sunnydale)
  - `17355` 3rd St & 20th St, T **northbound** (to Chinatown)
- `GET /bart?station=DUBL` — `station` optional (omit = DUBL). Allowed: `DUBL`, `24TH`, `16TH`, `CIVC`, `POWL`.
  Returns all lines and directions (up to 20 trains); filter Blue → Dublin/Pleasanton in the widget.
- `GET /health` — `{"ok": true, ...}`

### Shape (both endpoints)
`{"v":1, "updated":<epoch ms>, "stale":bool, "stops":[{"id","name","arrivals":[{"line","dest","minutes","at":<epoch ms>,"color"?,"cars"?}], "error"?}]}`
- Arrivals sorted soonest first, max 6 (Muni) / 20 (BART), may be `[]`.
- `minutes` is computed when served; `at` is the absolute predicted time. Count down from `at` between polls.
- `cars` (BART only) is the train length in cars. It is left out when BART does not report it, so handle it missing.
- Data refreshes at most every 90 s (Muni) / 60 s (BART). Polling faster returns the same data.

### Example: `/muni`
```json
{"v":1,"updated":1797310219675,"stale":false,"stops":[{"id":"17874","name":"Union Square/Market St (T southbound)","arrivals":[{"line":"T","dest":"Bayshore Blvd & Sunnydale Ave","minutes":5,"at":1797310563000,"color":"#BF2B45"},{"line":"T","dest":"Bayshore Blvd & Sunnydale Ave","minutes":19,"at":1797311403000,"color":"#BF2B45"}]},{"id":"17355","name":"3rd St & 20th St (T northbound)","arrivals":[{"line":"T","dest":"Chinatown - Rose Pak Station","minutes":7,"at":1797310664000,"color":"#BF2B45"}]}]}
```

### Example: `/bart?station=DUBL`
```json
{"v":1,"updated":1797310219815,"stale":false,"stops":[{"id":"DUBL","name":"Dublin/Pleasanton","arrivals":[{"line":"Blue","dest":"Daly City","minutes":15,"at":1797311179815,"color":"#0099CC","cars":6},{"line":"Blue","dest":"Daly City","minutes":35,"at":1797312379815,"color":"#0099CC","cars":6}]}]}
```

### Stale and errors
- Upstream down but cached data exists → **200** with `"stale": true`; the affected stop has `"error": "<code>"` and its last good arrivals. Show an "outdated" hint using `updated`.
- A stop with no data at all → `arrivals: []` plus `error`.
- Nothing available → non-200 with `{"v":1,"error":"<code>","message":"..."}`:
  `403` stop/station not allowed · `429` rate limited (>20 req/min per IP, `Retry-After: 60`) · `502` upstream error · `503` upstream budget exhausted / not configured · `504` upstream timeout.
- Treat any non-200 as "keep showing the previous data, mark it outdated".
