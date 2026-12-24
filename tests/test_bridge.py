import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx2 as httpx
import pytest
from fastapi.testclient import TestClient

from bridge import main
from bridge.sources import parse_bart

ROOT = Path(__file__).resolve().parent.parent
FIX = Path(__file__).resolve().parent / "fixtures"
SECRET = "SECRET-511-KEY-abc123"
T0 = int(datetime(2026, 12, 15, 4, 20, tzinfo=timezone.utc).timestamp() * 1000)


class Upstream:
    """Fake upstream: records calls, replies from fixtures or with a set failure."""

    def __init__(self):
        self.calls: list[httpx.Request] = []
        self.fail: str | None = None  # None | "500" | "timeout"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.fail == "timeout":
            raise httpx.ReadTimeout("slow", request=request)
        if self.fail == "500":
            return httpx.Response(500, text="boom")
        if request.url.host == "api.511.org":
            return httpx.Response(200, content=(FIX / "511_17874_synthetic.json").read_bytes())
        return httpx.Response(200, content=(FIX / "bart_dubl.json").read_bytes())


class LogSink(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines: list[str] = []
        self.setFormatter(main.JsonFormatter())

    def emit(self, record):
        self.lines.append(self.format(record))


@pytest.fixture
def env(monkeypatch):
    up = Upstream()
    clock = {"now": T0}
    sink = LogSink()
    logging.getLogger().addHandler(sink)
    monkeypatch.setenv("BRIDGE_CONFIG", str(ROOT / "config.toml"))
    monkeypatch.setenv("API_511_KEY", SECRET)
    monkeypatch.setattr(main, "make_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(up)))
    monkeypatch.setattr(main, "now_ms", lambda: clock["now"])
    with TestClient(main.app) as client:
        yield client, up, clock, sink
    logging.getLogger().removeHandler(sink)


def test_muni_contract_bom_filter_and_minutes(env):
    client, up, _, _ = env
    r = client.get("/muni?stops=17874")
    assert r.status_code == 200
    body = r.json()
    assert body["v"] == 1 and body["stale"] is False and body["updated"] == T0
    stop = body["stops"][0]
    assert stop["id"] == "17874"
    # K is filtered out; sorted by time; null Expected falls back to Aimed.
    assert [(a["line"], a["minutes"]) for a in stop["arrivals"]] == [("T", 3), ("T", 11), ("T", 22)]
    assert stop["arrivals"][0] == {"line": "T", "dest": "Sunnydale", "minutes": 3, "at": T0 + 190_000,
                                   "color": "#BF2B45"}
    q = up.calls[0].url.params
    assert q["agency"] == "SF" and q["stopcode"] == "17874" and q["format"] == "json"


def test_bart_contract(env):
    client, _, _, _ = env
    body = client.get("/bart?station=dubl").json()
    stop = body["stops"][0]
    assert (stop["id"], stop["name"]) == ("DUBL", "Dublin/Pleasanton")
    assert [(a["line"], a["dest"], a["minutes"], a["color"]) for a in stop["arrivals"]] == [
        ("Blue", "Daly City", 19, "#0099CC"), ("Blue", "Daly City", 39, "#0099CC")]
    assert [a["cars"] for a in stop["arrivals"]] == [6, 6]


@pytest.mark.parametrize("length", [None, "", "0", "n/a"])
def test_bart_unknown_length_is_omitted(length):
    doc = json.loads((FIX / "bart_dubl.json").read_bytes())
    est = doc["root"]["station"][0]["etd"][0]["estimate"][0]
    if length is None:
        del est["length"]
    else:
        est["length"] = length
    arrivals = parse_bart(json.dumps(doc).encode(), "DUBL", T0)["arrivals"]
    assert len(arrivals) == 2
    assert "cars" not in arrivals[0] and arrivals[1]["cars"] == 6


def test_cache_hits_upstream_once(env):
    client, up, clock, _ = env
    client.get("/muni?stops=17874")
    clock["now"] += 60_000
    client.get("/muni?stops=17874")
    assert len(up.calls) == 1
    clock["now"] += 31_000  # past the 90 s TTL
    client.get("/muni?stops=17874")
    assert len(up.calls) == 2


def test_minutes_count_down_from_cache(env):
    client, _, clock, _ = env
    client.get("/muni?stops=17874")
    clock["now"] += 60_000
    mins = [a["minutes"] for a in client.get("/muni?stops=17874").json()["stops"][0]["arrivals"]]
    assert mins == [2, 10, 21]


@pytest.mark.parametrize("fail", ["500", "timeout"])
def test_stale_on_upstream_failure(env, fail):
    client, up, clock, _ = env
    client.get("/muni?stops=17874")
    up.fail = fail
    clock["now"] += 120_000
    body = client.get("/muni?stops=17874").json()
    assert body["stale"] is True and body["updated"] == T0
    assert body["stops"][0]["error"].startswith("upstream_")
    assert body["stops"][0]["arrivals"]  # last good data still served


@pytest.mark.parametrize("fail,status,code", [("500", 502, "upstream_http_500"), ("timeout", 504, "upstream_timeout")])
def test_error_without_cache(env, fail, status, code):
    client, up, _, _ = env
    up.fail = fail
    r = client.get("/muni?stops=17874")
    assert r.status_code == status
    assert r.json() == {"v": 1, "error": code, "message": "Upstream unavailable and no cached data."}


def test_allowlist(env):
    client, up, _, _ = env
    assert client.get("/muni?stops=13915").status_code == 403
    assert client.get("/bart?station=EMBR").json()["error"] == "station_not_allowed"
    assert up.calls == []


def test_default_serves_all_allowlisted_stops(env):
    client, _, _, _ = env
    ids = [s["id"] for s in client.get("/muni").json()["stops"]]
    assert ids == ["17874", "17355"]


def test_per_ip_rate_limit(env):
    client, _, _, _ = env
    codes = [client.get("/bart").status_code for _ in range(21)]
    assert codes[:20] == [200] * 20 and codes[20] == 429
    assert client.get("/health").status_code == 200  # health is exempt


def test_511_budget(env):
    client, up, _, _ = env
    st = client.app.state.st
    st.calls_511.extend([time.monotonic()] * st.cfg.muni_budget)
    r = client.get("/muni?stops=17874")
    assert r.status_code == 503 and r.json()["error"] == "upstream_budget_exhausted"
    assert up.calls == []


def test_key_never_leaks(env):
    client, up, clock, sink = env
    texts = [client.get("/muni").text, client.get("/health").text]
    up.fail = "500"
    clock["now"] += 200_000
    texts.append(client.get("/muni").text)
    assert SECRET in str(up.calls[0].url)  # it is sent upstream...
    for t in texts + sink.lines:
        assert SECRET not in t  # ...and never appears in responses or logs
    assert not any("\"logger\":\"httpx" in line for line in sink.lines)  # client URL logs are off
    assert all(json.loads(line) for line in sink.lines)  # logs are JSON lines


def test_health(env):
    client, _, _, _ = env
    assert client.get("/health").json() == {"ok": True, "v": 1, "key_511": True, "budget_511_left": 55, "cached": 0}


@pytest.mark.parametrize("stop_id,dest", [("17874", "Sunnydale"), ("17355", "Chinatown")])
def test_real_511_recordings(stop_id, dest):
    """Recorded live 511 responses (Dec 2026) parse into T arrivals in the right direction."""
    from bridge import config, sources

    cfg = config.load(str(ROOT / "config.toml"))
    stop = sources.parse_511((FIX / f"511_{stop_id}.json").read_bytes(), cfg.muni_stops[stop_id], cfg.muni_colors)
    assert stop["arrivals"], "recording should contain arrivals"
    assert all(a["line"] == "T" and dest in a["dest"] and a["color"] == "#BF2B45" for a in stop["arrivals"])
    assert [a["at"] for a in stop["arrivals"]] == sorted(a["at"] for a in stop["arrivals"])


def test_bart_station_allowlist_and_default(env):
    client, up, _, _ = env
    for code in ("24TH", "16th", "CIVC", "POWL"):
        assert client.get(f"/bart?station={code}").status_code == 200
    client.get("/bart")
    assert up.calls[-1].url.params["orig"] == "DUBL"  # default stays DUBL, not alphabetical


def test_access_log_fields_and_levels(env):
    client, _, _, sink = env
    for _ in range(21):
        client.get("/bart", headers={"User-Agent": "widget/1"})
    logs = [json.loads(line) for line in sink.lines]
    req = [x for x in logs if x["msg"] == "request"]
    assert req and req[0]["ua"] == "widget/1" and req[0]["status"] == 200
    limited = [x for x in logs if x["msg"] == "rate limited"]
    assert len(limited) == 1 and limited[0]["level"] == "warning" and limited[0]["status"] == 429


def test_local_healthcheck_not_logged(env):
    client, _, _, sink = env
    local = TestClient(main.app, client=("127.0.0.1", 50000))
    assert local.get("/health").status_code == 200
    assert not any("/health" in line for line in sink.lines)
    client.get("/health")  # a remote caller is still logged
    assert any('"path":"/health"' in line for line in sink.lines)
