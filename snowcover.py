#!/usr/bin/env python3
"""Catchment snow cover from Sentinel-2, for any date since 2017.

Reads Sentinel-2 L2A scenes straight from Microsoft Planetary Computer (free,
no account; https://planetarycomputer.microsoft.com/dataset/sentinel-2-l2a)
instead of CalTopo tiles, so it works for past dates and gives numbers, not
just a picture.

For each scene only the pixels over the catchment are read (cloud-optimised
GeoTIFF range requests, a few hundred KB per scene). A pixel is snow when
NDSI = (green - SWIR) / (green + SWIR) > 0.4, it is bright in green (the
standard MODIS/Sentinel snow test) and about as bright in NIR. Clouds and
cloud shadows come from Sen2Cor's scene classification (SCL), grown by a
buffer, and doubtful snow near cloud counts as cloud (see `classify`).

Sentinel-2 passes every 2-5 days, and in the Cascades most passes are at
least partly cloudy, so `snow_cover()` builds a composite: it walks back from
the requested date and fills each pixel from the most recent clear look, until
the catchment is covered or the look-back window runs out. The result says
how old the oldest look is.

Elevation bands come from a USGS 3DEP DEM resampled onto the same 20 m grid,
so the result also gives snow cover per band and a snow line.

    res = snow_cover(polygon, dt.date(2023, 7, 27))
    res.snow_fraction, res.snowline_m, res.bands

    series = snow_series(polygon, dt.date(2023, 5, 1), dt.date(2023, 9, 30))

CLI:
    python snowcover.py 48.2356 -121.6898 --date 2023-07-27
    python snowcover.py 48.2356 -121.6898 --around 5 --date 2023-07-27   # 5 sq mi square
    python snowcover.py --geojson output/ashton-.../catchment.geojson --series 2023-05-01 2023-09-30
"""
from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import hashlib
import json
import logging
import math
import os
import time
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
import urllib.request
from typing import Iterable, Optional

import numpy as np

log = logging.getLogger("snowcover")

STAC_SEARCH = "https://planetarycomputer.microsoft.com/api/stac/v1/search"
SAS_TOKEN_URL = "https://planetarycomputer.microsoft.com/api/sas/v1/token/sentinel-2-l2a"
COLLECTION = "sentinel-2-l2a"
USGS_3DEP_URL = (
    "https://elevation.nationalmap.gov/arcgis/rest/services/"
    "3DEPElevation/ImageServer/exportImage"
)
USER_AGENT = "canyon-flow-snowcover/0.2 (+https://github.com/Admilas/watershed)"

RESOLUTION_M = 20.0          # native resolution of the SWIR band
NDSI_SNOW = 0.4              # NDSI above this is snow ...
GREEN_SNOW = 0.10            # ... if green reflectance is also above this
GREEN_SNOW_SHADOW = 0.06     # relaxed green test in Sen2Cor "dark" (terrain shadow) pixels
NDSI_RESCUE = 0.6            # cloud-flagged pixel counts as snow above this NDSI ...
SWIR_RESCUE = 0.15           # ... and below this SWIR reflectance ...
RESCUE_MAX_CLOUD = 0.7       # ... unless more than this share of the scene is flagged cloudy
SNOW_NIR_GREEN = 0.4         # snow is nearly as bright in NIR as green; murky water isn't
CLOUD_BUFFER_PX = 3          # pixels (20 m) around a flagged cloud that count as cloud
NEAR_CLOUD_PX = 20           # within this many pixels of cloud or its shadow ...
NEAR_CLOUD_NDSI = 0.6        # ... only snow with NDSI above this counts
CLASSIFIER_VERSION = 3       # bump when classify() changes (invalidates cached maps)
DEFAULT_LOOKBACK_DAYS = 30
DEFAULT_MAX_DATES = 12       # most acquisition dates a composite reads
DEFAULT_MIN_CLEAR = 0.6      # series: drop dates where less than this is visible
COMPOSITE_TARGET = 0.98      # composite stops once this much of the catchment is filled
SKIP_TILE_CLOUD_PCT = 97.0   # don't even read scenes whose whole tile is this cloudy
DEFAULT_BAND_M = 250.0

# Sen2Cor scene classification
SCL_NODATA, SCL_SATURATED, SCL_DARK, SCL_CLOUD_SHADOW = 0, 1, 2, 3
SCL_WATER, SCL_CLOUD_MED, SCL_CLOUD_HIGH, SCL_CIRRUS, SCL_SNOW = 6, 8, 9, 10, 11

# pixel states in a classification map
NODATA, CLEAR_BARE, CLEAR_SNOW, CLOUD = 0, 1, 2, 3


# ----------------------------------------------------------------- classification


def reflectance(dn: np.ndarray, processing_baseline: Optional[str]) -> np.ndarray:
    """Sentinel-2 L2A digital numbers to surface reflectance. Processing
    baseline 04.00 (Jan 2022 on, and every reprocessed scene) adds 1000."""
    offset = 1000.0 if _baseline(processing_baseline) >= 4.0 else 0.0
    return (dn.astype(np.float32) - offset) / 10000.0


def _baseline(pb: Optional[str]) -> float:
    try:
        return float(pb) if pb else 0.0
    except ValueError:
        return 0.0


def classify(green: np.ndarray, swir: np.ndarray, scl: np.ndarray,
             nir: Optional[np.ndarray] = None) -> np.ndarray:
    """Per-pixel NODATA / CLEAR_BARE / CLEAR_SNOW / CLOUD from green (B03),
    SWIR (B11) and, when given, NIR (B8A) reflectance and the SCL band, all
    on the same 2-D grid.

    Snow is the spectral test (NDSI and green brightness), not SCL's snow
    class, because Sen2Cor sometimes calls bright cloud "snow". On top of
    Sen2Cor's cloud flags:

    - Ice clouds can pass a loose NDSI test (0.4-0.57 seen over Ashton), so a
      pixel Sen2Cor flags as medium-probability cloud or cirrus counts as
      snow only when it looks like clean snow (NDSI > 0.6, SWIR < 0.15), and
      never when most of the scene is flagged cloudy.
    - Cloud edges and the thin cloud around them are often left unflagged
      and look like dirty snow, so every pixel within CLOUD_BUFFER_PX of a
      flagged cloud is treated as cloud, and within NEAR_CLOUD_PX of a cloud
      or its shadow only clear-cut snow (NDSI > NEAR_CLOUD_NDSI) counts;
      a doubtful pixel there is called cloud (not seen), not bare.
    - Snow is about as bright in NIR as in green; murky (glacial-silt) water
      and haze over it pass NDSI but are dark in NIR, so snow also needs
      NIR / green > SNOW_NIR_GREEN."""
    with np.errstate(divide="ignore", invalid="ignore"):
        ndsi = (green - swir) / (green + swir)
    ndsi = np.nan_to_num(ndsi, nan=-1.0)
    spectral = (ndsi > NDSI_SNOW) & (
        (green > GREEN_SNOW) | ((scl == SCL_DARK) & (green > GREEN_SNOW_SHADOW))
    )
    if nir is not None:
        with np.errstate(divide="ignore", invalid="ignore"):
            spectral &= np.nan_to_num(nir / green, nan=0.0) > SNOW_NIR_GREEN
    valid = ~np.isin(scl, (SCL_NODATA, SCL_SATURATED))
    flagged = np.isin(scl, (SCL_CLOUD_SHADOW, SCL_CLOUD_MED, SCL_CLOUD_HIGH, SCL_CIRRUS))
    mostly_cloudy = valid.any() and flagged[valid].mean() > RESCUE_MAX_CLOUD
    rescue = (~mostly_cloudy & np.isin(scl, (SCL_CLOUD_MED, SCL_CIRRUS))
              & (ndsi > NDSI_RESCUE) & (swir < SWIR_RESCUE) & spectral)
    cloud = flagged & ~rescue
    sky = np.isin(scl, (SCL_CLOUD_MED, SCL_CLOUD_HIGH, SCL_CIRRUS)) & ~rescue
    cloud |= _grow(sky, CLOUD_BUFFER_PX)
    cloud |= _grow(cloud, NEAR_CLOUD_PX) & spectral & (ndsi < NEAR_CLOUD_NDSI)
    snow = spectral & (scl != SCL_WATER) & ~cloud
    out = np.full(scl.shape, CLEAR_BARE, dtype=np.uint8)
    out[snow] = CLEAR_SNOW
    out[cloud] = CLOUD
    out[~valid] = NODATA
    return out


def _grow(mask: np.ndarray, px: int) -> np.ndarray:
    """Dilate a boolean mask by px pixels (city-block distance); a 1-D
    array is treated as one row."""
    if px <= 0 or not mask.any():
        return mask.copy()
    m = np.atleast_2d(mask)
    out = m.copy()
    for _ in range(px):
        grown = out.copy()
        grown[1:] |= out[:-1]
        grown[:-1] |= out[1:]
        grown[:, 1:] |= out[:, :-1]
        grown[:, :-1] |= out[:, 1:]
        out = grown
    return out.reshape(mask.shape)


# ----------------------------------------------------------------- grid


@dataclasses.dataclass(frozen=True)
class Grid:
    """A north-up UTM grid covering the catchment."""
    epsg: int
    west: float
    north: float
    width: int
    height: int
    res: float = RESOLUTION_M

    @property
    def bounds(self) -> tuple[float, float, float, float]:
        return (self.west, self.north - self.height * self.res,
                self.west + self.width * self.res, self.north)

    @property
    def transform(self):
        from affine import Affine
        return Affine(self.res, 0.0, self.west, 0.0, -self.res, self.north)

    @property
    def pixel_km2(self) -> float:
        return self.res * self.res / 1e6

    def key(self) -> str:
        return f"{self.epsg}_{self.west:.0f}_{self.north:.0f}_{self.width}x{self.height}_{self.res:g}"


def utm_epsg(lon: float, lat: float) -> int:
    zone = int((lon + 180) // 6) + 1
    return (32600 if lat >= 0 else 32700) + zone


def make_grid(polygon, res: float = RESOLUTION_M, epsg: Optional[int] = None) -> tuple[Grid, object]:
    """Grid snapped to multiples of res (Sentinel-2's own pixel edges), plus
    the polygon in grid coordinates."""
    import shapely
    from pyproj import Transformer

    c = polygon.centroid
    epsg = epsg or utm_epsg(c.x, c.y)
    tr = Transformer.from_crs(4326, epsg, always_xy=True)
    poly_utm = shapely.transform(polygon, lambda xy: np.column_stack(tr.transform(xy[:, 0], xy[:, 1])))
    minx, miny, maxx, maxy = poly_utm.bounds
    west = math.floor(minx / res) * res - res
    north = math.ceil(maxy / res) * res + res
    east = math.ceil(maxx / res) * res + res
    south = math.floor(miny / res) * res - res
    return Grid(epsg, west, north, int(round((east - west) / res)), int(round((north - south) / res)), res), poly_utm


def polygon_mask(grid: Grid, poly_utm) -> np.ndarray:
    from rasterio.features import geometry_mask
    return geometry_mask([poly_utm], out_shape=(grid.height, grid.width),
                         transform=grid.transform, invert=True)


# ----------------------------------------------------------------- network


def _request(url: str, data: Optional[bytes] = None, headers: Optional[dict] = None,
             timeout: float = 60.0, retries: int = 3) -> bytes:
    hdrs = {"User-Agent": USER_AGENT}
    hdrs.update(headers or {})
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=hdrs)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            last = RuntimeError(f"{e.code} from {url}: {e.read()[:300]!r}")
            if e.code < 500 and e.code != 429:
                break
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = RuntimeError(f"{url}: {e}")
        if attempt < retries:
            time.sleep(2 ** attempt)
    assert last is not None
    raise last


class _Token:
    """Planetary Computer SAS token (anonymous, valid ~1 h)."""
    def __init__(self):
        self.value, self.expires = "", 0.0

    def get(self) -> str:
        if time.time() > self.expires - 300:
            body = json.loads(_request(SAS_TOKEN_URL))
            self.value = body["token"]
            exp = body.get("msft:expiry")
            try:
                self.expires = dt.datetime.fromisoformat(exp.replace("Z", "+00:00")).timestamp()
            except Exception:
                self.expires = time.time() + 1800
        return self.value


_token = _Token()


def search_scenes(polygon, start: dt.date, end: dt.date) -> list[dict]:
    """Sentinel-2 L2A items over the polygon between start and end (inclusive),
    newest first. Where Planetary Computer holds both the original and a
    reprocessed copy of a scene, only the newest processing is kept."""
    from shapely.geometry import mapping
    body = {
        "collections": [COLLECTION],
        "intersects": mapping(polygon.envelope),
        "datetime": f"{start.isoformat()}T00:00:00Z/{end.isoformat()}T23:59:59Z",
        "limit": 200,
        "sortby": [{"field": "datetime", "direction": "desc"}],
    }
    items: list[dict] = []
    url, data = STAC_SEARCH, json.dumps(body).encode()
    while url:
        page = json.loads(_request(url, data=data, headers={"Content-Type": "application/json"}))
        items += page.get("features", [])
        nxt = next((l for l in page.get("links", []) if l.get("rel") == "next"), None)
        if not nxt or len(items) > 2000:
            break
        url = nxt["href"]
        data = json.dumps(nxt["body"]).encode() if nxt.get("body") else None
    newest: dict[tuple, dict] = {}
    for it in items:
        p = it["properties"]
        k = (p["datetime"], p.get("s2:mgrs_tile") or it["id"].split("_")[5])
        if k not in newest or it["id"] > newest[k]["id"]:  # ids end in the processing time
            newest[k] = it
    return sorted(newest.values(), key=lambda it: it["properties"]["datetime"], reverse=True)


def scene_date(item: dict) -> dt.date:
    return dt.date.fromisoformat(item["properties"]["datetime"][:10])


def _gdal_env():
    import rasterio
    env = {"GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR", "GDAL_HTTP_MAX_RETRY": "3",
           "GDAL_HTTP_RETRY_DELAY": "1", "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif"}
    for var in ("CURL_CA_BUNDLE", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
        if os.environ.get(var):
            env["CURL_CA_BUNDLE"] = os.environ[var]
            break
    return rasterio.Env(**env)


def read_band(href: str, grid: Grid, resampling: str) -> np.ndarray:
    """Read one COG asset onto the grid (warping/resampling as needed);
    pixels off the scene come back 0."""
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.vrt import WarpedVRT
    sep = "&" if "?" in href else "?"
    with rasterio.open(f"{href}{sep}{_token.get()}") as src:
        with WarpedVRT(src, crs=f"EPSG:{grid.epsg}", transform=grid.transform,
                       width=grid.width, height=grid.height, nodata=0,
                       resampling=getattr(Resampling, resampling)) as vrt:
            return vrt.read(1)


def read_scene(item: dict, grid: Grid) -> np.ndarray:
    """Classification map (NODATA/CLEAR_BARE/CLEAR_SNOW/CLOUD) of one item."""
    a = item["assets"]
    pb = item["properties"].get("s2:processing_baseline")
    with _gdal_env():
        scl = read_band(a["SCL"]["href"], grid, "nearest")
        if not (scl > 0).any():
            return np.zeros(scl.shape, np.uint8)
        green_dn = read_band(a["B03"]["href"], grid, "average")
        swir_dn = read_band(a["B11"]["href"], grid, "bilinear")
        nir_dn = read_band(a["B8A"]["href"], grid, "bilinear")
    missing = (green_dn == 0) | (swir_dn == 0) | (nir_dn == 0)
    scl = np.where(missing, SCL_NODATA, scl).astype(scl.dtype)  # no buffer from off-scene edges
    cls = classify(reflectance(green_dn, pb), reflectance(swir_dn, pb), scl, reflectance(nir_dn, pb))
    return cls


def merge_tiles(maps: Iterable[np.ndarray]) -> np.ndarray:
    """Combine same-pass scenes from neighbouring tiles: take any valid pixel,
    preferring a clear look over a cloudy one."""
    out = None
    for m in maps:
        if out is None:
            out = m.copy()
            continue
        better = (out == NODATA) | ((out == CLOUD) & np.isin(m, (CLEAR_BARE, CLEAR_SNOW)))
        out[better] = m[better]
    return out


def fetch_dem(grid: Grid, cache_dir: Optional[str] = None) -> np.ndarray:
    """3DEP elevation (m) on the grid; NaN where missing."""
    path = os.path.join(cache_dir, f"dem_{grid.key()}.tif") if cache_dir else None
    if path and os.path.isfile(path):
        content = open(path, "rb").read()
    else:
        w, s, e, n = grid.bounds
        params = {"bbox": f"{w},{s},{e},{n}", "bboxSR": grid.epsg, "imageSR": grid.epsg,
                  "size": f"{grid.width},{grid.height}", "format": "tiff", "pixelType": "F32",
                  "noData": "-9999", "interpolation": "RSP_BilinearInterpolation", "f": "image"}
        content = _request(USGS_3DEP_URL + "?" + urllib.parse.urlencode(params), timeout=120)
        if path:
            os.makedirs(cache_dir, exist_ok=True)
            with open(path, "wb") as f:
                f.write(content)
    from rasterio.io import MemoryFile
    with MemoryFile(content) as mf, mf.open() as src:
        dem = src.read(1).astype(np.float32)
    if dem.shape != (grid.height, grid.width):
        raise RuntimeError(f"3DEP returned {dem.shape}, wanted {(grid.height, grid.width)}")
    dem[dem < -1000] = np.nan
    return dem



# ----------------------------------------------------------------- results


@dataclasses.dataclass
class SnowCover:
    date: str                    # the date asked about
    snow_fraction: Optional[float]   # of the visible catchment
    clear_fraction: float        # how much of the catchment was seen
    snow_area_km2: Optional[float]
    area_km2: float
    observed_from: Optional[str]     # oldest look used
    observed_to: Optional[str]       # newest look used
    scenes: list[dict]           # per acquisition date: date, clear, snow
    bands: list[dict]            # per elevation band
    snowline_m: Optional[float]
    source: str = "Sentinel-2 L2A (Microsoft Planetary Computer)"
    image: Optional[str] = None
    note: Optional[str] = None   # caveat for the reader, e.g. winter


    def to_dict(self) -> dict:
        return dataclasses.asdict(self)

    def summary_short(self) -> str:
        if self.snow_fraction is None:
            return "no clear view"
        line = f", snow line {self.snowline_m:.0f} m" if self.snowline_m is not None else ""
        return f"snow {self.snow_fraction * 100:.0f}%{line}"

    def summary(self) -> str:
        if self.snow_fraction is None:
            return f"No clear Sentinel-2 view of the area in the {len(self.scenes)} passes checked before {self.date}."
        when = self.observed_to if self.observed_from == self.observed_to else f"{self.observed_from} to {self.observed_to}"
        s = (f"Snow covers {self.snow_fraction * 100:.0f}% of the area "
             f"({self.snow_area_km2:.2f} of {self.area_km2:.2f} km²), seen {when}")
        if self.clear_fraction < 0.95:
            s += f"; {100 - self.clear_fraction * 100:.0f}% hidden by cloud"
        s += "."
        if self.snowline_m is not None:
            s += f" Snow line about {self.snowline_m:.0f} m."
        if self.note:
            s += f" {self.note}"
        return s


def band_stats(state: np.ndarray, inside: np.ndarray, dem: Optional[np.ndarray],
               band_m: float, pixel_km2: float) -> list[dict]:
    if dem is None:
        return []
    ok = inside & np.isfinite(dem)
    if not ok.any():
        return []
    lo = math.floor(np.nanmin(dem[ok]) / band_m) * band_m
    hi = math.ceil(np.nanmax(dem[ok]) / band_m) * band_m
    bands = []
    for b0 in np.arange(lo, max(hi, lo + band_m), band_m):
        sel = ok & (dem >= b0) & (dem < b0 + band_m)
        n = int(sel.sum())
        if not n:
            continue
        clear = int((sel & np.isin(state, (CLEAR_BARE, CLEAR_SNOW))).sum())
        snow = int((sel & (state == CLEAR_SNOW)).sum())
        bands.append({"lo_m": float(b0), "hi_m": float(b0 + band_m),
                      "area_km2": round(n * pixel_km2, 3),
                      "clear_fraction": round(clear / n, 3),
                      "snow_fraction": round(snow / clear, 3) if clear else None})
    return bands


def snowline(bands: list[dict], min_clear: float = 0.3, threshold: float = 0.5) -> Optional[float]:
    """Lowest elevation above which every (visible) band is mostly snow.
    None when the top band is mostly bare (no snow line in the catchment)."""
    seen = [b for b in bands if b["snow_fraction"] is not None and b["clear_fraction"] >= min_clear]
    if not seen or seen[-1]["snow_fraction"] < threshold:
        return None
    line = seen[-1]["lo_m"]
    for b in reversed(seen[:-1]):
        if b["snow_fraction"] < threshold:
            break
        line = b["lo_m"]
    return line


def _summarise(date: str, state: np.ndarray, inside: np.ndarray, dem, band_m: float,
               grid: Grid, scenes: list[dict], obs_dates: list[str]) -> SnowCover:
    n = int(inside.sum())
    clear = int((inside & np.isin(state, (CLEAR_BARE, CLEAR_SNOW))).sum())
    snow = int((inside & (state == CLEAR_SNOW)).sum())
    bands = band_stats(state, inside, dem, band_m, grid.pixel_km2)
    return SnowCover(
        date=date,
        snow_fraction=round(snow / clear, 4) if clear else None,
        clear_fraction=round(clear / n, 4) if n else 0.0,
        snow_area_km2=round(snow * grid.pixel_km2, 3) if clear else None,
        area_km2=round(n * grid.pixel_km2, 3),
        observed_from=min(obs_dates) if obs_dates else None,
        observed_to=max(obs_dates) if obs_dates else None,
        scenes=scenes, bands=bands, snowline_m=snowline(bands), note=season_note(date),
    )


WINTER_NOTE = ("Winter: low sun leaves steep slopes in shadow and forest hides snow on the ground, "
               "so treat this as a minimum.")


def season_note(date: str) -> Optional[str]:
    """Sentinel-2 snow mapping is reliable from spring to autumn; from
    November to February the sun is too low over steep Cascade terrain."""
    return WINTER_NOTE if int(date[5:7]) in (11, 12, 1, 2) else None


def _group_by_date(items: list[dict], target: Optional[dt.date] = None) -> list[tuple[dt.date, list[dict]]]:
    """Scenes grouped by acquisition date: newest first, or closest to
    target first (earlier wins a tie) when target is given."""
    groups: dict[dt.date, list[dict]] = {}
    for it in items:
        groups.setdefault(scene_date(it), []).append(it)
    if target is None:
        return sorted(groups.items(), reverse=True)
    return sorted(groups.items(), key=lambda kv: (abs((kv[0] - target).days), kv[0] > target))


class _SceneCache:
    """Classification maps on disk, keyed by grid and item id, so series and
    repeated lookups don't refetch."""
    def __init__(self, cache_dir: Optional[str], grid: Grid):
        self.dir = os.path.join(cache_dir, f"v{CLASSIFIER_VERSION}_{grid.key()}") if cache_dir else None
        if self.dir:
            os.makedirs(self.dir, exist_ok=True)

    def get(self, item: dict, grid: Grid) -> np.ndarray:
        path = os.path.join(self.dir, f"{item['id']}.npy") if self.dir else None
        if path and os.path.isfile(path):
            return np.load(path)
        m = read_scene(item, grid)
        if path:
            tmp = f"{path[:-4]}.{os.getpid()}.part.npy"
            np.save(tmp, m)
            os.replace(tmp, path)
        return m


def _date_state(group: list[dict], grid: Grid, cache: _SceneCache) -> np.ndarray:
    return merge_tiles(cache.get(it, grid) for it in group)


def snow_cover(polygon, date: dt.date | str | None = None, lookback_days: int = DEFAULT_LOOKBACK_DAYS,
               max_dates: int = DEFAULT_MAX_DATES, band_m: float = DEFAULT_BAND_M,
               cache_dir: Optional[str] = "output/snowcover", image_path: Optional[str] = None,
               res: float = RESOLUTION_M, after_days: int = 0) -> SnowCover:
    """Snow cover of the polygon (lon/lat shapely Polygon) as of date
    (default today): a composite of the most recent clear look at each
    pixel within lookback_days before it.

    With after_days > 0 the window also runs that many days past date (never
    past today) and each pixel takes the clear look closest to date, before
    or after: for "what did it look like around the day we went"."""
    date = _as_date(date)
    end = min(date + dt.timedelta(days=max(0, after_days)), dt.date.today()) if after_days > 0 else date
    grid, poly_utm = make_grid(polygon, res)
    inside = polygon_mask(grid, poly_utm)
    items = [it for it in search_scenes(polygon, date - dt.timedelta(days=lookback_days), end)
             if (it["properties"].get("eo:cloud_cover") or 0) < SKIP_TILE_CLOUD_PCT]
    cache = _SceneCache(cache_dir, grid)
    state = np.zeros((grid.height, grid.width), np.uint8)
    scenes, used = [], []
    n_inside = int(inside.sum()) or 1

    def load(group):
        try:
            return _date_state(group, grid, cache)
        except Exception as e:  # a bad scene shouldn't sink the composite
            log.warning("scene %s unreadable: %s", scene_date(group[0]), e)
            return None

    groups = _group_by_date(items, date if end > date else None)[:max_dates]
    with ThreadPoolExecutor(4) as pool:
        maps = pool.map(load, (g for _, g in groups))  # lazily, best first
        _composite(groups, maps, inside, state, scenes, used, n_inside)
    dem = _try_dem(grid, cache_dir)
    res_ = _summarise(date.isoformat(), state, inside, dem, band_m, grid, scenes, used)
    if image_path:
        res_.image = render(state, inside, dem, image_path,
                            label=f"{date.isoformat()}  ·  {res_.summary_short()}")
    return res_


def _composite(groups, maps, inside, state, scenes, used, n_inside) -> bool:
    """Fill state from the first clear look per pixel, in group order (newest,
    or closest to the date); True once the polygon is (nearly) all seen."""
    for (d, _), m in zip(groups, maps):
        if m is None:
            continue
        clear_now = inside & np.isin(m, (CLEAR_BARE, CLEAR_SNOW))
        scenes.append(_scene_stats(d, m, inside))
        fill = clear_now & ~np.isin(state, (CLEAR_BARE, CLEAR_SNOW))
        if fill.any():
            state[fill] = m[fill]
            used.append(d.isoformat())
        state[inside & (state == NODATA) & (m == CLOUD)] = CLOUD
        if (inside & np.isin(state, (CLEAR_BARE, CLEAR_SNOW))).sum() / n_inside >= COMPOSITE_TARGET:
            return True
    return False


def snow_series(polygon, start: dt.date | str, end: dt.date | str, min_clear: float = DEFAULT_MIN_CLEAR,
                band_m: float = DEFAULT_BAND_M, cache_dir: Optional[str] = "output/snowcover",
                res: float = RESOLUTION_M, workers: int = 8) -> list[SnowCover]:
    """Snow cover on every Sentinel-2 pass between start and end where at
    least min_clear of the catchment was visible, oldest first. No
    compositing: each entry is one day's look."""
    start, end = _as_date(start), _as_date(end)
    grid, poly_utm = make_grid(polygon, res)
    inside = polygon_mask(grid, poly_utm)
    cache = _SceneCache(cache_dir, grid)
    items = [it for it in search_scenes(polygon, start, end)
             if (it["properties"].get("eo:cloud_cover") or 0) < SKIP_TILE_CLOUD_PCT]
    dem = _try_dem(grid, cache_dir)
    groups = list(reversed(_group_by_date(items)))

    def load(group):
        try:
            return _date_state(group, grid, cache)
        except Exception as e:
            log.warning("scene %s unreadable: %s", scene_date(group[0]), e)
            return None

    with ThreadPoolExecutor(workers) as pool:  # GDAL reads release the GIL
        maps = list(pool.map(load, (g for _, g in groups)))
    out = []
    for (d, _), m in zip(groups, maps):
        if m is None:
            continue
        st = _scene_stats(d, m, inside)
        if st["clear"] < min_clear:
            continue
        out.append(_summarise(d.isoformat(), m, inside, dem, band_m, grid, [st], [d.isoformat()]))
    return out


def _scene_stats(d: dt.date, m: np.ndarray, inside: np.ndarray) -> dict:
    n = int(inside.sum()) or 1
    clear = int((inside & np.isin(m, (CLEAR_BARE, CLEAR_SNOW))).sum())
    snow = int((inside & (m == CLEAR_SNOW)).sum())
    return {"date": d.isoformat(), "clear": round(clear / n, 3),
            "snow": round(snow / clear, 3) if clear else None}


def _try_dem(grid: Grid, cache_dir: Optional[str]) -> Optional[np.ndarray]:
    try:
        return fetch_dem(grid, cache_dir)
    except Exception as e:  # bands are a bonus; the snow fraction stands without them
        log.warning("3DEP DEM unavailable, no elevation bands: %s", e)
        return None


def _as_date(d) -> dt.date:
    if d is None:
        return dt.date.today()
    if isinstance(d, dt.date):
        return d
    return dt.date.fromisoformat(str(d))


# ----------------------------------------------------------------- picture


def render(state: np.ndarray, inside: np.ndarray, dem: Optional[np.ndarray], path: str,
           label: Optional[str] = None, scale: int = 4) -> str:
    """PNG of the composite: hillshade, snow in white-blue, bare ground in
    brown, cloud hatched grey, outside the catchment dimmed."""
    from PIL import Image
    h, w = state.shape
    if dem is not None and np.isfinite(dem).any():
        z = np.where(np.isfinite(dem), dem, np.nanmean(dem))
        gy, gx = np.gradient(z, RESOLUTION_M)
        slope = np.arctan(np.hypot(gx, gy))
        aspect = np.arctan2(-gx, gy)
        az, alt = math.radians(315), math.radians(45)
        shade = np.sin(alt) * np.cos(slope) + np.cos(alt) * np.sin(slope) * np.cos(az - aspect)
        shade = np.clip(0.35 + 0.65 * shade, 0, 1)
    else:
        shade = np.ones((h, w))
    rgb = np.zeros((h, w, 3), np.float32)
    colours = {NODATA: (0.55, 0.55, 0.55), CLEAR_BARE: (0.55, 0.47, 0.33),
               CLEAR_SNOW: (0.92, 0.96, 1.0), CLOUD: (0.75, 0.75, 0.78)}
    for k, c in colours.items():
        rgb[state == k] = c
    rgb *= shade[..., None]
    yy, xx = np.mgrid[0:h, 0:w]
    hatch = (state == CLOUD) & (((xx + yy) % 4) == 0)
    rgb[hatch] = (0.35, 0.35, 0.4)
    rgb[~inside] = 0.25 + 0.3 * shade[~inside][..., None]
    img = Image.fromarray((np.clip(rgb, 0, 1) * 255).astype(np.uint8))
    img = img.resize((w * scale, h * scale), Image.NEAREST)
    if label:
        img = add_label_bar(img, label)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    img.save(path)
    return path


def add_label_bar(img, text: str, height: int = 28):
    """The image with a black bar along the bottom carrying text."""
    from PIL import Image, ImageDraw, ImageFont
    out = Image.new("RGB", (img.width, img.height + height), (0, 0, 0))
    out.paste(img.convert("RGB"), (0, 0))
    try:
        font = ImageFont.load_default(size=16)
    except TypeError:  # Pillow < 10.1
        font = ImageFont.load_default()
    ImageDraw.Draw(out).text((8, img.height + height // 2), text, fill=(255, 255, 255), font=font, anchor="lm")
    return out


# ----------------------------------------------------------------- area around a point

SQ_MI_KM2 = 2.589988
DEFAULT_AREA_MI2 = 5.0
DEFAULT_AROUND_DAYS = 15


def square_around(lat: float, lon: float, area_mi2: float = DEFAULT_AREA_MI2):
    """A lon/lat square of area_mi2 square miles centred on the point."""
    from shapely.geometry import box
    half_km = math.sqrt(area_mi2 * SQ_MI_KM2) / 2
    dlat = half_km / 111.32
    dlon = half_km / (111.32 * math.cos(math.radians(lat)))
    return box(lon - dlon, lat - dlat, lon + dlon, lat + dlat)


def snow_around(lat: float, lon: float, date: dt.date | str | None = None,
                area_mi2: float = DEFAULT_AREA_MI2, days: int = DEFAULT_AROUND_DAYS, **kw) -> SnowCover:
    """Snow cover of a square of area_mi2 (default 5 sq mi) around a canyon,
    from the clear Sentinel-2 looks closest to date (up to `days` either side;
    default today, so the latest looks). Needs no catchment."""
    return snow_cover(square_around(lat, lon, area_mi2), date, lookback_days=days, after_days=days, **kw)


# ----------------------------------------------------------------- CLI


def load_polygon(path: str):
    from shapely.geometry import shape
    with open(path) as f:
        data = json.load(f)
    feats = data["features"] if data.get("type") == "FeatureCollection" else [data]
    geoms = [shape(f.get("geometry", f)) for f in feats]
    return max(geoms, key=lambda g: g.area)


def polygon_hash(polygon) -> str:
    return hashlib.sha1(polygon.wkb).hexdigest()[:10]


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Catchment snow cover from Sentinel-2 (any date since 2017).")
    p.add_argument("lat", type=float, nargs="?")
    p.add_argument("lon", type=float, nargs="?")
    p.add_argument("--geojson", help="Catchment polygon instead of delineating from lat/lon")
    p.add_argument("--around", type=float, metavar="SQ_MI", nargs="?", const=DEFAULT_AREA_MI2,
                   help=f"Use a square of this many sq mi around lat/lon instead of the catchment "
                        f"(default {DEFAULT_AREA_MI2:g}), and the clear looks closest to --date either side")
    p.add_argument("--date", help="As-of date, YYYY-MM-DD (default today)")
    p.add_argument("--lookback", type=int, default=DEFAULT_LOOKBACK_DAYS, help="Days to look back for clear views")
    p.add_argument("--series", nargs=2, metavar=("START", "END"), help="Every clear pass between two dates")
    p.add_argument("--band-m", type=float, default=DEFAULT_BAND_M, help="Elevation band height (m)")
    p.add_argument("--image", help="Write a PNG of the composite here")
    p.add_argument("--json", action="store_true", help="Print full JSON")
    p.add_argument("--cache-dir", default="output/snowcover")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    after = 0
    if args.geojson:
        polygon = load_polygon(args.geojson)
    elif args.around and args.lat is not None and args.lon is not None:
        polygon = square_around(args.lat, args.lon, args.around)
        after = args.lookback
    elif args.lat is not None and args.lon is not None:
        import asyncio
        import catchment
        polygon = asyncio.run(catchment.delineate(args.lat, args.lon)).polygon
    else:
        p.error("give lat lon or --geojson")

    if args.series:
        series = snow_series(polygon, *args.series, band_m=args.band_m, cache_dir=args.cache_dir)
        if args.json:
            print(json.dumps([s.to_dict() for s in series], indent=1))
        else:
            for s in series:
                print(f"{s.date}  snow {s.snow_fraction * 100:5.1f}%  clear {s.clear_fraction * 100:5.1f}%  "
                      f"line {'' if s.snowline_m is None else '%.0f m' % s.snowline_m}")
        return 0
    res = snow_cover(polygon, args.date, lookback_days=args.lookback, band_m=args.band_m,
                     cache_dir=args.cache_dir, image_path=args.image, after_days=after)
    if args.json:
        print(json.dumps(res.to_dict(), indent=1))
    else:
        print(res.summary())
        for b in res.bands:
            sf = "  n/a" if b["snow_fraction"] is None else f"{b['snow_fraction'] * 100:4.0f}%"
            print(f"  {b['lo_m']:5.0f}-{b['hi_m']:5.0f} m  {b['area_km2']:6.2f} km²  snow {sf}  "
                  f"(clear {b['clear_fraction'] * 100:.0f}%)")
        if res.image:
            print(f"wrote {res.image}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
