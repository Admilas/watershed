# Flow ratings from RopeWiki trip reports

Generated 2026-12-11 by `python -m flow.tripreports build` from the trip reports in `flow/validation/reports/`. Full dataset: `flow/validation/trip_reports.csv`. Learned cut points: `flow/validation/ratings.json`, which the flow report reads.

Each report's date is matched to two flows:

- **Anchor gauge**: one fixed USGS or Water Survey of Canada gauge per canyon, its daily mean that day. It is the gauge reporters quote if they quote one (Dingford: Middle Fork Snoqualmie near Tanner), otherwise the best-ranked nearby gauge with data for most report dates. One fixed gauge keeps years comparable.
- **Model**: the gauge-transfer estimate of the canyon's own flow (tuned settings from `flow/calibration/params.json`, gauges within 50 km). It blends whichever donors reported that day, so it shifts when a donor has a gap.

Cut points between a canyon's ratings are learned from those pairs and scored leave-one-out: each report is rated with cuts learned from that canyon's other reports only. **Usual rating** is the baseline of always guessing the canyon's most common rating, which is hard to beat when most reports say Moderate. **Within one step** counts Moderate for Moderate Low as close enough.

Cells are exact / within one step.

| Canyon | Reports with rating | Anchor gauge | n | Anchor gauge cuts | Usual rating | Model n | Model cuts | Usual rating |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Ashton Creek (Snow Gulch) | 10 | SOUTH FORK SULTAN RIVER NEAR SULTAN, WA | 10 | 40% / 80% | 50% / 90% | 10 | 60% / 80% | 50% / 90% |
| Dingford Creek | 26 | Middle Fork Snoqualmie River near Tanner | 26 | 35% / 96% | 42% / 92% | 26 | 35% / 100% | 42% / 92% |
| Britannia Creek | 15 | STAWAMUS RIVER AT HIGHWAY NO. 99 | 6 | 33% / 100% | 50% / 67% | 8 | 25% / 75% | 50% / 62% |
| High Falls Creek | 12 | CHEAKAMUS RIVER ABOVE MILLAR CREEK | 8 | 75% / 100% | 0% / 100% | 8 | 88% / 100% | 0% / 100% |

**A canyon with no reports**, rated from where its anchor gauge sits in that gauge's own Jun–Oct range, with percentile cut points learned on the other canyons: exact 44%, within one step 94%; always guessing the other canyons' most common rating: exact 26%, within one step 74% (n=50).

## Caveats

- Few reports per canyon. Exact-rating accuracy is not yet better than guessing the usual rating; what the cuts add is ranking days correctly and flagging the High and Very High days. Ratings near a boundary disagree between reporters (Dingford: Moderate at 108 cfs, Moderate Low at 177 cfs).
- The model's absolute cfs for small, steep, high canyons is far too low (Ashton's High day is under 1 cfs). The cuts absorb that bias, but don't read the model's cfs as a real flow there.
- Water Survey of Canada daily means are only published through 2024–2025, and its real-time feed keeps ~30 days, so 2026 BC reports have no gauge match yet. The live flow report only discovers USGS gauges, so BC canyons get no live estimate or rating yet.
- Ratings can vary along a canyon (High Falls: mod-high at R2, moderate elsewhere). Reports give one rating.

## Ashton Creek (Snow Gulch)

2.0 km² catchment; 10 reports (2022-09-11 to 2026-08-03), 10 with a flow rating.

Anchor gauge: SOUTH FORK SULTAN RIVER NEAR SULTAN, WA (12137290), picked automatically; 10 rated reports on days it has data (rank correlation 0.756).

- Low: under 4.7 cfs
- Moderate Low: 4.7–11 cfs
- Moderate: 11–18 cfs
- High: over 18 cfs

Its Jun–Oct daily flow: 10th percentile 6.5, median 23.7, 90th 157.0 cfs.

Model-estimated canyon flow (10 reports, rank correlation 0.668):

- Low: under 0.3 cfs
- Moderate Low: 0.3–0.5 cfs
- Moderate: 0.5–0.7 cfs
- High: over 0.7 cfs

| Date | Rating | Anchor gauge cfs | Model cfs | Model's main donor that day | Quoted |
| --- | --- | --- | --- | --- | --- |
| 2026-08-03 | Moderate Low | 9.9 | 0.5 | 12137290 SOUTH FORK SULTAN RIVER NEAR SULTAN |  |
| 2026-07-15 | Moderate | 13 | 0.6 | 12137290 SOUTH FORK SULTAN RIVER NEAR SULTAN |  |
| 2025-08-29 | Moderate Low | 13 | 0.5 | 12137290 SOUTH FORK SULTAN RIVER NEAR SULTAN |  |
| 2024-09-19 | Low | 9.2 | 0.4 | 12137290 SOUTH FORK SULTAN RIVER NEAR SULTAN |  |
| 2024-09-01 | Moderate | 17 | 0.7 | 12137290 SOUTH FORK SULTAN RIVER NEAR SULTAN |  |
| 2024-08-02 | High | 19 | 0.8 | 12137290 SOUTH FORK SULTAN RIVER NEAR SULTAN |  |
| 2023-07-27 | Moderate | 11 | 0.4 | 12166185 NF STILLAGUAMISH R AT C-POST BRIDGE |  |
| 2022-09-22 | Moderate Low | 5.2 | 0.3 | 12166185 NF STILLAGUAMISH R AT C-POST BRIDGE |  |
| 2022-09-11 | Moderate Low | 6.1 | 0.3 | 12166185 NF STILLAGUAMISH R AT C-POST BRIDGE |  |
| 2022-09-11 | Moderate Low | 6.1 | 0.3 | 12166185 NF STILLAGUAMISH R AT C-POST BRIDGE |  |

## Dingford Creek

28.1 km² catchment; 27 reports (2021-08-07 to 2026-09-09), 26 with a flow rating.

Anchor gauge: Middle Fork Snoqualmie River near Tanner (12141300), quoted by reporters; 26 rated reports on days it has data (rank correlation 0.767).

- Moderate Low: under 150 cfs
- Moderate: 150–226 cfs
- Moderate High: 226–308 cfs
- High: 308–424 cfs
- Very High: over 424 cfs

Its Jun–Oct daily flow: 10th percentile 120.0, median 305.0, 90th 1600.0 cfs.

Gauge readings quoted in reports against the gauge's daily mean that day:

| Date | Quoted | Daily mean |
| --- | --- | --- |
| 2026-07-24 | 195 cfs | 196 cfs |
| 2025-08-24 | 160 cfs | 160 cfs |
| 2022-09-16 | 120 cfs | 122 cfs |
| 2022-07-25 | 574 cfs | 544 cfs |
| 2021-09-26 | 233 cfs | 238 cfs |
| 2021-08-20 | 180 cfs | 177 cfs |

Model-estimated canyon flow (26 reports, rank correlation 0.761):

- Moderate Low: under 6.3 cfs
- Moderate: 6.3–7.8 cfs
- Moderate High: 7.8–11 cfs
- High: 11–13 cfs
- Very High: over 13 cfs

| Date | Rating | Anchor gauge cfs | Model cfs | Model's main donor that day | Quoted |
| --- | --- | --- | --- | --- | --- |
| 2026-09-09 | Moderate | 108 | 4.2 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |
| 2026-08-19 | Moderate Low | 115 | 4.6 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |
| 2026-08-18 | Moderate Low | 116 | 4.7 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |
| 2026-08-05 | Moderate Low | 142 | 5.7 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |
| 2026-08-01 | Moderate Low | 148 | 6.3 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |
| 2026-07-25 | Moderate | 182 | 7.1 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |
| 2026-07-24 | Moderate | 196 | 7.5 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  | 195 |
| 2026-07-12 | Moderate High | 246 | 9.3 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |
| 2025-10-03 | Moderate Low | 134 | 4.6 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |
| 2025-08-24 | Moderate Low | 160 | 5.4 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  | 160 |
| 2025-08-18 | Moderate High | 331 | 8.1 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |
| 2025-08-11 | — | 149 | 5.8 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |
| 2025-08-10 | Moderate | 152 | 5.9 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |
| 2025-07-20 | Moderate High | 211 | 7.1 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |
| 2024-09-21 | Moderate | 123 | 5.5 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |
| 2023-08-27 | Moderate Low | 109 | 4.7 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |
| 2023-08-02 | Moderate | 158 | 6.4 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |
| 2023-07-15 | Moderate | 241 | 9.7 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |
| 2023-07-08 | High | 330 | 12 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |
| 2022-09-16 | Moderate Low | 122 | 5.3 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  | 120 |
| 2022-07-25 | Very High | 544 | 15 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  | 574 |
| 2021-09-26 | Moderate High | 238 | 6.6 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  | 233 |
| 2021-08-20 | Moderate Low | 177 | 6.3 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  | 180 |
| 2021-08-18 | Moderate | 187 | 6.6 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |
| 2021-08-14 | Moderate | 214 | 6.9 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |
| 2021-08-14 | Moderate | 214 | 6.9 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |
| 2021-08-07 | Moderate | 288 | 9.6 | 12143400 SF SNOQUALMIE RIVER AB ALICE CREEK  |  |

## Britannia Creek

28.2 km² catchment; 15 reports (2018-09-14 to 2026-09-13), 15 with a flow rating.

Anchor gauge: STAWAMUS RIVER AT HIGHWAY NO. 99 (08GA076), picked automatically; 6 rated reports on days it has data (rank correlation 0.82).

- Moderate Low: under 16 cfs
- Moderate: 16–21 cfs
- Moderate High: 21–36 cfs
- High: over 36 cfs

Its Jun–Oct daily flow: 10th percentile 13.9, median 53.3, 90th 225.7 cfs.

Model-estimated canyon flow (8 reports, rank correlation 0.702):

- Moderate Low: under 8.0 cfs
- Moderate: 8.0–11 cfs
- Moderate High: 11–29 cfs
- High: over 29 cfs

| Date | Rating | Anchor gauge cfs | Model cfs | Model's main donor that day | Quoted |
| --- | --- | --- | --- | --- | --- |
| 2026-09-13 | Moderate | — | — | — |  |
| 2026-09-13 | Moderate | — | — | — |  |
| 2026-08-20 | Moderate Low | — | — | — |  |
| 2026-08-11 | Moderate Low | — | — | — |  |
| 2026-07-01 | Moderate | — | — | — |  |
| 2026-06-14 | Moderate High | — | — | — |  |
| 2025-08-31 | Moderate Low | — | 21 | 08GA077 SEYMOUR RIVER BELOW ORCHID CREEK |  |
| 2025-07-04 | Moderate High | — | 29 | 08GA077 SEYMOUR RIVER BELOW ORCHID CREEK |  |
| 2024-09-12 | Moderate Low | 13 | 7.5 | 08GA076 STAWAMUS RIVER AT HIGHWAY NO. 99 |  |
| 2024-08-30 | Moderate High | 22 | 12 | 08GA076 STAWAMUS RIVER AT HIGHWAY NO. 99 |  |
| 2024-08-24 | High | 60 | 29 | 08GA076 STAWAMUS RIVER AT HIGHWAY NO. 99 |  |
| 2024-08-22 | Moderate Low | 20 | 9.1 | 08GA076 STAWAMUS RIVER AT HIGHWAY NO. 99 |  |
| 2024-08-16 | Moderate | 19 | 8.5 | 08GA076 STAWAMUS RIVER AT HIGHWAY NO. 99 |  |
| 2022-10-13 | Moderate Low | 13 | 6.2 | 08GA076 STAWAMUS RIVER AT HIGHWAY NO. 99 |  |
| 2018-09-14 | Moderate High | — | — | — |  |

## High Falls Creek

29.0 km² catchment; 14 reports (2023-09-09 to 2026-09-20), 12 with a flow rating.

Anchor gauge: CHEAKAMUS RIVER ABOVE MILLAR CREEK (08GA072), picked automatically; 8 rated reports on days it has data (rank correlation 0.768).

- Moderate: under 698 cfs
- Moderate High: over 698 cfs

Its Jun–Oct daily flow: 10th percentile 420.2, median 981.8, 90th 1786.9 cfs.

Model-estimated canyon flow (8 reports, rank correlation 0.878):

- Moderate: under 11 cfs
- Moderate High: over 11 cfs

| Date | Rating | Anchor gauge cfs | Model cfs | Model's main donor that day | Quoted |
| --- | --- | --- | --- | --- | --- |
| 2026-09-20 | — | — | — | — |  |
| 2026-09-16 | Moderate High | — | — | — |  |
| 2026-08-24 | Moderate High | — | — | — |  |
| 2026-08-22 | Moderate High | — | — | — |  |
| 2026-08-20 | Moderate High | — | — | — |  |
| 2025-09-12 | Moderate High | 837 | 40 | 08GA072 CHEAKAMUS RIVER ABOVE MILLAR CREEK |  |
| 2025-09-08 | — | 1151 | 55 | 08GA072 CHEAKAMUS RIVER ABOVE MILLAR CREEK |  |
| 2025-09-01 | Moderate High | 961 | 48 | 08GA072 CHEAKAMUS RIVER ABOVE MILLAR CREEK |  |
| 2025-09-01 | Moderate High | 961 | 48 | 08GA072 CHEAKAMUS RIVER ABOVE MILLAR CREEK |  |
| 2024-09-21 | Moderate | 410 | 9.1 | 08GA076 STAWAMUS RIVER AT HIGHWAY NO. 99 |  |
| 2024-09-16 | Moderate High | 569 | 12 | 08GA076 STAWAMUS RIVER AT HIGHWAY NO. 99 |  |
| 2024-09-13 | Moderate | 583 | 11 | 08GA076 STAWAMUS RIVER AT HIGHWAY NO. 99 |  |
| 2023-09-21 | Moderate | 374 | 7.6 | 08GA076 STAWAMUS RIVER AT HIGHWAY NO. 99 |  |
| 2023-09-09 | Moderate | 463 | 6.8 | 08GA076 STAWAMUS RIVER AT HIGHWAY NO. 99 |  |
