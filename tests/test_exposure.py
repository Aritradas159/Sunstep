"""Unit tests for pedestrian-corridor shade fraction calculations."""

from __future__ import annotations

import pytest
from shapely.geometry import LineString, Polygon

from shaderoute.exposure import compute_corridor_shade_fraction


def test_fully_shaded_corridor():
    edge = LineString([(0, 0), (100, 0)])
    # Huge shadow covering the entire corridor
    big_shadow = Polygon([(-20, -20), (120, -20), (120, 20), (-20, 20)])
    frac = compute_corridor_shade_fraction(edge, [big_shadow])
    assert frac == pytest.approx(1.0, abs=1e-6)


def test_completely_unshaded_corridor():
    edge = LineString([(0, 0), (100, 0)])
    far_shadow = Polygon([(200, 200), (250, 200), (250, 250), (200, 250)])
    frac = compute_corridor_shade_fraction(edge, [far_shadow])
    assert frac == 0.0


def test_partially_shaded_corridor():
    edge = LineString([(0, 0), (100, 0)])
    # Covers x from -20 to 50 (roughly half the 100 m buffered corridor)
    half_shadow = Polygon([(-20, -20), (50, -20), (50, 20), (-20, 20)])
    frac = compute_corridor_shade_fraction(edge, [half_shadow])
    assert 0.45 <= frac <= 0.55


def test_no_shadow_hour_returns_zero():
    edge = LineString([(0, 0), (100, 0)])
    assert compute_corridor_shade_fraction(edge, []) == 0.0


def test_overlapping_shadow_polygons_clamped_to_unit_interval():
    edge = LineString([(0, 0), (50, 0)])
    s1 = Polygon([(-20, -20), (80, -20), (80, 20), (-20, 20)])
    s2 = Polygon([(-20, -20), (80, -20), (80, 20), (-20, 20)])
    frac = compute_corridor_shade_fraction(edge, [s1, s2])
    assert 0.0 <= frac <= 1.0
    assert frac == pytest.approx(1.0, abs=1e-6)
