"""Rain-driven flow forecast, trained on gauged Washington creeks.

A small model of how a mountain creek's flow changes from one day to the
next given the water reaching the ground (rain plus snowmelt) over its
basin. Trained on the calibration creeks with reanalysis weather, scored by
leaving each creek out, and used by the flow report to roll the current
estimate forward through the Open-Meteo forecast.

    ln Q[t+1] - ln Q[t] = b0 + b1*sqrt(W[t+1]) + b2*sqrt(W[t]) + b3*sqrt(W[t-1])
                          + b4*ln q[t] + b5*sqrt(W[t+1])*ln q[t]

W is basin water input (mm/day) from a degree-day snow model; q is flow per
km2 (cfs/km2), which carries how wet the creek already is (high flows recede
fast and respond less, in log terms, to the same rain).

    python -m flow.rainmodel train
"""
from __future__ import annotations

import json
import math
import os
import statistics
import sys
from dataclasses import dataclass
from typing import Optional

HERE = os.path.join(os.path.dirname(__file__), "calibration")
MODEL_FILE = os.path.join(HERE, "rainmodel.json")

SNOW_T_C = 0.5         # precipitation falls as snow below this mean daily temperature
MELT_MM_PER_C = 3.0    # degree-day melt factor
FLOOR_CFS = 1.0
FEATURES = ["const", "sqrt_w_t1", "sqrt_w_t0", "sqrt_w_tm1", "lnq_spec", "sqrt_w_t1_x_lnq"]


# ---------------------------------------------------------------- water input


def water_input(days: list[str], weather: dict[str, dict[str, float]], swe0_mm: float = 0.0) -> dict[str, float]:
    """Rain + snowmelt per day (mm) from daily precip and mean temperature,
    carrying a snowpack (SWE, mm) through the days in order."""
    swe = swe0_mm
    out: dict[str, float] = {}
    for d in days:
        w = weather.get(d)
        if not w or "precip_mm" not in w or "tmean_c" not in w:
            continue
        p, t = w["precip_mm"], w["tmean_c"]
        if t < SNOW_T_C:
            swe += p
            rain = 0.0
        else:
            rain = p
        melt = min(swe, MELT_MM_PER_C * max(t, 0.0))
        swe -= melt
        out[d] = rain + melt
    return out


def features(w_t1: float, w_t0: float, w_tm1: float, q_cfs: float, area_km2: float) -> list[float]:
    lnq = math.log(max(q_cfs, FLOOR_CFS) / area_km2)
    s1 = math.sqrt(max(w_t1, 0.0))
    return [1.0, s1, math.sqrt(max(w_t0, 0.0)), math.sqrt(max(w_tm1, 0.0)), lnq, s1 * lnq]


def step(coef: list[float], w_t1: float, w_t0: float, w_tm1: float, q_cfs: float, area_km2: float) -> float:
    x = features(w_t1, w_t0, w_tm1, q_cfs, area_km2)
    return max(q_cfs, FLOOR_CFS) * math.exp(sum(c * v for c, v in zip(coef, x)))


def rollout(coef: list[float], q0_cfs: float, area_km2: float, w_past: list[float], w_future: list[float]) -> list[float]:
    """Daily flows for each day of w_future, starting from today's flow q0.
    w_past = [W yesterday, W today]."""
    hist = list(w_past[-2:])
    while len(hist) < 2:
        hist.insert(0, 0.0)
    q, out = q0_cfs, []
    for w in w_future:
        q = step(coef, w, hist[-1], hist[-2], q, area_km2)
        out.append(q)
        hist.append(w)
    return out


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
    model_wet: Optional[float]        # on days with >= 10 mm water input in the window
    persistence_wet: Optional[float]


def evaluate(coef: list[float], site: dict, flows: dict[str, float], win: dict[str, float],
             horizons=(1, 3, 5)) -> list[ForecastScore]:
    """Start from the true flow each day and roll forward with the observed
    weather (a perfect forecast), so this scores the flow model, not the
    weather forecast."""
    days = sorted(set(flows) & set(win))
    idx = {d: i for i, d in enumerate(days)}
    res = {h: ([], [], [], []) for h in horizons}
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
            m, p, mw, pw = res[h]
            m.append(em)
            p.append(ep)
            if sum(win[days[i + k]] for k in range(1, h + 1)) >= 10:
                mw.append(em)
                pw.append(ep)
    out = []
    for h, (m, p, mw, pw) in res.items():
        if m:
            out.append(ForecastScore(site["usgs_id"], site["name"], h, len(m), statistics.median(m),
                                     statistics.median(p), statistics.median(mw) if mw else None,
                                     statistics.median(pw) if pw else None))
    return out


def train(sites: list[dict], daily: dict, weather: dict, targets: list[dict]):
    """Fit on all target creeks; score each by refitting without it."""
    data = {}
    for s in targets:
        wx = weather.get(s["usgs_id"])
        if not wx:
            continue
        win = water_input(sorted(wx), wx)
        X, y = _rows(s, daily[s["usgs_id"]], win)
        if len(y) > 300:
            data[s["usgs_id"]] = (s, win, X, y)
    scores: list[ForecastScore] = []
    for sid, (s, win, _, _) in data.items():
        X = [x for k, v in data.items() if k != sid for x in v[2]]
        y = [t for k, v in data.items() if k != sid for t in v[3]]
        scores += evaluate(fit(X, y), s, daily[sid], win)
    coef = fit([x for v in data.values() for x in v[2]], [t for v in data.values() for t in v[3]])
    return coef, scores


def summarize(scores: list[ForecastScore]) -> dict:
    out = {}
    for h in sorted({s.horizon_days for s in scores}):
        hs = [s for s in scores if s.horizon_days == h]
        wet = [s for s in hs if s.model_wet is not None]
        out[str(h)] = {
            "model": round(statistics.fmean(s.model for s in hs), 4),
            "persistence": round(statistics.fmean(s.persistence for s in hs), 4),
            "model_wet": round(statistics.fmean(s.model_wet for s in wet), 4) if wet else None,
            "persistence_wet": round(statistics.fmean(s.persistence_wet for s in wet), 4) if wet else None,
            "n_creeks": len(hs)}
    return out


def load_model(path: str = MODEL_FILE) -> Optional[dict]:
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def main(argv: Optional[list[str]] = None) -> int:
    from . import calibrate, weather_history
    sites, daily = calibrate.load()
    weather = weather_history.load()
    coef, scores = train(sites, daily, weather, calibrate.targets(sites, daily))
    summary = summarize(scores)
    with open(MODEL_FILE, "w") as f:
        json.dump({"features": FEATURES, "coef": [round(c, 5) for c in coef], "snow_t_c": SNOW_T_C,
                   "melt_mm_per_c": MELT_MM_PER_C, "leave_one_out": summary,
                   "n_creeks": len({s.usgs_id for s in scores})}, f, indent=1)
    for h, v in summary.items():
        pct = lambda x: "–" if x is None else f"±{(math.exp(x) - 1) * 100:.0f}%"
        print(f"day {h}: model {pct(v['model'])} vs persistence {pct(v['persistence'])}; "
              f"rainy days model {pct(v['model_wet'])} vs persistence {pct(v['persistence_wet'])}")
    print(f"wrote {MODEL_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
