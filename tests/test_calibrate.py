import math
import random

import pytest

from flow import calibrate as cal
from flow import report


def site(sid, area_km2, lat, lon, huc="17110010", elev=300.0):
    return {"usgs_id": sid, "name": f"Creek {sid}", "lat": lat, "lon": lon, "area_km2": area_km2,
            "area_sqmi": area_km2 / cal.SQMI_TO_KM2, "huc8": huc, "elev_m": elev}


def synthetic(exponent=1.0, days=400, seed=1):
    """Every gauge sees the same storm signal, scaled by area ** exponent."""
    rnd = random.Random(seed)
    signal = [math.exp(rnd.gauss(0, 1)) for _ in range(days)]
    dates = [f"2020-{1 + i // 28 % 12:02d}-{1 + i % 28:02d}-{i}" for i in range(days)]
    sites = [site("A", 20, 47.50, -121.60), site("B", 80, 47.55, -121.55), site("C", 300, 47.60, -121.50),
             site("D", 10, 47.45, -121.65)]
    daily = {s["usgs_id"]: {d: 5 * sig * s["area_km2"] ** exponent for d, sig in zip(dates, signal)} for s in sites}
    return sites, daily


def test_perfect_data_scores_zero_error_at_true_exponent():
    sites, daily = synthetic(exponent=1.0)
    scores = cal.backtest(cal.Params(exponent=1.0), sites, daily, only=sites)
    assert len(scores) == 4
    assert all(s.median_abs_log < 1e-9 and s.band_hit > 0.99 for s in scores)
    worse = cal.backtest(cal.Params(exponent=0.7), sites, daily, only=sites)
    assert cal.objective(worse) > 0.1


def test_tune_recovers_exponent():
    sites, daily = synthetic(exponent=0.8)
    grid = {"exponent": [0.6, 0.7, 0.8, 0.9, 1.0], "dist_scale_km": [40]}
    p, trials = cal.tune(sites, daily, grid=grid, log=lambda *_: None, only=sites)
    assert p.exponent == 0.8 and trials[0][0] < 1e-9


def test_target_never_donates_to_itself_or_its_near_twin():
    a = site("A", 20, 47.5, -121.6)
    twin = site("T", 22, 47.505, -121.6)        # same creek, 0.5 km down: dropped
    far = site("F", 22, 47.9, -121.6)
    ranked = cal.rank_donors(cal.Params(), a, [a, twin, far])
    assert [d["usgs_id"] for _, d in ranked] == ["F"]


def test_low_flows_floored():
    """A creek at 0.01 cfs predicted at 0.5 cfs is a hit, not a 50x miss."""
    sites, daily = synthetic(exponent=1.0)
    for sid in daily:
        for d in daily[sid]:
            daily[sid][d] *= 0.001 if sid == "D" else 0.002  # D: ~0.0x cfs, predicted 2x that
    s = cal.score_target(cal.Params(exponent=1.0), sites[3], sites, daily, min_days=10)
    assert s.median_abs_log == pytest.approx(0.0)


def test_shipped_params_are_used_by_report():
    assert report.CALIBRATION.get("params"), "flow/calibration/params.json missing"
    assert report.DEFAULT_EXPONENT == report.CALIBRATION["params"]["exponent"]
    assert report.DIST_SCALE_KM == report.CALIBRATION["params"]["dist_scale_km"]


def test_expected_error_grows_with_mismatch_and_distance():
    m = {"intercept": -0.2, "per_decade_area_mismatch": 1.3, "per_10km": 0.4}
    near_same = report.expected_error(1.0, 2, m)
    assert near_same == pytest.approx(0.1)  # floor
    assert report.expected_error(0.1, 2, m) > report.expected_error(0.5, 2, m) > near_same
    assert report.expected_error(0.5, 30, m) > report.expected_error(0.5, 5, m)
    assert report.confidence_label(0.1) == "high" and report.confidence_label(0.4) == "medium"
    assert report.confidence_label(0.8) == "low" and report.confidence_label(3) == "very low"


# ---------------------------------------------------------------- rain

from flow import rainmodel


def test_water_input_stores_snow_and_melts_it():
    wx = {"d1": {"precip_mm": 20, "tmean_c": -3}, "d2": {"precip_mm": 0, "tmean_c": -1},
          "d3": {"precip_mm": 5, "tmean_c": 4}}
    w = rainmodel.water_input(["d1", "d2", "d3"], wx)
    assert w["d1"] == (0, 0) and w["d2"] == (0, 0)
    assert w["d3"] == pytest.approx((5, min(20, rainmodel.MELT_MM_PER_C * 4)))


def test_elevation_bands_split_rain_and_snow():
    # 2 C at 1000 m: rain below about 1230 m, snow above, with 6.5 C/km
    wx = {"d1": {"precip_mm": 10, "tmean_c": 2.0}}
    bands = [600, 1000, 1400, 1800]
    rain, melt = rainmodel.water_input(["d1"], wx, 0.0, bands, 1000.0, {"melt_mm_per_c": 0.0})["d1"]
    assert rain == pytest.approx(10 * 2 / 4) and melt == 0
    # one band (no hypsometry) calls the whole catchment rain
    assert rainmodel.water_input(["d1"], wx, 0.0, None, None)["d1"][0] == pytest.approx(10)
    # the snow on the top bands melts later when it warms up
    wx["d2"] = {"precip_mm": 0, "tmean_c": 12.0}
    w = rainmodel.water_input(["d1", "d2"], wx, 0.0, bands, 1000.0, {"melt_mm_per_c": 5.0})
    assert w["d2"][1] == pytest.approx(10 * 2 / 4)


def test_rain_model_learns_synthetic_response_and_beats_persistence():
    rnd = random.Random(3)
    import datetime as dt
    d0 = dt.date(2022, 1, 1)
    days = [(d0 + dt.timedelta(days=i)).isoformat() for i in range(800)]
    wx = {d: {"precip_mm": (rnd.expovariate(1 / 15) if rnd.random() < 0.4 else 0.0), "tmean_c": 8.0} for d in days}
    area = 30.0
    true = [0.0, 0.25, 0.05, 0.0, -0.3, 0.0, 0.0, 0.0]  # recession + rain response
    win = rainmodel.water_input(days, wx)
    flows, q = {}, 50.0
    for i, d in enumerate(days):
        if i >= 2:
            q = rainmodel.step(true, win[d], win[days[i - 1]], win[days[i - 2]], q, area)
        flows[d] = q
    site = {"usgs_id": "X", "name": "X", "area_km2": area}
    X, y = rainmodel._rows(site, flows, win)
    coef = rainmodel.fit(X, y, ridge=1e-6)  # no snow here, so the melt terms are all zero
    assert coef[1] == pytest.approx(0.25, abs=0.02) and coef[4] == pytest.approx(-0.3, abs=0.02)
    s = {sc.horizon_days: sc for sc in rainmodel.evaluate(coef, site, flows, win, weather=wx)}
    assert s[3].model < 0.05 < s[3].persistence


def test_storm_term_scales_by_basin_rain():
    cal.set_rain({"storm": {"T": {"d": 45.0}, "D": {"d": 15.0}}, "pann": {"T": 3000.0, "D": 1500.0}})
    try:
        p = cal.Params(storm_power=1.0)
        assert cal.rain_factor(p, "T", "D", "d") == pytest.approx(50 / 20)
        assert cal.rain_factor(cal.Params(wet_power=1.0), "T", "D", "d") == pytest.approx(2.0)
        assert cal.rain_factor(p, "T", "missing", "d") is None
        assert cal.rain_factor(cal.Params(), "T", "missing", "d") == 1.0
    finally:
        cal.set_rain(None)
