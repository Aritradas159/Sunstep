"""Offline API & runtime-safety tests for the Sunstep FastAPI backend."""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from app import app

client = TestClient(app)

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


def test_api_meta_schema_and_presets():
    resp = client.get("/api/meta")
    assert resp.status_code == 200
    data = resp.json()

    assert data["app_name"] == "Sunstep"
    assert data["study_area"]["routing_radius_m"] == 800.0
    assert data["hours"] == list(range(8, 18))
    assert len(data["solar_positions"]) == 10
    assert data["building_heights_routing_area"]["percentages"] == {
        "osm_height": 0.2,
        "osm_levels": 20.1,
        "default_fallback": 79.7,
    }
    assert len(data["limitations"]) >= 3
    assert len(data["presets"]) == 5

    p1 = data["presets"][0]
    assert p1["origin_node"] == 10248656818
    assert p1["dest_node"] == 13449444079
    assert p1["start"] == [28.6312, 77.22222]
    assert p1["end"] == [28.633, 77.21665]

    # Verify all 3 original presets preserved and all 5 presets snap & route cleanly
    original_ids = [p["id"] for p in data["presets"][:3]]
    assert original_ids == [
        "outer-to-inner-west",
        "central-park-to-north-radial",
        "north-radial-to-central-circle",
    ]
    for preset in data["presets"]:
        r = client.post(
            "/api/route",
            json={
                "start": {"lat": preset["start"][0], "lon": preset["start"][1]},
                "end": {"lat": preset["end"][0], "lon": preset["end"][1]},
                "hour": preset["recommended_hour"],
                "detour_pct": 10.0,
            },
        )
        assert r.status_code == 200
        rdata = r.json()
        assert rdata["snapped_start"]["node_id"] == preset["origin_node"]
        assert rdata["snapped_end"]["node_id"] == preset["dest_node"]
        assert rdata["fastest"]["metrics"]["distance_m"] > 0


def test_api_shadows_valid_and_invalid_hours():
    ok = client.get("/api/shadows", params={"hour": 16})
    assert ok.status_code == 200
    payload = ok.json()
    assert payload["hour"] == 16
    assert payload["shadow_area_m2"] > 0
    assert payload["solar"]["azimuth_deg"] > 180.0
    assert payload["geojson"]["type"] == "FeatureCollection"
    assert len(payload["geojson"]["features"]) == 1

    for bad_hour in (7, 18, 25, -1):
        bad = client.get("/api/shadows", params={"hour": bad_hour})
        assert bad.status_code == 400
        assert "detail" in bad.json()


def test_api_route_preset_1_matches_sprint2_benchmark():
    body = {
        "start": {"lat": 28.6312, "lon": 77.22222},
        "end": {"lat": 28.633, "lon": 77.21665},
        "hour": 16,
        "detour_pct": 10.0,
    }
    resp = client.post("/api/route", json=body)
    assert resp.status_code == 200
    data = resp.json()

    assert data["alternative_found"] is True
    assert data["snapped_start"]["node_id"] == 10248656818
    assert data["snapped_end"]["node_id"] == 13449444079

    fm = data["fastest"]["metrics"]
    sm = data["sunstep"]["metrics"]
    assert fm["distance_m"] == 868.1
    assert fm["sun_exposure_pct"] == 95.9
    assert sm["distance_m"] == 944.7
    assert sm["sun_exposure_pct"] == 70.4
    assert sm["shade_gained_pct"] == 25.5
    assert sm["detour_pct"] == 8.8
    assert sm["extra_time_min"] == 0.98

    assert data["fastest"]["geojson"]["geometry"]["type"] == "LineString"
    assert data["sunstep"]["geojson"]["geometry"]["type"] == "LineString"
    assert len(data["fastest"]["geojson"]["geometry"]["coordinates"]) >= 2
    assert len(data["sunstep"]["geojson"]["geometry"]["coordinates"]) >= 2


def test_api_route_custom_valid_pair():
    body = {
        "start": {"lat": 28.6305, "lon": 77.2195},
        "end": {"lat": 28.6345, "lon": 77.2160},
        "hour": 8,
        "detour_pct": 15.0,
    }
    resp = client.post("/api/route", json=body)
    assert resp.status_code == 200
    data = resp.json()
    assert data["fastest"]["metrics"]["distance_m"] > 0
    assert data["sunstep"]["metrics"]["detour_pct"] <= 15.0


def test_api_route_out_of_bounds_returns_400():
    # India Gate is ~2.4 km away from Connaught Place centre (outside 800 m boundary)
    body = {
        "start": {"lat": 28.6129, "lon": 77.2295},
        "end": {"lat": 28.6330, "lon": 77.2167},
        "hour": 16,
        "detour_pct": 10.0,
    }
    resp = client.post("/api/route", json=body)
    assert resp.status_code == 400
    assert "outside" in resp.json()["detail"].lower()


def test_api_route_invalid_parameters_rejected():
    # Hour outside 8..17
    r1 = client.post(
        "/api/route",
        json={
            "start": {"lat": 28.6312, "lon": 77.22222},
            "end": {"lat": 28.633, "lon": 77.21665},
            "hour": 22,
            "detour_pct": 10.0,
        },
    )
    assert r1.status_code in (400, 422)

    # Detour outside 0..30
    r2 = client.post(
        "/api/route",
        json={
            "start": {"lat": 28.6312, "lon": 77.22222},
            "end": {"lat": 28.633, "lon": 77.21665},
            "hour": 16,
            "detour_pct": 45.0,
        },
    )
    assert r2.status_code in (400, 422)


def test_api_route_identical_when_zero_detour():
    body = {
        "start": {"lat": 28.6312, "lon": 77.22222},
        "end": {"lat": 28.633, "lon": 77.21665},
        "hour": 16,
        "detour_pct": 0.0,
    }
    resp = client.post("/api/route", json=body)
    assert resp.status_code == 200
    data = resp.json()
    assert data["alternative_found"] is False
    assert data["sunstep"]["metrics"]["shade_gained_pct"] == 0.0
    assert data["sunstep"]["metrics"]["detour_pct"] == 0.0
    assert (
        data["fastest"]["geojson"]["geometry"]["coordinates"]
        == data["sunstep"]["geojson"]["geometry"]["coordinates"]
    )


def test_api_best_time_valid_and_edge_cases():
    body = {
        "start": {"lat": 28.6312, "lon": 77.22222},
        "end": {"lat": 28.633, "lon": 77.21665},
        "detour_pct": 10.0,
    }
    resp = client.post("/api/best-time", json=body)
    assert resp.status_code == 200
    data = resp.json()

    hourly = data["hourly"]
    assert len(hourly) == 10
    assert [e["hour"] for e in hourly] == list(range(8, 18))

    min_exp = min(e["sunstep_sun_exposure_pct"] for e in hourly)
    max_exp = max(e["sunstep_sun_exposure_pct"] for e in hourly)
    best_row = next(e for e in hourly if e["hour"] == data["best_hour"])
    worst_row = next(e for e in hourly if e["hour"] == data["worst_hour"])
    assert best_row["sunstep_sun_exposure_pct"] == min_exp
    assert worst_row["sunstep_sun_exposure_pct"] == max_exp

    # 0% detour: no shaded alternative at any hour
    resp_zero = client.post(
        "/api/best-time",
        json={
            "start": {"lat": 28.6312, "lon": 77.22222},
            "end": {"lat": 28.633, "lon": 77.21665},
            "detour_pct": 0.0,
        },
    )
    assert resp_zero.status_code == 200
    assert all(e["alternative_found"] is False for e in resp_zero.json()["hourly"])
    assert all(e["shade_gained_pct"] == 0.0 for e in resp_zero.json()["hourly"])

    # Out-of-bounds returns HTTP 400
    resp_oob = client.post(
        "/api/best-time",
        json={
            "start": {"lat": 28.6129, "lon": 77.2295},
            "end": {"lat": 28.633, "lon": 77.21665},
            "detour_pct": 10.0,
        },
    )
    assert resp_oob.status_code == 400
    assert "outside" in resp_oob.json()["detail"].lower()

    # Invalid detour percentage rejected
    resp_bad_detour = client.post(
        "/api/best-time",
        json={
            "start": {"lat": 28.6312, "lon": 77.22222},
            "end": {"lat": 28.633, "lon": 77.21665},
            "detour_pct": 50.0,
        },
    )
    assert resp_bad_detour.status_code in (400, 422)


def test_api_heat_traps_structure_dedup_and_caching():
    r1 = client.get("/api/heat-traps")
    assert r1.status_code == 200
    data = r1.json()

    assert data["hours_analyzed"] == [11, 12, 13, 14, 15, 16]
    assert data["total_edges"] > 0
    # Must be deduplicated undirected segments (fewer than 2582 directed edges)
    assert data["total_edges"] < 2582
    assert 0 < data["flagged_segments"] <= data["total_edges"]
    assert 0.0 <= data["mean_peak_exposure_pct"] <= 100.0

    fc = data["geojson"]
    assert fc["type"] == "FeatureCollection"
    assert len(fc["features"]) == data["flagged_segments"]

    seen_keys = set()
    for feat in fc["features"]:
        props = feat["properties"]
        assert props["peak_sun_exposure_pct"] >= 95.0
        seg_key = (props["u"], props["v"], props["key"])
        assert seg_key not in seen_keys
        seen_keys.add(seg_key)
        coords = feat["geometry"]["coordinates"]
        assert feat["geometry"]["type"] == "LineString"
        assert len(coords) >= 2
        # Valid [lon, lat] around Connaught Place
        assert 77.0 < coords[0][0] < 77.5
        assert 28.4 < coords[0][1] < 28.9

    # Cached second request must return identical payload
    r2 = client.get("/api/heat-traps")
    assert r2.status_code == 200
    assert r2.json() == data


def test_static_frontend_served_at_root():
    r_html = client.get("/")
    assert r_html.status_code == 200
    assert "Sunstep" in r_html.text
    assert "destination-select" in r_html.text
    assert "best-time-chart" in r_html.text
    assert "heat-trap-toggle" in r_html.text
    assert "card-drag-handle" in r_html.text
    assert "card-resize-handle" in r_html.text
    assert client.get("/style.css").status_code == 200
    r_js = client.get("/app.js")
    assert r_js.status_code == 200
    assert "tile.openstreetmap.org" in r_js.text


def test_backend_and_app_import_safety():
    """Confirm app.py and backend/main.py stay 100% GIS-free (AST + fresh subprocess)."""
    root = Path(__file__).resolve().parent.parent
    for rel in ("app.py", "backend/main.py"):
        path = root / rel
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        bad = imported & FORBIDDEN_RUNTIME_IMPORTS
        assert not bad, f"{rel} imports forbidden packages: {sorted(bad)}"

    # Fresh Python subprocess check verifying sys.modules after importing app
    code = (
        "import sys; import app; "
        f"bad = sorted({sorted(FORBIDDEN_RUNTIME_IMPORTS)!r} and "
        f"(set({sorted(FORBIDDEN_RUNTIME_IMPORTS)!r}) & set(sys.modules))); "
        "assert not bad, f'Forbidden modules loaded: {bad}'; print('OK')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.stdout.strip() == "OK"


def test_multicity_endpoints_jaipur_agra_mumbai():
    for city in ("jaipur", "agra", "mumbai"):
        r_meta = client.get("/api/meta", params={"city": city})
        assert r_meta.status_code == 200
        meta = r_meta.json()
        assert meta["study_area"]["routing_radius_m"] == 600.0
        assert len(meta["presets"]) >= 3

        r_sh = client.get("/api/shadows", params={"hour": 16, "city": city})
        assert r_sh.status_code == 200
        assert r_sh.json()["geojson"]["type"] == "FeatureCollection"

        p1 = meta["presets"][0]
        r_route = client.post(
            "/api/route",
            json={
                "city": city,
                "start": {"lat": p1["start"][0], "lon": p1["start"][1]},
                "end": {"lat": p1["end"][0], "lon": p1["end"][1]},
                "hour": p1["recommended_hour"],
                "detour_pct": 10.0,
            },
        )
        assert r_route.status_code == 200
        rdata = r_route.json()
        assert rdata["snapped_start"]["node_id"] == p1["origin_node"]
        assert rdata["snapped_end"]["node_id"] == p1["dest_node"]
        assert rdata["fastest"]["metrics"]["distance_m"] > 0

        r_bt = client.post(
            "/api/best-time",
            json={
                "city": city,
                "start": {"lat": p1["start"][0], "lon": p1["start"][1]},
                "end": {"lat": p1["end"][0], "lon": p1["end"][1]},
                "detour_pct": 10.0,
            },
        )
        assert r_bt.status_code == 200
        assert len(r_bt.json()["hourly"]) == 10

        r_ht = client.get("/api/heat-traps", params={"city": city})
        assert r_ht.status_code == 200
        ht = r_ht.json()
        assert ht["hours_analyzed"] == [11, 12, 13, 14, 15, 16]
        assert ht["total_edges"] > 0
        assert ht["geojson"]["type"] == "FeatureCollection"


def test_invalid_city_returns_400():
    assert client.get("/api/meta", params={"city": "unknown_city"}).status_code == 400
    assert client.get("/api/shadows", params={"hour": 16, "city": "unknown_city"}).status_code == 400
    assert client.get("/api/heat-traps", params={"city": "unknown_city"}).status_code == 400
    r_route = client.post(
        "/api/route",
        json={
            "city": "unknown_city",
            "start": {"lat": 28.6312, "lon": 77.22222},
            "end": {"lat": 28.633, "lon": 77.21665},
            "hour": 16,
            "detour_pct": 10.0,
        },
    )
    assert r_route.status_code == 400
    assert "detail" in r_route.json()
