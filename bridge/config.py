"""Load config.toml and secrets. Secrets come from env or *_FILE (Docker secrets)."""

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

# BART's shared public key, published on bart.gov for everyone to use.
BART_PUBLIC_KEY = "MW9S-E7SL-26DU-VV8V"


@dataclass(frozen=True)
class MuniStop:
    id: str
    name: str
    lines: frozenset[str]


@dataclass(frozen=True)
class Config:
    muni_agency: str
    muni_ttl: float
    muni_budget: int
    muni_max: int
    muni_stops: dict[str, MuniStop]
    muni_colors: dict[str, str]
    bart_ttl: float
    bart_max: int
    bart_stations: tuple[str, ...]  # config order; first is the default
    ip_per_minute: int
    key_511: str | None
    key_bart: str


def _secret(name: str) -> str | None:
    path = os.environ.get(f"{name}_FILE")
    if path:
        return Path(path).read_text().strip() or None
    return os.environ.get(name) or None


def load(path: str | None = None) -> Config:
    path = path or os.environ.get("BRIDGE_CONFIG", "config.toml")
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    muni, bart = raw["muni"], raw["bart"]
    stops = {
        str(s["id"]): MuniStop(str(s["id"]), s["name"], frozenset(s.get("lines", [])))
        for s in muni["stops"]
    }
    return Config(
        muni_agency=muni.get("agency", "SF"),
        muni_ttl=float(muni.get("cache_ttl_s", 90)),
        muni_budget=int(muni.get("budget_per_hour", 55)),
        muni_max=int(muni.get("max_arrivals", 6)),
        muni_stops=stops,
        muni_colors=dict(muni.get("colors", {})),
        bart_ttl=float(bart.get("cache_ttl_s", 60)),
        bart_max=int(bart.get("max_arrivals", 6)),
        bart_stations=tuple(dict.fromkeys(s.upper() for s in bart["stations"])),
        ip_per_minute=int(raw.get("limits", {}).get("requests_per_minute", 20)),
        key_511=_secret("API_511_KEY"),
        key_bart=_secret("BART_API_KEY") or BART_PUBLIC_KEY,
    )
