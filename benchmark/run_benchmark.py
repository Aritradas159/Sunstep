"""Sprint 2 - Deterministic 200-pair ShadeRoute benchmark.

Run from the project root (inside the .venv), 100% offline:

    .venv\\Scripts\\python.exe benchmark\\run_benchmark.py

Evaluates 200 deterministic random origin-destination walking pairs (fixed seed)
across four scenarios:
- 12:00 IST with 5% detour budget
- 12:00 IST with 10% detour budget
- 16:00 IST with 5% detour budget
- 16:00 IST with 10% detour budget

Outputs
-------
- benchmark/results.csv   Row-by-row actual measurements (up to 800 rows)
- benchmark/summary.md    Human-readable summary table with mean & median gains
"""

from __future__ import annotations

import csv
import random
import statistics
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from shaderoute.router import RouteNotFoundError, ShadeRouter  # noqa: E402

GRAPH_JSON_PATH = PROJECT_ROOT / "data" / "deploy" / "graph.json"
RESULTS_CSV_PATH = PROJECT_ROOT / "benchmark" / "results.csv"
SUMMARY_MD_PATH = PROJECT_ROOT / "benchmark" / "summary.md"

RANDOM_SEED = 42
TARGET_VALID_PAIRS = 200
MIN_WALK_DISTANCE_M = 150.0  # Exclude trivial same-corner hops
SCENARIOS: tuple[tuple[int, float], ...] = (
    (12, 5.0),
    (12, 10.0),
    (16, 5.0),
    (16, 10.0),
)


def sample_valid_od_pairs(
    router: ShadeRouter,
    target_pairs: int = TARGET_VALID_PAIRS,
    min_distance_m: float = MIN_WALK_DISTANCE_M,
    seed: int = RANDOM_SEED,
) -> tuple[list[tuple[int, int]], int, int]:
    """Deterministically sample valid connected OD node pairs.

    Returns (valid_pairs, attempted_count, failed_count).
    """
    rng = random.Random(seed)
    nodes = sorted(router.graph.nodes())
    if len(nodes) < 2:
        return [], 0, 0

    seen: set[tuple[int, int]] = set()
    valid: list[tuple[int, int]] = []
    attempted = 0
    failed = 0
    max_attempts = target_pairs * 25

    while len(valid) < target_pairs and attempted < max_attempts:
        u, v = rng.sample(nodes, 2)
        if (u, v) in seen:
            continue
        seen.add((u, v))
        attempted += 1
        try:
            probe = router.route_by_nodes(u, v, hour=12, detour_budget_pct=0.0)
        except RouteNotFoundError:
            failed += 1
            continue
        if probe["fastest_route"]["metrics"]["distance_m"] < min_distance_m:
            failed += 1
            continue
        valid.append((u, v))

    return valid, attempted, failed


def main() -> None:
    if not GRAPH_JSON_PATH.exists():
        raise FileNotFoundError(f"Missing {GRAPH_JSON_PATH}. Run scripts/02_precompute.py first.")

    router = ShadeRouter.from_json_file(GRAPH_JSON_PATH)
    pairs, attempted, failed = sample_valid_od_pairs(router)
    print(
        f"Sampled {len(pairs)} valid OD pairs (attempted={attempted}, "
        f"rejected/failed={failed}, seed={RANDOM_SEED}, min_walk={MIN_WALK_DISTANCE_M:.0f} m)."
    )

    rows: list[dict] = []
    scenario_stats: list[dict] = []

    for hour, budget in SCENARIOS:
        abs_pp_all: list[float] = []
        rel_pct_all: list[float] = []
        improved_count = 0
        scenario_failures = 0

        for idx, (u, v) in enumerate(pairs, start=1):
            try:
                res = router.route_by_nodes(u, v, hour=hour, detour_budget_pct=budget)
            except RouteNotFoundError:
                scenario_failures += 1
                continue

            fm = res["fastest_route"]["metrics"]
            sm = res["shade_route"]["metrics"]

            abs_pp = round(fm["sun_exposure_pct"] - sm["sun_exposure_pct"], 2)
            rel_pct = (
                round(100.0 * (fm["sun_exposed_m"] - sm["sun_exposed_m"]) / fm["sun_exposed_m"], 2)
                if fm["sun_exposed_m"] > 0.0
                else 0.0
            )
            improved = res["alternative_found"] and abs_pp > 0.0
            if improved:
                improved_count += 1

            abs_pp_all.append(abs_pp)
            rel_pct_all.append(rel_pct)

            rows.append(
                {
                    "pair_id": idx,
                    "origin_node": u,
                    "dest_node": v,
                    "hour": hour,
                    "detour_budget_pct": budget,
                    "fastest_distance_m": fm["distance_m"],
                    "shade_distance_m": sm["distance_m"],
                    "detour_pct": sm["detour_pct"],
                    "fastest_sun_exposure_pct": fm["sun_exposure_pct"],
                    "shade_sun_exposure_pct": sm["sun_exposure_pct"],
                    "fastest_sun_exposed_m": fm["sun_exposed_m"],
                    "shade_sun_exposed_m": sm["sun_exposed_m"],
                    "abs_reduction_pp": abs_pp,
                    "rel_reduction_pct": rel_pct,
                    "alternative_found": res["alternative_found"],
                    "selected_penalty_weight": res["selected_penalty_weight"],
                }
            )

        n_eval = len(abs_pp_all)
        stat = {
            "hour": hour,
            "detour_budget_pct": budget,
            "valid_pairs": n_eval,
            "failed_pairs": scenario_failures,
            "improved_pairs": improved_count,
            "improved_pct": round(100.0 * improved_count / n_eval, 1) if n_eval else 0.0,
            "mean_abs_pp": round(statistics.mean(abs_pp_all), 2) if n_eval else 0.0,
            "median_abs_pp": round(statistics.median(abs_pp_all), 2) if n_eval else 0.0,
            "mean_rel_pct": round(statistics.mean(rel_pct_all), 2) if n_eval else 0.0,
            "median_rel_pct": round(statistics.median(rel_pct_all), 2) if n_eval else 0.0,
            "max_abs_pp": round(max(abs_pp_all), 2) if n_eval else 0.0,
        }
        scenario_stats.append(stat)

    # Write benchmark/results.csv
    fieldnames = list(rows[0].keys()) if rows else []
    with RESULTS_CSV_PATH.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    # Write benchmark/summary.md
    md_lines = [
        "# ShadeRoute — Sprint 2 Benchmark Summary",
        "",
        f"- **Random seed:** `{RANDOM_SEED}`",
        f"- **Valid OD pairs evaluated:** `{len(pairs)}` (target: `{TARGET_VALID_PAIRS}`, "
        f"minimum walk distance: `{MIN_WALK_DISTANCE_M:.0f} m`)",
        f"- **Sampling attempts:** `{attempted}` (`{failed}` rejected/too-short or disconnected)",
        "- **Metric note:** Sun exposure measures estimated geometric direct-sun exposure over a "
        "4.5 m buffered pedestrian corridor from building shadows only (tree shade excluded).",
        "",
        "| Scenario | Valid Pairs | Pairs Improved | Mean Abs Reduction (pp) | Median Abs Reduction (pp) | Mean Rel Reduction (%) | Median Rel Reduction (%) | Max Abs Reduction (pp) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for st in scenario_stats:
        label = f"{st['hour']:02d}:00 IST, {st['detour_budget_pct']:.0f}% detour"
        md_lines.append(
            f"| {label} | {st['valid_pairs']} | {st['improved_pairs']} ({st['improved_pct']}%) | "
            f"{st['mean_abs_pp']:.2f} pp | {st['median_abs_pp']:.2f} pp | "
            f"{st['mean_rel_pct']:.2f}% | {st['median_rel_pct']:.2f}% | {st['max_abs_pp']:.2f} pp |"
        )
    md_lines += [
        "",
        "## Definitions",
        "",
        "- **Absolute reduction (pp):** `fastest_sun_exposure_pct - shade_sun_exposure_pct` (percentage points).",
        "- **Relative reduction (%):** `100 * (fastest_sun_exposed_m - shade_sun_exposed_m) / fastest_sun_exposed_m`.",
        "- All 200 valid pairs (including pairs where the fastest route was already the best option within budget) are included in the mean and median.",
        "",
    ]
    SUMMARY_MD_PATH.write_text("\n".join(md_lines), encoding="utf-8")

    print()
    print("\n".join(md_lines))
    print(f"Wrote {RESULTS_CSV_PATH.relative_to(PROJECT_ROOT)} ({len(rows)} rows)")
    print(f"Wrote {SUMMARY_MD_PATH.relative_to(PROJECT_ROOT)}")


if __name__ == "__main__":
    main()
