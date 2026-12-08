"""Open-Meteo: recent and forecast weather (no API key).

Fetched at several points inside the catchment (or around the canyon when no
catchment is available) and stored per point, plus a catchment mean."""
from __future__ import annotations

import datetime as dt
from collections import defaultdict

from ..http import Http
from ..store import Obs

FORECAST = "https://api.open-meteo.com/v1/forecast"
ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
HOURLY = ["precipitation", "rain", "snowfall", "temperature_2m", "freezing_level_height",
          "snow_depth", "soil_moisture_0_to_7cm"]
ARCHIVE_HOURLY = ["precipitation", "rain", "snowfall", "temperature_2m", "snow_depth",
                  "soil_moisture_0_to_7cm"]
UNITS = {"precipitation": "mm", "rain": "mm", "snowfall": "cm", "temperature_2m": "degC",
         "freezing_level_height": "m", "snow_depth": "m", "soil_moisture_0_to_7cm": "m3/m3"}
SUMMED = {"precipitation", "rain", "snowfall"}


def _points_params(points: list[tuple[float, float]]) -> dict:
    return {"latitude": ",".join(f"{p[0]:.4f}" for p in points),
            "longitude": ",".join(f"{p[1]:.4f}" for p in points)}


def _parse(payload, site_prefix: str, source: str, now: dt.datetime, issued_at: str) -> list[Obs]:
    blocks = payload if isinstance(payload, list) else [payload]
    out: list[Obs] = []
    by_key: dict[tuple[str, str], list[float]] = defaultdict(list)
    for i, block in enumerate(blocks):
        hourly = block.get("hourly", {})
        times = hourly.get("time", [])
        for var, values in hourly.items():
            if var == "time":
                continue
            for t, v in zip(times, values):
                if v is None:
                    continue
                iso = dt.datetime.fromisoformat(t).replace(tzinfo=dt.timezone.utc).isoformat()
                future = dt.datetime.fromisoformat(iso) > now
                out.append(Obs(source, f"{site_prefix}:p{i}", var, iso, float(v), UNITS.get(var, ""),
                               is_forecast=future, issued_at=issued_at if future else ""))
                by_key[(var, iso)].append(float(v))
    for (var, iso), vals in by_key.items():
        future = dt.datetime.fromisoformat(iso) > now
        out.append(Obs(source, f"{site_prefix}:mean", var, iso, sum(vals) / len(vals), UNITS.get(var, ""),
                       is_forecast=future, issued_at=issued_at if future else ""))
    return out


def forecast(http: Http, site_prefix: str, points: list[tuple[float, float]],
             past_days: int = 7, forecast_days: int = 16) -> list[Obs]:
    """Recent past (model analysis) plus forecast, hourly, UTC."""
    now = dt.datetime.now(dt.timezone.utc)
    issued = now.replace(minute=0, second=0, microsecond=0).isoformat()
    params = {**_points_params(points), "hourly": ",".join(HOURLY), "past_days": past_days,
              "forecast_days": forecast_days, "timezone": "UTC"}
    data = http.get_json(FORECAST, params, archive=f"openmeteo-forecast-{site_prefix.replace(':', '_')}")
    return _parse(data, site_prefix, "openmeteo", now, issued)


def history(http: Http, site_prefix: str, points: list[tuple[float, float]],
            start: dt.date, end: dt.date) -> list[Obs]:
    """Reanalysis (ERA5-based) for older dates; lags real time by about 5 days."""
    now = dt.datetime.now(dt.timezone.utc)
    params = {**_points_params(points), "hourly": ",".join(ARCHIVE_HOURLY),
              "start_date": start.isoformat(), "end_date": end.isoformat(), "timezone": "UTC"}
    data = http.get_json(ARCHIVE, params, archive=f"openmeteo-archive-{site_prefix.replace(':', '_')}")
    return _parse(data, site_prefix, "openmeteo_archive", now, "")
