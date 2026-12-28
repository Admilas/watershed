"""Check satellite snow cover (and the gauge-transfer flow model) against
dated RopeWiki trip reports.

    python -m flow.snow_validation                       # reads flow/validation/trip_reports.csv
    python -m flow.snow_validation --reports /path/to/trip_reports.csv --canyon ashton

Reports come from flow/tripreports.py (`trip_reports.csv`: canyon, lat, lon,
date, waterflow, rating_index, ...). For each canyon the catchment is
delineated once (USGS 3DEP, so US canyons only; others are skipped) and every
clear Sentinel-2 pass over it from April to mid October of each report year
is pulled (snowcover.snow_series; scenes cached under output/snowcover).
Each report date then gets the snow cover interpolated between the passes
either side, the days from that year's melt-out, and the gauge-transfer flow
from the calibration gauges. Outputs go to flow/validation/snow/.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import statistics
import sys
from typing import Optional

HERE = os.path.join(os.path.dirname(__file__), "validation")
RATING_NAMES = {0: "Dry", 1: "Very Low", 2: "Low", 3: "Moderate Low", 4: "Moderate", 5: "Moderate High",
                6: "High", 7: "Very High", 8: "Extreme"}  # RopeWiki scale, as rating_index in trip_reports.csv
SEASON = ("04-01", "10-15")


def _root_import():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in sys.path:
        sys.path.insert(0, root)
    import snowcover
    return snowcover


def interpolate(series: list[dict], day: str) -> Optional[dict]:
    """Snow fraction and snow line on `day`, linear between the clear passes
    on either side (no more than 20 days apart)."""
    d = dt.date.fromisoformat(day)
    before = [s for s in series if s["date"] <= day]
    after = [s for s in series if s["date"] >= day]
    if not before or not after:
        return None
    a, b = before[-1], after[0]
    da, db = dt.date.fromisoformat(a["date"]), dt.date.fromisoformat(b["date"])
    if (db - da).days > 20:
        return None
    w = 0.0 if db == da else (d - da).days / (db - da).days
    lerp = lambda x, y: None if x is None or y is None else x + w * (y - x)  # noqa: E731
    return {"snow_fraction": lerp(a["snow_fraction"], b["snow_fraction"]),
            "snowline_m": lerp(a["snowline_m"], b["snowline_m"]),
            "passes": f"{a['date']} / {b['date']}"}


def melt_out_date(series: list[dict], year: int, threshold: float = 0.05) -> Optional[str]:
    """First pass after June 1 from which snow stays below threshold (ignoring
    a single later blip, e.g. an early autumn dusting)."""
    yr = [s for s in series if s["date"].startswith(str(year)) and s["date"][5:] >= "06-01"]
    for i, s in enumerate(yr):
        rest = [r["snow_fraction"] for r in yr[i:] if r["date"][5:] <= "09-30"]
        if rest and sorted(rest)[len(rest) // 2] < threshold and s["snow_fraction"] < threshold:
            return s["date"]
    return None


def gauge_flow(lat: float, lon: float, area_km2: float, days: list[str]) -> dict[str, Optional[float]]:
    """Gauge-transfer estimate (tuned params) from the cached calibration data."""
    from . import calibrate
    sites, daily = calibrate.load()
    with open(calibrate.PARAMS_FILE) as f:
        p = calibrate.Params(**json.load(f)["params"])
    target = {"usgs_id": "target", "name": "target", "lat": lat, "lon": lon, "area_km2": area_km2}
    ranked = calibrate.rank_donors(p, target, sites)
    return {d: calibrate.predict_day(p, target, ranked, d, daily) for d in days}


def spearman(x: list[float], y: list[float]) -> Optional[float]:
    if len(x) < 3:
        return None

    def ranks(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(v):
            j = i
            while j + 1 < len(v) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for k in range(i, j + 1):
                r[order[k]] = (i + j) / 2
            i = j + 1
        return r
    rx, ry = ranks(x), ranks(y)
    mx, my = statistics.fmean(rx), statistics.fmean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = (sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)) ** 0.5
    return num / den if den else None


def chart(series: list[dict], rows: list[dict], years: list[int], path: str, title: str) -> None:
    """Left: whole melt season. Right: late summer zoomed in, where the
    trips are, with each report coloured by its flow rating."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.dates as mdates
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D
    flow_colours = {0: "#7b241c", 1: "#a93226", 2: "#c0392b", 3: "#e67e22", 4: "#f4d03f", 5: "#5dade2",
                    6: "#2e86c1", 7: "#1a5276", 8: "#0b2a4a"}
    palette = ["#95a5a6", "#16a085", "#8e44ad", "#d35400", "#2c3e50", "#27ae60"]
    base = dt.date(2000, 1, 1)
    as_x = lambda d: base + (d - dt.date(d.year, 1, 1))  # noqa: E731
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.8), dpi=120, gridspec_kw={"width_ratios": [1, 1.25]})
    for ax, (x0, x1, ymax) in zip(axes, ((dt.date(2000, 4, 1), dt.date(2000, 10, 15), 100),
                                         (dt.date(2000, 7, 5), dt.date(2000, 10, 5), 20))):
        for i, y in enumerate(years):
            pts = [s for s in series if s["date"].startswith(str(y))]
            ax.plot([as_x(dt.date.fromisoformat(s["date"])) for s in pts],
                    [s["snow_fraction"] * 100 for s in pts], "-", marker=".", ms=4, lw=1.3,
                    color=palette[i % len(palette)], label=str(y))
        for r in rows:
            if r["snow_pct"] is None:
                continue
            d = dt.date.fromisoformat(r["date"])
            ax.scatter([as_x(d)], [r["snow_pct"]], s=80, color=flow_colours[r["rating"]],
                       edgecolor=palette[years.index(d.year) % len(palette)], linewidth=2, zorder=5)
        ax.set_xlim(x0, x1)
        ax.set_ylim(0, ymax)
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %d"))
        ax.grid(alpha=0.3)
    axes[0].set_ylabel("Catchment snow cover (% of visible area)")
    axes[0].set_title("Melt season", fontsize=10)
    axes[1].set_title("Late summer (trip dates), zoomed", fontsize=10)
    axes[0].legend(fontsize=8, title="Year", title_fontsize=8)
    seen = sorted({r["rating"] for r in rows})
    names = RATING_NAMES
    axes[1].legend(handles=[Line2D([], [], marker="o", ls="", ms=8, color=flow_colours[k], markeredgecolor="black",
                                   label=names[k]) for k in seen],
                   fontsize=8, title="Reported flow", title_fontsize=8, loc="upper right")
    fig.suptitle(title, fontsize=11)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def load_reports(path: str) -> dict[str, dict]:
    """trip_reports.csv grouped by canyon: {id: {lat, lon, name, reports: [...]}}."""
    canyons: dict[str, dict] = {}
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            if not r.get("rating_index") or not r.get("date"):
                continue
            c = canyons.setdefault(r["canyon"], {"id": r["canyon"], "name": r.get("canyon_name") or r["canyon"],
                                                 "lat": float(r["lat"]), "lon": float(r["lon"]), "reports": []})
            c["reports"].append({"date": r["date"], "flow": r["waterflow"], "rating": int(r["rating_index"])})
    return canyons


def canyon_catchment(c: dict, out_dir: str):
    """Catchment polygon and area, cached as <id>_catchment.geojson."""
    snowcover = _root_import()
    path = os.path.join(out_dir, f"{c['id']}_catchment.geojson")
    if not os.path.isfile(path):
        import asyncio
        import catchment
        res = asyncio.run(catchment.delineate(c["lat"], c["lon"]))
        with open(path, "w") as f:
            json.dump(res.to_geojson(), f)
    with open(path) as f:
        area = json.load(f)["features"][0]["properties"]["area_km2"]
    return snowcover.load_polygon(path), area


def validate_canyon(c: dict, out_dir: str, cache_dir: str, make_chart: bool) -> list[dict]:
    snowcover = _root_import()
    polygon, area_km2 = canyon_catchment(c, out_dir)
    years = sorted({int(r["date"][:4]) for r in c["reports"]})
    series: list[dict] = []
    for y in years:
        for s in snowcover.snow_series(polygon, f"{y}-{SEASON[0]}", f"{y}-{SEASON[1]}", cache_dir=cache_dir):
            series.append({"date": s.date, "snow_fraction": s.snow_fraction,
                           "clear_fraction": s.clear_fraction, "snowline_m": s.snowline_m})
    with open(os.path.join(out_dir, f"{c['id']}_snow_series.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["date", "snow_fraction", "clear_fraction", "snowline_m"])
        w.writeheader()
        w.writerows(series)
    flows = gauge_flow(c["lat"], c["lon"], area_km2, [r["date"] for r in c["reports"]])
    melt = {y: melt_out_date(series, y) for y in years}
    rows = []
    for r in sorted(c["reports"], key=lambda r: r["date"]):
        iv = interpolate(series, r["date"])
        mo = melt.get(int(r["date"][:4]))
        rows.append({
            "canyon": c["id"], "date": r["date"], "flow": r["flow"], "rating": r["rating"],
            "snow_pct": None if not iv or iv["snow_fraction"] is None else round(iv["snow_fraction"] * 100, 1),
            "snowline_m": None if not iv or iv["snowline_m"] is None else round(iv["snowline_m"]),
            "passes": iv["passes"] if iv else "",
            "melt_out": mo or "",
            "days_after_melt_out": (dt.date.fromisoformat(r["date"]) - dt.date.fromisoformat(mo)).days if mo else None,
            "gauge_model_cfs": None if flows.get(r["date"]) is None else round(flows[r["date"]], 1),
        })
    if make_chart:
        chart(series, rows, years, os.path.join(out_dir, f"{c['id']}_snow_vs_reports.png"),
              f"{c['name']}: Sentinel-2 snow cover by year, with trip-report flow ratings")
    return rows


def correlations(rows: list[dict]) -> dict:
    def rho(key, sign=1):
        ok = [r for r in rows if r[key] is not None]
        v = spearman([r["rating"] for r in ok], [sign * r[key] for r in ok])
        return None if v is None else round(v, 2), len(ok)
    return {"snow_pct": rho("snow_pct"), "before_melt_out": rho("days_after_melt_out", -1),
            "gauge_model_cfs": rho("gauge_model_cfs")}


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--reports", default=os.path.join(HERE, "trip_reports.csv"))
    ap.add_argument("--canyon", action="append", help="Only these canyon ids (repeatable)")
    ap.add_argument("--out-dir", default=os.path.join(HERE, "snow"))
    ap.add_argument("--cache-dir", default="output/snowcover")
    ap.add_argument("--no-chart", action="store_true")
    args = ap.parse_args(argv)
    make_chart = not args.no_chart
    if make_chart:
        try:
            import matplotlib  # noqa: F401  (dev dependency)
        except ImportError:
            print("matplotlib not installed; skipping charts")
            make_chart = False
    os.makedirs(args.out_dir, exist_ok=True)
    canyons = load_reports(args.reports)
    all_rows = []
    for cid, c in canyons.items():
        if args.canyon and cid not in args.canyon:
            continue
        try:
            rows = validate_canyon(c, args.out_dir, args.cache_dir, make_chart)
        except Exception as e:  # e.g. outside 3DEP coverage (Canada)
            print(f"{cid}: skipped ({str(e)[:120]})")
            continue
        all_rows += rows
        print(f"\n{c['name']}")
        print(f"{'date':10}  {'reported':13} {'snow':>6} {'line':>6} {'post-melt':>9} {'model':>7}")
        for r in rows:
            print(f"{r['date']}  {r['flow']:13} {'' if r['snow_pct'] is None else '%5.1f%%' % r['snow_pct']:>6} "
                  f"{'' if r['snowline_m'] is None else '%5dm' % r['snowline_m']:>6} "
                  f"{'' if r['days_after_melt_out'] is None else '%+4dd' % r['days_after_melt_out']:>9} "
                  f"{'' if r['gauge_model_cfs'] is None else '%6.1f' % r['gauge_model_cfs']:>7}")
        print("melt-out (snow < 5%):", ", ".join(sorted({f"{r['date'][:4]} {r['melt_out'] or 'n/a'}" for r in rows})))
        print("rank correlation with reported flow (rho, n):", correlations(rows))
    if not all_rows:
        return 1
    with open(os.path.join(args.out_dir, "check.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(all_rows[0]))
        w.writeheader()
        w.writerows(all_rows)
    print("\nall canyons (rho, n):", correlations(all_rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
