"""Offline data acquisition and cleaning for ShadeRoute.

OFFLINE ONLY. This module imports osmnx / geopandas / shapely and must NEVER be
imported by the deployed runtime (app.py, backend/, router.py, metrics.py).

What it does
------------
1. Builds two circles around Connaught Place in a metric UTM projection:
   - an 800 m "routing" circle (where people can walk / be routed), and
   - an 865 m "building context" circle (extra ring of buildings that can cast
     shadows into the routing circle).
2. Downloads (or reads from the local cache) the OSM walking network, building
   footprints and vegetation features using OSMnx.
3. Projects everything into the SAME metric CRS before any measurement.
4. Assigns every building a height using the cascade:
   OSM `height` tag  ->  `building:levels` x 3.0 m  ->  9.0 m default (assumption).

The heavy libraries are imported lazily inside functions, so the pure helper
functions (`parse_height_m`, `parse_levels`, `resolve_height`) can be unit-tested
without the geospatial stack.
"""

from __future__ import annotations

import math
import re
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shaderoute import (
    BUILDING_CONTEXT_RADIUS_M,
    CENTER_LAT,
    CENTER_LON,
    DEFAULT_BUILDING_HEIGHT_M,
    METRES_PER_LEVEL,
    ROUTING_RADIUS_M,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = PROJECT_ROOT / "data" / "cache"

OVERPASS_URL = "https://overpass-api.de/api"

# Sanity limits: values outside these are treated as invalid tags.
MAX_PLAUSIBLE_HEIGHT_M = 300.0
MAX_PLAUSIBLE_LEVELS = 80.0

POLYGON_TYPES = ("Polygon", "MultiPolygon")

VEGETATION_TAGS = {
    "natural": ["tree", "tree_row", "wood"],
    "landuse": ["forest"],
    "leisure": ["park"],
}

# ---------------------------------------------------------------------------
# Pure helpers (no geospatial imports) - unit tested in tests/test_height_parsing.py
# ---------------------------------------------------------------------------

# Matches e.g. "12", "12 m", "12.5m", "12,5 metres", "40 ft", "40'"
_HEIGHT_RE = re.compile(
    r"^\s*(\d+(?:[.,]\d+)?)\s*(m|meters?|metres?|ft|feet|')?\s*$",
    re.IGNORECASE,
)
_LEVELS_RE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*$")


def _is_missing(value: Any) -> bool:
    """True for None, empty strings and NaN (pandas uses NaN for missing tags)."""
    if value is None or isinstance(value, bool):
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


def parse_height_m(value: Any) -> float | None:
    """Safely parse an OSM `height` tag into metres. Returns None if invalid."""
    if _is_missing(value):
        return None
    if isinstance(value, (int, float)):
        height = float(value)
    else:
        # OSM sometimes stores several values separated by ';' - use the first.
        text = str(value).split(";")[0]
        match = _HEIGHT_RE.match(text)
        if not match:
            return None
        height = float(match.group(1).replace(",", "."))
        unit = (match.group(2) or "m").lower()
        if unit in ("ft", "feet", "'"):
            height *= 0.3048
    if not (0.0 < height <= MAX_PLAUSIBLE_HEIGHT_M):
        return None
    return height


def parse_levels(value: Any) -> float | None:
    """Safely parse an OSM `building:levels` tag. Returns None if invalid."""
    if _is_missing(value):
        return None
    if isinstance(value, (int, float)):
        levels = float(value)
    else:
        match = _LEVELS_RE.match(str(value).split(";")[0])
        if not match:
            return None
        levels = float(match.group(1).replace(",", "."))
    if not (0.0 < levels <= MAX_PLAUSIBLE_LEVELS):
        return None
    return levels


def resolve_height(height_tag: Any, levels_tag: Any) -> tuple[float, str]:
    """Apply the height cascade. Returns (height_m, source_label)."""
    height = parse_height_m(height_tag)
    if height is not None:
        return height, "osm_height"
    levels = parse_levels(levels_tag)
    if levels is not None:
        return levels * METRES_PER_LEVEL, "osm_levels"
    return DEFAULT_BUILDING_HEIGHT_M, "default_fallback"


# ---------------------------------------------------------------------------
# Geospatial loading (lazy heavy imports)
# ---------------------------------------------------------------------------


@dataclass
class StudyData:
    graph: Any              # projected networkx.MultiDiGraph (UTM, metres)
    buildings: Any          # GeoDataFrame in UTM with height_m / height_source
    vegetation: Any         # GeoDataFrame in UTM (audit only), or None if unavailable
    vegetation_status: dict # {"status": "available"|"unavailable", "reason": str|None}
    crs: Any                # the shared metric CRS
    center: Any             # shapely Point (UTM)
    routing_boundary: Any   # shapely Polygon, 800 m circle (UTM)
    context_boundary: Any   # shapely Polygon, 865 m circle (UTM)
    building_qa: dict


def configure_osmnx():
    """Configure OSMnx to cache every Overpass response under data/cache/."""
    import osmnx as ox

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    ox.settings.use_cache = True
    ox.settings.cache_folder = str(CACHE_DIR)
    ox.settings.log_console = False
    ox.settings.requests_timeout = 180
    ox.settings.overpass_url = OVERPASS_URL
    return ox


class _CacheOnlyMissError(RuntimeError):
    """Raised internally when a cache-only OSMnx call would otherwise hit the network."""


@contextmanager
def _block_overpass_network():
    """Prevent OSMnx from making outbound DNS or HTTP requests on a cache miss."""
    import osmnx._http as ox_http
    import requests

    def _blocked(*args, **kwargs):
        raise _CacheOnlyMissError("Not present in local data/cache/; network request blocked.")

    def _noop_dns(url: str) -> None:
        return None

    orig_post = requests.post
    orig_get = requests.get
    orig_config_dns = ox_http._config_dns
    requests.post = _blocked
    requests.get = _blocked
    ox_http._config_dns = _noop_dns
    try:
        yield
    finally:
        requests.post = orig_post
        requests.get = orig_get
        ox_http._config_dns = orig_config_dns


def _polygonal_part(geom):
    """Keep only polygon parts of a geometry (after make_valid)."""
    from shapely import unary_union

    if geom is None or geom.is_empty:
        return None
    if geom.geom_type in POLYGON_TYPES:
        return geom
    if geom.geom_type == "GeometryCollection":
        parts = [g for g in geom.geoms if g.geom_type in POLYGON_TYPES]
        return unary_union(parts) if parts else None
    return None


def _study_circles(ox):
    """Return centre + circles in UTM, and the circles in lat/lon for querying."""
    from shapely.geometry import Point

    center_utm, utm_crs = ox.projection.project_geometry(Point(CENTER_LON, CENTER_LAT))
    routing_utm = center_utm.buffer(ROUTING_RADIUS_M, quad_segs=32)
    context_utm = center_utm.buffer(BUILDING_CONTEXT_RADIUS_M, quad_segs=32)
    routing_ll, _ = ox.projection.project_geometry(routing_utm, crs=utm_crs, to_latlong=True)
    context_ll, _ = ox.projection.project_geometry(context_utm, crs=utm_crs, to_latlong=True)
    return center_utm, utm_crs, routing_utm, context_utm, routing_ll, context_ll


def _load_buildings(ox, context_ll, context_utm, routing_utm, crs):
    import geopandas as gpd
    import pandas as pd

    raw = ox.features_from_polygon(context_ll, tags={"building": True})
    n_raw = len(raw)

    bldg = raw[raw.geometry.geom_type.isin(POLYGON_TYPES)].copy()
    non_polygon_dropped = n_raw - len(bldg)

    # Project to the metric CRS BEFORE any geometry work.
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

    height_present_unparseable = int(
        sum(
            (not _is_missing(h)) and parse_height_m(h) is None
            for h in height_tags
        )
    )
    levels_present_unparseable = int(
        sum(
            (not _is_missing(lv)) and parse_levels(lv) is None
            for lv in level_tags
        )
    )

    columns = ["geometry", "height_m", "height_source", "within_routing_area"]
    for optional in ("building", "height", "building:levels", "name"):
        if optional in bldg.columns:
            columns.append(optional)
    bldg = bldg[columns]

    qa = {
        "raw_features_returned": n_raw,
        "non_polygon_features_dropped": int(non_polygon_dropped),
        "invalid_geometries_repaired": invalid_repaired,
        "unrepairable_geometries_dropped": unrepairable_dropped,
        "height_tag_present_but_unparseable": height_present_unparseable,
        "levels_tag_present_but_unparseable": levels_present_unparseable,
    }
    return bldg, qa


def _load_vegetation(ox, routing_ll, crs, allow_network: bool = False):
    """Load vegetation from cache (or Overpass if allowed) without aborting on failure.

    Returns (GeoDataFrame | None, status_dict).
    Never retries Overpass automatically and never fabricates counts.
    """
    import geopandas as gpd
    import requests

    try:
        from osmnx._errors import InsufficientResponseError, ResponseStatusCodeError
    except ImportError:  # pragma: no cover - defensive for future OSMnx changes
        class InsufficientResponseError(Exception):
            pass

        class ResponseStatusCodeError(Exception):
            pass

    try:
        if allow_network:
            veg = ox.features_from_polygon(routing_ll, tags=VEGETATION_TAGS)
        else:
            with _block_overpass_network():
                veg = ox.features_from_polygon(routing_ll, tags=VEGETATION_TAGS)
    except InsufficientResponseError:
        # OSM genuinely returned no vegetation features for this area.
        return gpd.GeoDataFrame(geometry=[], crs=crs), {
            "status": "available",
            "reason": None,
        }
    except _CacheOnlyMissError:
        return None, {
            "status": "unavailable",
            "reason": (
                "HTTP 502 Bad Gateway from overpass-api.de during initial download "
                "(server at capacity); vegetation is not in data/cache/ and was not retried."
            ),
        }
    except (ResponseStatusCodeError, requests.RequestException) as exc:
        first_line = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        return None, {
            "status": "unavailable",
            "reason": f"Overpass vegetation query failed ({first_line}); not retried automatically.",
        }

    return veg.to_crs(crs), {
        "status": "available",
        "reason": None,
    }


def load_study_data(allow_network: bool = False) -> StudyData:
    """Load study-area data from local cache (and Overpass only if allow_network=True)."""
    ox = configure_osmnx()
    center_utm, utm_crs, routing_utm, context_utm, routing_ll, context_ll = _study_circles(ox)

    if allow_network:
        graph = ox.graph_from_polygon(
            routing_ll,
            network_type="walk",
            simplify=True,          # merges straight-through nodes; curvature kept in edge geometry
            retain_all=False,       # keep the largest connected walking component
            truncate_by_edge=False,  # keep only nodes inside the 800 m circle
        )
        graph_proj = ox.project_graph(graph, to_crs=utm_crs)
        crs = graph_proj.graph["crs"]
        buildings, building_qa = _load_buildings(ox, context_ll, context_utm, routing_utm, crs)
    else:
        with _block_overpass_network():
            graph = ox.graph_from_polygon(
                routing_ll,
                network_type="walk",
                simplify=True,          # merges straight-through nodes; curvature kept in edge geometry
                retain_all=False,       # keep the largest connected walking component
                truncate_by_edge=False,  # keep only nodes inside the 800 m circle
            )
            graph_proj = ox.project_graph(graph, to_crs=utm_crs)
            crs = graph_proj.graph["crs"]
            buildings, building_qa = _load_buildings(ox, context_ll, context_utm, routing_utm, crs)

    vegetation, vegetation_status = _load_vegetation(
        ox, routing_ll, crs, allow_network=allow_network
    )

    return StudyData(
        graph=graph_proj,
        buildings=buildings,
        vegetation=vegetation,
        vegetation_status=vegetation_status,
        crs=crs,
        center=center_utm,
        routing_boundary=routing_utm,
        context_boundary=context_utm,
        building_qa=building_qa,
    )
