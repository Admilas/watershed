"""Rain-driven flow forecast, trained on gauged Washington creeks.

A small model of how a mountain creek's flow changes from one day to the
next given the rain and the snowmelt reaching the ground over its basin.
Trained on the calibration creeks with reanalysis weather, scored by leaving
each creek out, and used by the flow report to roll the current estimate
forward through the Open-Meteo forecast.

    ln Q[t+1] - ln Q[t] = b0 + b1*sqrt(R[t+1]) + b2*sqrt(R[t]) + b3*sqrt(R[t-1])
                          + b4*ln q[t] + b5*sqrt(R[t+1])*ln q[t]
                          + b6*sqrt(M[t+1]) + b7*sqrt(M[t])

R is rain and M snowmelt over the basin (mm/day), from a degree-day snow
model run per elevation band (flow/elevbands.py) so a cold storm can be snow
on the ridges and rain lower down. q is flow per km2 (cfs/km2), which
carries how wet the creek already is (high flows recede fast and respond
less, in log terms, to the same rain). Melt has its own terms because it
arrives slowly and steadily, unlike a storm.

    python -m flow.rainmodel train     # fit and write rainmodel.json
    python -m flow.rainmodel compare   # backtest snow settings side by side
"""
from __future__ import annotations

import json
import math
import os
import statistics
import sys
from dataclasses import dataclass
from typing import Optional, Sequence, Union

from . import elevbands

HERE = os.path.join(os.path.dirname(__file__), "calibration")
MODEL_FILE = os.path.join(HERE, "rainmodel.json")

FLOOR_CFS = 1.0
# Snow model. Lapse rate and rain/snow threshold are textbook values; the
# melt factor was picked by the leave-one-creek-out backtest (1, 2, 3 tried).
SNOW = {"bands": True, "lapse_c_per_km": 6.5, "snow_t_c": 0.5, "melt_mm_per_c": 1.0}
SNOW_T_C = SNOW["snow_t_c"]
MELT_MM_PER_C = SNOW["melt_mm_per_c"]
FEATURES = ["const", "sqrt_rain_t1", "sqrt_rain_t0", "sqrt_rain_tm1", "lnq_spec", "sqrt_rain_t1_x_lnq",
            "sqrt_melt_t1", "sqrt_melt_t0"]
WET_MM = 10.0  # a "rainy" forecast window has at least this much precipitation

Water = Union[float, Sequence[float]]  # (rain, melt) mm; a bare number is rain


# ---------------------------------------------------------------- water input


def water_input(days: list[str], weather: dict[str, dict[str, float]], swe0_mm: Water = 0.0,
                bands_m: Optional[Sequence[float]] = None, ref_elev_m: Optional[float] = None,
                snow: Optional[dict] = None) -> dict[str, tuple[float, float]]:
    """(rain, snowmelt) per day (mm, catchment average) from daily precip and
    mean temperature at ref_elev_m, carrying a snowpack per elevation band.
    Without bands (or the height of the weather) the whole catchment gets
    the weather temperature."""
    snow = {**SNOW, **(snow or {})}
    use_bands = snow["bands"] and bands_m and ref_elev_m is not None
    return elevbands.water_input(days, weather, list(bands_m) if use_bands else [],
                                 ref_elev_m if use_bands else 0.0, swe0_mm,
                                 lapse_c_per_km=snow["lapse_c_per_km"], snow_t_c=snow["snow_t_c"],
                                 melt_mm_per_c=snow["melt_mm_per_c"], split=True)


def _rm(w: Water) -> tuple[float, float]:
    if isinstance(w, (int, float)):
        return max(float(w), 0.0), 0.0
    return max(w[0], 0.0), max(w[1], 0.0)


def features(w_t1: Water, w_t0: Water, w_tm1: Water, q_cfs: float, area_km2: float) -> list[float]:
    lnq = math.log(max(q_cfs, FLOOR_CFS) / area_km2)
    (r1, m1), (r0, m0), (rm1, _) = _rm(w_t1), _rm(w_t0), _rm(w_tm1)
    s1 = math.sqrt(r1)
    return [1.0, s1, math.sqrt(r0), math.sqrt(rm1), lnq, s1 * lnq, math.sqrt(m1), math.sqrt(m0)]


def step(coef: list[float], w_t1: Water, w_t0: Water, w_tm1: Water, q_cfs: float, area_km2: float) -> float:
    x = features(w_t1, w_t0, w_tm1, q_cfs, area_km2)
    return max(q_cfs, FLOOR_CFS) * math.exp(sum(c * v for c, v in zip(coef, x)))


def rollout(coef: list[float], q0_cfs: float, area_km2: float, w_past: list[Water],
            w_future: list[Water]) -> list[float]:
    """Daily flows for each day of w_future, starting from today's flow q0.
    w_past = [water yesterday, water today]."""
    hist = list(w_past[-2:])
    while len(hist) < 2:
        hist.insert(0, 0.0)
    q, out = q0_cfs, []
    for w in w_future:
        q = step(coef, w, hist[-1], hist[-2], q, area_km2)
        out.append(q)
        hist.append(w)
    return out


def basin_water_input(sid: str, wx: dict, basins: Optional[dict], snow: Optional[dict] = None):
    """Water input for a calibration basin, by elevation band when the basin
    has hypsometry (flow/elevbands.py fetch)."""
    b = (basins or {}).get(sid) or {}
    return water_input(sorted(wx), wx, 0.0, b.get("bands_m"), b.get("wx_elev_m"), snow)


# ---------------------------------------------------------------- training


def _rows(site: dict, flows: dict[str, float], win: dict[str, float]):
    days = sorted(set(flows) & set(win))
    X, y = [], []
    for i in range(2, len(days) - 1):
        dm1, d0, d1 = days[i - 1], days[i], days[i + 1]
        # consecutive days only
        if (_ord(d1) - _ord(d0), _ord(d0) - _ord(dm1)) != (1, 1):
            continue
        q0, q1 = flows[d0], flows[d1]
        X.append(features(win[d1], win[d0], win[dm1], q0, site["area_km2"]))
        y.append(math.log(max(q1, FLOOR_CFS)) - math.log(max(q0, FLOOR_CFS)))
    return X, y


def _ord(d: str) -> int:
    import datetime as dt
    return dt.date.fromisoformat(d).toordinal()


def fit(X: list[list[float]], y: list[float], ridge: float = 1e-3, iters: int = 30) -> list[float]:
    """Least absolute deviations (iteratively reweighted least squares).
    Plain least squares chases the few huge storm days and gets ordinary
    days wrong; it lost to "flow stays the same" in the backtest. This fits
    the typical day and won."""
    import numpy as np
    A, b = np.array(X), np.array(y)
    w = np.ones(len(b))
    coef = np.zeros(A.shape[1])
    for _ in range(iters):
        Aw = A * w[:, None]
        coef = np.linalg.solve(A.T @ Aw + ridge * np.eye(A.shape[1]), Aw.T @ b)
        w = 1.0 / np.maximum(np.abs(b - A @ coef), 0.02)
    return [float(c) for c in coef]


@dataclass
class ForecastScore:
    usgs_id: str
    name: str
    horizon_days: int
    n: int
    model: float        # median |ln(pred/obs)|
    persistence: float  # same, for "flow stays as it is"
    model_wet: Optional[float]        # windows with >= WET_MM of precipitation
    persistence_wet: Optional[float]
    model_cold_wet: Optional[float] = None   # wet windows near freezing (mixed rain and snow)
    persistence_cold_wet: Optional[float] = None


def _med(xs):
    return statistics.median(xs) if xs else None


def evaluate(coef: list[float], site: dict, flows: dict[str, float], win: dict,
             horizons=(1, 3, 5), weather: Optional[dict] = None) -> list[ForecastScore]:
    """Start from the true flow each day and roll forward with the observed
    weather (a perfect forecast), so this scores the flow model, not the
    weather forecast. Rainy windows are picked by precipitation (from
    weather), not by the model's own rain + melt, so models with different
    snow settings are scored on the same days."""
    days = sorted(set(flows) & set(win))
    res = {h: {k: [] for k in ("m", "p", "mw", "pw", "mc", "pc")} for h in horizons}
    H = max(horizons)
    for i in range(1, len(days) - H):
        if _ord(days[i + H]) - _ord(days[i - 1]) != H + 1:
            continue
        d0 = days[i]
        preds = rollout(coef, flows[d0], site["area_km2"], [win[days[i - 1]], win[d0]],
                        [win[days[i + k]] for k in range(1, H + 1)])
        for h in horizons:
            obs = max(flows[days[i + h]], FLOOR_CFS)
            em = abs(math.log(max(preds[h - 1], FLOOR_CFS) / obs))
            ep = abs(math.log(max(flows[d0], FLOOR_CFS) / obs))
            r = res[h]
            r["m"].append(em)
            r["p"].append(ep)
            window = [days[i + k] for k in range(1, h + 1)]
            if weather:
                wd = [weather.get(d, {}) for d in window]
                wet = sum(w.get("precip_mm", 0.0) for w in wd) >= WET_MM
                temps = [w["tmean_c"] for w in wd if "tmean_c" in w]
                cold = wet and bool(temps) and min(temps) < 3.0 and max(temps) > -3.0
            else:
                wet, cold = sum(sum(_rm(win[d])) for d in window) >= WET_MM, False
            if wet:
                r["mw"].append(em)
                r["pw"].append(ep)
            if cold:
                r["mc"].append(em)
                r["pc"].append(ep)
    out = []
    for h, r in res.items():
        if r["m"]:
            out.append(ForecastScore(site["usgs_id"], site["name"], h, len(r["m"]), statistics.median(r["m"]),
                                     statistics.median(r["p"]), _med(r["mw"]), _med(r["pw"]),
                                     _med(r["mc"]), _med(r["pc"])))
    return out


def train(sites: list[dict], daily: dict, weather: dict, targets: list[dict],
          basins: Optional[dict] = None, snow: Optional[dict] = None):
    """Fit on all target creeks; score each by refitting without it."""
    data = {}
    for s in targets:
        wx = weather.get(s["usgs_id"])
        if not wx:
            continue
        win = basin_water_input(s["usgs_id"], wx, basins, snow)
        X, y = _rows(s, daily[s["usgs_id"]], win)
        if len(y) > 300:
            data[s["usgs_id"]] = (s, win, X, y)
    scores: list[ForecastScore] = []
    for sid, (s, win, _, _) in data.items():
        X = [x for k, v in data.items() if k != sid for x in v[2]]
        y = [t for k, v in data.items() if k != sid for t in v[3]]
        scores += evaluate(fit(X, y), s, daily[sid], win, weather=weather[sid])
    coef = fit([x for v in data.values() for x in v[2]], [t for v in data.values() for t in v[3]])
    return coef, scores


def summarize(scores: list[ForecastScore]) -> dict:
    def avg(xs):
        xs = [x for x in xs if x is not None]
        return round(statistics.fmean(xs), 4) if xs else None
    out = {}
    for h in sorted({s.horizon_days for s in scores}):
        hs = [s for s in scores if s.horizon_days == h]
        out[str(h)] = {
            "model": avg(s.model for s in hs), "persistence": avg(s.persistence for s in hs),
            "model_wet": avg(s.model_wet for s in hs), "persistence_wet": avg(s.persistence_wet for s in hs),
            "model_cold_wet": avg(s.model_cold_wet for s in hs),
            "persistence_cold_wet": avg(s.persistence_cold_wet for s in hs),
            "n_creeks": len(hs)}
    return out


def load_model(path: str = MODEL_FILE) -> Optional[dict]:
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def compare(sites, daily, weather, basins, targets) -> None:
    """Leave-one-creek-out scores for snow settings around the shipped one,
    and the split-half check: each half of the creeks scored with the model
    trained on the rest, for one bands-off and the bands-on settings."""
    pct = lambda x: "–" if x is None else f"±{(math.exp(x) - 1) * 100:.1f}%"
    variants = {"one temperature": {**SNOW, "bands": False, "melt_mm_per_c": 3.0}}
    for melt in (1.0, 2.0, 3.0):
        variants[f"bands, melt {melt:g}"] = {**SNOW, "melt_mm_per_c": melt}
    halves = [sorted(s["usgs_id"] for s in targets)[k::2] for k in (0, 1)]
    for name, snow in variants.items():
        _, scores = train(sites, daily, weather, targets, basins, snow)
        sm = summarize(scores)
        obj = lambda ids: statistics.fmean(
            v for s in scores if s.usgs_id in ids and s.horizon_days in (3, 5)
            for v in (s.model, s.model_wet) if v is not None)
        print(f"{name:18s} " + "  ".join(
            f"day {h}: {pct(v['model'])} / rainy {pct(v['model_wet'])} / near-freezing {pct(v['model_cold_wet'])}"
            for h, v in sm.items()) + f"  halves {obj(halves[0]):.4f} {obj(halves[1]):.4f}")


def main(argv: Optional[list[str]] = None) -> int:
    from . import calibrate, weather_history
    argv = sys.argv[1:] if argv is None else argv
    sites, daily = calibrate.load()
    weather = weather_history.load()
    with open(weather_history.BASINS_FILE) as f:
        basins = json.load(f)
    if argv[:1] == ["compare"]:
        compare(sites, daily, weather, basins, calibrate.targets(sites, daily))
        return 0
    coef, scores = train(sites, daily, weather, calibrate.targets(sites, daily), basins)
    summary = summarize(scores)
    with open(MODEL_FILE, "w") as f:
        json.dump({"features": FEATURES, "coef": [round(c, 5) for c in coef], "snow": SNOW,
                   "leave_one_out": summary,
                   "n_creeks": len({s.usgs_id for s in scores})}, f, indent=1)
    for h, v in summary.items():
        pct = lambda x: "–" if x is None else f"±{(math.exp(x) - 1) * 100:.0f}%"
        print(f"day {h}: model {pct(v['model'])} vs persistence {pct(v['persistence'])}; "
              f"rainy days model {pct(v['model_wet'])} vs persistence {pct(v['persistence_wet'])}; "
              f"near-freezing storms model {pct(v['model_cold_wet'])} vs persistence {pct(v['persistence_cold_wet'])}")
    print(f"wrote {MODEL_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
