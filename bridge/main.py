"""transit-bridge: keyless JSON proxy for 511 (Muni) and BART departures. Contract: API.md (v1)."""

import asyncio
import json
import logging
import re
import sys
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager

import httpx2 as httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from . import config as config_mod
from .sources import ParseError, parse_511, parse_bart

URL_511 = "https://api.511.org/transit/StopMonitoring"
URL_BART = "https://api.bart.gov/api/etd.aspx"
UPSTREAM_TIMEOUT = 8.0  # well inside the widget's 15 s timeout


_KEY_RE = re.compile(r"\b(api_key|key)=[^&\s\"]+", re.IGNORECASE)


# ---------- logging: one JSON object per line on stdout (Loki-friendly) ----------
class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S") + f".{int(record.msecs):03d}Z",
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        out.update(getattr(record, "fields", {}))
        # Defense in depth: mask any key=... query value that reaches a log line.
        return _KEY_RE.sub(r"\1=***", json.dumps(out, separators=(",", ":")))


def setup_logging() -> logging.Logger:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    logging.Formatter.converter = time.gmtime
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    # The HTTP client logs full request URLs, which contain the API key. Keep it quiet.
    for name in ("httpx", "httpx2", "httpcore", "uvicorn.access"):
        logging.getLogger(name).setLevel(logging.WARNING)
    return logging.getLogger("bridge")


log = setup_logging()


def now_ms() -> int:
    return int(time.time() * 1000)


class UpstreamError(Exception):
    def __init__(self, code: str, status: int = 502):
        super().__init__(code)
        self.code, self.status = code, status


# ---------- state ----------
class State:
    def __init__(self, cfg: config_mod.Config, client: httpx.AsyncClient):
        self.cfg = cfg
        self.client = client
        self.cache: dict[str, tuple[dict, int]] = {}  # key -> (stop, fetched_ms)
        self.locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        self.calls_511: deque[float] = deque()  # monotonic times of 511 calls
        self.ip_hits: defaultdict[str, deque[float]] = defaultdict(deque)

    def budget_left(self) -> int:
        cutoff = time.monotonic() - 3600
        while self.calls_511 and self.calls_511[0] < cutoff:
            self.calls_511.popleft()
        return self.cfg.muni_budget - len(self.calls_511)

    def allow_ip(self, ip: str) -> bool:
        hits = self.ip_hits[ip]
        cutoff = time.monotonic() - 60
        while hits and hits[0] < cutoff:
            hits.popleft()
        if len(hits) >= self.cfg.ip_per_minute:
            return False
        hits.append(time.monotonic())
        if len(self.ip_hits) > 10_000:  # bound memory against IP churn
            for k in [k for k, v in self.ip_hits.items() if not v]:
                del self.ip_hits[k]
        return True


async def fetch_511(st: State, stop_id: str) -> tuple[dict, int]:
    cfg = st.cfg
    if not cfg.key_511:
        raise UpstreamError("not_configured", 503)
    if st.budget_left() <= 0:
        raise UpstreamError("upstream_budget_exhausted", 503)
    st.calls_511.append(time.monotonic())
    params = {"api_key": cfg.key_511, "agency": cfg.muni_agency, "stopcode": stop_id, "format": "json"}
    resp = await st.client.get(URL_511, params=params)
    if resp.status_code == 429:
        raise UpstreamError("upstream_rate_limited")
    if resp.status_code != 200:
        raise UpstreamError(f"upstream_http_{resp.status_code}")
    return parse_511(resp.content, cfg.muni_stops[stop_id], cfg.muni_colors), now_ms()


async def fetch_bart(st: State, station: str) -> tuple[dict, int]:
    params = {"cmd": "etd", "orig": station, "key": st.cfg.key_bart, "json": "y"}
    resp = await st.client.get(URL_BART, params=params)
    if resp.status_code != 200:
        raise UpstreamError(f"upstream_http_{resp.status_code}")
    fetched = now_ms()
    return parse_bart(resp.content, station, fetched), fetched


async def get_cached(st: State, kind: str, key: str) -> tuple[dict, int, bool, str | None]:
    """Return (stop, fetched_ms, stale, error_code). Raises UpstreamError if no data at all."""
    ttl = st.cfg.muni_ttl if kind == "muni" else st.cfg.bart_ttl
    ckey = f"{kind}:{key}"
    async with st.locks[ckey]:  # one upstream call per key at a time
        hit = st.cache.get(ckey)
        if hit and now_ms() - hit[1] < ttl * 1000:
            log.info("cache hit", extra={"fields": {"source": kind, "key": key, "cache": "hit"}})
            return hit[0], hit[1], False, None
        t0 = time.monotonic()
        try:
            stop, fetched = await (fetch_511(st, key) if kind == "muni" else fetch_bart(st, key))
        except (UpstreamError, ParseError, httpx.HTTPError) as e:
            code = (
                e.code if isinstance(e, UpstreamError)
                else "upstream_timeout" if isinstance(e, httpx.TimeoutException)
                else "upstream_parse_error" if isinstance(e, ParseError)
                else "upstream_unreachable"
            )
            log.warning(
                "upstream failed",
                extra={"fields": {"source": kind, "key": key, "error": code, "has_cache": bool(hit),
                                  "dur_ms": round((time.monotonic() - t0) * 1000)}},
            )
            if hit:
                return hit[0], hit[1], True, code
            status = e.status if isinstance(e, UpstreamError) else 504 if code == "upstream_timeout" else 502
            raise UpstreamError(code, status) from None
        st.cache[ckey] = (stop, fetched)
        log.info(
            "upstream ok",
            extra={"fields": {"source": kind, "key": key, "cache": "miss", "arrivals": len(stop["arrivals"]),
                              "dur_ms": round((time.monotonic() - t0) * 1000),
                              **({"budget_left": st.budget_left()} if kind == "muni" else {})}},
        )
        return stop, fetched, False, None


def render(stops: list[tuple[dict, int, bool, str | None]], max_n: int) -> dict:
    """Build the v1 payload. 'minutes' is computed at response time from absolute 'at'."""
    now = now_ms()
    out = []
    for stop, _fetched, _stale, err in stops:
        arrivals = []
        for a in stop["arrivals"]:
            if a["at"] < now - 30_000:  # drop vehicles that already left
                continue
            arrivals.append({"line": a["line"], "dest": a["dest"], "minutes": max(0, (a["at"] - now) // 60_000),
                             "at": a["at"], **({"color": a["color"]} if "color" in a else {})})
            if len(arrivals) >= max_n:
                break
        item = {"id": stop["id"], "name": stop["name"], "arrivals": arrivals}
        if err:
            item["error"] = err
        out.append(item)
    return {
        "v": 1,
        "updated": min(s[1] for s in stops),
        "stale": any(s[2] for s in stops),
        "stops": out,
    }


def error(status: int, code: str, message: str, headers: dict | None = None) -> JSONResponse:
    return JSONResponse({"v": 1, "error": code, "message": message}, status_code=status, headers=headers)


# ---------- app ----------
def make_client() -> httpx.AsyncClient:  # tests replace this with a MockTransport client
    return httpx.AsyncClient(timeout=UPSTREAM_TIMEOUT, headers={"User-Agent": "transit-bridge/1"})


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = config_mod.load()
    async with make_client() as client:
        app.state.st = State(cfg, client)
        log.info("started", extra={"fields": {"muni_stops": sorted(cfg.muni_stops), "bart": list(cfg.bart_stations),
                                              "key_511": bool(cfg.key_511)}})
        yield


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def access_log_and_limit(request: Request, call_next):
    t0 = time.monotonic()
    ip = request.client.host if request.client else "unknown"
    st: State = request.app.state.st
    if request.url.path != "/health" and not st.allow_ip(ip):
        resp = error(429, "rate_limited", "Too many requests from this IP.", {"Retry-After": "60"})
    else:
        resp = await call_next(request)
    if request.url.path == "/health" and ip in ("127.0.0.1", "::1"):
        return resp  # container healthcheck: skip, it fires every 30 s
    fields = {"method": request.method, "path": request.url.path, "query": request.url.query,
              "status": resp.status_code, "ip": ip, "ua": request.headers.get("user-agent", "")[:200],
              "dur_ms": round((time.monotonic() - t0) * 1000)}
    if resp.status_code == 429:
        log.warning("rate limited", extra={"fields": fields})
    else:
        log.info("request", extra={"fields": fields})
    return resp


def _split(raw: str | None) -> list[str]:
    return [s.strip() for s in (raw or "").split(",") if s.strip()]


async def _serve(st: State, kind: str, keys: list[str], max_n: int) -> JSONResponse:
    results = await asyncio.gather(*(get_cached(st, kind, k) for k in keys), return_exceptions=True)
    ok = [r for r in results if not isinstance(r, BaseException)]
    if not ok:
        e = next(r for r in results if isinstance(r, BaseException))
        if isinstance(e, UpstreamError):
            return error(e.status, e.code, "Upstream unavailable and no cached data.")
        raise e
    # Some keys failed with no cache: report them as empty stops with an error.
    rows = []
    for k, r in zip(keys, results):
        if isinstance(r, BaseException):
            name = st.cfg.muni_stops[k].name if kind == "muni" else k
            rows.append(({"id": k, "name": name, "arrivals": []}, now_ms(), True,
                          r.code if isinstance(r, UpstreamError) else "internal"))
        else:
            rows.append(r)
    return JSONResponse(render(rows, max_n), headers={"Cache-Control": "public, max-age=30"})


@app.get("/muni")
async def muni(request: Request, stops: str | None = None):
    st: State = request.app.state.st
    ids = _split(stops) or list(st.cfg.muni_stops)
    if len(ids) > 10:
        return error(400, "too_many_stops", "At most 10 stops per request.")
    bad = [s for s in ids if s not in st.cfg.muni_stops]
    if bad:
        return error(403, "stop_not_allowed", f"Not in allowlist: {','.join(bad[:5])}")
    return await _serve(st, "muni", list(dict.fromkeys(ids)), st.cfg.muni_max)


@app.get("/bart")
async def bart(request: Request, station: str | None = None):
    st: State = request.app.state.st
    code = (station or "").strip().upper() or st.cfg.bart_stations[0]
    if code not in st.cfg.bart_stations:
        return error(403, "station_not_allowed", f"Not in allowlist: {code[:8]}")
    return await _serve(st, "bart", [code], st.cfg.bart_max)


@app.get("/health")
async def health(request: Request):
    st: State = request.app.state.st
    return {"ok": True, "v": 1, "key_511": bool(st.cfg.key_511), "budget_511_left": st.budget_left(),
            "cached": len(st.cache)}
