"""ShadeRoute: time-aware pedestrian shade routing for Connaught Place, New Delhi.

IMPORTANT: This file is imported by BOTH the offline preprocessing scripts and the
deployed Vercel runtime. It must therefore stay pure Python: only constants here,
and never import osmnx / geopandas / shapely / pvlib / scipy / matplotlib.
"""

__version__ = "0.1.0"

# ---------------------------------------------------------------------------
# Strict study-area definition (do not expand)
# ---------------------------------------------------------------------------
CENTER_LAT = 28.6315
CENTER_LON = 77.2167

# Pedestrian routing is restricted to this radius around the centre.
ROUTING_RADIUS_M = 800.0

# Buildings are fetched slightly further out (865 m) ONLY so that buildings just
# outside the routing boundary can cast shadows into it. Exported shadows are
# clipped back to the 800 m routing boundary.
BUILDING_CONTEXT_RADIUS_M = 865.0

TIMEZONE = "Asia/Kolkata"
CALCULATION_DATE = "2026-05-15"
HOURS = list(range(8, 18))  # 08:00 .. 17:00 inclusive -> 10 hourly slots
WALKING_SPEED_MPS = 1.3

# ---------------------------------------------------------------------------
# Building height cascade
# ---------------------------------------------------------------------------
METRES_PER_LEVEL = 3.0
DEFAULT_BUILDING_HEIGHT_M = 9.0  # ASSUMPTION used when OSM has no height info
