# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

Watershed is a Python web application that calculates watershed catchments from geographic coordinates using USGS DEM data. It provides both KML and GeoJSON outputs for integration with mapping tools like CalTopo.

## Commands

### Running the Application
```bash
python sheed.py
```
Starts the web server on port 8080. No API key required (DEMs fetched directly from USGS 3DEP).

### Dependencies
```bash
pip install -r requirements.txt
```

### Docker Deployment
```bash
docker build -t watershed .
docker run -p 8080:8080 watershed
```

### Fly.io Deployment
```bash
fly deploy
```
App is configured for the 'sea' region with 1GB memory.

## Architecture

### Core Components

- **catchment.py**: Library for DEM fetching, catchment delineation, area/elevation stats, clipping detection and a per-point result cache. Also a CLI.
- **sheed.py**: Web server; its Watershed class calls `catchment.delineate()` then writes KML/GeoJSON and Sentinel imagery
- **flow/calibrate.py**: backtests the gauge-transfer flow model on gauged WA creeks (each treated as ungauged) and tunes its settings; results in `flow/calibration/` (`params.json` is read by `flow/report.py`)
- **flow/weather_history.py** / **flow/rainmodel.py**: basin weather (NLDI basins + Open-Meteo archive) for the calibration gauges, and the rain-driven flow forecast trained on it (`rainmodel.json`); see `flow/calibration/RAINFALL.md`
- **flow/tripreports.py**: parses RopeWiki trip reports pasted into `flow/validation/reports/`, matches each to gauge and model flow, learns per-canyon cfs cut points per waterflow rating (`flow/validation/ratings.json`, read by `flow/report.py`); results in `flow/validation/VALIDATION.md`. **flow/sources/wsc.py**: Water Survey of Canada gauges for BC canyons
- **snowpack.py**: Sentinel-2 imagery from CalTopo tiles and snow-fraction estimate
- **snowcover.py**: catchment snow cover for any date since 2017 straight from Sentinel-2 L2A on Microsoft Planetary Computer (NDSI + SCL cloud mask, composite of the latest clear looks, per-elevation-band cover and snow line from 3DEP). The flow report's condition section uses it; also a CLI (`--date`, `--series`)
- **flow/snow_validation.py**: lines satellite snow cover and the gauge model up against dated RopeWiki trip reports (reads `flow/validation/trip_reports.csv`; results in `flow/validation/snow/README.md`)
- **tests/**: pytest suite using a synthetic DEM (no network)
- **Web interface**: aiohttp-based server with WebSocket support for real-time logging
- **Frontend**: Static HTML/CSS/JS in `/static/` directory

### Key Dependencies

- **pysheds**: Primary watershed calculation engine using flow direction algorithms
- **aiohttp**: Async web framework for the server
- **simplekml**: KML file generation
- **geojson**: GeoJSON output format
- **shapely**: Geometry operations for clipping detection

### Data Flow

1. User submits coordinates via web form
2. System fetches DEM data from USGS 3DEP ImageServer
3. pysheds processes DEM for flow direction and accumulation
4. Watershed catchment is calculated using flow algorithms
5. Clipping detection checks if watershed extends beyond DEM bounds
6. If clipped, automatically retries with larger expand_factor
7. Outputs generated as both KML and GeoJSON files
8. Files served via static file endpoints

### Configuration

- DEMs fetched directly from USGS 3DEP ImageServer (no API key)
- Output files stored in `/output/` directory
- WebSocket client management for real-time progress updates
- Snap-to-river functionality moves calculation point to nearest high-accumulation cell