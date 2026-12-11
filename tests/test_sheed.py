import asyncio
import json
import os

import catchment
from conftest import RIGHT_CHANNEL_COL, SIZE, col_to_lon, row_to_lat


class FakeWS:
    def __init__(self):
        self.sent = []

    async def send_str(self, msg):
        self.sent.append(msg)


class FakeRequest:
    content_type = "application/json"

    def __init__(self, data):
        self._data = data

    async def json(self):
        return self._data


def test_submit_end_to_end_offline(offline_dem, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    import sheed

    ws = FakeWS()
    monkeypatch.setitem(sheed.clients, "abcd", ws)
    lat, lon = row_to_lat(SIZE - 5), col_to_lon(RIGHT_CHANNEL_COL)
    req = FakeRequest({
        "coordinates": f"{lat},{lon}", "name": "", "expand_factor": "0.1",
        "client_id": "abcd", "dem": "USGS30m", "snap": 0, "snowpack": 0,
    })
    resp = asyncio.run(sheed.handle_submit(req))
    assert resp.status == 200
    body = json.loads(resp.text)
    assert body["catchment"]["area_km2"] > 0
    assert os.path.isfile(body["geojson"])
    assert os.path.isfile(body["kml"])
    with open(body["geojson"]) as f:
        fc = json.load(f)
    assert fc["features"][0]["properties"]["area_km2"] == body["catchment"]["area_km2"]
    assert any("Done!" in m for m in ws.sent)


def test_submit_rejects_bad_dem(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    import sheed
    req = FakeRequest({
        "coordinates": "38.5,-110", "name": "", "expand_factor": "0.05",
        "client_id": "abcd", "dem": "nope", "snap": 1,
    })
    resp = asyncio.run(sheed.handle_submit(req))
    assert resp.status == 400


def test_submit_with_flow_report(offline_dem, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    import sheed
    from flow import ingest
    from test_ingest import FakeHttp, full_routes
    import datetime as dt
    from flow import report
    http = FakeHttp(full_routes())
    monkeypatch.setattr(ingest, "Http", lambda raw_dir=None: http)
    # fixtures are dated 2026-12-08; freeze the clock so they stay "recent"
    monkeypatch.setattr(report, "_now", lambda: dt.datetime(2026, 12, 8, 20, tzinfo=dt.timezone.utc))
    snow_calls = []
    monkeypatch.setattr(ingest, "add_snow_cover", lambda rep, *a: snow_calls.append(a))  # no network

    ws = FakeWS()
    monkeypatch.setitem(sheed.clients, "abcd", ws)
    lat, lon = row_to_lat(SIZE - 5), col_to_lon(RIGHT_CHANNEL_COL)
    req = FakeRequest({
        "coordinates": f"{lat},{lon}", "name": "Dingford Creek", "expand_factor": "0.1",
        "client_id": "abcd", "dem": "USGS30m", "snap": 0, "flow_report": 1,
        "gauge_radius_km": "500", "flow_exponent": "0.85", "flow_days": "7",
    })
    resp = asyncio.run(sheed.handle_submit(req))
    body = json.loads(resp.text)
    assert body["report"]["flow"]["estimate_cfs"] is not None
    assert os.path.isfile(body["report_md"])
    assert any("Flow report done" in m for m in ws.sent)
    assert len(snow_calls) == 1  # satellite snow cover requested for the catchment
