import os

import pytest

from flow import tripreports as tr

SAMPLE = """Date\tQuality\tWaterflow\tWetsuit\tDifficulty\tTime\tTeam\tReported by
24 Aug 2025

Amazing
 Moderate Low
Bar2.png\t Full wetsuit
Bar3.png\t
 Normal
Bar2.png
Time3.png 5 hours
Bar3.png\t4 people
Brand new to Beginner\tHendbc (42 reports)
Comment: Ran at 160 cfs per comparison gauge, felt lower moderate, maybe mod low? Some of the jumps were more shallow than when I first ran it at 220 cfs a month prior.


11 Aug 2025

Amazing

 Full wetsuit
Bar3.png\t
 Normal
Bar2.png

15 people
Brand new to Expert\tDakSpina (6 reports)
Comment: First time in any canyon.
Red.jpeg
25 Jul 2022

Great
 Very High
Bar4.png\t Full wetsuit
Bar3.png\t
 Advanced
Bar4.png
Time2.png 4 hours
Bar2.png\t5 people
Coops (172 reports),Kirbside (112 reports)
Comment: Middle fork snoqualmie gage at 574 cfs. Middle Fork gauge was at 233 last week.
"""


def test_parse_fields():
    reps = tr.parse(SAMPLE)
    assert [r["date"] for r in reps] == ["2025-08-24", "2025-08-11", "2022-07-25"]
    a, b, c = reps
    assert (a["quality"], a["waterflow"], a["wetsuit"], a["difficulty"], a["hours"], a["people"]) == \
        ("Amazing", "Moderate Low", "Full wetsuit", "Normal", 5.0, 4)
    assert a["skill"] == "Brand new to Beginner" and a["reporters"] == "Hendbc (42 reports)"
    assert b["waterflow"] is None and b["people"] == 15 and b["comment"] == "First time in any canyon."
    # "Advanced" after the waterflow is the difficulty; no skill column before the reporters
    assert c["waterflow"] == "Very High" and c["difficulty"] == "Advanced" and c["skill"] is None


def test_quoted_flows_skip_other_days():
    reps = tr.parse(SAMPLE)
    assert [v for v, _ in tr.quoted_flows(reps[0]["comment"])] == [160]
    assert [v for v, _ in tr.quoted_flows(reps[2]["comment"])] == [574]
    assert [v for v, _ in tr.quoted_flows("Gauge at 180cfs. Used 6mm suits.")] == [180]
    assert [v for v, _ in tr.quoted_flows("Middle Fork gauge was at 233. Fun.")] == [233]


def test_fit_cuts_separates_and_rises():
    ML, M, MH = (tr.rating_index(x) for x in ("Moderate Low", "Moderate", "Moderate High"))
    pts = [(100, ML), (120, ML), (140, ML), (180, M), (200, M), (210, M), (260, MH), (300, MH)]
    fit = tr.fit_cuts(pts)
    assert fit["classes"] == [ML, M, MH]
    assert 140 < fit["cuts"][0] < 180 and 210 < fit["cuts"][1] < 260
    assert tr.predict_rating(fit, 150) == ML and tr.predict_rating(fit, 205) == M and tr.predict_rating(fit, 900) == MH
    # an out-of-order report can't make the cuts fall
    fit2 = tr.fit_cuts(pts + [(90, MH)])
    assert fit2["cuts"] == sorted(fit2["cuts"])
    loo = tr.leave_one_out(pts)
    assert loo["n"] == 8 and loo["exact"] >= 0.75 and loo["within_one"] == 1.0
    assert tr.describe(fit)[0].startswith("Moderate Low: under")


LEARNED = {"canyons": [{
    "id": "x", "name": "Test Creek", "lat": 47.5, "lon": -121.5, "area_km2": 20,
    "model": {"classes": ["Moderate Low", "Moderate"], "cuts_cfs": [10.0], "ranges": ["..."],
              "leave_one_out": {"n": 5, "exact": 0.6, "within_one": 1.0, "usual_rating_exact": 0.4}},
    "gauge": {"id": "12141300", "name": "MF Snoqualmie", "classes": ["Moderate Low", "Moderate", "High"],
              "cuts_cfs": [150.0, 300.0], "ranges": ["..."],
              "leave_one_out": {"n": 9, "exact": 0.5, "within_one": 0.9, "usual_rating_exact": 0.4}}}]}


def test_rating_for_prefers_quoted_gauge_then_model():
    r = tr.rating_for(47.501, -121.5, 5.0, {"12141300": 400.0}, learned=LEARNED)
    assert r["rating"] == "High" and r["basis"] == "gauge" and r["n_reports"] == 9
    r = tr.rating_for(47.501, -121.5, 12.0, {}, learned=LEARNED)
    assert r["rating"] == "Moderate" and r["basis"] == "model"
    assert tr.rating_for(47.6, -121.5, 12.0, {}, learned=LEARNED) is None  # 11 km away: another canyon
    assert tr.anchor_gauges(47.5, -121.5, learned=LEARNED) == ["12141300"]


def test_real_reports_parse_and_quotes_match_gauge():
    """The pasted Dingford reports: every rated trip parses, and the gauge
    readings reporters quote agree with the USGS daily mean that day."""
    canyons = {c["id"]: c for c in tr.load_canyons()}
    reps = tr.parse(open(os.path.join(tr.HERE, canyons["dingford"]["reports"])).read())
    assert len(reps) == 27 and sum(r["waterflow"] is not None for r in reps) == 26
    quotes = {r["date"]: [v for v, _ in tr.quoted_flows(r["comment"])] for r in reps if tr.quoted_flows(r["comment"])}
    assert quotes == {"2026-07-24": [195], "2025-08-24": [160], "2022-09-16": [120], "2022-07-25": [574],
                      "2021-09-26": [233], "2021-08-20": [180]}
    import json
    learned = json.load(open(tr.RATINGS_FILE))
    g = next(c for c in learned["canyons"] if c["id"] == "dingford")["gauge"]
    for q in g["quotes_vs_daily_mean"]:
        assert q["daily_mean"] == pytest.approx(q["quoted"], rel=0.06)
