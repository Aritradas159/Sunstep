# Sunstep — Heat-Aware Pedestrian Navigation

**Live Demo:** [https://sunstep-ten.vercel.app/](https://sunstep-ten.vercel.app/)

Sunstep is a lightweight, GIS-free pedestrian routing web application that helps walkers avoid direct solar exposure across four major Indian urban corridors. Instead of running heavy geospatial computations on every request, Sunstep precomputes hourly building shadows and street-segment solar exposure offline, serving shade-optimized routes and urban heat-trap analytics in milliseconds.

---

## Live Destinations (May 15, 2026 · 08:00–17:00 IST)

| City | Study Zone | Radius | Nodes / Edges | Context Buildings | Best Verified Shade Gain (10% Detour) | Peak Heat-Traps (≥95% Sun, 11:00–16:00) |
|---|---|---:|---:|---:|---:|---:|
| **New Delhi** | Connaught Place | 800 m | 965 / 2,582 | 634 | **+25.5 pp** (16:00) | 1,002 / 1,292 segments |
| **Mumbai** | Kala Ghoda & Fort | 600 m | 311 / 902 | 385 | **+27.9 pp** (16:00) | 371 / 451 segments |
| **Jaipur** | Hawa Mahal & Bapu Bazaar | 600 m | 286 / 744 | 780 | **+22.2 pp** (16:00) | 257 / 373 segments |
| **Agra** | Taj Ganj Heritage Walk | 600 m | 372 / 968 | 64 | **+5.5 pp** (08:00) | 464 / 484 segments |

---

## Key Features

* **Shade-Aware Routing:** Compares the fastest pedestrian route against the shadiest alternative within a configurable detour budget, reporting distance, walk time (`1.3 m/s`), estimated sun exposure, and sun-exposed equivalent distance.
* **Interactive Day Animation (08:00–17:00 IST):** Scrub or animate hourly solar azimuth/elevation and watch building shadows sweep across the street network in real time.
* **Best Time to Walk:** Scans all 10 daylight hours for any origin-destination pair so walkers can shift departure times when overhead midday sun leaves few shaded paths.
* **Urban Planner — Peak Heat-Traps Overlay:** Highlights persistently sun-exposed street corridors across `11:00–16:00` IST to support municipal shade interventions (trees, canopies, cooling corridors).
* **Custom Pin & Landmark Presets:** Click anywhere inside the dashed study zone to set custom Start (A) and End (B) pins, or launch verified landmark-to-landmark demo walks in any of the 4 live cities.

---

## Architecture & Performance

Sunstep separates offline geospatial precomputation from online serving:

* **Offline Pipeline (`shaderoute/`, `scripts/`):** Downloads OpenStreetMap pedestrian networks and building footprints, computes solar geometry and projected building shadow polygons for each hour, and exports compact JSON/GeoJSON artifacts to `data/deploy/`.
* **GIS-Free Runtime (`backend/`, `frontend/`, `app.py`):** Runs purely on **FastAPI**, **Uvicorn**, **Pydantic**, and **NetworkX** (zero `shapely`, `geopandas`, `osmnx`, or `pvlib` imports at runtime) with a Leaflet + OpenStreetMap frontend deployed on Vercel.

**Verified Benchmarks:**
* `/api/route`: **`8.85 ms`** median latency
* `/api/best-time` (10-hour scan): **`51.8 ms`**
* `/api/heat-traps`: **`6.65 ms`**
* Total precomputed runtime bundle (all 4 cities): **`4.70 MB`**
* Automated test suite: **`58 / 58`** passing (`pytest`)

---

## Data Transparency & Limitations

* **Geometric Solar Exposure Only:** Sunstep estimates geometric direct-sun exposure from building shadows, not air temperature, humidity, or radiant thermal comfort (WBGT/UTCI).
* **Building Height Fallback:** Where OpenStreetMap lacks explicit `height` or `building:levels` tags, buildings default to **`9.0 m`** (per-city height source breakdowns are exposed via `/api/meta` and displayed in the UI).
* **Unmodelled Micro-Shade:** Tree canopy, temporary awnings, and colonnade/arcade overhangs are not modelled. Where OSM building coverage is sparse (such as Taj Ganj, Agra with 64 mapped polygons), Sunstep reports smaller gains honestly rather than fabricating shade.
* **Attribution:** Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright) (ODbL 1.0).

---

## API Endpoints

All endpoints accept an optional `city` parameter (`delhi` default, `mumbai`, `jaipur`, `agra`):

* `GET /api/meta?city=delhi` — Study area metadata, solar positions, height-source audit, and verified presets.
* `GET /api/shadows?hour=16&city=delhi` — Precomputed building shadow GeoJSON for hours `8`–`17`.
* `POST /api/route` — Fastest vs. Sunstep shade-optimized route comparison.
* `POST /api/best-time` — 10-hour exposure comparison for a given Start/End pair.
* `GET /api/heat-traps?city=delhi` — Peak midday (`11:00–16:00`) sun-exposed corridor segments.
