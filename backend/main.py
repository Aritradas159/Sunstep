"""Sunstep FastAPI backend — Connaught Place heat-aware pedestrian navigation.

RUNTIME SAFE: Imports only FastAPI, Pydantic, NetworkX (via shaderoute.router),
and Python standard-library modules. Never imports osmnx, geopandas, shapely,
pvlib, scipy, matplotlib, or pickle.

Deployment notes
----------------
- Precomputed JSON/GeoJSON artifacts from `data/deploy/` are loaded once via
  `functools.lru_cache` (no deprecated `@app.on_event("startup")` hooks).
- All `/api/*` routes are registered BEFORE mounting `frontend/` as StaticFiles
  at `/`, so API routes always take precedence locally and on Vercel.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from shaderoute import HOURS
from shaderoute.router import (
    CoordinateError,
    RouteNotFoundError,
    ShadeRouter,
    validate_coordinate,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEPLOY_DIR = PROJECT_ROOT / "data" / "deploy"
CITIES_DEPLOY_DIR = DEPLOY_DIR / "cities"
FRONTEND_DIR = PROJECT_ROOT / "frontend"

SUPPORTED_CITIES: tuple[str, ...] = ("delhi", "jaipur", "agra", "mumbai")
PEAK_HEAT_HOURS: tuple[int, ...] = (11, 12, 13, 14, 15, 16)
HEAT_TRAP_THRESHOLD_PCT = 95.0

# Five verified Connaught Place demo routes (exact [lat, lon] of actual graph nodes).
# Preset #1 is the verified Sprint 2 16:00 benchmark route: 10248656818 -> 13449444079.
PRESET_ROUTES: list[dict[str, Any]] = [
    {
        "id": "outer-to-inner-west",
        "name": "East Outer Circle → Inner Circle West",
        "description": "Verified 16:00 benchmark walk (868 m fastest; +25.5 pp shade at 10% detour).",
        "start": [28.6312, 77.22222],
        "end": [28.633, 77.21665],
        "origin_node": 10248656818,
        "dest_node": 13449444079,
        "recommended_hour": 16,
    },
    {
        "id": "central-park-to-north-radial",
        "name": "Central Park South → North Radial",
        "description": "Mid-length walk crossing inner blocks (517 m fastest; +24.0 pp shade at 16:00).",
        "start": [28.63133, 77.21654],
        "end": [28.63536, 77.2182],
        "origin_node": 11462925640,
        "dest_node": 4350717935,
        "recommended_hour": 16,
    },
    {
        "id": "north-radial-to-central-circle",
        "name": "North Radial → Central Circle",
        "description": "Southbound radial walk into CP core (710 m fastest; +21.8 pp shade at 16:00).",
        "start": [28.63713, 77.21829],
        "end": [28.63146, 77.21697],
        "origin_node": 7227163054,
        "dest_node": 11448830042,
        "recommended_hour": 16,
    },
    {
        "id": "west-inner-to-southeast-outer",
        "name": "West Inner Circle → Southeast Outer",
        "description": "Eastbound cross-block walk (806 m fastest; +21.4 pp shade at 16:00).",
        "start": [28.63196, 77.21658],
        "end": [28.63069, 77.22314],
        "origin_node": 5485952482,
        "dest_node": 12044622879,
        "recommended_hour": 16,
    },
    {
        "id": "southwest-approach-to-north-radial",
        "name": "Southwest Approach → North Radial (Morning)",
        "description": "Long cross-CP morning walk (1,354 m fastest; +15.5 pp shade at 08:00).",
        "start": [28.62656, 77.21383],
        "end": [28.63575, 77.21827],
        "origin_node": 10264334428,
        "dest_node": 1762977414,
        "recommended_hour": 8,
    },
]


# ---------------------------------------------------------------------------
# Data loaders (cached once in memory, read-only JSON/GeoJSON)
# ---------------------------------------------------------------------------


def validate_city(city: str) -> str:
    """Validate and normalize a city identifier (returns HTTP 400 if unsupported)."""
    normalized = (city or "").strip().lower()
    if normalized not in SUPPORTED_CITIES:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported city '{city}'. Supported cities: {', '.join(SUPPORTED_CITIES)}.",
        )
    return normalized


def _city_dir(city: str) -> Path:
    return DEPLOY_DIR if city == "delhi" else (CITIES_DEPLOY_DIR / city)


@lru_cache(maxsize=8)
def get_metadata(city: str = "delhi") -> dict[str, Any]:
    path = (DEPLOY_DIR / "metadata.json") if city == "delhi" else (_city_dir(city) / "meta.json")
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=8)
def get_router(city: str = "delhi") -> ShadeRouter:
    return ShadeRouter.from_json_file(_city_dir(city) / "graph.json")


@lru_cache(maxsize=64)
def get_hourly_shadows(hour: int, city: str = "delhi") -> dict[str, Any]:
    if hour not in HOURS:
        raise ValueError(f"Unsupported hour: {hour}")
    path = _city_dir(city) / f"shadows_{hour:02d}.geojson"
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=8)
def get_heat_traps_summary(city: str = "delhi") -> dict[str, Any]:
    """Identify persistently sun-exposed street corridors during peak hours (11:00–16:00 IST).

    Deduplicates directed edges into undirected segments keyed by (min(u, v), max(u, v), key),
    computes mean peak sun exposure across hours 11..16, and flags segments >= 95%.
    100% GIS-free; uses only precomputed `graph.json` edge attributes.
    """
    router = get_router(city)
    peak_keys = [f"shade_{h:02d}" for h in PEAK_HEAT_HOURS]

    # Group directed edges into undirected segments without losing parallel edges.
    segments: dict[tuple[int, int, int], list[tuple[int, int, int, dict[str, Any]]]] = {}
    for u, v, k, data in router.graph.edges(keys=True, data=True):
        seg_key = (min(int(u), int(v)), max(int(u), int(v)), int(k))
        segments.setdefault(seg_key, []).append((int(u), int(v), int(k), data))

    exposures: list[float] = []
    features: list[dict[str, Any]] = []

    for (u_min, v_max, k), group in segments.items():
        dir_exposures: list[float] = []
        for _u, _v, _k, d in group:
            mean_shade = sum(float(d[pk]) for pk in peak_keys) / len(peak_keys)
            dir_exposures.append(100.0 * (1.0 - max(0.0, min(1.0, mean_shade))))
        peak_exposure_pct = sum(dir_exposures) / len(dir_exposures)
        exposures.append(peak_exposure_pct)

        if peak_exposure_pct >= HEAT_TRAP_THRESHOLD_PCT:
            rep_u, rep_v, _rep_k, rep_data = group[0]
            coords = rep_data.get("coords")
            if not coords or len(coords) < 2:
                nu = router.graph.nodes[rep_u]
                nv = router.graph.nodes[rep_v]
                coords = [
                    [round(float(nu["lon"]), 5), round(float(nu["lat"]), 5)],
                    [round(float(nv["lon"]), 5), round(float(nv["lat"]), 5)],
                ]
            features.append(
                {
                    "type": "Feature",
                    "properties": {
                        "u": u_min,
                        "v": v_max,
                        "key": k,
                        "length_m": round(float(rep_data.get("length", 0.0)), 1),
                        "peak_sun_exposure_pct": round(peak_exposure_pct, 1),
                    },
                    "geometry": {
                        "type": "LineString",
                        "coordinates": coords,
                    },
                }
            )

    mean_peak = round(sum(exposures) / len(exposures), 2) if exposures else 0.0
    return {
        "total_edges": len(segments),
        "flagged_segments": len(features),
        "mean_peak_exposure_pct": mean_peak,
        "hours_analyzed": list(PEAK_HEAT_HOURS),
        "geojson": {
            "type": "FeatureCollection",
            "features": features,
        },
    }


# Warm default Delhi artifacts at module import (no deprecated startup hook).
get_metadata("delhi")
get_router("delhi")


# ---------------------------------------------------------------------------
# Strict Pydantic request & response schemas
# ---------------------------------------------------------------------------


class PointCoord(BaseModel):
    lat: float = Field(..., ge=-90.0, le=90.0, description="WGS84 latitude in degrees")
    lon: float = Field(..., ge=-180.0, le=180.0, description="WGS84 longitude in degrees")


class RouteRequest(BaseModel):
    start: PointCoord
    end: PointCoord
    hour: int = Field(..., ge=8, le=17, description="Departure hour in IST (8..17)")
    detour_pct: float = Field(10.0, ge=0.0, le=30.0, description="Max acceptable detour percentage (0..30)")
    city: str = Field("delhi", description="Supported city ID (delhi, jaipur, agra, mumbai)")


class RouteMetricsOut(BaseModel):
    distance_m: float
    walk_time_min: float
    sun_exposed_m: float
    sun_exposure_pct: float
    shade_gained_pct: float
    extra_time_min: float
    detour_pct: float
    exposure_note: str


class RouteOptionOut(BaseModel):
    metrics: RouteMetricsOut
    geojson: dict[str, Any]


class SnappedPointOut(BaseModel):
    node_id: int
    lat: float
    lon: float
    snap_distance_m: float


class RouteResponse(BaseModel):
    hour: int
    detour_pct: float
    alternative_found: bool
    selected_penalty_weight: float
    snapped_start: SnappedPointOut
    snapped_end: SnappedPointOut
    fastest: RouteOptionOut
    sunstep: RouteOptionOut


class PresetRouteOut(BaseModel):
    id: str
    name: str
    description: str
    start: list[float]
    end: list[float]
    origin_node: int
    dest_node: int
    recommended_hour: int


class SolarPositionOut(BaseModel):
    hour: int
    timestamp: str
    azimuth_deg: float
    apparent_elevation_deg: float
    casts_shadows: bool


class HeightBreakdownOut(BaseModel):
    total: int
    counts: dict[str, int]
    percentages: dict[str, float]


class MetaResponse(BaseModel):
    app_name: str
    study_area: dict[str, Any]
    timezone: str
    calculation_date: str
    hours: list[int]
    walking_speed_mps: float
    solar_positions: dict[str, SolarPositionOut]
    building_heights_routing_area: HeightBreakdownOut
    building_heights_all_context: HeightBreakdownOut
    limitations: list[str]
    data_source: dict[str, Any]
    presets: list[PresetRouteOut]


class ShadowsResponse(BaseModel):
    hour: int
    solar: SolarPositionOut
    shadow_area_m2: float
    geojson: dict[str, Any]


class BestTimeRequest(BaseModel):
    start: PointCoord
    end: PointCoord
    detour_pct: float = Field(10.0, ge=0.0, le=30.0, description="Max acceptable detour percentage (0..30)")
    city: str = Field("delhi", description="Supported city ID (delhi, jaipur, agra, mumbai)")


class BestTimeHourOut(BaseModel):
    hour: int
    sunstep_sun_exposure_pct: float
    fastest_sun_exposure_pct: float
    shade_gained_pct: float
    walk_time_min: float
    detour_pct: float
    alternative_found: bool


class BestTimeResponse(BaseModel):
    best_hour: int
    worst_hour: int
    hourly: list[BestTimeHourOut]


class HeatTrapsResponse(BaseModel):
    total_edges: int
    flagged_segments: int
    mean_peak_exposure_pct: float
    hours_analyzed: list[int]
    geojson: dict[str, Any]


# ---------------------------------------------------------------------------
# FastAPI application (API routes declared BEFORE StaticFiles mount)
# ---------------------------------------------------------------------------

app = FastAPI(
    title="Sunstep API",
    description="Time-aware pedestrian shade routing for Connaught Place, New Delhi.",
    version="1.0.0",
)


@app.get("/api/meta", response_model=MetaResponse)
def api_meta(city: str = Query("delhi", description="City ID (delhi, jaipur, agra, mumbai)")) -> MetaResponse:
    """Return study-area metadata, hourly solar angles, height transparency, and presets."""
    city_id = validate_city(city)
    meta = get_metadata(city_id)
    presets = PRESET_ROUTES if city_id == "delhi" else meta.get("presets", [])
    return MetaResponse(
        app_name="Sunstep",
        study_area=meta["study_area"],
        timezone=meta["timezone"],
        calculation_date=meta["calculation_date"],
        hours=meta["hours"],
        walking_speed_mps=meta["walking_speed_mps"],
        solar_positions=meta["precompute"]["solar_positions"],
        building_heights_routing_area=meta["buildings"]["routing_area_only"],
        building_heights_all_context=meta["buildings"]["all_context"],
        limitations=meta["limitations"],
        data_source=meta["data_source"],
        presets=presets,
    )


@app.get("/api/shadows", response_model=ShadowsResponse)
def api_shadows(
    hour: int = Query(..., description="Hour of day in IST (8..17)"),
    city: str = Query("delhi", description="City ID (delhi, jaipur, agra, mumbai)"),
) -> ShadowsResponse:
    """Return precomputed hourly building-shadow GeoJSON and solar angles."""
    city_id = validate_city(city)
    if hour not in HOURS:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid hour '{hour}'. Sunstep supports hourly slots from 8 (08:00) to 17 (17:00) IST.",
        )

    meta = get_metadata(city_id)
    fc = get_hourly_shadows(hour, city_id)
    solar = meta["precompute"]["solar_positions"][f"{hour:02d}"]
    area_m2 = float(fc.get("properties", {}).get("shadow_area_m2", 0.0))

    return ShadowsResponse(
        hour=hour,
        solar=solar,
        shadow_area_m2=area_m2,
        geojson=fc,
    )


@app.post("/api/route", response_model=RouteResponse)
def api_route(payload: RouteRequest) -> RouteResponse:
    """Compute Fastest and Sunstep routes between two coordinates in the selected city."""
    city_id = validate_city(payload.city)
    router = get_router(city_id)
    try:
        res = router.route(
            start_lat=payload.start.lat,
            start_lon=payload.start.lon,
            end_lat=payload.end.lat,
            end_lon=payload.end.lon,
            hour=payload.hour,
            detour_budget_pct=payload.detour_pct,
        )
    except (CoordinateError, RouteNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    origin_id = int(res["origin_node"])
    dest_id = int(res["dest_node"])
    start_node_data = router.graph.nodes[origin_id]
    end_node_data = router.graph.nodes[dest_id]

    return RouteResponse(
        hour=res["hour"],
        detour_pct=res["detour_budget_pct"],
        alternative_found=res["alternative_found"],
        selected_penalty_weight=res["selected_penalty_weight"],
        snapped_start=SnappedPointOut(
            node_id=origin_id,
            lat=float(start_node_data["lat"]),
            lon=float(start_node_data["lon"]),
            snap_distance_m=float(res["origin_snap_m"]),
        ),
        snapped_end=SnappedPointOut(
            node_id=dest_id,
            lat=float(end_node_data["lat"]),
            lon=float(end_node_data["lon"]),
            snap_distance_m=float(res["dest_snap_m"]),
        ),
        fastest=RouteOptionOut(
            metrics=res["fastest_route"]["metrics"],
            geojson=res["fastest_route"]["geojson"],
        ),
        sunstep=RouteOptionOut(
            metrics=res["shade_route"]["metrics"],
            geojson=res["shade_route"]["geojson"],
        ),
    )


@app.post("/api/best-time", response_model=BestTimeResponse)
def api_best_time(payload: BestTimeRequest) -> BestTimeResponse:
    """Evaluate a snapped OD pair across all 10 hours (08:00–17:00 IST) to find the shadiest departure hour."""
    city_id = validate_city(payload.city)
    router = get_router(city_id)
    try:
        validate_coordinate(
            payload.start.lat,
            payload.start.lon,
            "origin",
            router.center_lat,
            router.center_lon,
            router.routing_radius_m,
        )
        validate_coordinate(
            payload.end.lat,
            payload.end.lon,
            "destination",
            router.center_lat,
            router.center_lon,
            router.routing_radius_m,
        )
        origin_id, _ = router.nearest_node(payload.start.lat, payload.start.lon)
        dest_id, _ = router.nearest_node(payload.end.lat, payload.end.lon)

        hourly: list[BestTimeHourOut] = []
        for h in HOURS:
            res = router.route_by_nodes(
                origin_node=origin_id,
                dest_node=dest_id,
                hour=h,
                detour_budget_pct=payload.detour_pct,
            )
            fm = res["fastest_route"]["metrics"]
            sm = res["shade_route"]["metrics"]
            hourly.append(
                BestTimeHourOut(
                    hour=h,
                    sunstep_sun_exposure_pct=sm["sun_exposure_pct"],
                    fastest_sun_exposure_pct=fm["sun_exposure_pct"],
                    shade_gained_pct=sm["shade_gained_pct"],
                    walk_time_min=sm["walk_time_min"],
                    detour_pct=sm["detour_pct"],
                    alternative_found=res["alternative_found"],
                )
            )
    except (CoordinateError, RouteNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Deterministic tie-breaking: lowest exposure -> shorter walk -> earlier hour.
    best_entry = min(
        hourly,
        key=lambda e: (e.sunstep_sun_exposure_pct, e.walk_time_min, e.hour),
    )
    # Deterministic tie-breaking: highest exposure -> longer walk -> earlier hour.
    worst_entry = max(
        hourly,
        key=lambda e: (e.sunstep_sun_exposure_pct, e.walk_time_min, -e.hour),
    )

    return BestTimeResponse(
        best_hour=best_entry.hour,
        worst_hour=worst_entry.hour,
        hourly=hourly,
    )


@app.get("/api/heat-traps", response_model=HeatTrapsResponse)
def api_heat_traps(city: str = Query("delhi", description="City ID (delhi, jaipur, agra, mumbai)")) -> HeatTrapsResponse:
    """Return persistently sun-exposed (>= 95%) street corridors during peak hours (11:00–16:00 IST)."""
    city_id = validate_city(city)
    return HeatTrapsResponse(**get_heat_traps_summary(city_id))


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    """Return 204 No Content so browsers do not log a 404 for /favicon.ico."""
    return Response(status_code=204)


# Mount static frontend LAST so /api/* routes always take precedence.
if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
