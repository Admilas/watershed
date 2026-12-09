"""Daily basin weather for the calibration gauges.

For each gauge, the upstream basin comes from the USGS NLDI service; daily
precipitation and mean temperature come from the Open-Meteo
historical archive (ERA5 / ERA5-Land reanalysis) at points inside the basin,
averaged. Days are Pacific local days, like USGS daily flows.

    python -m flow.weather_history fetch
"""
from __future__ import annotations

import csv
import gzip
import json
import math
import os
import sys
import time
from typing import Optional

from .http import Http, HttpError

HERE = os.path.join(os.path.dirname(__file__), "calibration")
BASINS_FILE = os.path.join(HERE, "basins_wa.json")
WEATHER_FILE = os.path.join(HERE, "weather_wa.csv.gz")
# Raw responses, so an interrupted fetch resumes (data/ is git-ignored).
CACHE_DIR = os.path.join(os.path.dirname(HERE), "..", "data", "openmeteo_archive")
NLDI = "https://api.water.usgs.gov/nldi/linked-data/nwissite/USGS-{}/basin"
ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
WX_START, WX_END = "2021-10-01", "2026-09-30"  # five water years
# Two variables keep the request weight inside Open-Meteo's free hourly
# limit; rain vs snow is split by temperature in the model.
DAILY_VARS = ["precipitation_sum", "temperature_2m_mean"]
SHORT = {"precipitation_sum": "precip_mm", "temperature_2m_mean": "tmean_c"}


def basin_points(polygon, max_points: int = 3) -> list[tuple[float, float]]:
    """A point inside the basin, plus a few more for big basins (one per
    ~250 km2, up to max_points), spread on a grid; (lat, lon)."""
    from shapely.geometry import Point
    rep = polygon.representative_point()
    area_km2 = polygon.area * (111.0 * 111.0 * math.cos(math.radians(rep.y)))
    n = max(1, min(max_points, round(area_km2 / 250)))
    if n == 1:
        return [(rep.y, rep.x)]
    w, s, e, nn = polygon.bounds
    pts = []
    k = 6
    for i in range(k):
        for j in range(k):
            p = Point(w + (i + 0.5) * (e - w) / k, s + (j + 0.5) * (nn - s) / k)
            if polygon.contains(p):
                pts.append((p.y, p.x))
    if len(pts) <= n:
        return pts or [(rep.y, rep.x)]
    step = len(pts) / n
    return [pts[int(i * step)] for i in range(n)]


def fetch_basins(http: Http, ids: list[str]) -> dict[str, dict]:
    from shapely.geometry import shape
    out = {}
    for sid in ids:
        try:
            gj = http.get_json(NLDI.format(sid), {"simplified": "true", "splitCatchment": "false"})
            poly = shape(gj["features"][0]["geometry"])
            if poly.geom_type == "MultiPolygon":
                poly = max(poly.geoms, key=lambda g: g.area)
            c = poly.centroid
            out[sid] = {"points": [[round(a, 4), round(b, 4)] for a, b in basin_points(poly)],
                        "centroid": [round(c.y, 4), round(c.x, 4)]}
        except (HttpError, KeyError, IndexError, ValueError) as e:
            print(f"  no basin for {sid}: {str(e)[:100]}", file=sys.stderr)
    return out


def fetch_weather(http: Http, basins: dict[str, dict], per_request: int = 8,
                  pause_s: float = 35.0) -> dict[str, dict[str, dict[str, float]]]:
    """{usgs_id: {date: {precip_mm, tmean_c}}} averaged over basin points.
    Open-Meteo weighs long requests as many calls; pausing keeps under its
    per-minute limit."""
    flat = [(sid, i, p) for sid, b in sorted(basins.items()) for i, p in enumerate(b["points"])]
    acc: dict[str, dict[str, dict[str, list[float]]]] = {}
    os.makedirs(CACHE_DIR, exist_ok=True)
    for k in range(0, len(flat), per_request):
        chunk = flat[k:k + per_request]
        cache = os.path.join(CACHE_DIR, "_".join(f"{sid}-{i}" for sid, i, _ in chunk)[:200] + ".json")
        fetched = False
        if os.path.exists(cache):
            with open(cache) as f:
                data = json.load(f)
        else:
            data, fetched = None, True
        params = {"latitude": ",".join(str(p[0]) for _, _, p in chunk),
                  "longitude": ",".join(str(p[1]) for _, _, p in chunk),
                  "start_date": WX_START, "end_date": WX_END, "daily": ",".join(DAILY_VARS),
                  "timezone": "America/Los_Angeles"}
        for attempt in range(12 if data is None else 0):
            try:
                data = http.get_json(ARCHIVE, params)
                with open(cache, "w") as f:
                    json.dump(data, f)
                break
            except HttpError as e:
                if e.status == 429 and attempt < 11:  # minutely or hourly limit: wait it out
                    print(f"  rate limited, waiting ({attempt + 1})", file=sys.stderr)
                    time.sleep(300)
                    continue
                raise
        blocks = data if isinstance(data, list) else [data]
        for (sid, _, _), block in zip(chunk, blocks):
            d = block["daily"]
            for idx, day in enumerate(d["time"]):
                slot = acc.setdefault(sid, {}).setdefault(day, {})
                for var in DAILY_VARS:
                    v = d[var][idx]
                    if v is not None:
                        slot.setdefault(SHORT[var], []).append(float(v))
        print(f"  weather {min(k + per_request, len(flat))}/{len(flat)} points", file=sys.stderr)
        if fetched and k + per_request < len(flat):
            time.sleep(pause_s)
    return {sid: {day: {v: sum(xs) / len(xs) for v, xs in vals.items()} for day, vals in days.items()}
            for sid, days in acc.items()}


def save(basins, weather) -> None:
    with open(BASINS_FILE, "w") as f:
        json.dump(basins, f, indent=0)
    with gzip.open(WEATHER_FILE, "wt", newline="") as f:
        w = csv.writer(f)
        cols = list(SHORT.values())
        w.writerow(["usgs_id", "date"] + cols)
        for sid in sorted(weather):
            for day in sorted(weather[sid]):
                row = weather[sid][day]
                w.writerow([sid, day] + [("" if row.get(c) is None else f"{row[c]:.2f}") for c in cols])


def load(path: str = WEATHER_FILE) -> dict[str, dict[str, dict[str, float]]]:
    out: dict[str, dict[str, dict[str, float]]] = {}
    if not os.path.exists(path):
        return out
    with gzip.open(path, "rt") as f:
        for row in csv.DictReader(f):
            out.setdefault(row["usgs_id"], {})[row["date"]] = {
                k: float(v) for k, v in row.items() if k not in ("usgs_id", "date") and v != ""}
    return out


def main(argv: Optional[list[str]] = None) -> int:
    from . import calibrate
    sites, _ = calibrate.load()
    http = Http(retries=3, timeout=180)
    basins = fetch_basins(http, [s["usgs_id"] for s in sites])
    for s in sites:  # NLDI has no basin for a few tiny creeks: use the gauge itself
        basins.setdefault(s["usgs_id"], {"points": [[s["lat"], s["lon"]]], "centroid": [s["lat"], s["lon"]],
                                         "gauge_point_only": True})
    print(f"{len(basins)}/{len(sites)} basins; "
          f"{sum(len(b['points']) for b in basins.values())} weather points", file=sys.stderr)
    weather = fetch_weather(http, basins)
    save(basins, weather)
    print(f"saved weather for {len(weather)} gauges", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
