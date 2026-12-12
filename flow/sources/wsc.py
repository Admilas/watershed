"""Water Survey of Canada hydrometric gauges, through Environment Canada's
OGC API (api.weather.gc.ca). Used for British Columbia canyons.

Daily means (approved, from HYDAT) usually lag a year or more behind; the
real-time collection only keeps the last ~30 days. Flows are converted to
cfs so they mix with USGS gauges.
"""
from __future__ import annotations

import re
from typing import Optional

from ..http import Http

API = "https://api.weather.gc.ca/collections"
M3S_TO_CFS = 35.3147

# Below a dam, a lake outlet or a diversion, so they don't behave like a
# natural creek. Name patterns catch most; these are known by number.
REGULATED_WSC = {
    "08GA043",  # Cheakamus River near Brackendale: below Daisy Lake dam
    "08GA014",  # Cheakamus River near Cheekye: same
    "08GA045",  # Rainy River below intake
    "08GA028",  # Seymour River at Seymour Falls dam
    "08GA030",  # Seymour River near North Vancouver: below Seymour Falls dam
    "08GA031",  # Capilano River at canyon: below Cleveland dam
    "08MH002",  # Coquitlam River at Port Coquitlam: below Coquitlam dam
}
REGULATED_NAME = re.compile(r"\bDAM\b|INTAKE|DIVERSION|\bLAKE\b|RESERVOIR|OUTLET|POWER|TAILRACE|CANAL", re.I)


def is_regulated(station: str, name: str) -> bool:
    return station in REGULATED_WSC or bool(REGULATED_NAME.search(name or ""))


def _items(http: Http, collection: str, params: dict) -> list[dict]:
    """All features of a query, following the API's offset paging."""
    out: list[dict] = []
    limit = int(params.get("limit", 10000))
    offset = 0
    while True:
        page = http.get_json(f"{API}/{collection}/items", {**params, "f": "json", "limit": limit, "offset": offset})
        feats = page.get("features", [])
        out += feats
        if len(feats) < limit:
            return out
        offset += limit


def stations(http: Http, bbox: tuple[float, float, float, float]) -> list[dict]:
    """Discharge stations in bbox (W, S, E, N) with a drainage area, minus
    regulated ones, in the same shape as flow.calibrate's USGS sites."""
    w, s, e, n = bbox
    out = []
    for f in _items(http, "hydrometric-stations", {"bbox": f"{w},{s},{e},{n}", "limit": 500}):
        p = f["properties"]
        area = p.get("DRAINAGE_AREA_EFFECT") or p.get("DRAINAGE_AREA_GROSS")
        if not area or is_regulated(p["STATION_NUMBER"], p.get("STATION_NAME", "")):
            continue
        lon, lat = f["geometry"]["coordinates"][:2]
        out.append({"usgs_id": p["STATION_NUMBER"], "network": "wsc", "name": p.get("STATION_NAME", ""),
                    "lat": round(lat, 6), "lon": round(lon, 6), "area_km2": round(float(area), 3),
                    "area_sqmi": round(float(area) / 2.58999, 3), "huc8": "", "elev_m": None,
                    "active": p.get("STATUS_EN") == "Active", "real_time": bool(p.get("REAL_TIME"))})
    return out


def daily_mean(http: Http, station: str, start: str, end: str) -> dict[str, float]:
    """{date: cfs} of daily mean discharge from HYDAT."""
    feats = _items(http, "hydrometric-daily-mean", {
        "STATION_NUMBER": station, "datetime": f"{start}/{end}", "properties": "DATE,DISCHARGE"})
    out = {}
    for f in feats:
        q = f["properties"].get("DISCHARGE")
        if q is not None and q >= 0:
            out[f["properties"]["DATE"][:10]] = round(q * M3S_TO_CFS, 2)
    return out


def realtime(http: Http, station: str, start: Optional[str] = None) -> list[tuple[str, float]]:
    """[(iso time, cfs)] of provisional real-time discharge (last ~30 days)."""
    params = {"STATION_NUMBER": station, "properties": "DATETIME,DISCHARGE", "sortby": "DATETIME"}
    if start:
        params["datetime"] = f"{start}/.."
    out = []
    for f in _items(http, "hydrometric-realtime", params):
        q = f["properties"].get("DISCHARGE")
        if q is not None and q >= 0:
            out.append((f["properties"]["DATETIME"], round(q * M3S_TO_CFS, 2)))
    return out
