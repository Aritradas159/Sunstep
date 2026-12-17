"""Unit tests for solar position (pvlib) and building-shadow geometry."""

from __future__ import annotations

import pytest
from shapely.geometry import MultiPolygon, Point, Polygon

from shaderoute import CALCULATION_DATE, HOURS
from shaderoute.shadows import (
    MAX_SHADOW_LENGTH_M,
    cast_building_shadow,
    shadow_to_geojson,
    shadow_vector,
)
from shaderoute.sun import compute_hourly_solar_positions


def test_solar_positions_all_hours_and_timezone():
    positions = compute_hourly_solar_positions()
    assert list(positions.keys()) == list(HOURS)
    for hour, pos in positions.items():
        assert pos.hour == hour
        assert pos.timestamp.startswith(f"{CALCULATION_DATE}T{hour:02d}:00:00+05:30")
        assert 0.0 <= pos.azimuth_deg <= 360.0
        assert pos.apparent_elevation_deg > 5.0
        assert pos.casts_shadows is True


def test_10m_cube_at_45_deg_casts_10m_west_at_azimuth_90():
    building = Polygon([(0, 0), (10, 0), (10, 10), (0, 10)])
    shadow = cast_building_shadow(building, height_m=10.0, azimuth_deg=90.0, elevation_deg=45.0)
    assert shadow is not None and not shadow.is_empty
    minx, miny, maxx, maxy = shadow.bounds
    # Sun in the East (90 deg) -> shadow extends 10 m West from x=0 to x=-10
    assert minx == pytest.approx(-10.0, abs=0.05)
    assert maxx == pytest.approx(0.0, abs=0.05)
    assert miny == pytest.approx(0.0, abs=0.05)
    assert maxy == pytest.approx(10.0, abs=0.05)
    assert shadow.area == pytest.approx(100.0, abs=0.5)


def test_10m_cube_at_45_deg_casts_10m_east_at_azimuth_270():
    building = Polygon([(0, 0), (10, 0), (10, 10), (0, 10)])
    shadow = cast_building_shadow(building, height_m=10.0, azimuth_deg=270.0, elevation_deg=45.0)
    assert shadow is not None and not shadow.is_empty
    minx, miny, maxx, maxy = shadow.bounds
    # Sun in the West (270 deg) -> shadow extends 10 m East from x=10 to x=20
    assert minx == pytest.approx(10.0, abs=0.05)
    assert maxx == pytest.approx(20.0, abs=0.05)
    assert miny == pytest.approx(0.0, abs=0.05)
    assert maxy == pytest.approx(10.0, abs=0.05)
    assert shadow.area == pytest.approx(100.0, abs=0.5)


def test_morning_shadows_west_and_afternoon_shadows_east_connaught_place():
    positions = compute_hourly_solar_positions()
    # 08:00 IST -> sun in East -> shadow dx must be negative (West)
    vec_08 = shadow_vector(10.0, positions[8].azimuth_deg, positions[8].apparent_elevation_deg)
    assert vec_08 is not None
    assert vec_08[0] < 0.0, f"Expected West shadow at 08:00, got dx={vec_08[0]}"

    # 16:00 IST -> sun in West -> shadow dx must be positive (East)
    vec_16 = shadow_vector(10.0, positions[16].azimuth_deg, positions[16].apparent_elevation_deg)
    assert vec_16 is not None
    assert vec_16[0] > 0.0, f"Expected East shadow at 16:00, got dx={vec_16[0]}"


def test_shadow_length_capped_at_60m():
    # 100 m tall building at 10 deg elevation would be ~567 m without cap.
    vec = shadow_vector(height_m=100.0, azimuth_deg=90.0, elevation_deg=10.0)
    assert vec is not None
    dx, dy, shadow_len = vec
    assert shadow_len == pytest.approx(MAX_SHADOW_LENGTH_M, abs=1e-6)
    assert abs(dx) == pytest.approx(MAX_SHADOW_LENGTH_M, abs=1e-6)
    assert abs(dy) == pytest.approx(0.0, abs=1e-6)


@pytest.mark.parametrize("elev", [-5.0, 0.0, 4.9, 5.0])
def test_low_elevation_skips_shadow_generation(elev):
    building = Polygon([(0, 0), (10, 0), (10, 10), (0, 10)])
    assert shadow_vector(10.0, azimuth_deg=90.0, elevation_deg=elev) is None
    assert cast_building_shadow(building, height_m=10.0, azimuth_deg=90.0, elevation_deg=elev) is None


def test_concave_courtyard_not_filled_by_convex_hull():
    # U-shaped building opening to the South (y=0..16, x=4..16 is an open courtyard).
    # With sun in the South (azimuth=180 -> shadow points North, +y),
    # the southern opening of the courtyard at (10, 2) must stay unshaded!
    u_shape = Polygon([
        (0, 0), (4, 0), (4, 16), (16, 16), (16, 0), (20, 0),
        (20, 20), (0, 20), (0, 0),
    ])
    shadow = cast_building_shadow(u_shape, height_m=5.0, azimuth_deg=180.0, elevation_deg=45.0)
    assert shadow is not None and not shadow.is_empty
    # A convex hull of footprint + translated footprint would falsely cover (10, 2).
    assert not shadow.contains(Point(10, 2))
    # Meanwhile, just north of the back wall at (10, 22) MUST be shaded.
    assert shadow.contains(Point(10, 22))


def test_multipolygon_building_shadow_supported():
    p1 = Polygon([(0, 0), (5, 0), (5, 5), (0, 5)])
    p2 = Polygon([(20, 0), (25, 0), (25, 5), (20, 5)])
    mp = MultiPolygon([p1, p2])
    shadow = cast_building_shadow(mp, height_m=5.0, azimuth_deg=270.0, elevation_deg=45.0)
    assert shadow is not None and not shadow.is_empty
    # Two 5x5 shadows pointing East -> total area ~50 m^2
    assert shadow.area == pytest.approx(50.0, abs=0.5)


def test_shadow_to_geojson_preserves_wgs84_polygons():
    # A 20 m x 20 m polygon near Connaught Place in EPSG:32643
    utm_poly = Polygon([
        (717000, 3169500),
        (717020, 3169500),
        (717020, 3169520),
        (717000, 3169520),
    ])
    fc = shadow_to_geojson(
        utm_poly, source_crs="EPSG:32643", hour=16, azimuth_deg=272.0, elevation_deg=38.6
    )
    assert fc["type"] == "FeatureCollection"
    assert len(fc["features"]) == 1
    geom = fc["features"][0]["geometry"]
    assert geom["type"] in ("Polygon", "MultiPolygon")
    # Coordinates must be in [lon, lat] order around Connaught Place (~77.21, ~28.63)
    ring = geom["coordinates"][0] if geom["type"] == "Polygon" else geom["coordinates"][0][0]
    assert 77.0 < ring[0][0] < 77.5
    assert 28.4 < ring[0][1] < 28.9
