"""Runtime-safe pedestrian shade router (pure Python + NetworkX only).

RUNTIME SAFE: Must NEVER import osmnx, geopandas, shapely, pvlib, scipy, or
matplotlib. Loads precomputed JSON from `data/deploy/graph.json` only (no pickle).

Routing algorithm
-----------------
1. Validate origin/destination coordinates and confirm both fall inside the
   800 m Connaught Place study radius.
2. Snap both coordinates to the nearest walking-graph node using pure-Python
   Haversine distance.
3. Compute `fastest_route` minimizing total edge `length`.
4. Evaluate candidate routes for penalty weights lambda in [0.5, 1.0, 2.0, 4.0, 8.0]
   using edge cost:
       edge_cost = length * (1.0 + lambda * sun_fraction)
   where `sun_fraction = 1.0 - shade_fraction`.
5. Include `fastest_route` as a valid candidate and select the candidate with
   the lowest distance-weighted sun exposure (`sun_exposed_m`) that satisfies:
       candidate_distance <= fastest_distance * (1.0 + detour_budget_pct / 100.0)
   Note: Sampling these five weights is a practical heuristic, not a guarantee of
   global constrained-shortest-path optimality.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import networkx as nx

from shaderoute import (
    CENTER_LAT,
    CENTER_LON,
    HOURS,
    ROUTING_RADIUS_M,
    WALKING_SPEED_MPS,
)
from shaderoute.metrics import EdgeSummary, compute_raw_route_totals, compute_route_metrics

PENALTY_WEIGHTS: tuple[float, ...] = (0.5, 1.0, 2.0, 4.0, 8.0)
EARTH_RADIUS_M = 6_371_008.8


class CoordinateError(ValueError):
    """Raised when input coordinates or parameters are invalid or outside the study area."""


class RouteNotFoundError(LookupError):
    """Raised when no directed walking path exists between snapped origin and destination."""


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres between two WGS84 (lat, lon) points."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlam = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2.0) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlam / 2.0) ** 2
    return 2.0 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def validate_coordinate(
    lat: float,
    lon: float,
    label: str = "coordinate",
    center_lat: float = CENTER_LAT,
    center_lon: float = CENTER_LON,
    radius_m: float = ROUTING_RADIUS_M,
) -> float:
    """Validate finite WGS84 coordinates and ensure they lie within the study radius.

    Returns distance from study centre in metres.
    """
    if isinstance(lat, bool) or isinstance(lon, bool):
        raise CoordinateError(f"{label} must be numeric (lat, lon).")
    try:
        lat_f = float(lat)
        lon_f = float(lon)
    except (TypeError, ValueError) as exc:
        raise CoordinateError(f"{label} must be numeric (lat, lon).") from exc

    if not (math.isfinite(lat_f) and math.isfinite(lon_f)):
        raise CoordinateError(f"{label} contains non-finite values.")
    if not (-90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0):
        raise CoordinateError(f"{label} ({lat_f}, {lon_f}) is out of WGS84 bounds.")

    dist_m = haversine_m(center_lat, center_lon, lat_f, lon_f)
    if dist_m > radius_m:
        raise CoordinateError(
            f"{label} ({lat_f:.5f}, {lon_f:.5f}) is {dist_m:.0f} m from Connaught Place centre, "
            f"outside the {radius_m:.0f} m study boundary."
        )
    return dist_m


class ShadeRouter:
    """Runtime-safe pedestrian shade router backed by a NetworkX MultiDiGraph."""

    def __init__(
        self,
        graph: nx.MultiDiGraph,
        center_lat: float = CENTER_LAT,
        center_lon: float = CENTER_LON,
        routing_radius_m: float = ROUTING_RADIUS_M,
        hours: list[int] | tuple[int, ...] = tuple(HOURS),
    ) -> None:
        self.graph = graph
        self.center_lat = float(center_lat)
        self.center_lon = float(center_lon)
        self.routing_radius_m = float(routing_radius_m)
        self.hours = tuple(int(h) for h in hours)
        # Pre-extract node list for fast pure-Python nearest-node snapping.
        self._nodes: list[tuple[Any, float, float]] = [
            (node_id, float(data["lat"]), float(data["lon"]))
            for node_id, data in graph.nodes(data=True)
        ]

    @classmethod
    def from_json_dict(cls, payload: dict[str, Any]) -> ShadeRouter:
        """Build a ShadeRouter from a parsed `graph.json` dictionary."""
        g = nx.MultiDiGraph()
        for node in payload["nodes"]:
            g.add_node(node["id"], lat=float(node["lat"]), lon=float(node["lon"]))

        for edge in payload["edges"]:
            attrs = {
                "length": float(edge["length"]),
                "coords": edge.get("coords"),
            }
            for k, v in edge.items():
                if k.startswith("shade_"):
                    attrs[k] = float(v)
            g.add_edge(edge["u"], edge["v"], key=edge["key"], **attrs)

        return cls(
            graph=g,
            center_lat=payload.get("center_lat", CENTER_LAT),
            center_lon=payload.get("center_lon", CENTER_LON),
            routing_radius_m=payload.get("routing_radius_m", ROUTING_RADIUS_M),
            hours=payload.get("hours", HOURS),
        )

    @classmethod
    def from_json_file(cls, path: str | Path) -> ShadeRouter:
        """Load a ShadeRouter from `data/deploy/graph.json`."""
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_json_dict(data)

    def nearest_node(self, lat: float, lon: float) -> tuple[Any, float]:
        """Find the nearest graph node using pure-Python Haversine distance.

        Returns (node_id, snap_distance_m).
        """
        if not self._nodes:
            raise RouteNotFoundError("Walking graph has no nodes.")

        best_id = None
        best_dist = float("inf")
        for node_id, nlat, nlon in self._nodes:
            d = haversine_m(lat, lon, nlat, nlon)
            if d < best_dist:
                best_dist = d
                best_id = node_id
        return best_id, round(best_dist, 1)

    def _edge_cost(self, edge_data: dict[str, Any], shade_key: str, lam: float) -> float:
        length = max(0.0, float(edge_data.get("length", 0.0)))
        if lam <= 0.0:
            return length
        shade = max(0.0, min(1.0, float(edge_data.get(shade_key, 0.0))))
        sun_fraction = 1.0 - shade
        return length * (1.0 + lam * sun_fraction)

    def _shortest_path_edges(
        self,
        source: Any,
        target: Any,
        shade_key: str,
        lam: float,
    ) -> list[tuple[Any, Any, Any, dict[str, Any]]]:
        """Compute shortest path and preserve exact selected parallel-edge keys."""
        if source == target:
            return []

        def weight_fn(u: Any, v: Any, edge_dict: dict[Any, dict[str, Any]]) -> float:
            return min(self._edge_cost(d, shade_key, lam) for d in edge_dict.values())

        try:
            node_path = nx.shortest_path(self.graph, source=source, target=target, weight=weight_fn)
        except (nx.NetworkXNoPath, nx.NodeNotFound) as exc:
            raise RouteNotFoundError(f"No walking path found between {source} and {target}.") from exc

        chosen_edges: list[tuple[Any, Any, Any, dict[str, Any]]] = []
        for u, v in zip(node_path[:-1], node_path[1:]):
            parallel = self.graph[u][v]
            # Pick the exact parallel-edge key that minimized the cost (tie-break by key).
            best_key = min(
                parallel.keys(),
                key=lambda k: (self._edge_cost(parallel[k], shade_key, lam), k),
            )
            chosen_edges.append((u, v, best_key, parallel[best_key]))
        return chosen_edges

    def _edges_to_summaries(
        self,
        edges: list[tuple[Any, Any, Any, dict[str, Any]]],
        shade_key: str,
    ) -> list[EdgeSummary]:
        return [
            EdgeSummary(
                length_m=float(data.get("length", 0.0)),
                shade_fraction=float(data.get(shade_key, 0.0)),
            )
            for _u, _v, _k, data in edges
        ]

    def _edges_to_geojson(
        self,
        edges: list[tuple[Any, Any, Any, dict[str, Any]]],
        start_node: Any,
        route_type: str,
        metrics: dict[str, Any],
        penalty_weight: float,
    ) -> dict[str, Any]:
        """Reconstruct a valid GeoJSON LineString Feature in [lon, lat] order."""
        coords: list[list[float]] = []

        if not edges:
            nd = self.graph.nodes[start_node]
            pt = [round(float(nd["lon"]), 5), round(float(nd["lat"]), 5)]
            coords = [pt, pt]
        else:
            for u, v, _k, data in edges:
                edge_coords = data.get("coords")
                if edge_coords and len(edge_coords) >= 2:
                    segment = [[float(c[0]), float(c[1])] for c in edge_coords]
                else:
                    nu = self.graph.nodes[u]
                    nv = self.graph.nodes[v]
                    segment = [
                        [round(float(nu["lon"]), 5), round(float(nu["lat"]), 5)],
                        [round(float(nv["lon"]), 5), round(float(nv["lat"]), 5)],
                    ]
                for pt in segment:
                    if not coords or coords[-1] != pt:
                        coords.append(pt)
            if len(coords) == 1:
                coords.append(coords[0])

        return {
            "type": "Feature",
            "properties": {
                "route_type": route_type,
                "penalty_weight": penalty_weight,
                **metrics,
            },
            "geometry": {
                "type": "LineString",
                "coordinates": coords,
            },
        }

    def route_by_nodes(
        self,
        origin_node: Any,
        dest_node: Any,
        hour: int,
        detour_budget_pct: float = 10.0,
        walking_speed_mps: float = WALKING_SPEED_MPS,
    ) -> dict[str, Any]:
        """Compute fastest and shade-prioritised routes between two graph nodes."""
        if int(hour) not in self.hours:
            raise CoordinateError(f"Unsupported hour {hour}. Supported hours: {list(self.hours)}.")
        if isinstance(detour_budget_pct, bool) or not math.isfinite(float(detour_budget_pct)):
            raise CoordinateError("detour_budget_pct must be a finite number.")
        budget = float(detour_budget_pct)
        if budget < 0.0 or budget > 100.0:
            raise CoordinateError("detour_budget_pct must be between 0 and 100.")

        shade_key = f"shade_{int(hour):02d}"

        fastest_edges = self._shortest_path_edges(origin_node, dest_node, shade_key, lam=0.0)
        fastest_summaries = self._edges_to_summaries(fastest_edges, shade_key)
        f_dist, _f_time, f_sun_m, _f_sun_pct = compute_raw_route_totals(
            fastest_summaries, walking_speed_mps
        )
        max_dist = f_dist * (1.0 + budget / 100.0) + 1e-9

        # Fastest route is always a valid candidate (lambda = 0.0).
        best_edges = fastest_edges
        best_summaries = fastest_summaries
        best_lam = 0.0
        best_sun_m = f_sun_m
        best_dist = f_dist

        if budget > 0.0 and origin_node != dest_node:
            for lam in PENALTY_WEIGHTS:
                cand_edges = self._shortest_path_edges(origin_node, dest_node, shade_key, lam=lam)
                cand_summaries = self._edges_to_summaries(cand_edges, shade_key)
                c_dist, _c_time, c_sun_m, _c_sun_pct = compute_raw_route_totals(
                    cand_summaries, walking_speed_mps
                )
                if c_dist <= max_dist:
                    # Prefer strictly lower total sun-exposed distance; tie-break by shorter distance.
                    if (c_sun_m < best_sun_m - 1e-9) or (
                        abs(c_sun_m - best_sun_m) <= 1e-9 and c_dist < best_dist - 1e-9
                    ):
                        best_edges = cand_edges
                        best_summaries = cand_summaries
                        best_lam = lam
                        best_sun_m = c_sun_m
                        best_dist = c_dist

        fastest_metrics = compute_route_metrics(
            fastest_summaries, fastest_edges=None, walking_speed_mps=walking_speed_mps
        ).to_dict()
        shade_metrics = compute_route_metrics(
            best_summaries, fastest_edges=fastest_summaries, walking_speed_mps=walking_speed_mps
        ).to_dict()

        same_route = [(u, v, k) for u, v, k, _ in best_edges] == [
            (u, v, k) for u, v, k, _ in fastest_edges
        ]

        return {
            "hour": int(hour),
            "detour_budget_pct": budget,
            "origin_node": origin_node,
            "dest_node": dest_node,
            "selected_penalty_weight": best_lam,
            "alternative_found": not same_route,
            "fastest_route": {
                "metrics": fastest_metrics,
                "edge_keys": [(u, v, k) for u, v, k, _ in fastest_edges],
                "geojson": self._edges_to_geojson(
                    fastest_edges, origin_node, "fastest", fastest_metrics, 0.0
                ),
            },
            "shade_route": {
                "metrics": shade_metrics,
                "edge_keys": [(u, v, k) for u, v, k, _ in best_edges],
                "geojson": self._edges_to_geojson(
                    best_edges, origin_node, "shade", shade_metrics, best_lam
                ),
            },
        }

    def route(
        self,
        start_lat: float,
        start_lon: float,
        end_lat: float,
        end_lon: float,
        hour: int,
        detour_budget_pct: float = 10.0,
        walking_speed_mps: float = WALKING_SPEED_MPS,
    ) -> dict[str, Any]:
        """Validate coordinates, snap to nearest walking nodes, and compute both routes."""
        validate_coordinate(
            start_lat, start_lon, "origin", self.center_lat, self.center_lon, self.routing_radius_m
        )
        validate_coordinate(
            end_lat, end_lon, "destination", self.center_lat, self.center_lon, self.routing_radius_m
        )

        origin_node, origin_snap_m = self.nearest_node(float(start_lat), float(start_lon))
        dest_node, dest_snap_m = self.nearest_node(float(end_lat), float(end_lon))

        result = self.route_by_nodes(
            origin_node=origin_node,
            dest_node=dest_node,
            hour=hour,
            detour_budget_pct=detour_budget_pct,
            walking_speed_mps=walking_speed_mps,
        )
        result["origin_snap_m"] = origin_snap_m
        result["dest_snap_m"] = dest_snap_m
        return result
