"""Sprint 2 - Offline precomputation of hourly shadows, corridor shade, and runtime graph.

Run from the project root (inside the .venv), 100% offline:

    .venv\\Scripts\\python.exe scripts\\02_precompute.py

Inputs (read-only; never modified or redownloaded)
--------------------------------------------------
- data/processed/walk_graph.graphml
- data/processed/buildings.gpkg
- data/deploy/metadata.json   (Sprint 1 audit metadata is preserved)

Outputs (compact JSON/GeoJSON only; no pickle)
----------------------------------------------
- data/deploy/shadows_08.geojson ... data/deploy/shadows_17.geojson
- data/deploy/graph.json
- data/deploy/metadata.json   (updated with solar, shadow, and exposure summaries)
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import geopandas as gpd  # noqa: E402
import osmnx as ox  # noqa: E402
from pyproj import Transformer  # noqa: E402
from shapely.geometry import Point  # noqa: E402

from shaderoute import (  # noqa: E402
    CALCULATION_DATE,
    CENTER_LAT,
    CENTER_LON,
    HOURS,
    ROUTING_RADIUS_M,
    TIMEZONE,
)
from shaderoute.exposure import (  # noqa: E402
    CORRIDOR_BUFFER_M,
    compute_graph_hourly_shade,
    oriented_edge_linestring,
)
from shaderoute.shadows import (  # noqa: E402
    EXPORT_COORD_PRECISION,
    MAX_SHADOW_LENGTH_M,
    SIMPLIFY_TOLERANCE_M,
    compute_hourly_shadow_union,
    shadow_to_geojson,
)
from shaderoute.sun import MIN_ELEVATION_DEG, compute_hourly_solar_positions  # noqa: E402

PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
DEPLOY_DIR = PROJECT_ROOT / "data" / "deploy"
GRAPHML_PATH = PROCESSED_DIR / "walk_graph.graphml"
BUILDINGS_PATH = PROCESSED_DIR / "buildings.gpkg"
METADATA_PATH = DEPLOY_DIR / "metadata.json"
GRAPH_JSON_PATH = DEPLOY_DIR / "graph.json"


def _build_routing_boundary_utm(crs: Any):
    to_utm = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    cx, cy = to_utm.transform(CENTER_LON, CENTER_LAT)
    return Point(cx, cy).buffer(ROUTING_RADIUS_M, quad_segs=32)


def _export_graph_json(graph: Any, crs: Any, out_path: Path) -> int:
    """Export the projected MultiDiGraph to a compact, runtime-safe JSON file."""
    to_wgs84 = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)

    nodes_out: list[dict[str, Any]] = []
    for node_id, data in graph.nodes(data=True):
        lon, lat = to_wgs84.transform(float(data["x"]), float(data["y"]))
        nodes_out.append(
            {
                "id": int(node_id),
                "lat": round(lat, EXPORT_COORD_PRECISION),
                "lon": round(lon, EXPORT_COORD_PRECISION),
            }
        )

    edges_out: list[dict[str, Any]] = []
    for u, v, k, data in graph.edges(keys=True, data=True):
        line_utm = oriented_edge_linestring(graph, u, v, data)
        coords_ll: list[list[float]] = []
        for x, y in line_utm.coords:
            lon, lat = to_wgs84.transform(float(x), float(y))
            pt = [round(lon, EXPORT_COORD_PRECISION), round(lat, EXPORT_COORD_PRECISION)]
            if not coords_ll or coords_ll[-1] != pt:
                coords_ll.append(pt)
        if len(coords_ll) == 1:
            coords_ll.append(coords_ll[0])

        edge_rec: dict[str, Any] = {
            "u": int(u),
            "v": int(v),
            "key": int(k),
            "length": round(float(data.get("length", 0.0)), 2),
            "coords": coords_ll,
        }
        for h in HOURS:
            attr = f"shade_{h:02d}"
            edge_rec[attr] = round(float(data.get(attr, 0.0)), 4)
        edges_out.append(edge_rec)

    payload = {
        "schema_version": 1,
        "center_lat": CENTER_LAT,
        "center_lon": CENTER_LON,
        "routing_radius_m": ROUTING_RADIUS_M,
        "hours": list(HOURS),
        "nodes": nodes_out,
        "edges": edges_out,
    }
    encoded = json.dumps(payload, separators=(",", ":"))
    out_path.write_text(encoded, encoding="utf-8")
    return out_path.stat().st_size


def main() -> None:
    if not GRAPHML_PATH.exists() or not BUILDINGS_PATH.exists():
        raise FileNotFoundError(
            "Processed Sprint 1 files missing. Expected walk_graph.graphml and buildings.gpkg "
            f"in {PROCESSED_DIR}."
        )

    DEPLOY_DIR.mkdir(parents=True, exist_ok=True)
    existing_meta = (
        json.loads(METADATA_PATH.read_text(encoding="utf-8"))
        if METADATA_PATH.exists()
        else {}
    )

    print("1. Loading processed walking graph and building footprints (offline) ...")
    graph = ox.load_graphml(GRAPHML_PATH)
    buildings = gpd.read_file(BUILDINGS_PATH)
    crs = graph.graph["crs"]
    if str(buildings.crs) != str(crs):
        buildings = buildings.to_crs(crs)
    routing_boundary = _build_routing_boundary_utm(crs)

    print(
        f"   Loaded {graph.number_of_nodes()} nodes, {graph.number_of_edges()} directed edges, "
        f"{len(buildings)} building polygons in {crs}."
    )

    print(f"\n2. Computing hourly solar positions ({CALCULATION_DATE}, {TIMEZONE}) ...")
    solar_positions = compute_hourly_solar_positions()
    print(f"   {'Hour':<6} {'Timestamp':<26} {'Azimuth(deg)':>13} {'Elevation(deg)':>15} {'Shadows?'}")
    for h in HOURS:
        sp = solar_positions[h]
        print(
            f"   {h:02d}:00  {sp.timestamp:<26} {sp.azimuth_deg:>13.3f} "
            f"{sp.apparent_elevation_deg:>15.3f} {'yes' if sp.casts_shadows else 'skip'}"
        )

    print("\n3. Generating and exporting hourly building shadows (clipped to 800 m) ...")
    hourly_shadow_parts: dict[int, list[Any]] = {}
    shadow_summary: dict[str, dict[str, Any]] = {}

    for h in HOURS:
        sp = solar_positions[h]
        merged, parts, casting_count = compute_hourly_shadow_union(
            buildings_gdf=buildings,
            azimuth_deg=sp.azimuth_deg,
            elevation_deg=sp.apparent_elevation_deg,
            clip_boundary=routing_boundary,
            min_elevation_deg=MIN_ELEVATION_DEG,
        )
        hourly_shadow_parts[h] = parts

        fc = shadow_to_geojson(
            shadow_geom=merged,
            source_crs=crs,
            hour=h,
            azimuth_deg=sp.azimuth_deg,
            elevation_deg=sp.apparent_elevation_deg,
            simplify_tolerance_m=SIMPLIFY_TOLERANCE_M,
            precision=EXPORT_COORD_PRECISION,
        )
        out_file = DEPLOY_DIR / f"shadows_{h:02d}.geojson"
        out_file.write_text(json.dumps(fc, separators=(",", ":")), encoding="utf-8")
        size_b = out_file.stat().st_size

        area_m2 = fc["properties"]["shadow_area_m2"]
        shadow_summary[f"{h:02d}"] = {
            "casting_buildings": casting_count,
            "shadow_polygon_parts": len(parts),
            "shadow_area_m2": area_m2,
            "geojson_bytes": size_b,
        }
        print(
            f"   {h:02d}:00 -> {casting_count} buildings, {len(parts):>3} union parts, "
            f"area={area_m2:>9.1f} m^2, file={size_b / 1024:>6.1f} KB"
        )

    print(f"\n4. Computing hourly corridor shade fractions (buffer={CORRIDOR_BUFFER_M} m, STRtree) ...")
    edge_stats = compute_graph_hourly_shade(graph, hourly_shadow_parts, buffer_m=CORRIDOR_BUFFER_M)
    for h in HOURS:
        st = edge_stats[h]
        print(
            f"   {h:02d}:00 -> shaded edges: {st['edges_with_any_shade']:>4}/{st['edges']}, "
            f"mean shade: {st['mean_shade_fraction'] * 100:>5.1f}%, "
            f"max shade: {st['max_shade_fraction'] * 100:>5.1f}%"
        )

    print("\n5. Exporting runtime graph (data/deploy/graph.json) ...")
    graph_bytes = _export_graph_json(graph, crs, GRAPH_JSON_PATH)
    print(f"   Wrote {GRAPH_JSON_PATH.relative_to(PROJECT_ROOT)} ({graph_bytes / 1024:.1f} KB)")

    # Preserve all Sprint 1 metadata and add Sprint 2 precompute details.
    existing_meta["precompute"] = {
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "min_elevation_deg": MIN_ELEVATION_DEG,
        "max_shadow_length_m": MAX_SHADOW_LENGTH_M,
        "corridor_buffer_m": CORRIDOR_BUFFER_M,
        "simplify_tolerance_m": SIMPLIFY_TOLERANCE_M,
        "coord_precision_decimals": EXPORT_COORD_PRECISION,
        "exposure_note": (
            "Corridor shade fraction estimates geometric direct-sun exposure over a 4.5 m "
            "buffered pedestrian corridor from building shadows only; NOT air temperature."
        ),
        "solar_positions": {f"{h:02d}": solar_positions[h].to_dict() for h in HOURS},
        "shadow_summary": shadow_summary,
        "edge_exposure_summary": {f"{h:02d}": edge_stats[h] for h in HOURS},
        "graph_json_bytes": graph_bytes,
    }
    METADATA_PATH.write_text(json.dumps(existing_meta, indent=2), encoding="utf-8")

    # Report total size of data/deploy/
    deploy_files = sorted(
        p for p in DEPLOY_DIR.iterdir() if p.is_file() and p.name != ".gitkeep"
    )
    total_bytes = sum(p.stat().st_size for p in deploy_files)
    print("\n6. Deployment bundle summary (data/deploy/):")
    for p in deploy_files:
        print(f"   {p.name:<24} {p.stat().st_size:>10,} bytes ({p.stat().st_size / 1024:>6.1f} KB)")
    print(
        f"   TOTAL                    {total_bytes:>10,} bytes "
        f"({total_bytes / (1024 * 1024):.3f} MB)"
    )


if __name__ == "__main__":
    main()
