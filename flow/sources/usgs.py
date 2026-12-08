"""USGS stream gauges: discovery near a point, site metadata (drainage area),
and 15-minute discharge / gage height.

Uses the long-standing NWIS Water Services. USGS is moving to the new Water
Data OGC API (api.waterdata.usgs.gov); `iv` falls back to it if NWIS fails."""
from __future__ import annotations

import csv
import io
from typing import Optional

from ..http import Http, HttpError
from ..store import Obs, Site
from .geo import bbox_around, haversine_km

NWIS = "https://waterservices.usgs.gov/nwis"
OGC = "https://api.waterdata.usgs.gov/ogcapi/v0"
PARAMS = {"00060": ("discharge", "ft3/s"), "00065": ("gage_height", "ft")}
SQMI_TO_KM2 = 2.58999


def parse_rdb(text: str) -> list[dict]:
    lines = [l for l in text.splitlines() if l and not l.startswith("#")]
    if len(lines) < 2:
        return []
    header, rows = lines[0], lines[2:]  # line 1 is the column-format row
    return list(csv.DictReader(io.StringIO("\n".join([header] + rows)), delimiter="\t"))


def _f(v: Optional[str]) -> Optional[float]:
    try:
        return float(v) if v not in (None, "") else None
    except ValueError:
        return None


def _site_from_rdb(row: dict, lat: Optional[float] = None, lon: Optional[float] = None) -> Site:
    slat, slon = _f(row.get("dec_lat_va")), _f(row.get("dec_long_va"))
    area_sqmi = _f(row.get("drain_area_va"))
    elev_ft = _f(row.get("alt_va"))
    meta = {
        "usgs_id": row["site_no"],
        "drain_area_sqmi": area_sqmi,
        "drain_area_km2": round(area_sqmi * SQMI_TO_KM2, 3) if area_sqmi else None,
        "huc": row.get("huc_cd"),
    }
    if lat is not None and slat is not None:
        meta["distance_km"] = round(haversine_km(lat, lon, slat, slon), 2)
    return Site(id=f"usgs:{row['site_no']}", kind="usgs_gauge", name=row.get("station_nm", ""),
                lat=slat, lon=slon, elevation_m=round(elev_ft * 0.3048, 1) if elev_ft is not None else None,
                meta=meta)


def sites_near(http: Http, lat: float, lon: float, radius_km: float = 25.0) -> list[Site]:
    """Active stream gauges with real-time data within radius_km, nearest first."""
    w, s, e, n = bbox_around(lat, lon, radius_km)
    text = http.get_text(f"{NWIS}/site/", {
        "format": "rdb", "bBox": f"{w:.5f},{s:.5f},{e:.5f},{n:.5f}", "siteType": "ST",
        "siteStatus": "active", "hasDataTypeCd": "iv", "siteOutput": "expanded"})
    sites = [_site_from_rdb(r, lat, lon) for r in parse_rdb(text) if r.get("site_no")]
    sites = [st for st in sites if st.meta.get("distance_km", 0) <= radius_km]
    return sorted(sites, key=lambda st: st.meta.get("distance_km", 0))


def site_info(http: Http, site_ids: list[str]) -> list[Site]:
    if not site_ids:
        return []
    text = http.get_text(f"{NWIS}/site/", {"format": "rdb", "sites": ",".join(site_ids), "siteOutput": "expanded"})
    return [_site_from_rdb(r) for r in parse_rdb(text) if r.get("site_no")]


def iv(http: Http, site_ids: list[str], period: str = "P7D") -> list[Obs]:
    if not site_ids:
        return []
    try:
        return _iv_nwis(http, site_ids, period)
    except (HttpError, KeyError, ValueError):
        out: list[Obs] = []
        for sid in site_ids:
            out += _iv_ogc(http, sid, period)
        return out


def _iv_nwis(http: Http, site_ids: list[str], period: str) -> list[Obs]:
    data = http.get_json(f"{NWIS}/iv/", {"format": "json", "sites": ",".join(site_ids),
                                         "parameterCd": ",".join(PARAMS), "period": period,
                                         "siteStatus": "all"},
                         archive="usgs-iv")
    out: list[Obs] = []
    for ts in data["value"]["timeSeries"]:
        sid = ts["sourceInfo"]["siteCode"][0]["value"]
        code = ts["variable"]["variableCode"][0]["value"]
        if code not in PARAMS:
            continue
        var, unit = PARAMS[code]
        nodata = ts["variable"].get("noDataValue")
        for block in ts["values"]:
            for v in block["value"]:
                val = _f(v["value"])
                if val is None or val == nodata:
                    continue
                out.append(Obs("usgs", f"usgs:{sid}", var, _to_utc(v["dateTime"]), val, unit))
    return out


def _iv_ogc(http: Http, site_id: str, period: str) -> list[Obs]:
    out: list[Obs] = []
    for code, (var, unit) in PARAMS.items():
        data = http.get_json(f"{OGC}/collections/continuous/items", {
            "monitoring_location_id": f"USGS-{site_id}", "parameter_code": code,
            "time": period, "f": "json", "limit": 10000})
        for feat in data.get("features", []):
            p = feat.get("properties", {})
            val = _f(str(p.get("value")))
            if val is not None:
                out.append(Obs("usgs", f"usgs:{site_id}", var, _to_utc(p["time"]), val,
                               p.get("unit_of_measure") or unit))
    return out


def _to_utc(ts: str) -> str:
    import datetime as dt
    t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return t.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat()
