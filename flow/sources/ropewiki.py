"""RopeWiki: canyon coordinates, the gauges a page links to, and its text.

The page's free text is where flow thresholds live ("above 25 cfs ..."), so we
store the wikitext and pull out USGS site numbers and cfs mentions as hints."""
from __future__ import annotations

import re
from typing import Optional

from ..http import Http
from ..store import Event, Site

API = "https://ropewiki.com/api.php"

USGS_PATTERNS = [
    re.compile(r"site_no=(\d{8,15})"),
    re.compile(r"monitoring-location/(?:USGS-)?(\d{8,15})"),
    re.compile(r"\bUSGS[\s#:-]*(\d{8,15})\b"),
    re.compile(r"\bgauge\s*#?\s*(\d{8})\b", re.I),
]
CFS_PATTERN = re.compile(r"([^.\n]{0,120}?\b(\d{1,5}(?:,\d{3})?)\s*cfs\b[^.\n]{0,120})", re.I)


def search(http: Http, query: str, limit: int = 5) -> list[str]:
    data = http.get_json(API, {"action": "opensearch", "search": query, "limit": limit,
                               "namespace": 0, "format": "json"})
    return list(data[1]) if len(data) > 1 else []


def coordinates(http: Http, title: str) -> Optional[tuple[float, float]]:
    data = http.get_json(API, {"action": "ask", "query": f"[[{title}]]|?Has coordinates", "format": "json"})
    results = (data.get("query") or {}).get("results") or {}
    for page in results.values():
        pts = page.get("printouts", {}).get("Has coordinates") or []
        if pts and pts[0].get("lat") is not None:
            return float(pts[0]["lat"]), float(pts[0]["lon"])
    return None


def wikitext(http: Http, title: str, archive: Optional[str] = None) -> str:
    data = http.get_json(API, {"action": "parse", "page": title, "prop": "wikitext",
                               "format": "json", "redirects": 1}, archive=archive)
    wt = (data.get("parse") or {}).get("wikitext") or {}
    return wt.get("*", "") if isinstance(wt, dict) else str(wt)


def usgs_sites_in(text: str) -> list[str]:
    found: list[str] = []
    for pat in USGS_PATTERNS:
        for m in pat.finditer(text):
            if m.group(1) not in found:
                found.append(m.group(1))
    return found


def cfs_mentions(text: str) -> list[dict]:
    out = []
    for m in CFS_PATTERN.finditer(text):
        out.append({"cfs": float(m.group(2).replace(",", "")), "context": " ".join(m.group(1).split())})
    return out


def resolve_title(http: Http, title: Optional[str], search_query: str) -> Optional[str]:
    """Use the configured title if it has coordinates, else the first search hit that does."""
    candidates = ([title] if title else []) + [t for t in search(http, search_query) if t != title]
    for t in candidates:
        if coordinates(http, t):
            return t
    return None


def fetch_canyon(http: Http, canyon_id: str, title: Optional[str], search_query: str):
    """Returns (site or None, events)."""
    resolved = resolve_title(http, title, search_query)
    if not resolved:
        return None, []
    lat, lon = coordinates(http, resolved) or (None, None)
    text = wikitext(http, resolved, archive=f"ropewiki-{canyon_id}")
    gauges = usgs_sites_in(text)
    site = Site(id=canyon_id, kind="canyon", name=resolved, lat=lat, lon=lon,
                meta={"ropewiki_title": resolved,
                      "ropewiki_url": f"https://ropewiki.com/{resolved.replace(' ', '_')}",
                      "ropewiki_usgs_sites": gauges})
    events = [
        Event("ropewiki", canyon_id, "page", "wikitext", None, {"title": resolved, "wikitext": text}),
        Event("ropewiki", canyon_id, "flow_hints", "cfs_mentions", None,
              {"usgs_sites": gauges, "cfs_mentions": cfs_mentions(text)}),
    ]
    return site, events


def pages_near(http: Http, lat: float, lon: float, radius_km: float = 1.5, limit: int = 5) -> list[dict]:
    """RopeWiki pages with coordinates within radius_km, nearest first."""
    from .geo import haversine_km
    data = http.get_json(API, {
        "action": "ask", "format": "json",
        "query": f"[[Has coordinates::{lat:.5f}, {lon:.5f} ({radius_km} km)]]|?Has coordinates|limit={limit * 4}"})
    out = []
    for title, page in ((data.get("query") or {}).get("results") or {}).items():
        pts = page.get("printouts", {}).get("Has coordinates") or []
        if pts and pts[0].get("lat") is not None:
            d = haversine_km(lat, lon, float(pts[0]["lat"]), float(pts[0]["lon"]))
            out.append({"title": title, "distance_km": round(d, 3)})
    return sorted(out, key=lambda p: p["distance_km"])[:limit]


def fetch_near(http: Http, canyon_id: str, lat: float, lon: float, title: Optional[str] = None):
    """Page facts for user-picked coordinates: the named page if it exists,
    otherwise the nearest RopeWiki page within 1.5 km."""
    chosen = title if title and coordinates(http, title) else None
    if not chosen:
        near = pages_near(http, lat, lon)
        chosen = near[0]["title"] if near else None
    if not chosen:
        return None, []
    return fetch_canyon(http, canyon_id, chosen, chosen)
