import json

import pytest
from shapely.geometry import box

import geology

DEFS = {"success": {"data": [
    {"lith_id": 2, "name": "gravel", "group": "unconsolidated", "class": "sedimentary"},
    {"lith_id": 10, "name": "sandstone", "group": "sandstones", "class": "sedimentary"},
    {"lith_id": 95, "name": "granodiorite", "group": "plutonic", "class": "igneous"},
]}}


def unit(map_id, name, lith, liths, scale="large"):
    return {"map_id": map_id, "name": name, "strat_name": "", "lith": lith, "liths": liths,
            "b_int_name": "Cretaceous", "t_int_name": "Cretaceous", "scale": scale,
            "ref": {"name": "Somewhere", "ref_year": "2010"}}


def map_query(burwell):
    return {"success": {"data": {"burwell": burwell, "macrostrat": {}, "lines": {}}}}


@pytest.fixture
def fake(monkeypatch):
    """Granite west of -110, sandstone east; z=12 gap north of 40N."""
    calls = []

    def fetch(url, params):
        calls.append((url, dict(params)))
        if url.endswith("/defs/lithologies"):
            return DEFS
        lat, lon, z = float(params["lat"]), float(params["lng"]), params["z"]
        if lat > 40 and z == 12:
            return map_query([{}])
        if lat > 41:
            return map_query([{}])
        if lon < -110:
            return map_query([unit(1, "Big Batholith", "granodiorite", [95])])
        return map_query([unit(2, "", "Major:{sandstone}, Minor:{gravel}", [10, 2], "medium")])

    monkeypatch.setattr(geology, "fetch_json", fetch)
    return calls


def test_tidy_lith():
    assert geology.tidy_lith("Major:{graywacke,argillite}, Minor:{chert,schist}, Incidental:{basalt}") \
        == "graywacke, argillite (minor chert, schist)"
    assert geology.tidy_lith("sandstone, siltstone") == "sandstone, siltstone"


def test_point_and_catchment(fake, tmp_path):
    poly = box(-110.2, 38.0, -109.8, 38.2)  # half granite, half sandstone
    rep = geology.rock_report(38.1, -110.1, poly, cache_dir=str(tmp_path))
    assert rep["ok"] and rep["errors"] == []
    assert rep["canyon"]["name"] == "Big Batholith" and rep["canyon"]["rock_class"] == "igneous"
    assert rep["canyon"]["age"] == "Cretaceous" and rep["canyon"]["source"] == "Somewhere (2010)"
    cm = rep["catchment"]
    assert cm["ok"] and cm["failed"] == 0 and cm["points"] > 10
    assert set(cm["classes"]) == {"igneous", "sedimentary"}
    assert abs(sum(cm["classes"].values()) - 1) < 0.01
    sand = next(u for u in cm["units"] if u["rock_class"] == "sedimentary")
    assert sand["name"] == "Sandstone (minor gravel)"
    md = "\n".join(geology.to_markdown(rep))
    assert "Big Batholith" in md and "| Share |" in md
    assert "igneous" in geology.summary(rep)
    # second run comes from the cache: only the definitions are fetched again
    n = len(fake)
    geology._lith_defs = None
    geology.rock_report(38.1, -110.1, poly, cache_dir=str(tmp_path))
    assert all(u.endswith("/defs/lithologies") for u, _ in fake[n:])


def test_falls_back_to_continent_map(fake):
    rep = geology.rock_report(40.5, -109.0)
    assert rep["ok"] and rep["canyon"]["lithology"].startswith("sandstone")
    zooms = [p["z"] for u, p in fake if "map_query" in u]
    assert zooms == [12, 8]


def test_no_map_coverage(fake):
    rep = geology.rock_report(45.0, -109.0, box(-109.1, 44.9, -108.9, 45.1))
    assert rep["ok"] is False
    assert rep["catchment"]["error"] == "no geologic map data for the catchment"
    assert "unavailable" in geology.summary(rep)
    assert "Rock type unavailable" in "\n".join(geology.to_markdown(rep))


def test_outage_never_raises():  # autouse fixture makes every request fail
    rep = geology.rock_report(38.1, -110.1, box(-110.2, 38.0, -109.8, 38.2))
    assert rep["ok"] is False and rep["canyon"] is None
    assert rep["catchment"]["error"] == "geology service unreachable"
    assert any("canyon lookup failed" in e for e in rep["errors"])
    json.dumps(rep)


def test_partial_outage_keeps_what_worked(fake, monkeypatch):
    real = geology.fetch_json
    n = {"i": 0}

    def flaky(url, params):
        n["i"] += 1
        if "map_query" in url and n["i"] % 3 == 0:
            raise geology.HttpError(url, 503, "busy")
        return real(url, params)

    monkeypatch.setattr(geology, "fetch_json", flaky)
    rep = geology.rock_report(38.1, -110.1, box(-110.2, 38.0, -109.8, 38.2))
    cm = rep["catchment"]
    assert cm["ok"] and cm["failed"] > 0
