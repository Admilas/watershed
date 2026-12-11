"""Calibrate the gauge-transfer flow model on gauges where we know the answer.

Each small gauged creek in the pool is treated as if it were an ungauged
canyon: its daily flow is predicted from the *other* gauges with the same
rules the flow report uses, and scored against what it really measured.
Searching over the model's settings for the best average score gives the
tuned settings in `flow/calibration/params.json`; the scores themselves give
the error the report quotes as its confidence.

    python -m flow.calibrate fetch     # pull gauge list + daily flows (network)
    python -m flow.calibrate tune      # backtest + grid search (offline)
    python -m flow.calibrate score     # backtest current params, print table

Data is cached in flow/calibration/ so tuning runs offline and reproducibly.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import itertools
import json
import math
import os
import statistics
import sys
from dataclasses import asdict, dataclass, field
from typing import Iterable, Optional

from .http import Http
from .sources.geo import haversine_km
from .sources.usgs import NWIS, SQMI_TO_KM2, parse_rdb

HERE = os.path.join(os.path.dirname(__file__), "calibration")
SITES_FILE = os.path.join(HERE, "sites_wa.json")
DAILY_FILE = os.path.join(HERE, "daily_wa.csv.gz")
PARAMS_FILE = os.path.join(HERE, "params.json")
REPORT_FILE = os.path.join(HERE, "REPORT.md")

# West slope of the Washington Cascades and Puget lowland edge, where the test
# canyons are. Gauges here share a climate (atmospheric rivers, rain-on-snow,
# spring melt), so they are fair donors for each other.
REGION_BBOX = (-122.35, 46.6, -120.9, 49.0)  # W, S, E, N
TARGET_MAX_SQMI = 60.0     # canyons are small: score on small creeks only
DONOR_MAX_SQMI = 1500.0    # but let big rivers donate, as they do in real use
TARGET_EAST_OF_LON = -122.0  # score mountain creeks, not Puget lowland urban streams
START, END = "2018-10-01", "2026-09-30"  # eight water years
SUMMER_MONTHS = {6, 7, 8, 9, 10}  # canyoneering season

LN = math.log
# Below this, flow differences don't matter for a canyon and log errors on a
# creek going dry would swamp the score; both sides are floored here.
FLOOR_CFS = 1.0


# ---------------------------------------------------------------- data


def is_regulated(usgs_id: str, name: str) -> bool:
    from .report import is_regulated as _r
    return _r(usgs_id, name)


def discover(http: Http, bbox=REGION_BBOX) -> list[dict]:
    """Stream gauges in bbox with daily discharge in our period and a known
    drainage area, minus ones below dams or diversions."""
    w, s, e, n = bbox
    text = http.get_text(f"{NWIS}/site/", {
        "format": "rdb", "bBox": f"{w},{s},{e},{n}", "siteType": "ST", "hasDataTypeCd": "dv",
        "parameterCd": "00060", "startDT": START, "endDT": END, "siteOutput": "expanded"})
    out = []
    for r in parse_rdb(text):
        try:
            area = float(r.get("drain_area_va") or "nan")
        except ValueError:
            continue
        if not (area > 0) or area > DONOR_MAX_SQMI or r.get("agency_cd") != "USGS":
            continue
        if is_regulated(r["site_no"], r.get("station_nm", "")):
            continue
        try:
            alt_ft = float(r.get("alt_va") or "nan")
        except ValueError:
            alt_ft = float("nan")
        out.append({
            "usgs_id": r["site_no"], "name": r.get("station_nm", ""),
            "lat": float(r["dec_lat_va"]), "lon": float(r["dec_long_va"]),
            "area_km2": round(area * SQMI_TO_KM2, 3), "area_sqmi": area,
            "huc8": (r.get("huc_cd") or "")[:8],
            "elev_m": round(alt_ft * 0.3048, 1) if alt_ft == alt_ft else None,
        })
    return out


def fetch_daily(http: Http, ids: list[str], batch: int = 15) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for i in range(0, len(ids), batch):
        chunk = ids[i:i + batch]
        data = http.get_json(f"{NWIS}/dv/", {"format": "json", "sites": ",".join(chunk), "parameterCd": "00060",
                                             "statCd": "00003", "startDT": START, "endDT": END, "siteStatus": "all"})
        for ts in data["value"]["timeSeries"]:
            sid = ts["sourceInfo"]["siteCode"][0]["value"]
            series = out.setdefault(sid, {})
            nodata = ts["variable"].get("noDataValue")
            for block in ts["values"]:
                for v in block["value"]:
                    try:
                        q = float(v["value"])
                    except (TypeError, ValueError):
                        continue
                    # Ice, equipment or estimate flags still carry a value; keep
                    # approved and provisional, drop obvious junk.
                    if q == nodata or q < 0:
                        continue
                    series[v["dateTime"][:10]] = q
        print(f"  fetched {min(i + batch, len(ids))}/{len(ids)} gauges", file=sys.stderr)
    return out


def save(sites: list[dict], daily: dict[str, dict[str, float]]) -> None:
    os.makedirs(HERE, exist_ok=True)
    with open(SITES_FILE, "w") as f:
        json.dump(sites, f, indent=1)
    with gzip.open(DAILY_FILE, "wt", newline="") as f:
        w = csv.writer(f)
        w.writerow(["usgs_id", "date", "cfs"])
        for sid in sorted(daily):
            for d in sorted(daily[sid]):
                w.writerow([sid, d, f"{daily[sid][d]:g}"])


def load(sites_file: str = SITES_FILE, daily_file: str = DAILY_FILE):
    with open(sites_file) as f:
        # Re-check on load so a gauge added to the regulated list drops out
        # without a re-fetch.
        sites = [s for s in json.load(f) if not is_regulated(s["usgs_id"], s["name"])]
    daily: dict[str, dict[str, float]] = {}
    with gzip.open(daily_file, "rt") as f:
        for row in csv.DictReader(f):
            daily.setdefault(row["usgs_id"], {})[row["date"]] = float(row["cfs"])
    return sites, daily


# ---------------------------------------------------------------- model


@dataclass
class Params:
    """Settings of the gauge-transfer model. Defaults are the pre-calibration
    values the flow report used."""
    exponent: float = 0.85          # Q = Qg * (A / Ag) ** exponent
    dist_scale_km: float = 40.0     # km of distance that cost as much as 10x size mismatch
    same_basin_bonus: float = 0.0   # score credit for a donor in the same HUC-8 basin
    elev_scale_m: float = 0.0       # m of gauge-elevation gap that cost as much as 10x size (0 = ignore)
    max_donors: int = 3
    weight_power: float = 1.0       # donor weight = 1 / (score + 0.1) ** weight_power
    # Rainfall terms (need basin weather; see set_rain). Scaled flow is
    # multiplied by (target / donor) ** power of:
    storm_power: float = 0.0        # recent rain+melt index, so a storm that hits one basin harder counts
    wet_power: float = 0.0          # mean annual precipitation, so wetter basins yield more per km2

    def key(self):
        return tuple(asdict(self).values())


def donor_score(p: Params, target: dict, donor: dict) -> float:
    s = abs(math.log10(target["area_km2"] / donor["area_km2"]))
    s += haversine_km(target["lat"], target["lon"], donor["lat"], donor["lon"]) / p.dist_scale_km
    if p.same_basin_bonus and target.get("huc8") and target["huc8"] == donor.get("huc8"):
        s -= p.same_basin_bonus
    if p.elev_scale_m and target.get("elev_m") is not None and donor.get("elev_m") is not None:
        s += abs(target["elev_m"] - donor["elev_m"]) / p.elev_scale_m
    return s


# Basin rainfall context for the rain terms: {"storm": {id: {day: index}},
# "pann": {id: mm/yr}}. Set once with set_rain() before backtesting.
_RAIN: Optional[dict] = None
STORM_DECAY = 0.5   # storm index S[t] = W[t] + STORM_DECAY * S[t-1]
STORM_EPS_MM = 5.0  # keeps dry-day ratios near 1


def build_rain(weather: dict) -> dict:
    from .rainmodel import water_input
    storm, pann = {}, {}
    for sid, wx in weather.items():
        days = sorted(wx)
        win = water_input(days, wx)
        s, idx = 0.0, {}
        for d in days:
            s = win.get(d, 0.0) + STORM_DECAY * s
            idx[d] = s
        storm[sid] = idx
        tot = [w["precip_mm"] for w in wx.values() if "precip_mm" in w]
        pann[sid] = statistics.fmean(tot) * 365.25 if tot else None
    return {"storm": storm, "pann": pann}


def set_rain(ctx: Optional[dict]) -> None:
    global _RAIN
    _RAIN = ctx


def rain_factor(p: Params, target_id: str, donor_id: str, day: str) -> Optional[float]:
    """Multiplier on the area-scaled flow from the rain terms; None if the
    weather needed is missing (the donor is then skipped)."""
    if not (p.storm_power or p.wet_power):
        return 1.0
    if _RAIN is None:
        return None
    f = 1.0
    if p.wet_power:
        a, b = _RAIN["pann"].get(target_id), _RAIN["pann"].get(donor_id)
        if not a or not b:
            return None
        f *= (a / b) ** p.wet_power
    if p.storm_power:
        a = _RAIN["storm"].get(target_id, {}).get(day)
        b = _RAIN["storm"].get(donor_id, {}).get(day)
        if a is None or b is None:
            return None
        f *= ((a + STORM_EPS_MM) / (b + STORM_EPS_MM)) ** p.storm_power
    return f


def predict_day(p: Params, target: dict, ranked: list[tuple[float, dict]], day: str,
                daily: dict[str, dict[str, float]]) -> Optional[float]:
    """Blend the best-ranked donors that reported on `day` (log-space, like the report)."""
    used = []
    for score, d in ranked:
        q = daily.get(d["usgs_id"], {}).get(day)
        if q is None:
            continue
        rf = rain_factor(p, target["usgs_id"], d["usgs_id"], day)
        if rf is None:
            continue
        used.append((score, q * (target["area_km2"] / d["area_km2"]) ** p.exponent * rf))
        if len(used) == p.max_donors:
            break
    if not used:
        return None
    lo = min(s for s, _ in used)
    ws = [1.0 / (s - lo + 0.1) ** p.weight_power for s, _ in used]  # relative to best; never negative
    return math.exp(sum(w * LN(max(q, 0.01)) for w, (_, q) in zip(ws, used)) / sum(ws))


def rank_donors(p: Params, target: dict, sites: list[dict], exclude_huc_neighbors: bool = False) -> list:
    pool = [d for d in sites if d["usgs_id"] != target["usgs_id"]
            and not (d["lat"] == target["lat"] and d["lon"] == target["lon"])]
    # A gauge a short way downstream of the target on the same creek is a
    # near-copy of it; real canyons rarely get that lucky. Drop donors within
    # 3 km on the same basin whose area is within 2x, so the score is honest.
    pool = [d for d in pool if not (
        d.get("huc8") == target.get("huc8")
        and haversine_km(target["lat"], target["lon"], d["lat"], d["lon"]) < 3
        and 0.5 < d["area_km2"] / target["area_km2"] < 2)]
    return sorted(((donor_score(p, target, d), d) for d in pool), key=lambda x: x[0])


# ---------------------------------------------------------------- scoring

# Flow bands for scoring "did we call the day right", from the target's own
# flow percentiles. Real canyon bands come from RopeWiki and are per canyon;
# these stand in for them: low / normal / high / dangerous.
BAND_PCTS = (0.25, 0.75, 0.95)


def _pct(sorted_vals: list[float], q: float) -> float:
    i = min(len(sorted_vals) - 1, max(0, int(q * (len(sorted_vals) - 1))))
    return sorted_vals[i]


def _band(v: float, cuts: list[float]) -> int:
    return sum(v > c for c in cuts)


@dataclass
class Score:
    usgs_id: str
    name: str
    area_km2: float
    n_days: int
    median_abs_log: float     # typical error, as ln(pred/obs)
    bias_log: float           # median ln(pred/obs): >0 over-predicts
    within_50pct: float       # share of days with pred within -33%/+50% of obs
    within_2x: float
    band_hit: float           # share of days in the same low/normal/high/danger band
    summer_median_abs_log: Optional[float]
    log_nse: Optional[float]
    best_donor: str = ""
    best_donor_area_ratio: float = 0.0
    best_donor_km: float = 0.0
    best_donor_same_basin: bool = False

    @property
    def typical_error_pct(self) -> float:
        return (math.exp(self.median_abs_log) - 1) * 100


def score_target(p: Params, target: dict, sites: list[dict], daily: dict[str, dict[str, float]],
                 min_days: int = 365) -> Optional[Score]:
    obs = daily.get(target["usgs_id"], {})
    if len(obs) < min_days:
        return None
    ranked = rank_donors(p, target, sites)
    if not ranked:
        return None
    errs, summer, pairs = [], [], []
    cuts = [_pct(sorted(obs.values()), q) for q in BAND_PCTS]
    hits = 0
    for day, q in obs.items():
        pred = predict_day(p, target, ranked, day, daily)
        if pred is None:
            continue
        e = LN(max(pred, FLOOR_CFS) / max(q, FLOOR_CFS))
        errs.append(e)
        pairs.append((LN(max(q, FLOOR_CFS)), LN(max(pred, FLOOR_CFS))))
        if int(day[5:7]) in SUMMER_MONTHS:
            summer.append(abs(e))
        hits += _band(pred, cuts) == _band(q, cuts)
    if len(errs) < min_days:
        return None
    abs_e = [abs(e) for e in errs]
    lo = [o for o, _ in pairs]
    mean_lo = statistics.fmean(lo)
    denom = sum((o - mean_lo) ** 2 for o in lo)
    nse = 1 - sum((o - s) ** 2 for o, s in pairs) / denom if denom > 0 else None
    best = ranked[0][1]
    return Score(
        usgs_id=target["usgs_id"], name=target["name"], area_km2=target["area_km2"], n_days=len(errs),
        median_abs_log=statistics.median(abs_e), bias_log=statistics.median(errs),
        within_50pct=sum(LN(2 / 3) <= e <= LN(1.5) for e in errs) / len(errs),
        within_2x=sum(a <= LN(2) for a in abs_e) / len(errs),
        band_hit=hits / len(errs),
        summer_median_abs_log=statistics.median(summer) if summer else None, log_nse=nse,
        best_donor=f"{best['usgs_id']} {best['name']}",
        best_donor_area_ratio=round(target["area_km2"] / best["area_km2"], 3),
        best_donor_km=round(haversine_km(target["lat"], target["lon"], best["lat"], best["lon"]), 1),
        best_donor_same_basin=bool(target.get("huc8")) and target["huc8"] == best.get("huc8"),
    )


def targets(sites: list[dict], daily: dict[str, dict[str, float]], min_days: int = 365) -> list[dict]:
    return [s for s in sites if s["area_sqmi"] <= TARGET_MAX_SQMI and s["lon"] > TARGET_EAST_OF_LON
            and len(daily.get(s["usgs_id"], {})) >= min_days]


def backtest(p: Params, sites, daily, only: Optional[list[dict]] = None) -> list[Score]:
    out = []
    for t in only if only is not None else targets(sites, daily):
        s = score_target(p, t, sites, daily)
        if s:
            out.append(s)
    return out


def objective(scores: list[Score]) -> float:
    """Average typical log error across creeks, each creek counted once, with
    summer (canyon season) weighted equally with the whole year."""
    if not scores:
        return float("inf")
    year = statistics.fmean(s.median_abs_log for s in scores)
    summ = statistics.fmean(s.summer_median_abs_log for s in scores if s.summer_median_abs_log is not None)
    return 0.5 * year + 0.5 * summ


GRID = {
    "exponent": [0.6, 0.7, 0.8, 0.85, 0.9, 1.0, 1.1, 1.2],
    "dist_scale_km": [10, 15, 20, 30, 40, 80],
    "same_basin_bonus": [0.0, 0.2, 0.4],
    "elev_scale_m": [0.0, 500, 1000, 2000],
    "max_donors": [1, 2, 3, 5],
    "weight_power": [1.0, 2.0],
}


MIN_GAIN = 0.002  # ignore changes smaller than this: noise, and they add moving parts


def tune(sites, daily, grid=GRID, log=print, only: Optional[list[dict]] = None,
         start: Optional[Params] = None) -> tuple[Params, list[tuple[float, Params]]]:
    """Coordinate descent over the grid from the current defaults (a full
    product is ~4000 backtests; this needs a few dozen), repeated until no
    single-setting change helps."""
    tg = only if only is not None else targets(sites, daily)
    cache: dict = {}

    def f(p: Params) -> float:
        if p.key() not in cache:
            cache[p.key()] = objective(backtest(p, sites, daily, tg))
        return cache[p.key()]

    best = start or Params()
    best_f = f(best)
    log(f"start {best} -> {best_f:.4f}")
    improved = True
    while improved:
        improved = False
        for name, values in grid.items():
            for v in values:
                cand = Params(**{**asdict(best), name: v})
                fc = f(cand)
                if fc < best_f - MIN_GAIN:
                    best, best_f, improved = cand, fc, True
                    log(f"  {name}={v} -> {fc:.4f}")
    trials = sorted(((v, Params(*k)) for k, v in cache.items()), key=lambda x: x[0])
    return best, trials


def cross_validate(sites, daily, folds: int = 2) -> dict:
    """Tune on some creeks and score on the rest, so the reported gain is not
    just the grid fitting the same creeks it is scored on."""
    tg = sorted(targets(sites, daily), key=lambda s: s["usgs_id"])
    held_scores: list[Score] = []
    for k in range(folds):
        test_ids = {s["usgs_id"] for i, s in enumerate(tg) if i % folds == k}
        train = [s for s in tg if s["usgs_id"] not in test_ids]
        p, _ = tune(sites, daily, log=lambda *_: None, only=train)
        held_scores += backtest(p, sites, daily, [s for s in tg if s["usgs_id"] in test_ids])
    return {"objective_held_out": round(objective(held_scores), 4), "folds": folds,
            "typical_error_held_out": round(statistics.fmean(s.median_abs_log for s in held_scores), 4),
            "median_creek_error_held_out": round(statistics.median(s.median_abs_log for s in held_scores), 4),
            "summer_error_held_out": round(statistics.fmean(
                s.summer_median_abs_log for s in held_scores if s.summer_median_abs_log is not None), 4)}


# ---------------------------------------------------------------- error model


def error_model(scores: list[Score]) -> dict:
    """Least-squares fit of each creek's typical log error on how good its best
    donor is: size mismatch (|log10 area ratio|), distance, and same basin.
    The report uses it to say how far off it typically is for a given canyon."""
    import numpy as np
    X = np.array([[1.0, abs(math.log10(s.best_donor_area_ratio)), s.best_donor_km / 10.0,
                   1.0 if s.best_donor_same_basin else 0.0] for s in scores])
    y = np.array([s.median_abs_log for s in scores])
    coef, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ coef
    return {"intercept": round(float(coef[0]), 4), "per_decade_area_mismatch": round(float(coef[1]), 4),
            "per_10km": round(float(coef[2]), 4), "same_basin": round(float(coef[3]), 4),
            "residual_sd": round(float(resid.std(ddof=min(4, len(y) - 1))), 4), "n_creeks": len(scores)}


# ---------------------------------------------------------------- report


def _fmt_pct(log_err: Optional[float]) -> str:
    return "–" if log_err is None else f"±{(math.exp(log_err) - 1) * 100:.0f}%"


def write_report(base: list[Score], tuned: list[Score], p0: Params, p1: Params, err: dict, cv: dict,
                 path=REPORT_FILE):
    by0 = {s.usgs_id: s for s in base}
    lines = [
        "# Flow model calibration (Washington Cascades)", "",
        f"Backtest: each of {len(tuned)} small gauged creeks (≤{TARGET_MAX_SQMI:.0f} sq mi, no dam above) is "
        "treated as an ungauged canyon and predicted day by day from the other gauges, "
        f"{START} to {END}. \"Typical error\" is the median daily miss; summer is June–October.", "",
        "| | Before | After |", "|---|---|---|",
        f"| Typical error, whole year (avg over creeks) | {_fmt_pct(statistics.fmean(s.median_abs_log for s in base))} "
        f"| {_fmt_pct(statistics.fmean(s.median_abs_log for s in tuned))} |",
        f"| Typical error, summer | {_fmt_pct(statistics.fmean(s.summer_median_abs_log for s in base if s.summer_median_abs_log is not None))} "
        f"| {_fmt_pct(statistics.fmean(s.summer_median_abs_log for s in tuned if s.summer_median_abs_log is not None))} |",
        f"| Typical error, median creek | {_fmt_pct(statistics.median(s.median_abs_log for s in base))} "
        f"| {_fmt_pct(statistics.median(s.median_abs_log for s in tuned))} |",
        f"| Days within -33%/+50% | {statistics.fmean(s.within_50pct for s in base):.0%} | {statistics.fmean(s.within_50pct for s in tuned):.0%} |",
        f"| Days within 2x | {statistics.fmean(s.within_2x for s in base):.0%} | {statistics.fmean(s.within_2x for s in tuned):.0%} |",
        f"| Days in the right flow band | {statistics.fmean(s.band_hit for s in base):.0%} | {statistics.fmean(s.band_hit for s in tuned):.0%} |",
        f"| Held out ({cv['folds']}-fold, creeks the tuning never saw): whole year / summer / median creek | | "
        f"{_fmt_pct(cv['typical_error_held_out'])} / {_fmt_pct(cv['summer_error_held_out'])} / "
        f"{_fmt_pct(cv['median_creek_error_held_out'])} |",
        "", f"Flows under {FLOOR_CFS:g} cfs count as {FLOOR_CFS:g} cfs, so creeks going dry don't swamp the score.",
        "", "## Settings", "", "| Setting | Before | After |", "|---|---|---|",
    ]
    for k, v in asdict(p1).items():
        lines.append(f"| {k} | {getattr(p0, k)} | {v} |")
    lines += ["", "## Error model", "",
              "Typical error (as ln) ≈ "
              f"{err['intercept']} + {err['per_decade_area_mismatch']} × decades of size mismatch + "
              f"{err['per_10km']} × (km to best donor / 10) + {err['same_basin']} × same basin "
              f"(residual sd {err['residual_sd']}, {err['n_creeks']} creeks).", "",
              "## Per creek (after tuning)", "",
              "| Gauge | Creek | Area km² | Typical error | Summer | Bias | Band hit | Best donor | Ratio | km | Before |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for s in sorted(tuned, key=lambda s: s.median_abs_log):
        b = by0.get(s.usgs_id)
        lines.append(
            f"| {s.usgs_id} | {s.name.title()} | {s.area_km2:.0f} | {_fmt_pct(s.median_abs_log)} | "
            f"{_fmt_pct(s.summer_median_abs_log)} | {(math.exp(s.bias_log) - 1) * 100:+.0f}% | {s.band_hit:.0%} | "
            f"{s.best_donor.split(' ', 1)[1].title()[:38]} | {s.best_donor_area_ratio:g} | {s.best_donor_km:g} | "
            f"{_fmt_pct(b.median_abs_log) if b else '–'} |")
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")


# ---------------------------------------------------------------- rain terms

RAIN_GRID = {
    "storm_power": [0.0, 0.25, 0.5, 0.75, 1.0],
    "wet_power": [0.0, 0.5, 1.0, 1.5, 2.0],
    "exponent": [0.8, 0.9, 1.0, 1.1, 1.2],
    "dist_scale_km": [10, 15, 20, 30],
}


def rain_main(sites, daily) -> int:
    """Does basin rainfall improve the transfer? Scored on the weather
    period only, against the current tuned settings on the same days."""
    from . import weather_history
    weather = weather_history.load()
    if not weather:
        print("no weather: run python -m flow.weather_history first", file=sys.stderr)
        return 1
    set_rain(build_rain(weather))
    wx_start = weather_history.WX_START
    dw = {sid: {d: q for d, q in v.items() if d >= wx_start} for sid, v in daily.items()}
    tg = [t for t in targets(sites, dw) if t["usgs_id"] in weather]
    cal = json.load(open(PARAMS_FILE))
    p0 = Params(**cal["params"])
    base = backtest(p0, sites, dw, tg)
    p1, _ = tune(sites, dw, grid=RAIN_GRID, only=tg, start=p0)
    tuned = backtest(p1, sites, dw, tg)
    # held out: tune on half the creeks, score the other half
    held: list[Score] = []
    ids = sorted(t["usgs_id"] for t in tg)
    for k in range(2):
        test = {i for n, i in enumerate(ids) if n % 2 == k}
        pk, _ = tune(sites, dw, grid=RAIN_GRID, log=lambda *_: None,
                     only=[t for t in tg if t["usgs_id"] not in test], start=p0)
        held += backtest(pk, sites, dw, [t for t in tg if t["usgs_id"] in test])
    held_base = backtest(p0, sites, dw, [t for t in tg if t["usgs_id"] in {h.usgs_id for h in held}])
    res = {"period": [wx_start, END], "params_without_rain": asdict(p0), "params_with_rain": asdict(p1),
           "objective_without": round(objective(base), 4), "objective_with": round(objective(tuned), 4),
           "objective_held_out_with": round(objective(held), 4),
           "objective_held_out_without": round(objective(held_base), 4),
           "median_creek_without": round(statistics.median(s.median_abs_log for s in base), 4),
           "median_creek_with": round(statistics.median(s.median_abs_log for s in tuned), 4),
           "summer_without": round(statistics.fmean(s.summer_median_abs_log for s in base if s.summer_median_abs_log), 4),
           "summer_with": round(statistics.fmean(s.summer_median_abs_log for s in tuned if s.summer_median_abs_log), 4),
           "n_creeks": len(tuned)}
    cal["rain_terms"] = res
    with open(PARAMS_FILE, "w") as f:
        json.dump(cal, f, indent=1)
    print(json.dumps(res, indent=1))
    return 0


# ---------------------------------------------------------------- cli


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m flow.calibrate", description=__doc__.split("\n\n")[0])
    ap.add_argument("cmd", choices=["fetch", "tune", "score", "rain"])
    a = ap.parse_args(argv)
    if a.cmd == "fetch":
        http = Http(retries=3, timeout=120)
        sites = discover(http)
        print(f"{len(sites)} unregulated gauges in region", file=sys.stderr)
        daily = fetch_daily(http, [s["usgs_id"] for s in sites])
        sites = [s for s in sites if len(daily.get(s["usgs_id"], {})) >= 365]
        save(sites, {s["usgs_id"]: daily[s["usgs_id"]] for s in sites})
        print(f"saved {len(sites)} gauges with >=1 year of daily flow; "
              f"{len(targets(sites, daily))} are small enough to score", file=sys.stderr)
        return 0
    sites, daily = load()
    if a.cmd == "rain":
        return rain_main(sites, daily)
    if a.cmd == "score":
        p = Params(**{k: v for k, v in json.load(open(PARAMS_FILE))["params"].items()}) \
            if os.path.exists(PARAMS_FILE) else Params()
        scores = backtest(p, sites, daily)
        for s in sorted(scores, key=lambda s: s.median_abs_log):
            print(f"{s.usgs_id} {s.name[:40]:40s} {_fmt_pct(s.median_abs_log):>6} summer {_fmt_pct(s.summer_median_abs_log):>6}")
        print(f"objective {objective(scores):.4f}")
        return 0
    p0 = Params()
    base = backtest(p0, sites, daily)
    p1, _ = tune(sites, daily)
    tuned = backtest(p1, sites, daily)
    err = error_model(tuned)
    cv = cross_validate(sites, daily)
    print(f"held-out: {cv}")
    with open(PARAMS_FILE, "w") as f:
        json.dump({"params": asdict(p1), "error_model": err, "objective_before": round(objective(base), 4),
                   "objective_after": round(objective(tuned), 4), "cross_validation": cv, "n_creeks": len(tuned),
                   "period": [START, END], "region_bbox": REGION_BBOX}, f, indent=1)
    write_report(base, tuned, p0, p1, err, cv)
    print(f"wrote {PARAMS_FILE} and {REPORT_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
