"""Offline building-shadow geometry engine (metric UTM CRS).

OFFLINE ONLY. Never import this module from the deployed Vercel runtime.

How building shadows are computed
---------------------------------
1. Given solar azimuth (clockwise from North) and apparent elevation:
   - Shadow direction is directly opposite the sun:
       shadow_az = (azimuth + 180.0) % 360.0
   - Shadow length from trigonometry, capped at 60.0 m:
       shadow_len = min(height / tan(radians(elevation)), 60.0)
   - Horizontal offset in metres (UTM Easting = +x, Northing = +y):
       dx = shadow_len * sin(radians(shadow_az))
       dy = shadow_len * cos(radians(shadow_az))
2. For each building footprint (Polygon or MultiPolygon), we do NOT use
   `convex_hull`, because a convex hull fills in concave courtyards and L-shapes.
   Instead, we sweep every exterior and interior wall segment along (dx, dy)
   to form wall quadrilaterals, union them with the original and translated
   footprints, and subtract the original footprint so only the cast shadow remains.
3. All building shadows for an hour are merged with `shapely.unary_union` and
   clipped to the 800 m routing boundary before GeoJSON export.
"""

from __future__ import annotations

import math
from typing import Any

from pyproj import Transformer
from shapely import unary_union
from shapely.affinity import translate
from shapely.geometry import GeometryCollection, MultiPolygon, Polygon
from shapely.ops import transform as shapely_transform

from shaderoute.sun import MIN_ELEVATION_DEG

MAX_SHADOW_LENGTH_M = 60.0
SIMPLIFY_TOLERANCE_M = 0.5
EXPORT_COORD_PRECISION = 5


def shadow_vector(
    height_m: float,
    azimuth_deg: float,
    elevation_deg: float,
    min_elevation_deg: float = MIN_ELEVATION_DEG,
    max_shadow_length_m: float = MAX_SHADOW_LENGTH_M,
) -> tuple[float, float, float] | None:
    """Compute (dx, dy, shadow_len_m) in metric UTM coordinates.

    Returns None when elevation <= min_elevation_deg or height <= 0.
    """
    if elevation_deg <= min_elevation_deg or height_m <= 0.0:
        return None

    shadow_az = (azimuth_deg + 180.0) % 360.0
    tan_elev = math.tan(math.radians(elevation_deg))
    if tan_elev <= 0.0:
        return None

    shadow_len = min(height_m / tan_elev, max_shadow_length_m)
    az_rad = math.radians(shadow_az)
    dx = shadow_len * math.sin(az_rad)
    dy = shadow_len * math.cos(az_rad)
    # Snap IEEE-754 trigonometric noise (e.g. cos(270 deg) = -1.8e-16) to exact 0.0.
    if abs(dx) < 1e-12:
        dx = 0.0
    if abs(dy) < 1e-12:
        dy = 0.0
    return dx, dy, shadow_len


def _extract_polygonal(geom: Any, min_area_m2: float = 1e-4) -> Polygon | MultiPolygon | None:
    """Keep only non-sliver Polygon / MultiPolygon parts from any Shapely geometry."""
    if geom is None or geom.is_empty:
        return None
    if isinstance(geom, Polygon):
        return geom if geom.area >= min_area_m2 else None
    if isinstance(geom, MultiPolygon):
        polys = [p for p in geom.geoms if isinstance(p, Polygon) and p.area >= min_area_m2]
        if not polys:
            return None
        return polys[0] if len(polys) == 1 else MultiPolygon(polys)
    if isinstance(geom, GeometryCollection):
        polys = [g for g in geom.geoms if isinstance(g, (Polygon, MultiPolygon)) and g.area >= min_area_m2]
        if not polys:
            return None
        merged = unary_union(polys)
        return _extract_polygonal(merged, min_area_m2=min_area_m2)
    return None


def _sweep_ring_quads(coords: list[tuple[float, float]], dx: float, dy: float) -> list[Polygon]:
    """Create swept wall quadrilaterals for every edge of a linear ring."""
    quads: list[Polygon] = []
    for i in range(len(coords) - 1):
        x0, y0 = coords[i][0], coords[i][1]
        x1, y1 = coords[i + 1][0], coords[i + 1][1]
        # Skip zero-length segments or edges nearly parallel to the shadow vector
        cross = (x1 - x0) * dy - (y1 - y0) * dx
        if abs(cross) < 1e-9:
            continue
        quad = Polygon([
            (x0, y0),
            (x1, y1),
            (x1 + dx, y1 + dy),
            (x0 + dx, y0 + dy),
        ])
        if not quad.is_valid:
            quad = quad.buffer(0)
        if not quad.is_empty and quad.area > 1e-6:
            quads.append(quad)
    return quads


def _cast_single_polygon_shadow(
    poly: Polygon,
    dx: float,
    dy: float,
    subtract_footprint: bool = True,
) -> Polygon | MultiPolygon | None:
    """Cast a swept shadow for a single Polygon (preserving concavities and holes)."""
    if poly is None or poly.is_empty:
        return None
    if not poly.is_valid:
        poly = poly.buffer(0)
        if not isinstance(poly, Polygon) or poly.is_empty:
            return None

    translated = translate(poly, xoff=dx, yoff=dy)
    parts: list[Any] = [poly, translated]

    # Sweep exterior ring walls
    parts.extend(_sweep_ring_quads(list(poly.exterior.coords), dx, dy))
    # Sweep interior courtyard walls too so inner rings cast shadows accurately
    for interior in poly.interiors:
        parts.extend(_sweep_ring_quads(list(interior.coords), dx, dy))

    swept = unary_union(parts)
    if subtract_footprint:
        swept = swept.difference(poly)
    return _extract_polygonal(swept)


def cast_building_shadow(
    footprint: Polygon | MultiPolygon,
    height_m: float,
    azimuth_deg: float,
    elevation_deg: float,
    subtract_footprint: bool = True,
    min_elevation_deg: float = MIN_ELEVATION_DEG,
    max_shadow_length_m: float = MAX_SHADOW_LENGTH_M,
) -> Polygon | MultiPolygon | None:
    """Compute the ground shadow geometry cast by one building (Polygon or MultiPolygon).

    Returns None if the sun is below the elevation threshold or the footprint is empty.
    """
    if footprint is None or footprint.is_empty:
        return None

    vec = shadow_vector(
        height_m=height_m,
        azimuth_deg=azimuth_deg,
        elevation_deg=elevation_deg,
        min_elevation_deg=min_elevation_deg,
        max_shadow_length_m=max_shadow_length_m,
    )
    if vec is None:
        return None

    dx, dy, _ = vec

    if isinstance(footprint, Polygon):
        return _cast_single_polygon_shadow(footprint, dx, dy, subtract_footprint=subtract_footprint)

    if isinstance(footprint, MultiPolygon):
        part_shadows = []
        for poly in footprint.geoms:
            sh = _cast_single_polygon_shadow(poly, dx, dy, subtract_footprint=False)
            if sh is not None:
                part_shadows.append(sh)
        if not part_shadows:
            return None
        merged = unary_union(part_shadows)
        if subtract_footprint:
            merged = merged.difference(footprint)
        return _extract_polygonal(merged)

    return None


def compute_hourly_shadow_union(
    buildings_gdf: Any,
    azimuth_deg: float,
    elevation_deg: float,
    clip_boundary: Any | None = None,
    min_elevation_deg: float = MIN_ELEVATION_DEG,
) -> tuple[Polygon | MultiPolygon | None, list[Polygon], int]:
    """Compute merged hourly shadows for all buildings in a GeoDataFrame.

    Returns
    -------
    merged_shadow : Polygon | MultiPolygon | None
        Unified shadow geometry clipped to `clip_boundary` (if provided).
    shadow_parts : list[Polygon]
        Individual polygonal components of `merged_shadow` for fast STRtree indexing.
    casting_buildings_count : int
        Number of buildings that produced a non-empty shadow.
    """
    if elevation_deg <= min_elevation_deg or buildings_gdf is None or len(buildings_gdf) == 0:
        return None, [], 0

    raw_shadows: list[Polygon | MultiPolygon] = []
    for geom, height_m in zip(buildings_gdf.geometry, buildings_gdf["height_m"]):
        sh = cast_building_shadow(
            footprint=geom,
            height_m=float(height_m),
            azimuth_deg=azimuth_deg,
            elevation_deg=elevation_deg,
            subtract_footprint=True,
            min_elevation_deg=min_elevation_deg,
        )
        if sh is not None and not sh.is_empty:
            raw_shadows.append(sh)

    if not raw_shadows:
        return None, [], 0

    merged = unary_union(raw_shadows)
    if clip_boundary is not None:
        merged = merged.intersection(clip_boundary)
    merged = _extract_polygonal(merged)
    if merged is None or merged.is_empty:
        return None, [], len(raw_shadows)

    if isinstance(merged, Polygon):
        parts = [merged]
    else:
        parts = [p for p in merged.geoms if isinstance(p, Polygon) and not p.is_empty]

    return merged, parts, len(raw_shadows)


def _round_ring(coords: Any, precision: int) -> list[list[float]]:
    """Round ring coordinates to `precision` decimal places and remove adjacent duplicates."""
    rounded: list[list[float]] = []
    for pt in coords:
        pair = [round(float(pt[0]), precision), round(float(pt[1]), precision)]
        if not rounded or rounded[-1] != pair:
            rounded.append(pair)
    if len(rounded) >= 3 and rounded[0] != rounded[-1]:
        rounded.append(rounded[0])
    return rounded


def _polygon_to_geojson_coords(poly: Polygon, precision: int) -> list[list[list[float]]] | None:
    ext = _round_ring(poly.exterior.coords, precision)
    if len(ext) < 4:
        return None
    rings = [ext]
    for interior in poly.interiors:
        hole = _round_ring(interior.coords, precision)
        if len(hole) >= 4:
            rings.append(hole)
    return rings


def shadow_to_geojson(
    shadow_geom: Polygon | MultiPolygon | None,
    source_crs: Any,
    hour: int,
    azimuth_deg: float,
    elevation_deg: float,
    simplify_tolerance_m: float = SIMPLIFY_TOLERANCE_M,
    precision: int = EXPORT_COORD_PRECISION,
) -> dict:
    """Simplify a UTM shadow geometry, reproject to EPSG:4326, and return a GeoJSON FeatureCollection."""
    base_fc: dict[str, Any] = {
        "type": "FeatureCollection",
        "properties": {
            "hour": hour,
            "azimuth_deg": round(azimuth_deg, 3),
            "apparent_elevation_deg": round(elevation_deg, 3),
            "shadow_area_m2": 0.0,
        },
        "features": [],
    }
    if shadow_geom is None or shadow_geom.is_empty:
        return base_fc

    area_m2 = round(float(shadow_geom.area), 1)
    base_fc["properties"]["shadow_area_m2"] = area_m2

    # Simplify in metric UTM first (preserve_topology=True) before converting to lat/lon.
    simplified = shadow_geom.simplify(simplify_tolerance_m, preserve_topology=True)
    simplified = _extract_polygonal(simplified)
    if simplified is None or simplified.is_empty:
        return base_fc

    transformer = Transformer.from_crs(source_crs, "EPSG:4326", always_xy=True)
    geom_wgs84 = shapely_transform(transformer.transform, simplified)
    # In EPSG:4326 area is in square degrees (tiny numbers), so do not apply a metre area threshold.
    geom_wgs84 = _extract_polygonal(geom_wgs84, min_area_m2=0.0)
    if geom_wgs84 is None or geom_wgs84.is_empty:
        return base_fc

    polys = [geom_wgs84] if isinstance(geom_wgs84, Polygon) else list(geom_wgs84.geoms)
    multi_coords = []
    for p in polys:
        c = _polygon_to_geojson_coords(p, precision)
        if c is not None:
            multi_coords.append(c)

    if not multi_coords:
        return base_fc

    if len(multi_coords) == 1:
        geometry = {"type": "Polygon", "coordinates": multi_coords[0]}
    else:
        geometry = {"type": "MultiPolygon", "coordinates": multi_coords}

    base_fc["features"].append(
        {
            "type": "Feature",
            "properties": {
                "hour": hour,
                "shadow_area_m2": area_m2,
            },
            "geometry": geometry,
        }
    )
    return base_fc
