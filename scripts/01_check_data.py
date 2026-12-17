"""Sprint 1 - Data acquisition and feasibility audit for ShadeRoute.

Run from the project root (inside the .venv):

    python scripts/01_check_data.py

First run: downloads OSM data from the Overpass API (overpass-api.de) and caches
the raw JSON responses in data/cache/. Later runs read from the cache and do not
touch the network.

Outputs
-------
data/height_report.txt              Human-readable audit report
data/deploy/metadata.json           Study-area facts + data-quality counts (deployed)
data/processed/walk_graph.graphml   Projected walking graph (UTM) for Sprint 2
data/processed/buildings.gpkg       Buildings with height_m / height_source (UTM)
data/processed/vegetation.gpkg      Vegetation audit features (UTM)

No pickle files are produced; only GraphML, GeoPackage, JSON and text.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))  # so `import shaderoute` works without installing

from shaderoute import (  # noqa: E402
    BUILDING_CONTEXT_RADIUS_M,
    CALCULATION_DATE,
    CENTER_LAT,
    CENTER_LON,
    DEFAULT_BUILDING_HEIGHT_M,
    HOURS,
    METRES_PER_LEVEL,
    ROUTING_RADIUS_M,
    TIMEZONE,
    WALKING_SPEED_MPS,
)
from shaderoute.data import load_study_data  # noqa: E402

DATA_DIR = PROJECT_ROOT / "data"
PROCESSED_DIR = DATA_DIR / "processed"
DEPLOY_DIR = DATA_DIR / "deploy"
REPORT_PATH = DATA_DIR / "height_report.txt"
METADATA_PATH = DEPLOY_DIR / "metadata.json"

HEIGHT_SOURCES = ("osm_height", "osm_levels", "default_fallback")


def pct(part: int, whole: int) -> float:
    return round(100.0 * part / whole, 1) if whole else 0.0


def height_breakdown(buildings) -> dict:
    total = int(len(buildings))
    counts = Counter(buildings["height_source"])
    return {
        "total": total,
        "counts": {s: int(counts.get(s, 0)) for s in HEIGHT_SOURCES},
        "percentages": {s: pct(int(counts.get(s, 0)), total) for s in HEIGHT_SOURCES},
    }


def vegetation_audit(veg, routing_boundary, veg_status: dict) -> dict:
    """Count mapped vegetation when available; never invent counts if unavailable."""
    if veg is None or veg_status.get("status") != "available":
        return {
            "status": "unavailable",
            "reason": veg_status.get("reason") or "Vegetation data unavailable.",
            "counts": None,
        }

    counts = {
        "natural_tree_points": 0,
        "natural_tree_row_lines": 0,
        "natural_wood_polygons": 0,
        "landuse_forest_polygons": 0,
        "leisure_park_polygons": 0,
        "park_area_in_routing_area_m2": 0.0,
        "trees_with_height_tag": 0,
        "trees_with_crown_diameter_tag": 0,
    }
    if len(veg) == 0:
        return {
            "status": "available",
            "reason": None,
            "counts": counts,
        }

    def col(name):
        return veg[name] if name in veg.columns else None

    natural, landuse, leisure = col("natural"), col("landuse"), col("leisure")
    gtype = veg.geometry.geom_type

    if natural is not None:
        trees = veg[(natural == "tree") & (gtype == "Point")]
        counts["natural_tree_points"] = int(len(trees))
        counts["natural_tree_row_lines"] = int(((natural == "tree_row") & gtype.isin(["LineString", "MultiLineString"])).sum())
        counts["natural_wood_polygons"] = int(((natural == "wood") & gtype.isin(["Polygon", "MultiPolygon"])).sum())
        if "height" in trees.columns:
            counts["trees_with_height_tag"] = int(trees["height"].notna().sum())
        if "diameter_crown" in trees.columns:
            counts["trees_with_crown_diameter_tag"] = int(trees["diameter_crown"].notna().sum())
    if landuse is not None:
        counts["landuse_forest_polygons"] = int(((landuse == "forest") & gtype.isin(["Polygon", "MultiPolygon"])).sum())
    if leisure is not None:
        parks = veg[(leisure == "park") & gtype.isin(["Polygon", "MultiPolygon"])]
        counts["leisure_park_polygons"] = int(len(parks))
        if len(parks):
            clipped = parks.geometry.intersection(routing_boundary)
            counts["park_area_in_routing_area_m2"] = round(float(clipped.area.sum()), 1)
    return {
        "status": "available",
        "reason": None,
        "counts": counts,
    }


def graph_stats(graph) -> dict:
    import networkx as nx

    lengths = [float(d.get("length", 0.0)) for _, _, d in graph.edges(data=True)]
    with_geom = sum(1 for _, _, d in graph.edges(data=True) if "geometry" in d)
    parallel = sum(1 for u, v, k in graph.edges(keys=True) if k > 0)
    return {
        "nodes": graph.number_of_nodes(),
        "directed_edges": graph.number_of_edges(),
        "parallel_edges_key_gt_0": parallel,
        "edges_with_curved_geometry": with_geom,
        "total_edge_length_m": round(sum(lengths), 1),
        "weakly_connected_components": nx.number_weakly_connected_components(graph),
        "strongly_connected_components": nx.number_strongly_connected_components(graph),
    }


def save_processed(study) -> None:
    import osmnx as ox

    PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
    ox.save_graphml(study.graph, PROCESSED_DIR / "walk_graph.graphml")

    def as_text_columns(gdf):
        """Store OSM tag columns as plain text so GeoPackage writing is predictable."""
        gdf = gdf.reset_index()
        for c in gdf.columns:
            if c != "geometry" and gdf[c].dtype == object:
                gdf[c] = gdf[c].astype("string")
        return gdf

    as_text_columns(study.buildings).to_file(PROCESSED_DIR / "buildings.gpkg", driver="GPKG")

    veg = study.vegetation
    if veg is not None and len(veg):
        keep = [c for c in ("natural", "landuse", "leisure", "height", "diameter_crown", "name", "geometry") if c in veg.columns]
        as_text_columns(veg[keep]).to_file(PROCESSED_DIR / "vegetation.gpkg", driver="GPKG")


def build_report(meta: dict) -> str:
    h_all = meta["buildings"]["all_context"]
    h_route = meta["buildings"]["routing_area_only"]
    g = meta["walking_graph"]
    v = meta["vegetation_audit"]
    qa = meta["buildings"]["cleaning_qa"]

    def hline(label, block, key):
        return f"  {label:<38}{block['counts'][key]:>6}  ({block['percentages'][key]:>5.1f}%)"

    lines = [
        "ShadeRoute - Sprint 1 data feasibility report",
        "=" * 60,
        f"Generated (UTC):     {meta['generated_utc']}",
        f"Study centre:        {CENTER_LAT}, {CENTER_LON} (Connaught Place, New Delhi)",
        f"Routing radius:      {ROUTING_RADIUS_M:.0f} m",
        f"Building context:    {BUILDING_CONTEXT_RADIUS_M:.0f} m (shadow casters only)",
        f"Metric CRS:          {meta['crs']}",
        "",
        "WALKING NETWORK (OSM network_type='walk', directed multigraph)",
        f"  Nodes:                               {g['nodes']}",
        f"  Directed edges:                      {g['directed_edges']}",
        f"  Parallel edges (key > 0):            {g['parallel_edges_key_gt_0']}",
        f"  Edges with curved geometry:          {g['edges_with_curved_geometry']}",
        f"  Total directed edge length:          {g['total_edge_length_m']:.0f} m",
        f"  Weakly connected components:         {g['weakly_connected_components']}",
        f"  Strongly connected components:       {g['strongly_connected_components']}",
        "",
        f"BUILDING HEIGHT SOURCES - all buildings within {BUILDING_CONTEXT_RADIUS_M:.0f} m (n={h_all['total']})",
        hline("OSM 'height' tag", h_all, "osm_height"),
        hline(f"'building:levels' x {METRES_PER_LEVEL} m", h_all, "osm_levels"),
        hline(f"Default {DEFAULT_BUILDING_HEIGHT_M} m (ASSUMPTION)", h_all, "default_fallback"),
        "",
        f"BUILDING HEIGHT SOURCES - buildings touching the {ROUTING_RADIUS_M:.0f} m routing area (n={h_route['total']})",
        hline("OSM 'height' tag", h_route, "osm_height"),
        hline(f"'building:levels' x {METRES_PER_LEVEL} m", h_route, "osm_levels"),
        hline(f"Default {DEFAULT_BUILDING_HEIGHT_M} m (ASSUMPTION)", h_route, "default_fallback"),
        "",
        "BUILDING CLEANING QA",
    ]
    lines += [f"  {k:<38}{val}" for k, val in qa.items()]
    lines += [
        "",
        f"VEGETATION AUDIT (within {ROUTING_RADIUS_M:.0f} m)",
        f"  {'status':<38}{v['status']}",
    ]
    if v["status"] == "available" and v.get("counts") is not None:
        lines += [f"  {k:<38}{val}" for k, val in v["counts"].items()]
    else:
        lines += [
            f"  {'reason':<38}{v.get('reason')}",
            f"  {'counts':<38}Not available (no counts fabricated)",
        ]
    lines += [
        "",
        "TREE SHADE DECISION",
        f"  {meta['tree_shade']['decision']}",
        f"  Reason: {meta['tree_shade']['reason']}",
        "",
        "IMPORTANT LIMITATIONS",
    ]
    lines += [f"  - {x}" for x in meta["limitations"]]
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="ShadeRoute Sprint 1 OSM data audit.")
    parser.add_argument(
        "--allow-network",
        action="store_true",
        help="Allow outbound Overpass API requests for any dataset missing from data/cache/.",
    )
    args = parser.parse_args()

    if args.allow_network:
        print("Loading OSM data (using data/cache/ where available; network enabled) ...")
    else:
        print("Loading OSM data from local data/cache/ only (no external network requests) ...")
    study = load_study_data(allow_network=args.allow_network)

    b = study.buildings
    veg_audit = vegetation_audit(study.vegetation, study.routing_boundary, study.vegetation_status)
    limitations = [
        "Estimates geometric direct-sun exposure only; NOT air temperature or thermal comfort.",
        f"Buildings without OSM height or levels are assumed to be {DEFAULT_BUILDING_HEIGHT_M} m tall.",
        "Tree, awning, arcade and colonnade shade are not modelled.",
        "OSM completeness and accuracy vary; footprints may be missing or outdated.",
    ]
    if veg_audit["status"] != "available":
        limitations.append(
            "OSM vegetation audit is unavailable (Overpass API returned HTTP 502); "
            "tree counts are omitted rather than estimated."
        )

    meta = {
        "project": "ShadeRoute",
        "schema_version": 1,
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "study_area": {
            "name": "Connaught Place, New Delhi, India",
            "center_lat": CENTER_LAT,
            "center_lon": CENTER_LON,
            "routing_radius_m": ROUTING_RADIUS_M,
            "building_context_radius_m": BUILDING_CONTEXT_RADIUS_M,
        },
        "timezone": TIMEZONE,
        "calculation_date": CALCULATION_DATE,
        "hours": HOURS,
        "walking_speed_mps": WALKING_SPEED_MPS,
        "crs": str(study.crs),
        "walking_graph": graph_stats(study.graph),
        "buildings": {
            "height_rules": {
                "1_osm_height": "OSM 'height' tag parsed as metres",
                "2_osm_levels": f"'building:levels' x {METRES_PER_LEVEL} m",
                "3_default_fallback": f"{DEFAULT_BUILDING_HEIGHT_M} m (assumption)",
            },
            "all_context": height_breakdown(b),
            "routing_area_only": height_breakdown(b[b["within_routing_area"]]),
            "cleaning_qa": study.building_qa,
        },
        "vegetation_audit": veg_audit,
        "tree_shade": {
            "included_in_hourly_shade": False,
            "decision": "Tree shade is EXCLUDED from hourly shade calculations.",
            "reason": (
                "A static canopy buffer is not a time-dependent shadow, and OSM lacks "
                "reliable canopy geometry and height for trees in this area."
            ),
        },
        "data_source": {
            "name": "OpenStreetMap contributors",
            "license": "ODbL 1.0",
            "url": "https://www.openstreetmap.org/copyright",
            "retrieved_via": "Overpass API (overpass-api.de) using OSMnx",
        },
        "limitations": limitations,
    }

    DEPLOY_DIR.mkdir(parents=True, exist_ok=True)
    METADATA_PATH.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    report = build_report(meta)
    REPORT_PATH.write_text(report, encoding="utf-8")
    save_processed(study)

    print()
    print(report)
    print(f"Wrote {REPORT_PATH.relative_to(PROJECT_ROOT)}")
    print(f"Wrote {METADATA_PATH.relative_to(PROJECT_ROOT)}")
    print(f"Wrote processed layers to {PROCESSED_DIR.relative_to(PROJECT_ROOT)}/")


if __name__ == "__main__":
    main()
