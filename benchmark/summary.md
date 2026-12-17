# ShadeRoute — Sprint 2 Benchmark Summary

- **Random seed:** `42`
- **Valid OD pairs evaluated:** `200` (target: `200`, minimum walk distance: `150 m`)
- **Sampling attempts:** `205` (`5` rejected/too-short or disconnected)
- **Metric note:** Sun exposure measures estimated geometric direct-sun exposure over a 4.5 m buffered pedestrian corridor from building shadows only (tree shade excluded).

| Scenario | Valid Pairs | Pairs Improved | Mean Abs Reduction (pp) | Median Abs Reduction (pp) | Mean Rel Reduction (%) | Median Rel Reduction (%) | Max Abs Reduction (pp) |
|---|---:|---:|---:|---:|---:|---:|---:|
| 12:00 IST, 5% detour | 200 | 25 (12.5%) | 0.13 pp | 0.00 pp | 0.05% | 0.00% | 3.20 pp |
| 12:00 IST, 10% detour | 200 | 25 (12.5%) | 0.13 pp | 0.00 pp | 0.05% | 0.00% | 3.20 pp |
| 16:00 IST, 5% detour | 200 | 92 (46.0%) | 3.16 pp | 0.00 pp | 2.67% | 0.00% | 24.00 pp |
| 16:00 IST, 10% detour | 200 | 110 (55.0%) | 5.09 pp | 1.10 pp | 3.78% | 0.82% | 25.50 pp |

## Definitions

- **Absolute reduction (pp):** `fastest_sun_exposure_pct - shade_sun_exposure_pct` (percentage points).
- **Relative reduction (%):** `100 * (fastest_sun_exposed_m - shade_sun_exposed_m) / fastest_sun_exposed_m`.
- All 200 valid pairs (including pairs where the fastest route was already the best option within budget) are included in the mean and median.
