import json
import os
import xml.etree.ElementTree as ET

import pytest
from aiohttp.test_utils import TestClient, TestServer

import server
from conftest import RIGHT_CHANNEL_COL, SIZE, col_to_lon, row_to_lat


def outlet():
    return row_to_lat(SIZE - 5), col_to_lon(RIGHT_CHANNEL_COL)


async def post_run(tmp_path, body):
    app = server.make_app(str(tmp_path / "out"))
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/run", json=body)
        text = await resp.text()
        lines = [json.loads(l) for l in text.splitlines() if l.strip()]
        files = {}
        if lines and "result" in lines[-1]:
            for key, url in lines[-1]["result"]["files"].items():
                r = await client.get(url)
                assert r.status == 200, url
                files[key] = await r.text()
        return resp.status, lines, files


def test_parse_point():
    assert server.parse_point("47.5, -121.4") == (47.5, -121.4)
    assert server.parse_point(" 47.5 -121.4 ") == (47.5, -121.4)
    for bad in ("", "abc", "95, 10", "47.5"):
        with pytest.raises(server.BadRequest):
            server.parse_point(bad)


def test_request_clamps_and_validates():
    req = server.RunRequest.from_dict({"coordinates": "47.5,-121.4", "days": "999", "exponent": 3, "snap": "0"})
    assert req.days == 60 and req.exponent == 1.2 and req.snap is False
    with pytest.raises(server.BadRequest):
        server.RunRequest.from_dict({"coordinates": "47.5,-121.4", "dem": "SRTM"})
    with pytest.raises(server.BadRequest):
        server.RunRequest.from_dict({"lat": "x", "lon": 1})


async def test_run_catchment_only(offline_dem, tmp_path):
    lat, lon = outlet()
    status, lines, files = await post_run(tmp_path, {
        "lat": lat, "lon": lon, "name": "Test <Creek>", "dem": "USGS30m", "snap": False,
        "expand": 0.1, "flow": False,
    })
    assert status == 200
    assert any(l.get("log") == "Done" for l in lines)
    res = lines[-1]["result"]
    assert res["catchment"]["area_km2"] > 0
    assert res["report"] is None
    fc = json.loads(files["geojson"])
    assert fc["features"][0]["properties"]["name"] == "Test <Creek>"
    assert fc["features"][0]["properties"]["area_km2"] == res["catchment"]["area_km2"]
    kml = ET.fromstring(files["kml"])  # well-formed despite the < in the name
    ns = {"k": "http://www.opengis.net/kml/2.2"}
    assert kml.find(".//k:Polygon", ns) is not None
    assert "report_md" not in res["files"]


async def test_run_with_flow_report(offline_dem, tmp_path, monkeypatch):
    from flow import ingest, report
    from test_ingest import FakeHttp, full_routes
    import datetime as dt
    http = FakeHttp(full_routes())
    monkeypatch.setattr(ingest, "Http", lambda raw_dir=None: http)
    # The canned responses are dated 2026-12-08; report as of then, not today.
    monkeypatch.setattr(report, "_now", lambda: dt.datetime(2026, 12, 8, 19, tzinfo=dt.timezone.utc))
    monkeypatch.chdir(tmp_path)  # flow store goes under data/
    lat, lon = outlet()
    status, lines, files = await post_run(tmp_path, {
        "lat": lat, "lon": lon, "name": "Dingford Creek", "dem": "USGS30m", "snap": False,
        "expand": 0.1, "flow": True, "gauge_radius_km": 500, "exponent": 0.85,
    })
    res = lines[-1]["result"]
    assert res["report"]["flow"]["estimate_cfs"] is not None
    assert "Flow report" in files["report_md"] or "cfs" in files["report_md"]
    assert any("Flow estimate" in l.get("log", "") for l in lines)


async def test_bad_request_is_400(tmp_path):
    status, lines, _ = await post_run(tmp_path, {"coordinates": "nowhere"})
    assert status == 400
    assert "coordinates" in lines[0]["error"]


async def test_failure_is_reported_in_stream(tmp_path, monkeypatch):
    import catchment

    async def boom(*a, **k):
        raise RuntimeError("USGS 3DEP is down")

    monkeypatch.setattr(catchment, "delineate", boom)
    status, lines, _ = await post_run(tmp_path, {"lat": 47.5, "lon": -121.4})
    assert status == 200
    assert lines[-1] == {"error": "USGS 3DEP is down"}


async def test_index_served(tmp_path):
    async with TestClient(TestServer(server.make_app(str(tmp_path)))) as client:
        r = await client.get("/")
        assert r.status == 200
        assert "Canyon Flow" in await r.text()
        assert (await client.get("/static/app.js")).status == 200


async def test_run_snow_box(offline_dem, tmp_path, monkeypatch):
    import snowcover
    calls = []

    def fake_snow_around(lat, lon, date, area_mi2, cache_dir, image_path):
        calls.append((lat, lon, date, area_mi2))
        return snowcover.SnowCover(date=date or "2026-12-28", snow_fraction=0.4, clear_fraction=1.0,
                                   snow_area_km2=5.18, area_km2=12.95, observed_from="2026-12-20",
                                   observed_to="2026-12-24", scenes=[], bands=[], snowline_m=900.0)

    monkeypatch.setattr(snowcover, "snow_around", fake_snow_around)
    lat, lon = outlet()
    status, lines, _ = await post_run(tmp_path, {
        "lat": lat, "lon": lon, "dem": "USGS30m", "snap": False, "expand": 0.1, "flow": False,
        "snow_box": True, "snow_date": "2025-07-04", "snow_area_mi2": 5,
    })
    assert calls == [(lat, lon, "2025-07-04", 5.0)]
    sb = lines[-1]["result"]["snow_box"]
    assert sb["snow_fraction"] == 0.4 and sb["area_mi2"] == 5.0


def test_snow_date_validated():
    with pytest.raises(server.BadRequest):
        server.RunRequest.from_dict({"coordinates": "47.5,-121.4", "snow_date": "2010-01-01"})
    with pytest.raises(server.BadRequest):
        server.RunRequest.from_dict({"coordinates": "47.5,-121.4", "snow_date": "July"})


def test_sweep_outputs_keeps_cache_and_new_files(tmp_path):
    old = tmp_path / "run-a" / "catchment.kml"
    new = tmp_path / "run-b" / "catchment.kml"
    cached = tmp_path / "cache" / "point.json"
    for p in (old, new, cached):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
    two_days_ago = os.path.getmtime(new) - 48 * 3600
    os.utime(old, (two_days_ago, two_days_ago))
    os.utime(cached, (two_days_ago, two_days_ago))
    assert server.sweep_outputs(str(tmp_path), max_age_h=24) == 1
    assert not old.exists() and not old.parent.exists()
    assert new.exists() and cached.exists()


async def test_heartbeat_keeps_quiet_runs_talking(tmp_path, monkeypatch):
    import asyncio

    async def slow_run(req, say, outdir):
        await asyncio.sleep(0.25)
        raise RuntimeError("stop")

    monkeypatch.setattr(server, "HEARTBEAT_S", 0.05)
    monkeypatch.setattr(server, "run", slow_run)
    status, lines, _ = await post_run(tmp_path, {"lat": 47.5, "lon": -121.4})
    assert status == 200
    assert any("tick" in l for l in lines)
    assert lines[-1] == {"error": "stop"}


async def test_run_geology_fail_safe(offline_dem, tmp_path):
    """Macrostrat unreachable (the test default): the run still finishes and
    says the rock type is unavailable."""
    lat, lon = outlet()
    status, lines, _ = await post_run(tmp_path, {
        "lat": lat, "lon": lon, "dem": "USGS30m", "snap": False, "expand": 0.1,
        "flow": False, "snow_box": False,
    })
    assert status == 200
    assert any(str(l.get("log", "")).startswith("Rock type unavailable") for l in lines)
    g = lines[-1]["result"]["geology"]
    assert g["ok"] is False and g["errors"]


async def test_run_geology_off(offline_dem, tmp_path):
    lat, lon = outlet()
    _, lines, _ = await post_run(tmp_path, {
        "lat": lat, "lon": lon, "dem": "USGS30m", "snap": False, "expand": 0.1,
        "flow": False, "snow_box": False, "geology": False,
    })
    assert lines[-1]["result"]["geology"] is None
