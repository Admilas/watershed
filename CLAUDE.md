# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Canyon Flow is a Python web application that delineates the catchment above a canyon from USGS DEM data, then estimates its flow now and forecast (flow report) and its weather, snow and alert conditions (condition report). Catchments are written as KML and GeoJSON for CalTopo and other mapping tools. It is a standalone project: all code here is our own (it began as a fork of hcooper/watershed, whose code has been replaced).

## Commands

### Running the Application
```bash
python server.py
```
Starts the web server on port 8080 (`--host`, `--port`). No API key required (DEMs fetched directly from USGS 3DEP).

### Dependencies
```bash
pip install -r requirements.txt
```

### Docker Deployment
```bash
docker build -t canyon-flow .
docker run -p 8080:8080 canyon-flow
```

### Fly.io Deployment
```bash
fly deploy
```
App is configured for the 'sea' region with 1GB memory. Hosting knobs (env): `MAX_RUNS` (runs at once, default 2), `OUTPUT_MAX_AGE_H` (hours run files are kept, default 24). `/api/run` sends `{"tick": n}` lines every 15 s so proxies don't drop quiet runs.

## Architecture

### Core Components

- **catchment.py**: Library for DEM fetching, catchment delineation, area/elevation stats, clipping detection and a per-point result cache. Also a CLI.
- **hydro.py**: our terrain engine (numba): Priority-Flood+epsilon depression/flat filling, metric-aware D8 flow direction, accumulation, upstream mask
- **server.py**: aiohttp web app; `POST /api/run` streams NDJSON progress then the result (catchment stats + GeoJSON, KML/GeoJSON/report file URLs, flow and condition reports from `flow.ingest.report_for_point`)
- **flow/calibrate.py**: backtests the gauge-transfer flow model on gauged WA creeks (each treated as ungauged) and tunes its settings; results in `flow/calibration/` (`params.json` is read by `flow/report.py`)
- **flow/weather_history.py** / **flow/rainmodel.py**: basin weather (NLDI basins + Open-Meteo archive) for the calibration gauges, and the rain-driven flow forecast trained on it (`rainmodel.json`); see `flow/calibration/RAINFALL.md`
- **flow/elevbands.py**: rain vs snow and snowmelt per elevation band (lapse-rate temperature); `fetch` adds DEM bands to `basins_wa.json`. Catchments carry `elev_bands_m` for the report
- **flow/tripreports.py**: parses RopeWiki trip reports pasted into `flow/validation/reports/`, matches each to gauge and model flow, learns per-canyon cfs cut points per waterflow rating (`flow/validation/ratings.json`, read by `flow/report.py`); results in `flow/validation/VALIDATION.md`. **flow/sources/wsc.py**: Water Survey of Canada gauges for BC canyons
- **snowcover.py**: snow cover (catchment polygon, or `snow_around()`: a 5 sq mi square around a point, closest clear looks either side of a date, shown in the web app as "Snow around the canyon") for any date since 2017 straight from Sentinel-2 L2A on Microsoft Planetary Computer (NDSI + SCL cloud mask, composite of the latest clear looks, per-elevation-band cover and snow line from 3DEP). The flow report's condition section uses it; also a CLI (`--date`, `--series`)
- **geology.py**: rock type at the canyon point and across the catchment (grid of ~25 points) from Macrostrat (US and Canada; detailed state/provincial maps, falls back to the Geological Map of North America). `rock_report()` never raises; the server adds it as `geology` in the result and the condition report. Cached in `output/cache/geology/`
- **flow/snow_validation.py**: lines satellite snow cover and the gauge model up against dated RopeWiki trip reports (reads `flow/validation/trip_reports.csv`; results in `flow/validation/snow/README.md`)
- **tests/**: pytest suite using a synthetic DEM (no network)
- **Frontend**: `static/index.html`, `static/app.js`, `static/app.css` (Leaflet map on USGS topo tiles, RopeWiki typeahead, report rendering)

### Key Dependencies

- **numba**: compiles the hydro.py kernels
- **rasterio**: reads the DEM GeoTIFF and polygonizes the catchment mask
- **aiohttp**: async web framework for the server
- **shapely**: catchment geometry (KML is written directly, no library)

### Data Flow

1. User submits coordinates via web form
2. System fetches DEM data from USGS 3DEP ImageServer
3. hydro.py fills depressions and computes flow direction and accumulation
4. Watershed catchment is calculated using flow algorithms
5. Clipping detection checks if watershed extends beyond DEM bounds
6. If clipped, automatically retries with larger expand_factor
7. Outputs generated as both KML and GeoJSON files
8. Files served via static file endpoints

### Configuration

- DEMs fetched directly from USGS 3DEP ImageServer (no API key)
- Output files stored in `/output/` directory
- Progress streams to the page as NDJSON lines from `POST /api/run`
- Snap-to-river functionality moves calculation point to nearest high-accumulation cell