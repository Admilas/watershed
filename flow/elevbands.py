"""Elevation bands: rain vs snow and snowmelt by height within a catchment.

A single catchment-mean temperature calls the whole basin rain or snow. In
the Cascades a basin often spans 1,000 m or more, so on a cold day it can be
snowing on the ridges and raining at the bottom. Here the catchment is cut
into equal-area elevation bands (from the DEM), the weather temperature is
moved to each band's height with a lapse rate, and each band keeps its own
snowpack. Water reaching the ground is the area-weighted sum over bands.

    python -m flow.elevbands fetch   # basin hypsometry for the calibration gauges
"""
from __future__ import annotations

import json
import math
import sys
from typing import Optional, Sequence

N_BANDS = 10
LAPSE_C_PER_KM = 6.5     # temperature drop per km of height
DEM_DEG_PER_PX = 0.001   # ~100 m; plenty for hypsometry
USGS_3DEP_URL = ("https://elevation.nationalmap.gov/arcgis/rest/services/"
                 "3DEPElevation/ImageServer/exportImage")


def water_input(days: list[str], weather: dict[str, dict[str, float]], bands_m: Sequence[float],
                ref_elev_m: float, swe0_mm: float | Sequence[float] = 0.0,
                lapse_c_per_km: float = LAPSE_C_PER_KM, snow_t_c: float = 0.5,
                melt_mm_per_c: float = 3.0, split: bool = False) -> dict:
    """Rain + snowmelt per day (mm, catchment average) from daily precip and
    mean temperature at ref_elev_m, with an equal-area snowpack per band.
    With no bands this is the single-temperature model. split=True gives
    {day: (rain, melt)} instead of their sum."""
    bands = list(bands_m) or [ref_elev_m]
    nb = len(bands)
    swe = list(swe0_mm) if isinstance(swe0_mm, (list, tuple)) else [float(swe0_mm)] * nb
    dts = [-lapse_c_per_km * (z - ref_elev_m) / 1000.0 for z in bands]
    out: dict[str, float] = {}
    for d in days:
        w = weather.get(d)
        if not w or "precip_mm" not in w or "tmean_c" not in w:
            continue
        p, t0 = w["precip_mm"], w["tmean_c"]
        rain_sum = melt_sum = 0.0
        for i in range(nb):
            t = t0 + dts[i]
            if t < snow_t_c:
                swe[i] += p
                rain = 0.0
            else:
                rain = p
            melt = min(swe[i], melt_mm_per_c * max(t, 0.0))
            swe[i] -= melt
            rain_sum += rain
            melt_sum += melt
        out[d] = (rain_sum / nb, melt_sum / nb) if split else (rain_sum + melt_sum) / nb
    return out


# ---------------------------------------------------------------- calibration basins


def dem_elevations(http, polygon) -> tuple:
    """3DEP elevations (m) on a ~100 m grid over the polygon's bounding box:
    (array, transform)."""
    import io
    import numpy as np
    import rasterio
    from rasterio.features import geometry_mask
    w, s, e, n = polygon.bounds
    pad = 2 * DEM_DEG_PER_PX
    w, s, e, n = w - pad, s - pad, e + pad, n + pad
    params = {"bbox": f"{w},{s},{e},{n}", "bboxSR": "4326", "imageSR": "4326",
              "size": f"{max(1, round((e - w) / DEM_DEG_PER_PX))},{max(1, round((n - s) / DEM_DEG_PER_PX))}",
              "format": "tiff", "pixelType": "F32", "noData": "-9999",
              "interpolation": "RSP_BilinearInterpolation", "f": "image"}
    import urllib.request
    req = urllib.request.Request(http.build_url(USGS_3DEP_URL, params), headers={"User-Agent": "watershed-flow"})
    with urllib.request.urlopen(req, timeout=http.timeout) as resp:
        raw = resp.read()
    with rasterio.MemoryFile(io.BytesIO(raw)) as mf, mf.open() as ds:
        arr = ds.read(1).astype(float)
        tf = ds.transform
    inside = ~geometry_mask([polygon.__geo_interface__], arr.shape, tf)
    arr[arr < -9000] = np.nan
    return arr, tf, inside


def fetch_hypsometry(http, basins: dict[str, dict], ids: list[str]) -> dict[str, dict]:
    """Adds "bands_m" (equal-area band elevations) and "wx_elev_m" (mean
    height of the weather points) to each basin in ids."""
    import numpy as np
    from shapely.geometry import shape
    from catchment import elevation_bands  # repo root module
    from .weather_history import NLDI
    for sid in ids:
        b = basins.get(sid)
        if not b or b.get("gauge_point_only"):
            continue
        try:
            gj = http.get_json(NLDI.format(sid), {"simplified": "true", "splitCatchment": "false"})
            poly = shape(gj["features"][0]["geometry"])
            if poly.geom_type == "MultiPolygon":
                poly = max(poly.geoms, key=lambda g: g.area)
            arr, tf, inside = dem_elevations(http, poly)
        except Exception as e:  # noqa: BLE001
            print(f"  no hypsometry for {sid}: {str(e)[:120]}", file=sys.stderr)
            continue
        b["bands_m"] = elevation_bands(arr[inside], N_BANDS)
        pts = []
        for lat, lon in b["points"]:
            col, row = ~tf * (lon, lat)
            v = arr[int(row), int(col)] if 0 <= int(row) < arr.shape[0] and 0 <= int(col) < arr.shape[1] else np.nan
            if np.isfinite(v):
                pts.append(float(v))
        b["wx_elev_m"] = round(sum(pts) / len(pts), 1) if pts else None
        print(f"  {sid}: bands {b['bands_m'][0]:.0f}-{b['bands_m'][-1]:.0f} m, "
              f"weather point {b['wx_elev_m']} m", file=sys.stderr)
    return basins


def main(argv: Optional[list[str]] = None) -> int:
    from . import calibrate
    from .http import Http
    from .weather_history import BASINS_FILE
    sites, daily = calibrate.load()
    with open(BASINS_FILE) as f:
        basins = json.load(f)
    fetch_hypsometry(Http(retries=3, timeout=120), basins,
                     [s["usgs_id"] for s in calibrate.targets(sites, daily)])
    with open(BASINS_FILE, "w") as f:
        json.dump(basins, f, indent=0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
