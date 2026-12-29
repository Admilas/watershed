"""Turn what the ingest stored for one canyon into a flow report and a
condition report.

Flow report
  Gauge transfer: each nearby USGS gauge's current flow is scaled to the
  canyon's catchment by drainage area, Q = Qg * (A / Ag) ** b. Up to three
  donors are blended, preferring gauges of similar size and close by; their
  spread is the range. Forecasts (NWS river forecast or National Water Model
  at a donor gauge) are scaled by the same ratio.

Condition report
  Recent and forecast rain and snow over the catchment (Open-Meteo, NWS),
  freezing level against the catchment's elevation, snowpack (SNOTEL),
  active NWS alerts, and what the RopeWiki page says about flow.

These are first-pass estimates from public data, not observations. The report
says so, and says how much each number rests on.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
from typing import Optional

from . import tripreports
from .store import Store

# Tuned by backtesting on gauged Washington creeks (python -m flow.calibrate
# tune); see flow/calibration/REPORT.md. Falls back to the hand-set values.
_CAL_FILE = os.path.join(os.path.dirname(__file__), "calibration", "params.json")


def _load_calibration() -> dict:
    try:
        with open(_CAL_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


CALIBRATION = _load_calibration()
_P = CALIBRATION.get("params", {})
DEFAULT_EXPONENT = float(_P.get("exponent", 0.85))
DIST_SCALE_KM = float(_P.get("dist_scale_km", 40.0))
MAX_DONORS = int(_P.get("max_donors", 3))
ERROR_MODEL = CALIBRATION.get("error_model")
HEAVY_RAIN_72H_MM = 50.0
MODERATE_RAIN_72H_MM = 20.0


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso(t: dt.datetime) -> str:
    return t.replace(microsecond=0).isoformat()


def _parse(t: str) -> dt.datetime:
    return dt.datetime.fromisoformat(t)


class Reader:
    def __init__(self, store: Store):
        self.db = store.db

    def series(self, site_id: str, variable: str, start: dt.datetime, end: dt.datetime,
               forecast: Optional[bool] = None, source: Optional[str] = None) -> list[tuple[str, float]]:
        """Values in [start, end). For forecasts, only the latest issue for each time."""
        q = ["SELECT time, value, issued_at FROM observations WHERE site_id=? AND variable=? AND time>=? AND time<?"]
        args: list = [site_id, variable, _iso(start), _iso(end)]
        if forecast is not None:
            q.append("AND is_forecast=?")
            args.append(int(forecast))
        if source:
            q.append("AND source=?")
            args.append(source)
        rows = self.db.execute(" ".join(q) + " ORDER BY time, issued_at", args).fetchall()
        latest: dict[str, float] = {}
        for t, v, _ in rows:  # later issued_at overwrites earlier
            if v is not None:
                latest[t] = v
        return sorted(latest.items())

    def latest(self, site_id: str, variable: str, before: dt.datetime, max_age_h: float = 48):
        row = self.db.execute(
            "SELECT time, value FROM observations WHERE site_id=? AND variable=? AND is_forecast=0 "
            "AND time<=? AND time>=? ORDER BY time DESC LIMIT 1",
            (site_id, variable, _iso(before), _iso(before - dt.timedelta(hours=max_age_h)))).fetchone()
        return (row[0], row[1]) if row else None

    def value_near(self, site_id: str, variable: str, at: dt.datetime, window_h: float = 2):
        row = self.db.execute(
            "SELECT time, value FROM observations WHERE site_id=? AND variable=? AND is_forecast=0 "
            "AND time BETWEEN ? AND ? ORDER BY ABS(julianday(time) - julianday(?)) LIMIT 1",
            (site_id, variable, _iso(at - dt.timedelta(hours=window_h)), _iso(at + dt.timedelta(hours=window_h)),
             _iso(at))).fetchone()
        return row[1] if row else None

    def sites(self, kind: str) -> list[dict]:
        rows = self.db.execute("SELECT id, name, lat, lon, elevation_m, meta FROM sites WHERE kind=?", (kind,))
        return [{"id": r[0], "name": r[1], "lat": r[2], "lon": r[3], "elevation_m": r[4],
                 "meta": json.loads(r[5] or "{}")} for r in rows]

    def site(self, site_id: str) -> Optional[dict]:
        r = self.db.execute("SELECT id, name, lat, lon, elevation_m, meta FROM sites WHERE id=?", (site_id,)).fetchone()
        return {"id": r[0], "name": r[1], "lat": r[2], "lon": r[3], "elevation_m": r[4],
                "meta": json.loads(r[5] or "{}")} if r else None

    def events(self, site_id: str, source: str, kind: str) -> list[dict]:
        rows = self.db.execute("SELECT key, time, payload FROM events WHERE site_id=? AND source=? AND kind=?",
                               (site_id, source, kind))
        return [{"key": r[0], "time": r[1], **json.loads(r[2] or "{}")} for r in rows]


# ---------------------------------------------------------------- flow


# Gauges whose flow is set by a dam, diversion or powerhouse say nothing about
# a natural canyon nearby. Most say so in their name; the rest are listed.
REGULATED_NAME = re.compile(
    r"POWER ?PLANT|POWERHOUSE|\bDAM\b|DIVERSION|REGULATING|RESERVOIR|\bLAKE\b|CANAL|DITCH|"
    r"PURIFICATION|PENSTOCK|SPILLWAY|TAILRACE|FLUME", re.I)
REGULATED_USGS = {
    "12116500",  # Cedar River at Cedar Falls: below Masonry Dam (Seattle water supply)
    "12117500",  # Cedar River near Landsburg: below Chester Morse / Masonry Dam
    "12148000",  # South Fork Tolt River near Carnation: below South Fork Tolt Dam
    "12148500",  # Tolt River near Carnation: below South Fork Tolt Dam
    "12143700",  # Boxley Creek near Cedar Falls: fed by seepage from Chester Morse Lake
    "12143900",  # Boxley Creek near Edgewick: same
}


def is_regulated(usgs_id: str, name: str) -> bool:
    return usgs_id in REGULATED_USGS or bool(REGULATED_NAME.search(name or ""))


def donor_score(area_ratio: float, distance_km: float, dist_scale_km: float = DIST_SCALE_KM) -> float:
    """Lower is better: size mismatch (in orders of magnitude) plus distance,
    where dist_scale_km of distance costs as much as a 10x size mismatch."""
    return abs(math.log10(area_ratio)) + distance_km / dist_scale_km


def expected_error(area_ratio: float, distance_km: float, model: Optional[dict] = None) -> Optional[float]:
    """Typical miss (as a fraction, 0.3 = ±30%) that the backtest saw for a
    creek whose best donor had this size ratio and distance."""
    m = model if model is not None else ERROR_MODEL
    if not m:
        return None
    ln_err = (m["intercept"] + m["per_decade_area_mismatch"] * abs(math.log10(area_ratio))
              + m["per_10km"] * distance_km / 10.0)
    return math.exp(max(ln_err, math.log(1.1))) - 1  # never claim better than ±10%


def confidence_label(err: float) -> str:
    if err <= 0.25:
        return "high"
    if err <= 0.5:
        return "medium"
    if err <= 1.0:
        return "low"
    return "very low"


def scale(q: float, area_ratio: float, exponent: float) -> float:
    return q * area_ratio ** exponent


def _trend(now_q: Optional[float], earlier_q: Optional[float]) -> Optional[str]:
    if now_q is None or earlier_q is None or earlier_q <= 0:
        return None
    change = (now_q - earlier_q) / earlier_q
    if change > 0.1:
        return "rising"
    if change < -0.1:
        return "falling"
    return "steady"


def flow_report(r: Reader, canyon_id: str, area_km2: Optional[float], now: dt.datetime,
                exponent: float = DEFAULT_EXPONENT, max_donors: int = MAX_DONORS,
                catchment: Optional[dict] = None) -> dict:
    out: dict = {"method": "gauge transfer", "exponent": exponent, "donors": [], "estimate_cfs": None, "rating": None,
                 "range_cfs": None, "trend": None, "forecast": [], "rain_forecast": [], "confidence": "none",
                 "notes": []}
    if not area_km2:
        out["notes"].append("No catchment area, so flow could not be scaled from gauges.")
        return out

    candidates = []
    skipped_regulated = 0
    for g in r.sites("usgs_gauge"):
        m = g["meta"]
        if canyon_id not in m.get("candidate_for", []) or not m.get("drain_area_km2"):
            continue
        if is_regulated(m.get("usgs_id", ""), g["name"]):
            skipped_regulated += 1
            continue
        latest = r.latest(g["id"], "discharge", now)
        if not latest:
            continue
        ratio = area_km2 / m["drain_area_km2"]
        dist = m.get("near", {}).get(canyon_id, m.get("distance_km")) or 0.0
        rw_linked = (canyon_id in m["ropewiki_linked_for"]) if "ropewiki_linked_for" in m \
            else bool(m.get("linked_by_ropewiki"))
        candidates.append({
            "site_id": g["id"], "usgs_id": m["usgs_id"], "name": g["name"],
            "drain_area_km2": m["drain_area_km2"], "distance_km": dist,
            "linked_by_ropewiki": rw_linked,
            "area_ratio": round(ratio, 4), "score": donor_score(ratio, dist) - (0.3 if rw_linked else 0),
            "time": latest[0], "gauge_cfs": latest[1],
            "gauge_cfs_6h_ago": r.value_near(g["id"], "discharge", _parse(latest[0]) - dt.timedelta(hours=6)),
        })
    if skipped_regulated:
        out["notes"].append(f"Skipped {skipped_regulated} nearby gauge(s) below dams or diversions.")
    if not candidates:
        out["notes"].append("No nearby USGS gauge with recent flow and a known drainage area.")
        return out

    out["gauges_cfs"] = {c["usgs_id"]: c["gauge_cfs"] for c in candidates}
    donors = sorted(candidates, key=lambda c: c["score"])[:max_donors]
    for d in donors:
        d["scaled_cfs"] = round(scale(d["gauge_cfs"], d["area_ratio"], exponent), 1)
        d["trend"] = _trend(d["gauge_cfs"], d["gauge_cfs_6h_ago"])
    best_score = min(d["score"] for d in donors)
    for d in donors:
        d["weight"] = 1.0 / (d["score"] - best_score + 0.1)  # relative to the best, so never negative
    total_w = sum(d["weight"] for d in donors)
    log_est = sum(d["weight"] * math.log(max(d["scaled_cfs"], 0.01)) for d in donors) / total_w
    est = math.exp(log_est)
    scaled = [d["scaled_cfs"] for d in donors]
    out.update(donors=donors, estimate_cfs=round(est, 1), range_cfs=[round(min(scaled), 1), round(max(scaled), 1)],
               trend=donors[0]["trend"])

    best = donors[0]
    ratio_spread = max(scaled) / max(min(scaled), 0.01)
    err = expected_error(best["area_ratio"], best["distance_km"])
    if err is not None:
        out["typical_error_pct"] = round(err * 100)
        out["confidence"] = confidence_label(err)
        if ratio_spread >= 2 and out["confidence"] in ("high", "medium"):
            out["confidence"] = "low" if out["confidence"] == "medium" else "medium"
        n = (CALIBRATION.get("n_creeks") or ERROR_MODEL.get("n_creeks"))
        out["notes"].append(
            f"In backtests on {n} gauged Washington creeks, estimates from a gauge this size and distance "
            f"were typically off by about ±{err * 100:.0f}%.")
    elif 0.2 <= best["area_ratio"] <= 5 and best["distance_km"] < 15 and ratio_spread < 2:
        out["confidence"] = "medium"
    elif 0.02 <= best["area_ratio"] <= 50:
        out["confidence"] = "low"
    else:
        out["confidence"] = "very low"
    if not 0.02 <= best["area_ratio"] <= 50:
        out["notes"].append(
            f"The closest-sized gauge drains {1 / best['area_ratio']:.0f}x the canyon's area, "
            "so the scaled number is rough. Small canyons react faster and harder to storms than big rivers.")
    if len(donors) > 1 and ratio_spread >= 2:
        out["notes"].append("Donor gauges disagree by more than 2x; treat the range as the answer.")

    out["forecast"] = forecast_scaled(r, donors, exponent, now)
    out["rain_forecast"] = rain_forecast(r, canyon_id, area_km2, out["estimate_cfs"], now, catchment=catchment)
    loo = (_rain_model() or {}).get("leave_one_out", {}).get("3")
    if out["rain_forecast"] and loo:
        pct = lambda x: f"±{(math.exp(x) - 1) * 100:.0f}%"
        out["notes"].append(
            f"Rain-driven forecast: tested on {_rain_model().get('n_creeks')} gauged WA creeks with known weather, "
            f"3 days out it was typically off by {pct(loo['model'])} (vs {pct(loo['persistence'])} for "
            "\"no change\"), on top of the error in today's estimate and in the weather forecast.")
    return out


def forecast_scaled(r: Reader, donors: list[dict], exponent: float, now: dt.datetime) -> list[dict]:
    """Daily max of the best available forecast at each donor, scaled to the canyon."""
    end = now + dt.timedelta(days=10)
    for d in donors:
        for source, var, label in (("nwps", "discharge", "NWS river forecast"),
                                   ("nwm", "nwm_medium_range", "National Water Model"),
                                   ("nwm", "nwm_short_range", "National Water Model (18 h)")):
            pts = r.series(d["site_id"], var, now, end, forecast=True, source=source)
            if not pts:
                continue
            daily: dict[str, float] = {}
            for t, v in pts:
                day = t[:10]
                daily[day] = max(daily.get(day, 0.0), v)
            return [{"date": day, "gauge_cfs": round(v, 1), "scaled_cfs": round(scale(v, d["area_ratio"], exponent), 1),
                     "source": label, "gauge": d["usgs_id"]} for day, v in sorted(daily.items())]
    return []


RAIN_MODEL = None


def _rain_model() -> Optional[dict]:
    global RAIN_MODEL
    if RAIN_MODEL is None:
        from .rainmodel import load_model
        RAIN_MODEL = load_model() or {}
    return RAIN_MODEL or None


PACIFIC = dt.timezone(dt.timedelta(hours=-8))  # USGS WA daily values and the rain model use Pacific standard days


def daily_weather(r: "Reader", site_id: str, start: dt.datetime, end: dt.datetime) -> dict[str, dict[str, float]]:
    """Hourly Open-Meteo catchment mean -> {local day: {precip_mm, tmean_c}},
    complete days only."""
    days: dict[str, dict[str, list[float]]] = {}
    for var, key in (("precipitation", "precip_mm"), ("temperature_2m", "tmean_c")):
        for t, v in r.series(site_id, var, start, end):  # analysis + latest forecast
            day = _parse(t).astimezone(PACIFIC).date().isoformat()
            days.setdefault(day, {}).setdefault(key, []).append(v)
    out = {}
    for day, vals in days.items():
        if len(vals.get("precip_mm", [])) >= 20 and vals.get("tmean_c"):
            out[day] = {"precip_mm": sum(vals["precip_mm"]),
                        "tmean_c": sum(vals["tmean_c"]) / len(vals["tmean_c"])}
    return out


def rain_forecast(r: "Reader", canyon_id: str, area_km2: float, q0_cfs: float, now: dt.datetime,
                  days: int = 7, catchment: Optional[dict] = None) -> list[dict]:
    """Roll today's flow estimate forward through the weather forecast over
    the catchment with the rain model trained on gauged WA creeks.

    Rain vs snow is worked out per elevation band of the catchment (from the
    DEM). The weather is the mean of points spread through the catchment, so
    its temperature is taken to be at the catchment's mean elevation."""
    from . import rainmodel
    m = _rain_model()
    if not m or not area_km2 or q0_cfs is None:
        return []
    site = f"{canyon_id}:mean"
    wx = daily_weather(r, site, now - dt.timedelta(days=3), now + dt.timedelta(days=days + 1))
    today = now.astimezone(PACIFIC).date()
    past = [(today - dt.timedelta(days=k)).isoformat() for k in (2, 1)]
    future = [(today + dt.timedelta(days=k)).isoformat() for k in range(1, days + 1)]
    future = [d for d in future if d in wx]
    if not future:
        return []
    depth = r.series(site, "snow_depth", now - dt.timedelta(hours=3), now + dt.timedelta(hours=1))
    swe0 = (depth[-1][1] * 300.0) if depth else 0.0  # m of snow at ~300 kg/m3 -> mm of water
    cm = catchment or {}
    win = rainmodel.water_input(sorted(set(past + [today.isoformat()] + future) & set(wx)), wx, swe0,
                                cm.get("elev_bands_m"), cm.get("elev_mean_m"), m.get("snow"))
    none = (0.0, 0.0)
    w_past = [win.get(past[1], none), win.get(today.isoformat(), none)]
    flows = rainmodel.rollout(m["coef"], q0_cfs, area_km2, w_past, [win.get(d, none) for d in future])
    return [{"date": d, "cfs": round(q, 1), "precip_mm": round(wx[d]["precip_mm"], 1),
             "water_in_mm": round(sum(win.get(d, none)), 1), "melt_mm": round(win.get(d, none)[1], 1)}
            for d, q in zip(future, flows)]


# ---------------------------------------------------------------- conditions


def _sum(pts):
    return round(sum(v for _, v in pts), 1) if pts else None


def condition_report(r: Reader, canyon_id: str, catchment: Optional[dict], now: dt.datetime) -> dict:
    mean_site = f"{canyon_id}:mean"
    h = dt.timedelta(hours=1)
    weather = {
        "past_24h_precip_mm": _sum(r.series(mean_site, "precipitation", now - 24 * h, now)),
        "past_72h_precip_mm": _sum(r.series(mean_site, "precipitation", now - 72 * h, now)),
        "past_72h_snowfall_cm": _sum(r.series(mean_site, "snowfall", now - 72 * h, now)),
        "next_24h_precip_mm": _sum(r.series(mean_site, "precipitation", now, now + 24 * h)),
        "next_72h_precip_mm": _sum(r.series(mean_site, "precipitation", now, now + 72 * h)),
        "next_7d_precip_mm": _sum(r.series(mean_site, "precipitation", now, now + 168 * h)),
        "next_72h_snowfall_cm": _sum(r.series(mean_site, "snowfall", now, now + 72 * h)),
    }
    temps = r.series(mean_site, "temperature_2m", now - 3 * h, now + h)
    weather["temperature_c"] = round(temps[-1][1], 1) if temps else None
    fl = [v for _, v in r.series(mean_site, "freezing_level_height", now, now + 72 * h)]
    weather["freezing_level_next_72h_m"] = [round(min(fl)), round(max(fl))] if fl else None
    snow_depth = r.series(mean_site, "snow_depth", now - 3 * h, now + h)
    weather["snow_depth_m"] = round(snow_depth[-1][1], 2) if snow_depth else None
    nws_qpf = [(t, v) for var in ("qpf_6h", "qpf_1h", "qpf_3h", "qpf_12h")
               for t, v in r.series(canyon_id, var, now - 6 * h, now + 72 * h, forecast=True, source="nws")]
    weather["nws_next_72h_precip_mm"] = _sum(nws_qpf)

    snowpack = []
    for s in r.sites("snotel"):
        if canyon_id not in s["meta"].get("near", {}):
            continue
        s["meta"]["distance_km"] = s["meta"]["near"][canyon_id]
        latest = r.latest(s["id"], "swe", now, max_age_h=72)
        if not latest:
            continue
        week = r.value_near(s["id"], "swe", _parse(latest[0]) - dt.timedelta(days=7), window_h=24)
        snowpack.append({"name": s["name"], "elevation_m": s["elevation_m"],
                         "distance_km": s["meta"].get("distance_km"), "swe_in": latest[1],
                         "swe_change_7d_in": round(latest[1] - week, 1) if week is not None else None})
    snowpack.sort(key=lambda s: s["distance_km"] or 0)

    alerts = [{"event": a.get("event"), "severity": a.get("severity"), "headline": a.get("headline"),
               "onset": a.get("onset"), "ends": a.get("ends") or a.get("expires")}
              for a in r.events(canyon_id, "nws", "alert")
              if not a.get("expires") or _parse(a["expires"]) > now]

    site = r.site(canyon_id) or {"meta": {}}
    hints = next(iter(r.events(canyon_id, "ropewiki", "flow_hints")), {})
    ropewiki = None
    if site["meta"].get("ropewiki_title"):
        ropewiki = {"title": site["meta"]["ropewiki_title"], "url": site["meta"].get("ropewiki_url"),
                    "usgs_sites": hints.get("usgs_sites", []), "cfs_mentions": hints.get("cfs_mentions", [])}

    return {"weather": weather, "snowpack": snowpack, "alerts": alerts, "ropewiki": ropewiki,
            "flags": condition_flags(weather, snowpack, alerts, catchment)}


def snow_cover_flag(sc: Optional[dict]) -> Optional[dict]:
    """Melt-season note from satellite snow cover (snowcover.py result dict).
    Snow left in the catchment in summer keeps feeding the creek; once it is
    gone, flow only falls between rains."""
    if not sc or sc.get("snow_fraction") is None or (sc.get("clear_fraction") or 0) < 0.5:
        return None
    month = int(sc["date"][5:7])
    pct = sc["snow_fraction"] * 100
    seen = sc.get("observed_to") or sc["date"]
    if 5 <= month <= 9 and pct >= 3:
        line = f" above about {sc['snowline_m']:.0f} m" if sc.get("snowline_m") is not None else ""
        return {"level": "info", "text": f"Satellite: snow still covers {pct:.0f}% of the catchment{line} "
                                         f"(seen {seen}); melt is still feeding the creek."}
    if 6 <= month <= 10 and pct < 3:
        return {"level": "info", "text": f"Satellite: the catchment is essentially snow-free (seen {seen}); "
                                         "without rain, flow will keep dropping."}
    return None


def condition_flags(weather: dict, snowpack: list[dict], alerts: list[dict], catchment: Optional[dict]) -> list[dict]:
    """Plain-language warnings, most serious first."""
    flags = []
    for a in alerts:
        ev = (a.get("event") or "").lower()
        if "flood" in ev:
            flags.append({"level": "danger", "text": f"{a['event']} in effect. Flash floods in canyons can be fatal."})
        elif ev:
            flags.append({"level": "warning", "text": f"{a['event']} in effect."})

    rain72 = max(filter(None, [weather.get("next_72h_precip_mm"), weather.get("nws_next_72h_precip_mm")]), default=0)
    if rain72 >= HEAVY_RAIN_72H_MM:
        flags.append({"level": "danger", "text": f"Heavy rain forecast: about {rain72:.0f} mm in the next 72 hours."})
    elif rain72 >= MODERATE_RAIN_72H_MM:
        flags.append({"level": "warning", "text": f"Rain forecast: about {rain72:.0f} mm in the next 72 hours."})

    fl = weather.get("freezing_level_next_72h_m")
    has_snow = (weather.get("snow_depth_m") or 0) > 0.05 or any((s["swe_in"] or 0) > 1 for s in snowpack)
    if fl and catchment and has_snow and rain72 >= MODERATE_RAIN_72H_MM and fl[1] > (catchment.get("elev_mean_m") or 1e9):
        flags.append({"level": "danger",
                      "text": f"Rain on snow: the freezing level rises to about {fl[1]} m, above the catchment's "
                              f"average elevation of {catchment['elev_mean_m']:.0f} m, with rain forecast. "
                              "Expect a fast rise in flow."})

    past72 = weather.get("past_72h_precip_mm") or 0
    if past72 >= MODERATE_RAIN_72H_MM:
        flags.append({"level": "info", "text": f"About {past72:.0f} mm of rain fell in the last 72 hours."})
    melting = [s for s in snowpack if (s.get("swe_change_7d_in") or 0) <= -2]
    if melting:
        flags.append({"level": "info", "text": f"Snowpack is melting at {melting[0]['name']} "
                                               f"({melting[0]['swe_change_7d_in']} in of water in 7 days)."})
    return flags


# ---------------------------------------------------------------- top level


def build(store: Store, canyon_id: str, exponent: float = DEFAULT_EXPONENT, now: Optional[dt.datetime] = None) -> dict:
    now = now or _now()
    r = Reader(store)
    site = r.site(canyon_id) or {"name": canyon_id, "lat": None, "lon": None, "meta": {}}
    catchment = site["meta"].get("catchment")
    flow = flow_report(r, canyon_id, catchment and catchment.get("area_km2"), now, exponent, catchment=catchment)
    flow["rating"] = tripreports.rating_for(site["lat"], site["lon"], flow["estimate_cfs"], flow.get("gauges_cfs"))
    return {
        "canyon": {"id": canyon_id, "name": site["name"], "lat": site["lat"], "lon": site["lon"],
                   "catchment": catchment},
        "generated_at": _iso(now),
        "flow": flow,
        "conditions": condition_report(r, canyon_id, catchment, now),
        "disclaimer": "Estimated from public gauge and weather data, not measured in the canyon. "
                      "Check conditions yourself and turn around if the water looks wrong.",
    }


def _snow_cover_text(sc: dict) -> str:
    if sc.get("snow_fraction") is None:
        return "no clear view of the catchment in the past month."
    when = sc["observed_to"] if sc["observed_from"] == sc["observed_to"] else f"{sc['observed_from']} to {sc['observed_to']}"
    t = f"{sc['snow_fraction'] * 100:.0f}% of the catchment, seen {when}"
    if sc["clear_fraction"] < 0.95:
        t += f" ({100 - sc['clear_fraction'] * 100:.0f}% hidden by cloud)"
    if sc.get("snowline_m") is not None:
        t += f"; snow line about {sc['snowline_m']:.0f} m"
    return t + "." + (f" {sc['note']}" if sc.get("note") else "")


def to_markdown(rep: dict) -> str:
    c, f, cond = rep["canyon"], rep["flow"], rep["conditions"]
    w = cond["weather"]
    lines = [f"# {c['name']} flow and conditions", "",
             f"Generated {rep['generated_at']} for {c['lat']:.5f}, {c['lon']:.5f}" if c["lat"] is not None
             else f"Generated {rep['generated_at']}", ""]
    if c.get("catchment"):
        cm = c["catchment"]
        lines += [f"Catchment: {cm['area_km2']:.2f} km², elevation {cm['elev_min_m']:.0f}–{cm['elev_max_m']:.0f} m "
                  f"(mean {cm['elev_mean_m']:.0f} m)", ""]
    lines += ["## Flow report", ""]
    if f["estimate_cfs"] is not None:
        lines.append(f"**Estimated flow: {f['estimate_cfs']:.0f} cfs** (range {f['range_cfs'][0]:.0f}–"
                     f"{f['range_cfs'][1]:.0f}), {f['trend'] or 'trend unknown'}, confidence {f['confidence']}.")
        lines += ["", "| Gauge | Drains | Distance | Gauge flow | Scaled |", "| --- | --- | --- | --- | --- |"]
        for d in f["donors"]:
            lines.append(f"| {d['name']} ({d['usgs_id']}) | {d['drain_area_km2']:.0f} km² | {d['distance_km']:.0f} km | "
                         f"{d['gauge_cfs']:.0f} cfs | {d['scaled_cfs']:.0f} cfs |")
        if f["forecast"]:
            lines += ["", f"Forecast ({f['forecast'][0]['source']} at {f['forecast'][0]['gauge']}, scaled, daily max):", ""]
            lines += [f"- {p['date']}: {p['scaled_cfs']:.0f} cfs" for p in f["forecast"]]
        if f.get("rain_forecast"):
            lines += ["", "Rain-driven forecast (today's estimate run through the Open-Meteo forecast over the catchment):", "",
                      "| Day | Rain + snow | Water reaching the ground | Flow |", "| --- | --- | --- | --- |"]
            lines += [f"| {p['date']} | {p['precip_mm']:.0f} mm | {p['water_in_mm']:.0f} mm | {p['cfs']:.0f} cfs |"
                      for p in f["rain_forecast"]]
    else:
        lines.append("No flow estimate.")
    rt = f.get("rating")
    if rt:
        lo = "" if rt["loo_exact"] is None else (
            f" Tested on those reports one at a time, it named the reporter's exact rating {rt['loo_exact'] * 100:.0f}% "
            f"of the time and was within one step {rt['loo_within_one'] * 100:.0f}% (always guessing the usual "
            f"rating: {rt['usual_rating_exact'] * 100:.0f}% exact).")
        lines += ["", f"**Likely RopeWiki rating: {rt['rating']}**, from {rt['from']}, using cut points learned "
                      f"from {rt['n_reports']} {rt['canyon']} trip reports ({'; '.join(rt['ranges'])}).{lo}"]
    lines += [f"- {n}" for n in f["notes"]]
    lines += ["", "## Condition report", ""]
    lines += [f"- **{fl['level'].upper()}**: {fl['text']}" for fl in cond["flags"]] or ["- No warnings."]

    def mm(v):
        return "n/a" if v is None else f"{v:.0f} mm"
    lines += ["", f"Rain: last 24 h {mm(w['past_24h_precip_mm'])}, last 72 h {mm(w['past_72h_precip_mm'])}; "
                  f"next 24 h {mm(w['next_24h_precip_mm'])}, next 72 h {mm(w['next_72h_precip_mm'])}, "
                  f"next 7 days {mm(w['next_7d_precip_mm'])}."]
    if w.get("freezing_level_next_72h_m"):
        lines.append(f"Freezing level next 72 h: {w['freezing_level_next_72h_m'][0]}–{w['freezing_level_next_72h_m'][1]} m.")
    for s in cond["snowpack"]:
        ch = "" if s["swe_change_7d_in"] is None else f", {s['swe_change_7d_in']:+} in over 7 days"
        lines.append(f"Snowpack at {s['name']} ({s['elevation_m']:.0f} m): {s['swe_in']} in of water{ch}.")
    sc = cond.get("snow_cover")
    if sc:
        lines += ["", f"Satellite snow cover ({sc['source']}): {_snow_cover_text(sc)}"]
        if sc.get("bands"):
            lines += ["", "| Elevation | Area | Snow | Seen |", "| --- | --- | --- | --- |"]
            lines += [f"| {b['lo_m']:.0f}–{b['hi_m']:.0f} m | {b['area_km2']:.2f} km² | "
                      f"{'n/a' if b['snow_fraction'] is None else '%.0f%%' % (b['snow_fraction'] * 100)} | "
                      f"{b['clear_fraction'] * 100:.0f}% |" for b in sc["bands"]]
    if cond.get("geology"):
        try:
            import geology  # repo root module
            lines += geology.to_markdown(cond["geology"])
        except ImportError:
            pass
    if cond["ropewiki"]:
        rw = cond["ropewiki"]
        lines += ["", f"RopeWiki: [{rw['title']}]({rw['url']})"]
        lines += [f"> {m['context']}" for m in rw["cfs_mentions"][:5]]
    lines += ["", f"_{rep['disclaimer']}_", ""]
    return "\n".join(lines)
