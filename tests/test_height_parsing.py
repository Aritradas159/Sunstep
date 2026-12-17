"""Unit tests for the building-height cascade (pure Python, no geospatial stack)."""

import math

import pytest

from shaderoute.data import parse_height_m, parse_levels, resolve_height


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("12", 12.0),
        ("12 m", 12.0),
        ("12.5m", 12.5),
        ("12,5 metres", 12.5),
        (" 30 meters ", 30.0),
        ("10;12", 10.0),
        (15, 15.0),
        ("100 ft", 30.48),
    ],
)
def test_parse_height_valid(raw, expected):
    assert parse_height_m(raw) == pytest.approx(expected)


@pytest.mark.parametrize("raw", [None, "", "  ", "tall", "-5", "0", "999", float("nan"), "12 storeys"])
def test_parse_height_invalid(raw):
    assert parse_height_m(raw) is None


def test_parse_levels():
    assert parse_levels("4") == 4.0
    assert parse_levels(3) == 3.0
    assert parse_levels("2;3") == 2.0
    assert parse_levels("ground") is None
    assert parse_levels(float("nan")) is None
    assert parse_levels("0") is None


def test_cascade_order():
    assert resolve_height("20 m", "2") == (20.0, "osm_height")
    assert resolve_height(None, "4") == (12.0, "osm_levels")
    assert resolve_height("garbage", "4") == (12.0, "osm_levels")
    assert resolve_height(None, None) == (9.0, "default_fallback")
    assert resolve_height(math.nan, math.nan) == (9.0, "default_fallback")
