<p align="center">
  <img src="static/logo.svg" width=120>
  <h1>Canyon Flow</h1>
</p>

Canyon Flow tells you how much water is likely running through a canyon, now and over the next few days, and what the snow and weather around it look like. Give it a canyon's coordinates or its RopeWiki name and you get:

- **the catchment**: the area that drains into the canyon, drawn on a map and saved as KML and GeoJSON for [CalTopo](https://caltopo.com/) or Google Earth;
- **snow around the canyon**: how much of the 5 sq mi around it is under snow in satellite imagery, on the date you pick;
- **a flow report**: estimated flow in cfs with a range, trend, confidence, the likely RopeWiki waterflow rating, and a forecast;
- **a condition report**: weather warnings, rain in the last and next few days, freezing level, nearby snowpack and what RopeWiki says about flow.

It works anywhere in the US. The flow model is tuned and tested on creeks in the Washington Cascades, so its error figures only hold there. Every data source is free and needs no account or API key.

## Contents

1. [Install](#1-install)
2. [Use the web app](#2-use-the-web-app)
3. [Read the results](#3-read-the-results)
4. [Command-line tools](#4-command-line-tools)
5. [The web API](#5-the-web-api)
6. [Keep data for a list of canyons](#6-keep-data-for-a-list-of-canyons)
7. [Teach it a canyon's flow ratings from trip reports](#7-teach-it-a-canyons-flow-ratings-from-trip-reports)
8. [Retrain the flow model](#8-retrain-the-flow-model)
9. [Run it on a server](#9-run-it-on-a-server)
10. [Tests](#10-tests)
11. [Troubleshooting](#11-troubleshooting)
12. [How it works](#12-how-it-works)
13. [Known limits](#13-known-limits)

---

## 1. Install

You need **Python 3.10 to 3.13** and **git**. On Windows, install Python from [python.org](https://www.python.org/downloads/) and tick "Add python.exe to PATH".

**Windows (PowerShell)**

```powershell
git clone https://github.com/Admilas/watershed.git
cd watershed
py -m venv venv
venv\Scripts\Activate.ps1
python -m pip install -U pip
pip install -r requirements.txt
```

If PowerShell refuses to run `Activate.ps1`, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, or use Command Prompt and `venv\Scripts\activate.bat`.

**macOS / Linux**

```bash
git clone https://github.com/Admilas/watershed.git
cd watershed
python3 -m venv venv
source venv/bin/activate
pip install -U pip
pip install -r requirements.txt
```

Each time you open a new terminal, `cd` into the folder and activate the venv again (`venv\Scripts\Activate.ps1` or `source venv/bin/activate`) before running anything below.

To update later: `git pull` then `pip install -r requirements.txt`.

## 2. Use the web app

Start it:

```bash
python server.py
```

Then open <http://localhost:8080> in your browser. Leave the terminal open while you use it; `Ctrl+C` stops it. Options:

```bash
python server.py --port 9000            # another port
python server.py --host 127.0.0.1       # only this computer can reach it
python server.py --output D:\canyons    # where result files go (default: output)
```

**Get a report**

1. **Pick the canyon.** In *Coordinates or RopeWiki canyon*, do one of these:
   - type `lat, lon` in decimal degrees, for example `47.5157, -121.454` (Dingford Creek);
   - start typing a canyon name and pick it from the RopeWiki suggestions (this fills in its coordinates and name);
   - click the map, or drag the pin.

   Put the pin on the creek at the **bottom of the section you care about**, usually the last rappel or the exit. Everything upstream of that point counts.
2. **Change options if you want** (click *Options*):

   | Option | What it does | Default |
   | --- | --- | --- |
   | Name | Label for the map, files and report. Picking a RopeWiki canyon fills it in | blank |
   | Elevation data | USGS 3DEP `10 m` (sharper) or `30 m` (faster). Big catchments switch to 30 m by themselves | 10 m |
   | Snap to stream | Moves the pin to the nearest stream draining at least 0.25 km² before tracing the catchment. Turn it off for a tiny canyon, or if the pin jumped to the wrong creek | on |
   | Starting box | Half-width of the elevation box fetched around the pin. It grows by itself if the catchment reaches the edge | 0.05° |
   | Flow & conditions | Builds the flow and condition reports. Turn off to get just the catchment | on |
   | Gauge search | How far to look for USGS stream gauges to scale from | 25 km |
   | Area exponent | The `b` in *canyon flow = gauge flow × (canyon area ÷ gauge area)^b*. 1.2 is the tuned value | 1.2 |
   | History | Days of recent gauge, weather and snow data to pull | 7 days |
   | Rock type | Looks up the geologic map units at the canyon and across the catchment (US and Canada) | on |
   | Satellite snow | Counts snow in Sentinel-2 imagery around the canyon | on |
   | Snow area | Size of the square around the pin that the snow count covers | 5 sq mi |
   | Snow date | Date to look at, back to 2017. Blank means today. Uses the clear images closest to that date, up to 15 days either side | today |

3. **Press Get report.** The log under the button shows progress: elevation download, catchment, gauges, weather, satellite images. A first run takes about a minute; repeat runs of the same canyon are faster because the catchment and images are cached.
4. **Read the results** on the right (next section). The map zooms to the catchment.

**Share a canyon**: the page address updates as you pick a point, for example `http://localhost:8080/?lat=47.5157&lon=-121.454&name=Dingford%20Creek`. Opening that link fills the form, ready to press *Get report*.

## 3. Read the results

**Catchment**: area in km² and sq mi, lowest to highest elevation and the mean, which elevation data was used, and whether the pin was snapped to a stream. If you see *"may be cut off"*, the catchment reached the edge of the largest box and the area (and so the flow) is too small.

**Downloads**

| Button | File |
| --- | --- |
| KML | Catchment outline, your pin and the snapped stream point. Import into CalTopo (*Import* > choose file) or Google Earth |
| GeoJSON | The same outline, with area and elevation in its properties |
| Report (Markdown) | The flow and condition report as text |
| Open in CalTopo | Opens CalTopo with the KML loaded. Only works when the app runs on a server the internet can reach; when running on your own computer, download the KML and import it instead |

Files are saved in `output/<name>-<lat>-<lon>/`.

**Rock type**: the geologic map unit at the canyon (name, rock, class, age and which map it came from), then the catchment as a share of igneous, metamorphic, sedimentary rock and loose sediment (glacial drift, alluvium) with a table of its main units. The catchment shares come from about 25 points spread over it. Data is from Macrostrat, which merges state, provincial and national geologic maps, and falls back to the Geological Map of North America where the detailed maps have gaps. If the service is down or no map covers the spot, the section says rock type is unavailable and everything else carries on. Answers are cached in `output/cache/geology/`.

**Snow around the canyon** (satellite snow): the share of the square that is snow-covered, which dates the images were taken, how much was hidden by cloud, the snow line (the elevation above which most ground is snow), a table of snow by elevation band, and a map (white = snow, brown = bare ground, grey hatching = cloud). From November to February treat it as a minimum: low sun leaves steep slopes in shadow and forest hides snow on the ground.

**Flow**

- **The headline number** is the estimated flow now, in cfs. It is scaled from up to three nearby USGS gauges ("donors"), listed in the table with their size, distance, current flow and flow scaled to the canyon.
- **Range** is the spread between those donors. If they disagree by more than 2x, the range is more honest than the headline.
- **Trend**: rising, falling or steady over the last 6 hours at the best donor.
- **Confidence** comes from backtests on 17 gauged Washington creeks: how far off estimates were with a donor of that size mismatch and distance. *High* means typically within 25%, *medium* within 50%, *low* within 100%, *very low* worse than that. The typical error is shown next to it.
- **Gauge forecast**: the NWS river forecast or the National Water Model at the donor gauges, scaled to the canyon, as daily maxima.
- **Rain-driven forecast**: today's estimate rolled forward day by day through the weather forecast over the catchment (rain, snow and snowmelt by elevation), with the rain for each day.
- **Likely RopeWiki rating** appears for canyons whose trip reports have been learned (section 7), for example *Very High from Middle Fork Snoqualmie near Tanner at 929 cfs*, with the cfs ranges for each rating and how often that guess was right on past reports.

**Conditions**

- **Warnings**, most serious first: NWS flood watches and other alerts, heavy rain forecast (72 hours), rain on snow (freezing level rising above the catchment's mean elevation with rain coming), recent heavy rain, fast snowmelt at a SNOTEL station. Green means none.
- **Rain table**: millimetres over the catchment in the last 24 and 72 hours and the next 24 hours, 72 hours and 7 days.
- Current temperature, snow on the ground, and the freezing-level range over the next 72 hours.
- **Snowpack (SNOTEL)**: snow water at the nearest stations and the change over 7 days.
- **Satellite snow cover**: the same satellite count as above, but over the whole catchment and the latest clear images in the past 30 days.
- **RopeWiki**: the canyon's page and any sentences on it that mention cfs.

Everything is estimated from public data, not measured in the canyon. Look at the water yourself before committing.

## 4. Command-line tools

All commands run from the repository folder with the venv active.

**Catchment only** (`catchment.py`)

```bash
python catchment.py 47.5157 -121.454                       # print area and elevations
python catchment.py 47.5157 -121.454 --output dingford.geojson
python catchment.py 47.5157 -121.454 --dem USGS30m --no-snap --expand 0.1 --no-cache
```

| Flag | Meaning |
| --- | --- |
| `--dem USGS10m` / `USGS30m` | Elevation data (default 10 m) |
| `--no-snap` | Use the point exactly as given |
| `--expand 0.05` | Starting half-width of the box in degrees |
| `--output FILE` | Write the catchment as GeoJSON |
| `--no-cache` | Recompute instead of using `output/cache/` |

**Satellite snow** (`snowcover.py`)

```bash
# 5 sq mi around a point, clear images closest to a date (either side)
python snowcover.py 47.5157 -121.454 --around --date 2025-04-10 --image dingford.png
python snowcover.py 47.5157 -121.454 --around 10 --date 2025-04-10     # 10 sq mi instead

# the whole catchment above the point, latest clear images in the 30 days up to a date
python snowcover.py 47.5157 -121.454 --date 2025-06-20

# a catchment you already have, every clear image over a season
python snowcover.py --geojson dingford.geojson --series 2025-04-01 2025-09-30
```

| Flag | Meaning |
| --- | --- |
| `--around [SQ_MI]` | Square around the point instead of the catchment (5 sq mi if no number) |
| `--date YYYY-MM-DD` | Date to look at (default today) |
| `--lookback DAYS` | How far to search for clear images (default 30; with `--around`, that many days either side) |
| `--series START END` | One line per clear image between two dates |
| `--geojson FILE` | Use this polygon |
| `--image FILE` | Save a PNG map |
| `--band-m 250` | Height of each elevation band |
| `--json` | Print everything as JSON |

It prints the snow share, the dates seen, the snow line and a table by elevation band.

**A full report from Python**

```python
import asyncio, catchment, snowcover
from flow.ingest import report_for_point
from flow.report import to_markdown

c = asyncio.run(catchment.delineate(47.5157, -121.454))
print(c.area_km2, c.elev_mean_m)

rep = report_for_point(47.5157, -121.454, name="Dingford Creek", catchment_result=c)
print(to_markdown(rep))

snow = snowcover.snow_around(47.5157, -121.454, "2025-04-10")
print(snow.summary_short())
```

## 5. The web API

The page uses one endpoint, which you can call yourself. `POST /api/run` with a JSON body:

| Field | Type | Default |
| --- | --- | --- |
| `lat`, `lon` (or `coordinates`: `"lat, lon"`) | numbers | required |
| `name` | text | `""` |
| `ropewiki_title` | text, the RopeWiki page name | none |
| `dem` | `"USGS10m"` or `"USGS30m"` | `"USGS10m"` |
| `snap` | true/false | true |
| `expand` | degrees, 0.02 to 0.3 | 0.05 |
| `flow` | true/false: build the reports | true |
| `days` | 1 to 60 | 7 |
| `gauge_radius_km` | 5 to 100 | 25 |
| `exponent` | 0.5 to 1.2 | 1.2 |
| `geology` | true/false | true |
| `snow_box` | true/false | true |
| `snow_date` | `"YYYY-MM-DD"`, 2017 to today | today |
| `snow_area_mi2` | 0.5 to 50 | 5 |

The response streams one JSON object per line: `{"log": "..."}` while working, then either `{"result": {...}}` or `{"error": "..."}`. The result has `name`, `lat`, `lon`, `catchment` (area and elevation stats), `geojson` (the outline), `files` (links to the KML, GeoJSON and report), `report` (flow and conditions, or null), `geology` (rock type, or null when turned off) and `snow_box`.

```bash
curl -N -X POST http://localhost:8080/api/run -H "Content-Type: application/json" \
     -d '{"lat": 47.5157, "lon": -121.454, "name": "Dingford Creek"}'
```

Also: `GET /api/ropewiki/search?q=dingford` (name suggestions) and `GET /api/ropewiki/coords?title=Dingford Creek`.

## 6. Keep data for a list of canyons

`flow/ingest.py` pulls every source for the canyons listed in `flow/canyons.json` and keeps it in a SQLite database (`data/flow.db`), with the raw responses gzipped under `data/raw/`. Run it on a schedule (Task Scheduler, cron or a systemd timer) to build up a record of forecasts against what happened.

```bash
python -m flow.ingest                                   # every canyon, last 7 days
python -m flow.ingest --canyon dingford-creek-wa --days 30
python -m flow.ingest --history-start 2025-10-01        # also reanalysis weather from that date
python -m flow.ingest --gauge-radius-km 40 --no-catchment -v
```

| Flag | Meaning |
| --- | --- |
| `--canyon ID` | Only this canyon (repeatable) |
| `--days N` | Days of recent data |
| `--history-start DATE` | Also pull historical weather from this date |
| `--gauge-radius-km KM` | Gauge search radius |
| `--no-catchment` | Skip the catchment; sample weather at the point only |
| `--db`, `--raw-dir`, `--workdir`, `--config` | Other locations for the database, raw files, cache and canyon list |

To add a canyon, add an entry to `flow/canyons.json`:

```json
{"id": "twin-falls-wa", "name": "Twin Falls", "ropewiki_title": "Twin Falls (Washington)",
 "state": "WA", "approx_lat": 47.4448, "approx_lon": -121.6968, "gauge_hints": ["12143400"]}
```

`gauge_hints` (USGS gauge numbers) is optional and makes those gauges candidates even if they are outside the search radius.

## 7. Teach it a canyon's flow ratings from trip reports

RopeWiki trip reports carry a date and a waterflow rating. Given enough of them for a canyon, the tool learns which gauge flows go with each rating (for example, on Dingford Creek: Moderate 150–226 cfs at the Middle Fork Snoqualmie near Tanner gauge) and shows the likely rating in every report for that canyon.

1. Open the canyon's RopeWiki page, select the whole trip-report table (from the *Date* header to the last report) and copy it.
2. Paste it into a new text file `flow/validation/reports/<id>.txt`, for example `reports/mineral.txt`.
3. Get the catchment: `python catchment.py LAT LON` with the canyon's bottom point prints `area_km2` and the elevations.
4. Add the canyon to the `canyons` list in `flow/validation/canyons.json`, with those numbers:

   ```json
   {"id": "mineral", "name": "Mineral Creek", "ropewiki_title": "Mineral Creek", "country": "US",
    "lat": 47.0, "lon": -121.5, "reports": "reports/mineral.txt",
    "catchment": {"area_km2": 12.3, "elev_min_m": 500, "elev_mean_m": 1100, "elev_max_m": 1800},
    "reference_gauge": null}
   ```

   Set `reference_gauge` to `{"id": "12345678", "name": "..."}` if reporters quote a particular gauge; otherwise the best nearby gauge with data is used.
5. Check it parsed: `python -m flow.tripreports parse flow/validation/reports/mineral.txt` prints one line per report (date, rating, any quoted cfs).
6. Learn the ratings: `python -m flow.tripreports build`. This writes `flow/validation/trip_reports.csv`, `ratings.json` (which the flow report reads) and `VALIDATION.md` (how well it did). For BC canyons run `python -m flow.tripreports fetch` first to pull Water Survey of Canada gauges.

About 10 reports per canyon is the minimum to learn anything; more is better.

To see how satellite snow lines up with those reports: `python -m flow.snow_validation` (add `--canyon mineral` for one canyon). It writes charts and a summary to `flow/validation/snow/`. This one needs `pip install -r requirements-dev.txt` for the charts.

## 8. Retrain the flow model

The tuned model ships in `flow/calibration/` and you don't need this to use the tool. These commands **overwrite** files in that folder, so commit or copy them first.

**Gauge scaling** (exponent, donor weighting, confidence):

```bash
python -m flow.calibrate fetch      # gauge list and daily flows from USGS (network, a few minutes)
python -m flow.calibrate tune       # backtest and grid search; writes params.json and REPORT.md
python -m flow.calibrate score      # score the current settings, one line per creek (read-only)
python -m flow.calibrate rain       # test rain terms in the scaling (read-only, needs the weather below)
```

**Rain-driven forecast:**

```bash
python -m flow.weather_history      # basin outlines + daily weather (about 20 min, resumes if interrupted)
python -m flow.elevbands            # elevation bands for each basin from the DEM
python -m flow.rainmodel train      # fit the model; writes rainmodel.json
python -m flow.rainmodel compare    # compare snow settings side by side (read-only)
```

These commands don't take `--help`; running them starts the work.

## 9. Run it on a server

**Docker**

```bash
docker build -t canyon-flow .
docker run -p 8080:8080 canyon-flow
```

**Fly.io**: run `fly launch --no-deploy` once to create your own app (the name in `fly.toml` is `canyon-flow`; change it if taken), then `fly deploy`. It is set up for the Seattle region with 1 GB of memory.

**Linux service (systemd)**: `canyon-flow.service` expects the repo at `~/canyon-flow` with its venv at `~/canyon-flow/venv`.

```bash
mkdir -p ~/.config/systemd/user
cp canyon-flow.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now canyon-flow
journalctl --user -u canyon-flow -f      # logs
```

On a server, RopeWiki name search and RopeWiki flow notes may not work (see Known limits); coordinates still do.

## 10. Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The tests use a made-up elevation model and saved API responses, so they run offline in under a minute.

## 11. Troubleshooting

| Problem | What to do |
| --- | --- |
| `pip install` fails on `numba` or `rasterio` | Use Python 3.10–3.13 (newer versions may not have ready-made packages yet) and upgrade pip |
| RopeWiki suggestions never appear | RopeWiki blocks some networks, including cloud servers. Type coordinates instead |
| The catchment is a sliver or obviously the wrong creek | The pin snapped to a different stream. Move the pin onto the creek, or turn off *Snap to stream* |
| "may be cut off" warning | The catchment is bigger than the largest box (about 0.6° across). The flow estimate will be too low |
| "No flow estimate" | No USGS gauge with live data and a known drainage area within the search radius. Increase *Gauge search* |
| Confidence "very low" | The nearest gauge is far bigger or smaller than the canyon. Treat the number as rough and lean on the conditions and rating |
| A source shows "unavailable" in the log | That service was down or rate-limited (Open-Meteo returns 429 when busy). The rest of the report still works; try again later |
| "No clear satellite view" | Clouds covered the square for 15 days either side of the date. Try another date |
| Port 8080 in use | `python server.py --port 9000` |
| Old results after changing code | Delete `output/cache/` (catchments) or `output/snowcover/` (satellite images) |

## 12. How it works

### Files

| Path | What it is |
| --- | --- |
| `server.py` | Web app: `POST /api/run`, KML/GeoJSON output, RopeWiki search |
| `static/` | The page: `index.html`, `app.js` (map, search, report display), `app.css`, `logo.svg` |
| `catchment.py` | Elevation download, catchment, area and elevation stats, cut-off check, cache; also a command-line tool |
| `hydro.py` | Terrain engine: depression filling, flow direction, accumulation, upstream area |
| `snowcover.py` | Satellite snow from Sentinel-2: catchment or square around a point, any date since 2017 |
| `geology.py` | Rock type at a point and across a catchment from Macrostrat; also a command-line tool (`python geology.py 47.45 -121.70`) |
| `flow/ingest.py` | Pulls all data sources into SQLite; `report_for_point()` for one-off reports |
| `flow/sources/` | One module per source: `usgs`, `nwps`, `nws`, `openmeteo`, `snotel`, `ropewiki`, `wsc`, `geo` |
| `flow/report.py` | Builds the flow and condition reports |
| `flow/calibrate.py` | Backtests and tunes the gauge scaling |
| `flow/weather_history.py`, `flow/rainmodel.py`, `flow/elevbands.py` | Basin weather history, the rain-driven forecast, rain vs snow by elevation |
| `flow/tripreports.py`, `flow/snow_validation.py` | Learn ratings from trip reports; compare satellite snow with them |
| `flow/calibration/`, `flow/validation/` | Training data, tuned settings, ratings and the write-ups (`REPORT.md`, `RAINFALL.md`, `VALIDATION.md`) |
| `output/` | Results, plus `cache/` (catchments) and `snowcover/` (satellite images) |
| `data/` | The ingest database and raw responses |
| `tests/` | Automated tests (offline) |

### Data sources

| Source | Used for |
| --- | --- |
| USGS 3DEP | Elevation data for catchments and elevation bands |
| USGS Water Services | Gauges near the canyon, drainage areas, 15-minute flow; daily flows for calibration |
| USGS NLDI | Basin outlines for the calibration gauges |
| NOAA NWPS | River forecasts at gauges; National Water Model |
| NWS API | Forecast rain, snow and snow level; active alerts |
| Open-Meteo | Recent weather and 16-day forecast over the catchment; historical weather for training |
| NRCS SNOTEL | Snow water, depth, precipitation and temperature at nearby stations |
| Sentinel-2 L2A (Microsoft Planetary Computer) | Satellite snow cover, any date since 2017 |
| Macrostrat (CC-BY 4.0) | Rock type: state, provincial and national geologic maps for the US and Canada |
| Water Survey of Canada | Gauges for BC canyons (trip-report learning only) |
| RopeWiki | Canyon names, coordinates, linked gauges, flow notes |
| USGS The National Map | Topo map tiles on the page |

Each source runs on its own, so one failing doesn't stop the rest.

### Satellite snow

Sentinel-2 images (20 m pixels, a pass every 2–5 days) are read straight from Microsoft Planetary Computer, only the pixels over the area. A pixel is snow when it is bright and much brighter in green than in short-wave infrared (NDSI above 0.4), or when the image's own classification says snow; clouds and cloud shadows come from that classification. Since most Cascade passes are partly cloudy, each pixel takes its value from the best clear image: the newest one for the catchment count, the one closest to the chosen date for the square around the canyon. Elevation bands and the snow line come from the 3DEP elevation data on the same grid.

### Catchment delineation

1. A DEM box around the point is fetched from the [USGS 3DEP](https://www.usgs.gov/3d-elevation-program) ImageServer: `USGS10m` (1/3 arc-second) or `USGS30m` (1 arc-second).
2. `hydro.py` removes pits, depressions and flats in one pass with Priority-Flood + ε ([Barnes et al. 2014](https://arxiv.org/abs/1511.04463)): the DEM is flooded inward from its edges in elevation order, and any cell no higher than the cell that reached it is raised by the smallest possible step, so every cell drains to the edge and flats drain toward their spill point.
3. D8 flow direction is the steepest drop to one of the 8 neighbours, using the real cell size in metres. On a degree grid a cell is narrower east-west than north-south (about 0.68 as wide at 47° N), so this matters for which neighbour is steepest.
4. If snapping is on, the point moves to the nearest cell (in metres) draining at least 0.25 km², so a pin dropped beside a creek lands on it rather than on a gully next to it. Turn snapping off for a canyon smaller than that.
5. Every cell that drains to that point is collected and turned into a polygon (rasterio). Area comes from the cell count at that latitude; elevation stats from the DEM cells inside it.
6. If the polygon touches the edge of the box, it is clipped: the box is enlarged and the run repeats.

### Flow estimate: gauge transfer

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

### Rain-driven forecast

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

## 13. Known limits

- **RopeWiki blocks cloud servers.** It serves a Cloudflare challenge to datacenter IPs, so name search and RopeWiki flow notes only work when the app runs from a home connection. Everything else works from the cloud.
- **Starting snowpack is rough.** The forecast's starting snow comes from Open-Meteo snow depth and is put on every elevation band equally, which overstates snow in the lowest bands. The melt rate (1 mm/°C/day) is only loosely set: the best value differed between halves of the backtest.
- **Tiny creeks are far off.** With no gauge of similar size nearby, scaling from a much bigger gauge misses badly (Canyon Creek near Cedar Falls, 0.19 sq mi, is about 10x off). The confidence label will say "low" or "very low" in these cases.
- **Summer flows are the weakest.** Low flows depend on groundwater and snowmelt timing that area scaling doesn't capture (±74% typical in summer vs ±35% for the median creek over the year).
- **Calibrated for western Washington only.** Elsewhere the method still runs, but the error figures and the exponent are untested.
- **Reanalysis rain is coarse** (~10–25 km grid), too coarse to tell neighbouring small basins apart. Higher-resolution rain (HRRR, MRMS) is a possible next step.
