# Sunstep — Heat-Aware Pedestrian Navigation (Connaught Place)

**Sunstep** is an open-source, time-aware pedestrian shade-routing web application for **Connaught Place, New Delhi, India**.

Instead of only recommending the shortest walking path, Sunstep compares:
- **Fastest Route** (red dashed): minimizes walking distance.
- **Sunstep Route** (emerald solid): minimizes estimated direct-sun exposure over the pedestrian corridor, subject to a user-selected detour budget (`0%–30%`).

Users can click anywhere inside the `800 m` Connaught Place study zone (or pick from 3 demo routes), scrub the departure time from `08:00` to `17:00 IST`, or click **Play Day Animation** to watch building shadows and recommended routes shift across the day.

> ⚠️ **Important Disclaimer:** Sunstep estimates *geometric direct-sun exposure* over a `4.5 m` buffered pedestrian corridor from building shadows only. It does **not** measure air temperature, humidity, radiant heat, or thermal comfort. Tree, awning, arcade, and colonnade shade are excluded.

---

## Study Area & Modeling Parameters

- **Location:** Connaught Place, New Delhi (`28.6315° N, 77.2167° E`)
- **Routing radius:** `800 m` (walking network: `965` nodes, `2,582` directed edges in `EPSG:32643`)
- **Shadow context radius:** `865 m` (`634` building polygons fetched so buildings just outside the boundary can cast shadows inward; exported shadows are clipped back to `800 m`)
- **Date & Timezone:** `15 May 2026`, `Asia/Kolkata` (`IST`), hourly slots `08:00–17:00`
- **Walking speed:** `1.3 m/s`

### How Shadow Geometry & Exposure Work

1. **Solar Position (`pvlib`):** Computes timezone-aware solar azimuth and apparent elevation for every hour `08:00–17:00`. Shadows are skipped if elevation ≤ `5°` and shadow length is capped at `60 m`.
2. **Swept Building Shadows (`shapely` in UTM `EPSG:32643`):** For each building footprint, every exterior and interior wall segment is swept along the shadow vector `(dx, dy)` into wall quadrilaterals and unioned with the translated footprint (no `convex_hull`, preserving concave courtyards). The original building footprint is subtracted, shadows are merged with `shapely.unary_union`, simplified by `0.5 m` (`preserve_topology=True`), and exported to compact 5-decimal `EPSG:4326` GeoJSON.
3. **Pedestrian-Corridor Shade Fractions:** Each directed street edge is buffered by `4.5 m` and intersected with hourly shadows via a Shapely 2.x `STRtree` to compute `shade_08`…`shade_17` ∈ `[0.0, 1.0]`.
4. **Runtime Routing (`networkx` + pure Python only):** Snaps coordinates using pure-Python Haversine distance, computes the fastest path, and evaluates penalty weights `λ ∈ [0.5, 1.0, 2.0, 4.0, 8.0]` with `edge_cost = length × (1 + λ × (1 − shade))`, picking the lowest sun-exposed candidate within the detour budget.

### Building Height Transparency & Limitations

| Height Source | Within 800 m Routing Area (`n = 528`) | All 865 m Shadow Context (`n = 634`) |
|---|---:|---:|
| OSM `height` tag | `1` (`0.2%`) | `1` (`0.2%`) |
| OSM `building:levels × 3.0 m` | `106` (`20.1%`) | `112` (`17.7%`) |
| Default `9.0 m` assumption | `421` (`79.7%`) | `521` (`82.2%`) |

- **Vegetation:** OSM vegetation audit was unavailable during Sprint 1 due to Overpass HTTP 502; tree shade is excluded from hourly shadow calculations.
- **Heuristic routing:** Sampling 5 penalty weights is fast and practical, not a guarantee of global constrained-shortest-path optimality.
- **Exposure-equivalent distance:** `sun_exposed_m` is an exposure-equivalent pedestrian-corridor distance (`∑ length × sun_fraction`), not a literal road-centreline measurement.

---

## Verified 200-Pair Benchmark (`seed = 42`)

| Scenario | Valid Pairs | Pairs Improved | Mean Abs Reduction | Median Abs Reduction | Mean Rel Reduction | Max Abs Reduction |
|---|---:|---:|---:|---:|---:|---:|
| 12:00 IST, 5% detour | 200 | 25 (12.5%) | 0.13 pp | 0.00 pp | 0.05% | 3.20 pp |
| 12:00 IST, 10% detour | 200 | 25 (12.5%) | 0.13 pp | 0.00 pp | 0.05% | 3.20 pp |
| 16:00 IST, 5% detour | 200 | 92 (46.0%) | 3.16 pp | 0.00 pp | 2.67% | 24.00 pp |
| 16:00 IST, 10% detour | 200 | 110 (55.0%) | 5.09 pp | 1.10 pp | 3.78% | 25.50 pp |

---

## Local Setup & Running Locally (Windows PowerShell)

Requires **Python 3.13** (matches `.python-version` and `pyproject.toml`).

```powershell
# 1. Create virtual environment & install dependencies
py -V:3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements-precompute.txt
.venv\Scripts\python.exe -m pip install --only-binary=:all: -r requirements-dev.txt
.venv\Scripts\python.exe -m pip check

# 2. Run the full offline test suite
.venv\Scripts\python.exe -m pytest -v

# 3. Start the local web app on 127.0.0.1 only
.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Then open `http://127.0.0.1:8000` in your browser.

---

## Manual GitHub + Vercel Deployment Guide

Sunstep is architected for Vercel's Python/FastAPI runtime:
- Root `app.py` exposes the FastAPI `app` instance.
- `requirements.txt` contains **only** `fastapi`, `pydantic`, and `networkx` (zero geospatial packages).
- `pyproject.toml` keeps `dependencies = []` so Vercel never installs heavy offline libraries.
- `vercel.json` and `.vercelignore` bundle `data/deploy/` (`~2.25 MB`) and `frontend/` while excluding `.venv/`, `data/cache/`, `data/processed/`, `scripts/`, `tests/`, `benchmark/`, and `outputs/`.

### Steps to deploy manually
1. **Commit to GitHub:** Ensure `data/deploy/` (`metadata.json`, `graph.json`, `shadows_08.geojson`–`shadows_17.geojson`) is committed (`.gitignore` allows `data/deploy/` while excluding `.venv/`, `data/cache/`, and `data/processed/`). Push your repository to GitHub.
2. **Import in Vercel:** Sign in to [vercel.com](https://vercel.com), click **Add New → Project**, and select your GitHub repository.
3. **Verify settings:** Framework Preset: *Other* (or *FastAPI* if auto-detected), Root Directory: `./`. No environment variables or database are needed.
4. **Deploy:** Click **Deploy**. Vercel installs `requirements.txt` with Python 3.13 and serves both `/api/*` and the interactive Leaflet frontend at `/`.

---

## Attribution, Credits & AI Disclosure

- **Map & Building Data:** © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright), available under the Open Database License (ODbL 1.0).
- **Open-Source Libraries:** FastAPI, Pydantic, NetworkX, Leaflet 1.9.4 (loaded via pinned CDN with SRI), OSMnx, GeoPandas, Shapely, pvlib, and Matplotlib.
- **AI Assistance Disclosure:** This project was developed with assistance from Antigravity, an AI coding assistant.
