/**
 * Sunstep — Frontend Map, Best-Time Chart, Heat-Traps & Draggable Panel Controller.
 *
 * Security & reliability guarantees:
 * - Relative same-origin API calls only (/api/meta, /api/shadows, /api/route,
 *   /api/best-time, /api/heat-traps).
 * - Zero eval() and zero innerHTML with API data; all text uses textContent.
 * - Zero browser geolocation requests.
 * - Separate AbortControllers + monotonic sequence IDs for route/shadow updates
 *   and Best-Time chart updates so rapid slider scrubbing never shows stale data.
 */

(() => {
  "use strict";

  const state = {
    city: "delhi",
    meta: null,
    hour: 16,
    detourPct: 10,
    start: null, // { lat, lon }
    end: null,   // { lat, lon }
    pickTarget: "start",
    activePresetId: null,
    isPlaying: false,
    playTimerId: null,
    shadowCache: new Map(),    // `${city}:${hour}` -> ShadowsResponse
    heatTrapsCache: new Map(), // city -> HeatTrapsResponse
    bestTimeData: null,
    citySeq: 0,
    cityController: null,
    updateSeq: 0,
    activeController: null,
    bestTimeSeq: 0,
    bestTimeController: null,
    bestTimeDebounceId: null,
    tileErrorNotified: false,
  };

  const els = {
    brandSubtitle: document.getElementById("brand-subtitle"),
    studyPill: document.getElementById("study-pill"),
    destSelect: document.getElementById("destination-select"),
    clickHint: document.getElementById("click-hint"),
    pickStartBtn: document.getElementById("pick-start-btn"),
    pickEndBtn: document.getElementById("pick-end-btn"),
    startCoordLabel: document.getElementById("start-coord-label"),
    endCoordLabel: document.getElementById("end-coord-label"),
    resetPinsBtn: document.getElementById("reset-pins-btn"),
    presetsHeading: document.getElementById("presets-heading"),
    presetList: document.getElementById("preset-list"),
    hourSlider: document.getElementById("hour-slider"),
    hourLabel: document.getElementById("hour-label"),
    solarReadout: document.getElementById("solar-readout"),
    playBtn: document.getElementById("play-btn"),
    bestTimeBadge: document.getElementById("best-time-badge"),
    bestTimeSubtitle: document.getElementById("best-time-subtitle"),
    bestTimeChart: document.getElementById("best-time-chart"),
    detourSlider: document.getElementById("detour-slider"),
    detourLabel: document.getElementById("detour-label"),
    heatTrapToggle: document.getElementById("heat-trap-toggle"),
    heatTrapSummary: document.getElementById("heat-trap-summary"),
    legendHeatTrap: document.getElementById("legend-heat-trap"),
    legendBoundaryLabel: document.getElementById("legend-boundary-label"),
    heightBadge: document.getElementById("height-badge"),
    infoBanner: document.getElementById("info-banner"),
    infoBannerText: document.getElementById("info-banner-text"),
    infoCloseBtn: document.getElementById("info-close-btn"),
    errorBanner: document.getElementById("error-banner"),
    errorBannerText: document.getElementById("error-banner-text"),
    errorCloseBtn: document.getElementById("error-close-btn"),
    mapStage: document.getElementById("map-stage"),
    card: document.getElementById("comparison-card"),
    cardDragHandle: document.getElementById("card-drag-handle"),
    cardResizeHandle: document.getElementById("card-resize-handle"),
    cardCollapseBtn: document.getElementById("card-collapse-btn"),
    cardResetBtn: document.getElementById("card-reset-btn"),
    routeStatus: document.getElementById("route-status"),
    gainPill: document.getElementById("gain-pill"),
    fastDist: document.getElementById("fast-dist"),
    fastTime: document.getElementById("fast-time"),
    fastSunPct: document.getElementById("fast-sun-pct"),
    fastSunM: document.getElementById("fast-sun-m"),
    sunDist: document.getElementById("sun-dist"),
    sunTime: document.getElementById("sun-time"),
    sunSunPct: document.getElementById("sun-sun-pct"),
    sunDetour: document.getElementById("sun-detour"),
  };

  let map = null;
  let boundaryCircle = null;
  let shadowLayer = null;
  let heatTrapLayer = null;
  let sunstepLayer = null;
  let fastestLayer = null;
  let startMarker = null;
  let endMarker = null;

  function showError(message) {
    els.errorBannerText.textContent = message;
    els.errorBanner.classList.remove("hidden");
  }

  function clearError() {
    els.errorBanner.classList.add("hidden");
    els.errorBannerText.textContent = "";
  }

  function showInfo(message) {
    els.infoBannerText.textContent = message;
    els.infoBanner.classList.remove("hidden");
  }

  function clearInfo() {
    els.infoBanner.classList.add("hidden");
    els.infoBannerText.textContent = "";
  }

  function makePinIcon(label, cssClass) {
    return L.divIcon({
      className: "",
      html: `<div class="pin-badge ${cssClass}">${label}</div>`,
      iconSize: [26, 26],
      iconAnchor: [13, 13],
    });
  }

  function initMap(centerLat, centerLon, radiusM) {
    map = L.map("map", { zoomControl: true }).setView([centerLat, centerLon], 16);

    const tileLayer = L.tileLayer(
      "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
      {
        maxZoom: 19,
        attribution:
          '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
      }
    );
    tileLayer.on("tileerror", () => {
      if (!state.tileErrorNotified) {
        state.tileErrorNotified = true;
        showInfo("Map tiles could not be loaded (offline or blocked). Shadows and routes remain interactive.");
      }
    });
    tileLayer.addTo(map);

    boundaryCircle = L.circle([centerLat, centerLon], {
      radius: radiusM,
      color: "#0f766e",
      weight: 2,
      dashArray: "6, 6",
      fillColor: "#0f766e",
      fillOpacity: 0.025,
      interactive: false,
    }).addTo(map);

    map.on("click", (evt) => {
      stopAnimation();
      state.activePresetId = null;
      highlightActivePreset();

      const coord = {
        lat: Number(evt.latlng.lat.toFixed(5)),
        lon: Number(evt.latlng.lng.toFixed(5)),
      };

      if (state.pickTarget === "start") {
        setStartPin(coord);
        setPickTarget("end");
      } else {
        setEndPin(coord);
        setPickTarget("start");
      }

      if (state.start && state.end) {
        refreshMapAndRoutes({ fitToRoutes: false });
        scheduleBestTimeFetch(0);
      }
    });

    initDraggableComparisonCard();
  }

  // -------------------------------------------------------------------------
  // Movable, Resizable, Collapsible & Resettable Route Comparison Card
  // -------------------------------------------------------------------------

  function clampCardToStage() {
    const stageRect = els.mapStage.getBoundingClientRect();
    const cardRect = els.card.getBoundingClientRect();
    if (stageRect.width <= 0 || stageRect.height <= 0) return;

    const maxLeft = Math.max(8, stageRect.width - cardRect.width - 8);
    const maxTop = Math.max(8, stageRect.height - cardRect.height - 8);

    if (els.card.style.left && els.card.style.top) {
      const curLeft = parseFloat(els.card.style.left);
      const curTop = parseFloat(els.card.style.top);
      els.card.style.left = `${Math.max(8, Math.min(curLeft, maxLeft))}px`;
      els.card.style.top = `${Math.max(8, Math.min(curTop, maxTop))}px`;
    }
  }

  function resetCardLayout() {
    els.card.classList.remove("collapsed");
    els.cardCollapseBtn.textContent = "−";
    els.cardCollapseBtn.setAttribute("aria-expanded", "true");
    els.card.style.left = "";
    els.card.style.top = "";
    els.card.style.bottom = "";
    els.card.style.width = "";
    els.card.style.height = "";
  }

  function initDraggableComparisonCard() {
    L.DomEvent.disableClickPropagation(els.card);
    L.DomEvent.disableScrollPropagation(els.card);

    // Dragging via Pointer Events on header grab handle
    let dragState = null;

    els.cardDragHandle.addEventListener("pointerdown", (e) => {
      // Do not start dragging when clicking collapse/reset buttons
      if (e.target.closest("button")) return;
      e.preventDefault();

      const stageRect = els.mapStage.getBoundingClientRect();
      const cardRect = els.card.getBoundingClientRect();
      const startLeft = cardRect.left - stageRect.left;
      const startTop = cardRect.top - stageRect.top;

      els.card.style.left = `${startLeft}px`;
      els.card.style.top = `${startTop}px`;
      els.card.style.bottom = "auto";
      els.card.classList.add("is-dragging");
      if (map) map.dragging.disable();

      dragState = {
        pointerId: e.pointerId,
        startX: e.clientX,
        startY: e.clientY,
        origLeft: startLeft,
        origTop: startTop,
      };
      els.cardDragHandle.setPointerCapture(e.pointerId);
    });

    els.cardDragHandle.addEventListener("pointermove", (e) => {
      if (!dragState || e.pointerId !== dragState.pointerId) return;
      const stageRect = els.mapStage.getBoundingClientRect();
      const cardRect = els.card.getBoundingClientRect();
      const maxLeft = Math.max(8, stageRect.width - cardRect.width - 8);
      const maxTop = Math.max(8, stageRect.height - cardRect.height - 8);

      const nextLeft = Math.max(8, Math.min(dragState.origLeft + (e.clientX - dragState.startX), maxLeft));
      const nextTop = Math.max(8, Math.min(dragState.origTop + (e.clientY - dragState.startY), maxTop));
      els.card.style.left = `${nextLeft}px`;
      els.card.style.top = `${nextTop}px`;
    });

    function endDrag(e) {
      if (!dragState || e.pointerId !== dragState.pointerId) return;
      dragState = null;
      els.card.classList.remove("is-dragging");
      if (map) map.dragging.enable();
    }
    els.cardDragHandle.addEventListener("pointerup", endDrag);
    els.cardDragHandle.addEventListener("pointercancel", endDrag);

    // Resizing via Pointer Events on bottom-right handle
    let resizeState = null;

    els.cardResizeHandle.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      e.stopPropagation();

      const stageRect = els.mapStage.getBoundingClientRect();
      const cardRect = els.card.getBoundingClientRect();
      const curLeft = cardRect.left - stageRect.left;
      const curTop = cardRect.top - stageRect.top;

      els.card.style.left = `${curLeft}px`;
      els.card.style.top = `${curTop}px`;
      els.card.style.bottom = "auto";
      els.card.classList.add("is-resizing");
      if (map) map.dragging.disable();

      resizeState = {
        pointerId: e.pointerId,
        startX: e.clientX,
        startY: e.clientY,
        origW: cardRect.width,
        origH: cardRect.height,
        curLeft,
        curTop,
      };
      els.cardResizeHandle.setPointerCapture(e.pointerId);
    });

    els.cardResizeHandle.addEventListener("pointermove", (e) => {
      if (!resizeState || e.pointerId !== resizeState.pointerId) return;
      const stageRect = els.mapStage.getBoundingClientRect();
      const maxAllowedW = Math.min(520, stageRect.width - resizeState.curLeft - 8);
      const maxAllowedH = Math.min(440, stageRect.height - resizeState.curTop - 8);

      const nextW = Math.max(280, Math.min(resizeState.origW + (e.clientX - resizeState.startX), maxAllowedW));
      const nextH = Math.max(175, Math.min(resizeState.origH + (e.clientY - resizeState.startY), maxAllowedH));
      els.card.style.width = `${nextW}px`;
      els.card.style.height = `${nextH}px`;
    });

    function endResize(e) {
      if (!resizeState || e.pointerId !== resizeState.pointerId) return;
      resizeState = null;
      els.card.classList.remove("is-resizing");
      if (map) map.dragging.enable();
    }
    els.cardResizeHandle.addEventListener("pointerup", endResize);
    els.cardResizeHandle.addEventListener("pointercancel", endResize);

    // Collapse / Expand
    els.cardCollapseBtn.addEventListener("click", () => {
      const collapsed = els.card.classList.toggle("collapsed");
      els.cardCollapseBtn.textContent = collapsed ? "+" : "−";
      els.cardCollapseBtn.setAttribute("aria-expanded", String(!collapsed));
      els.cardCollapseBtn.setAttribute("aria-label", collapsed ? "Expand panel" : "Collapse panel");
      if (collapsed) {
        els.card.style.height = "";
      }
      clampCardToStage();
    });

    // Reset position & size
    els.cardResetBtn.addEventListener("click", resetCardLayout);

    window.addEventListener("resize", clampCardToStage);
  }

  // -------------------------------------------------------------------------
  // Pins & Route Layers
  // -------------------------------------------------------------------------

  function setPickTarget(target) {
    state.pickTarget = target;
    els.pickStartBtn.classList.toggle("active", target === "start");
    els.pickEndBtn.classList.toggle("active", target === "end");
    const rad = state.meta ? Math.round(state.meta.study_area.routing_radius_m) : 800;
    els.clickHint.textContent =
      target === "start"
        ? `Click inside the dashed ${rad} m circle to place Start (A).`
        : `Click inside the dashed ${rad} m circle to place End (B).`;
  }

  function setStartPin(coord) {
    state.start = coord;
    els.startCoordLabel.textContent = `${coord.lat.toFixed(4)}, ${coord.lon.toFixed(4)}`;
    if (startMarker) {
      startMarker.setLatLng([coord.lat, coord.lon]);
    } else {
      startMarker = L.marker([coord.lat, coord.lon], {
        icon: makePinIcon("A", "pin-badge-start"),
        zIndexOffset: 700,
      }).addTo(map);
    }
  }

  function setEndPin(coord) {
    state.end = coord;
    els.endCoordLabel.textContent = `${coord.lat.toFixed(4)}, ${coord.lon.toFixed(4)}`;
    if (endMarker) {
      endMarker.setLatLng([coord.lat, coord.lon]);
    } else {
      endMarker = L.marker([coord.lat, coord.lon], {
        icon: makePinIcon("B", "pin-badge-end"),
        zIndexOffset: 700,
      }).addTo(map);
    }
  }

  function clearRoutes() {
    if (fastestLayer) {
      map.removeLayer(fastestLayer);
      fastestLayer = null;
    }
    if (sunstepLayer) {
      map.removeLayer(sunstepLayer);
      sunstepLayer = null;
    }
    els.routeStatus.textContent = "Set both Start and End pins to compare routes";
    els.gainPill.textContent = "—";
    els.gainPill.classList.add("neutral");
    els.fastDist.textContent = "—";
    els.fastTime.textContent = "—";
    els.fastSunPct.textContent = "—";
    els.fastSunM.textContent = "—";
    els.sunDist.textContent = "—";
    els.sunTime.textContent = "—";
    els.sunSunPct.textContent = "—";
    els.sunDetour.textContent = "—";
  }

  function resetPins() {
    stopAnimation();
    clearError();
    state.start = null;
    state.end = null;
    state.activePresetId = null;
    state.bestTimeData = null;
    highlightActivePreset();
    if (startMarker) {
      map.removeLayer(startMarker);
      startMarker = null;
    }
    if (endMarker) {
      map.removeLayer(endMarker);
      endMarker = null;
    }
    els.startCoordLabel.textContent = "Not set";
    els.endCoordLabel.textContent = "Not set";
    setPickTarget("start");
    clearRoutes();
    renderBestTimeEmpty();
  }

  function updateSolarReadout(hour) {
    els.hourLabel.textContent = `${String(hour).padStart(2, "0")}:00 IST`;
    if (!state.meta) return;
    const sp = state.meta.solar_positions[String(hour).padStart(2, "0")];
    if (!sp) return;
    const shadowDir = sp.azimuth_deg < 180 ? "West" : "East";
    els.solarReadout.textContent =
      `Sun azimuth ${sp.azimuth_deg.toFixed(1)}° · elevation ${sp.apparent_elevation_deg.toFixed(1)}° → shadows cast ${shadowDir}`;
  }

  async function fetchShadows(city, hour, signal) {
    const cacheKey = `${city}:${hour}`;
    if (state.shadowCache.has(cacheKey)) {
      return state.shadowCache.get(cacheKey);
    }
    const resp = await fetch(
      `/api/shadows?hour=${encodeURIComponent(hour)}&city=${encodeURIComponent(city)}`,
      { signal }
    );
    const data = await resp.json();
    if (!resp.ok) {
      throw new Error(data.detail || `Failed to load shadows (HTTP ${resp.status}).`);
    }
    state.shadowCache.set(cacheKey, data);
    return data;
  }

  async function fetchRoute(city, start, end, hour, detourPct, signal) {
    const resp = await fetch("/api/route", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        city,
        start: { lat: start.lat, lon: start.lon },
        end: { lat: end.lat, lon: end.lon },
        hour,
        detour_pct: detourPct,
      }),
      signal,
    });
    const data = await resp.json();
    if (!resp.ok) {
      throw new Error(data.detail || `Routing failed (HTTP ${resp.status}).`);
    }
    return data;
  }

  function enforceMapLayerOrder() {
    // Visual stack (bottom -> top): Shadows < Heat-traps < Sunstep < Fastest
    if (heatTrapLayer) heatTrapLayer.bringToBack();
    if (shadowLayer) shadowLayer.bringToBack();
    if (sunstepLayer) sunstepLayer.bringToFront();
    if (fastestLayer) fastestLayer.bringToFront();
  }

  function renderShadows(shadowData) {
    if (shadowLayer) {
      map.removeLayer(shadowLayer);
      shadowLayer = null;
    }
    if (!shadowData || !shadowData.geojson) return;
    shadowLayer = L.geoJSON(shadowData.geojson, {
      style: {
        color: "#334155",
        weight: 0.5,
        fillColor: "#1e293b",
        fillOpacity: 0.38,
      },
      interactive: false,
    }).addTo(map);
    enforceMapLayerOrder();
  }

  /**
   * Render BOTH routes cleanly:
   * 1. Draw Sunstep FIRST (emerald solid, weight 6, opacity 0.85)
   * 2. Draw Fastest SECOND on top (red crisp dashed, weight 3, opacity 1.0)
   * So overlapping or identical routes ALWAYS display both lines clearly.
   */
  function renderRoutes(routeData, fitToRoutes) {
    if (sunstepLayer) map.removeLayer(sunstepLayer);
    if (fastestLayer) map.removeLayer(fastestLayer);

    sunstepLayer = L.geoJSON(routeData.sunstep.geojson, {
      style: {
        color: "#059669",
        weight: 6,
        opacity: 0.85,
        lineCap: "round",
        lineJoin: "round",
      },
    }).addTo(map);

    fastestLayer = L.geoJSON(routeData.fastest.geojson, {
      style: {
        color: "#dc2626",
        weight: 3,
        opacity: 1.0,
        dashArray: "8, 6",
        lineCap: "butt",
      },
    }).addTo(map);
    enforceMapLayerOrder();

    const fm = routeData.fastest.metrics;
    const sm = routeData.sunstep.metrics;

    els.fastDist.textContent = `${fm.distance_m.toFixed(0)} m`;
    els.fastTime.textContent = `${fm.walk_time_min.toFixed(1)} min`;
    els.fastSunPct.textContent = `${fm.sun_exposure_pct.toFixed(1)}%`;
    els.fastSunM.textContent = `${fm.sun_exposed_m.toFixed(0)} m`;

    els.sunDist.textContent = `${sm.distance_m.toFixed(0)} m`;
    els.sunTime.textContent = `${sm.walk_time_min.toFixed(1)} min`;
    els.sunSunPct.textContent = `${sm.sun_exposure_pct.toFixed(1)}%`;
    els.sunDetour.textContent = `+${sm.detour_pct.toFixed(1)}% (+${sm.extra_time_min.toFixed(2)} min)`;

    if (routeData.alternative_found && sm.shade_gained_pct > 0) {
      els.gainPill.textContent = `+${sm.shade_gained_pct.toFixed(1)} pp shade`;
      els.gainPill.classList.remove("neutral");
      els.routeStatus.textContent =
        `${String(routeData.hour).padStart(2, "0")}:00 IST · Shadier alternative within ${routeData.detour_pct.toFixed(0)}% budget`;
    } else {
      els.gainPill.textContent = "Same route";
      els.gainPill.classList.add("neutral");
      els.routeStatus.textContent =
        "Fastest route is already the shadiest option within your detour budget.";
    }

    if (fitToRoutes) {
      const cardRect = els.card.getBoundingClientRect();
      const bottomPad = els.card.classList.contains("collapsed")
        ? 90
        : Math.min(280, Math.round(cardRect.height) + 48);
      const group = L.featureGroup([sunstepLayer, fastestLayer]);
      map.fitBounds(group.getBounds(), {
        paddingTopLeft: [45, 55],
        paddingBottomRight: [45, bottomPad],
        maxZoom: 17,
      });
    }
  }

  async function refreshMapAndRoutes({ fitToRoutes = false } = {}) {
    if (state.activeController) {
      state.activeController.abort();
    }
    const controller = new AbortController();
    state.activeController = controller;
    const seq = ++state.updateSeq;

    const city = state.city;
    const hour = state.hour;
    const detourPct = state.detourPct;
    const start = state.start ? { ...state.start } : null;
    const end = state.end ? { ...state.end } : null;

    updateSolarReadout(hour);
    highlightBestTimeActiveHour();

    try {
      const shadowPromise = fetchShadows(city, hour, controller.signal);
      const routePromise =
        start && end
          ? fetchRoute(city, start, end, hour, detourPct, controller.signal)
          : Promise.resolve(null);

      const [shadowData, routeData] = await Promise.all([shadowPromise, routePromise]);

      if (seq !== state.updateSeq) return false;

      clearError();
      renderShadows(shadowData);
      if (routeData) {
        renderRoutes(routeData, fitToRoutes);
      }
      return true;
    } catch (err) {
      if (err && err.name === "AbortError") return false;
      if (seq !== state.updateSeq) return false;
      clearRoutes();
      showError(err instanceof Error ? err.message : "Unexpected error updating map.");
      return false;
    }
  }

  // -------------------------------------------------------------------------
  // Standout Feature: Best Time to Walk Chart
  // -------------------------------------------------------------------------

  function renderBestTimeEmpty(message = "Set Start & End pins to compare all 10 hours.") {
    els.bestTimeBadge.textContent = "—";
    els.bestTimeSubtitle.textContent = message;
    els.bestTimeChart.replaceChildren();
    for (let h = 8; h <= 17; h++) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "bt-bar-btn";
      btn.disabled = true;

      const val = document.createElement("span");
      val.className = "bt-bar-val";
      val.textContent = "—";

      const track = document.createElement("span");
      track.className = "bt-bar-track";
      const fill = document.createElement("span");
      fill.className = "bt-bar-fill";
      fill.style.height = "0%";
      track.appendChild(fill);

      const lbl = document.createElement("span");
      lbl.className = "bt-bar-lbl";
      lbl.textContent = String(h).padStart(2, "0");

      btn.appendChild(val);
      btn.appendChild(track);
      btn.appendChild(lbl);
      els.bestTimeChart.appendChild(btn);
    }
  }

  function highlightBestTimeActiveHour() {
    const btns = els.bestTimeChart.querySelectorAll(".bt-bar-btn");
    btns.forEach((btn) => {
      btn.classList.toggle("is-active", Number(btn.dataset.hour) === state.hour);
    });
  }

  function renderBestTimeChart(data) {
    state.bestTimeData = data;
    const bestEntry = data.hourly.find((e) => e.hour === data.best_hour);
    els.bestTimeBadge.textContent = bestEntry
      ? `Best: ${String(data.best_hour).padStart(2, "0")}:00 (${bestEntry.sunstep_sun_exposure_pct.toFixed(0)}% sun)`
      : `Best: ${String(data.best_hour).padStart(2, "0")}:00`;
    els.bestTimeSubtitle.textContent =
      "Sunstep sun exposure by departure hour (click any bar to view).";

    els.bestTimeChart.replaceChildren();
    data.hourly.forEach((entry) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "bt-bar-btn";
      btn.dataset.hour = String(entry.hour);
      if (entry.hour === data.best_hour) btn.classList.add("is-best");
      if (entry.hour === state.hour) btn.classList.add("is-active");
      btn.title = `${String(entry.hour).padStart(2, "0")}:00 IST — Sunstep ${entry.sunstep_sun_exposure_pct.toFixed(1)}% sun (Fastest ${entry.fastest_sun_exposure_pct.toFixed(1)}%)`;

      const val = document.createElement("span");
      val.className = "bt-bar-val";
      val.textContent = `${Math.round(entry.sunstep_sun_exposure_pct)}%`;

      const track = document.createElement("span");
      track.className = "bt-bar-track";
      const fill = document.createElement("span");
      fill.className = "bt-bar-fill";
      const clampedPct = Math.max(4, Math.min(100, entry.sunstep_sun_exposure_pct));
      fill.style.height = `${clampedPct}%`;
      track.appendChild(fill);

      const lbl = document.createElement("span");
      lbl.className = "bt-bar-lbl";
      lbl.textContent = String(entry.hour).padStart(2, "0");

      btn.appendChild(val);
      btn.appendChild(track);
      btn.appendChild(lbl);

      btn.addEventListener("click", () => {
        stopAnimation();
        state.hour = entry.hour;
        els.hourSlider.value = String(entry.hour);
        refreshMapAndRoutes({ fitToRoutes: false });
      });

      els.bestTimeChart.appendChild(btn);
    });
  }

  async function fetchBestTimeNow() {
    if (!state.start || !state.end) {
      renderBestTimeEmpty();
      return;
    }

    if (state.bestTimeController) {
      state.bestTimeController.abort();
    }
    const controller = new AbortController();
    state.bestTimeController = controller;
    const seq = ++state.bestTimeSeq;

    try {
      const resp = await fetch("/api/best-time", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          city: state.city,
          start: { lat: state.start.lat, lon: state.start.lon },
          end: { lat: state.end.lat, lon: state.end.lon },
          detour_pct: state.detourPct,
        }),
        signal: controller.signal,
      });
      const data = await resp.json();
      if (seq !== state.bestTimeSeq) return;
      if (!resp.ok) {
        renderBestTimeEmpty("Best-time chart unavailable for current pins.");
        return;
      }
      renderBestTimeChart(data);
    } catch (err) {
      if (err && err.name === "AbortError") return;
      if (seq !== state.bestTimeSeq) return;
      renderBestTimeEmpty("Could not load best-time comparison.");
    }
  }

  function scheduleBestTimeFetch(delayMs = 200) {
    if (state.bestTimeDebounceId !== null) {
      window.clearTimeout(state.bestTimeDebounceId);
      state.bestTimeDebounceId = null;
    }
    if (delayMs <= 0) {
      fetchBestTimeNow();
    } else {
      state.bestTimeDebounceId = window.setTimeout(() => {
        state.bestTimeDebounceId = null;
        fetchBestTimeNow();
      }, delayMs);
    }
  }

  // -------------------------------------------------------------------------
  // Standout Feature: Urban Planner Peak Heat-Trap Overlay
  // -------------------------------------------------------------------------

  function normalizeExposurePct(raw) {
    const val = Number(raw);
    if (!Number.isFinite(val)) return -1;
    // Support both percentage (0..100) and fraction (0..1) defensively.
    return val >= 0 && val <= 1 ? val * 100.0 : val;
  }

  function updateHeatTrapLegendLabel() {
    const swatch = els.legendHeatTrap.querySelector(".line-swatch");
    if (!swatch) return;
    els.legendHeatTrap.replaceChildren(swatch, document.createTextNode(" Peak heat-traps (11–16h)"));
  }

  function renderHeatTrapOverlay(data) {
    if (heatTrapLayer) {
      map.removeLayer(heatTrapLayer);
      heatTrapLayer = null;
    }
    heatTrapLayer = L.geoJSON(data.geojson, {
      filter: (feature) => {
        const pct = normalizeExposurePct(feature?.properties?.peak_sun_exposure_pct);
        return pct >= 95.0;
      },
      style: (feature) => {
        const pct = normalizeExposurePct(feature?.properties?.peak_sun_exposure_pct);
        if (pct >= 99.5) {
          // Tier 1: Zero-Shade Corridors (>= 99.5%)
          return {
            color: "#ea580c",
            weight: 2.8,
            opacity: 0.62,
            lineCap: "round",
          };
        }
        // Tier 2: High-Exposure Corridors (95% <= pct < 99.5%)
        return {
          color: "#f59e0b",
          weight: 2.0,
          opacity: 0.28,
          lineCap: "round",
        };
      },
      interactive: false,
    }).addTo(map);

    enforceMapLayerOrder();

    updateHeatTrapLegendLabel();
    els.legendHeatTrap.classList.remove("hidden");
    els.heatTrapSummary.textContent =
      `${data.flagged_segments.toLocaleString()} of ${data.total_edges.toLocaleString()} street segments ` +
      `have ≥95% sun exposure across 11:00–16:00 (mean ${data.mean_peak_exposure_pct.toFixed(1)}%).`;
    els.heatTrapSummary.classList.remove("hidden");
  }

  function removeHeatTrapOverlay() {
    if (heatTrapLayer) {
      map.removeLayer(heatTrapLayer);
      heatTrapLayer = null;
    }
    els.legendHeatTrap.classList.add("hidden");
    els.heatTrapSummary.classList.add("hidden");
  }

  async function toggleHeatTraps(enabled) {
    if (!enabled) {
      removeHeatTrapOverlay();
      return;
    }
    const city = state.city;
    if (state.heatTrapsCache.has(city)) {
      renderHeatTrapOverlay(state.heatTrapsCache.get(city));
      return;
    }
    try {
      const resp = await fetch(`/api/heat-traps?city=${encodeURIComponent(city)}`);
      const data = await resp.json();
      if (!resp.ok) {
        throw new Error(data.detail || `Failed to load heat-traps (HTTP ${resp.status}).`);
      }
      state.heatTrapsCache.set(city, data);
      if (els.heatTrapToggle.checked && state.city === city) {
        renderHeatTrapOverlay(data);
      }
    } catch (err) {
      els.heatTrapToggle.checked = false;
      removeHeatTrapOverlay();
      showError(err instanceof Error ? err.message : "Could not load peak heat-trap corridors.");
    }
  }

  // -------------------------------------------------------------------------
  // Presets, Animation & Event Wiring
  // -------------------------------------------------------------------------

  function highlightActivePreset() {
    const buttons = els.presetList.querySelectorAll(".preset-btn");
    buttons.forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.presetId === state.activePresetId);
    });
  }

  function selectPreset(preset) {
    stopAnimation();
    clearError();
    state.activePresetId = preset.id;
    highlightActivePreset();

    state.hour = preset.recommended_hour;
    els.hourSlider.value = String(state.hour);
    setStartPin({ lat: preset.start[0], lon: preset.start[1] });
    setEndPin({ lat: preset.end[0], lon: preset.end[1] });
    setPickTarget("start");
    refreshMapAndRoutes({ fitToRoutes: true });
    scheduleBestTimeFetch(0);
  }

  function renderPresets(presets) {
    els.presetList.replaceChildren();
    presets.forEach((preset) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "preset-btn";
      btn.dataset.presetId = preset.id;

      const title = document.createElement("span");
      title.className = "preset-title";
      title.textContent = preset.name;

      const desc = document.createElement("span");
      desc.className = "preset-desc";
      desc.textContent = preset.description;

      btn.appendChild(title);
      btn.appendChild(desc);
      btn.addEventListener("click", () => selectPreset(preset));
      els.presetList.appendChild(btn);
    });
  }

  function stopAnimation() {
    state.isPlaying = false;
    if (state.playTimerId !== null) {
      window.clearTimeout(state.playTimerId);
      state.playTimerId = null;
    }
    els.playBtn.textContent = "▶ Play Day Animation (08:00–17:00)";
    els.playBtn.classList.remove("playing");
  }

  async function runAnimationStep(hour) {
    if (!state.isPlaying) return;
    state.hour = hour;
    els.hourSlider.value = String(hour);

    const ok = await refreshMapAndRoutes({ fitToRoutes: false });
    if (!state.isPlaying || !ok) return;

    const nextHour = hour >= 17 ? 8 : hour + 1;
    state.playTimerId = window.setTimeout(() => {
      runAnimationStep(nextHour);
    }, 900);
  }

  function toggleAnimation() {
    if (state.isPlaying) {
      stopAnimation();
      return;
    }
    state.isPlaying = true;
    els.playBtn.textContent = "■ Stop Day Animation";
    els.playBtn.classList.add("playing");
    runAnimationStep(8);
  }

  function wireControls() {
    els.pickStartBtn.addEventListener("click", () => setPickTarget("start"));
    els.pickEndBtn.addEventListener("click", () => setPickTarget("end"));
    els.resetPinsBtn.addEventListener("click", resetPins);
    els.errorCloseBtn.addEventListener("click", clearError);
    els.infoCloseBtn.addEventListener("click", clearInfo);
    els.playBtn.addEventListener("click", toggleAnimation);

    els.destSelect.addEventListener("change", () => {
      switchCity(els.destSelect.value);
    });

    els.hourSlider.addEventListener("input", () => {
      stopAnimation();
      state.hour = Number(els.hourSlider.value);
      refreshMapAndRoutes({ fitToRoutes: false });
    });

    els.detourSlider.addEventListener("input", () => {
      stopAnimation();
      state.detourPct = Number(els.detourSlider.value);
      els.detourLabel.textContent = `${state.detourPct}%`;
      if (state.start && state.end) {
        refreshMapAndRoutes({ fitToRoutes: false });
        scheduleBestTimeFetch(220);
      }
    });

    els.heatTrapToggle.addEventListener("change", () => {
      toggleHeatTraps(els.heatTrapToggle.checked);
    });
  }

  function applyCityMetadata(meta) {
    state.meta = meta;
    const area = meta.study_area;
    const rad = Math.round(area.routing_radius_m);

    els.brandSubtitle.textContent = `Heat-Aware Pedestrian Navigation · ${area.name}`;
    els.studyPill.textContent = `${meta.calculation_date} · ${rad} m study zone · IST`;
    els.legendBoundaryLabel.textContent = `${rad} m study zone`;
    els.presetsHeading.textContent = `Demo Routes (${area.name.split(",")[0]})`;

    const pcts = meta.building_heights_routing_area.percentages;
    els.heightBadge.textContent =
      `Building heights (${rad} m): ${pcts.osm_height.toFixed(1)}% OSM height · ` +
      `${pcts.osm_levels.toFixed(1)}% levels · ${pcts.default_fallback.toFixed(1)}% 9 m default`;

    if (!map) {
      initMap(area.center_lat, area.center_lon, area.routing_radius_m);
    } else {
      if (boundaryCircle) {
        boundaryCircle.setLatLng([area.center_lat, area.center_lon]);
        boundaryCircle.setRadius(area.routing_radius_m);
      }
      map.setView([area.center_lat, area.center_lon], 16, { animate: true });
    }

    renderPresets(meta.presets || []);
    setPickTarget("start");

    if (els.heatTrapToggle.checked) {
      removeHeatTrapOverlay();
      toggleHeatTraps(true);
    } else {
      removeHeatTrapOverlay();
    }

    if (meta.presets && meta.presets.length > 0) {
      selectPreset(meta.presets[0]);
    } else {
      resetPins();
      refreshMapAndRoutes({ fitToRoutes: false });
    }
  }

  async function switchCity(cityId) {
    stopAnimation();
    clearError();
    clearInfo();

    if (state.cityController) state.cityController.abort();
    if (state.activeController) state.activeController.abort();
    if (state.bestTimeController) state.bestTimeController.abort();

    const controller = new AbortController();
    state.cityController = controller;
    const seq = ++state.citySeq;

    try {
      const resp = await fetch(`/api/meta?city=${encodeURIComponent(cityId)}`, {
        signal: controller.signal,
      });
      const meta = await resp.json();
      if (seq !== state.citySeq) return;
      if (!resp.ok) {
        throw new Error(meta.detail || `Failed to load city '${cityId}' (HTTP ${resp.status}).`);
      }
      state.city = cityId;
      applyCityMetadata(meta);
    } catch (err) {
      if (err && err.name === "AbortError") return;
      if (seq !== state.citySeq) return;
      showError(err instanceof Error ? err.message : "Failed to switch destination.");
    }
  }

  async function bootstrap() {
    wireControls();
    renderBestTimeEmpty();
    await switchCity(els.destSelect.value || "delhi");
  }

  bootstrap();
})();
