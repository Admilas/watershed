"""NOAA National Water Prediction Service.

- Gauges with an official river forecast: observed + forecast stage and flow.
- National Water Model streamflow for a reach (NWM feature id / NHDPlus COMID):
  analysis, short range (18 h), medium range (10 days) and long range.
"""
from __future__ import annotations

import datetime as dt
from typing import Optional

from ..http import Http, HttpError
from ..store import Obs

API = "https://api.water.noaa.gov/nwps/v1"
KCFS = {"kcfs": 1000.0, "cfs": 1.0}
NWM_SERIES = ["analysis_assimilation", "short_range", "medium_range", "long_range"]


def _utc(t: str) -> str:
    return dt.datetime.fromisoformat(t.replace("Z", "+00:00")).astimezone(dt.timezone.utc).isoformat()


def gauge(http: Http, gauge_id: str) -> Optional[dict]:
    """gauge_id may be an NWS LID or a USGS site number. None if NWPS doesn't know it."""
    try:
        return http.get_json(f"{API}/gauges/{gauge_id}")
    except HttpError as e:
        if e.status in (400, 404):
            return None
        raise


def stageflow(http: Http, site_id: str, gauge_id: str) -> list[Obs]:
    data = http.get_json(f"{API}/gauges/{gauge_id}/stageflow", archive=f"nwps-stageflow-{gauge_id}")
    out: list[Obs] = []
    for part, is_fc in (("observed", False), ("forecast", True)):
        block = data.get(part) or {}
        issued = _utc(block["issuedTime"]) if is_fc and block.get("issuedTime") else ""
        pu, su = block.get("primaryUnits", ""), block.get("secondaryUnits", "")
        for row in block.get("data", []):
            t = _utc(row["validTime"])
            if row.get("primary") not in (None, -999):
                out.append(Obs("nwps", site_id, "stage", t, float(row["primary"]), pu, is_fc, issued))
            if row.get("secondary") not in (None, -999):
                mult = KCFS.get(su, 1.0)
                out.append(Obs("nwps", site_id, "discharge", t, float(row["secondary"]) * mult,
                               "ft3/s" if su in KCFS else su, is_fc, issued))
    return out


def nwm_reach(http: Http, site_id: str, reach_id: str) -> list[Obs]:
    # NWPS takes one series per request ("a,b" is rejected with a 400), and
    # some series (medium/long range) are sometimes empty for hours.
    out: list[Obs] = []
    for series in NWM_SERIES:
        try:
            data = http.get_json(f"{API}/reaches/{reach_id}/streamflow", {"series": series},
                                 archive=f"nwm-{reach_id}-{series}")
        except HttpError as e:
            if e.status in (400, 404):
                continue
            raise
        block = data.get(_camel(series)) or data.get(series) or {}
        for member, sub in _members(block):
            issued = _utc(sub["referenceTime"]) if sub.get("referenceTime") else ""
            unit = sub.get("units", "ft3/s")
            var = f"nwm_{series}" + (f"_{member}" if member else "")
            is_fc = series != "analysis_assimilation"
            for row in sub.get("data", []):
                if row.get("flow") is None:
                    continue
                out.append(Obs("nwm", site_id, var, _utc(row["validTime"]), float(row["flow"]),
                               "ft3/s" if unit in ("ft³/s", "cfs") else unit, is_fc, issued if is_fc else ""))
    return out


def _camel(s: str) -> str:
    head, *rest = s.split("_")
    return head + "".join(w.title() for w in rest)


def _members(block: dict):
    """NWPS nests ensemble members (series -> mean / member1 ...) for some series."""
    if "series" in block and isinstance(block["series"], dict):
        yield "", block["series"]
        return
    for k, v in block.items():
        if isinstance(v, dict) and "data" in v:
            yield ("" if k in ("series", "mean") else k), v
