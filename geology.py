#!/usr/bin/env python3
"""Rock type at the canyon and across its catchment, for the US and Canada.

Source: Macrostrat (https://macrostrat.org, CC-BY 4.0), which merges state,
provincial and national geologic maps: USGS and state survey maps in the US,
the BC, Alberta, Ontario, Yukon and other provincial maps in Canada, and the
Geological Map of North America where nothing more detailed exists.

    rock_report(lat, lon, polygon)   # never raises; {"ok": False, ...} if no data
    python geology.py 47.45 -121.70  # CLI

Per point we ask Macrostrat for the most detailed map unit there (zoom 12),
then fall back to the continent-scale map (zoom 8) if the detailed maps have
a gap. For the catchment we sample a grid of points inside the polygon and
report each unit's share of them, plus the share of igneous, metamorphic,
sedimentary rock and loose sediment (glacial drift, alluvium, ...).

Fail safe: every network or parsing problem is caught. A point that can't be
looked up is skipped; if nothing at all can be looked up the result says
so and the rest of the run carries on. Answers are cached on disk (geology
doesn't change), so repeat runs make no requests.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import logging
import os
import re
import sys
from typing import Callable, Optional

from flow.http import Http, HttpError  # noqa: F401 (HttpError re-exported)

API = "https://macrostrat.org/api/v2"
ZOOMS = (12, 8)              # detailed maps first, then continent scale
CATCHMENT_POINTS = 25        # grid samples inside the catchment
WORKERS = 4
log = logging.getLogger("geology")

_lith_defs: Optional[dict] = None


def _http() -> Http:
    return Http(retries=1, timeout=15.0)


def fetch_json(url: str, params: dict) -> dict:
    """One Macrostrat request. Tests replace this."""
    return _http().get_json(url, params)


# ---------------------------------------------------------------- lookups


def lith_defs() -> dict:
    """Macrostrat lithology id -> {name, class, group}. {} if unavailable."""
    global _lith_defs
    if _lith_defs is None:
        try:
            data = fetch_json(f"{API}/defs/lithologies", {"all": ""})["success"]["data"]
            _lith_defs = {int(d["lith_id"]): d for d in data}
        except Exception as e:  # noqa: BLE001 - classes are a nice-to-have
            log.warning("lithology definitions unavailable: %s", e)
            return {}
    return _lith_defs


def rock_class(liths: list, defs: dict) -> Optional[str]:
    """Most common class among a unit's lithologies: igneous, metamorphic,
    sedimentary, or 'loose sediment' for unconsolidated deposits."""
    counts: dict[str, int] = {}
    for lid in liths or []:
        d = defs.get(int(lid)) if str(lid).isdigit() else None
        if not d:
            continue
        cls = "loose sediment" if d.get("group") == "unconsolidated" else d.get("class")
        if cls:
            counts[cls] = counts.get(cls, 0) + 1
    if not counts:
        return None
    return max(counts, key=lambda c: (counts[c], c))


def tidy_lith(text: str) -> str:
    """'Major:{graywacke,argillite}, Minor:{chert}' -> 'graywacke, argillite (minor chert)'."""
    text = (text or "").strip()
    groups = dict((k.lower(), v) for k, v in re.findall(r"(Major|Minor|Incidental)\s*:\s*\{([^}]*)\}", text, re.I))
    if not groups:
        return text

    def items(s: str) -> str:
        return ", ".join(x.strip() for x in s.split(",") if x.strip())
    out = items(groups.get("major", ""))
    if groups.get("minor"):
        out += f" (minor {items(groups['minor'])})" if out else items(groups["minor"])
    return out or items(groups.get("incidental", ""))


def _age(u: dict) -> Optional[str]:
    b, t = u.get("b_int_name"), u.get("t_int_name")
    if b and t and b != t:
        return f"{b} to {t}"
    return b or t or None


def parse_unit(u: dict, defs: dict) -> Optional[dict]:
    """A Macrostrat map unit -> what the report shows. None for an empty unit."""
    if not u or not (u.get("map_id") or u.get("lith") or u.get("name")):
        return None
    lith = tidy_lith(u.get("lith") or "")
    name = (u.get("name") or u.get("strat_name") or "").strip() or (lith[:1].upper() + lith[1:])
    ref = u.get("ref") or {}
    source = ref.get("name") or ""
    if ref.get("ref_year"):
        source = f"{source} ({ref['ref_year']})".strip()
    return {
        "map_id": u.get("map_id"),
        "name": name,
        "lithology": lith,
        "rock_class": rock_class(u.get("liths") or [], defs),
        "age": _age(u),
        "scale": u.get("scale"),
        "source": source or None,
    }


def _cache_path(cache_dir: Optional[str], lat: float, lon: float) -> Optional[str]:
    if not cache_dir:
        return None
    return os.path.join(cache_dir, f"{lat:.4f}_{lon:.4f}.json")


def unit_at(lat: float, lon: float, cache_dir: Optional[str] = None) -> Optional[dict]:
    """Best map unit at a point, or None where no map covers it (ocean,
    outside North America). Raises if Macrostrat can't be reached."""
    path = _cache_path(cache_dir, lat, lon)
    if path and os.path.exists(path):
        try:
            with open(path) as f:
                return json.load(f)["unit"]
        except (OSError, ValueError, KeyError):
            pass
    defs = lith_defs()
    unit = None
    for z in ZOOMS:
        data = fetch_json(f"{API}/mobile/map_query", {"lat": f"{lat:.5f}", "lng": f"{lon:.5f}", "z": z})
        units = ((data.get("success") or {}).get("data") or {}).get("burwell") or []
        unit = next((p for p in (parse_unit(x, defs) for x in units) if p), None)
        if unit:
            break
    if path and defs:  # without class names, try again next time
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                json.dump({"unit": unit}, f)
        except OSError:
            pass
    return unit


def grid_points(polygon, n: int = CATCHMENT_POINTS) -> list[tuple[float, float]]:
    """About n (lat, lon) points on a regular grid inside the polygon (lon/lat)."""
    from shapely.geometry import Point
    minx, miny, maxx, maxy = polygon.bounds
    side = max(2, int(round((n * (maxx - minx) * (maxy - miny) / max(polygon.area, 1e-12)) ** 0.5)))
    pts = []
    for _ in range(3):  # refine the grid if a thin catchment caught too few points
        pts = [(miny + (j + 0.5) * (maxy - miny) / side, minx + (i + 0.5) * (maxx - minx) / side)
               for i in range(side) for j in range(side)]
        pts = [(la, lo) for la, lo in pts if polygon.contains(Point(lo, la))]
        if len(pts) >= n // 2:
            break
        side *= 2
    if not pts:
        c = polygon.representative_point()
        pts = [(c.y, c.x)]
    step = max(1, len(pts) // n)
    return pts[::step][:n]


def catchment_rock(polygon, cache_dir: Optional[str] = None, n: int = CATCHMENT_POINTS) -> dict:
    """Share of each map unit and rock class across the catchment."""
    pts = grid_points(polygon, n)
    units: list[Optional[dict]] = []
    failed = 0
    with cf.ThreadPoolExecutor(WORKERS) as pool:
        futures = [pool.submit(unit_at, la, lo, cache_dir) for la, lo in pts]
        for fut in futures:
            try:
                units.append(fut.result())
            except Exception as e:  # noqa: BLE001 - skip this point
                failed += 1
                log.debug("geology point failed: %s", e)
    found = [u for u in units if u]
    if not found:
        return {"ok": False, "points": len(pts), "failed": failed,
                "error": "no geologic map data for the catchment" if not failed else "geology service unreachable"}
    by_unit: dict = {}
    classes: dict[str, int] = {}
    for u in found:
        key = (u["name"].lower(), (u.get("lithology") or "").lower())  # same unit across map tiles
        entry = by_unit.setdefault(key, {**u, "count": 0})
        entry["count"] += 1
        cls = u.get("rock_class") or "unknown"
        classes[cls] = classes.get(cls, 0) + 1
    total = len(found)
    ranked = sorted(by_unit.values(), key=lambda e: -e["count"])
    out_units = [{**{k: v for k, v in e.items() if k != "count"}, "share": round(e["count"] / total, 3)}
                 for e in ranked]
    return {
        "ok": True,
        "points": len(pts),
        "failed": failed,
        "units": out_units[:6],
        "other_units": max(0, len(out_units) - 6),
        "classes": {c: round(k / total, 3) for c, k in sorted(classes.items(), key=lambda kv: -kv[1])},
    }


def rock_report(lat: float, lon: float, polygon=None, cache_dir: Optional[str] = None) -> dict:
    """Rock type at the canyon point and across the catchment. Never raises."""
    out: dict = {"source": "Macrostrat, CC-BY 4.0", "canyon": None, "catchment": None, "errors": []}
    try:
        out["canyon"] = unit_at(lat, lon, cache_dir)
        if out["canyon"] is None:
            out["errors"].append("no geologic map covers the canyon point")
    except Exception as e:  # noqa: BLE001
        log.warning("geology at canyon failed: %s", e)
        out["errors"].append(f"canyon lookup failed: {str(e)[:200]}")
    if polygon is not None:
        try:
            out["catchment"] = catchment_rock(polygon, cache_dir)
            if not out["catchment"]["ok"]:
                out["errors"].append(out["catchment"]["error"])
        except Exception as e:  # noqa: BLE001
            log.warning("geology over catchment failed: %s", e)
            out["errors"].append(f"catchment lookup failed: {str(e)[:200]}")
            out["catchment"] = {"ok": False, "error": str(e)[:200]}
    out["ok"] = bool(out["canyon"] or (out["catchment"] or {}).get("ok"))
    return out


# ---------------------------------------------------------------- text


def _unit_text(u: dict) -> str:
    bits = [u["name"]]
    if u.get("lithology") and u["lithology"].lower() != u["name"].lower():
        bits.append(u["lithology"])
    s = ": ".join(bits)
    extra = [x for x in (u.get("rock_class"), u.get("age")) if x]
    return s + (f" ({', '.join(extra)})" if extra else "")


def _rock_col(u: dict) -> str:
    lith = u.get("lithology") or ""
    return "" if lith.lower() == u["name"].lower() else lith


def summary(rep: dict) -> str:
    """One line for the run log."""
    if not rep or not rep.get("ok"):
        return "Rock type unavailable" + (f": {rep['errors'][0]}" if rep and rep.get("errors") else "")
    parts = []
    if rep.get("canyon"):
        parts.append(f"canyon in {_unit_text(rep['canyon'])}")
    cm = rep.get("catchment") or {}
    if cm.get("ok"):
        parts.append("catchment " + ", ".join(f"{s * 100:.0f}% {c}" for c, s in cm["classes"].items()))
    return "Rock type: " + "; ".join(parts)


def to_markdown(rep: Optional[dict]) -> list[str]:
    """Lines for the condition report's Markdown."""
    if not rep:
        return []
    lines = ["", f"### Rock type ({rep.get('source', 'Macrostrat')})", ""]
    if not rep.get("ok"):
        return lines + ["Rock type unavailable" + (f" ({'; '.join(rep['errors'])})." if rep.get("errors") else ".")]
    if rep.get("canyon"):
        u = rep["canyon"]
        lines.append(f"At the canyon: **{_unit_text(u)}**" + (f". Map: {u['source']}." if u.get("source") else "."))
    else:
        lines.append("At the canyon: no map data.")
    cm = rep.get("catchment") or {}
    if cm.get("ok"):
        lines += ["", "Catchment: " + ", ".join(f"{s * 100:.0f}% {c}" for c, s in cm["classes"].items())
                  + f" (from {cm['points'] - cm['failed']} sample points).", "",
                  "| Share | Unit | Rock | Class | Age |", "| --- | --- | --- | --- | --- |"]
        lines += [f"| {u['share'] * 100:.0f}% | {u['name']} | {_rock_col(u)} | {u.get('rock_class') or ''} | "
                  f"{u.get('age') or ''} |" for u in cm["units"]]
    elif rep.get("catchment"):
        lines += ["", f"Catchment: unavailable ({cm.get('error', 'no data')})."]
    return lines


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Rock type at a point (Macrostrat)")
    p.add_argument("lat", type=float)
    p.add_argument("lon", type=float)
    args = p.parse_args(argv)
    rep = rock_report(args.lat, args.lon)
    print(json.dumps(rep, indent=2))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
