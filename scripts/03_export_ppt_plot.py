"""Sprint 2 - Export high-resolution Round 1 PPT preview plot.

Run from the project root (inside the .venv), 100% offline:

    .venv\\Scripts\\python.exe scripts\\03_export_ppt_plot.py

Generates `outputs/round1_preview.png` using actual computed Connaught Place
building shadows, walking network, fastest route, and ShadeRoute alternative.
"""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import geopandas as gpd  # noqa: E402
import matplotlib  # noqa: E402

matplotlib.use("Agg")  # Non-interactive backend for reliable offline PNG export
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402
from matplotlib.patches import Patch  # noqa: E402

from shaderoute import CALCULATION_DATE  # noqa: E402
from shaderoute.router import ShadeRouter  # noqa: E402

DEPLOY_DIR = PROJECT_ROOT / "data" / "deploy"
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
BENCHMARK_CSV = PROJECT_ROOT / "benchmark" / "results.csv"
OUTPUT_PNG = PROJECT_ROOT / "outputs" / "round1_preview.png"

PREVIEW_HOUR = 16
PREVIEW_DETOUR_BUDGET_PCT = 10.0


def _select_reproducible_od_pair(router: ShadeRouter) -> tuple[int, int]:
    """Pick a reproducible mid-length Connaught Place route from benchmark results."""
    if BENCHMARK_CSV.exists():
        candidates = []
        with BENCHMARK_CSV.open("r", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                if (
                    int(row["hour"]) == PREVIEW_HOUR
                    and float(row["detour_budget_pct"]) == PREVIEW_DETOUR_BUDGET_PCT
                    and row["alternative_found"] == "True"
                ):
                    dist = float(row["fastest_distance_m"])
                    gain = float(row["abs_reduction_pp"])
                    # Choose a clear 500-950 m walk with a strong real shade improvement
                    if 500.0 <= dist <= 950.0 and gain > 0.0:
                        candidates.append((gain, dist, int(row["origin_node"]), int(row["dest_node"])))
        if candidates:
            # Deterministic: highest real gain, then shortest distance, then node IDs
            candidates.sort(key=lambda t: (-t[0], t[1], t[2], t[3]))
            return candidates[0][2], candidates[0][3]

    # Fallback deterministic pair if benchmark CSV wasn't run yet
    nodes = sorted(router.graph.nodes())
    return nodes[0], nodes[len(nodes) // 2]


def main() -> None:
    graph_path = DEPLOY_DIR / "graph.json"
    shadows_path = DEPLOY_DIR / f"shadows_{PREVIEW_HOUR:02d}.geojson"
    metadata_path = DEPLOY_DIR / "metadata.json"
    buildings_path = PROCESSED_DIR / "buildings.gpkg"

    router = ShadeRouter.from_json_file(graph_path)
    meta = json.loads(metadata_path.read_text(encoding="utf-8"))
    origin_node, dest_node = _select_reproducible_od_pair(router)

    res = router.route_by_nodes(
        origin_node=origin_node,
        dest_node=dest_node,
        hour=PREVIEW_HOUR,
        detour_budget_pct=PREVIEW_DETOUR_BUDGET_PCT,
    )
    fm = res["fastest_route"]["metrics"]
    sm = res["shade_route"]["metrics"]
    sol = meta["precompute"]["solar_positions"][f"{PREVIEW_HOUR:02d}"]

    # Load layers in WGS84 for crisp geographic plotting
    buildings_wgs84 = gpd.read_file(buildings_path).to_crs("EPSG:4326")
    shadows_wgs84 = gpd.read_file(shadows_path)

    fig, ax = plt.subplots(figsize=(11, 9), dpi=300)
    fig.patch.set_facecolor("#F8FAFC")
    ax.set_facecolor("#F1F5F9")

    # 1. Subtle walking-network context
    for _u, _v, _k, data in router.graph.edges(keys=True, data=True):
        coords = data.get("coords")
        if coords and len(coords) >= 2:
            xs = [pt[0] for pt in coords]
            ys = [pt[1] for pt in coords]
            ax.plot(xs, ys, color="#CBD5E1", linewidth=0.55, alpha=0.85, zorder=1)

    # 2. Building shadows (16:00 IST -> sun in West -> shadows cast East)
    if len(shadows_wgs84) > 0:
        shadows_wgs84.plot(
            ax=ax,
            color="#334155",
            alpha=0.38,
            edgecolor="none",
            zorder=2,
        )

    # 3. Building footprints
    buildings_wgs84.plot(
        ax=ax,
        color="#94A3B8",
        edgecolor="#64748B",
        linewidth=0.35,
        alpha=0.85,
        zorder=3,
    )

    # 4. Fastest route (red dashed) & ShadeRoute (emerald solid)
    fast_coords = res["fastest_route"]["geojson"]["geometry"]["coordinates"]
    shade_coords = res["shade_route"]["geojson"]["geometry"]["coordinates"]

    ax.plot(
        [c[0] for c in fast_coords],
        [c[1] for c in fast_coords],
        color="#DC2626",
        linestyle="--",
        linewidth=3.0,
        zorder=5,
        label="Fastest route",
    )
    ax.plot(
        [c[0] for c in shade_coords],
        [c[1] for c in shade_coords],
        color="#059669",
        linestyle="-",
        linewidth=3.2,
        zorder=6,
        label="ShadeRoute",
    )

    # 5. Start & Destination pins
    start_pt = fast_coords[0]
    end_pt = fast_coords[-1]
    ax.scatter([start_pt[0]], [start_pt[1]], s=110, color="#1D4ED8", edgecolor="white", linewidth=1.8, zorder=7)
    ax.scatter([end_pt[0]], [end_pt[1]], s=110, color="#111827", edgecolor="white", linewidth=1.8, zorder=7)
    ax.annotate("Start", xy=(start_pt[0], start_pt[1]), xytext=(6, 6), textcoords="offset points",
                fontsize=9, fontweight="bold", color="#1E3A8A", zorder=8)
    ax.annotate("End", xy=(end_pt[0], end_pt[1]), xytext=(6, 6), textcoords="offset points",
                fontsize=9, fontweight="bold", color="#111827", zorder=8)

    # Zoom neatly around Connaught Place study area with slight margin
    all_lons = [c[0] for c in fast_coords + shade_coords]
    all_lats = [c[1] for c in fast_coords + shade_coords]
    pad_lon = max(0.0035, (max(all_lons) - min(all_lons)) * 0.45)
    pad_lat = max(0.0030, (max(all_lats) - min(all_lats)) * 0.45)
    ax.set_xlim(min(all_lons) - pad_lon, max(all_lons) + pad_lon)
    ax.set_ylim(min(all_lats) - pad_lat, max(all_lats) + pad_lat)

    # Aspect ratio correction for latitude ~28.63 N
    ax.set_aspect(1.0 / 0.8777)
    ax.set_xlabel("Longitude (°E)", fontsize=9, color="#334155")
    ax.set_ylabel("Latitude (°N)", fontsize=9, color="#334155")
    ax.tick_params(labelsize=8, colors="#475569")

    # Title (top) & subtitle (below title)
    fig.suptitle(
        f"ShadeRoute — Connaught Place, New Delhi ({CALCULATION_DATE}, {PREVIEW_HOUR:02d}:00 IST)",
        fontsize=13.5,
        fontweight="bold",
        color="#0F172A",
        y=0.965,
    )
    ax.set_title(
        f"Sun azimuth {sol['azimuth_deg']:.1f}° (West), elevation {sol['apparent_elevation_deg']:.1f}° "
        f"→ building shadows cast East | Detour budget: {PREVIEW_DETOUR_BUDGET_PCT:.0f}%",
        fontsize=9.5,
        color="#475569",
        pad=10,
    )

    # Legend
    legend_handles = [
        Line2D([0], [0], color="#DC2626", lw=2.8, ls="--", label="Fastest route"),
        Line2D([0], [0], color="#059669", lw=3.0, ls="-", label="ShadeRoute alternative"),
        Patch(facecolor="#94A3B8", edgecolor="#64748B", label="OSM buildings"),
        Patch(facecolor="#334155", alpha=0.42, label=f"{PREVIEW_HOUR:02d}:00 building shadows"),
    ]
    ax.legend(handles=legend_handles, loc="upper left", frameon=True, facecolor="white", framealpha=0.92, fontsize=8.5)

    # Comparison metrics card
    b_ctx = meta["buildings"]["all_context"]["percentages"]["default_fallback"]
    metrics_text = (
        f"ROUTE COMPARISON (OD nodes {origin_node} → {dest_node})\n"
        f"Fastest:    {fm['distance_m']:.0f} m  ({fm['walk_time_min']:.1f} min)  |  "
        f"Est. sun exposure: {fm['sun_exposure_pct']:.1f}% ({fm['sun_exposed_m']:.0f} m eq.)\n"
        f"ShadeRoute: {sm['distance_m']:.0f} m  ({sm['walk_time_min']:.1f} min)  |  "
        f"Est. sun exposure: {sm['sun_exposure_pct']:.1f}% ({sm['sun_exposed_m']:.0f} m eq.)\n"
        f"Shade gained: {sm['shade_gained_pct']:+.1f} pp   |   "
        f"Detour: +{sm['detour_pct']:.1f}% (+{sm['extra_time_min']:.2f} min)"
    )
    ax.text(
        0.5,
        0.025,
        metrics_text,
        transform=ax.transAxes,
        ha="center",
        va="bottom",
        fontsize=8.5,
        family="monospace",
        color="#0F172A",
        bbox=dict(boxstyle="round,pad=0.55", facecolor="white", edgecolor="#CBD5E1", alpha=0.95),
        zorder=9,
    )

    fig.text(
        0.5,
        0.012,
        f"Estimated geometric direct-sun exposure over 4.5 m pedestrian corridor (not air temperature).\n"
        f"Tree shade excluded; {b_ctx:.1f}% of context buildings use 9 m default height. Map data © OpenStreetMap contributors (ODbL 1.0).",
        ha="center",
        fontsize=7.8,
        color="#64748B",
    )

    OUTPUT_PNG.parent.mkdir(parents=True, exist_ok=True)
    plt.tight_layout(rect=[0, 0.045, 1, 0.935])
    fig.savefig(OUTPUT_PNG, dpi=300)
    plt.close(fig)

    print(f"Wrote {OUTPUT_PNG.relative_to(PROJECT_ROOT)} ({OUTPUT_PNG.stat().st_size:,} bytes)")
    print(f"OD nodes: {origin_node} -> {dest_node}")
    print(f"Fastest:    {fm}")
    print(f"ShadeRoute: {sm}")


if __name__ == "__main__":
    main()
