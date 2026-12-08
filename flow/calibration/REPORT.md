# Flow model calibration (Washington Cascades)

Backtest: each of 17 small gauged creeks (≤60 sq mi, no dam above) is treated as an ungauged canyon and predicted day by day from the other gauges, 2018-10-01 to 2026-09-30. "Typical error" is the median daily miss; summer is June–October.

| | Before | After |
|---|---|---|
| Typical error, whole year (avg over creeks) | ±61% | ±54% |
| Typical error, summer | ±91% | ±74% |
| Typical error, median creek | ±40% | ±35% |
| Days within -33%/+50% | 55% | 64% |
| Days within 2x | 76% | 79% |
| Days in the right flow band | 70% | 74% |
| Held out (2-fold, creeks the tuning never saw): whole year / summer / median creek | | ±60% / ±79% / ±37% |

Flows under 1 cfs count as 1 cfs, so creeks going dry don't swamp the score.

## Settings

| Setting | Before | After |
|---|---|---|
| exponent | 0.85 | 1.2 |
| dist_scale_km | 40.0 | 15 |
| same_basin_bonus | 0.0 | 0.0 |
| elev_scale_m | 0.0 | 0.0 |
| max_donors | 3 | 3 |
| weight_power | 1.0 | 1.0 |

## Error model

Typical error (as ln) ≈ -0.203 + 1.2856 × decades of size mismatch + 0.4054 × (km to best donor / 10) + -0.1694 × same basin (residual sd 0.3715, 17 creeks).

## Per creek (after tuning)

| Gauge | Creek | Area km² | Typical error | Summer | Bias | Band hit | Best donor | Ratio | km | Before |
|---|---|---|---|---|---|---|---|---|---|---|
| 12114500 | Cedar River Below Bear Creek Near Cedar Falls, Wa | 66 | ±10% | ±14% | -1% | 93% | Cedar River Near Cedar Falls, Wa | 0.624 | 6.5 | ±13% |
| 12115000 | Cedar River Near Cedar Falls, Wa | 105 | ±12% | ±14% | +9% | 89% | Sf Snoqualmie River Ab Alice Creek Nea | 0.978 | 5.8 | ±11% |
| 12135000 | Wallace River At Gold Bar, Wa | 49 | ±14% | ±19% | +3% | 92% | South Fork Sultan River Near Sultan, W | 1.638 | 10.2 | ±15% |
| 12143400 | Sf Snoqualmie River Ab Alice Creek Near Garcia, Wa | 108 | ±15% | ±20% | -10% | 87% | Cedar River Near Cedar Falls, Wa | 1.022 | 5.8 | ±15% |
| 12137290 | South Fork Sultan River Near Sultan, Wa | 30 | ±19% | ±17% | -14% | 87% | Wallace River At Gold Bar, Wa | 0.611 | 10.2 | ±33% |
| 12178100 | Newhalem Creek Near Newhalem, Wa | 70 | ±21% | ±30% | +13% | 78% | Bacon Creek Below Oakes Creek Near Mar | 0.541 | 12.8 | ±46% |
| 12180500 | Diobsud Creek Near Marblemount, Wa | 66 | ±27% | ±36% | +22% | 78% | Bacon Creek Below Oakes Creek Near Mar | 0.511 | 5 | ±82% |
| 12147470 | Nf Tolt River Above Yellow Creek Nr Carnation, Wa | 86 | ±29% | ±28% | -22% | 85% | Nf Snoqualmie River Near Snoqualmie Fa | 0.52 | 11.9 | ±60% |
| 12147600 | South Fork Tolt River Near Index, Wa | 14 | ±35% | ±38% | -23% | 78% | Nf Tolt River Above Yellow Creek Nr Ca | 0.16 | 10.8 | ±40% |
| 12115500 | Rex River Near Cedar Falls, Wa | 35 | ±36% | ±104% | -25% | 83% | Boulder Creek Near Cedar Falls, Wa | 2.888 | 2.8 | ±36% |
| 12115700 | Boulder Creek Near Cedar Falls, Wa | 12 | ±41% | ±109% | +37% | 73% | Rex River Near Cedar Falls, Wa | 0.346 | 2.8 | ±73% |
| 12096865 | Huckleberry Creek Near Greenwater, Wa | 91 | ±47% | ±164% | -16% | 65% | Greenwater River At Greenwater, Wa | 0.478 | 10.6 | ±79% |
| 12179900 | Bacon Creek Below Oakes Creek Near Marblemount, Wa | 129 | ±49% | ±28% | -33% | 65% | Diobsud Creek Near Marblemount, Wa | 1.957 | 5 | ±36% |
| 12145500 | Raging River Near Fall City, Wa | 79 | ±50% | ±49% | -16% | 71% | Issaquah Creek Near Mouth Near Issaqua | 0.541 | 10.5 | ±40% |
| 12097820 | Clearwater River Near Buckley, Wa | 89 | ±82% | ±167% | +7% | 56% | Huckleberry Creek Near Greenwater, Wa | 0.977 | 16.6 | ±76% |
| 12117000 | Taylor Creek Near Selleck, Wa | 45 | ±142% | ±185% | -59% | 47% | Issaquah Creek Near Hobart, Wa | 0.977 | 14.3 | ±123% |
| 12116100 | Canyon Creek Near Cedar Falls, Wa | 0 | ±950% | ±1000% | -90% | 25% | Boulder Creek Near Cedar Falls, Wa | 0.041 | 8.1 | ±728% |
