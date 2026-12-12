"""Offline tests for the ingest: every source is fed canned responses shaped
like the real APIs, and we check what ends up in the SQLite store."""
import datetime as dt
import json
import sqlite3

import pytest

from flow import ingest
from flow.http import Http, HttpError
from flow.sources import nwps, nws, openmeteo, ropewiki, snotel, usgs
from flow.store import Store

LAT, LON = 47.5175, -121.4553
NOW = dt.datetime.now(dt.timezone.utc).replace(minute=0, second=0, microsecond=0)
PAST = (NOW - dt.timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
FUTURE = (NOW + dt.timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M")

WIKITEXT = (
    "Check the gauge https://waterdata.usgs.gov/monitoring-location/USGS-12141300/ before going.\n"
    "Above 400 cfs on the Middle Fork the creek is pushy. Ideal is under 150 cfs."
)
SITE_RDB = """# comment
agency_cd\tsite_no\tstation_nm\tdec_lat_va\tdec_long_va\talt_va\thuc_cd\tdrain_area_va
5s\t15s\t50s\t16s\t16s\t8s\t16s\t8s
USGS\t12141300\tMIDDLE FORK SNOQUALMIE RIVER NEAR TANNER, WA\t47.4859\t-121.6476\t1190\t17110010\t154
USGS\t12999999\tFAR AWAY CREEK\t48.9\t-121.0\t500\t17110010\t3
"""
# Gauge readings a few hours old, so the report's 48 h freshness check passes whenever the tests run.
_PST = dt.timezone(dt.timedelta(hours=-8))
_IV = [(NOW - dt.timedelta(minutes=m)).astimezone(_PST).isoformat(timespec="milliseconds") for m in (210, 195, 180)]
IV_JSON = {"value": {"timeSeries": [
    {"sourceInfo": {"siteCode": [{"value": "12141300"}]},
     "variable": {"variableCode": [{"value": "00060"}], "noDataValue": -999999.0},
     "values": [{"value": [
         {"value": "812", "dateTime": _IV[0]},
         {"value": "-999999", "dateTime": _IV[1]},
         {"value": "830", "dateTime": _IV[2]}]}]},
    {"sourceInfo": {"siteCode": [{"value": "12141300"}]},
     "variable": {"variableCode": [{"value": "00065"}], "noDataValue": -999999.0},
     "values": [{"value": [{"value": "4.21", "dateTime": _IV[0]}]}]},
]}}
NWPS_GAUGE = {"lid": "TANW1", "reach": {"reachId": "23989317"}}
NWPS_STAGEFLOW = {
    "observed": {"primaryUnits": "ft", "secondaryUnits": "kcfs", "data": [
        {"validTime": "2026-12-08T18:00:00Z", "primary": 4.2, "secondary": 0.81}]},
    "forecast": {"issuedTime": "2026-12-08T15:00:00Z", "primaryUnits": "ft", "secondaryUnits": "kcfs", "data": [
        {"validTime": "2026-12-09T00:00:00Z", "primary": 5.0, "secondary": 1.2},
        {"validTime": "2026-12-09T06:00:00Z", "primary": -999, "secondary": -999}]},
}
NWM = {
    "analysisAssimilation": {"series": {"referenceTime": "2026-12-08T18:00:00Z", "units": "ft³/s",
                                        "data": [{"validTime": "2026-12-08T17:00:00Z", "flow": 790.0}]}},
    "mediumRange": {"mean": {"referenceTime": "2026-12-08T12:00:00Z", "units": "ft³/s",
                             "data": [{"validTime": "2026-12-10T00:00:00Z", "flow": 1500.0}]},
                    "member1": {"referenceTime": "2026-12-08T12:00:00Z", "units": "ft³/s",
                                "data": [{"validTime": "2026-12-10T00:00:00Z", "flow": 1700.0}]}},
}
NWS_POINT = {"properties": {"forecastGridData": "https://api.weather.gov/gridpoints/SEW/150,60"}}
NWS_GRID = {"properties": {
    "updateTime": "2026-12-08T17:30:00+00:00",
    "quantitativePrecipitation": {"uom": "wmoUnit:mm", "values": [
        {"validTime": "2026-12-08T18:00:00+00:00/PT6H", "value": 12.7},
        {"validTime": "2026-12-09T00:00:00+00:00/P1DT6H", "value": 30.0}]},
    "snowLevel": {"uom": "wmoUnit:m", "values": [{"validTime": "2026-12-08T18:00:00+00:00/PT1H", "value": 1500}]},
}}
NWS_ALERTS = {"features": [{"id": "x", "properties": {
    "id": "urn:alert:1", "event": "Flood Watch", "severity": "Moderate", "onset": "2026-12-09T00:00:00-08:00",
    "headline": "Flood Watch for the Cascades"}}]}


def om_block(lat):
    return {"latitude": lat, "hourly": {"time": [PAST, FUTURE], "precipitation": [1.0, 3.0],
                                        "temperature_2m": [2.0, None]}}


SNOTEL_STATIONS = [
    {"stationTriplet": "672:WA:SNTL", "name": "OLALLIE MEADOWS", "latitude": 47.37, "longitude": -121.44, "elevation": 4010},
    {"stationTriplet": "1:WA:SNTL", "name": "FAR AWAY", "latitude": 46.0, "longitude": -118.0, "elevation": 5000},
]
SNOTEL_DATA = [{"stationTriplet": "672:WA:SNTL", "data": [
    {"stationElement": {"elementCode": "WTEQ", "storedUnitCode": "in"},
     "values": [{"date": "2026-12-07", "value": 8.4}, {"date": "2026-12-08", "value": None}]}]}]


class FakeHttp(Http):
    """Routes by URL substring to canned bodies; records every URL asked for."""

    def __init__(self, routes):
        super().__init__(raw_dir=None, retries=0)
        self.routes = routes
        self.calls = []

    def get(self, url, params=None, headers=None):
        full = self.build_url(url, params)
        self.calls.append(full)
        for key, body in self.routes.items():
            if key in full:
                if isinstance(body, Exception):
                    raise body
                return body if isinstance(body, str) else json.dumps(body)
        raise HttpError(full, 404, "no route")


def full_routes():
    return {
        "action=opensearch": ["Dingford", ["Dingford Creek"], [], ["https://ropewiki.com/Dingford_Creek"]],
        "action=ask": {"query": {"results": {"Dingford Creek": {"printouts": {
            "Has coordinates": [{"lat": LAT, "lon": LON}]}}}}},
        "action=parse": {"parse": {"wikitext": {"*": WIKITEXT}}},
        "/nwis/site/": SITE_RDB,
        "/nwis/iv/": IV_JSON,
        "/gauges/12141300/stageflow": {"_": 0},  # never used: LID route below wins
        "/gauges/TANW1/stageflow": NWPS_STAGEFLOW,
        "/gauges/12141300": NWPS_GAUGE,
        "/reaches/23989317/streamflow": NWM,
        "api.weather.gov/points": NWS_POINT,
        "gridpoints/SEW": NWS_GRID,
        "alerts/active": NWS_ALERTS,
        "api.open-meteo.com": [om_block(LAT)],
        "/stations?": SNOTEL_STATIONS,
        "/data?": SNOTEL_DATA,
    }


def rows(db, sql, *args):
    con = sqlite3.connect(db)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def test_ropewiki_parsing():
    assert ropewiki.usgs_sites_in("site_no=12141300 and USGS 12134500, gauge #12143400") == [
        "12141300", "12134500", "12143400"]
    hints = ropewiki.cfs_mentions(WIKITEXT)
    assert [h["cfs"] for h in hints] == [400.0, 150.0]


def test_usgs_rdb_and_iv():
    http = FakeHttp(full_routes())
    sites = usgs.sites_near(http, LAT, LON, 25)
    assert [s.id for s in sites] == ["usgs:12141300"]  # far one filtered by distance
    assert sites[0].meta["drain_area_km2"] == pytest.approx(398.86, rel=1e-3)
    obs = usgs.iv(http, ["12141300"])
    flows = [o for o in obs if o.variable == "discharge"]
    assert [o.value for o in flows] == [812.0, 830.0]  # no-data dropped
    assert flows[0].time == (NOW - dt.timedelta(minutes=210)).isoformat()  # PST converted to UTC


def test_usgs_falls_back_to_ogc():
    routes = full_routes()
    routes["/nwis/iv/"] = HttpError("x", 503, "down")
    routes["collections/continuous/items"] = {"features": [
        {"properties": {"time": "2026-12-08T18:00:00Z", "value": "805", "unit_of_measure": "ft^3/s"}}]}
    obs = usgs.iv(FakeHttp(routes), ["12141300"])
    assert {o.value for o in obs} == {805.0}


def test_nwps_units_and_forecast_flag():
    obs = nwps.stageflow(FakeHttp(full_routes()), "usgs:12141300", "TANW1")
    flow = [o for o in obs if o.variable == "discharge"]
    assert [(o.value, o.is_forecast) for o in flow] == [(810.0, False), (1200.0, True)]
    assert flow[1].issued_at == "2026-12-08T15:00:00+00:00"
    nwm = nwps.nwm_reach(FakeHttp(full_routes()), "usgs:12141300", "23989317")
    assert {o.variable for o in nwm} == {"nwm_analysis_assimilation", "nwm_medium_range", "nwm_medium_range_member1"}
    assert all(o.unit == "ft3/s" for o in nwm)


def test_nws_durations():
    obs = nws.gridpoint_forecast(FakeHttp(full_routes()), "c", LAT, LON)
    assert {o.variable for o in obs} == {"qpf_6h", "qpf_30h", "snow_level"}
    assert all(o.is_forecast and o.issued_at == "2026-12-08T17:30:00+00:00" for o in obs)


def test_openmeteo_points_and_mean():
    routes = full_routes()
    routes["api.open-meteo.com"] = [om_block(LAT), {"hourly": {"time": [PAST, FUTURE], "precipitation": [3.0, 5.0]}}]
    obs = openmeteo.forecast(FakeHttp(routes), "c", [(LAT, LON), (LAT + 0.01, LON)])
    mean = {(o.time[:13], o.is_forecast): o.value for o in obs if o.site_id == "c:mean" and o.variable == "precipitation"}
    assert sorted(mean.values()) == [2.0, 4.0]
    assert sum(1 for k in mean if k[1]) == 1  # only the future hour is a forecast


def test_snotel_nearest():
    http = FakeHttp(full_routes())
    st = snotel.stations_near(http, LAT, LON)
    assert [s.name for s in st] == ["OLALLIE MEADOWS"]
    obs = snotel.daily(http, ["672:WA:SNTL"])
    assert [(o.variable, o.value) for o in obs] == [("swe", 8.4)]


def test_full_ingest_writes_everything(tmp_path, monkeypatch):
    http = FakeHttp(full_routes())
    monkeypatch.setattr(ingest, "Http", lambda raw_dir=None: http)
    db = str(tmp_path / "flow.db")
    canyons = [{"id": "dingford-creek-wa", "name": "Dingford Creek", "ropewiki_title": "Dingford Creek",
                "ropewiki_search": "Dingford", "state": "WA", "gauge_hints": ["12141300"]}]
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"canyons": canyons}))
    rc = ingest.main(["--config", str(cfg), "--db", db, "--raw-dir", "", "--no-catchment"])
    assert rc == 0

    summary = json.loads(rows(db, "SELECT summary FROM runs")[0][0])["dingford-creek-wa"]
    assert all(step["ok"] for step in summary.values()), summary
    sources = dict(rows(db, "SELECT source, COUNT(*) FROM observations GROUP BY source"))
    assert set(sources) == {"usgs", "nwps", "nwm", "nws", "openmeteo", "snotel"}
    canyon_meta = json.loads(rows(db, "SELECT meta FROM sites WHERE id='dingford-creek-wa'")[0][0])
    assert canyon_meta["ropewiki_usgs_sites"] == ["12141300"]
    gauge_meta = json.loads(rows(db, "SELECT meta FROM sites WHERE id='usgs:12141300'")[0][0])
    assert gauge_meta["nws_lid"] == "TANW1" and gauge_meta["linked_by_ropewiki"]
    assert rows(db, "SELECT kind FROM events WHERE source='nws'") == [("alert",)]

    # Re-running is idempotent for observations
    before = rows(db, "SELECT COUNT(*) FROM observations WHERE is_forecast=0")[0][0]
    ingest.main(["--config", str(cfg), "--db", db, "--raw-dir", "", "--no-catchment"])
    assert rows(db, "SELECT COUNT(*) FROM observations WHERE is_forecast=0")[0][0] == before


def test_one_source_failing_does_not_stop_others(tmp_path, monkeypatch):
    routes = {"api.weather.gov": HttpError("x", 500, "boom"), **full_routes()}  # first match wins
    http = FakeHttp(routes)
    monkeypatch.setattr(ingest, "Http", lambda raw_dir=None: http)
    db = str(tmp_path / "flow.db")
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"canyons": [{"id": "d", "name": "Dingford Creek", "ropewiki_title": "Dingford Creek"}]}))
    ingest.main(["--config", str(cfg), "--db", db, "--raw-dir", "", "--no-catchment"])
    summary = json.loads(rows(db, "SELECT summary FROM runs")[0][0])["d"]
    assert summary["nws"]["ok"] is False
    assert summary["snotel"]["ok"] and summary["openmeteo"]["ok"] and summary["usgs_flow"]["ok"]


def test_store_keeps_each_forecast_issue(tmp_path):
    from flow.store import Obs
    s = Store(str(tmp_path / "x.db"))
    s.add_observations([Obs("nws", "c", "qpf_6h", "2026-12-09T00:00:00+00:00", 5, "mm", True, "2026-12-08T12:00:00+00:00")])
    s.add_observations([Obs("nws", "c", "qpf_6h", "2026-12-09T00:00:00+00:00", 9, "mm", True, "2026-12-08T18:00:00+00:00")])
    assert s.db.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 2


def test_config_canyons_are_the_three_washington_ones():
    ids = [c["id"] for c in ingest.load_canyons()]
    assert ids == ["twin-falls-wa", "wallace-falls-wa", "dingford-creek-wa"]


def test_sample_points_inside_catchment():
    from shapely.geometry import Point, box
    poly = box(-121.5, 47.4, -121.4, 47.5)
    pts = ingest.sample_points(poly, n=5)
    assert len(pts) == 5
    assert all(poly.contains(Point(lon, lat)) for lat, lon in pts)


def test_nwm_asks_one_series_per_request():
    http = FakeHttp(full_routes())
    seen = []
    orig = http.get
    def get(url, params=None, headers=None):
        if "/reaches/" in url:
            assert "," not in (params or {}).get("series", ""), params
            seen.append(params["series"])
        return orig(url, params, headers)
    http.get = get
    nwps.nwm_reach(http, "usgs:12141300", "23989317")
    assert seen == nwps.NWM_SERIES


def test_gauge_shared_by_two_canyons_keeps_both(tmp_path, monkeypatch):
    http = FakeHttp(full_routes())
    monkeypatch.setattr(ingest, "Http", lambda raw_dir=None: http)
    db = str(tmp_path / "flow.db")
    base = {"name": "C", "ropewiki_title": "Dingford Creek", "ropewiki_search": "Dingford",
            "state": "WA", "gauge_hints": ["12141300"]}
    canyons = [{**base, "id": "a"}, {**base, "id": "b", "approx_lat": 47.6, "approx_lon": -121.4}]
    cfg = tmp_path / "c.json"
    cfg.write_text(json.dumps({"canyons": canyons}))
    ingest.main(["--config", str(cfg), "--db", db, "--raw-dir", "", "--no-catchment"])
    meta = json.loads(rows(db, "SELECT meta FROM sites WHERE id='usgs:12141300'")[0][0])
    assert meta["candidate_for"] == ["a", "b"]
    assert set(meta["near"]) == {"a", "b"}
