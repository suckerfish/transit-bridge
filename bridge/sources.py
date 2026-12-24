"""Parse upstream payloads into the v1 contract's stop shape (arrivals carry absolute 'at')."""

import json
from datetime import datetime

from .config import MuniStop


class ParseError(Exception):
    pass


def _iso_ms(value: str | None) -> int | None:
    if not value:
        return None
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)


def _text(value) -> str:
    # SIRI fields may be a string, a list of strings, or {"value": ...}.
    if isinstance(value, list):
        value = value[0] if value else ""
    if isinstance(value, dict):
        value = value.get("value", "")
    return str(value or "")


def parse_511(body: bytes, stop: MuniStop, colors: dict[str, str]) -> dict:
    """511 StopMonitoring JSON. 511 prefixes the body with a UTF-8 BOM."""
    try:
        doc = json.loads(body.decode("utf-8-sig"))
        delivery = doc["ServiceDelivery"]["StopMonitoringDelivery"]
    except (ValueError, KeyError, TypeError) as e:
        raise ParseError(f"511 payload: {e.__class__.__name__}") from e
    if isinstance(delivery, list):
        delivery = delivery[0] if delivery else {}
    visits = delivery.get("MonitoredStopVisit") or []

    name = stop.name
    arrivals = []
    for visit in visits:
        journey = visit.get("MonitoredVehicleJourney") or {}
        line = _text(journey.get("LineRef"))
        if stop.lines and line not in stop.lines:
            continue
        call = journey.get("MonitoredCall") or {}
        at = (
            _iso_ms(call.get("ExpectedArrivalTime"))
            or _iso_ms(call.get("ExpectedDepartureTime"))
            or _iso_ms(call.get("AimedArrivalTime"))
            or _iso_ms(call.get("AimedDepartureTime"))
        )
        if at is None:
            continue
        item = {"line": line, "dest": _text(journey.get("DestinationName")), "at": at}
        if line in colors:
            item["color"] = colors[line]
        arrivals.append(item)
    arrivals.sort(key=lambda a: a["at"])
    return {"id": stop.id, "name": name, "arrivals": arrivals}


def parse_bart(body: bytes, station: str, fetched_ms: int) -> dict:
    """BART legacy ETD JSON. Minutes are relative to fetch time; 'Leaving' means 0."""
    try:
        root = json.loads(body.decode("utf-8-sig"))["root"]
    except (ValueError, KeyError, TypeError) as e:
        raise ParseError(f"BART payload: {e.__class__.__name__}") from e
    stations = root.get("station") or []
    if not stations:
        # BART returns no station when nothing runs (e.g. overnight).
        return {"id": station, "name": station, "arrivals": []}
    st = stations[0]
    arrivals = []
    for etd in st.get("etd") or []:
        for est in etd.get("estimate") or []:
            if est.get("cancelflag") == "1":
                continue
            raw = str(est.get("minutes", ""))
            minutes = 0 if raw.lower() == "leaving" else int(raw) if raw.isdigit() else None
            if minutes is None:
                continue
            item = {
                "line": str(est.get("color", "")).title(),
                "dest": etd.get("destination", ""),
                "at": fetched_ms + minutes * 60_000,
            }
            if est.get("hexcolor"):
                item["color"] = est["hexcolor"].upper()
            length = str(est.get("length", ""))
            if length.isdecimal() and int(length) > 0:
                item["cars"] = int(length)
            arrivals.append(item)
    arrivals.sort(key=lambda a: a["at"])
    return {"id": st.get("abbr", station), "name": st.get("name", station), "arrivals": arrivals}
