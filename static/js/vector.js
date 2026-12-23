(() => {
  "use strict";
  const SC = window.SC;
  const { state, $, escapeHtml } = SC;

  const vectorGeoCache = new Map(); // layer_id -> GeoJSON FeatureCollection
  const activeVectorIds = new Set(); // currently toggled ON in this browser session
  let inspectedUploadMeta = null;
  let selectedVectorFile = null;
  let editingLayerId = null;

  // ── CANVAS ICONS FOR FLOW ARROWS & POINT SHAPES ───────────────────────────
  function createFlowArrowImageData(reverse = false) {
    const size = 28;
    const canvas = document.createElement("canvas");
    canvas.width = size;
    canvas.height = size;
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, size, size);

    ctx.beginPath();
    if (!reverse) {
      // Right-pointing triangle (matches line vertex direction)
      ctx.moveTo(6, 5);
      ctx.lineTo(23, 14);
      ctx.lineTo(6, 23);
    } else {
      // Left-pointing triangle (reversed flow direction)
      ctx.moveTo(22, 5);
      ctx.lineTo(5, 14);
      ctx.lineTo(22, 23);
    }
    ctx.closePath();

    ctx.lineJoin = "round";
    ctx.lineWidth = 4.2;
    ctx.strokeStyle = "#ffffff";
    ctx.stroke();
    ctx.fillStyle = "#0f172a";
    ctx.fill();

    return ctx.getImageData(0, 0, size, size);
  }

  function createPointSdfImageData(shape) {
    const size = 32;
    const canvas = document.createElement("canvas");
    canvas.width = size;
    canvas.height = size;
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, size, size);
    ctx.fillStyle = "#000000";

    const c = size / 2;
    ctx.beginPath();
    if (shape === "triangle") {
      ctx.moveTo(c, 4);
      ctx.lineTo(size - 4, size - 5);
      ctx.lineTo(4, size - 5);
    } else if (shape === "square") {
      ctx.rect(5, 5, size - 10, size - 10);
    } else if (shape === "diamond") {
      ctx.moveTo(c, 3);
      ctx.lineTo(size - 3, c);
      ctx.lineTo(c, size - 3);
      ctx.lineTo(3, c);
    } else if (shape === "star") {
      const spikes = 5;
      const outerR = 13;
      const innerR = 5.5;
      for (let i = 0; i < spikes * 2; i++) {
        const r = i % 2 === 0 ? outerR : innerR;
        const ang = (i * Math.PI) / spikes - Math.PI / 2;
        const x = c + Math.cos(ang) * r;
        const y = c + Math.sin(ang) * r;
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
      }
    } else {
      ctx.arc(c, c, 12, 0, Math.PI * 2);
    }
    ctx.closePath();
    ctx.fill();
    return ctx.getImageData(0, 0, size, size);
  }

  function registerVectorIcons(map) {
    if (!map) return;
    if (!map.hasImage("vec-flow-arrow")) {
      map.addImage("vec-flow-arrow", createFlowArrowImageData(false), { pixelRatio: 2 });
    }
    if (!map.hasImage("vec-flow-arrow-rev")) {
      map.addImage("vec-flow-arrow-rev", createFlowArrowImageData(true), { pixelRatio: 2 });
    }
    ["triangle", "square", "diamond", "star"].forEach((sh) => {
      const id = `vec-pt-${sh}`;
      if (!map.hasImage(id)) {
        map.addImage(id, createPointSdfImageData(sh), { sdf: true, pixelRatio: 2 });
      }
    });
  }

  // ── MAPLIBRE LAYER MANAGEMENT ─────────────────────────────────────────────
  function getLayerIds(layerId) {
    const p = `vec-lyr-${layerId}`;
    return {
      src: `${p}-src`,
      fill: `${p}-fill`,
      casing: `${p}-casing`,
      main: `${p}-main`,
      arrows: `${p}-arrows`,
      label: `${p}-label`,
    };
  }

  function removeVectorFromMap(layerId) {
    const map = state.map;
    if (!map || !state.mapReady) return;
    const ids = getLayerIds(layerId);
    [ids.label, ids.arrows, ids.main, ids.casing, ids.fill].forEach((lid) => {
      if (map.getLayer(lid)) map.removeLayer(lid);
    });
    if (map.getSource(ids.src)) map.removeSource(ids.src);
  }

  function getInsertBeforeId(map) {
    if (map.getLayer("survey-circles")) return "survey-circles";
    if (map.getLayer("geotech-markers")) return "geotech-markers";
    return undefined;
  }

  async function ensureVectorGeoJson(layerId) {
    if (vectorGeoCache.has(layerId)) return vectorGeoCache.get(layerId);
    const res = await fetch(`/api/vectors/${layerId}/geojson`);
    if (!res.ok) throw new Error("Gagal memuat GeoJSON layer shapefile.");
    const data = await res.json();
    vectorGeoCache.set(layerId, data);
    return data;
  }

  function bindVectorFeaturePopup(map, layerMeta, hitLayerId) {
    map.off("click", hitLayerId);
    map.on("click", hitLayerId, (e) => {
      if (state.demToolMode) return;
      if (!e.features || !e.features.length) return;
      // Do not intercept if user clicked directly on a SC point or Geotech stake
      const topHits = map.queryRenderedFeatures(e.point, {
        layers: ["geotech-markers", "survey-circles"].filter((l) => map.getLayer(l)),
      });
      if (topHits && topHits.length) return;

      const props = e.features[0].properties || {};
      const entries = Object.entries(props).filter(([, v]) => v !== null && v !== undefined && String(v).trim() !== "");
      const rowsHtml = entries.length
        ? entries
            .slice(0, 14)
            .map(([k, v]) => `<tr><td>${escapeHtml(k)}</td><td><strong>${escapeHtml(v)}</strong></td></tr>`)
            .join("")
        : `<tr><td colspan="2" class="text-muted">Tidak ada atribut</td></tr>`;

      if (state.popup) state.popup.remove();
      state.popup = new maplibregl.Popup({ closeButton: true, maxWidth: "300px", offset: 10 })
        .setLngLat(e.lngLat)
        .setHTML(
          `<div class="dem-inspect-popup">` +
            `<div class="dem-inspect-title">${escapeHtml(layerMeta.name)}</div>` +
            `<table class="popup-table">${rowsHtml}</table>` +
          `</div>`
        )
        .addTo(map);
    });
  }

  async function renderVectorLayerOnMap(layerMeta) {
    const map = state.map;
    if (!map || !state.mapReady || !layerMeta) return;
    registerVectorIcons(map);
    removeVectorFromMap(layerMeta.id);

    if (!activeVectorIds.has(layerMeta.id)) return;

    let geojson;
    try {
      geojson = await ensureVectorGeoJson(layerMeta.id);
    } catch (_) {
      return;
    }
    if (!activeVectorIds.has(layerMeta.id)) return;

    const ids = getLayerIds(layerMeta.id);
    const st = layerMeta.style || {};
    const gt = (layerMeta.geom_type || "polygon").toLowerCase();
    const beforeId = getInsertBeforeId(map);

    map.addSource(ids.src, { type: "geojson", data: geojson });

    if (gt === "line") {
      const lStyle = st.line_style || "solid";
      const lw = Number(st.line_width || 2.8);
      const op = Number(st.opacity ?? 0.95);

      if (lStyle === "road_casing") {
        map.addLayer(
          {
            id: ids.casing,
            type: "line",
            source: ids.src,
            layout: { "line-cap": "round", "line-join": "round" },
            paint: {
              "line-color": st.casing_color || "#0f172a",
              "line-width": lw + 2.8,
              "line-opacity": op,
            },
          },
          beforeId
        );
      }

      const mainPaint = {
        "line-color": st.color || "#2dd4bf",
        "line-width": lw,
        "line-opacity": op,
      };
      if (lStyle === "dashed") {
        mainPaint["line-dasharray"] = [4, 2.5];
      }
      map.addLayer(
        {
          id: ids.main,
          type: "line",
          source: ids.src,
          layout: { "line-cap": "round", "line-join": "round" },
          paint: mainPaint,
        },
        beforeId
      );

      if (lStyle === "flow_arrow") {
        map.addLayer(
          {
            id: ids.arrows,
            type: "symbol",
            source: ids.src,
            layout: {
              "symbol-placement": "line",
              "symbol-spacing": Number(st.arrow_spacing || 85),
              "icon-image": st.arrow_reverse ? "vec-flow-arrow-rev" : "vec-flow-arrow",
              "icon-size": Math.max(0.75, Math.min(1.4, lw / 3.0)),
              "icon-rotation-alignment": "map",
              "icon-allow-overlap": true,
              "icon-ignore-placement": true,
            },
            paint: {
              "icon-opacity": op,
            },
          },
          beforeId
        );
      }
      bindVectorFeaturePopup(map, layerMeta, ids.main);
    } else if (gt === "point") {
      const shape = st.point_shape || "circle";
      const sz = Number(st.point_size || 7);
      const op = Number(st.opacity ?? 0.95);

      if (shape === "circle") {
        map.addLayer(
          {
            id: ids.main,
            type: "circle",
            source: ids.src,
            paint: {
              "circle-radius": sz,
              "circle-color": st.color || "#f97316",
              "circle-opacity": op,
              "circle-stroke-color": st.stroke_color || "#ffffff",
              "circle-stroke-width": 1.6,
            },
          },
          beforeId
        );
      } else {
        map.addLayer(
          {
            id: ids.main,
            type: "symbol",
            source: ids.src,
            layout: {
              "icon-image": `vec-pt-${shape}`,
              "icon-size": Math.max(0.45, sz / 11.0),
              "icon-allow-overlap": true,
              "icon-ignore-placement": true,
            },
            paint: {
              "icon-color": st.color || "#f97316",
              "icon-halo-color": st.stroke_color || "#ffffff",
              "icon-halo-width": 1.6,
              "icon-opacity": op,
            },
          },
          beforeId
        );
      }
      bindVectorFeaturePopup(map, layerMeta, ids.main);
    } else {
      // Polygon
      const op = Number(st.opacity ?? 0.95);
      const fillOp = Number(st.fill_opacity ?? 0.16);
      map.addLayer(
        {
          id: ids.fill,
          type: "fill",
          source: ids.src,
          paint: {
            "fill-color": st.fill_color || st.color || "#facc15",
            "fill-opacity": fillOp,
          },
        },
        beforeId
      );
      const outlinePaint = {
        "line-color": st.color || "#facc15",
        "line-width": Number(st.line_width || 2.2),
        "line-opacity": op,
      };
      if (st.line_style === "dashed") {
        outlinePaint["line-dasharray"] = [4, 2.5];
      }
      map.addLayer(
        {
          id: ids.main,
          type: "line",
          source: ids.src,
          paint: outlinePaint,
        },
        beforeId
      );
      bindVectorFeaturePopup(map, layerMeta, ids.fill);
    }

    // Optional attribute label from .dbf field (e.g. Nama Pit)
    const labelField = (st.label_field || "").trim();
    if (labelField) {
      const labelLayout = {
        "text-field": ["to-string", ["coalesce", ["get", labelField], ""]],
        "text-font": ["Noto Sans Bold"],
        "text-size": Number(st.label_size || 12),
        "text-allow-overlap": false,
        "text-padding": 3,
      };
      if (gt === "line") {
        labelLayout["symbol-placement"] = "line";
        labelLayout["symbol-spacing"] = 180;
      } else if (gt === "point") {
        labelLayout["text-offset"] = [0, 1.3];
        labelLayout["text-anchor"] = "top";
      }
      map.addLayer(
        {
          id: ids.label,
          type: "symbol",
          source: ids.src,
          layout: labelLayout,
          paint: {
            "text-color": st.label_color || "#0f172a",
            "text-halo-color": st.label_halo_color || "#ffffff",
            "text-halo-width": 2.2,
          },
        },
        beforeId
      );
    }
  }

  function syncHudVectorDot() {
    const sec = document.querySelector('section[data-collapsible="vector"]');
    const dot = sec?.querySelector(".hud-active-dot");
    if (dot) dot.classList.toggle("hidden", activeVectorIds.size === 0);
  }

  // ── CATALOG & HUD LAYER LIST ──────────────────────────────────────────────
  async function loadVectorLayers() {
    const note = $("vectorStatusNote");
    try {
      const res = await fetch("/api/vectors");
      if (!res.ok) throw new Error("Gagal memuat daftar layer shapefile.");
      const data = await res.json();
      state.vectorLayers = data.layers || [];

      // Respect default visibility only for layers not yet seen (default is OFF per user preference)
      (state.vectorLayers || []).forEach((l) => {
        if (l.visible_default && !activeVectorIds.has(l.id)) {
          activeVectorIds.add(l.id);
        }
      });

      renderVectorLayerList();
      syncHudVectorDot();
      if (state.mapReady) {
        for (const l of state.vectorLayers) {
          if (activeVectorIds.has(l.id)) {
            await renderVectorLayerOnMap(l);
          }
        }
      }
    } catch (_) {
      if (note) note.textContent = "Gagal memuat katalog layer shapefile.";
    }
  }

  function geomBadgeLabel(gt) {
    if (gt === "line") return "Line";
    if (gt === "point") return "Point";
    return "Polygon";
  }

  function renderVectorLayerList() {
    const listEl = $("vectorLayerList");
    const note = $("vectorStatusNote");
    if (!listEl) return;

    const layers = state.vectorLayers || [];
    const isAdmin = !!(state.user && state.user.logged_in);

    if (!layers.length) {
      listEl.innerHTML = "";
      if (note) {
        note.innerHTML = isAdmin
          ? `Belum ada layer SHP. Upload lewat <strong>Upload &amp; Kelola → Tab 5. Layer SHP</strong>.`
          : `Belum ada layer Shapefile / Boundary yang tersedia.`;
      }
      return;
    }

    if (note) {
      note.textContent = `${layers.length} layer tersedia • Centang untuk menampilkan di peta.`;
    }

    listEl.innerHTML = layers
      .map((l) => {
        const checked = activeVectorIds.has(l.id) ? "checked" : "";
        const st = l.style || {};
        const swatch = st.color || "#0284c7";
        const extraTag =
          l.geom_type === "line" && st.line_style === "flow_arrow"
            ? " • Aliran Air ▶"
            : l.geom_type === "line" && st.line_style === "road_casing"
              ? " • Jalan"
              : "";
        const lblTag = st.label_field ? ` • Label: ${escapeHtml(st.label_field)}` : "";
        return `
          <div class="vec-layer-item" data-vec-id="${l.id}">
            <label class="vec-layer-main">
              <input type="checkbox" class="vec-toggle-chk" data-vec-toggle="${l.id}" ${checked} />
              <span class="vec-swatch" style="background:${escapeHtml(swatch)};"></span>
              <span class="vec-layer-info">
                <span class="vec-layer-name">${escapeHtml(l.name)}</span>
                <span class="vec-layer-meta">${geomBadgeLabel(l.geom_type)} (${l.feature_count})${extraTag}${lblTag}</span>
              </span>
            </label>
            <div class="vec-layer-actions">
              <button type="button" class="btn-link btn-xs" data-vec-zoom="${l.id}" title="Zoom ke cakupan layer">Fokus</button>
              ${
                isAdmin
                  ? `<button type="button" class="btn-link btn-xs" data-vec-edit="${l.id}" title="Ubah simbologi & kolom label">Simbologi</button>` +
                    `<button type="button" class="btn-link btn-xs text-danger" data-vec-del="${l.id}" title="Hapus layer">Hapus</button>`
                  : ""
              }
            </div>
          </div>
        `;
      })
      .join("");

    listEl.querySelectorAll("[data-vec-toggle]").forEach((chk) => {
      chk.addEventListener("change", async () => {
        const lid = Number(chk.dataset.vecToggle);
        const meta = (state.vectorLayers || []).find((x) => x.id === lid);
        if (!meta) return;
        if (chk.checked) {
          activeVectorIds.add(lid);
          await renderVectorLayerOnMap(meta);
        } else {
          activeVectorIds.delete(lid);
          removeVectorFromMap(lid);
        }
        syncHudVectorDot();
      });
    });

    listEl.querySelectorAll("[data-vec-zoom]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const lid = Number(btn.dataset.vecZoom);
        const meta = (state.vectorLayers || []).find((x) => x.id === lid);
        if (meta?.bbox_wgs84 && meta.bbox_wgs84.length === 4 && state.map) {
          const [w, s, e, n] = meta.bbox_wgs84;
          state.map.fitBounds(
            [
              [w, s],
              [e, n],
            ],
            { padding: 50, maxZoom: 18 }
          );
        }
      });
    });

    listEl.querySelectorAll("[data-vec-edit]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const lid = Number(btn.dataset.vecEdit);
        openVectorStyleModal(lid);
      });
    });

    listEl.querySelectorAll("[data-vec-del]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const lid = Number(btn.dataset.vecDel);
        const meta = (state.vectorLayers || []).find((x) => x.id === lid);
        if (!meta) return;
        if (!confirm(`Hapus layer shapefile "${meta.name}"?`)) return;
        try {
          const res = await fetch(`/api/vectors/${lid}`, { method: "DELETE", credentials: "same-origin" });
          if (!res.ok) throw new Error("Gagal menghapus layer.");
          activeVectorIds.delete(lid);
          vectorGeoCache.delete(lid);
          removeVectorFromMap(lid);
          await loadVectorLayers();
        } catch (err) {
          alert(err.message || "Gagal menghapus layer.");
        }
      });
    });
  }

  // ── SHARED SYMBOLOGY FORM HELPERS ─────────────────────────────────────────
  function syncSymbologyVisibility(prefix, geomType) {
    const gt = (geomType || "polygon").toLowerCase();
    $(`${prefix}PointFields`)?.classList.toggle("hidden", gt !== "point");
    $(`${prefix}LineFields`)?.classList.toggle("hidden", gt !== "line");
    $(`${prefix}PolygonFields`)?.classList.toggle("hidden", gt !== "polygon");
    const ls = $(`${prefix}LineStyle`)?.value || "solid";
    $(`${prefix}FlowOpts`)?.classList.toggle("hidden", !(gt === "line" && ls === "flow_arrow"));
    $(`${prefix}CasingOpts`)?.classList.toggle("hidden", !(gt === "line" && ls === "road_casing"));
  }

  function populateLabelFieldSelect(selectEl, fields, currentVal = "") {
    if (!selectEl) return;
    selectEl.replaceChildren();
    const noneOpt = document.createElement("option");
    noneOpt.value = "";
    noneOpt.textContent = "— Tanpa Label —";
    selectEl.appendChild(noneOpt);
    (fields || []).forEach((f) => {
      const opt = document.createElement("option");
      opt.value = f;
      opt.textContent = f;
      selectEl.appendChild(opt);
    });
    selectEl.value = currentVal || "";
  }

  function fillSymbologyForm(prefix, geomType, style, fields) {
    const st = style || {};
    if ($(`${prefix}Color`)) $(`${prefix}Color`).value = st.color || "#2dd4bf";
    if ($(`${prefix}PointShape`)) $(`${prefix}PointShape`).value = st.point_shape || "circle";
    if ($(`${prefix}PointSize`)) $(`${prefix}PointSize`).value = String(st.point_size || 7);
    if ($(`${prefix}PointStroke`)) $(`${prefix}PointStroke`).value = st.stroke_color || "#ffffff";
    if ($(`${prefix}LineStyle`)) $(`${prefix}LineStyle`).value = st.line_style || "solid";
    if ($(`${prefix}LineWidth`)) $(`${prefix}LineWidth`).value = String(st.line_width || 2.8);
    if ($(`${prefix}CasingColor`)) $(`${prefix}CasingColor`).value = st.casing_color || "#0f172a";
    if ($(`${prefix}ArrowSpacing`)) $(`${prefix}ArrowSpacing`).value = String(st.arrow_spacing || 85);
    if ($(`${prefix}ArrowReverse`)) $(`${prefix}ArrowReverse`).checked = !!st.arrow_reverse;
    if ($(`${prefix}FillColor`)) $(`${prefix}FillColor`).value = st.fill_color || st.color || "#facc15";
    if ($(`${prefix}FillOpacity`)) $(`${prefix}FillOpacity`).value = String(Math.round(Number(st.fill_opacity ?? 0.16) * 100));
    if ($(`${prefix}PolyWidth`)) $(`${prefix}PolyWidth`).value = String(st.line_width || 2.2);
    if ($(`${prefix}PolyDash`)) $(`${prefix}PolyDash`).checked = st.line_style === "dashed";
    populateLabelFieldSelect($(`${prefix}LabelField`), fields || [], st.label_field || "");
    if ($(`${prefix}LabelColor`)) $(`${prefix}LabelColor`).value = st.label_color || "#0f172a";
    if ($(`${prefix}LabelHalo`)) $(`${prefix}LabelHalo`).value = st.label_halo_color || "#ffffff";
    if ($(`${prefix}LabelSize`)) $(`${prefix}LabelSize`).value = String(st.label_size || 12);
    syncSymbologyVisibility(prefix, geomType);
  }

  function readSymbologyForm(prefix, geomType) {
    const gt = (geomType || "polygon").toLowerCase();
    const out = {
      color: $(`${prefix}Color`)?.value || "#2dd4bf",
      label_field: $(`${prefix}LabelField`)?.value || "",
      label_color: $(`${prefix}LabelColor`)?.value || "#0f172a",
      label_halo_color: $(`${prefix}LabelHalo`)?.value || "#ffffff",
      label_size: Number($(`${prefix}LabelSize`)?.value || 12),
    };
    if (gt === "point") {
      out.point_shape = $(`${prefix}PointShape`)?.value || "circle";
      out.point_size = Number($(`${prefix}PointSize`)?.value || 7);
      out.stroke_color = $(`${prefix}PointStroke`)?.value || "#ffffff";
    } else if (gt === "line") {
      out.line_style = $(`${prefix}LineStyle`)?.value || "solid";
      out.line_width = Number($(`${prefix}LineWidth`)?.value || 2.8);
      out.casing_color = $(`${prefix}CasingColor`)?.value || "#0f172a";
      out.arrow_spacing = Number($(`${prefix}ArrowSpacing`)?.value || 85);
      out.arrow_reverse = !!$(`${prefix}ArrowReverse`)?.checked;
    } else {
      out.fill_color = $(`${prefix}FillColor`)?.value || out.color;
      out.fill_opacity = Number($(`${prefix}FillOpacity`)?.value || 16) / 100.0;
      out.line_width = Number($(`${prefix}PolyWidth`)?.value || 2.2);
      out.line_style = $(`${prefix}PolyDash`)?.checked ? "dashed" : "solid";
    }
    return out;
  }

  // ── TAB 5: UPLOAD SHAPEFILE (.ZIP / .GEOJSON) ─────────────────────────────
  function setupVectorUploadTab() {
    const dz = $("vectorDropzone");
    const fileInput = $("vectorFileInput");
    const badge = $("selectedVectorBadge");
    const metaBox = $("vectorInspectSummary");
    const cfgWrap = $("vectorUploadConfig");
    const btnSave = $("btnStartVectorUpload");
    const resBox = $("vectorResultBox");

    const inspectFile = async (file) => {
      selectedVectorFile = file;
      inspectedUploadMeta = null;
      if (badge) {
        badge.textContent = `${file.name} (${(file.size / 1024).toFixed(1)} KB)`;
        badge.classList.remove("hidden");
      }
      if (metaBox) {
        metaBox.textContent = "Memeriksa geometri & kolom atribut .dbf...";
        metaBox.classList.remove("hidden");
      }
      if (resBox) resBox.classList.add("hidden");
      if (btnSave) btnSave.disabled = true;

      const fd = new FormData();
      fd.append("file", file);
      fd.append("crs", $("vecUpCrs")?.value || "auto");
      try {
        const res = await fetch("/api/vectors/inspect", {
          method: "POST",
          body: fd,
          credentials: "same-origin",
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || "Gagal membaca file shapefile.");
        inspectedUploadMeta = data;
        if ($("vecUpName")) {
          $("vecUpName").value = file.name.replace(/\.(zip|geojson|json)$/i, "").replace(/[_-]+/g, " ");
        }
        if (metaBox) {
          metaBox.innerHTML =
            `Terdeteksi: <strong>${geomBadgeLabel(data.geom_type)}</strong> • ` +
            `<strong>${data.feature_count}</strong> fitur • CRS: <code>${escapeHtml(data.crs_source)}</code> • ` +
            `${(data.fields || []).length} kolom atribut`;
        }
        fillSymbologyForm("vecUp", data.geom_type, data.default_style, data.fields);
        cfgWrap?.classList.remove("hidden");
        if (btnSave) btnSave.disabled = false;
      } catch (err) {
        if (metaBox) {
          metaBox.innerHTML = `<span style="color:#ef4444;">${escapeHtml(err.message || "Gagal memeriksa file.")}</span>`;
        }
        cfgWrap?.classList.add("hidden");
      }
    };

    dz?.addEventListener("click", () => fileInput?.click());
    dz?.addEventListener("dragover", (e) => {
      e.preventDefault();
      dz.classList.add("dragover");
    });
    dz?.addEventListener("dragleave", () => dz.classList.remove("dragover"));
    dz?.addEventListener("drop", (e) => {
      e.preventDefault();
      dz.classList.remove("dragover");
      const f = e.dataTransfer?.files?.[0];
      if (f) inspectFile(f);
    });
    fileInput?.addEventListener("change", () => {
      const f = fileInput.files?.[0];
      if (f) inspectFile(f);
    });
    $("vecUpCrs")?.addEventListener("change", () => {
      if (selectedVectorFile) inspectFile(selectedVectorFile);
    });
    $("vecUpLineStyle")?.addEventListener("change", () => {
      syncSymbologyVisibility("vecUp", inspectedUploadMeta?.geom_type || "line");
    });

    // Quick preset buttons for Line symbology (Aliran Air & Jalan Tambang)
    $("btnPresetWaterFlow")?.addEventListener("click", () => {
      if ($("vecUpColor")) $("vecUpColor").value = "#2dd4bf";
      if ($("vecUpLineStyle")) $("vecUpLineStyle").value = "flow_arrow";
      if ($("vecUpLineWidth")) $("vecUpLineWidth").value = "3";
      if ($("vecUpArrowSpacing")) $("vecUpArrowSpacing").value = "85";
      syncSymbologyVisibility("vecUp", "line");
    });
    $("btnPresetHaulRoad")?.addEventListener("click", () => {
      if ($("vecUpColor")) $("vecUpColor").value = "#ef4444";
      if ($("vecUpLineStyle")) $("vecUpLineStyle").value = "road_casing";
      if ($("vecUpLineWidth")) $("vecUpLineWidth").value = "3.2";
      if ($("vecUpCasingColor")) $("vecUpCasingColor").value = "#0f172a";
      syncSymbologyVisibility("vecUp", "line");
    });

    btnSave?.addEventListener("click", async () => {
      if (!selectedVectorFile || !inspectedUploadMeta) return;
      const origTxt = btnSave.textContent;
      btnSave.disabled = true;
      btnSave.textContent = "Menyimpan Layer SHP...";
      resBox?.classList.add("hidden");

      const styleObj = readSymbologyForm("vecUp", inspectedUploadMeta.geom_type);
      const fd = new FormData();
      fd.append("file", selectedVectorFile);
      fd.append("name", ($("vecUpName")?.value || selectedVectorFile.name).trim());
      fd.append("crs", $("vecUpCrs")?.value || "auto");
      fd.append("visible_default", "false"); // Default nonaktif per user preference
      fd.append("style_json", JSON.stringify(styleObj));

      try {
        const res = await fetch("/api/vectors", {
          method: "POST",
          body: fd,
          credentials: "same-origin",
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || "Gagal menyimpan layer shapefile.");
        if (resBox) {
          resBox.className = "upload-result is-success";
          resBox.innerHTML =
            `<strong>Layer "${escapeHtml(data.layer.name)}" berhasil disimpan!</strong> ` +
            `(${data.layer.feature_count} fitur ${geomBadgeLabel(data.layer.geom_type)}). ` +
            `Buka ikon <strong>Gear → Layer Shapefile</strong> untuk mencentang dan menampilkannya di peta.`;
          resBox.classList.remove("hidden");
        }
        await loadVectorLayers();
      } catch (err) {
        if (resBox) {
          resBox.className = "upload-result is-error";
          resBox.textContent = err.message || "Gagal menyimpan layer shapefile.";
          resBox.classList.remove("hidden");
        }
      } finally {
        btnSave.disabled = false;
        btnSave.textContent = origTxt;
      }
    });
  }

  // ── LIVE SYMBOLOGY EDIT MODAL ─────────────────────────────────────────────
  function openVectorStyleModal(layerId) {
    const meta = (state.vectorLayers || []).find((x) => x.id === layerId);
    if (!meta) return;
    editingLayerId = layerId;
    if ($("vecEdTitle")) $("vecEdTitle").textContent = `Simbologi — ${meta.name}`;
    if ($("vecEdName")) $("vecEdName").value = meta.name;
    fillSymbologyForm("vecEd", meta.geom_type, meta.style, meta.fields);
    $("vecEdError")?.classList.add("hidden");
    $("vectorStyleModal")?.showModal?.();
  }

  function setupVectorStyleModal() {
    $("vecEdLineStyle")?.addEventListener("change", () => {
      const meta = (state.vectorLayers || []).find((x) => x.id === editingLayerId);
      syncSymbologyVisibility("vecEd", meta?.geom_type || "line");
    });

    $("btnEdPresetWaterFlow")?.addEventListener("click", () => {
      if ($("vecEdColor")) $("vecEdColor").value = "#2dd4bf";
      if ($("vecEdLineStyle")) $("vecEdLineStyle").value = "flow_arrow";
      if ($("vecEdLineWidth")) $("vecEdLineWidth").value = "3";
      if ($("vecEdArrowSpacing")) $("vecEdArrowSpacing").value = "85";
      syncSymbologyVisibility("vecEd", "line");
    });
    $("btnEdPresetHaulRoad")?.addEventListener("click", () => {
      if ($("vecEdColor")) $("vecEdColor").value = "#ef4444";
      if ($("vecEdLineStyle")) $("vecEdLineStyle").value = "road_casing";
      if ($("vecEdLineWidth")) $("vecEdLineWidth").value = "3.2";
      if ($("vecEdCasingColor")) $("vecEdCasingColor").value = "#0f172a";
      syncSymbologyVisibility("vecEd", "line");
    });

    $("vectorStyleForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const meta = (state.vectorLayers || []).find((x) => x.id === editingLayerId);
      if (!meta) return;
      const errEl = $("vecEdError");
      errEl?.classList.add("hidden");

      const newStyle = readSymbologyForm("vecEd", meta.geom_type);
      const newName = ($("vecEdName")?.value || meta.name).trim();
      const btn = $("btnSaveVectorStyle");
      const origTxt = btn?.textContent || "Simpan Simbologi";
      if (btn) {
        btn.disabled = true;
        btn.textContent = "Menyimpan...";
      }
      try {
        const res = await fetch(`/api/vectors/${editingLayerId}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify({ name: newName, style: newStyle }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || "Gagal menyimpan simbologi.");
        const idx = (state.vectorLayers || []).findIndex((x) => x.id === editingLayerId);
        if (idx >= 0) state.vectorLayers[idx] = data.layer;
        renderVectorLayerList();
        if (activeVectorIds.has(editingLayerId)) {
          await renderVectorLayerOnMap(data.layer);
        }
        $("vectorStyleModal")?.close?.();
      } catch (err) {
        if (errEl) {
          errEl.textContent = err.message || "Gagal menyimpan simbologi.";
          errEl.classList.remove("hidden");
        }
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = origTxt;
        }
      }
    });
  }

  function setupVectorControls() {
    setupVectorUploadTab();
    setupVectorStyleModal();
  }

  Object.assign(SC, {
    registerVectorIcons,
    loadVectorLayers,
    renderVectorLayerList,
    setupVectorControls,
  });
})();
