"""Runtime-safe route metrics calculations (pure Python standard library only).

RUNTIME SAFE: Must NEVER import osmnx, geopandas, shapely, pvlib, scipy,
matplotlib, or even networkx.

Metric definitions
------------------
- `distance_m`: Total walking distance along the selected directed edges (metres).
- `walk_time_min`: Estimated walking time at 1.3 m/s (minutes).
- `sun_exposed_m`: Distance-weighted sum of `edge_length * (1 - shade_fraction)`.
  Because `shade_fraction` is computed over a 4.5 m buffered pedestrian corridor,
  `sun_exposed_m` is an *estimated exposure-equivalent pedestrian-corridor distance*,
  NOT a literal measurement of the road centreline under sunlight.
- `sun_exposure_pct`: Percentage of route distance in estimated direct sun
  (`100 * sun_exposed_m / distance_m`).
- `shade_gained_pct`: Absolute reduction in sun-exposure percentage points relative
  to the fastest route (`fastest_sun_exposure_pct - candidate_sun_exposure_pct`).
- `extra_time_min`: Additional walking time compared to the fastest route (minutes).
- `detour_pct`: Percentage distance increase over the fastest route.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from shaderoute import WALKING_SPEED_MPS


@dataclass(frozen=True)
class EdgeSummary:
    """Minimal pure-Python record for one traversed edge."""

    length_m: float
    shade_fraction: float


@dataclass(frozen=True)
class RouteMetrics:
    """Comparison metrics for a single route (fastest or shade-prioritised)."""

    distance_m: float
    walk_time_min: float
    sun_exposed_m: float
    sun_exposure_pct: float
    shade_gained_pct: float
    extra_time_min: float
    detour_pct: float
    exposure_note: str = (
        "Estimated exposure-equivalent pedestrian-corridor distance "
        "(4.5 m corridor buffer; geometric direct sun only, not air temperature)."
    )

    def to_dict(self) -> dict:
        return asdict(self)


def compute_raw_route_totals(
    edges: list[EdgeSummary],
    walking_speed_mps: float = WALKING_SPEED_MPS,
) -> tuple[float, float, float, float]:
    """Return unrounded (distance_m, walk_time_min, sun_exposed_m, sun_exposure_pct)."""
    if walking_speed_mps <= 0.0:
        raise ValueError("walking_speed_mps must be positive")

    distance_m = 0.0
    sun_exposed_m = 0.0
    for edge in edges:
        length = max(0.0, float(edge.length_m))
        shade = max(0.0, min(1.0, float(edge.shade_fraction)))
        sun_fraction = 1.0 - shade
        distance_m += length
        sun_exposed_m += length * sun_fraction

    walk_time_min = distance_m / (walking_speed_mps * 60.0)
    sun_exposure_pct = (100.0 * sun_exposed_m / distance_m) if distance_m > 0.0 else 0.0
    return distance_m, walk_time_min, sun_exposed_m, sun_exposure_pct


def compute_route_metrics(
    edges: list[EdgeSummary],
    fastest_edges: list[EdgeSummary] | None = None,
    walking_speed_mps: float = WALKING_SPEED_MPS,
) -> RouteMetrics:
    """Compute rounded RouteMetrics for a route, optionally relative to the fastest route."""
    dist, time_min, sun_m, sun_pct = compute_raw_route_totals(edges, walking_speed_mps)

    if fastest_edges is None:
        shade_gained_pct = 0.0
        extra_time_min = 0.0
        detour_pct = 0.0
    else:
        f_dist, f_time_min, _f_sun_m, f_sun_pct = compute_raw_route_totals(
            fastest_edges, walking_speed_mps
        )
        shade_gained_pct = f_sun_pct - sun_pct
        extra_time_min = time_min - f_time_min
        detour_pct = (100.0 * (dist - f_dist) / f_dist) if f_dist > 0.0 else 0.0

    return RouteMetrics(
        distance_m=round(dist, 1),
        walk_time_min=round(time_min, 2),
        sun_exposed_m=round(sun_m, 1),
        sun_exposure_pct=round(sun_pct, 1),
        shade_gained_pct=round(shade_gained_pct, 1),
        extra_time_min=round(extra_time_min, 2),
        detour_pct=round(detour_pct, 1),
    )
