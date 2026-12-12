"""Check the flow model against RopeWiki trip reports, and learn what each
canyon's flow ratings mean in cfs.

RopeWiki trip reports carry a date and a waterflow rating (Low, Moderate Low,
Moderate, Moderate High, High, Very High), and some quote a gauge ("120cfs on
the gauge"). Each report is matched to the gauge-transfer model's estimate of
the canyon's flow that day (the same rules and tuned settings the flow report
uses, run on the cached daily gauge data), and to the reference gauge
reporters quote, if the canyon has one. From those pairs we learn per-canyon
cfs cut points between ratings, score them leave-one-out against a "always
say the usual rating" baseline, and write them where the flow report reads
them.

Inputs live in flow/validation/: canyons.json lists the canyons, and
reports/<id>.txt holds the trip-report table copied from each RopeWiki page
(RopeWiki blocks cloud servers, so this is pasted by hand).

    python -m flow.tripreports fetch   # Water Survey of Canada gauges for BC canyons (network)
    python -m flow.tripreports build   # parse, match, learn, write (offline)
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import json
import math
import os
import re
import statistics
import sys
from typing import Iterable, Optional

from . import calibrate as cal
from .sources.geo import haversine_km

HERE = os.path.join(os.path.dirname(__file__), "validation")
CANYONS_FILE = os.path.join(HERE, "canyons.json")
DATASET_FILE = os.path.join(HERE, "trip_reports.csv")
RATINGS_FILE = os.path.join(HERE, "ratings.json")
REPORT_FILE = os.path.join(HERE, "VALIDATION.md")
WSC_SITES_FILE = os.path.join(HERE, "wsc_sites.json")
WSC_DAILY_FILE = os.path.join(HERE, "wsc_daily.csv.gz")

# RopeWiki's waterflow scale, low to high. Index differences are "steps".
RATINGS = ["Dry", "Very Low", "Low", "Moderate Low", "Moderate", "Moderate High", "High", "Very High", "Extreme"]
_RATING_IDX = {r.lower(): i for i, r in enumerate(RATINGS)}
QUALITY = {"amazing", "great", "good", "ok", "poor", "bad", "awful"}
DIFFICULTY = {"easy", "normal", "special challenges", "advanced", "extreme"}
DONOR_RADIUS_KM = 50.0  # don't let a far gauge stand in when the near ones have no data that day
BC_BBOX = (-123.9, 49.2, -122.7, 50.4)  # Squamish / Sea-to-Sky gauges, for BC canyons

_DATE = re.compile(r"^\s*(\d{1,2}) ([A-Z][a-z]{2}) (\d{4})\s*$")
_ICON = re.compile(r"^(?:Bar|Time)\d+\.png\s*")
_IMAGE = re.compile(r"\.(?:jpe?g|png|gif|heic|webp)\s*$", re.I)
_REPORTERS = re.compile(r"\(\d+ reports?\)")


# ---------------------------------------------------------------- parsing


def _date(line: str) -> Optional[str]:
    m = _DATE.match(line)
    if not m:
        return None
    try:
        return dt.datetime.strptime(" ".join(m.groups()), "%d %b %Y").date().isoformat()
    except ValueError:
        return None


def parse(text: str) -> list[dict]:
    """Trip reports from text copied off a RopeWiki page's trip-report table.

    The copy is one block per report: a date line, then (each optional)
    quality, waterflow, wetsuit, difficulty, time, team size, the reporters,
    and "Comment: ...". Picture file names between reports are dropped."""
    lines = text.splitlines()
    starts = [i for i, l in enumerate(lines) if _date(l)]
    out = []
    for n, i in enumerate(starts):
        block = lines[i + 1: starts[n + 1] if n + 1 < len(starts) else len(lines)]
        rep = {"date": _date(lines[i]), "quality": None, "waterflow": None, "wetsuit": None, "difficulty": None,
               "hours": None, "people": None, "skill": None, "reporters": None, "comment": ""}
        comment: Optional[list[str]] = None
        for raw in block:
            if comment is not None:
                comment.append(raw)
                continue
            if raw.startswith("Comment:"):
                comment = [raw[len("Comment:"):].strip()]
                continue
            if raw.startswith("Date\t"):
                continue
            line = _ICON.sub("", raw.strip()).strip()
            if not line or _IMAGE.search(line):
                continue
            low = line.lower()
            if _REPORTERS.search(line):
                parts = line.split("\t")
                rep["skill"] = parts[0].strip() if len(parts) > 1 else None
                rep["reporters"] = parts[-1].strip()
            elif m := re.fullmatch(r"(\d+(?:\.\d+)?) hours?", low):
                rep["hours"] = float(m.group(1))
            elif m := re.fullmatch(r"(\d+) people", low):
                rep["people"] = int(m.group(1))
            elif low in QUALITY and rep["quality"] is None and rep["waterflow"] is None:
                rep["quality"] = line
            elif low in _RATING_IDX and rep["waterflow"] is None and rep["difficulty"] is None:
                rep["waterflow"] = RATINGS[_RATING_IDX[low]]
            elif "wetsuit" in low or low in {"drysuit", "none", "swimsuit"}:
                rep["wetsuit"] = line
            elif low in DIFFICULTY:
                rep["difficulty"] = line
        if comment is not None:
            while comment and (not comment[-1].strip() or _IMAGE.search(comment[-1])):
                comment.pop()
            rep["comment"] = "\n".join(comment).strip()
        out.append(rep)
    return out


_CFS = re.compile(r"(\d{2,5}(?:\.\d+)?)\s*cfs\b", re.I)
_GAUGE_AT = re.compile(r"\bgau?ge\b[^.\d?!]{0,30}?\b(\d{2,5})\b(?!\s*(?:ft|feet|m\b|%|mm|in\b))", re.I)
_NOT_THAT_DAY = re.compile(r"\b(prior|ago|earlier|previous|last (?:week|month|year|time)|when I first|usually|normally)\b",
                           re.I)


def quoted_flows(comment: str) -> list[tuple[float, str]]:
    """cfs values a reporter quotes for the day of the trip, with the
    sentence each came from. Values in sentences about another day ("220 cfs
    a month prior") are left out."""
    out: list[tuple[float, str]] = []
    for sent in re.split(r"(?<=[.!?])\s+|\n", comment or ""):
        if _NOT_THAT_DAY.search(sent):
            continue
        vals = [float(m.group(1)) for m in _CFS.finditer(sent)] + [float(m.group(1)) for m in _GAUGE_AT.finditer(sent)]
        for v in dict.fromkeys(vals):
            out.append((v, sent.strip()))
    return out


def rating_index(r: Optional[str]) -> Optional[int]:
    return None if r is None else _RATING_IDX.get(r.lower())


# ---------------------------------------------------------------- data


def load_canyons(path: str = CANYONS_FILE) -> list[dict]:
    with open(path) as f:
        return json.load(f)["canyons"]


def load_wsc() -> tuple[list[dict], dict[str, dict[str, float]]]:
    if not os.path.exists(WSC_SITES_FILE):
        return [], {}
    return cal.load(WSC_SITES_FILE, WSC_DAILY_FILE)


def fetch_wsc(log=print) -> None:
    from .http import Http
    from .sources import wsc
    http = Http(retries=3, timeout=120)
    sites = [s for s in wsc.stations(http, BC_BBOX) if s["area_km2"] <= cal.DONOR_MAX_SQMI * cal.SQMI_TO_KM2]
    daily = {}
    for n, s in enumerate(sites, 1):
        d = wsc.daily_mean(http, s["usgs_id"], cal.START, cal.END)
        if len(d) >= 365:
            daily[s["usgs_id"]] = d
        log(f"  {n}/{len(sites)} {s['usgs_id']} {s['name'][:40]}: {len(d)} days")
    sites = [s for s in sites if s["usgs_id"] in daily]
    with open(WSC_SITES_FILE, "w") as f:
        json.dump(sites, f, indent=1)
    with gzip.open(WSC_DAILY_FILE, "wt", newline="") as f:
        w = csv.writer(f)
        w.writerow(["usgs_id", "date", "cfs"])
        for sid in sorted(daily):
            for d in sorted(daily[sid]):
                w.writerow([sid, d, f"{daily[sid][d]:g}"])
    log(f"saved {len(sites)} Water Survey of Canada gauges with >=1 year of daily flow")


def model_params() -> cal.Params:
    try:
        with open(cal.PARAMS_FILE) as f:
            p = json.load(f)["params"]
        return cal.Params(**{k: v for k, v in p.items() if k in cal.Params.__dataclass_fields__})
    except (OSError, ValueError, KeyError):
        return cal.Params()


class Model:
    """The gauge-transfer model on the cached daily gauge data, for a point."""

    def __init__(self, sites: list[dict], daily: dict[str, dict[str, float]], p: Optional[cal.Params] = None):
        self.sites, self.daily, self.p = sites, daily, p or model_params()
        self._ranked: dict[str, list] = {}

    def target(self, c: dict) -> dict:
        return {"usgs_id": f"canyon:{c['id']}", "name": c["name"], "lat": c["lat"], "lon": c["lon"],
                "area_km2": c["catchment"]["area_km2"], "huc8": "", "elev_m": None}

    def ranked(self, c: dict) -> list:
        if c["id"] not in self._ranked:
            t = self.target(c)
            self._ranked[c["id"]] = [(s, d) for s, d in cal.rank_donors(self.p, t, self.sites)
                                     if haversine_km(t["lat"], t["lon"], d["lat"], d["lon"]) <= DONOR_RADIUS_KM]
        return self._ranked[c["id"]]

    def estimate(self, c: dict, day: str) -> tuple[Optional[float], Optional[dict]]:
        """(cfs, best donor that reported that day) or (None, None)."""
        ranked = self.ranked(c)
        q = cal.predict_day(self.p, self.target(c), ranked, day, self.daily)
        if q is None:
            return None, None
        best = next(d for _, d in ranked if day in self.daily.get(d["usgs_id"], {}))
        return q, best


def pick_anchor(c: dict, model: Model, dates: list[str], top: int = 5, keep: float = 0.75) -> Optional[dict]:
    """The gauge a canyon's ratings are learned on: the one reporters quote if
    there is one, else the best-ranked nearby gauge that has data for at
    least `keep` of the best coverage of the report dates. One fixed gauge
    keeps the years comparable; a blend switches donors when one has a gap."""
    ref = c.get("reference_gauge")
    if ref:
        return {"id": ref["id"], "name": ref["name"], "quoted_by_reporters": True}
    ranked = model.ranked(c)[:top]
    cover = [sum(d in model.daily.get(s["usgs_id"], {}) for d in dates) for _, s in ranked]
    if not cover or max(cover) == 0:
        return None
    for (_, s), n in zip(ranked, cover):
        if n >= keep * max(cover):
            return {"id": s["usgs_id"], "name": s["name"], "quoted_by_reporters": False}
    return None


def build_dataset(canyons: list[dict], model: Model, read=lambda p: open(p).read()) -> list[dict]:
    rows = []
    for c in canyons:
        reps = parse(read(os.path.join(HERE, c["reports"])))
        anchor = pick_anchor(c, model, [r["date"] for r in reps])
        c["_anchor"] = anchor
        aid = anchor and anchor["id"]
        for r in reps:
            q, best = model.estimate(c, r["date"])
            quotes = quoted_flows(r["comment"])
            rows.append({
                "canyon": c["id"], "canyon_name": c["name"], "lat": c["lat"], "lon": c["lon"], "date": r["date"],
                "waterflow": r["waterflow"], "rating_index": rating_index(r["waterflow"]),
                "quality": r["quality"], "wetsuit": r["wetsuit"], "difficulty": r["difficulty"], "hours": r["hours"],
                "people": r["people"], "skill": r["skill"], "reporters": r["reporters"],
                "quoted_cfs": ";".join(f"{v:g}" for v, _ in quotes) or None,
                "anchor_gauge": aid, "anchor_gauge_cfs": model.daily.get(aid, {}).get(r["date"]) if aid else None,
                "model_cfs": None if q is None else round(q, 1),
                "model_best_donor": best and f"{best['usgs_id']} {best['name']}",
                "comment": r["comment"],
            })
    return rows


def write_dataset(rows: list[dict], path: str = DATASET_FILE) -> None:
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


# ---------------------------------------------------------------- thresholds


def fit_cuts(points: list[tuple[float, int]]) -> dict:
    """Cut points between a canyon's observed ratings on a flow scale.

    points are (flow > 0, rating index). Between each pair of neighbouring
    observed ratings, the cut is the flow that misclassifies the fewest
    reports when everything at or below the lower rating should fall under
    it and everything at or above the higher one over it; ties go to the
    point halfway (in log flow) between the two ratings' medians. Cuts are
    then forced to rise with the rating. Returns {"classes": [...], "cuts": [...]}
    with len(cuts) == len(classes) - 1, flows in the input's units."""
    pts = [(math.log(x), k) for x, k in points if x and x > 0 and k is not None]
    classes = sorted({k for _, k in pts})
    if len(classes) < 2:
        return {"classes": classes, "cuts": []}
    xs = sorted({x for x, _ in pts})
    cands = [(a + b) / 2 for a, b in zip(xs, xs[1:])] or xs
    cands = [xs[0] - 0.1] + cands + [xs[-1] + 0.1]
    cuts = []
    for a, b in zip(classes, classes[1:]):
        mid = (statistics.median(x for x, k in pts if k == a) + statistics.median(x for x, k in pts if k == b)) / 2

        def cost(c):
            errs = sum(1 for x, k in pts if (k <= a and x > c) or (k >= b and x <= c))
            return errs, abs(c - mid)
        cuts.append(min(cands, key=cost))
    for i in range(1, len(cuts)):
        cuts[i] = max(cuts[i], cuts[i - 1])
    return {"classes": classes, "cuts": [math.exp(c) for c in cuts]}


def predict_rating(fit: dict, x: Optional[float]) -> Optional[int]:
    if x is None or not fit.get("classes"):
        return None
    return fit["classes"][sum(x > c for c in fit["cuts"])]


def describe(fit: dict, unit: str = "cfs") -> list[str]:
    """Human ranges, e.g. ['Moderate Low: under 40 cfs', 'Moderate: 40-90 cfs', ...]."""
    cl, cu = fit["classes"], fit["cuts"]
    out = []
    for i, k in enumerate(cl):
        lo = cu[i - 1] if i > 0 else None
        hi = cu[i] if i < len(cu) else None
        if lo is None and hi is None:
            rng = "all reports"
        elif lo is None:
            rng = f"under {_r(hi)} {unit}"
        elif hi is None:
            rng = f"over {_r(lo)} {unit}"
        else:
            rng = f"{_r(lo)}–{_r(hi)} {unit}"
        out.append(f"{RATINGS[k]}: {rng}")
    return out


def _r(v: float) -> str:
    return f"{v:.1f}" if v < 10 else f"{v:.0f}"


def leave_one_out(points: list[tuple[float, int]]) -> dict:
    """Score cut points learned from the other reports on each report, next to
    always guessing the most common other rating."""
    exact = within = base = base_within = n = 0
    for i, (x, k) in enumerate(points):
        rest = points[:i] + points[i + 1:]
        fit = fit_cuts(rest)
        pred = predict_rating(fit, x)
        if pred is None:
            continue
        ks = [kk for _, kk in rest]
        mode = max(sorted(set(ks)), key=ks.count)
        n += 1
        exact += pred == k
        within += abs(pred - k) <= 1
        base += mode == k
        base_within += abs(mode - k) <= 1
    if not n:
        return {"n": 0}
    return {"n": n, "exact": round(exact / n, 3), "within_one": round(within / n, 3),
            "usual_rating_exact": round(base / n, 3), "usual_rating_within_one": round(base_within / n, 3)}


def spearman(points: list[tuple[float, int]]) -> Optional[float]:
    if len(points) < 3:
        return None

    def ranks(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
                j += 1
            for t in range(i, j + 1):
                r[order[t]] = (i + j) / 2
            i = j + 1
        return r
    a, b = ranks([x for x, _ in points]), ranks([k for _, k in points])
    ma, mb = statistics.fmean(a), statistics.fmean(b)
    num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    den = math.sqrt(sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b))
    return round(num / den, 3) if den else None


def learn(canyons: list[dict], rows: list[dict], model: Model) -> dict:
    out = {"generated": dt.date.today().isoformat(), "ratings_scale": RATINGS, "canyons": []}
    for c in canyons:
        mine = [r for r in rows if r["canyon"] == c["id"]]
        mp = [(r["model_cfs"], r["rating_index"]) for r in mine if r["model_cfs"] and r["rating_index"] is not None]
        entry = {"id": c["id"], "name": c["name"], "lat": c["lat"], "lon": c["lon"],
                 "area_km2": c["catchment"]["area_km2"], "n_reports": len(mine),
                 "n_rated": sum(r["rating_index"] is not None for r in mine), "n_with_model": len(mp),
                 "dates": [min(r["date"] for r in mine), max(r["date"] for r in mine)] if mine else None}
        fit = fit_cuts(mp)
        entry["model"] = {"classes": [RATINGS[k] for k in fit["classes"]],
                          "cuts_cfs": [round(v, 2) for v in fit["cuts"]], "ranges": describe(fit),
                          "leave_one_out": leave_one_out(mp), "spearman": spearman(mp)}
        a = c.get("_anchor")
        if a:
            gp = [(r["anchor_gauge_cfs"], r["rating_index"]) for r in mine
                  if r["anchor_gauge_cfs"] and r["rating_index"] is not None]
            gf = fit_cuts(gp)
            quotes = [(r["date"], float(v), r["anchor_gauge_cfs"]) for r in mine if r["quoted_cfs"]
                      for v in r["quoted_cfs"].split(";")] if a["quoted_by_reporters"] else []
            entry["gauge"] = {**a, "n": len(gp), "classes": [RATINGS[k] for k in gf["classes"]],
                              "cuts_cfs": [round(v, 1) for v in gf["cuts"]], "ranges": describe(gf),
                              "leave_one_out": leave_one_out(gp), "spearman": spearman(gp),
                              "quotes_vs_daily_mean": [{"date": d, "quoted": q, "daily_mean": g} for d, q, g in quotes]}
            season = sorted(v for d, v in model.daily.get(a["id"], {}).items() if int(d[5:7]) in cal.SUMMER_MONTHS)
            if season:
                entry["gauge"]["season_percentiles"] = {
                    f"p{int(p * 100)}": round(season[int(p * (len(season) - 1))], 1) for p in (0.1, 0.25, 0.5, 0.75, 0.9)}
                for r in mine:
                    q = r["anchor_gauge_cfs"]
                    r["_season_pct"] = sum(v <= q for v in season) / len(season) if q else None
        out["canyons"].append(entry)
    out["across_canyons"] = across_canyons(canyons, rows)
    return out


def across_canyons(canyons: list[dict], rows: list[dict]) -> dict:
    """For a canyon with no reports: rate by where the estimate sits in that
    canyon's own season (percentile), with cuts learned on the other canyons."""
    exact = within = base = base_within = n = 0
    for c in canyons:
        train = [(r["_season_pct"], r["rating_index"]) for r in rows if r["canyon"] != c["id"]
                 and r.get("_season_pct") and r["rating_index"] is not None]
        test = [(r["_season_pct"], r["rating_index"]) for r in rows if r["canyon"] == c["id"]
                and r.get("_season_pct") and r["rating_index"] is not None]
        if not train or not test:
            continue
        fit = fit_cuts(train)
        ks = [k for _, k in train]
        mode = max(sorted(set(ks)), key=ks.count)
        for x, k in test:
            pred = predict_rating(fit, x)
            n += 1
            exact += pred == k
            within += abs(pred - k) <= 1
            base += mode == k
            base_within += abs(mode - k) <= 1
    if not n:
        return {"n": 0}
    return {"n": n, "exact": round(exact / n, 3), "within_one": round(within / n, 3),
            "usual_rating_exact": round(base / n, 3), "usual_rating_within_one": round(base_within / n, 3)}


# ---------------------------------------------------------------- report


def _pct(v):
    return "n/a" if v is None else f"{v * 100:.0f}%"


def _loo_cells(lo: dict) -> str:
    return (f"{_pct(lo.get('exact'))} / {_pct(lo.get('within_one'))} | "
            f"{_pct(lo.get('usual_rating_exact'))} / {_pct(lo.get('usual_rating_within_one'))}"
            if lo.get("n") else "n/a | n/a")


def write_report(learned: dict, rows: list[dict], path: str = REPORT_FILE) -> None:
    L = ["# Flow ratings from RopeWiki trip reports", "",
         f"Generated {learned['generated']} by `python -m flow.tripreports build` from the trip reports in "
         "`flow/validation/reports/`. Full dataset: `flow/validation/trip_reports.csv`. Learned cut points: "
         "`flow/validation/ratings.json`, which the flow report reads.", "",
         "Each report's date is matched to two flows:", "",
         "- **Anchor gauge**: one fixed USGS or Water Survey of Canada gauge per canyon, its daily mean that day. "
         "It is the gauge reporters quote if they quote one (Dingford: Middle Fork Snoqualmie near Tanner), "
         "otherwise the best-ranked nearby gauge with data for most report dates. One fixed gauge keeps years "
         "comparable.",
         "- **Model**: the gauge-transfer estimate of the canyon's own flow (tuned settings from "
         "`flow/calibration/params.json`, gauges within 50 km). It blends whichever donors reported that day, "
         "so it shifts when a donor has a gap.", "",
         "Cut points between a canyon's ratings are learned from those pairs and scored leave-one-out: each "
         "report is rated with cuts learned from that canyon's other reports only. **Usual rating** is the "
         "baseline of always guessing the canyon's most common rating, which is hard to beat when most reports "
         "say Moderate. **Within one step** counts Moderate for Moderate Low as close enough.", "",
         "Cells are exact / within one step.", "",
         "| Canyon | Reports with rating | Anchor gauge | n | Anchor gauge cuts | Usual rating | "
         "Model n | Model cuts | Usual rating |",
         "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for c in learned["canyons"]:
        g = c.get("gauge") or {}
        L.append(f"| {c['name']} | {c['n_rated']} | {g.get('name', 'none')[:40]} | {g.get('n', 0)} | "
                 f"{_loo_cells(g.get('leave_one_out', {}))} | {c['n_with_model']} | "
                 f"{_loo_cells(c['model']['leave_one_out'])} |")
    ac = learned["across_canyons"]
    L += ["", f"**A canyon with no reports**, rated from where its anchor gauge sits in that gauge's own "
              f"Jun–Oct range, with percentile cut points learned on the other canyons: exact "
              f"{_pct(ac.get('exact'))}, within one step {_pct(ac.get('within_one'))}; always guessing the other "
              f"canyons' most common rating: exact {_pct(ac.get('usual_rating_exact'))}, within one step "
              f"{_pct(ac.get('usual_rating_within_one'))} (n={ac.get('n', 0)}).", ""]
    L += ["## Caveats", "",
          "- Few reports per canyon. Exact-rating accuracy is not yet better than guessing the usual rating; "
          "what the cuts add is ranking days correctly and flagging the High and Very High days. Ratings near a "
          "boundary disagree between reporters (Dingford: Moderate at 108 cfs, Moderate Low at 177 cfs).",
          "- The model's absolute cfs for small, steep, high canyons is far too low (Ashton's High day is "
          "under 1 cfs). The cuts absorb that bias, but don't read the model's cfs as a real flow there.",
          "- Water Survey of Canada daily means are only published through 2024–2025, and its real-time feed "
          "keeps ~30 days, so 2026 BC reports have no gauge match yet. The live flow report only discovers "
          "USGS gauges, so BC canyons get no live estimate or rating yet.",
          "- Ratings can vary along a canyon (High Falls: mod-high at R2, moderate elsewhere). Reports give "
          "one rating.", ""]
    for c in learned["canyons"]:
        L += [f"## {c['name']}", "",
              f"{c['area_km2']:.1f} km² catchment; {c['n_reports']} reports "
              f"({c['dates'][0]} to {c['dates'][1]}), {c['n_rated']} with a flow rating.", ""]
        g = c.get("gauge")
        if g:
            how = "quoted by reporters" if g["quoted_by_reporters"] else "picked automatically"
            L += [f"Anchor gauge: {g['name']} ({g['id']}), {how}; {g['n']} rated reports on days it has data "
                  f"(rank correlation {g['spearman']}).", ""]
            L += [f"- {x}" for x in g["ranges"]] + [""]
            sp = g.get("season_percentiles")
            if sp:
                L += [f"Its Jun–Oct daily flow: 10th percentile {sp['p10']}, median {sp['p50']}, "
                      f"90th {sp['p90']} cfs.", ""]
            if g["quotes_vs_daily_mean"]:
                L += ["Gauge readings quoted in reports against the gauge's daily mean that day:", "",
                      "| Date | Quoted | Daily mean |", "| --- | --- | --- |"]
                L += [f"| {q['date']} | {q['quoted']:g} cfs | "
                      f"{'n/a' if q['daily_mean'] is None else '%.0f cfs' % q['daily_mean']} |"
                      for q in g["quotes_vs_daily_mean"]] + [""]
        if c["model"]["ranges"]:
            L += [f"Model-estimated canyon flow ({c['n_with_model']} reports, rank correlation "
                  f"{c['model']['spearman']}):", ""] + [f"- {x}" for x in c["model"]["ranges"]] + [""]
        L += ["| Date | Rating | Anchor gauge cfs | Model cfs | Model's main donor that day | Quoted |",
              "| --- | --- | --- | --- | --- | --- |"]
        for r in sorted((r for r in rows if r["canyon"] == c["id"]), key=lambda r: r["date"], reverse=True):
            L.append(f"| {r['date']} | {r['waterflow'] or '—'} | "
                     f"{'—' if r['anchor_gauge_cfs'] is None else _r(r['anchor_gauge_cfs'])} | "
                     f"{'—' if r['model_cfs'] is None else _r(r['model_cfs'])} | "
                     f"{(r['model_best_donor'] or '—')[:44]} | {r['quoted_cfs'] or ''} |")
        L.append("")
    with open(path, "w") as f:
        f.write("\n".join(L))


def build(log=print) -> dict:
    canyons = load_canyons()
    us_sites, us_daily = cal.load()
    ca_sites, ca_daily = load_wsc()
    model = Model(us_sites + ca_sites, {**us_daily, **ca_daily})
    rows = build_dataset(canyons, model)
    learned = learn(canyons, rows, model)
    write_dataset([{k: v for k, v in r.items() if not k.startswith("_")} for r in rows])
    with open(RATINGS_FILE, "w") as f:
        json.dump(learned, f, indent=1)
    write_report(learned, rows)
    log(f"{len(rows)} reports for {len(canyons)} canyons -> {DATASET_FILE}, {RATINGS_FILE}, {REPORT_FILE}")
    return learned


# ---------------------------------------------------------------- report lookup

_LEARNED: Optional[dict] = None


def learned_ratings() -> dict:
    global _LEARNED
    if _LEARNED is None:
        try:
            with open(RATINGS_FILE) as f:
                _LEARNED = json.load(f)
        except (OSError, ValueError):
            _LEARNED = {"canyons": []}
    return _LEARNED


def rating_for(lat: Optional[float], lon: Optional[float], estimate_cfs: Optional[float],
               donor_flows: Optional[dict[str, float]] = None, max_km: float = 1.5,
               learned: Optional[dict] = None) -> Optional[dict]:
    """The predicted RopeWiki rating for a report at (lat, lon), if trip
    reports for a canyon at that point have been learned. Uses the reference
    gauge when it is among the report's donors (that is what reporters quote),
    otherwise the model estimate."""
    if lat is None or lon is None:
        return None
    c = _nearest(lat, lon, max_km, learned)
    if c is None:
        return None
    g = c.get("gauge")
    gauge_q = (donor_flows or {}).get(g["id"]) if g else None
    if g and gauge_q is not None and len(g["classes"]) >= 2:
        basis, fitd, x = "gauge", g, gauge_q
        text = f"{g['name']} at {gauge_q:.0f} cfs"
    elif estimate_cfs is not None and len(c["model"]["classes"]) >= 2:
        basis, fitd, x = "model", c["model"], estimate_cfs
        text = f"estimated {estimate_cfs:.0f} cfs in the canyon"
    else:
        return None
    k = predict_rating({"classes": [rating_index(r) for r in fitd["classes"]], "cuts": fitd["cuts_cfs"]}, x)
    loo = fitd["leave_one_out"]
    return {"canyon": c["name"], "rating": RATINGS[k], "basis": basis, "from": text, "ranges": fitd["ranges"],
            "n_reports": loo.get("n"), "loo_exact": loo.get("exact"), "loo_within_one": loo.get("within_one"),
            "usual_rating_exact": loo.get("usual_rating_exact")}


def _nearest(lat: float, lon: float, max_km: float, learned: Optional[dict]) -> Optional[dict]:
    L = learned or learned_ratings()
    near = [(haversine_km(lat, lon, c["lat"], c["lon"]), c) for c in L.get("canyons", [])]
    near = [x for x in near if x[0] <= max_km]
    return min(near, key=lambda x: x[0])[1] if near else None


def anchor_gauges(lat: float, lon: float, max_km: float = 1.5, learned: Optional[dict] = None) -> list[str]:
    """USGS gauge the learned ratings for a canyon at this point are read
    from, so the ingest fetches it even when it is outside the search radius."""
    c = _nearest(lat, lon, max_km, learned)
    gid = c and (c.get("gauge") or {}).get("id")
    return [gid] if gid and gid.isdigit() else []


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m flow.tripreports", description=__doc__.split("\n\n")[0])
    ap.add_argument("cmd", choices=["fetch", "build", "parse"])
    ap.add_argument("file", nargs="?", help="for parse: a pasted trip-report file")
    a = ap.parse_args(argv)
    if a.cmd == "fetch":
        fetch_wsc(lambda m: print(m, file=sys.stderr))
        return 0
    if a.cmd == "parse":
        for r in parse(open(a.file).read()):
            print(r["date"], r["waterflow"], quoted_flows(r["comment"]))
        return 0
    build()
    return 0


if __name__ == "__main__":
    sys.exit(main())
