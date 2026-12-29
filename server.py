#!/usr/bin/env python3
"""Canyon Flow web app.

    python server.py            # http://localhost:8080

One form: a point (or a RopeWiki canyon name) and a few options. The server
delineates the catchment (catchment.py), writes it as GeoJSON and KML, then
builds the flow and condition reports (flow/) for it. Progress streams back
to the page as it happens.

Endpoints
    GET  /                       the page (static/index.html)
    POST /api/run                JSON request; response is NDJSON, one object
                                 per line: {"log": ...} while working, then
                                 {"result": ...} or {"error": ...}
    GET  /api/ropewiki/search    ?q=   canyon name suggestions
    GET  /api/ropewiki/coords    ?title=  coordinates of a RopeWiki page
    GET  /output/...             files written by runs
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import logging
import math
import os
import re
import urllib.parse
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional
from xml.sax.saxutils import escape

from aiohttp import web

import catchment
import geology
import snowcover
from flow import ingest as flow_ingest
from flow import report as flow_report
from flow.http import Http
from flow.sources import ropewiki

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(HERE, "static")
OUTPUT_DIR = "output"
# Hosting limits: runs at once (each holds a few DEM grids in memory) and how
# long run files are kept before they are swept (the point cache is kept).
MAX_RUNS = int(os.environ.get("MAX_RUNS", 2))
OUTPUT_MAX_AGE_H = float(os.environ.get("OUTPUT_MAX_AGE_H", 24))
HEARTBEAT_S = 15

log = logging.getLogger("canyonflow")


# ---------------------------------------------------------------- request


class BadRequest(ValueError):
    pass


def _bool(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def _num(data: dict, key: str, default: float, lo: float, hi: float) -> float:
    raw = data.get(key)
    if raw in (None, ""):
        return default
    try:
        v = float(raw)
    except (TypeError, ValueError):
        raise BadRequest(f"{key} must be a number")
    if not math.isfinite(v):
        raise BadRequest(f"{key} must be a number")
    return min(hi, max(lo, v))


def _date(v) -> Optional[str]:
    if v in (None, ""):
        return None
    try:
        d = dt.date.fromisoformat(str(v))
    except ValueError:
        raise BadRequest("snow_date must be YYYY-MM-DD")
    if not dt.date(2017, 1, 1) <= d <= dt.date.today():
        raise BadRequest("snow_date must be between 2017-01-01 and today")
    return d.isoformat()


def parse_point(text: str) -> tuple[float, float]:
    m = re.fullmatch(r"\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*", text or "")
    if not m:
        raise BadRequest("coordinates must be 'lat, lon' in decimal degrees")
    lat, lon = float(m.group(1)), float(m.group(2))
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise BadRequest("coordinates out of range")
    return lat, lon


@dataclass
class RunRequest:
    lat: float
    lon: float
    name: str = ""
    dem: str = catchment.DEFAULT_DATASET
    snap: bool = True
    expand: float = catchment.DEFAULT_EXPAND
    flow: bool = True
    days: int = 7
    gauge_radius_km: float = 25.0
    exponent: float = flow_report.DEFAULT_EXPONENT
    ropewiki_title: Optional[str] = None
    snow_box: bool = True
    snow_date: Optional[str] = None   # YYYY-MM-DD; default today
    snow_area_mi2: float = snowcover.DEFAULT_AREA_MI2
    geology: bool = True              # rock type at the canyon and over the catchment

    @classmethod
    def from_dict(cls, data: dict) -> "RunRequest":
        if "lat" in data and "lon" in data:
            try:
                lat, lon = parse_point(f"{data['lat']},{data['lon']}")
            except TypeError:
                raise BadRequest("lat and lon must be numbers")
        else:
            lat, lon = parse_point(str(data.get("coordinates", "")))
        dem = data.get("dem") or catchment.DEFAULT_DATASET
        if dem not in catchment.DATASET_ARCSEC:
            raise BadRequest(f"dem must be one of {sorted(catchment.DATASET_ARCSEC)}")
        name = str(data.get("name") or "").strip()[:120]
        return cls(
            lat=lat, lon=lon, name=name, dem=dem,
            snap=_bool(data.get("snap", True)),
            expand=_num(data, "expand", catchment.DEFAULT_EXPAND, 0.02, 0.3),
            flow=_bool(data.get("flow", True)),
            days=int(_num(data, "days", 7, 1, 60)),
            gauge_radius_km=_num(data, "gauge_radius_km", 25.0, 5, 100),
            exponent=_num(data, "exponent", flow_report.DEFAULT_EXPONENT, 0.5, 1.2),
            ropewiki_title=(str(data["ropewiki_title"]).strip() or None) if data.get("ropewiki_title") else None,
            snow_box=_bool(data.get("snow_box", True)),
            snow_date=_date(data.get("snow_date")),
            snow_area_mi2=_num(data, "snow_area_mi2", snowcover.DEFAULT_AREA_MI2, 0.5, 50),
            geology=_bool(data.get("geology", True)),
        )


# ---------------------------------------------------------------- outputs


def slug(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9.-]+", "-", text).strip("-").lower()
    return s[:80] or "point"


def catchment_kml(result: catchment.CatchmentResult, name: str) -> str:
    """KML with the requested point, the snapped point and the catchment."""
    label = escape(name)

    def ring(poly) -> str:
        return " ".join(f"{x:.6f},{y:.6f}" for x, y in poly.exterior.coords)

    def placemark(title: str, lon: float, lat: float) -> str:
        return (f"<Placemark><name>{escape(title)}</name>"
                f"<Point><coordinates>{lon:.6f},{lat:.6f}</coordinates></Point></Placemark>")

    s = result.stats()
    desc = escape(f"{s['area_km2']:.2f} km², elevation {s['elev_min_m']:.0f}–{s['elev_max_m']:.0f} m "
                  f"(mean {s['elev_mean_m']:.0f} m), {s['dataset']} DEM")
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<kml xmlns="http://www.opengis.net/kml/2.2"><Document>',
        f"<name>{label}</name>",
        '<Style id="catchment"><LineStyle><color>ffd18802</color><width>2</width></LineStyle>'
        '<PolyStyle><color>33d18802</color></PolyStyle></Style>',
        placemark(f"{name} (requested point)", result.lon, result.lat),
    ]
    if result.snapped:
        parts.append(placemark(f"{name} (stream point used)", *result.snapped))
    for poly in result.polygons:
        holes = "".join(f"<innerBoundaryIs><LinearRing><coordinates>"
                        f"{' '.join(f'{x:.6f},{y:.6f}' for x, y in h.coords)}"
                        f"</coordinates></LinearRing></innerBoundaryIs>" for h in poly.interiors)
        parts.append(
            f"<Placemark><name>{label} catchment</name><description>{desc}</description>"
            f"<styleUrl>#catchment</styleUrl><Polygon><outerBoundaryIs><LinearRing>"
            f"<coordinates>{ring(poly)}</coordinates></LinearRing></outerBoundaryIs>{holes}</Polygon></Placemark>"
        )
    parts.append("</Document></kml>")
    return "\n".join(parts)


def write_text(path: str, text: str) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.part"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)
    return path


def sweep_outputs(outdir: str, max_age_h: float = OUTPUT_MAX_AGE_H, keep=("cache",)) -> int:
    """Delete run files older than max_age_h so a hosted disk does not fill up."""
    if max_age_h <= 0:
        return 0
    cutoff = dt.datetime.now().timestamp() - max_age_h * 3600
    removed = 0
    for root, dirs, files in os.walk(outdir, topdown=True):
        if root == outdir:
            dirs[:] = [d for d in dirs if d not in keep]
        for f in files:
            path = os.path.join(root, f)
            try:
                if os.path.getmtime(path) < cutoff:
                    os.remove(path)
                    removed += 1
            except OSError:
                pass
    for root, dirs, files in os.walk(outdir, topdown=False):
        if root != outdir and not os.listdir(root):
            try:
                os.rmdir(root)
            except OSError:
                pass
    return removed


def output_url(path: str, outdir: str) -> str:
    """Where the page can download a file written under outdir."""
    rel = os.path.relpath(path, outdir).replace(os.sep, "/")
    return "/output/" + urllib.parse.quote(rel)


# ---------------------------------------------------------------- the run

LogFn = Callable[[str], Awaitable[None]]


@dataclass
class RunResult:
    request: RunRequest
    name: str
    catchment: catchment.CatchmentResult
    files: dict = field(default_factory=dict)
    report: Optional[dict] = None
    snow_box: Optional[dict] = None
    geology: Optional[dict] = None

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "lat": self.request.lat,
            "lon": self.request.lon,
            "catchment": self.catchment.stats(),
            "geojson": self.catchment.to_geojson(),
            "files": self.files,
            "report": self.report,
            "snow_box": self.snow_box,
            "geology": self.geology,
        }


async def run(req: RunRequest, say: LogFn, outdir: str = OUTPUT_DIR) -> RunResult:
    name = req.name or f"{req.lat:.5f}, {req.lon:.5f}"
    await say(f"Catchment for {name}")
    result = await catchment.delineate(
        req.lat, req.lon, dataset=req.dem, snap=req.snap, expand_factor=req.expand,
        workdir=outdir, log=say,
    )
    if result.clipped:
        await say("Warning: the catchment still reaches the edge of the largest DEM, so it may be cut off.")

    folder = os.path.join(outdir, slug(f"{name}-{req.lat:.4f}-{req.lon:.4f}"))
    fc = result.to_geojson()
    for feat in fc["features"]:
        feat["properties"]["name"] = name
    files = {
        "geojson": output_url(write_text(os.path.join(folder, "catchment.geojson"), json.dumps(fc)), outdir),
        "kml": output_url(write_text(os.path.join(folder, "catchment.kml"), catchment_kml(result, name)), outdir),
    }
    out = RunResult(req, name, result, files)

    if req.geology:
        await say("Rock type at the canyon and across the catchment (Macrostrat geologic maps)...")
        try:  # rock_report never raises, but the run must not hinge on it
            out.geology = await asyncio.to_thread(
                geology.rock_report, req.lat, req.lon, result.polygon,
                cache_dir=os.path.join(outdir, "cache", "geology"),
            )
        except Exception as e:
            log.exception("geology failed")
            out.geology = {"ok": False, "canyon": None, "catchment": None, "errors": [str(e)[:200]]}
        await say(geology.summary(out.geology))

    if req.flow:
        await say("Flow and condition report: gauges, NOAA, NWS, Open-Meteo, SNOTEL, RopeWiki...")
        try:
            out.report = await asyncio.to_thread(
                flow_ingest.report_for_point, req.lat, req.lon,
                name=req.name, ropewiki_title=req.ropewiki_title or req.name or None,
                catchment_result=result, workdir=outdir, days=req.days,
                gauge_radius_km=req.gauge_radius_km, exponent=req.exponent,
            )
        except Exception as e:  # the report is an add-on; the catchment still stands
            log.exception("flow report failed")
            await say(f"Flow report failed: {e}")
        else:
            for source, status in out.report.get("sources", {}).items():
                if not status.get("ok"):
                    await say(f"{source} unavailable: {status.get('error', '')[:160]}")
            sc = out.report.get("conditions", {}).get("snow_cover") or {}
            if sc.get("image"):  # file path -> URL the page can load
                sc["image"] = output_url(sc["image"], outdir)
            if out.geology is not None:
                out.report["conditions"]["geology"] = out.geology
            md = write_text(os.path.join(folder, "flow-report.md"), flow_report.to_markdown(out.report))
            files["report_md"] = output_url(md, outdir)
            est = out.report["flow"]["estimate_cfs"]
            await say("Flow estimate: " + (f"{est:.0f} cfs" if est is not None else "none"))
    if req.snow_box:
        when = req.snow_date or "today"
        await say(f"Satellite snow over {req.snow_area_mi2:g} sq mi around the point, clear looks closest to {when}...")
        try:
            sc = await asyncio.to_thread(
                snowcover.snow_around, req.lat, req.lon, req.snow_date, area_mi2=req.snow_area_mi2,
                cache_dir=os.path.join(outdir, "snowcover"),
                image_path=os.path.join(folder, f"snow-{req.snow_date or dt.date.today().isoformat()}.png"),
            )
        except Exception as e:  # imagery is an add-on too
            log.exception("snow box failed")
            await say(f"Satellite snow failed: {e}")
        else:
            out.snow_box = {**sc.to_dict(), "area_mi2": req.snow_area_mi2,
                            "image": output_url(sc.image, outdir) if sc.image else None}
            await say(sc.summary_short().capitalize())
    await say("Done")
    return out


# ---------------------------------------------------------------- handlers


async def handle_index(request: web.Request) -> web.FileResponse:
    return web.FileResponse(os.path.join(STATIC_DIR, "index.html"))


async def handle_run(request: web.Request) -> web.StreamResponse:
    try:
        data = await request.json()
        if not isinstance(data, dict):
            raise BadRequest("send a JSON object")
        req = RunRequest.from_dict(data)
    except json.JSONDecodeError:
        return web.json_response({"error": "send a JSON object"}, status=400)
    except BadRequest as e:
        return web.json_response({"error": str(e)}, status=400)

    resp = web.StreamResponse(headers={"Content-Type": "application/x-ndjson", "Cache-Control": "no-store"})
    await resp.prepare(request)

    async def send(obj: dict) -> None:
        await resp.write((json.dumps(obj) + "\n").encode())

    async def say(msg: str) -> None:
        log.info(msg)
        await send({"log": msg})

    async def heartbeat() -> None:
        # Some steps (gauge history, NOAA) go a minute without a log line;
        # hosting proxies drop a silent connection, so keep it talking.
        n = 0
        while True:
            await asyncio.sleep(HEARTBEAT_S)
            n += 1
            await send({"tick": n})

    beat = asyncio.create_task(heartbeat())
    try:
        runs: asyncio.Semaphore = request.app["runs"]
        if runs.locked():
            await say("Another run is in progress; yours starts when it finishes...")
        async with runs:
            outdir = request.app["outdir"]
            await asyncio.to_thread(sweep_outputs, outdir)
            result = await run(req, say, outdir)
        await send({"result": result.to_dict()})
    except (ConnectionResetError, asyncio.CancelledError):
        raise  # the page went away
    except Exception as e:  # noqa: BLE001 - report any failure to the page
        log.exception("run failed")
        await send({"error": str(e) or type(e).__name__})
    finally:
        beat.cancel()
    await resp.write_eof()
    return resp


def _ropewiki_http() -> Http:
    return Http(retries=0, timeout=8)


async def handle_ropewiki_search(request: web.Request) -> web.Response:
    q = request.query.get("q", "").strip()
    if len(q) < 2:
        return web.json_response({"results": []})
    try:
        titles = await asyncio.to_thread(ropewiki.search, _ropewiki_http(), q, 10)
    except Exception as e:  # noqa: BLE001
        log.warning("RopeWiki search failed: %s", e)
        return web.json_response({"results": [], "error": "RopeWiki unavailable"})
    return web.json_response({"results": [
        {"title": t, "url": "https://ropewiki.com/" + urllib.parse.quote(t.replace(" ", "_"))} for t in titles
    ]})


async def handle_ropewiki_coords(request: web.Request) -> web.Response:
    title = request.query.get("title", "").strip()
    if not title:
        return web.json_response({"error": "title required"}, status=400)
    try:
        pt = await asyncio.to_thread(ropewiki.coordinates, _ropewiki_http(), title)
    except Exception as e:  # noqa: BLE001
        log.warning("RopeWiki coordinates failed: %s", e)
        return web.json_response({"error": "RopeWiki unavailable"}, status=502)
    if not pt:
        return web.json_response({"error": "no coordinates on that page"}, status=404)
    return web.json_response({"lat": pt[0], "lon": pt[1]})


def make_app(outdir: str = OUTPUT_DIR) -> web.Application:
    os.makedirs(outdir, exist_ok=True)
    app = web.Application()
    app["outdir"] = outdir
    app["runs"] = asyncio.Semaphore(MAX_RUNS)
    app.router.add_get("/", handle_index)
    app.router.add_post("/api/run", handle_run)
    app.router.add_get("/api/ropewiki/search", handle_ropewiki_search)
    app.router.add_get("/api/ropewiki/coords", handle_ropewiki_coords)
    app.router.add_static("/static", STATIC_DIR)
    app.router.add_static("/output", outdir)
    return app


def main() -> None:
    p = argparse.ArgumentParser(description="Canyon Flow web app")
    p.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"),
                   help="address to listen on (default 0.0.0.0; use :: for IPv6 too)")
    p.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8080)))
    p.add_argument("--output", default=OUTPUT_DIR, help="where runs write files")
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    web.run_app(make_app(args.output), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
