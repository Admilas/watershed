import asyncio
import datetime as dt
import json

import pytest

from flow import ingest, report
from flow.store import Event, Obs, Site, Store
from test_ingest import FakeHttp, full_routes

NOW = dt.datetime(2026, 12, 8, 20, 0, tzinfo=dt.timezone.utc)
CID = "pt:47.5175,-121.4553"


def iso(h):
    return (NOW + dt.timedelta(hours=h)).isoformat()


def gauge(store, usgs_id, area_km2, dist, flows, ropewiki=False):
    store.upsert_sites([Site(f"usgs:{usgs_id}", "usgs_gauge", f"Gauge {usgs_id}", 47.5, -121.5, meta={
        "usgs_id": usgs_id, "drain_area_km2": area_km2, "distance_km": dist,
        "candidate_for": [CID], "linked_by_ropewiki": ropewiki})])
    store.add_observations([Obs("usgs", f"usgs:{usgs_id}", "discharge", iso(h), q, "ft3/s") for h, q in flows])


@pytest.fixture
def store(tmp_path):
    s = Store(str(tmp_path / "r.db"))
    s.upsert_sites([Site(CID, "canyon", "Dingford Creek", 47.5175, -121.4553, meta={
        "catchment": {"area_km2": 40.0, "elev_min_m": 400, "elev_mean_m": 1100, "elev_max_m": 1800,
                      "elev_bands_m": [500, 700, 900, 1000, 1100, 1150, 1250, 1400, 1550, 1750]},
        "ropewiki_title": "Dingford Creek", "ropewiki_url": "https://ropewiki.com/Dingford_Creek"})])
    yield s
    s.close()


def test_scaling_formula():
    assert report.scale(1000, 0.1, 1.0) == pytest.approx(100)
    assert report.scale(1000, 0.1, 0.85) == pytest.approx(1000 * 0.1 ** 0.85)


def test_flow_estimate_blends_donors_and_reads_trend(store):
    gauge(store, "11111111", 400.0, 8, [(-6, 800), (-1, 1000)], ropewiki=True)   # ratio 0.1, rising
    gauge(store, "22222222", 4000.0, 30, [(-6, 9000), (-1, 9000)])              # ratio 0.01
    rep = report.build(store, CID, exponent=1.0, now=NOW)["flow"]
    assert [d["usgs_id"] for d in rep["donors"]] == ["11111111", "22222222"]
    assert rep["donors"][0]["scaled_cfs"] == pytest.approx(100.0)
    assert rep["donors"][1]["scaled_cfs"] == pytest.approx(90.0)
    assert 90 <= rep["estimate_cfs"] <= 100
    assert rep["range_cfs"] == [90.0, 100.0]
    assert rep["trend"] == "rising"
    # gauge drains 10x the canyon: the backtest says that is often off by >2x
    assert rep["confidence"] == "very low" and rep["typical_error_pct"] > 100


def test_stale_gauge_ignored_and_other_canyons_gauges_ignored(store):
    gauge(store, "33333333", 100.0, 5, [(-100, 500)])  # 100 h old
    store.upsert_sites([Site("usgs:44444444", "usgs_gauge", "Elsewhere", 0, 0, meta={
        "usgs_id": "44444444", "drain_area_km2": 50, "candidate_for": ["other"]})])
    store.add_observations([Obs("usgs", "usgs:44444444", "discharge", iso(-1), 50, "ft3/s")])
    rep = report.build(store, CID, now=NOW)["flow"]
    assert rep["estimate_cfs"] is None and rep["notes"]


def test_forecast_scaled_daily_max(store):
    gauge(store, "11111111", 400.0, 8, [(-1, 1000)])
    store.add_observations([
        Obs("nwps", "usgs:11111111", "discharge", iso(5), 1500, "ft3/s", True, iso(-3)),
        Obs("nwps", "usgs:11111111", "discharge", iso(8), 2000, "ft3/s", True, iso(-3)),
        Obs("nwps", "usgs:11111111", "discharge", iso(8), 2500, "ft3/s", True, iso(-1)),  # newer issue wins
    ])
    fc = report.build(store, CID, exponent=1.0, now=NOW)["flow"]["forecast"]
    assert fc == [{"date": "2026-12-09", "gauge_cfs": 2500.0, "scaled_cfs": 250.0,
                   "source": "NWS river forecast", "gauge": "11111111"}]


def test_conditions_flags_rain_on_snow_and_alert(store):
    mean = f"{CID}:mean"
    obs = [Obs("openmeteo", mean, "precipitation", iso(h), 1.0, "mm") for h in range(-72, 0)]
    obs += [Obs("openmeteo", mean, "precipitation", iso(h), 1.0, "mm", True, iso(0)) for h in range(1, 61)]
    obs += [Obs("openmeteo", mean, "freezing_level_height", iso(h), 2200, "m", True, iso(0)) for h in range(1, 72, 6)]
    obs += [Obs("openmeteo", mean, "snow_depth", iso(-1), 0.6, "m")]
    store.add_observations(obs)
    store.add_events([Event("nws", CID, "alert", "a1", iso(2), {"event": "Flood Watch", "expires": iso(30)}),
                      Event("nws", CID, "alert", "old", iso(-50), {"event": "Wind Advisory", "expires": iso(-20)})])
    store.upsert_sites([Site("snotel:672:WA:SNTL", "snotel", "OLALLIE MEADOWS", 47.37, -121.44, 1220,
                             meta={"near": {CID: 16.4}})])
    store.add_observations([Obs("snotel", "snotel:672:WA:SNTL", "swe", iso(-24 * 8 - 20), 12.0, "in"),
                            Obs("snotel", "snotel:672:WA:SNTL", "swe", iso(-20), 9.0, "in")])
    cond = report.build(store, CID, now=NOW)["conditions"]
    w = cond["weather"]
    assert w["past_72h_precip_mm"] == 72.0 and w["next_72h_precip_mm"] == 60.0
    texts = " | ".join(f["text"] for f in cond["flags"])
    assert "Flood Watch" in texts and "Wind Advisory" not in texts
    assert "Heavy rain" in texts and "Rain on snow" in texts
    assert cond["flags"][0]["level"] == "danger"
    assert cond["snowpack"][0]["swe_change_7d_in"] == -3.0


def test_markdown_renders(store):
    gauge(store, "11111111", 400.0, 8, [(-1, 1000)])
    md = report.to_markdown(report.build(store, CID, now=NOW))
    assert "## Flow report" in md and "## Condition report" in md and "Gauge 11111111" in md


def test_report_for_point_end_to_end(tmp_path, monkeypatch):
    http = FakeHttp(full_routes())
    monkeypatch.setattr(ingest, "Http", lambda raw_dir=None: http)

    class FakeCatchment:
        from shapely.geometry import box
        polygon = box(-121.50, 47.48, -121.44, 47.53)

        def stats(self):
            return {"area_km2": 40.0, "elev_min_m": 400.0, "elev_mean_m": 1100.0, "elev_max_m": 1800.0,
                    "lat": 47.5175, "lon": -121.4553}

    rep = ingest.report_for_point(47.5175, -121.4553, name="Dingford Creek", catchment_result=FakeCatchment(),
                                  db=str(tmp_path / "f.db"), raw_dir=None, snow_cover=False)
    assert all(v["ok"] for v in rep["sources"].values()), rep["sources"]
    f = rep["flow"]
    assert f["donors"][0]["usgs_id"] == "12141300"
    # 830 cfs at a 398.9 km2 gauge scaled to 40 km2
    assert f["estimate_cfs"] == pytest.approx(830 * (40 / 398.86) ** report.DEFAULT_EXPONENT, rel=0.01)
    # Dingford has learned trip-report ratings on this gauge; 830 cfs is past the Very High cut
    assert f["rating"]["basis"] == "gauge" and f["rating"]["rating"] == "Very High"
    assert "Likely RopeWiki rating: Very High" in report.to_markdown(rep)
    assert rep["conditions"]["ropewiki"]["title"] == "Dingford Creek"
    assert any("Flood Watch" in fl["text"] for fl in rep["conditions"]["flags"])
    assert rep["canyon"]["lat"] == 47.5175  # user's point kept


def test_add_snow_cover_into_condition_report(monkeypatch):
    import snowcover
    sc = snowcover.SnowCover(date="2026-07-20", snow_fraction=0.2, clear_fraction=1.0, snow_area_km2=0.4,
                             area_km2=2.0, observed_from="2026-07-18", observed_to="2026-07-18",
                             scenes=[], bands=[], snowline_m=1600.0)
    monkeypatch.setattr(snowcover, "snow_cover", lambda poly, **kw: sc)
    rep = {"conditions": {"flags": []}, "sources": {}}
    ingest.add_snow_cover(rep, None, "/tmp", "pt:1,2")
    assert rep["conditions"]["snow_cover"]["snow_fraction"] == 0.2 and rep["sources"]["sentinel2"]["ok"]
    assert "above about 1600 m" in rep["conditions"]["flags"][0]["text"]

    def boom(poly, **kw):
        raise RuntimeError("planetary computer down")
    monkeypatch.setattr(snowcover, "snow_cover", boom)
    rep = {"conditions": {"flags": []}, "sources": {}}
    ingest.add_snow_cover(rep, None, "/tmp", "pt:1,2")
    assert not rep["sources"]["sentinel2"]["ok"] and "snow_cover" not in rep["conditions"]


def test_ropewiki_nearest_page_used_when_name_is_not_a_page():
    from flow.sources import ropewiki
    routes = full_routes()
    routes = {"Has+coordinates%3A%3A": {"query": {"results": {
        "Far Canyon": {"printouts": {"Has coordinates": [{"lat": 47.52, "lon": -121.46}]}},
        "Dingford Creek": {"printouts": {"Has coordinates": [{"lat": 47.5176, "lon": -121.4552}]}}}}},
        "%5B%5BMy+spot%5D%5D": {"query": {"results": {}}}, **routes}
    site, _ = ropewiki.fetch_near(FakeHttp(routes), "x", 47.5175, -121.4553, "My spot")
    assert site.meta["ropewiki_title"] == "Dingford Creek"


def test_regulated_gauges_are_not_donors(store):
    gauge(store, "12116500", 40.0, 2, [(-1, 50)])          # known regulated id
    store.upsert_sites([Site("usgs:55555555", "usgs_gauge", "X RIVER AT POWERPLANT", 47.5, -121.5, meta={
        "usgs_id": "55555555", "drain_area_km2": 40.0, "distance_km": 2, "candidate_for": [CID]})])
    store.add_observations([Obs("usgs", "usgs:55555555", "discharge", iso(-1), 10, "ft3/s")])
    gauge(store, "66666666", 80.0, 10, [(-1, 400)])
    rep = report.build(store, CID, exponent=1.0, now=NOW)["flow"]
    assert [d["usgs_id"] for d in rep["donors"]] == ["66666666"]
    assert any("dams or diversions" in n for n in rep["notes"])


def test_distance_is_per_canyon(store):
    store.upsert_sites([Site("usgs:77777777", "usgs_gauge", "Shared", 47.5, -121.5, meta={
        "usgs_id": "77777777", "drain_area_km2": 40.0, "distance_km": 30,
        "near": {CID: 2.0, "other": 30}, "candidate_for": [CID, "other"],
        "ropewiki_linked_for": ["other"], "linked_by_ropewiki": True})])
    store.add_observations([Obs("usgs", "usgs:77777777", "discharge", iso(-1), 100, "ft3/s")])
    d = report.build(store, CID, now=NOW)["flow"]["donors"][0]
    assert d["distance_km"] == 2.0 and not d["linked_by_ropewiki"]


def test_rain_driven_forecast_rises_with_forecast_rain(store, monkeypatch):
    monkeypatch.setattr(report, "RAIN_MODEL", {"coef": [0.0, 0.25, 0.05, 0.0, -0.3, 0.0]})
    gauge(store, "11111111", 400.0, 8, [(-6, 1000), (-1, 1000)])
    obs = []
    for h in range(-72, 24 * 7):
        t = NOW + dt.timedelta(hours=h)
        day = (t - dt.timedelta(hours=8)).date()  # Pacific day
        rain = 3.0 if day == (NOW - dt.timedelta(hours=8)).date() + dt.timedelta(days=2) else 0.0
        for var, v in (("precipitation", rain), ("temperature_2m", 6.0)):
            obs.append(Obs("openmeteo", f"{CID}:mean", var, t.isoformat(), v, "", is_forecast=h > 0,
                           issued_at=NOW.isoformat() if h > 0 else ""))
    store.add_observations(obs)
    rf = report.build(store, CID, exponent=1.0, now=NOW)["flow"]["rain_forecast"]
    assert len(rf) >= 5
    by_rain = [p for p in rf if p["precip_mm"] > 50]
    assert len(by_rain) == 1 and by_rain[0]["water_in_mm"] == pytest.approx(72.0)
    i = rf.index(by_rain[0])
    assert rf[i]["cfs"] > rf[i - 1]["cfs"] and rf[i + 1]["cfs"] < rf[i]["cfs"]
    assert "Rain-driven forecast" in report.to_markdown(report.build(store, CID, now=NOW))
