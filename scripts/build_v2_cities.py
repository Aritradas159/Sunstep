"""Sprint 5 - Offline precomputation for V2 multi-city destinations.

Generates compact, runtime-safe deployment artifacts under:
    data/deploy/cities/<city_id>/
        graph.json
        meta.json
        shadows_08.geojson ... shadows_17.geojson

Supported V2 cities (600 m routing radius, 665 m building shadow context):
  - jaipur : Hawa Mahal & Bapu Bazaar, Jaipur  (26.9239, 75.8267)
  - agra   : Taj Ganj Heritage Walk, Agra      (27.1682, 78.0421)
  - mumbai : Kala Ghoda & Fort, Mumbai         (18.9281, 72.8321)

Does NOT overwrite or touch existing Connaught Place (`delhi`) files in `data/deploy/`.
Reuses existing `shaderoute` offline solar/shadow/exposure/routing modules and
caches all Overpass responses in `data/cache/`.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import geopandas as gpd  # noqa: E402
import networkx as nx  # noqa: E402
import pandas as pd  # noqa: E402
from pyproj import Transformer  # noqa: E402
from shapely.geometry import Point  # noqa: E402

from shaderoute import (  # noqa: E402
    CALCULATION_DATE,
    DEFAULT_BUILDING_HEIGHT_M,
    HOURS,
    METRES_PER_LEVEL,
    TIMEZONE,
    WALKING_SPEED_MPS,
)
from shaderoute.data import (  # noqa: E402
    POLYGON_TYPES,
    _is_missing,
    _polygonal_part,
    configure_osmnx,
    parse_height_m,
    parse_levels,
    resolve_height,
)
from shaderoute.exposure import (  # noqa: E402
    CORRIDOR_BUFFER_M,
    compute_graph_hourly_shade,
    oriented_edge_linestring,
)
from shaderoute.router import RouteNotFoundError, ShadeRouter  # noqa: E402
from shaderoute.shadows import (  # noqa: E402
    EXPORT_COORD_PRECISION,
    MAX_SHADOW_LENGTH_M,
    SIMPLIFY_TOLERANCE_M,
    compute_hourly_shadow_union,
    shadow_to_geojson,
)
from shaderoute.sun import MIN_ELEVATION_DEG, compute_hourly_solar_positions  # noqa: E402

DEPLOY_CITIES_DIR = PROJECT_ROOT / "data" / "deploy" / "cities"
HEIGHT_SOURCES = ("osm_height", "osm_levels", "default_fallback")
RETRY_WAITS_S = (10, 20)
_BUSY_MARKERS = ("502", "503", "504", "429", "at capacity", "Too Many Requests", "timed out")
OVERPASS_ENDPOINTS = (
    "https://overpass-api.de/api",
    "https://overpass.kumi.systems/api",
    "https://maps.mail.ru/osm/tools/overpass/api",
)

V2_CITIES: list[dict[str, Any]] = [
    {
        "id": "jaipur",
        "name": "Hawa Mahal & Bapu Bazaar, Jaipur",
        "short_label": "Jaipur",
        "center_lat": 26.9239,
        "center_lon": 75.8267,
        "routing_radius_m": 600.0,
        "building_context_radius_m": 665.0,
    },
    {
        "id": "agra",
        "name": "Taj Ganj Heritage Walk, Agra",
        "short_label": "Agra",
        "center_lat": 27.1682,
        "center_lon": 78.0421,
        "routing_radius_m": 600.0,
        "building_context_radius_m": 665.0,
    },
    {
        "id": "mumbai",
        "name": "Kala Ghoda & Fort, Mumbai",
        "short_label": "Mumbai",
        "center_lat": 18.9281,
        "center_lon": 72.8321,
        "routing_radius_m": 600.0,
        "building_context_radius_m": 665.0,
    },
]


def _with_polite_retry(ox, label: str, func, *args, **kwargs):
    """Retry Overpass queries politely across official OSM Overpass mirrors on 502/503/504/429."""
    last_exc: Exception | None = None
    for endpoint in OVERPASS_ENDPOINTS:
        ox.settings.overpass_url = endpoint
        for attempt, wait in enumerate((*RETRY_WAITS_S, None), start=1):
            try:
                return func(*args, **kwargs)
            except Exception as exc:
                last_exc = exc
                msg = str(exc)
                is_transient = any(m.lower() in msg.lower() for m in _BUSY_MARKERS)
                if not is_transient:
                    raise
                if wait is None:
                    print(f"    {endpoint} busy on {label}; trying next OSM Overpass mirror ...")
                    break
                print(
                    f"    {endpoint} busy on {label} (attempt {attempt}); retrying in {wait}s ...",
                    flush=True,
                )
                time.sleep(wait)
    assert last_exc is not None
    raise last_exc


def _pct(part: int, whole: int) -> float:
    return round(100.0 * part / whole, 1) if whole else 0.0


def _height_breakdown(buildings: gpd.GeoDataFrame) -> dict[str, Any]:
    total = int(len(buildings))
    counts = Counter(buildings["height_source"])
    return {
        "total": total,
        "counts": {s: int(counts.get(s, 0)) for s in HEIGHT_SOURCES},
        "percentages": {s: _pct(int(counts.get(s, 0)), total) for s in HEIGHT_SOURCES},
    }


def _graph_stats(graph: nx.MultiDiGraph) -> dict[str, Any]:
    lengths = [float(d.get("length", 0.0)) for _, _, d in graph.edges(data=True)]
    with_geom = sum(1 for _, _, d in graph.edges(data=True) if "geometry" in d)
    parallel = sum(1 for _u, _v, k in graph.edges(keys=True) if k > 0)
    return {
        "nodes": graph.number_of_nodes(),
        "directed_edges": graph.number_of_edges(),
        "parallel_edges_key_gt_0": parallel,
        "edges_with_curved_geometry": with_geom,
        "total_edge_length_m": round(sum(lengths), 1),
        "weakly_connected_components": nx.number_weakly_connected_components(graph),
        "strongly_connected_components": nx.number_strongly_connected_components(graph),
    }


def _clean_buildings(ox, context_ll, context_utm, routing_utm, crs):
    raw = _with_polite_retry(ox, "buildings", ox.features_from_polygon, context_ll, tags={"building": True})
    n_raw = len(raw)

    bldg = raw[raw.geometry.geom_type.isin(POLYGON_TYPES)].copy()
    non_polygon_dropped = n_raw - len(bldg)
    bldg = bldg.to_crs(crs)

    invalid_mask = ~bldg.is_valid
    invalid_repaired = int(invalid_mask.sum())
    if invalid_repaired:
        bldg.loc[invalid_mask, "geometry"] = bldg.loc[invalid_mask, "geometry"].make_valid()
    cleaned = gpd.GeoSeries(
        [_polygonal_part(g) for g in bldg.geometry], index=bldg.index, crs=crs
    )
    bldg = bldg.set_geometry(cleaned)
    keep = bldg.geometry.notna() & ~bldg.geometry.is_empty
    unrepairable_dropped = int((~keep).sum())
    bldg = bldg[keep]

    bldg = bldg[bldg.intersects(context_utm)].copy()

    empty = pd.Series([None] * len(bldg), index=bldg.index, dtype=object)
    height_tags = bldg["height"] if "height" in bldg.columns else empty
    level_tags = bldg["building:levels"] if "building:levels" in bldg.columns else empty

    resolved = [resolve_height(h, lv) for h, lv in zip(height_tags, level_tags)]
    bldg["height_m"] = [r[0] for r in resolved]
    bldg["height_source"] = [r[1] for r in resolved]
    bldg["within_routing_area"] = bldg.intersects(routing_utm)

    qa = {
        "raw_features_returned": int(n_raw),
        "non_polygon_features_dropped": int(non_polygon_dropped),
        "invalid_geometries_repaired": invalid_repaired,
        "unrepairable_geometries_dropped": unrepairable_dropped,
        "height_tag_present_but_unparseable": int(
            sum((not _is_missing(h)) and parse_height_m(h) is None for h in height_tags)
        ),
        "levels_tag_present_but_unparseable": int(
            sum((not _is_missing(lv)) and parse_levels(lv) is None for lv in level_tags)
        ),
    }
    return bldg, qa


def _export_graph_json(graph, crs, cfg: dict[str, Any], out_path: Path) -> int:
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
        "center_lat": cfg["center_lat"],
        "center_lon": cfg["center_lon"],
        "routing_radius_m": cfg["routing_radius_m"],
        "hours": list(HOURS),
        "nodes": nodes_out,
        "edges": edges_out,
    }
    out_path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    return out_path.stat().st_size


def _direction_label(slat: float, slon: float, elat: float, elon: float) -> str:
    dlat = elat - slat
    dlon = elon - slon
    ns = "North" if dlat > 0.0008 else ("South" if dlat < -0.0008 else "")
    ew = "East" if dlon > 0.0008 else ("West" if dlon < -0.0008 else "")
    return f"{ns}{ew}" or "Core Loop"


def _discover_verified_presets(
    router: ShadeRouter,
    city_id: str,
    short_label: str,
    target_count: int = 4,
) -> list[dict[str, Any]]:
    """Deterministically discover & verify high-shade-gain preset routes for a city."""
    rng = random.Random(42)
    nodes = sorted(router.graph.nodes())
    if len(nodes) < 2:
        return []

    node_coords = {
        int(nid): (float(d["lat"]), float(d["lon"]))
        for nid, d in router.graph.nodes(data=True)
    }

    candidates_16: list[dict[str, Any]] = []
    candidates_08: list[dict[str, Any]] = []
    seen: set[tuple[int, int]] = set()
    attempts = 0
    max_attempts = 450

    while attempts < max_attempts and len(seen) < 220:
        u, v = rng.sample(nodes, 2)
        if (u, v) in seen:
            continue
        seen.add((u, v))
        attempts += 1

        slat, slon = node_coords[u]
        elat, elon = node_coords[v]

        for hour, bucket in ((16, candidates_16), (8, candidates_08)):
            try:
                res = router.route(slat, slon, elat, elon, hour=hour, detour_budget_pct=10.0)
            except Exception:
                continue
            # Ensure exact snapping back to the chosen node IDs
            if int(res["origin_node"]) != u or int(res["dest_node"]) != v:
                continue
            fm = res["fastest_route"]["metrics"]
            sm = res["shade_route"]["metrics"]
            dist = fm["distance_m"]
            if not (240.0 <= dist <= 1150.0):
                continue
            bucket.append(
                {
                    "u": u,
                    "v": v,
                    "start": [slat, slon],
                    "end": [elat, elon],
                    "hour": hour,
                    "dist": dist,
                    "gain": sm["shade_gained_pct"],
                    "detour": sm["detour_pct"],
                    "alt": res["alternative_found"],
                }
            )

    candidates_16.sort(key=lambda c: (-c["gain"], -c["dist"], c["u"], c["v"]))
    candidates_08.sort(key=lambda c: (-c["gain"], -c["dist"], c["u"], c["v"]))

    selected: list[dict[str, Any]] = []
    used_nodes: set[int] = set()

    def _pick_from(pool: list[dict[str, Any]], limit: int) -> None:
        for c in pool:
            if len(selected) >= limit:
                break
            if c["u"] in used_nodes or c["v"] in used_nodes:
                continue
            used_nodes.add(c["u"])
            used_nodes.add(c["v"])
            selected.append(c)

    # Pick 3 afternoon (16:00) routes + 1 morning (08:00) route for variety
    _pick_from(candidates_16, min(3, target_count))
    _pick_from(candidates_08, target_count)
    if len(selected) < target_count:
        _pick_from(candidates_16, target_count)

    presets: list[dict[str, Any]] = []
    for idx, c in enumerate(selected, start=1):
        direction = _direction_label(c["start"][0], c["start"][1], c["end"][0], c["end"][1])
        time_tag = "Morning" if c["hour"] == 8 else "Afternoon"
        if c["alt"] and c["gain"] > 0:
            desc = (
                f"{direction} {time_tag.lower()} walk "
                f"({c['dist']:.0f} m fastest; +{c['gain']:.1f} pp shade at {c['hour']:02d}:00)."
            )
        else:
            desc = f"{direction} {time_tag.lower()} walk ({c['dist']:.0f} m fastest at {c['hour']:02d}:00)."

        presets.append(
            {
                "id": f"{city_id}-preset-{idx}",
                "name": f"{short_label} Walk #{idx} — {direction} ({time_tag})",
                "description": desc,
                "start": c["start"],
                "end": c["end"],
                "origin_node": int(c["u"]),
                "dest_node": int(c["v"]),
                "recommended_hour": int(c["hour"]),
            }
        )
    return presets


def build_city(ox, cfg: dict[str, Any]) -> dict[str, Any]:
    city_id = cfg["id"]
    out_dir = DEPLOY_CITIES_DIR / city_id
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"\n=== Building {city_id.upper()}: {cfg['name']} ===")
    center_utm, utm_crs = ox.projection.project_geometry(
        Point(cfg["center_lon"], cfg["center_lat"])
    )
    routing_utm = center_utm.buffer(cfg["routing_radius_m"], quad_segs=32)
    context_utm = center_utm.buffer(cfg["building_context_radius_m"], quad_segs=32)
    routing_ll, _ = ox.projection.project_geometry(routing_utm, crs=utm_crs, to_latlong=True)
    context_ll, _ = ox.projection.project_geometry(context_utm, crs=utm_crs, to_latlong=True)

    print("  1. Fetching walking network (600 m) ...")
    graph = _with_polite_retry(
        ox,
        f"{city_id} walking network",
        ox.graph_from_polygon,
        routing_ll,
        network_type="walk",
        simplify=True,
        retain_all=False,
        truncate_by_edge=False,
    )
    graph_proj = ox.project_graph(graph, to_crs=utm_crs)
    crs = graph_proj.graph["crs"]
    print(
        f"     {graph_proj.number_of_nodes()} nodes, "
        f"{graph_proj.number_of_edges()} directed edges ({crs})."
    )

    time.sleep(2)
    print("  2. Fetching & cleaning building footprints (665 m context) ...")
    buildings, qa = _clean_buildings(ox, context_ll, context_utm, routing_utm, crs)
    h_all = _height_breakdown(buildings)
    h_route = _height_breakdown(buildings[buildings["within_routing_area"]])
    print(
        f"     {len(buildings)} polygons | routing area heights: "
        f"{h_route['percentages']['osm_height']}% OSM height, "
        f"{h_route['percentages']['osm_levels']}% levels, "
        f"{h_route['percentages']['default_fallback']}% 9m default."
    )

    print("  3. Computing solar positions & hourly shadows (08:00–17:00 IST) ...")
    solar_positions = compute_hourly_solar_positions(
        date=CALCULATION_DATE,
        hours=HOURS,
        latitude=cfg["center_lat"],
        longitude=cfg["center_lon"],
        timezone=TIMEZONE,
    )
    hourly_shadow_parts: dict[int, list[Any]] = {}
    shadow_summary: dict[str, dict[str, Any]] = {}
    for h in HOURS:
        sp = solar_positions[h]
        merged, parts, casting_count = compute_hourly_shadow_union(
            buildings_gdf=buildings,
            azimuth_deg=sp.azimuth_deg,
            elevation_deg=sp.apparent_elevation_deg,
            clip_boundary=routing_utm,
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
        sh_path = out_dir / f"shadows_{h:02d}.geojson"
        sh_path.write_text(json.dumps(fc, separators=(",", ":")), encoding="utf-8")
        shadow_summary[f"{h:02d}"] = {
            "casting_buildings": casting_count,
            "shadow_polygon_parts": len(parts),
            "shadow_area_m2": fc["properties"]["shadow_area_m2"],
            "geojson_bytes": sh_path.stat().st_size,
        }

    print("  4. Computing hourly corridor shade fractions (STRtree) ...")
    edge_stats = compute_graph_hourly_shade(
        graph_proj, hourly_shadow_parts, buffer_m=CORRIDOR_BUFFER_M
    )

    graph_path = out_dir / "graph.json"
    graph_bytes = _export_graph_json(graph_proj, crs, cfg, graph_path)

    print("  5. Discovering & verifying preset routes ...")
    router = ShadeRouter.from_json_file(graph_path)
    presets = _discover_verified_presets(router, city_id, cfg["short_label"], target_count=4)
    for p in presets:
        print(f"     - {p['name']}: {p['description']}")

    meta = {
        "project": "Sunstep",
        "city_id": city_id,
        "schema_version": 1,
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "study_area": {
            "name": cfg["name"],
            "center_lat": cfg["center_lat"],
            "center_lon": cfg["center_lon"],
            "routing_radius_m": cfg["routing_radius_m"],
            "building_context_radius_m": cfg["building_context_radius_m"],
        },
        "timezone": TIMEZONE,
        "calculation_date": CALCULATION_DATE,
        "hours": list(HOURS),
        "walking_speed_mps": WALKING_SPEED_MPS,
        "crs": str(crs),
        "walking_graph": _graph_stats(graph_proj),
        "buildings": {
            "height_rules": {
                "1_osm_height": "OSM 'height' tag parsed as metres",
                "2_osm_levels": f"'building:levels' x {METRES_PER_LEVEL} m",
                "3_default_fallback": f"{DEFAULT_BUILDING_HEIGHT_M} m (assumption)",
            },
            "all_context": h_all,
            "routing_area_only": h_route,
            "cleaning_qa": qa,
        },
        "presets": presets,
        "precompute": {
            "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "min_elevation_deg": MIN_ELEVATION_DEG,
            "max_shadow_length_m": MAX_SHADOW_LENGTH_M,
            "corridor_buffer_m": CORRIDOR_BUFFER_M,
            "simplify_tolerance_m": SIMPLIFY_TOLERANCE_M,
            "coord_precision_decimals": EXPORT_COORD_PRECISION,
            "solar_positions": {f"{h:02d}": solar_positions[h].to_dict() for h in HOURS},
            "shadow_summary": shadow_summary,
            "edge_exposure_summary": {f"{h:02d}": edge_stats[h] for h in HOURS},
            "graph_json_bytes": graph_bytes,
        },
        "data_source": {
            "name": "OpenStreetMap contributors",
            "license": "ODbL 1.0",
            "url": "https://www.openstreetmap.org/copyright",
            "retrieved_via": "Overpass API (overpass-api.de) using OSMnx",
        },
        "limitations": [
            "Estimates geometric direct-sun exposure only; NOT air temperature or thermal comfort.",
            f"Buildings without OSM height or levels are assumed to be {DEFAULT_BUILDING_HEIGHT_M} m tall.",
            "Tree, awning, arcade and colonnade shade are not modelled.",
            "OSM completeness and accuracy vary; footprints may be missing or outdated.",
        ],
    }
    meta_path = out_dir / "meta.json"
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")

    city_bytes = sum(p.stat().st_size for p in out_dir.iterdir() if p.is_file())
    print(f"  Done {city_id}: {city_bytes:,} bytes ({city_bytes / (1024 * 1024):.3f} MB)")
    return {"city_id": city_id, "bytes": city_bytes, "presets": len(presets)}


def main() -> None:
    parser = argparse.ArgumentParser(description="Build V2 multi-city Sunstep deploy data.")
    parser.add_argument(
        "--only",
        nargs="+",
        choices=[c["id"] for c in V2_CITIES],
        help="Optional subset of cities to build (e.g. --only mumbai).",
    )
    args = parser.parse_args()

    ox = configure_osmnx()
    targets = [c for c in V2_CITIES if not args.only or c["id"] in args.only]
    summaries = []
    for idx, cfg in enumerate(targets):
        if idx > 0:
            print("\nPausing 4s before next Overpass city request ...", flush=True)
            time.sleep(4)
        summaries.append(build_city(ox, cfg))

    deploy_root = PROJECT_ROOT / "data" / "deploy"
    total_bytes = sum(
        p.stat().st_size for p in deploy_root.rglob("*") if p.is_file() and p.name != ".gitkeep"
    )
    print("\n=== ALL V2 CITIES COMPLETE ===")
    for s in summaries:
        print(f"  {s['city_id']:<8} {s['bytes']:>10,} bytes ({s['bytes']/(1024*1024):.3f} MB), {s['presets']} presets")
    print(f"  TOTAL data/deploy/ (incl. delhi): {total_bytes:,} bytes ({total_bytes/(1024*1024):.3f} MB)")


if __name__ == "__main__":
    main()
