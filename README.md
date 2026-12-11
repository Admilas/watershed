<p align="center">
  <img src="static/logo.webp" width=200>
  <h1>Watershed</h1>
</p>
<p>

A system for automatically calculating the watershed catchment from a set of coordinates.

Leverages digital elevation models (DEMs) from [USGS 3DEP](https://www.usgs.gov/3d-elevation-program), fetched directly from the National Map ImageServer.

Outputs KML & GeoJson files, useful for importing into other tools.

Tries to integrate with [CalTopo](https://caltopo.com/) (e.g. importing initial coordinates, automatically load exported kml).

DEMs currently supported (both via USGS 3DEP, US coverage):

* `USGS10m` — 1/3 arc-second (~10 m/px)
* `USGS30m` — 1 arc-second (~30 m/px)
</p>

## Running as a systemd user service

A `watershed.service` unit file is included for running under systemd as a user service.

```bash
mkdir -p ~/.config/systemd/user
cp watershed.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now watershed
```

View logs with `journalctl --user -u watershed -f`.

The unit assumes the repo is checked out at `~/watershed` with a venv at `~/watershed/venv`.

## Catchment library and CLI

`catchment.py` holds the delineation logic on its own, so other tools (such as the flow estimator) can reuse it without the web server:

```python
import asyncio, catchment
result = asyncio.run(catchment.delineate(38.2851, -109.8732))
result.area_km2, result.elev_mean_m, result.polygon
```

Or from the shell:

```bash
python catchment.py 38.2851 -109.8732 --output canyon.geojson
```

Results are cached under `output/cache/`, keyed by point, DEM, snap and box size, so looking up the same canyon twice skips the download and computation.

## Tests

```bash
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest tests
```

Tests use a synthetic DEM and never call USGS, so they run offline.

## Flow data ingest

`flow/` pulls every data source we use for canyon flow estimates and stores it in SQLite (`data/flow.db`), keeping raw responses gzipped under `data/raw/`.

```bash
python -m flow.ingest                          # all canyons in flow/canyons.json
python -m flow.ingest --canyon dingford-creek-wa --days 30
python -m flow.ingest --history-start 2025-10-01   # also pull reanalysis weather
```

For each canyon it fetches:

| Source | What |
| --- | --- |
| RopeWiki | Coordinates, page text, linked USGS gauges, flow (cfs) mentions |
| Catchment (`catchment.py`) | Polygon, area and elevation; weather sample points inside it |
| USGS | Active gauges within 25 km plus hints, drainage areas, 15-minute discharge and stage |
| NOAA NWPS | Official river forecasts at those gauges; National Water Model reach flow |
| NWS | Gridded forecast (rain, snowfall, snow level) and active alerts |
| Open-Meteo | Hourly recent weather and 16-day forecast at catchment points, plus history |
| SNOTEL | Snow water equivalent, depth, precipitation and temperature at the nearest stations |

Each source runs independently, so one failing does not stop the rest; the run summary in the `runs` table says what worked. Forecasts are stored per issue time, so running it on a schedule builds up the record needed to score forecast skill later.

Starting canyons are Twin Falls, Wallace Falls and Dingford Creek in Washington.

## Flow and condition report

Tick **Flow & conditions** under More Options (on by default) and the calculator also returns:

- **Flow report**: the canyon's flow estimated from up to three nearby USGS gauges, scaled by drainage area (`gauge flow × (canyon area ÷ gauge area)^exponent`), with a range, trend, confidence, and the NWS or National Water Model forecast scaled the same way.
- **Condition report**: warnings (NWS alerts, heavy rain, rain on snow), rain in the last and next 24 h / 72 h / 7 days over the catchment, freezing level, snowpack at nearby SNOTEL stations, satellite snow cover over the catchment (Sentinel-2, with a snow line and per-elevation-band table; `python snowcover.py LAT LON --date YYYY-MM-DD` for any past date since 2017), and what the RopeWiki page says about flow.

Options: gauge search radius, scaling exponent and days of history. The report can be downloaded as Markdown. The same thing runs from Python with `flow.ingest.report_for_point(lat, lon, ...)`.
