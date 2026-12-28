#!/usr/bin/env python3
"""Pull everything we know about a canyon's water from every source and store it.

    python -m flow.ingest                       # all canyons in flow/canyons.json
    python -m flow.ingest --canyon dingford-creek-wa --days 30
    python -m flow.ingest --history-start 2025-10-01   # add reanalysis weather

Per canyon, in order:
  1. RopeWiki      coordinates, page text, linked USGS gauges, cfs mentions
  2. Catchment     polygon, area and elevation (catchment.py, cached); sample points
  3. USGS          nearby active gauges + hints + RopeWiki's; metadata and 15-min flow
  4. NOAA NWPS     official river forecasts at those gauges; National Water Model
                   reach flow when a reach id is known
  5. NWS           gridded forecast (rain, snow, snow level) and active alerts
  6. Open-Meteo    hourly recent + 16-day forecast at catchment points, and history
  7. SNOTEL        nearest stations' snow water equivalent, depth, precip, temperature

Each source runs on its own: a failure is logged in the run summary and the
rest carry on. Everything lands in data/flow.db (SQLite); raw responses are
kept gzipped under data/raw/ so they can be re-parsed without refetching.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import logging
import os
import sys
import traceback
from typing import Callable, Optional

from . import report, tripreports
from .http import Http
from .sources import nwps, nws, openmeteo, ropewiki, snotel, usgs
from .sources.geo import haversine_km
from .store import Site, Store

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(HERE, "canyons.json")
log = logging.getLogger("flow.ingest")


def load_canyons(path: str = DEFAULT_CONFIG) -> list[dict]:
    with open(path) as f:
        return json.load(f)["canyons"]


def catchment_points(lat: float, lon: float, workdir: str, enabled: bool = True):
    """Weather sample points inside the catchment, plus its stats.

    Falls back to the canyon point alone if the catchment can't be computed
    (no DEM access, outside the US, ...)."""
    if not enabled:
        return [(lat, lon)], None
    try:
        import catchment  # repo root module
        result = asyncio.run(catchment.delineate(lat, lon, workdir=workdir))
    except Exception as e:  # noqa: BLE001 - any failure means "no catchment"
        log.warning("catchment unavailable for %s,%s: %s", lat, lon, e)
        return [(lat, lon)], None
    return sample_points(result.polygon), result.stats()


def sample_points(polygon, n: int = 5) -> list[tuple[float, float]]:
    """Centroid plus up to n-1 points spread through the polygon (lat, lon)."""
    c = polygon.representative_point()
    pts = [(c.y, c.x)]
    minx, miny, maxx, maxy = polygon.bounds
    grid = 4
    candidates = []
    for i in range(grid):
        for j in range(grid):
            from shapely.geometry import Point
            p = Point(minx + (i + 0.5) * (maxx - minx) / grid, miny + (j + 0.5) * (maxy - miny) / grid)
            if polygon.contains(p):
                candidates.append((p.y, p.x))
    step = max(1, len(candidates) // max(1, n - 1))
    pts += candidates[::step][: n - 1]
    return pts


class Run:
    """Runs each step, recording counts or errors for the summary."""

    def __init__(self, store: Store):
        self.store = store
        self.summary: dict = {}

    def step(self, canyon_id: str, name: str, fn: Callable[[], dict]) -> Optional[dict]:
        entry = self.summary.setdefault(canyon_id, {})
        try:
            result = fn() or {}
            entry[name] = {"ok": True, **{k: v for k, v in result.items() if not k.startswith("_")}}
            log.info("[%s] %s: %s", canyon_id, name, entry[name])
            return result
        except Exception as e:  # noqa: BLE001
            entry[name] = {"ok": False, "error": f"{type(e).__name__}: {e}"[:500]}
            log.warning("[%s] %s failed: %s", canyon_id, name, e)
            log.debug(traceback.format_exc())
            return None


def ingest_canyon(run: Run, http: Http, canyon: dict, days: int, history_start: Optional[dt.date],
                  workdir: str, gauge_radius_km: float, use_catchment: bool,
                  fixed_coords: bool = False, catchment_result=None) -> None:
    """fixed_coords: the coordinates in `canyon` are what the user picked, so
    RopeWiki only adds page facts and never moves the point.
    catchment_result: an already-computed catchment.CatchmentResult to reuse."""
    store, cid = run.store, canyon["id"]
    lat, lon = canyon.get("approx_lat"), canyon.get("approx_lon")
    rw_gauges: list[str] = []

    def do_ropewiki():
        nonlocal lat, lon, rw_gauges
        if fixed_coords:
            site, events = ropewiki.fetch_near(http, cid, lat, lon, canyon.get("ropewiki_title"))
        else:
            site, events = ropewiki.fetch_canyon(http, cid, canyon.get("ropewiki_title"),
                                                 canyon.get("ropewiki_search", canyon["name"]))
        if site is None:
            raise LookupError(f"no RopeWiki page found for {canyon['name']!r}")
        if fixed_coords:
            site.lat, site.lon = lat, lon
            site.name = canyon["name"] or site.name
        lat, lon = site.lat, site.lon
        rw_gauges = site.meta["ropewiki_usgs_sites"]
        store.upsert_sites([site])
        store.add_events(events)
        return {"title": site.meta.get("ropewiki_title"), "lat": lat, "lon": lon, "usgs_sites": rw_gauges}

    if run.step(cid, "ropewiki", do_ropewiki) is None:
        store.upsert_sites([Site(cid, "canyon", canyon["name"], lat, lon,
                                 meta={} if fixed_coords else {"coords": "approximate"})])
    if lat is None:
        return

    points, stats = [(lat, lon)], None

    def do_catchment():
        nonlocal points, stats
        if catchment_result is not None:
            points, stats = sample_points(catchment_result.polygon), catchment_result.stats()
        else:
            points, stats = catchment_points(lat, lon, workdir, use_catchment)
        if stats:
            site = store.get_site(cid)
            site.meta["catchment"] = stats
            store.upsert_sites([site])
        store.upsert_sites([Site(f"{cid}:p{i}", "weather_point", f"{canyon['name']} point {i}", p[0], p[1],
                                 meta={"canyon": cid}) for i, p in enumerate(points)])
        return {"points": len(points), "area_km2": stats and stats["area_km2"]}

    run.step(cid, "catchment", do_catchment)

    gauges: list[str] = []

    def do_usgs_sites():
        nonlocal gauges
        near = usgs.sites_near(http, lat, lon, gauge_radius_km)
        wanted = {s.meta["usgs_id"] for s in near}
        extra = [g for g in canyon.get("gauge_hints", []) + rw_gauges if g not in wanted]
        sites = near + usgs.site_info(http, extra)
        for s in sites:
            # A gauge can serve several canyons: merge with what earlier canyons
            # stored instead of overwriting it, and keep distance per canyon.
            prev_site = store.get_site(s.id)
            prev = (prev_site.meta or {}) if prev_site else {}
            s.meta["candidate_for"] = sorted(set(prev.get("candidate_for", [])) | {cid})
            if s.meta.get("distance_km") is None:
                s.meta["distance_km"] = round(haversine_km(lat, lon, s.lat, s.lon), 2)
            s.meta["near"] = {**prev.get("near", {}), cid: s.meta["distance_km"]}
            rw = set(prev.get("ropewiki_linked_for", []))
            if s.meta["usgs_id"] in rw_gauges:
                rw.add(cid)
            else:
                rw.discard(cid)
            s.meta["ropewiki_linked_for"] = sorted(rw)
            s.meta["linked_by_ropewiki"] = bool(rw)
        store.upsert_sites(sites)
        gauges = [s.meta["usgs_id"] for s in sites]
        return {"gauges": gauges}

    run.step(cid, "usgs_sites", do_usgs_sites)

    def do_usgs_iv():
        obs = usgs.iv(http, gauges, period=f"P{days}D")
        return {"rows": store.add_observations(obs)}

    run.step(cid, "usgs_flow", do_usgs_iv)

    def do_nwps():
        rows, forecast_gauges, reaches = 0, [], []
        for g in gauges:
            meta = nwps.gauge(http, g)
            if not meta:
                continue
            lid = meta.get("lid") or g
            reach = (meta.get("reach") or {}).get("reachId") or meta.get("reachId")
            site = store.get_site(f"usgs:{g}")
            if site:
                site.meta.update({"nws_lid": lid, "nwm_reach_id": reach})
                store.upsert_sites([site])
            try:
                rows += store.add_observations(nwps.stageflow(http, f"usgs:{g}", lid))
                forecast_gauges.append(lid)
            except Exception as e:  # noqa: BLE001 - gauges without a river forecast
                log.info("no stageflow for %s: %s", lid, e)
            if reach:
                rows += store.add_observations(nwps.nwm_reach(http, f"usgs:{g}", str(reach)))
                reaches.append(reach)
        if canyon.get("nwm_reach_id"):
            rows += store.add_observations(nwps.nwm_reach(http, cid, str(canyon["nwm_reach_id"])))
            reaches.append(canyon["nwm_reach_id"])
        return {"rows": rows, "forecast_gauges": forecast_gauges, "nwm_reaches": reaches}

    run.step(cid, "noaa_nwps", do_nwps)

    def do_nws():
        rows = store.add_observations(nws.gridpoint_forecast(http, cid, lat, lon))
        alerts = nws.alerts(http, cid, lat, lon)
        store.add_events(alerts)
        return {"rows": rows, "alerts": [a.payload.get("event") for a in alerts]}

    run.step(cid, "nws", do_nws)

    def do_openmeteo():
        rows = store.add_observations(openmeteo.forecast(http, cid, points, past_days=min(days, 92)))
        if history_start:
            end = dt.date.today() - dt.timedelta(days=6)
            if history_start < end:
                rows += store.add_observations(openmeteo.history(http, cid, points, history_start, end))
        return {"rows": rows}

    run.step(cid, "openmeteo", do_openmeteo)

    def do_snotel():
        stations = snotel.stations_near(http, lat, lon, state=canyon.get("state", "WA"))
        for st in stations:
            prev = store.get_site(st.id)
            st.meta["near"] = {**(prev.meta.get("near", {}) if prev else {}), cid: st.meta["distance_km"]}
        store.upsert_sites(stations)
        rows = store.add_observations(snotel.daily(http, [s.meta["triplet"] for s in stations], days=days))
        return {"stations": [s.name for s in stations], "rows": rows}

    run.step(cid, "snotel", do_snotel)


def point_id(lat: float, lon: float) -> str:
    return f"pt:{lat:.4f},{lon:.4f}"


def report_for_point(lat: float, lon: float, name: str = "", ropewiki_title: Optional[str] = None,
                     catchment_result=None, db: str = "data/flow.db", raw_dir: Optional[str] = "data/raw",
                     workdir: str = "output", days: int = 7, gauge_radius_km: float = 25.0,
                     exponent: float = report.DEFAULT_EXPONENT, state: str = "WA",
                     snow_cover: bool = True) -> dict:
    """What the web form calls: ingest everything for the user's point, then
    build the flow and condition reports from the store. Blocking; run it in
    a worker thread from async code."""
    os.makedirs(os.path.dirname(db) or ".", exist_ok=True)
    store = Store(db)
    try:
        run = Run(store)
        run_id = store.start_run()
        cid = point_id(lat, lon)
        canyon = {"id": cid, "name": name or ropewiki_title or f"{lat:.4f}, {lon:.4f}",
                  "ropewiki_title": ropewiki_title or name or None, "approx_lat": lat, "approx_lon": lon,
                  "state": state, "gauge_hints": tripreports.anchor_gauges(lat, lon)}
        ingest_canyon(run, Http(raw_dir=raw_dir), canyon, days, None, workdir, gauge_radius_km,
                      use_catchment=catchment_result is not None, fixed_coords=True,
                      catchment_result=catchment_result)
        store.finish_run(run_id, run.summary)
        rep = report.build(store, cid, exponent=exponent)
        rep["sources"] = run.summary.get(cid, {})
        if catchment_result is not None and snow_cover:
            add_snow_cover(rep, catchment_result.polygon, workdir, cid)
        return rep
    finally:
        store.close()


def add_snow_cover(rep: dict, polygon, workdir: str, cid: str) -> None:
    """Satellite snow cover over the catchment (Sentinel-2, latest clear
    looks over the past month) into the condition report. Best effort."""
    try:
        import snowcover  # repo root; needs rasterio (a pysheds dependency)
        safe = cid.replace(":", "_").replace(",", "_")
        sc = snowcover.snow_cover(polygon, cache_dir=os.path.join(workdir, "snowcover"),
                                  image_path=os.path.join(workdir, f"snowcover_{safe}.png"))
    except Exception as e:
        logging.exception("satellite snow cover failed")
        rep.setdefault("sources", {})["sentinel2"] = {"ok": False, "error": str(e)[:300]}
        return
    rep.setdefault("sources", {})["sentinel2"] = {"ok": True}
    cond = rep["conditions"]
    cond["snow_cover"] = sc.to_dict()
    flag = report.snow_cover_flag(cond["snow_cover"])
    if flag:
        cond["flags"].append(flag)


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--canyon", action="append", help="Canyon id from the config (repeatable); default all")
    p.add_argument("--config", default=DEFAULT_CONFIG)
    p.add_argument("--db", default="data/flow.db")
    p.add_argument("--raw-dir", default="data/raw", help="Where to keep raw responses ('' to skip)")
    p.add_argument("--workdir", default="output", help="Catchment/DEM cache directory")
    p.add_argument("--days", type=int, default=7, help="Days of recent observations to pull")
    p.add_argument("--history-start", type=dt.date.fromisoformat, help="Also pull reanalysis weather from this date")
    p.add_argument("--gauge-radius-km", type=float, default=25.0)
    p.add_argument("--no-catchment", action="store_true", help="Skip DEM catchment; sample weather at the canyon point")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    canyons = load_canyons(args.config)
    if args.canyon:
        unknown = set(args.canyon) - {c["id"] for c in canyons}
        if unknown:
            p.error(f"unknown canyon id(s): {', '.join(sorted(unknown))}")
        canyons = [c for c in canyons if c["id"] in args.canyon]

    os.makedirs(os.path.dirname(args.db) or ".", exist_ok=True)
    store = Store(args.db)
    http = Http(raw_dir=args.raw_dir or None)
    run = Run(store)
    run_id = store.start_run()
    for canyon in canyons:
        ingest_canyon(run, http, canyon, args.days, args.history_start, args.workdir,
                      args.gauge_radius_km, not args.no_catchment)
    store.finish_run(run_id, run.summary)
    store.close()

    print(json.dumps(run.summary, indent=2, default=str))
    failed = [f"{c}/{s}" for c, steps in run.summary.items() for s, r in steps.items() if not r["ok"]]
    if failed:
        print(f"\n{len(failed)} step(s) failed: {', '.join(failed)}", file=sys.stderr)
    return 1 if failed and len(failed) == sum(len(s) for s in run.summary.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
