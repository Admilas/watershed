<p align="center">
  <img src="static/logo.svg" width=120>
  <h1>Canyon Flow</h1>
</p>

Canyon Flow works out the catchment above any point in the US and estimates how much water is flowing through it now and over the next few days. Give it a canyon's coordinates (or its RopeWiki name) and it returns:

- the **catchment** as KML and GeoJSON, ready to load into [CalTopo](https://caltopo.com/) or other mapping tools,
- a **flow report**: estimated flow in cfs, a range, trend, confidence, and a forecast, and
- a **condition report**: weather warnings, past and coming rain and snow over the catchment, freezing level, nearby snowpack, and what RopeWiki says about flow.

The flow model is calibrated on gauged creeks in the Washington Cascades. It runs anywhere in the US, but its error figures are only measured for western Washington.

---

# Part 1: How to use it

## 1. Install

You need Python 3.10 or newer. Use a virtual environment: some system Python installs ship a `setuptools` that can't build `simplekml`.

```bash
git clone https://github.com/Admilas/watershed.git
cd watershed
python3 -m venv venv
source venv/bin/activate            # Windows: venv\Scripts\activate
pip install -U pip setuptools wheel
pip install -r requirements.txt
```

No API keys are needed. Every data source is a free public service.

## 2. Run the web app

```bash
python server.py                     # http://localhost:8080
python server.py --host 127.0.0.1 --port 9000
python server.py --host ::           # IPv6 (and IPv4 on most systems)
```

Open <http://localhost:8080>. `HOST` and `PORT` environment variables work too.

## 3. Get a catchment, flow report and condition report

1. In **Coordinates or RopeWiki canyon**, enter `lat, lon` in decimal degrees (for example `47.4448, -121.6968` for Twin Falls), type a canyon name and pick it from the RopeWiki suggestions, or click the map. `?lat=..&lon=..&name=..` in the URL fills the form, so a link can open straight onto a canyon.
2. Open **Options** if you want to change anything:

   | Option | What it does | Default |
   | --- | --- | --- |
   | Name | Label used on the map and in file names | blank |
   | Elevation data | USGS 3DEP `10 m` (sharper) or `30 m` (faster) | 10 m |
   | Snap to stream | Move the point to the nearest stream cell before tracing the catchment | on |
   | Starting box | Half-width of the DEM box fetched around the point (grows automatically if the catchment is clipped) | 0.05° |
   | Flow & conditions | Produce the flow and condition reports | on |
   | Gauge search | How far to look for USGS gauges to scale from | 25 km |
   | Area exponent | The `b` in `flow × (area ratio)^b`; 1.2 is the calibrated value | 1.2 |
   | History | Days of recent gauge and weather data to pull | 7 days |
   | Satellite snow | Count snow in Sentinel-2 imagery over a square around the canyon | on |
   | Snow area | Size of that square | 5 sq mi |
   | Snow date | Date to look at; each pixel uses the clear look closest to it, up to 15 days either side | today |

3. Press **Get report**. Progress streams into the log box while the DEM downloads and data sources are queried (usually under a minute).
4. Read the results:
   - **Catchment**: drawn on the map, with area, elevation range, and the KML and GeoJSON files (and an "Open in CalTopo" link, which works when the server is reachable from the internet).
   - **Snow around the canyon**: share of the square under snow, when it was imaged, how much was hidden by cloud, snow line, snow by elevation band, and a map.
   - **Flow report**: estimated flow now, range across donor gauges, trend, confidence with its typical error, the NWS / National Water Model forecast scaled to the canyon, and the rain-driven forecast for the next few days.
   - **Condition report**: warning flags (NWS alerts, heavy rain, rain on snow), rain in the last and next 24 h / 72 h / 7 days, freezing level against the catchment's elevation, SNOTEL snowpack, satellite snow cover over the catchment (Sentinel-2: percent covered, snow line, per-elevation table and map), and RopeWiki flow notes.
5. Use **Report (Markdown)** to save the report.

The same run is available as an API: `POST /api/run` with JSON such as `{"lat": 47.5157, "lon": -121.454, "name": "Dingford Creek"}` streams one JSON object per line, `{"log": ...}` while working and then `{"result": ...}` with the catchment, file links and both reports.

## 4. Use it from Python or the shell

Catchment only:

```bash
python catchment.py 47.4448 -121.6968 --output twin-falls.geojson
python catchment.py 47.4448 -121.6968 --dem USGS10m --no-snap
```

```python
import asyncio, catchment
result = asyncio.run(catchment.delineate(47.4448, -121.6968))
result.area_km2, result.elev_mean_m, result.polygon
```

Full flow and condition report for a point:

```python
from flow.ingest import report_for_point
rep = report_for_point(47.4448, -121.6968, name="Twin Falls")
```

Results are cached under `output/cache/` (keyed by point, DEM, snap and box size), so repeating a canyon skips the DEM download.

## 5. Pull and store data for a list of canyons

`flow/ingest.py` fetches every source for the canyons in `flow/canyons.json` (Twin Falls, Wallace Falls and Dingford Creek to start) and stores it in SQLite at `data/flow.db`, with raw responses gzipped under `data/raw/`.

```bash
python -m flow.ingest                                  # all canyons, last 7 days
python -m flow.ingest --canyon dingford-creek-wa --days 30
python -m flow.ingest --history-start 2025-10-01       # also pull reanalysis weather
python -m flow.ingest --gauge-radius-km 40 --no-catchment -v
```

Forecasts are stored per issue time, so running this on a schedule (cron or a systemd timer) builds the record needed to score forecast skill later. To add a canyon, add an entry to `flow/canyons.json` with an `id`, `name`, `approx_lat`/`approx_lon`, and optionally a `ropewiki_title` and `gauge_hints`.

## 6. Re-calibrate the flow model

The tuned settings ship in `flow/calibration/params.json`, so you only need this to retrain or extend the model. Gauge and weather data are cached in `flow/calibration/`, so `tune`, `score` and the rain model run offline.

```bash
python -m flow.calibrate fetch      # gauge list + daily flows from USGS (network, a few minutes)
python -m flow.calibrate tune       # backtest + grid search; writes params.json and REPORT.md
python -m flow.calibrate score      # backtest the current params, print a per-creek table
python -m flow.calibrate rain       # test rain terms in the gauge scaling (needs weather below)
```

## 7. Retrain the rain-driven forecast

```bash
python -m flow.weather_history      # basins (USGS NLDI) + daily basin weather (Open-Meteo archive); ~20 min, resumable
python -m flow.elevbands fetch      # elevation bands for each basin from the 3DEP DEM
python -m flow.rainmodel train      # fit the forecast model; writes flow/calibration/rainmodel.json
python -m flow.rainmodel compare    # backtest snow settings (bands vs one temperature, melt rates) side by side
```

The weather fetch stays under Open-Meteo's free hourly limit and caches raw responses in `data/openmeteo_archive/`, so an interrupted run picks up where it stopped.

## 8. Run the tests

```bash
pip install -r requirements-dev.txt
python -m pytest tests
```

Tests use a synthetic DEM and canned API responses, so they run offline.

## 9. Deploy

**Docker**

```bash
docker build -t canyon-flow .
docker run -p 8080:8080 canyon-flow
```

**Fly.io**: `fly launch --no-deploy` once to create your own app (the name in `fly.toml` is `canyon-flow`; change it if that is taken), then `fly deploy`. Configured for the `sea` region with 1 GB memory.

**systemd user service**: the included `canyon-flow.service` assumes the repo is at `~/canyon-flow` with a venv at `~/canyon-flow/venv`.

```bash
mkdir -p ~/.config/systemd/user
cp canyon-flow.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now canyon-flow
journalctl --user -u canyon-flow -f    # logs
```

---

# Part 2: Technical details

## Layout

| Path | Role |
| --- | --- |
| `server.py` | aiohttp web app: `POST /api/run` (streams progress, then the result), KML/GeoJSON output, RopeWiki search |
| `static/` | The page: `index.html`, `app.js` (map, RopeWiki typeahead, report rendering), `app.css` |
| `catchment.py` | DEM fetch, catchment delineation, area/elevation stats, clipping detection, per-point cache; also a CLI |
| `hydro.py` | The terrain engine: depression filling, flow direction, accumulation, upstream area (numba) |
| `snowcover.py` | Catchment snow cover for any date since 2017 from Sentinel-2 on Microsoft Planetary Computer: cloud-masked composite, per-elevation-band cover and snow line; used by the condition report. `snow_around(lat, lon, date)` does the same for a 5 sq mi square around a point using the clear looks closest to the date (the web app's "Snow around the canyon"). CLI `python snowcover.py LAT LON --date YYYY-MM-DD`, `--around 5`, or `--series START END` |
| `flow/snow_validation.py` | Compares satellite snow cover and the gauge model with dated trip reports; results in `flow/validation/snow/README.md` |
| `flow/ingest.py` | Pulls all data sources into SQLite; `report_for_point()` for one-off reports |
| `flow/sources/` | One module per source: `usgs`, `nwps`, `nws`, `openmeteo`, `snotel`, `ropewiki`, `geo` |
| `flow/report.py` | Builds the flow and condition reports from stored data |
| `flow/calibrate.py` | Backtests and tunes the gauge-transfer model |
| `flow/weather_history.py`, `flow/rainmodel.py` | Basin weather history and the rain-driven forecast |
| `flow/elevbands.py` | Elevation bands for rain vs snow and per-band snowpack |
| `flow/calibration/` | Cached training data, tuned `params.json`, `rainmodel.json`, and the write-ups `REPORT.md` and `RAINFALL.md` |
| `tests/` | pytest suite (offline) |

## Catchment delineation

1. A DEM box around the point is fetched from the [USGS 3DEP](https://www.usgs.gov/3d-elevation-program) ImageServer: `USGS10m` (1/3 arc-second) or `USGS30m` (1 arc-second).
2. `hydro.py` removes pits, depressions and flats in one pass with Priority-Flood + ε ([Barnes et al. 2014](https://arxiv.org/abs/1511.04463)): the DEM is flooded inward from its edges in elevation order, and any cell no higher than the cell that reached it is raised by the smallest possible step, so every cell drains to the edge and flats drain toward their spill point.
3. D8 flow direction is the steepest drop to one of the 8 neighbours, using the real cell size in metres. On a degree grid a cell is narrower east-west than north-south (about 0.68 as wide at 47° N), so this matters for which neighbour is steepest.
4. If snapping is on, the point moves to the nearest cell (in metres) draining at least 0.25 km², so a pin dropped beside a creek lands on it rather than on a gully next to it. Turn snapping off for a canyon smaller than that.
5. Every cell that drains to that point is collected and turned into a polygon (rasterio). Area comes from the cell count at that latitude; elevation stats from the DEM cells inside it.
6. If the polygon touches the edge of the box, it is clipped: the box is enlarged and the run repeats.

## Data sources

| Source | Used for |
| --- | --- |
| USGS Water Services | Active gauges near the canyon, drainage areas, 15-minute discharge and stage; daily flows for calibration |
| USGS NLDI | Upstream basin polygons for the calibration gauges |
| NOAA NWPS | Official river forecasts at gauges; National Water Model reach flow |
| NWS API | Gridded forecast (rain, snow, snow level) and active alerts |
| Open-Meteo | Hourly recent weather and 16-day forecast at points inside the catchment; ERA5 archive for training |
| NRCS SNOTEL | Snow water equivalent, depth, precipitation and temperature at nearby stations |
| Sentinel-2 L2A (Microsoft Planetary Computer) | Snow cover over the catchment: latest clear looks over the past 30 days, any date since 2017 |
| RopeWiki | Canyon coordinates, linked gauges, flow notes |

Each source runs on its own, so one failing doesn't stop the rest.

## Flow estimate: gauge transfer

The canyon is usually ungauged, so its flow is scaled from nearby gauged streams ("donors"):

```
Q_canyon = Q_gauge × (A_canyon / A_gauge) ^ b
```

- Gauges below dams, diversions, reservoirs or lakes are skipped (by name pattern and a list of known cases such as the Boxley Creek gauges fed by Chester Morse Lake seepage).
- Each candidate gets a score `|log10(area ratio)| + distance_km / dist_scale_km`; lower is better. Up to 3 donors are used, weighted by score relative to the best, and combined as a weighted geometric mean. The range is the spread of the donors' scaled flows.
- The NWS / National Water Model forecasts at the donors are scaled the same way.

**Calibration.** `flow/calibrate.py` treats each of 17 small gauged creeks (≤60 sq mi, no dam above) as if it were ungauged and predicts it day by day from the other gauges in a pool of 90 unregulated western Washington gauges, water years 2019–2026 (2018-10-01 to 2026-09-30). Flows under 1 cfs count as 1 cfs so creeks going dry don't swamp the score. A grid search over the settings gave:

| Setting | Before | Tuned |
| --- | --- | --- |
| exponent `b` | 0.85 | **1.2** (top of the UI slider) |
| `dist_scale_km` | 40 | **15** |
| same-basin bonus, elevation term, max donors | | no measurable gain; left at 0 / 0 / 3 |

| Typical error (median daily miss) | Before | Tuned | Held out (2-fold) |
| --- | --- | --- | --- |
| Median creek | ±40% | ±35% | ±37% |
| Whole year, average over creeks | ±61% | ±54% | ±60% |
| Summer (Jun–Oct) | ±91% | ±74% | ±79% |

Per-creek results are in [`flow/calibration/REPORT.md`](flow/calibration/REPORT.md).

**Confidence.** The backtest errors are regressed on the best donor's size mismatch and distance:

```
ln(typical error) ≈ -0.203 + 1.286 × |log10(area ratio)| + 0.405 × (distance_km / 10)
```

The report shows that predicted error (never below ±10%) and labels it high (≤25%), medium (≤50%), low (≤100%) or very low. Confidence drops a level when the donors disagree by 2x or more.

## Rain-driven forecast

`flow/rainmodel.py` predicts tomorrow's flow from today's flow and the rain and snowmelt reaching the ground over the basin, then rolls forward day by day.

- **Training weather**: daily precipitation and mean temperature from the Open-Meteo ERA5 / ERA5-Land archive, averaged over 1–3 points inside each gauge's NLDI basin, 2021-10-01 to 2026-09-30.
- **Rain vs snow by elevation**: each catchment is cut into 10 equal-area elevation bands from the USGS 3DEP DEM. The Open-Meteo temperature, which applies at the catchment's mean elevation, is shifted to each band at 6.5 °C/km. Precipitation is snow below 0.5 °C, and each band keeps its own degree-day snowpack (1 mm/°C/day melt). This replaced a single basin-wide temperature, which called a whole basin rain or snow.
- **Fit**: day-to-day change in log flow from the square root of rain on the next, current and previous day, snowmelt on the next and current day (separate terms, since melt arrives slowly and steadily), and how wet the creek already is; fitted by least absolute deviations (plain least squares chased the biggest storms and lost to "no change").
- **In the report**: today's gauge-transfer estimate is run through the Open-Meteo forecast over the canyon's catchment, starting from Open-Meteo snow depth.

Leave-one-creek-out scores on 17 creeks, using the weather that actually happened (so weather-forecast error is not included). "Rainy" is at least 10 mm over the days forecast; "near freezing" is rainy windows with daily mean temperature between −3 and 3 °C:

| Days ahead | Model | "No change" | Model, rainy | "No change", rainy | Model, near freezing | "No change", near freezing |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | ±8% | ±9% | ±20% | ±25% | ±16% | ±18% |
| 3 | ±19% | ±24% | ±30% | ±36% | ±29% | ±35% |
| 5 | ±26% | ±33% | ±35% | ±43% | ±38% | ±49% |

Elevation bands improved the 3-day error on near-freezing storms from ±32% to ±29%, and on rainy windows from ±32% to ±30%; on ordinary days the change is within noise. `python -m flow.rainmodel compare` reruns the comparison.

Adding rain terms to the gauge scaling itself (storm ratio, annual-precipitation ratio) helped in-sample but not on held-out creeks, so it isn't used. Details, including the elevation-band backtest (section 3), in [`flow/calibration/RAINFALL.md`](flow/calibration/RAINFALL.md).

## Known limits

- **RopeWiki blocks cloud servers.** It serves a Cloudflare challenge to datacenter IPs, so name search and RopeWiki flow notes only work when the app runs from a home connection. Everything else works from the cloud.
- **Starting snowpack is rough.** The forecast's starting snow comes from Open-Meteo snow depth and is put on every elevation band equally, which overstates snow in the lowest bands. The melt rate (1 mm/°C/day) is only loosely set: the best value differed between halves of the backtest.
- **Tiny creeks are far off.** With no gauge of similar size nearby, scaling from a much bigger gauge misses badly (Canyon Creek near Cedar Falls, 0.19 sq mi, is about 10x off). The confidence label will say "low" or "very low" in these cases.
- **Summer flows are the weakest.** Low flows depend on groundwater and snowmelt timing that area scaling doesn't capture (±74% typical in summer vs ±35% for the median creek over the year).
- **Calibrated for western Washington only.** Elsewhere the method still runs, but the error figures and the exponent are untested.
- **Reanalysis rain is coarse** (~10–25 km grid), too coarse to tell neighbouring small basins apart. Higher-resolution rain (HRRR, MRMS) is a possible next step.
