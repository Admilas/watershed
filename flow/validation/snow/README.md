# Satellite snow cover vs trip reports

`python -m flow.snow_validation` (reads `flow/validation/trip_reports.csv`
from `flow/tripreports.py`; run on 2026-12-11 with the 66 reports then
parsed). For each canyon it pulls every clear Sentinel-2 pass over the
catchment from April to mid October of each report year
(`<canyon>_snow_series.csv`), then gives each report the interpolated snow
cover, the days from that year's melt-out (first pass after June 1 from which
visible snow stays under 5%) and the gauge-transfer model's flow
(`check.csv`, `<canyon>_snow_vs_reports.png`).

Rank correlation (Spearman) of each signal with the reported RopeWiki flow
rating, per canyon:

| Canyon | Reports | Snow cover | Earlier vs melt-out | Gauge model |
| --- | --- | --- | --- | --- |
| Ashton (2.0 km², 330–1980 m) | 10 | 0.45 | 0.45 | 0.67 |
| Dingford (28 km², 430–2030 m) | 26 | -0.02 | 0.53 | 0.76 |
| Britannia, BC (28 km², 70–2000 m) | 15 | 0.42 | 0.38 | 0.28* |
| High Falls, BC (29 km², 50–2110 m) | 12 | 0.65 | 0.57 | 0.37* |

\*The gauge model only has Washington gauges, so the BC numbers are not a
fair test of it.

Pooled across canyons the correlations are weak (0.11–0.29) because each
canyon has its own snow regime and its own rating habits, so read them per
canyon.

What it shows:

- Timing relative to melt-out is the most consistent satellite signal
  (0.38–0.57 in every canyon). Ashton's only High came 27 days before
  melt-out and its only Low 21 days after; Dingford's Very High
  (2022-07-25) and High (2023-07-08) were its two trips closest to melt-out.
- Snow-covered area itself only helps where snow is still there on trip
  dates (Ashton, High Falls). Dingford melts out by mid June to early July,
  so on its trip dates the snow is already gone (0–2%) and the area says
  nothing; days since melt-out still does.
- Melt-out dates move a lot year to year: Ashton 2023-08-15 vs 2022-09-29,
  Dingford 2025-06-15 vs 2022-07-14. That is exactly what a calendar can't
  tell you and the satellite can. It matches the 2023 Ashton report ("flows
  are running 6-8 weeks ahead of last year").
- Ashton 2022 is the main miss: 8–9% snow was left in the north-facing
  cirque in September, but the reports call it Moderate Low. Late snow in a
  cool September melts slowly, so area isn't melt rate; temperature matters.
- The gauge model ranks Washington reports best (0.67–0.76) but its numbers
  for Ashton are far too small (under 1 cfs on a High day), the known
  tiny-catchment weakness.
- Britannia's 2018-09-14 value (72%) is a cloudy-season interpolation
  artefact; 2018 scenes are noisier.

Next: add a melt term (snow-covered area per elevation band x degree-days)
to the rain-driven model, and use days-from-melt-out as a feature when the
ratings are fitted (PR 8).
