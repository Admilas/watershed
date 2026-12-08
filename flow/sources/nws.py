"""National Weather Service: gridded forecast (QPF, snowfall, temperature,
snow level) and active alerts such as flood and flash-flood watches."""
from __future__ import annotations

import datetime as dt
import re

from ..http import Http
from ..store import Event, Obs

API = "https://api.weather.gov"
HEADERS = {"Accept": "application/geo+json"}
GRID_VARS = {
    "quantitativePrecipitation": "qpf",
    "snowfallAmount": "snowfall",
    "temperature": "temperature",
    "snowLevel": "snow_level",
    "probabilityOfPrecipitation": "pop",
}
UNIT_MAP = {"wmoUnit:mm": "mm", "wmoUnit:degC": "degC", "wmoUnit:m": "m", "wmoUnit:percent": "%"}
DURATION = re.compile(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?)?")


def _interval(valid_time: str) -> tuple[str, int]:
    start, dur = valid_time.split("/")
    m = DURATION.fullmatch(dur)
    hours = (int(m.group(1) or 0) * 24 + int(m.group(2) or 0)) if m else 1
    t = dt.datetime.fromisoformat(start).astimezone(dt.timezone.utc).isoformat()
    return t, max(hours, 1)


def gridpoint_forecast(http: Http, site_id: str, lat: float, lon: float) -> list[Obs]:
    meta = http.get_json(f"{API}/points/{lat:.4f},{lon:.4f}", headers=HEADERS)
    grid_url = meta["properties"]["forecastGridData"]
    grid = http.get_json(grid_url, headers=HEADERS, archive=f"nws-grid-{site_id.replace(':', '_')}")
    props = grid["properties"]
    issued = props.get("updateTime") or dt.datetime.now(dt.timezone.utc).isoformat()
    issued = dt.datetime.fromisoformat(issued).astimezone(dt.timezone.utc).isoformat()
    out: list[Obs] = []
    for key, var in GRID_VARS.items():
        block = props.get(key) or {}
        unit = UNIT_MAP.get(block.get("uom", ""), block.get("uom", ""))
        for item in block.get("values", []):
            if item.get("value") is None:
                continue
            start, hours = _interval(item["validTime"])
            name = f"{var}_{hours}h" if var in ("qpf", "snowfall") else var
            out.append(Obs("nws", site_id, name, start, float(item["value"]), unit,
                           is_forecast=True, issued_at=issued))
    return out


def alerts(http: Http, site_id: str, lat: float, lon: float) -> list[Event]:
    data = http.get_json(f"{API}/alerts/active", {"point": f"{lat:.4f},{lon:.4f}"}, headers=HEADERS)
    out = []
    for feat in data.get("features", []):
        p = feat.get("properties", {})
        out.append(Event("nws", site_id, "alert", p.get("id") or feat.get("id", ""), p.get("onset") or p.get("sent"),
                         {k: p.get(k) for k in ("event", "severity", "certainty", "urgency", "headline",
                                                "description", "instruction", "onset", "ends", "expires",
                                                "areaDesc")}))
    return out
