(() => {
  "use strict";
  const SC = window.SC;
  const { state, $, escapeHtml } = SC;

  // ── HISTORICAL WEEKLY ORTHOPHOTO ([YYYY] + [Week 1-52] + GO) ──────────────
  async function loadOrthoCatalog() {
    try {
      const res = await fetch("/api/ortho/layers");
      const catalog = await res.json();
      state.orthoCatalog = catalog;

      const yearSel = $("orthoYearSelect");
      const weekSel = $("orthoWeekSelect");
      const statusEl = $("orthoStatusNote");

      if (!catalog.years || catalog.years.length === 0) {
        yearSel.innerHTML = `<option value="">-</option>`;
        weekSel.innerHTML = `<option value="">Belum ada file di NAS</option>`;
        statusEl.innerHTML =
          `Belum ada orthophoto di folder NAS. Taruh file mingguan dengan nama standar ` +
          `<strong>2026-Week48.kmz</strong> atau <strong>2026-Week48.tif</strong> untuk mengaktifkan riwayat mingguan.`;
        return;
      }

      yearSel.innerHTML = catalog.years
        .map((y) => `<option value="${y}">${y}</option>`)
        .join("");

      populateWeeksForYear(String(catalog.years[0]));
      const latest = catalog.layers[0];
      statusEl.innerHTML =
        `Tersedia <strong>${catalog.total_layers}</strong> edisi orthophoto historis. ` +
        `Pilih <strong>Tahun</strong> &amp; <strong>Minggu</strong> lalu klik <strong>Go</strong> (Terbaru: <strong>${escapeHtml(latest.title)}</strong>).`;
    } catch (err) {
      $("orthoStatusNote").textContent = "Gagal memeriksa katalog orthophoto.";
    }
  }

  function populateWeeksForYear(yearStr) {
    const weekSel = $("orthoWeekSelect");
    const list = (state.orthoCatalog.by_year && state.orthoCatalog.by_year[yearStr]) || [];
    if (!list.length) {
      weekSel.innerHTML = `<option value="">Tidak ada week</option>`;
      return;
    }
    weekSel.innerHTML = list
      .map((item) => {
        const warn = item.driver_ready ? "" : " [Driver belum aktif]";
        return `<option value="${escapeHtml(item.id)}">${escapeHtml(item.week_label)}${warn}</option>`;
      })
      .join("");
  }

  function applySelectedOrthoLayer(flyToOrtho = false) {
    const selectedId = $("orthoWeekSelect").value;
    const layerMeta = (state.orthoCatalog.layers || []).find((l) => l.id === selectedId);
    const statusEl = $("orthoStatusNote");

    if (!layerMeta) {
      statusEl.textContent = "Pilih Tahun dan Minggu orthophoto terlebih dahulu.";
      return;
    }

    if (!layerMeta.driver_ready) {
      statusEl.innerHTML = `<strong>${escapeHtml(layerMeta.filename)}</strong>: ${escapeHtml(layerMeta.driver_note)}`;
      return;
    }

    state.activeOrthoLayer = layerMeta;
    $("toggleOrthoLayer").checked = true;

    if (!state.mapReady) return;
    if (state.map.getLayer("ortho-raster-layer")) {
      state.map.removeLayer("ortho-raster-layer");
    }
    if (state.map.getSource("ortho-raster")) {
      state.map.removeSource("ortho-raster");
    }

    const sourceSpec = {
      type: "raster",
      tiles: [`/api/ortho/${encodeURIComponent(layerMeta.id)}/tiles/{z}/{x}/{y}.webp`],
      tileSize: 256,
      minzoom: 8,
      maxzoom: 22,
    };
    if (layerMeta.bounds_wgs84 && layerMeta.bounds_wgs84.length === 4) {
      sourceSpec.bounds = layerMeta.bounds_wgs84;
    }

    state.map.addSource("ortho-raster", sourceSpec);
    const opacity = Number($("orthoOpacitySlider").value) / 100.0;

    // Insert right BELOW lidar-hillshade-layer (if active) or survey-circles so relief & points stay crisp on top!
    const beforeOrtho = state.map.getLayer("lidar-hillshade-layer") ? "lidar-hillshade-layer" : "survey-circles";
    state.map.addLayer(
      {
        id: "ortho-raster-layer",
        type: "raster",
        source: "ortho-raster",
        paint: {
          "raster-opacity": opacity,
          "raster-resampling": "linear",
        },
      },
      beforeOrtho
    );

    // Ensure crisp white halo labels over drone imagery
    state.map.setPaintProperty("survey-labels", "text-color", "#ffffff");
    state.map.setPaintProperty("survey-labels", "text-halo-color", "rgba(15, 23, 42, 0.94)");

    statusEl.innerHTML =
      `Aktif: <strong>${escapeHtml(layerMeta.title)}</strong> (${escapeHtml(layerMeta.date_range_label)} • ${layerMeta.size_mb} MB)`;

    if (flyToOrtho && layerMeta.bounds_wgs84) {
      const [minLon, minLat, maxLon, maxLat] = layerMeta.bounds_wgs84;
      state.map.fitBounds([[minLon, minLat], [maxLon, maxLat]], { padding: 40, maxZoom: 19 });
    }
  }

  function removeOrthoLayerFromMap() {
    if (!state.mapReady) return;
    if (state.map.getLayer("ortho-raster-layer")) {
      state.map.removeLayer("ortho-raster-layer");
    }
    if (state.map.getSource("ortho-raster")) {
      state.map.removeSource("ortho-raster");
    }
    state.activeOrthoLayer = null;
    SC.applyBasemap($("basemapSelect").value);
    $("orthoStatusNote").textContent = "Layer orthophoto dinonaktifkan.";
  }

  function stepOrthoWeek(direction) {
    // Catalog is sorted newest (index 0) -> oldest (index N-1)
    // direction = -1 (Prev / older week -> index + 1), +1 (Next / newer week -> index - 1)
    const layers = state.orthoCatalog.layers || [];
    if (!layers.length) return;

    const currentId = state.activeOrthoLayer?.id || $("orthoWeekSelect").value;
    const idx = layers.findIndex((l) => l.id === currentId);
    const nextIdx = idx === -1 ? 0 : idx - direction;
    if (nextIdx < 0 || nextIdx >= layers.length) return;

    const target = layers[nextIdx];
    $("orthoYearSelect").value = String(target.year);
    populateWeeksForYear(String(target.year));
    $("orthoWeekSelect").value = target.id;
    applySelectedOrthoLayer(false);
  }

  function setupOrthoControls() {
    // Historical Orthophoto [YYYY] + [Week] + Go
    $("orthoYearSelect").addEventListener("change", (e) => {
      populateWeeksForYear(e.target.value);
    });
    $("btnOrthoGo").addEventListener("click", () => applySelectedOrthoLayer(false));
    $("btnOrthoPrev").addEventListener("click", () => stepOrthoWeek(-1));
    $("btnOrthoNext").addEventListener("click", () => stepOrthoWeek(1));
    $("btnOrthoFocus").addEventListener("click", () => {
      const layer = state.activeOrthoLayer;
      if (layer && layer.bounds_wgs84) {
        const [minLon, minLat, maxLon, maxLat] = layer.bounds_wgs84;
        state.map.fitBounds([[minLon, minLat], [maxLon, maxLat]], { padding: 40, maxZoom: 19 });
      } else {
        applySelectedOrthoLayer(true);
      }
    });
    $("toggleOrthoLayer").addEventListener("change", (e) => {
      if (e.target.checked) {
        applySelectedOrthoLayer(false);
      } else {
        removeOrthoLayerFromMap();
      }
    });
    $("orthoOpacitySlider").addEventListener("input", (e) => {
      const val = Number(e.target.value);
      $("orthoOpacityVal").textContent = `${val}%`;
      if (state.mapReady && state.map.getLayer("ortho-raster-layer")) {
        state.map.setPaintProperty("ortho-raster-layer", "raster-opacity", val / 100.0);
      }
    });
    $("btnSyncWeekDates").addEventListener("click", () => {
      const selectedId = $("orthoWeekSelect").value;
      const layer = (state.orthoCatalog.layers || []).find((l) => l.id === selectedId) || state.activeOrthoLayer;
      if (!layer || !layer.week_start || !layer.week_end) return;
      $("filterMonthSelect").value = "";
      $("filterDateFrom").value = layer.week_start;
      $("filterDateTo").value = layer.week_end;
      SC.fetchAndRenderPoints(true);
    });
  }

  Object.assign(SC, {
    loadOrthoCatalog,
    populateWeeksForYear,
    applySelectedOrthoLayer,
    removeOrthoLayerFromMap,
    stepOrthoWeek,
    setupOrthoControls,
  });
})();
