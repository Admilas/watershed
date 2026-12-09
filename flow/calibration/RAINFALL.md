# Rainfall in the flow model (Washington Cascades)

Weather: daily precipitation and mean temperature from the Open-Meteo historical archive (ERA5 / ERA5-Land reanalysis), averaged over 1–3 points inside each gauge's basin (basins from USGS NLDI), 2021-10-01 to 2026-09-30. Rain vs snow is split at 0.5 °C, with a degree-day snowpack (3 mm/°C/day melt).

## 1. Rain-driven forecast (shipped)

Each day, the model predicts tomorrow's flow from today's flow and the water reaching the ground (rain plus snowmelt) over the basin, then repeats for the following days. It was trained on 17 creeks and scored by leaving each creek out, starting from the true flow and using the weather that actually happened, so these scores leave out weather-forecast error:

| Days ahead | Model | "No change" | Model, rainy days (≥10 mm) | "No change", rainy days |
|---|---|---|---|---|
| 1 | ±8% | ±9% | ±20% | ±22% |
| 3 | ±19% | ±24% | ±33% | ±37% |
| 5 | ±26% | ±33% | ±38% | ±43% |

A plain least-squares fit lost to "no change" (±26% vs ±24% at 3 days), because it chased the biggest storms. The shipped fit uses least absolute deviations instead.

In the report, today's flow estimate is run through the Open-Meteo forecast over the canyon's catchment. The starting snowpack comes from Open-Meteo snow depth.

## 2. Rainfall as a correction to gauge scaling (tested, not shipped)

Two extra terms on Q = Qg·(A/Ag)^b: the ratio of the canyon basin's recent rain-plus-melt to the gauge basin's (storm term), and the ratio of their mean annual precipitation (wetness term).

| | Without | With (in-sample) |
|---|---|---|
| Objective (avg of year and summer log error) | 0.4933 | 0.4719 |
| Median creek | ±34% | ±30% |
| Summer | ±75% | ±71% |
| Held out (tuned on half the creeks, scored on the other half) | 0.4933 | 0.5021 |

The storm term never helped. The wetness term (power 1.5) helped in-sample but did worse on held-out creeks, so neither is used. Reanalysis rain on a ~10–25 km grid is probably too coarse to tell neighbouring small basins apart.

## Next

- Higher-resolution rain: HRRR / Open-Meteo historical forecasts from 2022 on, or NOAA MRMS radar.
- Elevation bands for rain vs snow. A single catchment-mean temperature calls the whole basin snow or rain.
- Score the forecast using archived weather forecasts instead of what actually happened.
