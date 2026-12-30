"""snowcover.py and flow/snow_validation.py, offline (scenes and DEM faked)."""
import datetime as dt
import json

import numpy as np
import pytest
from shapely.geometry import box

import snowcover as S
from flow import report
from flow import snow_validation as V


def px(green, swir, scl):
    return S.classify(np.array([green], np.float32), np.array([swir], np.float32), np.array([scl], np.uint8))[0]


def test_classify_basic_cases():
    assert px(0.70, 0.10, 11) == S.CLEAR_SNOW          # clean snow
    assert px(0.07, 0.25, 4) == S.CLEAR_BARE           # forest
    assert px(0.08, 0.02, 2) == S.CLEAR_SNOW           # snow in terrain shadow (relaxed green test)
    assert px(0.04, 0.01, 6) == S.CLEAR_BARE           # water has high NDSI but isn't snow
    assert px(0.50, 0.10, 0) == S.NODATA
    assert px(1.50, 0.83, 11) == S.CLEAR_BARE          # SCL "snow" that is really bright cloud (NDSI 0.29)


def test_ice_cloud_is_not_snow_but_snow_flagged_as_cirrus_is():
    # ice cloud seen over Ashton: NDSI ~0.56, SWIR 0.24, flagged medium-probability cloud
    assert px(0.85, 0.24, 8) == S.CLOUD
    assert px(0.80, 0.30, 9) == S.CLOUD
    # clean snow that Sen2Cor called cirrus, in an otherwise clear scene
    green = np.array([0.7, 0.07, 0.07, 0.07], np.float32)
    swir = np.array([0.08, 0.25, 0.25, 0.25], np.float32)
    scl = np.array([10, 4, 4, 4], np.uint8)
    assert S.classify(green, swir, scl)[0] == S.CLEAR_SNOW
    # ...but not when most of the scene is cloud-flagged
    scl = np.array([10, 8, 8, 8], np.uint8)
    assert S.classify(green, swir, scl)[0] == S.CLOUD


def test_murky_water_is_not_snow():
    # glacial-silt water in Howe Sound (Britannia): passes NDSI and green, dark in NIR
    one = lambda *v: np.array([v], np.float32)
    scl = np.array([[7]], np.uint8)
    assert S.classify(one(0.23), one(0.045), scl, one(0.048))[0, 0] == S.CLEAR_BARE
    assert S.classify(one(0.70), one(0.10), scl, one(0.60))[0, 0] == S.CLEAR_SNOW


def _scene(n=60):
    """A clear bare scene with a cloud in the middle columns and a row of
    snow-like pixels across it."""
    green = np.full((n, n), 0.07, np.float32)
    swir = np.full((n, n), 0.25, np.float32)
    nir = np.full((n, n), 0.30, np.float32)
    scl = np.full((n, n), 4, np.uint8)
    scl[:, 28:32] = 9
    return green, swir, nir, scl


def test_cloud_edges_are_cloud_not_snow():
    green, swir, nir, scl = _scene()
    # unflagged thin cloud next to the cloud: dirty-snow look (NDSI ~0.45)
    green[10, 33:36], swir[10, 33:36] = 0.18, 0.068
    # same look far from the cloud counts as snow
    green[10, 55:58], swir[10, 55:58] = 0.18, 0.068
    # clean snow (NDSI ~0.75) near the cloud but outside the buffer still counts
    green[20, 40:43], swir[20, 40:43] = 0.70, 0.10
    c = S.classify(green, swir, scl, nir)
    assert (c[10, 33:36] == S.CLOUD).all()             # inside the edge buffer
    assert (c[10, 55:58] == S.CLEAR_SNOW).all()
    assert (c[20, 40:43] == S.CLEAR_SNOW).all()
    assert c[30, 31 + S.CLOUD_BUFFER_PX] == S.CLOUD
    assert c[30, 32 + S.CLOUD_BUFFER_PX] == S.CLEAR_BARE   # bare ground near cloud stays seen
    # doubtful snow a bit further out is called cloud (unseen), not bare
    green[40, 40], swir[40, 40] = 0.18, 0.068
    assert S.classify(green, swir, scl, nir)[40, 40] == S.CLOUD


def test_grow():
    m = np.zeros((5, 5), bool)
    m[2, 2] = True
    assert S._grow(m, 1).sum() == 5
    assert S._grow(m, 2).sum() == 13
    assert S._grow(np.array([False, True, False]), 1).tolist() == [True, True, True]


def test_reflectance_offset_by_processing_baseline():
    dn = np.array([3000], np.uint16)
    assert S.reflectance(dn, "03.01")[0] == pytest.approx(0.30)
    assert S.reflectance(dn, "05.10")[0] == pytest.approx(0.20)
    assert S.reflectance(dn, None)[0] == pytest.approx(0.30)


def test_merge_tiles_prefers_clear():
    a = np.array([S.NODATA, S.CLOUD, S.CLEAR_BARE], np.uint8)
    b = np.array([S.CLEAR_SNOW, S.CLEAR_SNOW, S.CLEAR_SNOW], np.uint8)
    assert S.merge_tiles([a, b]).tolist() == [S.CLEAR_SNOW, S.CLEAR_SNOW, S.CLEAR_BARE]


def test_bands_and_snowline():
    dem = np.array([[500, 900, 1300, 1700]], np.float32)
    state = np.array([[S.CLEAR_BARE, S.CLEAR_BARE, S.CLEAR_SNOW, S.CLEAR_SNOW]], np.uint8)
    inside = np.ones_like(state, bool)
    bands = S.band_stats(state, inside, dem, 400, 0.0004)
    assert [b["lo_m"] for b in bands] == [400, 800, 1200, 1600]
    assert [b["snow_fraction"] for b in bands] == [0, 0, 1, 1]
    assert S.snowline(bands) == 1200
    assert S.snowline([dict(b, snow_fraction=0.0) for b in bands]) is None
    assert S.snowline([dict(b, snow_fraction=1.0) for b in bands]) == 400


def test_search_keeps_newest_processing(monkeypatch):
    def item(i, t, tile="10UEU"):
        return {"id": i, "properties": {"datetime": t, "s2:mgrs_tile": tile}, "assets": {}}
    page = {"features": [item("S2B_X_20230726_R013_T10UEU_20241010", "2023-07-26T18:59:19Z"),
                         item("S2B_X_20230726_R013_T10UEU_20230727", "2023-07-26T18:59:19Z"),
                         item("S2B_X_20230726_R013_T10UFU_20230727", "2023-07-26T18:59:19Z", "10UFU"),
                         item("S2A_X_20230721_R013_T10UEU_20230722", "2023-07-21T18:59:21Z")], "links": []}
    monkeypatch.setattr(S, "_request", lambda *a, **k: json.dumps(page).encode())
    got = S.search_scenes(box(-121.7, 48.2, -121.6, 48.3), dt.date(2023, 7, 1), dt.date(2023, 7, 27))
    assert [g["id"] for g in got] == ["S2B_X_20230726_R013_T10UEU_20241010",
                                      "S2B_X_20230726_R013_T10UFU_20230727",
                                      "S2A_X_20230721_R013_T10UEU_20230722"]


@pytest.fixture
def fake_scenes(monkeypatch):
    """Three passes over a small box: newest half cloudy, then two clear."""
    poly = box(-121.70, 48.22, -121.68, 48.24)
    grid, poly_utm = S.make_grid(poly)
    h, w = grid.height, grid.width
    newest = np.full((h, w), S.CLEAR_SNOW, np.uint8)
    newest[:, : w // 2] = S.CLOUD
    middle = np.full((h, w), S.CLEAR_BARE, np.uint8)
    oldest = np.full((h, w), S.CLEAR_SNOW, np.uint8)
    maps = {"new": newest, "mid": middle, "old": oldest}
    items = [{"id": k, "properties": {"datetime": d, "eo:cloud_cover": 10}, "assets": {}}
             for k, d in (("new", "2023-07-26T19:00:00Z"), ("mid", "2023-07-21T19:00:00Z"),
                          ("old", "2023-07-16T19:00:00Z"))]
    monkeypatch.setattr(S, "search_scenes", lambda p, a, b: [i for i in items
                                                              if a <= S.scene_date(i) <= b])
    monkeypatch.setattr(S, "read_scene", lambda item, g: maps[item["id"]].copy())
    dem = np.tile(np.linspace(400, 1900, h, dtype=np.float32)[::-1, None], (1, w))
    monkeypatch.setattr(S, "fetch_dem", lambda g, c=None: dem)
    return poly


def test_composite_fills_cloud_from_older_pass(fake_scenes, tmp_path):
    res = S.snow_cover(fake_scenes, "2023-07-27", cache_dir=None, image_path=str(tmp_path / "s.png"))
    assert res.clear_fraction == pytest.approx(1.0)
    # right half snow from the 26th, left half bare from the 21st
    assert 0.4 < res.snow_fraction < 0.6
    assert res.observed_from == "2023-07-21" and res.observed_to == "2023-07-26"
    assert [s["date"] for s in res.scenes] == ["2023-07-26", "2023-07-21"]  # stopped once filled
    assert res.bands and (tmp_path / "s.png").exists()
    assert "Snow covers" in res.summary()


def test_series_is_one_entry_per_clear_pass(fake_scenes):
    series = S.snow_series(fake_scenes, "2023-07-01", "2023-07-31", cache_dir=None, workers=2)
    assert [s.date for s in series] == ["2023-07-16", "2023-07-21"]  # the half-cloudy pass is dropped
    assert [s.snow_fraction for s in series] == [1.0, 0.0]


def test_scene_cache_round_trip(fake_scenes, tmp_path):
    S.snow_cover(fake_scenes, "2023-07-27", cache_dir=str(tmp_path))
    cached = list(tmp_path.rglob("*.npy"))
    assert len(cached) >= 2 and all(p.parent.name.startswith(f"v{S.CLASSIFIER_VERSION}_") for p in cached)


def test_snow_cover_flag():
    sc = {"date": "2024-07-20", "snow_fraction": 0.12, "clear_fraction": 0.9, "snowline_m": 1500,
          "observed_to": "2024-07-18"}
    assert "still covers 12%" in report.snow_cover_flag(sc)["text"]
    assert "snow-free" in report.snow_cover_flag(dict(sc, snow_fraction=0.01))["text"]
    assert report.snow_cover_flag(dict(sc, clear_fraction=0.2)) is None
    assert report.snow_cover_flag(dict(sc, date="2024-01-10")) is None


def test_markdown_shows_snow_cover():
    rep = {"canyon": {"name": "x", "lat": 1, "lon": 2}, "flow": {"estimate_cfs": None, "notes": []},
           "disclaimer": "d", "generated_at": "2024-07-20T00:00:00Z"}
    sc = {"date": "2024-07-20", "snow_fraction": 0.12, "clear_fraction": 1.0, "snowline_m": 1500.0,
          "observed_from": "2024-07-18", "observed_to": "2024-07-18", "source": "Sentinel-2",
          "bands": [{"lo_m": 1500.0, "hi_m": 1750.0, "area_km2": 0.3, "snow_fraction": 0.6, "clear_fraction": 1.0}]}
    cond = {"flags": [], "weather": {k: None for k in ("past_24h_precip_mm", "past_72h_precip_mm",
            "next_24h_precip_mm", "next_72h_precip_mm", "next_7d_precip_mm")},
            "snowpack": [], "ropewiki": None, "snow_cover": sc}
    rep["conditions"] = cond
    md = report.to_markdown(rep)
    assert "Satellite snow cover" in md and "1500–1750 m" in md


def test_validation_helpers():
    series = [{"date": "2024-07-20", "snow_fraction": 0.10, "snowline_m": 1500},
              {"date": "2024-07-30", "snow_fraction": 0.06, "snowline_m": None},
              {"date": "2024-08-29", "snow_fraction": 0.04, "snowline_m": None},
              {"date": "2024-09-10", "snow_fraction": 0.03, "snowline_m": None},
              {"date": "2024-09-20", "snow_fraction": 0.02, "snowline_m": None}]
    assert V.interpolate(series, "2024-07-25")["snow_fraction"] == pytest.approx(0.08)
    assert V.interpolate(series, "2024-08-10") is None   # passes 30 days apart
    assert V.melt_out_date(series, 2024) == "2024-08-29"
    assert V.spearman([0, 1, 2, 3], [1, 2, 3, 4]) == pytest.approx(1.0)


def test_winter_note():
    assert S.season_note("2026-12-11") == S.WINTER_NOTE
    assert S.season_note("2026-07-11") is None


def test_load_reports_groups_by_canyon(tmp_path):
    p = tmp_path / "trip_reports.csv"
    p.write_text("canyon,canyon_name,lat,lon,date,waterflow,rating_index\n"
                 "ashton,Ashton,48.2,-121.6,2024-08-02,High,6\n"
                 "ashton,Ashton,48.2,-121.6,2024-09-19,Low,2\n"
                 "ashton,Ashton,48.2,-121.6,2024-09-20,,\n")
    c = V.load_reports(str(p))
    assert list(c) == ["ashton"] and [r["rating"] for r in c["ashton"]["reports"]] == [6, 2]


def test_square_around_is_five_square_miles():
    import math
    sq = S.square_around(47.5, -121.5, 5.0)
    minx, miny, maxx, maxy = sq.bounds
    w_km = (maxx - minx) * 111.32 * math.cos(math.radians(47.5))
    h_km = (maxy - miny) * 111.32
    assert w_km * h_km == pytest.approx(5.0 * 2.589988, rel=0.01)
    assert sq.centroid.x == pytest.approx(-121.5) and sq.centroid.y == pytest.approx(47.5)


def test_groups_closest_to_target_first():
    import datetime as dt
    items = [{"properties": {"datetime": f"2025-07-{d:02d}T19:00:00Z"}, "id": str(d)} for d in (1, 3, 6, 9)]
    order = [d.day for d, _ in S._group_by_date(items, dt.date(2025, 7, 5))]
    assert order == [6, 3, 1, 9]
    assert [d.day for d, _ in S._group_by_date(items)] == [9, 6, 3, 1]
