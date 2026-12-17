"""Offline solar position calculations using pvlib.

OFFLINE ONLY. Never import this module from the deployed Vercel runtime
(app.py, backend/, shaderoute/router.py, shaderoute/metrics.py).

Why we need this
----------------
To project building shadows at each hour of the day, we need two angles:
- Solar azimuth (degrees clockwise from North: 90° = East, 180° = South, 270° = West).
- Apparent solar elevation (degrees above the horizon, accounting for atmospheric refraction).

When the sun is at or below 5° elevation, shadows become unrealistically long and
low-horizon obstructions dominate, so we skip shadow generation for those slots.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import pandas as pd
import pvlib

from shaderoute import (
    CALCULATION_DATE,
    CENTER_LAT,
    CENTER_LON,
    HOURS,
    TIMEZONE,
)

MIN_ELEVATION_DEG = 5.0


@dataclass(frozen=True)
class SolarPosition:
    """Solar geometry for a single hourly slot."""

    hour: int
    timestamp: str
    azimuth_deg: float
    apparent_elevation_deg: float
    casts_shadows: bool

    def to_dict(self) -> dict:
        return asdict(self)


def compute_hourly_solar_positions(
    date: str = CALCULATION_DATE,
    hours: list[int] | tuple[int, ...] = tuple(HOURS),
    latitude: float = CENTER_LAT,
    longitude: float = CENTER_LON,
    timezone: str = TIMEZONE,
    min_elevation_deg: float = MIN_ELEVATION_DEG,
) -> dict[int, SolarPosition]:
    """Compute timezone-aware solar positions for every requested hour.

    Returns a dictionary keyed by integer hour (e.g. 8..17).
    """
    if not hours:
        return {}

    timestamps = pd.DatetimeIndex(
        [pd.Timestamp(f"{date} {h:02d}:00:00", tz=timezone) for h in hours]
    )
    solpos = pvlib.solarposition.get_solarposition(
        time=timestamps,
        latitude=latitude,
        longitude=longitude,
    )

    positions: dict[int, SolarPosition] = {}
    for ts, row in solpos.iterrows():
        hour = int(ts.hour)
        azimuth = float(row["azimuth"])
        elevation = float(row["apparent_elevation"])
        positions[hour] = SolarPosition(
            hour=hour,
            timestamp=ts.isoformat(),
            azimuth_deg=round(azimuth, 3),
            apparent_elevation_deg=round(elevation, 3),
            casts_shadows=elevation > min_elevation_deg,
        )
    return positions
