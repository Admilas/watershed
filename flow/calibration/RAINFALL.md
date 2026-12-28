# Rainfall in the flow model (Washington Cascades)

Weather: daily precipitation and mean temperature from the Open-Meteo historical archive (ERA5 / ERA5-Land reanalysis), averaged over 1–3 points inside each gauge's basin (basins from USGS NLDI), 2021-10-01 to 2026-09-30. Rain vs snow is split at 0.5 °C per elevation band of the basin (section 3), with a degree-day snowpack in each band (1 mm/°C/day melt).

## 1. Rain-driven forecast (shipped)

Each day, the model predicts tomorrow's flow from today's flow and the rain and snowmelt reaching the ground over the basin, then repeats for the following days. It was trained on 17 creeks and scored by leaving each creek out, starting from the true flow and using the weather that actually happened, so these scores leave out weather-forecast error. "Rainy" means at least 10 mm of precipitation over the days forecast; "near freezing" is the rainy windows with daily mean temperatures between −3 and 3 °C, where rain vs snow matters most.

| Days ahead | Model | "No change" | Model, rainy | "No change", rainy | Model, near freezing | "No change", near freezing |
|---|---|---|---|---|---|---|
| 1 | ±8% | ±9% | ±20% | ±25% | ±16% | ±18% |
| 3 | ±19% | ±24% | ±30% | ±36% | ±29% | ±35% |
| 5 | ±26% | ±33% | ±35% | ±43% | ±38% | ±49% |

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

## 3. Elevation bands for rain vs snow (shipped 2026-12)

The first version used one temperature for the whole basin, so a cold storm counted as all snow (no rise) or all rain. Now each basin is cut into 10 equal-area elevation bands from the USGS 3DEP DEM (~100 m grid, NLDI basin outline). The weather temperature, which Open-Meteo gives at the height of its sample points, is moved to each band with a 6.5 °C/km lapse rate; each band decides rain or snow at 0.5 °C and keeps its own snowpack. The model also got separate terms for rain and for snowmelt, because melt arrives slowly and steadily and the old single "water input" treated it like a storm.

Same backtest, before and after (old numbers rescored with the rainy-window rule above, which uses precipitation so both models are scored on the same days):

| Days ahead | Before: all / rainy / near freezing | After: all / rainy / near freezing |
|---|---|---|
| 1 | ±7.8% / ±21.3% / ±16.8% | ±7.8% / ±20.5% / ±15.6% |
| 3 | ±19.1% / ±31.7% / ±31.7% | ±18.8% / ±30.4% / ±29.1% |
| 5 | ±26.3% / ±36.8% / ±40.2% | ±25.6% / ±34.9% / ±37.8% |

Held out: splitting the creeks into two halves, the banded model beat the old one on both halves for every melt factor tried (1, 2, 3 mm/°C/day), and with the shipped setting (1 mm/°C/day) it also beat a one-temperature model with the new rain/melt terms on both halves. Which melt factor is best is not stable between halves (1 on one, 3 on the other), so treat it as loosely set. Lapse rate (5, 6.5, 8 °C/km) and threshold (0.5, 1, 1.5 °C) made little difference; textbook values are used. `python -m flow.rainmodel compare` reruns this.

Most of the gain is in rainy and near-freezing windows, which is where the flow changes that matter for canyoneering happen. On ordinary days the change is within noise.

In the report, the canyon's catchment gets its bands from the same DEM used to delineate it. The weather there is the mean of points spread through the catchment, so its temperature is taken to be at the catchment's mean elevation. The starting snowpack (from Open-Meteo snow depth) is put on every band equally, which overstates snow in the lowest bands.

Not tried yet: more precipitation higher up (orographic gradient), a gradual rain-to-snow ramp, and starting each band's snowpack from SNOTEL or a season-long spin-up.

## Next

- Higher-resolution rain: HRRR / Open-Meteo historical forecasts from 2022 on, or NOAA MRMS radar.
- Score the forecast using archived weather forecasts instead of what actually happened.
