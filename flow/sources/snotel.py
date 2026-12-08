"""NRCS SNOTEL (AWDB REST): snow water equivalent, snow depth, precipitation
and temperature at the stations nearest a canyon."""
from __future__ import annotations

import datetime as dt

from ..http import Http
from ..store import Obs, Site
from .geo import haversine_km

API = "https://wcc.sc.egov.usda.gov/awdbRestApi/services/v1"
ELEMENTS = {"WTEQ": ("swe", "in"), "SNWD": ("snow_depth", "in"), "PREC": ("precip_accum", "in"),
            "TOBS": ("temperature", "degF")}


def stations_near(http: Http, lat: float, lon: float, state: str = "WA",
                  max_km: float = 60.0, limit: int = 3) -> list[Site]:
    data = http.get_json(f"{API}/stations", {"stationTriplets": f"*:{state}:SNTL", "activeOnly": "true",
                                             "returnForecastPointMetadata": "false"})
    sites = []
    for s in data:
        if s.get("latitude") is None:
            continue
        d = haversine_km(lat, lon, s["latitude"], s["longitude"])
        if d <= max_km:
            elev_ft = s.get("elevation")
            sites.append(Site(id=f"snotel:{s['stationTriplet']}", kind="snotel", name=s.get("name", ""),
                              lat=s["latitude"], lon=s["longitude"],
                              elevation_m=round(elev_ft * 0.3048, 1) if elev_ft is not None else None,
                              meta={"triplet": s["stationTriplet"], "distance_km": round(d, 2)}))
    return sorted(sites, key=lambda st: st.meta["distance_km"])[:limit]


def daily(http: Http, triplets: list[str], days: int = 30) -> list[Obs]:
    if not triplets:
        return []
    end = dt.date.today()
    data = http.get_json(f"{API}/data", {
        "stationTriplets": ",".join(triplets), "elements": ",".join(ELEMENTS), "duration": "DAILY",
        "beginDate": (end - dt.timedelta(days=days)).isoformat(), "endDate": end.isoformat()},
        archive="snotel-daily")
    out: list[Obs] = []
    for station in data:
        sid = f"snotel:{station['stationTriplet']}"
        for series in station.get("data", []):
            code = series.get("stationElement", {}).get("elementCode")
            if code not in ELEMENTS:
                continue
            var, unit = ELEMENTS[code]
            unit = series["stationElement"].get("storedUnitCode", unit)
            for v in series.get("values", []):
                if v.get("value") is None:
                    continue
                t = dt.datetime.fromisoformat(v["date"]).replace(tzinfo=dt.timezone.utc).isoformat()
                out.append(Obs("snotel", sid, var, t, float(v["value"]), unit))
    return out
