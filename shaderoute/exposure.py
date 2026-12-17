"""Offline pedestrian-corridor shade fraction calculations.

OFFLINE ONLY. Never import this module from the deployed Vercel runtime.

What this module estimates
--------------------------
For every directed walking edge in the metric UTM graph (EPSG:32643):
1. Buffer the street centreline by 4.5 metres to approximate the pedestrian corridor
   (sidewalks / carriageway edges on both sides).
2. Intersect that corridor with the hourly building-shadow polygons using a
   Shapely 2.x `STRtree` spatial index.
3. Compute:
       shade_fraction = clamp(shaded_corridor_area / corridor_area, 0.0, 1.0)
       sun_fraction   = 1.0 - shade_fraction

Important limitations
---------------------
- This estimates *geometric direct-sun exposure* of the pedestrian corridor from
  building shadows only. It is NOT a measurement of air temperature or thermal comfort.
- Tree, awning, arcade, and colonnade shade are excluded.
"""

from __future__ import annotations

from typing import Any

from shapely import STRtree, make_valid, unary_union
from shapely.geometry import LineString

CORRIDOR_BUFFER_M = 4.5


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def oriented_edge_linestring(graph: Any, u: Any, v: Any, edge_data: dict) -> LineString:
    """Return the projected UTM LineString oriented from node u to node v."""
    ux, uy = float(graph.nodes[u]["x"]), float(graph.nodes[u]["y"])
    vx, vy = float(graph.nodes[v]["x"]), float(graph.nodes[v]["y"])

    geom = edge_data.get("geometry")
    if geom is None or geom.is_empty:
        return LineString([(ux, uy), (vx, vy)])

    coords = list(geom.coords)
    if len(coords) < 2:
        return LineString([(ux, uy), (vx, vy)])

    # Verify orientation: first coordinate should be closer to u than last coordinate is.
    x0, y0 = coords[0][0], coords[0][1]
    x1, y1 = coords[-1][0], coords[-1][1]
    d_forward = (x0 - ux) ** 2 + (y0 - uy) ** 2 + (x1 - vx) ** 2 + (y1 - vy) ** 2
    d_reverse = (x1 - ux) ** 2 + (y1 - uy) ** 2 + (x0 - vx) ** 2 + (y0 - vy) ** 2
    if d_reverse < d_forward:
        coords.reverse()
    return LineString(coords)


def compute_corridor_shade_fraction(
    edge_geom: Any,
    shadow_parts: list[Any],
    tree: STRtree | None = None,
    buffer_m: float = CORRIDOR_BUFFER_M,
) -> float:
    """Compute the fraction [0.0, 1.0] of an edge's buffered corridor covered by shadows."""
    if edge_geom is None or edge_geom.is_empty or not shadow_parts:
        return 0.0

    geom = edge_geom
    if not geom.is_valid:
        geom = make_valid(geom)
        if geom.is_empty:
            return 0.0

    corridor = geom.buffer(buffer_m)
    if corridor.is_empty:
        return 0.0
    if not corridor.is_valid:
        corridor = make_valid(corridor)
    corridor_area = float(corridor.area)
    if corridor_area <= 0.0:
        return 0.0

    spatial_index = tree if tree is not None else STRtree(shadow_parts)
    hit_indices = spatial_index.query(corridor, predicate="intersects")
    if len(hit_indices) == 0:
        return 0.0

    hits = [shadow_parts[int(i)] for i in hit_indices]
    # Union hits so overlapping input polygons can never be double-counted.
    shaded_union = hits[0] if len(hits) == 1 else unary_union(hits)
    if not shaded_union.is_valid:
        shaded_union = make_valid(shaded_union)

    shaded_area = float(corridor.intersection(shaded_union).area)
    return clamp(shaded_area / corridor_area, 0.0, 1.0)


def compute_graph_hourly_shade(
    graph: Any,
    hourly_shadow_parts: dict[int, list[Any]],
    buffer_m: float = CORRIDOR_BUFFER_M,
) -> dict[int, dict[str, float]]:
    """Compute and attach `shade_HH` attributes for every directed edge in `graph`.

    Mutates `graph` edge attributes in-place (adding `shade_08` .. `shade_17`)
    and returns summary statistics per hour (mean/min/max shade fraction, shaded edge count).
    """
    # Precompute corridors once across all hours (huge speedup).
    edge_keys: list[tuple[Any, Any, Any]] = []
    corridors: list[Any] = []
    for u, v, k, data in graph.edges(keys=True, data=True):
        line = oriented_edge_linestring(graph, u, v, data)
        corridor = line.buffer(buffer_m)
        if not corridor.is_valid:
            corridor = make_valid(corridor)
        edge_keys.append((u, v, k))
        corridors.append(corridor)

    hourly_stats: dict[int, dict[str, float]] = {}

    for hour, shadow_parts in sorted(hourly_shadow_parts.items()):
        attr_name = f"shade_{hour:02d}"
        tree = STRtree(shadow_parts) if shadow_parts else None

        fractions: list[float] = []
        shaded_edges = 0

        for (u, v, k), corridor in zip(edge_keys, corridors):
            if tree is None or corridor.is_empty or corridor.area <= 0.0:
                frac = 0.0
            else:
                hit_indices = tree.query(corridor, predicate="intersects")
                if len(hit_indices) == 0:
                    frac = 0.0
                else:
                    hits = [shadow_parts[int(i)] for i in hit_indices]
                    shaded_union = hits[0] if len(hits) == 1 else unary_union(hits)
                    if not shaded_union.is_valid:
                        shaded_union = make_valid(shaded_union)
                    frac = clamp(float(corridor.intersection(shaded_union).area) / float(corridor.area), 0.0, 1.0)

            frac_rounded = round(frac, 4)
            graph.edges[u, v, k][attr_name] = frac_rounded
            fractions.append(frac_rounded)
            if frac_rounded > 0.0:
                shaded_edges += 1

        n = len(fractions)
        hourly_stats[hour] = {
            "edges": n,
            "edges_with_any_shade": shaded_edges,
            "mean_shade_fraction": round(sum(fractions) / n, 4) if n else 0.0,
            "max_shade_fraction": round(max(fractions), 4) if n else 0.0,
        }

    return hourly_stats
