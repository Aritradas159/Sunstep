<div align="center">

# ☀️ Sunstep
### Heat-Aware Pedestrian Navigation for Indian Cities

### 🏆 1st Place Winner — Parallax Hackathon 2026 (Invoqe)
**Ranked #1 overall out of 869+ registrations & Top 10 Finalists · Built by Team Codexa**

**Walk smarter under the sun — trade a few extra metres for up to +27.9 percentage points more shade.**

[![1st Place Winner](https://img.shields.io/badge/🥇_1st_Place_Winner-Parallax_Hackathon_2026-eab308?style=for-the-badge)](#-achievement--recognition)
[![Live Demo](https://img.shields.io/badge/Live_Demo-sunstep--ten.vercel.app-059669?style=for-the-badge&logo=vercel&logoColor=white)](https://sunstep-ten.vercel.app/)
[![Demo Video](https://img.shields.io/badge/Winning_Pitch_&_Demo-YouTube-dc2626?style=for-the-badge&logo=youtube&logoColor=white)](https://youtu.be/ueoF4cUqR-U)
[![Cities](https://img.shields.io/badge/Live_Cities-4_Indian_Hubs-0284c7?style=for-the-badge)](#live-destinations)
[![Routing Latency](https://img.shields.io/badge/Median_Routing-8.85_ms-f59e0b?style=for-the-badge)](#architecture--verified-benchmarks)
[![Tests](https://img.shields.io/badge/Tests-58%2F58_Passing-16a34a?style=for-the-badge)](#architecture--verified-benchmarks)
[![Runtime](https://img.shields.io/badge/Runtime-100%25_GIS--Free_(4.70_MB)-6366f1?style=for-the-badge)](#architecture--verified-benchmarks)

[**Explore Live App →**](https://sunstep-ten.vercel.app/) · [**Watch Winning Pitch Video**](https://youtu.be/ueoF4cUqR-U) · [**Achievement**](#-achievement--recognition) · [**API Reference**](#api-reference)

</div>

---

## 🏆 Achievement & Recognition

> **🥇 1st Place Winner — Parallax Hackathon 2026** *(Organised by Invoqe · Unstop)*
>
> * **Competition Scale:** 869+ registrations nationwide → Shortlisted in **Top 10 Finalists** → **1st Place Overall**
> * **Team:** **Team Codexa** (*Aritra Das & Vaishnavi Sriram*)
> * **Final Round Submission:** [Live Web Application](https://sunstep-ten.vercel.app/) · [Final Pitch & Prototype Demo Video](https://youtu.be/ueoF4cUqR-U)

---

## Why Sunstep?

Standard navigation apps optimize strictly for the shortest path—even when that means walking straight across a sun-baked arterial road while a shaded street runs parallel just metres away.

**Sunstep** turns hourly solar geometry and building shadows into real-time pedestrian routing and urban heat diagnostics. By decoupling heavy geospatial processing offline from a lightweight, GIS-free serving layer, Sunstep delivers shade-optimized walks across four major Indian urban corridors in **under 9 milliseconds**.

| `🥇 1st Place` | `8.85 ms` | `+27.9 pp` | `4.70 MB` | `58 / 58` |
| :---: | :---: | :---: | :---: | :---: |
| Parallax Hackathon 2026 | Median `/api/route` latency | Peak verified shade gain (10% detour) | Total 4-city GIS-free runtime bundle | Automated `pytest` checks passing |

---

## Live Destinations

*Modeled for peak summer solar geometry: **May 15, 2026 · 08:00–17:00 IST***

| City | Study Corridor | Radius | Graph (Nodes / Edges) | Context Buildings | Best Verified Shade Gain (10% Detour) | Peak Heat-Traps (≥95% Sun, 11:00–16:00) |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| **New Delhi** | Connaught Place | `800 m` | `965` / `2,582` | `634` | **+25.5 pp** *(16:00)* | `1,002 / 1,292` segments |
| **Mumbai** | Kala Ghoda & Fort | `600 m` | `311` / `902` | `385` | **+27.9 pp** *(16:00)* | `371 / 451` segments |
| **Jaipur** | Hawa Mahal & Bapu Bazaar | `600 m` | `286` / `744` | `780` | **+22.2 pp** *(16:00)* | `257 / 373` segments |
| **Agra** | Taj Ganj Heritage Walk | `600 m` | `372` / `968` | `64` | **+5.5 pp** *(08:00)* | `464 / 484` segments |

---

## Core Features

* **Shade-Aware Route Comparison:** Computes the fastest path alongside the shadiest alternative within a user-controlled detour budget (`0%–30%`), displaying distance, walk time (`1.3 m/s`), estimated sun exposure, and sun-exposed equivalent distance.
* **Interactive Day Animation (`08:00–17:00 IST`):** Scrub or play hourly solar azimuth and elevation changes to watch building shadows sweep across the street network in real time.
* **Best Time to Walk:** Scans all 10 daylight hours for any origin-destination pair so walkers can shift departure windows when overhead midday sun leaves minimal shade.
* **Urban Planner — Peak Heat-Traps Overlay:** Surfaces corridors averaging `≥95%` direct sun exposure across `11:00–16:00 IST`, turning pedestrian routing data into an open-data audit for trees, canopies, and cooling corridors.
* **Multi-City Live Switching & Custom Pins:** Jump seamlessly between Delhi, Mumbai, Jaipur, and Agra using verified landmark-to-landmark presets or click anywhere inside a study zone to place custom Start (A) and End (B) pins.

---

## Architecture & Verified Benchmarks

Running heavy geospatial libraries (`shapely`, `geopandas`, `osmnx`, `pvlib`) on every live request is slow, memory-intensive, and brittle on serverless infrastructure. Sunstep eliminates that bottleneck with a strict two-stage architecture:

```text
┌──────────────────────────────────────────────────────────┐
│  STAGE 1 · OFFLINE PRECOMPUTATION (shaderoute/, scripts/)│
│  OSMnx · GeoPandas · Shapely · pvlib                     │
│  • Fetch pedestrian graphs & building footprints         │
│  • Compute hourly solar azimuth/elevation & shadows      │
│  • Audit height sources & export compact artifacts       │
└───────────────────────────┬──────────────────────────────┘
                            │  4.70 MB JSON / GeoJSON (data/deploy/)
                            ▼
┌──────────────────────────────────────────────────────────┐
│  STAGE 2 · GIS-FREE RUNTIME (backend/, frontend/, app.py)│
│  FastAPI · Uvicorn · Pydantic · NetworkX · Leaflet       │
│  • Zero GIS library imports at runtime                   │
│  • In-memory LRU-cached graphs & overlays on Vercel      │
└──────────────────────────────────────────────────────────┘
