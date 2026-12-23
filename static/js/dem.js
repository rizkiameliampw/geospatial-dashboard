(() => {
  "use strict";
  const SC = window.SC;
  const { state, $, escapeHtml } = SC;

  // ── LIDAR DEM TERRAIN & HILLSHADE (NAS /data/orthophoto/dem) ──────────────
  async function loadDemCatalog() {
    const sel = $("demAreaSelect");
    const note = $("demStatusNote");
    try {
      const res = await fetch("/api/dem/layers");
      if (!res.ok) throw new Error("Gagal memuat katalog DEM");
      const catalog = await res.json();
      state.demCatalog = catalog;

      if (sel) {
        sel.replaceChildren();
        const allOpt = document.createElement("option");
        allOpt.value = "all";
        allOpt.textContent = catalog.count
          ? `Semua Area — Mosaic (${catalog.count} file)`
          : "Belum ada file DEM";
        sel.appendChild(allOpt);
        (catalog.layers || []).forEach((l) => {
          const opt = document.createElement("option");
          opt.value = l.id;
          opt.textContent = `${l.label} (${l.size_mb} MB)`;
          sel.appendChild(opt);
        });
      }

      if (note) {
        if (!catalog.count) {
          note.innerHTML =
            `Belum ada file DEM di NAS. Taruh file GeoTIFF berformat ` +
            `<strong>yymmdd_dem_area.tiff</strong> (mis. <code>261218_dem_hanoman.tiff</code>) di subfolder <code>dem/</code>.`;
        } else {
          const areaNames = [...new Set((catalog.layers || []).map((l) => l.area))].join(", ");
          note.innerHTML =
            `Tersedia <strong>${catalog.count}</strong> DEM LiDAR (<strong>${escapeHtml(areaNames)}</strong>). ` +
            `Aktifkan <strong>Hillshade</strong> atau <strong>Mode 3D</strong> untuk overlay terrain.`;
        }
      }
    } catch (_) {
      if (note) note.textContent = "Gagal memeriksa katalog DEM LiDAR.";
    }
  }

  function removeDemFromMap() {
    if (!state.mapReady || !state.map) return;
    try {
      state.map.setTerrain(null);
    } catch (_) {
      // ignore
    }
    if (state.map.getLayer("lidar-hillshade-layer")) {
      state.map.removeLayer("lidar-hillshade-layer");
    }
    if (state.map.getSource("lidar-dem")) {
      state.map.removeSource("lidar-dem");
    }
  }

  function syncDemOnMap(adjustPitch = false) {
    if (!state.mapReady || !state.map) return;
    const hasDem = (state.demCatalog.count || 0) > 0;
    const needSource = hasDem && (state.demHillshadeOn || state.dem3dOn);

    if (!needSource) {
      removeDemFromMap();
      if (adjustPitch && !state.dem3dOn && state.map.getPitch() > 0) {
        state.map.easeTo({ pitch: 0, duration: 500 });
      }
      return;
    }

    const layerId = state.activeDemLayerId || "all";
    const sig = state.demCatalog.mosaic_sig || "v1";
    const tileUrl = `/api/dem/${encodeURIComponent(layerId)}/tiles/{z}/{x}/{y}.png?v=${encodeURIComponent(sig)}`;

    const existingSrc = state.map.getSource("lidar-dem");
    const needsRebuild = !existingSrc || existingSrc._demTileUrl !== tileUrl;

    if (needsRebuild) {
      removeDemFromMap();
      const sourceSpec = {
        type: "raster-dem",
        tiles: [tileUrl],
        tileSize: 256,
        encoding: "terrarium",
        minzoom: 8,
        maxzoom: 19,
      };
      const layerMeta =
        layerId === "all"
          ? null
          : (state.demCatalog.layers || []).find((l) => l.id === layerId);
      const bounds = layerMeta?.bounds_wgs84 || state.demCatalog.bbox_wgs84;
      if (bounds && bounds.length === 4) {
        sourceSpec.bounds = bounds;
      }
      state.map.addSource("lidar-dem", sourceSpec);
      const added = state.map.getSource("lidar-dem");
      if (added) added._demTileUrl = tileUrl;
    }

    // Hillshade layer draped cleanly over Basemap & Orthophoto, below SC/Geotech markers
    const shadeIntensity = Number($("demShadeSlider")?.value || 55) / 100.0;
    if (state.demHillshadeOn) {
      if (!state.map.getLayer("lidar-hillshade-layer")) {
        state.map.addLayer(
          {
            id: "lidar-hillshade-layer",
            type: "hillshade",
            source: "lidar-dem",
            paint: {
              "hillshade-exaggeration": shadeIntensity,
              "hillshade-shadow-color": "#0f172a",
              "hillshade-highlight-color": "#ffffff",
              "hillshade-accent-color": "#334155",
              "hillshade-illumination-direction": 315,
            },
          },
          "survey-circles"
        );
      } else {
        state.map.setPaintProperty("lidar-hillshade-layer", "hillshade-exaggeration", shadeIntensity);
      }
    } else if (state.map.getLayer("lidar-hillshade-layer")) {
      state.map.removeLayer("lidar-hillshade-layer");
    }

    // 3D Terrain
    const exag = Number($("demExagSlider")?.value || 1.5);
    if (state.dem3dOn) {
      state.map.setTerrain({ source: "lidar-dem", exaggeration: exag });
      if (adjustPitch && state.map.getPitch() < 35) {
        state.map.easeTo({ pitch: 52, duration: 650 });
      }
    } else {
      state.map.setTerrain(null);
      if (adjustPitch && state.map.getPitch() > 0) {
        state.map.easeTo({ pitch: 0, duration: 500 });
      }
    }
  }

  function focusDemBounds() {
    if (!state.map) return;
    const layerId = state.activeDemLayerId || "all";
    const layerMeta =
      layerId === "all"
        ? null
        : (state.demCatalog.layers || []).find((l) => l.id === layerId);
    const bounds = layerMeta?.bounds_wgs84 || state.demCatalog.bbox_wgs84;
    if (bounds && bounds.length === 4) {
      const [w, s, e, n] = bounds;
      state.map.fitBounds([[w, s], [e, n]], { padding: 50, maxZoom: 18 });
    }
  }

  function setupDemControls() {
    // LiDAR DEM Terrain & Hillshade Controls
    $("toggleDemHillshade")?.addEventListener("change", (e) => {
      state.demHillshadeOn = e.target.checked;
      if (state.demHillshadeOn && !(state.demCatalog.count > 0)) {
        e.target.checked = false;
        state.demHillshadeOn = false;
        return;
      }
      syncDemOnMap(false);
    });
    $("toggleDem3d")?.addEventListener("change", (e) => {
      state.dem3dOn = e.target.checked;
      if (state.dem3dOn && !(state.demCatalog.count > 0)) {
        e.target.checked = false;
        state.dem3dOn = false;
        return;
      }
      syncDemOnMap(true);
    });
    $("demAreaSelect")?.addEventListener("change", (e) => {
      state.activeDemLayerId = e.target.value || "all";
      if (state.demHillshadeOn || state.dem3dOn) {
        syncDemOnMap(false);
      }
    });
    $("btnDemFocus")?.addEventListener("click", () => {
      focusDemBounds();
    });
    $("demShadeSlider")?.addEventListener("input", (e) => {
      const val = Number(e.target.value);
      if ($("demShadeVal")) $("demShadeVal").textContent = `${val}%`;
      if (state.mapReady && state.map.getLayer("lidar-hillshade-layer")) {
        state.map.setPaintProperty("lidar-hillshade-layer", "hillshade-exaggeration", val / 100.0);
      }
    });
    $("demExagSlider")?.addEventListener("input", (e) => {
      const val = Number(e.target.value);
      if ($("demExagVal")) $("demExagVal").textContent = `${val.toFixed(1)}x`;
      if (state.mapReady && state.dem3dOn) {
        state.map.setTerrain({ source: "lidar-dem", exaggeration: val });
      }
    });

    // DEM Inspect & Cross-Section Tools (shared across Sample Check & Patok Geotech)
    $("btnDemInspect")?.addEventListener("click", () => {
      setDemToolMode(state.demToolMode === "inspect" ? null : "inspect");
    });
    $("btnDemSection")?.addEventListener("click", () => {
      setDemToolMode(state.demToolMode === "section" ? null : "section");
    });
    $("btnDemSectionScale")?.addEventListener("click", () => {
      state.demSectionTrueScale = !state.demSectionTrueScale;
      const btn = $("btnDemSectionScale");
      if (btn) btn.textContent = state.demSectionTrueScale ? "Skala: 1:1" : "Skala: Auto";
      if (state.demSectionResult) {
        renderDemSectionProfile(state.demSectionResult);
      }
    });
    $("btnDemSectionClear")?.addEventListener("click", () => {
      clearDemSection();
    });
    $("btnDemSectionClose")?.addEventListener("click", () => {
      clearDemSection();
      setDemToolMode(null);
      $("demSectionPanel")?.classList.add("hidden");
    });
    $("btnDemSectionCsv")?.addEventListener("click", () => {
      exportDemSectionCsv();
    });
    setupDemSectionDrag();
  }

  // ── DEM INSPECT & CROSS-SECTION TOOLS ─────────────────────────────────────
  async function queryDemPoint(lon, lat) {
    const layerId = state.activeDemLayerId || "all";
    const qs = new URLSearchParams({
      lon: String(lon),
      lat: String(lat),
      layer_id: layerId,
    });
    const res = await fetch(`/api/dem/point?${qs.toString()}`);
    if (!res.ok) {
      throw new Error("Gagal membaca elevasi DEM LiDAR.");
    }
    return res.json();
  }

  function setDemToolMode(mode) {
    state.demToolMode = mode === "inspect" || mode === "section" ? mode : null;
    const btnInspect = $("btnDemInspect");
    const btnSection = $("btnDemSection");
    const hint = $("demToolHint");

    btnInspect?.classList.toggle("is-active", state.demToolMode === "inspect");
    btnSection?.classList.toggle("is-active", state.demToolMode === "section");

    if (state.map) {
      state.map.getCanvas().style.cursor = state.demToolMode ? "crosshair" : "";
    }

    if (hint) {
      if (state.demToolMode === "inspect") {
        hint.textContent = "Mode Inspect aktif — klik di mana saja pada area DEM LiDAR (tekan Esc untuk keluar).";
        hint.classList.remove("hidden");
      } else if (state.demToolMode === "section") {
        hint.textContent = "Mode Cross-Section aktif — klik titik A lalu B (bisa multi-titik) di peta (Esc untuk selesai).";
        hint.classList.remove("hidden");
      } else {
        hint.textContent = "";
        hint.classList.add("hidden");
      }
    }

    if (state.demToolMode === "section") {
      $("demSectionPanel")?.classList.remove("hidden");
    }
    if (state.demToolMode !== "inspect") {
      setDemInspectMarker(null, null);
    }
  }

  let demInspectDomMarker = null;

  function setDemInspectMarker(lon, lat) {
    if (!state.map) return;
    if (lon === null || lat === null || lon === undefined || lat === undefined) {
      if (demInspectDomMarker) {
        demInspectDomMarker.remove();
        demInspectDomMarker = null;
      }
      return;
    }
    if (!demInspectDomMarker) {
      const el = document.createElement("div");
      el.className = "dem-inspect-marker";
      demInspectDomMarker = new maplibregl.Marker({ element: el, anchor: "center" })
        .setLngLat([lon, lat])
        .addTo(state.map);
    } else {
      demInspectDomMarker.setLngLat([lon, lat]);
    }
  }

  function formatCompassFromDeg(deg) {
    if (deg === null || deg === undefined || Number.isNaN(Number(deg))) return "";
    const dirs = ["U", "TL", "T", "TG", "S", "BD", "B", "BL"];
    const idx = Math.floor(((Number(deg) + 22.5) % 360) / 45);
    return dirs[idx] || "";
  }

  async function handleDemInspectClick(e) {
    const { lng, lat } = e.lngLat;
    if (state.popup) {
      const oldPopup = state.popup;
      state.popup = null;
      oldPopup.remove();
    }
    setDemInspectMarker(lng, lat);
    const popup = new maplibregl.Popup({ closeButton: true, maxWidth: "290px", offset: 10 })
      .setLngLat([lng, lat])
      .setHTML(`<div class="dem-inspect-popup"><div class="dem-inspect-title">Inspect DEM LiDAR</div><div class="text-muted">Membaca elevasi GeoTIFF...</div></div>`)
      .addTo(state.map);
    popup.on("close", () => {
      if (state.popup === popup) {
        setDemInspectMarker(null, null);
      }
    });
    state.popup = popup;

    try {
      const data = await queryDemPoint(lng, lat);
      const zText = data.found && data.z_m !== null ? `${Number(data.z_m).toFixed(3)} mdpl` : "Di luar cakupan DEM";
      const slopeText =
        data.slope_deg !== null && data.slope_deg !== undefined
          ? `${Number(data.slope_deg).toFixed(1)}° (${Number(data.slope_pct || 0).toFixed(1)}%)`
          : "-";
      const aspectText =
        data.aspect_deg !== null && data.aspect_deg !== undefined
          ? `${Number(data.aspect_deg).toFixed(0)}° (${formatCompassFromDeg(data.aspect_deg)})`
          : "-";
      const copyVal = data.found
        ? `X=${Number(data.x_utm).toFixed(3)}, Y=${Number(data.y_utm).toFixed(3)}, Z_DEM=${Number(data.z_m).toFixed(3)} m`
        : `X=${Number(data.x_utm).toFixed(3)}, Y=${Number(data.y_utm).toFixed(3)}`;

      const html = `
        <div class="dem-inspect-popup">
          <div class="dem-inspect-title">Inspect DEM LiDAR</div>
          <table class="popup-table">
            <tr><td>X (Easting)</td><td><strong>${Number(data.x_utm).toFixed(3)} m</strong></td></tr>
            <tr><td>Y (Northing)</td><td><strong>${Number(data.y_utm).toFixed(3)} m</strong></td></tr>
            <tr><td>Elevasi Z DEM</td><td><strong style="color:${data.found ? "#0284c7" : "#ef4444"};">${escapeHtml(zText)}</strong></td></tr>
            <tr><td>Slope Lokal</td><td>${escapeHtml(slopeText)}</td></tr>
            <tr><td>Arah Lereng</td><td>${escapeHtml(aspectText)}</td></tr>
            <tr><td>Sumber DEM</td><td>${escapeHtml(data.source_label || "-")}</td></tr>
          </table>
          <div class="dem-inspect-actions">
            <button type="button" class="btn btn-outline btn-xs w-full" id="btnCopyDemInspect">Copy X, Y, Z</button>
          </div>
        </div>
      `;
      if (state.popup) {
        state.popup.setHTML(html);
        const btn = document.getElementById("btnCopyDemInspect");
        btn?.addEventListener("click", () => {
          navigator.clipboard?.writeText(copyVal).catch(() => {});
          btn.textContent = "Tersalin!";
          setTimeout(() => {
            btn.textContent = "Copy X, Y, Z";
          }, 1200);
        });
      }
    } catch (err) {
      if (state.popup) {
        state.popup.setHTML(`<div class="dem-inspect-popup"><div class="dem-inspect-title">Inspect DEM LiDAR</div><div style="color:#ef4444;">${escapeHtml(err.message || "Gagal memeriksa DEM.")}</div></div>`);
      }
    }
  }

  function ensureDemSectionLayers() {
    if (!state.mapReady || !state.map) return;
    if (!state.map.getSource("dem-section-src")) {
      state.map.addSource("dem-section-src", {
        type: "geojson",
        data: { type: "FeatureCollection", features: [] },
      });
    }
    if (!state.map.getSource("dem-section-hover-src")) {
      state.map.addSource("dem-section-hover-src", {
        type: "geojson",
        data: { type: "FeatureCollection", features: [] },
      });
    }
    if (!state.map.getLayer("dem-section-line")) {
      state.map.addLayer({
        id: "dem-section-line",
        type: "line",
        source: "dem-section-src",
        filter: ["==", ["geometry-type"], "LineString"],
        paint: {
          "line-color": "#facc15",
          "line-width": 3.2,
          "line-dasharray": [2, 1.2],
        },
      });
    }
    if (!state.map.getLayer("dem-section-pts")) {
      state.map.addLayer({
        id: "dem-section-pts",
        type: "circle",
        source: "dem-section-src",
        filter: ["==", ["geometry-type"], "Point"],
        paint: {
          "circle-radius": 5.5,
          "circle-color": "#0284c7",
          "circle-stroke-color": "#ffffff",
          "circle-stroke-width": 2,
        },
      });
    }
    if (!state.map.getLayer("dem-section-labels")) {
      state.map.addLayer({
        id: "dem-section-labels",
        type: "symbol",
        source: "dem-section-src",
        filter: ["==", ["geometry-type"], "Point"],
        layout: {
          "text-field": ["get", "label"],
          "text-size": 12,
          "text-offset": [0, -1.3],
          "text-anchor": "bottom",
        },
        paint: {
          "text-color": "#ffffff",
          "text-halo-color": "#0f172a",
          "text-halo-width": 1.8,
        },
      });
    }
    if (!state.map.getLayer("dem-section-hover")) {
      state.map.addLayer({
        id: "dem-section-hover",
        type: "circle",
        source: "dem-section-hover-src",
        paint: {
          "circle-radius": 6,
          "circle-color": "#ef4444",
          "circle-stroke-color": "#ffffff",
          "circle-stroke-width": 2,
        },
      });
    }
  }

  function updateDemSectionMapGeoJson() {
    ensureDemSectionLayers();
    const src = state.map?.getSource("dem-section-src");
    if (!src) return;
    const pts = state.demSectionPoints || [];
    const features = [];
    if (pts.length >= 2) {
      features.push({
        type: "Feature",
        geometry: { type: "LineString", coordinates: pts },
        properties: {},
      });
    }
    pts.forEach((coord, idx) => {
      const lbl = idx < 26 ? String.fromCharCode(65 + idx) : `P${idx + 1}`;
      features.push({
        type: "Feature",
        geometry: { type: "Point", coordinates: coord },
        properties: { label: lbl },
      });
    });
    src.setData({ type: "FeatureCollection", features });
  }

  function setDemSectionHoverPoint(lon, lat) {
    const src = state.map?.getSource("dem-section-hover-src");
    if (!src) return;
    if (lon === null || lat === null) {
      src.setData({ type: "FeatureCollection", features: [] });
      return;
    }
    src.setData({
      type: "FeatureCollection",
      features: [{ type: "Feature", geometry: { type: "Point", coordinates: [lon, lat] }, properties: {} }],
    });
  }

  function clearDemSection() {
    state.demSectionPoints = [];
    state.demSectionResult = null;
    updateDemSectionMapGeoJson();
    setDemSectionHoverPoint(null, null);
    if ($("demSectionStats")) {
      $("demSectionStats").textContent = "Klik 2 titik (A → B) di peta untuk membuat profil elevasi";
    }
    if ($("demSectionChartWrap")) {
      $("demSectionChartWrap").innerHTML =
        `<div class="dem-section-empty">Klik titik awal <strong>A</strong> lalu titik akhir <strong>B</strong> pada area DEM LiDAR di peta.</div>`;
    }
    if ($("demSectionHoverBar")) {
      $("demSectionHoverBar").textContent = "Geser kursor pada grafik untuk melihat elevasi & posisi di peta.";
    }
    if ($("btnDemSectionCsv")) $("btnDemSectionCsv").disabled = true;
  }

  async function handleDemSectionClick(e) {
    const { lng, lat } = e.lngLat;
    state.demSectionPoints.push([Number(lng.toFixed(7)), Number(lat.toFixed(7))]);
    updateDemSectionMapGeoJson();
    $("demSectionPanel")?.classList.remove("hidden");

    if (state.demSectionPoints.length === 1) {
      if ($("demSectionStats")) {
        $("demSectionStats").textContent = "Titik A ditandai — klik titik B di peta untuk menghitung cross-section...";
      }
      return;
    }

    if ($("demSectionStats")) {
      $("demSectionStats").textContent = "Menghitung profil elevasi DEM LiDAR...";
    }

    try {
      const res = await fetch("/api/dem/profile", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          points: state.demSectionPoints,
          layer_id: state.activeDemLayerId || "all",
          samples: 200,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Gagal menghitung cross-section.");
      state.demSectionResult = data;
      renderDemSectionProfile(data);
    } catch (err) {
      if ($("demSectionStats")) {
        $("demSectionStats").textContent = err.message || "Gagal memuat cross-section.";
      }
    }
  }

  function renderDemSectionProfile(data) {
    const wrap = $("demSectionChartWrap");
    const statsEl = $("demSectionStats");
    const hoverBar = $("demSectionHoverBar");
    const csvBtn = $("btnDemSectionCsv");
    if (!wrap) return;

    const samples = data.samples || [];
    const valid = samples.filter((s) => s.z_m !== null && s.z_m !== undefined);
    if (csvBtn) csvBtn.disabled = !samples.length;

    if (!valid.length) {
      if (statsEl) statsEl.textContent = `Panjang: ${Number(data.total_length_m || 0).toFixed(1)} m • Tidak ada data DEM pada garis ini`;
      wrap.innerHTML = `<div class="dem-section-empty">Garis berada di luar cakupan file DEM LiDAR di NAS.</div>`;
      return;
    }

    const totalLen = Math.max(0.1, Number(data.total_length_m || 1));
    const minZRaw = Number(data.min_z);
    const maxZRaw = Number(data.max_z);
    const relief = Number(data.relief_m || 0);
    const slopeStr =
      data.overall_slope_deg !== null && data.overall_slope_deg !== undefined
        ? `${Number(data.overall_slope_deg).toFixed(1)}° (${Number(data.overall_slope_pct || 0).toFixed(1)}%)`
        : "-";
    if (statsEl) {
      statsEl.textContent =
        `Panjang: ${totalLen.toFixed(1)} m • Elev: ${minZRaw.toFixed(2)}–${maxZRaw.toFixed(2)} mdpl (ΔZ ${relief.toFixed(2)} m) • Overall Slope: ${slopeStr}`;
    }

    const W = 720;
    const H = 198;
    const padL = 52;
    const padR = 18;
    const padT = 24;
    const padB = 28;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    let minZ = minZRaw;
    let maxZ = maxZRaw;
    if (state.demSectionTrueScale) {
      // 1:1 true scale: match meters-per-pixel on Y to meters-per-pixel on X
      const zSpanTrue = totalLen * (plotH / plotW);
      const midZ = (minZRaw + maxZRaw) / 2;
      minZ = midZ - Math.max(zSpanTrue, maxZRaw - minZRaw + 2) / 2;
      maxZ = midZ + Math.max(zSpanTrue, maxZRaw - minZRaw + 2) / 2;
    } else {
      const zPad = Math.max(1.0, (maxZRaw - minZRaw) * 0.12);
      minZ = minZRaw - zPad;
      maxZ = maxZRaw + zPad;
    }
    const zSpan = Math.max(0.1, maxZ - minZ);
    const xAt = (d) => padL + (d / totalLen) * plotW;
    const yAt = (z) => padT + plotH - ((z - minZ) / zSpan) * plotH;

    const grid = [];
    for (let t = 0; t <= 4; t++) {
      const zv = minZ + (zSpan * t) / 4;
      const y = yAt(zv);
      grid.push(`<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="var(--border)" stroke-width="0.8" />`);
      grid.push(`<text x="${padL - 6}" y="${(y + 3).toFixed(1)}" text-anchor="end" font-size="9" fill="var(--muted)">${zv.toFixed(1)}</text>`);
    }
    for (let k = 0; k <= 5; k++) {
      const dv = (totalLen * k) / 5;
      const x = xAt(dv);
      grid.push(`<line x1="${x.toFixed(1)}" y1="${padT}" x2="${x.toFixed(1)}" y2="${padT + plotH}" stroke="var(--border)" stroke-width="0.6" stroke-dasharray="2 3" />`);
      grid.push(`<text x="${x.toFixed(1)}" y="${H - 8}" text-anchor="middle" font-size="9" fill="var(--muted)">${dv.toFixed(0)} m</text>`);
    }

    // Build contiguous segments so nodata gaps don't draw false bridges
    const segments = [];
    let curSeg = [];
    samples.forEach((s) => {
      if (s.z_m !== null && s.z_m !== undefined) {
        curSeg.push(s);
      } else if (curSeg.length) {
        segments.push(curSeg);
        curSeg = [];
      }
    });
    if (curSeg.length) segments.push(curSeg);

    const baseLineY = padT + plotH;
    const paths = segments
      .map((seg) => {
        const pts = seg.map((s) => `${xAt(s.dist_m).toFixed(1)},${yAt(s.z_m).toFixed(1)}`).join(" ");
        const area = `${xAt(seg[0].dist_m).toFixed(1)},${baseLineY.toFixed(1)} ${pts} ${xAt(seg[seg.length - 1].dist_m).toFixed(1)},${baseLineY.toFixed(1)}`;
        return (
          `<polygon points="${area}" fill="rgba(2, 132, 199, 0.18)" />` +
          `<polyline points="${pts}" fill="none" stroke="#0284c7" stroke-width="2.2" />`
        );
      })
      .join("");

    // Vertex markers (A, B, C, ...) directly on the elevation curve: green dot + bold label above
    let vertices = Array.isArray(data.vertices) && data.vertices.length ? data.vertices : [];
    if (!vertices.length && Array.isArray(state.demSectionPoints) && state.demSectionPoints.length >= 2) {
      // Fallback: derive vertices from clicked points & nearest profile sample
      vertices = state.demSectionPoints.map((pt, idx) => {
        const lbl = idx < 26 ? String.fromCharCode(65 + idx) : `P${idx + 1}`;
        let best = samples[0];
        let bestD = Infinity;
        for (const s of samples) {
          const d = Math.hypot((s.lon || 0) - pt[0], (s.lat || 0) - pt[1]);
          if (d < bestD) {
            bestD = d;
            best = s;
          }
        }
        return { label: lbl, dist_m: best ? best.dist_m : 0, z_m: best ? best.z_m : null };
      });
    }
    const vertexMarkup = vertices
      .map((v) => {
        const vx = xAt(Number(v.dist_m || 0));
        const hasZ = v.z_m !== null && v.z_m !== undefined;
        if (!hasZ) return "";
        const vy = yAt(Number(v.z_m));
        const lbl = escapeHtml(v.label || "");
        const lblX = Math.max(padL + 6, Math.min(W - padR - 6, vx));
        const lblY = Math.max(14, vy - 10);
        const tip = `Titik ${lbl} • Jarak ${Number(v.dist_m || 0).toFixed(1)} m • Z DEM ${Number(v.z_m).toFixed(3)} mdpl`;
        return (
          `<g>` +
          `<circle cx="${vx.toFixed(1)}" cy="${vy.toFixed(1)}" r="5" fill="#16a34a" stroke="#ffffff" stroke-width="1.5"><title>${escapeHtml(tip)}</title></circle>` +
          `<text x="${lblX.toFixed(1)}" y="${lblY.toFixed(1)}" text-anchor="middle" font-size="12.5" font-weight="800" fill="var(--text)" stroke="var(--surf)" stroke-width="3" paint-order="stroke">${lbl}</text>` +
          `</g>`
        );
      })
      .join("");

    wrap.innerHTML = `
      <svg id="demSectionSvg" class="dem-section-svg" viewBox="0 0 ${W} ${H}" role="img" aria-label="Grafik Cross-Section DEM LiDAR">
        ${grid.join("")}
        ${paths}
        ${vertexMarkup}
        <line id="demSectionGuide" x1="0" y1="${padT}" x2="0" y2="${padT + plotH}" stroke="#ef4444" stroke-width="1.2" stroke-dasharray="3 2" visibility="hidden" />
        <circle id="demSectionDot" cx="0" cy="0" r="4" fill="#ef4444" stroke="#ffffff" stroke-width="1.5" visibility="hidden" />
        <rect id="demSectionOverlay" x="${padL}" y="${padT}" width="${plotW}" height="${plotH}" fill="transparent" style="cursor:crosshair;" />
      </svg>
    `;

    const svg = $("demSectionSvg");
    const overlay = $("demSectionOverlay");
    const guide = $("demSectionGuide");
    const dot = $("demSectionDot");

    overlay?.addEventListener("mousemove", (ev) => {
      const rect = svg.getBoundingClientRect();
      const svgX = ((ev.clientX - rect.left) / rect.width) * W;
      const ratio = Math.max(0, Math.min(1, (svgX - padL) / plotW));
      const idx = Math.min(samples.length - 1, Math.max(0, Math.round(ratio * (samples.length - 1))));
      const s = samples[idx];
      if (!s) return;
      const px = xAt(s.dist_m);
      guide?.setAttribute("x1", px.toFixed(1));
      guide?.setAttribute("x2", px.toFixed(1));
      guide?.setAttribute("visibility", "visible");
      if (s.z_m !== null && s.z_m !== undefined) {
        dot?.setAttribute("cx", px.toFixed(1));
        dot?.setAttribute("cy", yAt(s.z_m).toFixed(1));
        dot?.setAttribute("visibility", "visible");
      } else {
        dot?.setAttribute("visibility", "hidden");
      }
      setDemSectionHoverPoint(s.lon, s.lat);
      if (hoverBar) {
        const zLbl = s.z_m !== null ? `${Number(s.z_m).toFixed(3)} mdpl` : "NoData";
        const slLbl = s.slope_deg !== null ? `${Number(s.slope_deg).toFixed(1)}°` : "-";
        hoverBar.innerHTML =
          `Jarak: <strong>${Number(s.dist_m).toFixed(1)} m</strong> &bull; ` +
          `UTM 51S: <strong>X ${Number(s.x_utm).toFixed(2)}, Y ${Number(s.y_utm).toFixed(2)}</strong> &bull; ` +
          `Z DEM: <strong>${escapeHtml(zLbl)}</strong> &bull; Slope: <strong>${escapeHtml(slLbl)}</strong>`;
      }
    });

    overlay?.addEventListener("mouseleave", () => {
      guide?.setAttribute("visibility", "hidden");
      dot?.setAttribute("visibility", "hidden");
      setDemSectionHoverPoint(null, null);
    });
  }

  function exportDemSectionCsv() {
    const data = state.demSectionResult;
    if (!data || !data.samples || !data.samples.length) return;
    const lines = ["Distance_m,X_UTM_51S,Y_UTM_51S,Lon,Lat,Z_DEM_m,Slope_deg,Source"];
    data.samples.forEach((s) => {
      lines.push(
        [
          s.dist_m,
          s.x_utm,
          s.y_utm,
          s.lon,
          s.lat,
          s.z_m !== null ? s.z_m : "",
          s.slope_deg !== null ? s.slope_deg : "",
          `"${String(s.source || "").replace(/"/g, '""')}"`,
        ].join(",")
      );
    });
    const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `cross_section_dem_${new Date().toISOString().slice(0, 10)}.csv`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  }

  function handleDemMapClick(e) {
    if (state.demToolMode === "inspect") {
      handleDemInspectClick(e);
    } else if (state.demToolMode === "section") {
      handleDemSectionClick(e);
    }
  }

  function setupDemSectionDrag() {
    const panel = $("demSectionPanel");
    const handle = $("demSectionDragHandle");
    const stage = document.querySelector(".map-stage");
    if (!panel || !handle || !stage) return;

    let dragging = false;
    let startX = 0;
    let startY = 0;
    let origLeft = 0;
    let origTop = 0;

    handle.addEventListener("pointerdown", (e) => {
      if (e.target.closest("button, select, input")) return;
      dragging = true;
      const pRect = panel.getBoundingClientRect();
      const sRect = stage.getBoundingClientRect();
      origLeft = pRect.left - sRect.left;
      origTop = pRect.top - sRect.top;
      startX = e.clientX;
      startY = e.clientY;
      panel.style.left = `${origLeft}px`;
      panel.style.top = `${origTop}px`;
      panel.style.bottom = "auto";
      panel.style.transform = "none";
      handle.setPointerCapture?.(e.pointerId);
    });

    handle.addEventListener("pointermove", (e) => {
      if (!dragging) return;
      const sRect = stage.getBoundingClientRect();
      const maxLeft = Math.max(8, sRect.width - panel.offsetWidth - 8);
      const maxTop = Math.max(8, sRect.height - 60);
      panel.style.left = `${Math.min(maxLeft, Math.max(8, origLeft + (e.clientX - startX)))}px`;
      panel.style.top = `${Math.min(maxTop, Math.max(8, origTop + (e.clientY - startY)))}px`;
    });

    const endDrag = () => {
      dragging = false;
    };
    handle.addEventListener("pointerup", endDrag);
    handle.addEventListener("pointercancel", endDrag);
  }

  Object.assign(SC, {
    loadDemCatalog,
    removeDemFromMap,
    syncDemOnMap,
    focusDemBounds,
    setupDemControls,
    queryDemPoint,
    setDemToolMode,
    handleDemMapClick,
  });
})();
