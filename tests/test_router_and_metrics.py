"""Unit tests for runtime-safe router, metrics, and forbidden-import checks."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from shaderoute import CENTER_LAT, CENTER_LON
from shaderoute.metrics import EdgeSummary, compute_route_metrics
from shaderoute.router import (
    CoordinateError,
    RouteNotFoundError,
    ShadeRouter,
    haversine_m,
)

FORBIDDEN_RUNTIME_IMPORTS = {
    "osmnx",
    "geopandas",
    "shapely",
    "pvlib",
    "scipy",
    "matplotlib",
    "pyproj",
    "pyogrio",
    "pandas",
    "numpy",
    "pickle",
    "joblib",
}


def _sample_graph_payload() -> dict:
    """Small synthetic directed multigraph centred on Connaught Place.

    Topology:
      1 -> 2 (key=0): 100 m, 0% shade (sunny fast road)
      1 -> 2 (key=1): 106 m, 90% shade (parallel shaded footpath, +6% detour)
      1 -> 3 -> 2:    130 m total (65+65), 100% shade (+30% detour)
      4: isolated node (for disconnected-path test)
    """
    return {
        "schema_version": 1,
        "center_lat": CENTER_LAT,
        "center_lon": CENTER_LON,
        "routing_radius_m": 800.0,
        "hours": [8, 9, 10, 11, 12, 13, 14, 15, 16, 17],
        "nodes": [
            {"id": 1, "lat": 28.6310, "lon": 77.2160},
            {"id": 2, "lat": 28.6320, "lon": 77.2170},
            {"id": 3, "lat": 28.6318, "lon": 77.2155},
            {"id": 4, "lat": 28.6305, "lon": 77.2175},
        ],
        "edges": [
            {
                "u": 1, "v": 2, "key": 0, "length": 100.0,
                "shade_12": 0.0, "shade_16": 0.0,
                "coords": [[77.2160, 28.6310], [77.2170, 28.6320]],
            },
            {
                "u": 1, "v": 2, "key": 1, "length": 106.0,
                "shade_12": 0.9, "shade_16": 0.0,
                "coords": [[77.2160, 28.6310], [77.2166, 28.6314], [77.2170, 28.6320]],
            },
            {
                "u": 1, "v": 3, "key": 0, "length": 65.0,
                "shade_12": 1.0, "shade_16": 1.0,
                "coords": [[77.2160, 28.6310], [77.2155, 28.6318]],
            },
            {
                "u": 3, "v": 2, "key": 0, "length": 65.0,
                "shade_12": 1.0, "shade_16": 1.0,
                "coords": [[77.2155, 28.6318], [77.2170, 28.6320]],
            },
        ],
    }


def test_fastest_and_shade_route_with_parallel_edge_preservation():
    router = ShadeRouter.from_json_dict(_sample_graph_payload())
    res = router.route_by_nodes(1, 2, hour=12, detour_budget_pct=10.0)

    assert res["fastest_route"]["edge_keys"] == [(1, 2, 0)]
    assert res["fastest_route"]["metrics"]["distance_m"] == 100.0
    assert res["fastest_route"]["metrics"]["sun_exposure_pct"] == 100.0

    # Within 10% detour, parallel shaded edge (key=1, 106 m, 90% shade) must be chosen!
    assert res["alternative_found"] is True
    assert res["shade_route"]["edge_keys"] == [(1, 2, 1)]
    assert res["shade_route"]["metrics"]["distance_m"] == 106.0
    assert res["shade_route"]["metrics"]["sun_exposure_pct"] == 10.0
    assert res["shade_route"]["metrics"]["shade_gained_pct"] == 90.0
    assert res["shade_route"]["metrics"]["detour_pct"] == 6.0
    # Verify parallel edge's curved 3-point geometry was preserved in [lon, lat] order
    assert res["shade_route"]["geojson"]["geometry"]["coordinates"] == [
        [77.2160, 28.6310],
        [77.2166, 28.6314],
        [77.2170, 28.6320],
    ]


def test_detour_budget_enforcement_and_zero_budget():
    router = ShadeRouter.from_json_dict(_sample_graph_payload())

    # 5% budget excludes the 106 m (+6%) and 130 m (+30%) alternatives -> falls back to fastest
    res_5 = router.route_by_nodes(1, 2, hour=12, detour_budget_pct=5.0)
    assert res_5["alternative_found"] is False
    assert res_5["shade_route"]["edge_keys"] == [(1, 2, 0)]

    # 0% budget always returns fastest route
    res_0 = router.route_by_nodes(1, 2, hour=12, detour_budget_pct=0.0)
    assert res_0["alternative_found"] is False
    assert res_0["shade_route"]["edge_keys"] == [(1, 2, 0)]

    # 35% budget allows the 130 m (100% shaded) route via node 3
    res_35 = router.route_by_nodes(1, 2, hour=12, detour_budget_pct=35.0)
    assert res_35["shade_route"]["edge_keys"] == [(1, 3, 0), (3, 2, 0)]
    assert res_35["shade_route"]["metrics"]["sun_exposure_pct"] == 0.0


def test_no_better_alternative_within_budget_returns_fastest():
    router = ShadeRouter.from_json_dict(_sample_graph_payload())
    # At hour=16, key=1 has 0% shade (no better than key=0) and 1->3->2 is +30% (>10% budget)
    res = router.route_by_nodes(1, 2, hour=16, detour_budget_pct=10.0)
    assert res["alternative_found"] is False
    assert res["shade_route"]["edge_keys"] == [(1, 2, 0)]
    assert res["shade_route"]["metrics"]["shade_gained_pct"] == 0.0


def test_invalid_coordinates_and_missing_paths():
    router = ShadeRouter.from_json_dict(_sample_graph_payload())

    # Outside 800 m study radius (e.g., India Gate ~2.5 km away)
    with pytest.raises(CoordinateError):
        router.route(28.6129, 77.2295, 28.6320, 77.2170, hour=12)

    # NaN coordinate
    with pytest.raises(CoordinateError):
        router.route(float("nan"), 77.2160, 28.6320, 77.2170, hour=12)

    # Invalid hour
    with pytest.raises(CoordinateError):
        router.route_by_nodes(1, 2, hour=22, detour_budget_pct=10.0)

    # Disconnected target node 4
    with pytest.raises(RouteNotFoundError):
        router.route_by_nodes(1, 4, hour=12, detour_budget_pct=10.0)


def test_nearest_node_snapping_and_haversine():
    router = ShadeRouter.from_json_dict(_sample_graph_payload())
    node_id, snap_m = router.nearest_node(28.63102, 77.21601)
    assert node_id == 1
    assert snap_m < 5.0
    # Distance between node 1 and node 2 is roughly 148 m
    d12 = haversine_m(28.6310, 77.2160, 28.6320, 77.2170)
    assert 130.0 < d12 < 170.0


def test_route_metrics_calculations():
    fastest = [EdgeSummary(length_m=130.0, shade_fraction=0.2)]
    shaded = [EdgeSummary(length_m=143.0, shade_fraction=0.7)]
    m = compute_route_metrics(shaded, fastest_edges=fastest, walking_speed_mps=1.3)
    assert m.distance_m == 143.0
    assert m.walk_time_min == pytest.approx(143.0 / (1.3 * 60.0), abs=0.01)
    assert m.sun_exposed_m == pytest.approx(143.0 * 0.3, abs=0.1)
    assert m.sun_exposure_pct == 30.0
    assert m.shade_gained_pct == 50.0
    assert m.detour_pct == 10.0
    assert m.extra_time_min > 0.0


def test_runtime_modules_do_not_import_forbidden_packages():
    """Verify via AST that runtime modules stay strictly free of geospatial/pickle imports."""
    root = Path(__file__).resolve().parent.parent
    runtime_files = [
        root / "shaderoute" / "__init__.py",
        root / "shaderoute" / "metrics.py",
        root / "shaderoute" / "router.py",
    ]
    for path in runtime_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])

        bad = imported & FORBIDDEN_RUNTIME_IMPORTS
        assert not bad, f"{path.name} imports forbidden runtime packages: {sorted(bad)}"
        if path.name == "metrics.py":
            assert "networkx" not in imported, "metrics.py must be pure Python stdlib only"
