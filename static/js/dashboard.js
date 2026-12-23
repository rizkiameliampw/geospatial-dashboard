(() => {
  "use strict";

  // ── CONSTANTS & PALETTES ──────────────────────────────────────────────────
  let DEFAULT_CENTER = [117.5, -2.0]; // Indonesia center fallback (overridden by /api/config)
  let DEFAULT_ZOOM = 5.2;

  const FALLBACK_PALETTE = [
    "#0284c7", "#f97316", "#16a34a", "#8b5cf6", "#ec4899",
    "#eab308", "#06b6d4", "#ef4444", "#14b8a6", "#6366f1",
    "#84cc16", "#d946ef", "#f43f5e", "#0ea5e9", "#a855f7",
  ];

  function hashColorForName(name, fallbackIdx = 0) {
    if (!name || name === "-") return "#94a3b8";
    let h = 0;
    for (let i = 0; i < name.length; i++) {
      h = (h * 31 + name.charCodeAt(i)) >>> 0;
    }
    return FALLBACK_PALETTE[(h + fallbackIdx) % FALLBACK_PALETTE.length];
  }

  const BASEMAPS = {
    google_sat: {
      tiles: [
        "https://mt0.google.com/vt/lyrs=s&x={x}&y={y}&z={z}",
        "https://mt1.google.com/vt/lyrs=s&x={x}&y={y}&z={z}",
        "https://mt2.google.com/vt/lyrs=s&x={x}&y={y}&z={z}",
        "https://mt3.google.com/vt/lyrs=s&x={x}&y={y}&z={z}",
      ],
      attribution: "Imagery &copy; Google Satellite",
      maxzoom: 19,
      darkText: false,
    },
    google_hyb: {
      tiles: [
        "https://mt0.google.com/vt/lyrs=y&x={x}&y={y}&z={z}",
        "https://mt1.google.com/vt/lyrs=y&x={x}&y={y}&z={z}",
      ],
      attribution: "Imagery &copy; Google Hybrid",
      maxzoom: 19,
      darkText: false,
    },
    satellite: {
      tiles: ["https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"],
      attribution: "Tiles &copy; Esri World Imagery",
      maxzoom: 17, // Capped at z17 so MapLibre overzooms smoothly instead of showing Esri's grey 'Map data not yet available' tile
      darkText: false,
    },
    osm: {
      tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"],
      attribution: "&copy; OpenStreetMap contributors",
      maxzoom: 19,
      darkText: true,
    },
    topo: {
      tiles: ["https://a.tile.opentopomap.org/{z}/{x}/{y}.png", "https://b.tile.opentopomap.org/{z}/{x}/{y}.png"],
      attribution: "&copy; OpenTopoMap (CC-BY-SA)",
      maxzoom: 17,
      darkText: true,
    },
    light: {
      tiles: ["https://a.basemaps.cartocdn.com/light_all/{z}/{x}/{y}.png"],
      attribution: "&copy; OpenStreetMap &copy; CARTO",
      maxzoom: 20,
      darkText: true,
    },
    dark: {
      tiles: ["https://a.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}.png"],
      attribution: "&copy; OpenStreetMap &copy; CARTO",
      maxzoom: 20,
      darkText: false,
    },
  };

  const INDO_MONTHS = [
    "", "Januari", "Februari", "Maret", "April", "Mei", "Juni",
    "Juli", "Agustus", "September", "Oktober", "November", "Desember",
  ];

  // ── APPLICATION STATE ─────────────────────────────────────────────────────
  const state = {
    config: null,
    map: null,
    mapReady: false,
    popup: null,
    meta: null,
    pointsData: null,
    selectedContractors: new Set(),
    selectedLokasi: new Set(),
    orthoCatalog: { years: [], by_year: {}, layers: [] },
    activeOrthoLayer: null,
    demCatalog: { count: 0, mosaic_sig: "empty", bbox_wgs84: null, layers: [] },
    activeDemLayerId: "all",
    demHillshadeOn: false,
    dem3dOn: false,
    demToolMode: null, // null | "inspect" | "section"
    demSectionPoints: [],
    demSectionResult: null,
    demSectionTrueScale: false,
    user: { logged_in: false, username: "", role: "" },
    selectedUploadFile: null,
    selectedAssayFile: null,
    selectedGeotechFile: null,
    adminLocations: [],
    adminAliases: [],
    selectedAdminLocs: new Set(),
    geotechStakes: [],
    geotechAreas: [],
    geotechAreaFilter: "",
    geotechBbox: null,
    geotechShape: "triangle",
    viewMode: "sc",
    activeGeotechHistory: null,
    selectedGeotechReadingIdx: null,
    geotechTsMode: "radius",
    geotechRadiusZoom: null, // null = Auto, or 15 | 10 | 5 | 2 | 1 | 0.5
    geotechReportMode: "daily",
    vectorLayers: [],
  };

  // ── HELPERS ───────────────────────────────────────────────────────────────
  const $ = (id) => document.getElementById(id);

  function formatNum(n, digits = 0) {
    if (n === null || n === undefined || Number.isNaN(Number(n))) return "-";
    return Number(n).toLocaleString("id-ID", {
      minimumFractionDigits: digits,
      maximumFractionDigits: digits,
    });
  }

  function formatIndoDate(isoStr) {
    if (!isoStr) return "-";
    const parts = String(isoStr).slice(0, 10).split("-");
    if (parts.length !== 3) return isoStr;
    const [y, m, d] = [ parseInt(parts[0], 10), parseInt(parts[1], 10), parseInt(parts[2], 10) ];
    if (m >= 1 && m <= 12) return `${d} ${INDO_MONTHS[m]} ${y}`;
    return isoStr;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  // ── THEME (Light default, persisted Dark option with Sun/Moon slider) ────
  function applyTheme(theme) {
    const isDark = theme === "dark";
    document.documentElement.setAttribute("data-theme", theme);
    const meta = document.querySelector('meta[name="color-scheme"]');
    if (meta) meta.content = theme;

    ["chkThemeDesktop", "chkThemeMobile"].forEach((id) => {
      const el = $(id);
      if (el) el.checked = isDark;
    });
    const label = isDark ? "Mode Gelap" : "Mode Terang";
    ["themeModeText", "themeModeTextMobile"].forEach((id) => {
      const el = $(id);
      if (el) el.textContent = label;
    });
  }

  function initTheme() {
    applyTheme(localStorage.getItem("theme") || "light");
    const onChange = (e) => {
      const next = e.target.checked ? "dark" : "light";
      localStorage.setItem("theme", next);
      applyTheme(next);
    };
    $("chkThemeDesktop")?.addEventListener("change", onChange);
    $("chkThemeMobile")?.addEventListener("change", onChange);
  }

  // ── NATIVE <dialog> HELPERS (closedby="any" + Safari fallback) ─────────────
  function openDialog(id) {
    const dlg = $(id);
    if (dlg && !dlg.open) dlg.showModal();
  }
  function closeDialog(id) {
    const dlg = $(id);
    if (dlg && dlg.open) dlg.close();
  }
  function setupDialogLightDismiss() {
    if (!("closedBy" in HTMLDialogElement.prototype)) {
      document.querySelectorAll('dialog[closedby="any"]').forEach((dlg) => {
        dlg.addEventListener("click", (e) => {
          if (e.target !== dlg) return;
          const r = dlg.getBoundingClientRect();
          if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) dlg.close();
        });
      });
    }
  }

  // ── CLIPBOARD (HTTP-safe fallback for plain-HTTP LAN access) ───────────────
  async function copyTextSafe(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (_) {
      const prev = document.activeElement;
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.cssText = "position:fixed;left:-9999px;opacity:0;";
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand("copy");
      ta.remove();
      prev?.focus?.();
      return ok;
    }
  }

  // Approximate WGS84 Lat/Lon -> UTM (supports any North/South UTM EPSG 326xx / 327xx)
  function latLonToUtm(latDeg, lonDeg, epsg = 32751) {
    let zone = 51;
    let isSouth = latDeg < 0;
    if (epsg >= 32701 && epsg <= 32760) {
      zone = epsg - 32700;
      isSouth = true;
    } else if (epsg >= 32601 && epsg <= 32660) {
      zone = epsg - 32600;
      isSouth = false;
    } else {
      zone = Math.floor((lonDeg + 180) / 6) + 1;
    }
    const a = 6378137.0;
    const eccSq = 0.0066943799901413165;
    const k0 = 0.9996;
    const lonOrigin = (zone - 1) * 6 - 180 + 3;
    const latRad = (latDeg * Math.PI) / 180.0;
    const lonRad = (lonDeg * Math.PI) / 180.0;
    const lonOriginRad = (lonOrigin * Math.PI) / 180.0;
    const eccPrimeSq = eccSq / (1.0 - eccSq);

    const sinLat = Math.sin(latRad);
    const cosLat = Math.cos(latRad);
    const tanLat = Math.tan(latRad);

    const N = a / Math.sqrt(1.0 - eccSq * sinLat * sinLat);
    const T = tanLat * tanLat;
    const C = eccPrimeSq * cosLat * cosLat;
    const A = cosLat * (lonRad - lonOriginRad);

    const M =
      a *
      ((1 - eccSq / 4 - (3 * eccSq * eccSq) / 64 - (5 * eccSq * eccSq * eccSq) / 256) * latRad -
        ((3 * eccSq) / 8 + (3 * eccSq * eccSq) / 32 + (45 * eccSq * eccSq * eccSq) / 1024) * Math.sin(2 * latRad) +
        ((15 * eccSq * eccSq) / 256 + (45 * eccSq * eccSq * eccSq) / 1024) * Math.sin(4 * latRad));

    const easting =
      k0 *
        N *
        (A +
          ((1 - T + C) * Math.pow(A, 3)) / 6 +
          ((5 - 18 * T + T * T + 72 * C - 58 * eccPrimeSq) * Math.pow(A, 5)) / 120) +
      500000.0;

    let northing =
      k0 *
      (M +
        N *
          tanLat *
          ((A * A) / 2 +
            ((5 - T + 9 * C + 4 * C * C) * Math.pow(A, 4)) / 24 +
            ((61 - 58 * T + T * T + 600 * C - 330 * eccPrimeSq) * Math.pow(A, 6)) / 720));

    if (isSouth) northing += 10000000.0;
    return { x: easting, y: northing };
  }

  function getActiveMetricFields() {
    return state.config?.commodity?.fields || [];
  }

  function getPrimaryMetricField() {
    const fields = getActiveMetricFields();
    if (!fields.length) return null;
    const pk = state.config?.commodity?.primary_metric;
    return fields.find((f) => f.key === pk) || fields[0];
  }

  function formatMetricVal(field, val) {
    if (val === null || val === undefined || Number.isNaN(Number(val))) return "-";
    const dec = field?.decimals ?? 2;
    const unit = field?.unit ? (field.unit === "%" ? "%" : ` ${field.unit}`) : "";
    return `${formatNum(val, dec)}${unit}`;
  }

  function applySiteConfigToUI() {
    const cfg = state.config;
    if (!cfg) return;

    if (Array.isArray(cfg.map_center) && cfg.map_center.length === 2) {
      DEFAULT_CENTER = cfg.map_center;
    }
    if (typeof cfg.map_zoom === "number" && !Number.isNaN(cfg.map_zoom)) {
      DEFAULT_ZOOM = cfg.map_zoom;
    }

    // Apply module visibility
    const enabled = new Set(cfg.modules || ["points", "geotech", "ortho", "dem", "vector"]);
    document.querySelectorAll("[data-module]").forEach((el) => {
      const mod = el.dataset.module;
      if (mod && !enabled.has(mod)) {
        el.classList.add("hidden");
        el.setAttribute("data-module-disabled", "true");
      }
    });
    if (cfg.default_view_mode) {
      state.viewMode = cfg.default_view_mode;
    }

    // Configure commodity-specific filters, KPIs, and color modes
    const fields = getActiveMetricFields();
    const hasMetrics = fields.length > 0;
    const primary = getPrimaryMetricField();

    $("kpiAssayWrap")?.classList.toggle("hidden", !hasMetrics);
    $("kpiPrimaryMetricWrap")?.classList.toggle("hidden", !primary);
    $("assayStatusFilterWrap")?.classList.toggle("hidden", !hasMetrics);
    $("primaryMetricFilterWrap")?.classList.toggle("hidden", !primary);
    document.querySelectorAll("[data-requires-metrics='true']").forEach((el) => {
      el.classList.toggle("hidden", !hasMetrics);
    });

    if (hasMetrics) {
      const lbls = fields.map((f) => f.label).join(", ");
      const optFilled = $("optAssayFilled");
      if (optFilled) optFilled.textContent = `Sudah Ada Data (${lbls})`;
      const surveySub = $("surveyDropzoneSub");
      if (surveySub) {
        surveySub.innerHTML =
          `Kolom wajib: <code>X, Y, ID</code> (plus <code>Z, Lokasi, Contractor, Tanggal</code> &amp; opsional <code>${escapeHtml(lbls)}</code>). Baris duplikat tidak menimpa kadar yang sudah ada.`;
      }
      const assaySub = $("assayDropzoneSub");
      if (assaySub) {
        assaySub.innerHTML =
          `Menerima file ringkas Lab (<code>ID, ${escapeHtml(lbls)}</code>) maupun file lengkap hasil <em>Unduh CSV</em>. Baris kosong otomatis dilewati dan <strong>tidak pernah menghapus</strong> data lama.`;
      }
    }

    if (primary) {
      const unitTxt = primary.unit ? ` (${primary.unit})` : "";
      if ($("kpiPrimaryMetricLabel")) $("kpiPrimaryMetricLabel").textContent = primary.label;
      if ($("lblPrimaryMetricMin")) $("lblPrimaryMetricMin").textContent = `${primary.label} Min${unitTxt}`;
      if ($("lblPrimaryMetricMax")) $("lblPrimaryMetricMax").textContent = `${primary.label} Maks${unitTxt}`;
      const stepVal = primary.step ?? 0.05;
      if ($("filterNiMin")) $("filterNiMin").step = String(stepVal);
      if ($("filterNiMax")) $("filterNiMax").step = String(stepVal);
    }

    // Populate colorModeSelect dynamically
    const colorSel = $("colorModeSelect");
    if (colorSel) {
      const prev = colorSel.value;
      colorSel.replaceChildren();
      const addOpt = (val, txt) => {
        const o = document.createElement("option");
        o.value = val;
        o.textContent = txt;
        colorSel.appendChild(o);
      };
      addOpt("elevation", "Elevasi Z (Gradasi mdpl)");
      fields.forEach((f) => {
        const u = f.unit ? ` (${f.unit})` : "";
        const suffix = f.color_mode === "step" && f.classes?.length ? ` — ${f.classes.length} Kelas` : "";
        addOpt(f.key, `${f.label}${u}${suffix}`);
      });
      if (hasMetrics) {
        addOpt("assay_status", "Status Data Lab (Ada vs Kosong)");
      }
      addOpt("contractor", "Berdasarkan Kontraktor");
      addOpt("lokasi", "Berdasarkan Lokasi / Area");
      if (Array.from(colorSel.options).some((o) => o.value === prev)) {
        colorSel.value = prev;
      } else {
        colorSel.value = "elevation";
      }
    }
  }

  function setLoading(visible, text = "Memuat titik koordinat X, Y, Z...") {
    const el = $("mapLoading");
    $("mapLoadingText").textContent = text;
    el.classList.toggle("hidden", !visible);
  }

  // ── MAP INITIALIZATION (WebGL up to Zoom 22) ──────────────────────────────
  function buildInitialStyle() {
    const bm = BASEMAPS.google_sat;
    return {
      version: 8,
      glyphs: `${window.location.origin}/api/glyphs/{fontstack}/{range}.pbf`,
      sources: {
        basemap: {
          type: "raster",
          tiles: bm.tiles,
          tileSize: 256,
          maxzoom: bm.maxzoom,
          attribution: bm.attribution,
        },
        "survey-points": {
          type: "geojson",
          data: { type: "FeatureCollection", features: [] },
        },
        "geotech-stakes": {
          type: "geojson",
          data: { type: "FeatureCollection", features: [] },
        },
      },
      layers: [
        {
          id: "basemap-layer",
          type: "raster",
          source: "basemap",
          minzoom: 0,
          maxzoom: 23,
        },
        {
          id: "survey-circles",
          type: "circle",
          source: "survey-points",
          paint: {
            "circle-radius": [
              "interpolate", ["linear"], ["zoom"],
              11, 2.5,
              15, 5.5,
              19, 8.0,
              22, 10.5
            ],
            "circle-color": "#0284c7",
            "circle-stroke-width": [
              "interpolate", ["linear"], ["zoom"],
              12, 0.5,
              16, 1.3
            ],
            "circle-stroke-color": "#ffffff",
            "circle-opacity": 0.94,
          },
        },
        {
          id: "survey-labels",
          type: "symbol",
          source: "survey-points",
          minzoom: 14.2,
          layout: {
            "text-field": ["get", "fid"],
            "text-font": ["Noto Sans Bold"],
            "text-size": [
              "interpolate", ["linear"], ["zoom"],
              14.2, 10,
              18, 12,
              21, 13.5
            ],
            "text-offset": [0, 1.05],
            "text-anchor": "top",
            "text-optional": true,
            "text-padding": 2,
          },
          paint: {
            "text-color": "#ffffff",
            "text-halo-color": "rgba(15, 23, 42, 0.94)",
            "text-halo-width": 1.8,
          },
        },
        {
          id: "geotech-markers",
          type: "symbol",
          source: "geotech-stakes",
          layout: {
            visibility: "none",
            "icon-image": ["concat", "geo-triangle-", ["get", "status_key"]],
            "icon-size": [
              "interpolate", ["linear"], ["zoom"],
              10, 0.52,
              14, 0.72,
              18, 0.92,
              21, 1.08
            ],
            "icon-allow-overlap": true,
            "icon-ignore-placement": true,
          },
        },
        {
          id: "geotech-labels",
          type: "symbol",
          source: "geotech-stakes",
          minzoom: 11.5,
          layout: {
            visibility: "none",
            "text-field": ["get", "stake_name"],
            "text-font": ["Noto Sans Bold"],
            "text-size": [
              "interpolate", ["linear"], ["zoom"],
              11.5, 10.5,
              16, 12.5,
              20, 14
            ],
            "text-offset": [0, 1.35],
            "text-anchor": "top",
            "text-allow-overlap": false,
            "text-padding": 3,
          },
          paint: {
            "text-color": "#fef08a",
            "text-halo-color": "rgba(15, 23, 42, 0.96)",
            "text-halo-width": 2.0,
          },
        },
      ],
    };
  }


  function initMap() {
    const map = new maplibregl.Map({
      container: "mapCanvas",
      style: buildInitialStyle(),
      center: DEFAULT_CENTER,
      zoom: DEFAULT_ZOOM,
      maxZoom: 22,
      minZoom: 4,
      attributionControl: true,
    });

    map.addControl(new maplibregl.NavigationControl({ visualizePitch: true }), "top-right");
    map.addControl(new maplibregl.ScaleControl({ maxWidth: 120, unit: "metric" }), "bottom-right");

    map.on("load", () => {
      state.mapReady = true;
      SC.registerGeotechIcons(map);
      SC.registerVectorIcons?.(map);
      map.on("mouseenter", "survey-circles", () => {
        map.getCanvas().style.cursor = "pointer";
      });
      map.on("mouseleave", "survey-circles", () => {
        map.getCanvas().style.cursor = "";
      });
      map.on("mouseenter", "geotech-markers", () => {
        map.getCanvas().style.cursor = "pointer";
      });
      map.on("mouseleave", "geotech-markers", () => {
        map.getCanvas().style.cursor = "";
      });
      if (state.pointsData) {
        renderPointsToMap(state.pointsData, state.viewMode === "sc");
      }
      if (state.geotechStakes.length) {
        SC.renderGeotechStakesToMap();
      }
      SC.setDashboardViewMode(state.viewMode, false);
    });

    map.on("mousemove", (e) => {
      const { lat, lng } = e.lngLat;
      const epsg = state.config?.utm_epsg || 32751;
      const utmLabel = state.config?.utm_label || "UTM 51S";
      const utm = latLonToUtm(lat, lng, epsg);
      $("coordUtmText").textContent = `${utmLabel}: X ${utm.x.toFixed(2)} , Y ${utm.y.toFixed(2)}`;
      $("coordWgsText").textContent = `Lat/Lon: ${lat.toFixed(6)}, ${lng.toFixed(6)}`;
      $("coordZoomText").textContent = `Zoom: ${map.getZoom().toFixed(1)}`;
    });

    map.on("zoomend", () => {
      $("coordZoomText").textContent = `Zoom: ${map.getZoom().toFixed(1)}`;
    });

    map.on("click", "geotech-markers", (e) => {
      if (state.demToolMode) return;
      if (!e.features || !e.features.length) return;
      const feat = e.features[0];
      const sid = Number(feat.properties.id);
      const coords = feat.geometry.coordinates.slice();
      SC.openGeotechStake(sid, coords);
    });

    map.on("click", "survey-circles", (e) => {
      if (state.demToolMode) return;
      if (!e.features || !e.features.length) return;
      const geoHits = map.queryRenderedFeatures(e.point, { layers: ["geotech-markers"] });
      if (geoHits && geoHits.length) return;
      showPointPopup(e.features[0]);
    });

    map.on("click", (e) => {
      if (!state.demToolMode) return;
      SC.handleDemMapClick?.(e);
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && state.demToolMode) {
        SC.setDemToolMode?.(null);
      }
    });

    state.map = map;
  }

  function showPointPopup(feature) {
    const p = feature.properties;
    const coords = feature.geometry.coordinates.slice();
    const zDisplay = p.has_z ? `${Number(p.z).toFixed(3)} mdpl` : "Tidak ada (NULL)";
    const fields = getActiveMetricFields();

    const copyParts = [
      p.fid,
      `X=${Number(p.x).toFixed(3)}`,
      `Y=${Number(p.y).toFixed(3)}`,
      `Z=${p.has_z ? Number(p.z).toFixed(3) : "-"}`,
    ];
    fields.forEach((f) => {
      if (p[`has_${f.key}`]) {
        const u = f.unit ? (f.unit === "%" ? "%" : ` ${f.unit}`) : "";
        copyParts.push(`${f.label}=${Number(p[f.key]).toFixed(f.decimals ?? 2)}${u}`);
      }
    });
    const copyStr = copyParts.filter(Boolean).join("\t");

    let assayHtml = "";
    if (fields.length > 0) {
      if (p.has_assay) {
        const cells = fields
          .map((f) => {
            const valTxt = p[`has_${f.key}`] ? formatMetricVal(f, p[f.key]) : "-";
            return `<div class="popup-assay-cell"><span>${escapeHtml(f.label)}</span><strong>${escapeHtml(valTxt)}</strong></div>`;
          })
          .join("");
        assayHtml = `
          <div class="popup-assay-wrap">
            <div class="popup-assay-title">Data Kualitas / Kadar Lab</div>
            <div class="popup-assay-grid">${cells}</div>
          </div>`;
      } else {
        const lblList = fields.map((f) => f.label).join(", ");
        assayHtml = `
          <div class="popup-assay-wrap">
            <div class="popup-assay-empty">Data Lab (${escapeHtml(lblList)}): Belum tersedia</div>
          </div>`;
      }
    }

    const isAdmin = state.user.logged_in && state.user.role === "admin";
    const editLocHtml =
      isAdmin && p.id
        ? `
        <div class="popup-edit-row">
          <input id="popupEditLokInput" type="text" value="${escapeHtml(p.lok)}" list="adminLocDatalist" aria-label="Edit Lokasi Titik" />
          <button type="button" class="btn btn-primary btn-xs" id="btnPopupSaveLok">Simpan Lokasi</button>
        </div>`
        : "";

    const html = `
      <div class="popup-head">
        <span class="popup-id">${escapeHtml(p.fid)}</span>
        <span class="popup-badge">${escapeHtml(p.con)}</span>
      </div>
      <table class="popup-table">
        <tr><td>Lokasi</td><td id="popupLokText">${escapeHtml(p.lok)}</td></tr>
        <tr><td>X (Easting)</td><td>${formatNum(p.x, 3)} m</td></tr>
        <tr><td>Y (Northing)</td><td>${formatNum(p.y, 3)} m</td></tr>
        <tr><td>Z (Elevasi)</td><td>${escapeHtml(zDisplay)}</td></tr>
        <tr><td>Tanggal</td><td>${escapeHtml(formatIndoDate(p.dt))}</td></tr>
        <tr><td>Lat, Lon</td><td>${coords[1].toFixed(6)}, ${coords[0].toFixed(6)}</td></tr>
      </table>
      ${assayHtml}
      ${editLocHtml}
      <button type="button" class="btn btn-outline btn-xs popup-copy-btn" id="btnCopyCoordPopup">
        Salin Koordinat &amp; Kadar
      </button>
    `;

    if (state.popup) state.popup.remove();
    state.popup = new maplibregl.Popup({ closeButton: true, maxWidth: "320px" })
      .setLngLat(coords)
      .setHTML(html)
      .addTo(state.map);

    setTimeout(() => {
      const btn = $("btnCopyCoordPopup");
      if (btn) {
        btn.addEventListener("click", async () => {
          const ok = await copyTextSafe(copyStr);
          btn.textContent = ok ? "Tersalin!" : "Gagal menyalin";
        });
      }
      const saveBtn = $("btnPopupSaveLok");
      if (saveBtn) {
        saveBtn.addEventListener("click", async () => {
          const newLok = $("popupEditLokInput").value.trim().toUpperCase();
          if (!newLok) return;
          saveBtn.disabled = true;
          saveBtn.textContent = "Menyimpan...";
          try {
            const res = await fetch(`/api/points/${p.id}/lokasi`, {
              method: "PATCH",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ lokasi: newLok }),
            });
            const data = await res.json();
            if (res.ok) {
              $("popupLokText").textContent = data.lokasi;
              saveBtn.textContent = "Tersimpan!";
              await fetchFilterMetadata();
              await fetchAndRenderPoints(false);
            } else {
              alert(data.error || "Gagal mengubah lokasi.");
              saveBtn.textContent = "Simpan Lokasi";
            }
          } finally {
            saveBtn.disabled = false;
          }
        });
      }
    }, 30);
  }

  // ── DATA FETCHING & COMPACT COLUMNAR UNPACKING ────────────────────────────
  function buildFilterQueryParams() {
    const params = new URLSearchParams();
    const idVal = $("filterIdInput").value.trim();
    if (idVal) params.set("id", idVal);

    if (state.selectedContractors.size > 0) {
      params.set("contractor", Array.from(state.selectedContractors).join(","));
    }

    if (state.selectedLokasi.size > 0 && state.meta && state.selectedLokasi.size < state.meta.lokasi.length) {
      params.set("lokasi", Array.from(state.selectedLokasi).join(","));
    }

    const monthVal = $("filterMonthSelect").value;
    const dFrom = $("filterDateFrom").value;
    const dTo = $("filterDateTo").value;

    if (monthVal) {
      params.set("month", monthVal);
    } else {
      if (dFrom) params.set("date_from", dFrom);
      if (dTo) params.set("date_to", dTo);
    }

    const assayStatus = $("filterAssayStatus").value;
    if (assayStatus) params.set("assay_status", assayStatus);

    const primary = getPrimaryMetricField();
    const mMin = $("filterNiMin").value.trim();
    const mMax = $("filterNiMax").value.trim();
    if (primary) {
      if (mMin !== "") {
        params.set("metric_key", primary.key);
        params.set("metric_min", mMin);
        if (primary.key === "ni") params.set("ni_min", mMin);
      }
      if (mMax !== "") {
        params.set("metric_key", primary.key);
        params.set("metric_max", mMax);
        if (primary.key === "ni") params.set("ni_max", mMax);
      }
    }

    return params;
  }

  async function fetchFilterMetadata() {
    const res = await fetch("/api/filters");
    const meta = await res.json();
    state.meta = meta;

    const utmLabel = state.config?.utm_label || "UTM 51S";
    const hasMetrics = getActiveMetricFields().length > 0;
    const assayPart = hasMetrics ? ` (${formatNum(meta.assay_points || 0)} berkadar)` : "";
    $("topbarSummary").textContent =
      `${formatNum(meta.total_points)} Titik${assayPart} • ${utmLabel} • ${meta.min_date_indo} – ${meta.max_date_indo}`;

    renderContractorChips(meta.contractors || []);
    renderLokasiChecklist(meta.lokasi || []);
    renderMonthDropdown(meta.months || []);
    const dl = $("adminLocDatalist");
    if (dl) {
      dl.innerHTML = (meta.lokasi || [])
        .map((l) => `<option value="${escapeHtml(l.value)}"></option>`)
        .join("");
    }
  }

  async function fetchAndRenderPoints(fitBounds = false) {
    setLoading(true, "Memuat & memfilter titik koordinat...");
    try {
      const params = buildFilterQueryParams();
      const qs = params.toString();
      const hasAnyFilter = qs.length > 0;
      $("btnResetFilters").classList.toggle("hidden", !hasAnyFilter);

      const res = await fetch(`/api/points${qs ? "?" + qs : ""}`);
      const payload = await res.json();
      state.pointsData = payload;

      updateKpiCards(payload);
      if (state.mapReady) {
        renderPointsToMap(payload, fitBounds);
      }
    } catch (err) {
      console.error("Failed loading points:", err);
    } finally {
      setLoading(false);
    }
  }

  function updateKpiCards(payload) {
    const st = payload.stats || {};
    const primary = getPrimaryMetricField();
    $("kpiCount").textContent = formatNum(payload.count);
    $("kpiAssayCount").textContent = formatNum(st.assay_count ?? 0);
    if (primary) {
      const pAvg = st.primary_metric_avg ?? (primary.key === "ni" ? st.ni_avg : null);
      $("kpiNiAvg").textContent = pAvg !== null && pAvg !== undefined ? formatMetricVal(primary, pAvg) : "-";
    } else {
      $("kpiNiAvg").textContent = "-";
    }
    $("kpiZRange").textContent =
      st.z_min !== null && st.z_min !== undefined && st.z_max !== null && st.z_max !== undefined
        ? `${formatNum(st.z_min, 0)} – ${formatNum(st.z_max, 0)}`
        : "-";
  }

  function unpackCompactToGeoJSON(payload) {
    const lokDict = payload.lokasi_dict || [];
    const conDict = payload.contractor_dict || [];
    const rows = payload.rows || [];
    const fields = getActiveMetricFields();
    const features = new Array(rows.length);

    for (let i = 0; i < rows.length; i++) {
      const r = rows[i];
      // [id, lon, lat, x, y, z, fid, lok_idx, con_idx, dt, ni, fe, mgo, sio2, co, metrics_dict]
      const hasZ = r[5] !== null && r[5] !== undefined;
      const mDict = (r.length > 15 && r[15] && typeof r[15] === "object") ? r[15] : {};
      const props = {
        id: r[0],
        x: r[3],
        y: r[4],
        z: hasZ ? r[5] : -9999,
        has_z: hasZ,
        fid: r[6],
        lok: lokDict[r[7]] || "-",
        con: conDict[r[8]] || "-",
        dt: r[9] || "",
      };

      // Populate legacy nickel props + all active commodity fields
      const legacyVals = { ni: r[10], fe: r[11], mgo: r[12], sio2: r[13], co: r[14] };
      let anyAssay = false;
      const seenKeys = new Set();
      fields.forEach((f) => {
        const k = f.key;
        seenKeys.add(k);
        const v = mDict[k] !== undefined ? mDict[k] : legacyVals[k];
        const hasV = v !== null && v !== undefined;
        props[k] = hasV ? Number(v) : -9999;
        props[`has_${k}`] = hasV;
        if (hasV) anyAssay = true;
      });
      Object.entries(legacyVals).forEach(([k, v]) => {
        if (seenKeys.has(k)) return;
        const val = mDict[k] !== undefined ? mDict[k] : v;
        const hasV = val !== null && val !== undefined;
        props[k] = hasV ? Number(val) : -9999;
        props[`has_${k}`] = hasV;
        if (hasV) anyAssay = true;
      });
      props.has_assay = anyAssay;

      features[i] = {
        type: "Feature",
        geometry: {
          type: "Point",
          coordinates: [r[1], r[2]],
        },
        properties: props,
      };
    }
    return { type: "FeatureCollection", features };
  }

  function renderPointsToMap(payload, fitBounds = false) {
    const src = state.map.getSource("survey-points");
    if (!src) return;
    const geojson = unpackCompactToGeoJSON(payload);
    src.setData(geojson);

    applyColorMode();
    applyLabelMode();

    if (fitBounds && payload.bbox && payload.count > 0) {
      const [minLon, minLat, maxLon, maxLat] = payload.bbox;
      if (Math.abs(maxLon - minLon) < 0.0001 && Math.abs(maxLat - minLat) < 0.0001) {
        state.map.flyTo({ center: [minLon, minLat], zoom: 19 });
      } else {
        state.map.fitBounds(
          [[minLon, minLat], [maxLon, maxLat]],
          { padding: 52, maxZoom: 18.5, duration: 750 }
        );
      }
    }
  }

  // ── STYLING CONTROLS (BASEMAP, COLOR RAMP, LABELS, SIZE) ──────────────────
  function applyBasemap(bmKey) {
    const bm = BASEMAPS[bmKey] || BASEMAPS.satellite;
    if (!state.map || !state.mapReady) return;

    const existing = state.map.getSource("basemap");
    if (existing) {
      if (state.map.getLayer("basemap-layer")) {
        state.map.removeLayer("basemap-layer");
      }
      state.map.removeSource("basemap");
    }

    state.map.addSource("basemap", {
      type: "raster",
      tiles: bm.tiles,
      tileSize: 256,
      maxzoom: bm.maxzoom,
      attribution: bm.attribution,
    });

    const beforeLayer = state.map.getLayer("ortho-raster-layer") ? "ortho-raster-layer" : "survey-circles";
    state.map.addLayer(
      {
        id: "basemap-layer",
        type: "raster",
        source: "basemap",
        minzoom: 0,
        maxzoom: 23,
      },
      beforeLayer
    );

    // Adjust label text contrast for light vs dark/satellite basemap
    if (bm.darkText && !state.map.getLayer("ortho-raster-layer")) {
      state.map.setPaintProperty("survey-labels", "text-color", "#0f172a");
      state.map.setPaintProperty("survey-labels", "text-halo-color", "rgba(255, 255, 255, 0.95)");
    } else {
      state.map.setPaintProperty("survey-labels", "text-color", "#ffffff");
      state.map.setPaintProperty("survey-labels", "text-halo-color", "rgba(15, 23, 42, 0.92)");
    }
  }

  function applyColorMode() {
    if (!state.mapReady || !state.pointsData) return;
    const mode = $("colorModeSelect").value;
    const stats = state.pointsData.stats || {};

    const metricField = getActiveMetricFields().find((f) => f.key === mode);
    if (mode === "elevation") {
      const zMin = stats.z_min ?? 40;
      const zMax = stats.z_max ?? 260;
      const span = Math.max(zMax - zMin, 1);
      const zTop = zMin + span;
      const s1 = zMin + span * 0.2;
      const s2 = zMin + span * 0.4;
      const s3 = zMin + span * 0.6;
      const s4 = zMin + span * 0.8;

      state.map.setPaintProperty("survey-circles", "circle-color", [
        "case",
        ["!", ["get", "has_z"]],
        "#94a3b8",
        [
          "interpolate",
          ["linear"],
          ["get", "z"],
          zMin, "#2563eb",
          s1, "#06b6d4",
          s2, "#22c55e",
          s3, "#eab308",
          s4, "#f97316",
          zTop, "#dc2626",
        ],
      ]);

      $("legendTitle").textContent = "Elevasi Z (mdpl)";
      $("legendBody").innerHTML = `
        <div class="legend-ramp"></div>
        <div class="legend-ramp-labels">
          <span>${formatNum(zMin, 1)} m</span>
          <span>${formatNum((zMin + zMax) / 2, 1)} m</span>
          <span>${formatNum(zMax, 1)} m</span>
        </div>
      `;
    } else if (metricField && metricField.color_mode === "step" && Array.isArray(metricField.classes) && metricField.classes.length) {
      const classes = metricField.classes;
      const stepExpr = ["step", ["get", metricField.key], classes[0].color || "#3b82f6"];
      for (let ci = 1; ci < classes.length; ci++) {
        if (classes[ci].min !== undefined && classes[ci].min !== null) {
          stepExpr.push(Number(classes[ci].min), classes[ci].color || "#22c55e");
        }
      }
      state.map.setPaintProperty("survey-circles", "circle-color", [
        "case",
        ["!", ["get", `has_${metricField.key}`]],
        "#94a3b8",
        stepExpr,
      ]);
      const uTxt = metricField.unit ? ` (${metricField.unit})` : "";
      $("legendTitle").textContent = `Klasifikasi ${metricField.label}${uTxt}`;
      const catHtml = classes
        .toReversed()
        .map(
          (cl) =>
            `<div class="legend-cat-item"><span class="legend-swatch" style="background:${escapeHtml(cl.color || "#3b82f6")}"></span><span>${escapeHtml(cl.label || "")}</span></div>`
        )
        .join("");
      $("legendBody").innerHTML = `
        <div class="legend-cat-list">
          ${catHtml}
          <div class="legend-cat-item"><span class="legend-swatch" style="background:#94a3b8"></span><span>Belum Ada Hasil Lab</span></div>
        </div>
      `;
    } else if (metricField) {
      const mStat = stats.metric_stats?.[metricField.key] || {};
      const minVal = mStat.min ?? stats[`${mode}_min`] ?? 0;
      const maxVal = mStat.max ?? stats[`${mode}_max`] ?? (mode === "co" ? 0.5 : 50);
      const span = Math.max(maxVal - minVal, metricField.step ?? 0.1);
      const topVal = minVal + span;

      state.map.setPaintProperty("survey-circles", "circle-color", [
        "case",
        ["!", ["get", `has_${metricField.key}`]],
        "#94a3b8",
        [
          "interpolate",
          ["linear"],
          ["get", metricField.key],
          minVal, "#2563eb",
          minVal + span * 0.25, "#06b6d4",
          minVal + span * 0.5, "#22c55e",
          minVal + span * 0.75, "#f59e0b",
          topVal, "#dc2626",
        ],
      ]);

      const uTxt = metricField.unit ? ` (${metricField.unit})` : "";
      const uSuf = metricField.unit ? (metricField.unit === "%" ? "%" : ` ${metricField.unit}`) : "";
      const dec = metricField.decimals === 0 ? 0 : 1;
      $("legendTitle").textContent = `${metricField.label}${uTxt}`;
      $("legendBody").innerHTML = `
        <div class="legend-ramp"></div>
        <div class="legend-ramp-labels">
          <span>${formatNum(minVal, dec)}${escapeHtml(uSuf)}</span>
          <span>${formatNum((minVal + maxVal) / 2, dec)}${escapeHtml(uSuf)}</span>
          <span>${formatNum(maxVal, dec)}${escapeHtml(uSuf)}</span>
        </div>
      `;
    } else if (mode === "assay_status") {
      state.map.setPaintProperty("survey-circles", "circle-color", [
        "case",
        ["get", "has_assay"],
        "#22c55e",
        "#94a3b8",
      ]);
      $("legendTitle").textContent = "Status Data Kadar Lab";
      $("legendBody").innerHTML = `
        <div class="legend-cat-list">
          <div class="legend-cat-item"><span class="legend-swatch" style="background:#22c55e"></span><span>Sudah Ada Data (${formatNum(stats.assay_count ?? 0)})</span></div>
          <div class="legend-cat-item"><span class="legend-swatch" style="background:#94a3b8"></span><span>Belum Ada Hasil Lab (${formatNum((state.pointsData.count || 0) - (stats.assay_count ?? 0))})</span></div>
        </div>
      `;
    } else if (mode === "contractor") {
      const cons = state.pointsData.contractor_dict || [];
      const matchExpr = ["match", ["get", "con"]];
      const legendItems = [];

      cons.forEach((c, idx) => {
        const color = hashColorForName(c, idx);
        matchExpr.push(c, color);
        legendItems.push(`<div class="legend-cat-item"><span class="legend-swatch" style="background:${color}"></span><span>${escapeHtml(c)}</span></div>`);
      });
      matchExpr.push("#0284c7");

      state.map.setPaintProperty("survey-circles", "circle-color", cons.length ? matchExpr : "#0284c7");
      $("legendTitle").textContent = "Kontraktor";
      $("legendBody").innerHTML = `<div class="legend-cat-list">${legendItems.join("") || "-"}</div>`;
    } else {
      const loks = state.pointsData.lokasi_dict || [];
      const matchExpr = ["match", ["get", "lok"]];
      const legendItems = [];

      loks.forEach((l, idx) => {
        const color = FALLBACK_PALETTE[idx % FALLBACK_PALETTE.length];
        matchExpr.push(l, color);
        legendItems.push(`<div class="legend-cat-item"><span class="legend-swatch" style="background:${color}"></span><span>${escapeHtml(l)}</span></div>`);
      });
      matchExpr.push("#0284c7");

      state.map.setPaintProperty("survey-circles", "circle-color", loks.length ? matchExpr : "#0284c7");
      $("legendTitle").textContent = `Lokasi (${loks.length})`;
      $("legendBody").innerHTML = `<div class="legend-cat-list">${legendItems.join("") || "-"}</div>`;
    }
  }

  function applyLabelMode() {
    if (!state.mapReady) return;
    if (state.viewMode !== "sc") {
      state.map.setLayoutProperty("survey-labels", "visibility", "none");
      return;
    }
    const mode = $("labelModeSelect").value;
    if (mode === "off") {
      state.map.setLayoutProperty("survey-labels", "visibility", "none");
    } else if (mode === "all") {
      state.map.setLayoutProperty("survey-labels", "visibility", "visible");
      state.map.setLayerZoomRange("survey-labels", 15.5, 24);
      state.map.setLayoutProperty("survey-labels", "text-allow-overlap", true);
      state.map.setLayoutProperty("survey-labels", "text-ignore-placement", true);
    } else {
      state.map.setLayoutProperty("survey-labels", "visibility", "visible");
      state.map.setLayerZoomRange("survey-labels", 14.2, 24);
      state.map.setLayoutProperty("survey-labels", "text-allow-overlap", false);
      state.map.setLayoutProperty("survey-labels", "text-ignore-placement", false);
    }
  }

  function applyPointSize(basePx) {
    if (!state.mapReady) return;
    const r = Number(basePx);
    state.map.setPaintProperty("survey-circles", "circle-radius", [
      "interpolate", ["linear"], ["zoom"],
      11, Math.max(1.8, r * 0.45),
      15, r,
      19, r * 1.45,
      22, r * 1.9
    ]);
  }

  // ── FILTER SIDEBAR RENDERERS ──────────────────────────────────────────────
  function renderContractorChips(contractors) {
    const wrap = $("contractorChips");
    wrap.replaceChildren();
    contractors.forEach((item) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chip" + (state.selectedContractors.has(item.value) ? " active" : "");
      btn.textContent = `${item.value} (${formatNum(item.count)})`;
      btn.addEventListener("click", () => {
        if (state.selectedContractors.has(item.value)) {
          state.selectedContractors.delete(item.value);
          btn.classList.remove("active");
        } else {
          state.selectedContractors.add(item.value);
          btn.classList.add("active");
        }
        $("contractorSelectedInfo").textContent =
          state.selectedContractors.size > 0 ? `${state.selectedContractors.size} dipilih` : "Semua";
        fetchAndRenderPoints(false);
      });
      wrap.appendChild(btn);
    });
  }

  function renderLokasiChecklist(lokasiList) {
    const box = $("lokasiChecklist");
    const filterTxt = $("lokasiSearchInput").value.trim().toUpperCase();
    box.replaceChildren();

    lokasiList
      .filter((item) => !filterTxt || item.value.includes(filterTxt))
      .forEach((item) => {
        const lbl = document.createElement("label");
        lbl.className = "check-row";
        const checked = state.selectedLokasi.has(item.value) ? "checked" : "";
        lbl.innerHTML = `
          <span class="check-left">
            <input type="checkbox" value="${escapeHtml(item.value)}" ${checked} />
            <span>${escapeHtml(item.value)}</span>
          </span>
          <span class="check-count">${formatNum(item.count)}</span>
        `;
        const cb = lbl.querySelector("input");
        cb.addEventListener("change", () => {
          if (cb.checked) {
            state.selectedLokasi.add(item.value);
          } else {
            state.selectedLokasi.delete(item.value);
          }
          $("btnClearLokasi").classList.toggle("hidden", state.selectedLokasi.size === 0);
        });
        box.appendChild(lbl);
      });
  }

  function renderMonthDropdown(months) {
    const sel = $("filterMonthSelect");
    const current = sel.value;
    sel.innerHTML = `<option value="">-- Semua Bulan --</option>`;
    months.forEach((m) => {
      const [yr, mo] = m.ym.split("-");
      const label = `${INDO_MONTHS[parseInt(mo, 10)] || mo} ${yr} (${formatNum(m.count)} titik)`;
      const opt = document.createElement("option");
      opt.value = m.ym;
      opt.textContent = label;
      sel.appendChild(opt);
    });
    if (current) sel.value = current;
  }

  function resetAllFilters() {
    $("filterIdInput").value = "";
    $("filterMonthSelect").value = "";
    $("filterDateFrom").value = "";
    $("filterDateTo").value = "";
    $("filterAssayStatus").value = "";
    $("filterNiMin").value = "";
    $("filterNiMax").value = "";
    $("lokasiSearchInput").value = "";
    state.selectedContractors.clear();
    state.selectedLokasi.clear();
    $("contractorSelectedInfo").textContent = "Semua";
    $("btnClearLokasi").classList.add("hidden");
    if (state.meta) {
      renderContractorChips(state.meta.contractors || []);
      renderLokasiChecklist(state.meta.lokasi || []);
    }
    fetchAndRenderPoints(true);
  }


  // ── QUICK SEARCH AUTOCOMPLETE ─────────────────────────────────────────────
  let searchTimer = null;
  function setupQuickSearch() {
    const input = $("quickSearchInput");
    const clearBtn = $("btnClearQuickSearch");
    const dd = $("quickSearchDropdown");
    const wrap = $("floatingSearchWrap");
    const toggleBtn = $("btnToggleSearch");
    const closeBtn = $("btnCloseFloatingSearch");

    const openFloatingSearch = () => {
      if (!wrap) return;
      wrap.classList.remove("hidden");
      toggleBtn?.setAttribute("aria-expanded", "true");
      toggleBtn?.classList.add("is-active");
      setTimeout(() => input?.focus(), 20);
    };

    const closeFloatingSearch = () => {
      if (!wrap) return;
      wrap.classList.add("hidden");
      dd?.classList.add("hidden");
      toggleBtn?.setAttribute("aria-expanded", "false");
      toggleBtn?.classList.remove("is-active");
    };

    toggleBtn?.addEventListener("click", (e) => {
      e.stopPropagation();
      if (wrap?.classList.contains("hidden")) {
        openFloatingSearch();
      } else {
        closeFloatingSearch();
      }
    });

    closeBtn?.addEventListener("click", () => {
      closeFloatingSearch();
    });

    input.addEventListener("input", () => {
      const q = input.value.trim();
      clearBtn.classList.toggle("hidden", !q);
      clearTimeout(searchTimer);
      if (!q) {
        dd.classList.add("hidden");
        return;
      }
      searchTimer = setTimeout(async () => {
        if (state.viewMode === "geotech") {
          const qUp = q.toUpperCase();
          const matches = state.geotechStakes
            .filter((s) => s.stake_name.includes(qUp) || s.area.includes(qUp))
            .slice(0, 15);
          if (!matches.length) {
            dd.innerHTML = `<div class="text-muted">Tidak ditemukan patok "${escapeHtml(q)}"</div>`;
            dd.classList.remove("hidden");
            return;
          }
          dd.innerHTML = matches
            .map(
              (st, i) => `
              <div class="search-item" data-geo-idx="${i}">
                <div>
                  <div class="search-item-id">${escapeHtml(st.stake_name)}</div>
                  <div class="search-item-meta">${escapeHtml(st.area)} • ${escapeHtml(st.status_category)} • ${escapeHtml(st.latest_date_indo)}</div>
                </div>
                <div class="search-item-meta">Harian: ${Number(st.r_daily_cm || 0).toFixed(3)} cm</div>
              </div>
            `
            )
            .join("");
          dd.classList.remove("hidden");
          dd.querySelectorAll("[data-geo-idx]").forEach((el) => {
            el.addEventListener("click", () => {
              const st = matches[Number(el.dataset.geoIdx)];
              closeFloatingSearch();
              state.map.flyTo({ center: [st.lon, st.lat], zoom: 18, duration: 850 });
              SC.openGeotechStake(st.id, [st.lon, st.lat]);
            });
          });
          return;
        }

        const res = await fetch(`/api/search?q=${encodeURIComponent(q)}&limit=15`);
        const data = await res.json();
        const items = data.results || [];
        if (!items.length) {
          dd.innerHTML = `<div class="text-muted">Tidak ditemukan titik dengan ID "${escapeHtml(q)}"</div>`;
          dd.classList.remove("hidden");
          return;
        }
        dd.innerHTML = items
          .map(
            (it, i) => `
            <div class="search-item" data-idx="${i}">
              <div>
                <div class="search-item-id">${escapeHtml(it.feature_id)}</div>
                <div class="search-item-meta">${escapeHtml(it.lokasi)} • ${escapeHtml(it.contractor)} • ${escapeHtml(it.date_indo)}</div>
              </div>
              <div class="search-item-meta">Z: ${it.z_elev !== null ? Number(it.z_elev).toFixed(2) + "m" : "-"}</div>
            </div>
          `
          )
          .join("");
        dd.classList.remove("hidden");

        dd.querySelectorAll(".search-item").forEach((el) => {
          el.addEventListener("click", () => {
            const pt = items[Number(el.dataset.idx)];
            closeFloatingSearch();
            state.map.flyTo({ center: [pt.lon, pt.lat], zoom: 19.5, duration: 850 });
            showPointPopup({
              geometry: { coordinates: [pt.lon, pt.lat] },
              properties: {
                id: pt.id,
                fid: pt.feature_id,
                lok: pt.lokasi,
                con: pt.contractor,
                x: pt.x_utm,
                y: pt.y_utm,
                z: pt.z_elev ?? -9999,
                has_z: pt.z_elev !== null && pt.z_elev !== undefined,
                dt: pt.survey_date || "",
                ni: pt.ni ?? -9999,
                fe: pt.fe ?? -9999,
                mgo: pt.mgo ?? -9999,
                sio2: pt.sio2 ?? -9999,
                co: pt.co ?? -9999,
                has_ni: pt.ni !== null && pt.ni !== undefined,
                has_fe: pt.fe !== null && pt.fe !== undefined,
                has_mgo: pt.mgo !== null && pt.mgo !== undefined,
                has_sio2: pt.sio2 !== null && pt.sio2 !== undefined,
                has_co: pt.co !== null && pt.co !== undefined,
                has_assay:
                  (pt.ni !== null && pt.ni !== undefined) ||
                  (pt.fe !== null && pt.fe !== undefined) ||
                  (pt.mgo !== null && pt.mgo !== undefined) ||
                  (pt.sio2 !== null && pt.sio2 !== undefined) ||
                  (pt.co !== null && pt.co !== undefined),
              },
            });
          });
        });
      }, 180);
    });

    clearBtn.addEventListener("click", () => {
      input.value = "";
      clearBtn.classList.add("hidden");
      dd.classList.add("hidden");
    });

    document.addEventListener("click", (e) => {
      if (!e.target.closest(".search-wrap") && !e.target.closest("#btnToggleSearch")) {
        closeFloatingSearch();
      }
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "/" && document.activeElement.tagName !== "INPUT" && document.activeElement.tagName !== "SELECT") {
        e.preventDefault();
        openFloatingSearch();
      } else if (e.key === "Escape" && wrap && !wrap.classList.contains("hidden")) {
        closeFloatingSearch();
      }
    });
  }


  // ── EVENT WIRING & STARTUP ────────────────────────────────────────────────
  function setupControls() {
    // Master HUD Triggers: Info KPI (i) & Gear Settings Cascade
    const kpiBtn = $("btnHudKpiToggle");
    const kpiDrawer = $("hudKpiDrawer");
    kpiBtn?.addEventListener("click", () => {
      const opening = kpiDrawer?.classList.contains("is-closed");
      kpiDrawer?.classList.toggle("is-closed", !opening);
      kpiBtn.classList.toggle("is-open", !!opening);
      kpiBtn.setAttribute("aria-expanded", opening ? "true" : "false");
    });

    const gearBtn = $("btnHudGearToggle");
    const gearChain = $("hudSettingsChain");
    gearBtn?.addEventListener("click", () => {
      const opening = gearChain?.classList.contains("is-chain-closed");
      if (!opening && gearChain) {
        gearChain.querySelectorAll(".hud-dock-item").forEach((sec) => {
          sec.classList.add("is-hud-closed");
          const ic = sec.querySelector(":scope > .section-head > .hud-dock-icon");
          if (ic) {
            ic.classList.remove("is-open");
            ic.setAttribute("aria-expanded", "false");
          }
        });
        gearChain.classList.remove("has-open-card");
      }
      gearChain?.classList.toggle("is-chain-closed", !opening);
      gearBtn.classList.toggle("is-open", !!opening);
      gearBtn.setAttribute("aria-expanded", opening ? "true" : "false");
    });

    // Floating HUD Icon Dock Cards (Expand / Collapse smoothly, shifting icons below)
    const hudMeta = {
      geotech: {
        tip: "Patok Monitoring Geotech",
        icon: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 3 21 19 3 19"/><line x1="12" y1="9" x2="12" y2="14"/><circle cx="12" cy="17" r="0.8" fill="currentColor"/></svg>`,
      },
      "sc-filter": {
        tip: "Filter Titik Sample Check",
        icon: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="22 3 2 3 10 12.46 10 19 14 21 14 12.46 22 3"/></svg>`,
      },
      ortho: {
        tip: "Layer Orthophoto (NAS)",
        icon: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/></svg>`,
      },
      dem: {
        tip: "Terrain / DEM LiDAR (NAS)",
        icon: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m8 3 4 8 5-5 5 15H2L8 3z"/></svg>`,
      },
      vector: {
        tip: "Layer Shapefile (SHP)",
        icon: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="3 7 9 4 15 7 21 4 21 17 15 20 9 17 3 20 3 7"/><line x1="9" y1="4" x2="9" y2="17"/><line x1="15" y1="7" x2="15" y2="20"/></svg>`,
      },
      basemap: {
        tip: "Basemap & Tampilan Peta",
        icon: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg>`,
      },
    };

    const syncChainScrollState = () => {
      if (!gearChain) return;
      const anyOpen = !!gearChain.querySelector(".hud-dock-item:not(.is-hud-closed):not(.hidden)");
      gearChain.classList.toggle("has-open-card", anyOpen);
    };

    document.querySelectorAll("section[data-collapsible]").forEach((sec) => {
      const key = sec.dataset.collapsible;
      const head = sec.querySelector(":scope > .section-head");
      const title = head?.querySelector(".section-title");
      if (!head || !title) return;

      const meta = hudMeta[key] || {
        tip: title.textContent.trim(),
        icon: `<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="9"/></svg>`,
      };

      sec.classList.add("hud-dock-item");

      // Move body elements (everything after .section-head) into .hud-card-body > .hud-card-body-inner
      const bodyWrap = document.createElement("div");
      bodyWrap.className = "hud-card-body";
      const bodyInner = document.createElement("div");
      bodyInner.className = "hud-card-body-inner";
      let sibling = head.nextSibling;
      while (sibling) {
        const next = sibling.nextSibling;
        bodyInner.appendChild(sibling);
        sibling = next;
      }
      bodyWrap.appendChild(bodyInner);
      sec.appendChild(bodyWrap);

      // Assimilated Icon Button placed directly inside .section-head (left of title, no 'x' button needed)
      const iconBtn = document.createElement("button");
      iconBtn.type = "button";
      iconBtn.className = "hud-dock-icon";
      iconBtn.dataset.tooltip = meta.tip;
      iconBtn.setAttribute("aria-label", meta.tip);
      iconBtn.innerHTML = `${meta.icon}<span class="hud-active-dot hidden" aria-hidden="true"></span>`;
      head.insertBefore(iconBtn, head.firstChild);

      // Use .is-hud-closed (avoids collision with legacy .panel-section.is-collapsed in style.css)
      const applyClosed = (closed) => {
        sec.classList.toggle("is-hud-closed", closed);
        iconBtn.classList.toggle("is-open", !closed);
        iconBtn.setAttribute("aria-expanded", closed ? "false" : "true");
        syncChainScrollState();
      };

      // Always start compact (all setting cards closed into 40x40 icons)
      applyClosed(true);

      iconBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        applyClosed(!sec.classList.contains("is-hud-closed"));
      });
      head.addEventListener("click", (e) => {
        if (e.target.closest("button, label, input, select")) return;
        applyClosed(!sec.classList.contains("is-hud-closed"));
      });

      // Live active indicator dot on Orthophoto & DEM icons
      const dot = iconBtn.querySelector(".hud-active-dot");
      if (key === "ortho" && dot) {
        const syncOrthoDot = () => dot.classList.toggle("hidden", !$("toggleOrtho")?.checked);
        $("toggleOrtho")?.addEventListener("change", syncOrthoDot);
        syncOrthoDot();
      } else if (key === "dem" && dot) {
        const syncDemDot = () =>
          dot.classList.toggle("hidden", !($("toggleDemHillshade")?.checked || $("toggleDem3d")?.checked));
        $("toggleDemHillshade")?.addEventListener("change", syncDemDot);
        $("toggleDem3d")?.addEventListener("change", syncDemDot);
        syncDemDot();
      }
    });

    // Mobile drawer
    const toggleDrawer = (open) => {
      $("sidebarPanel").classList.toggle("open", open);
      $("drawerBackdrop").classList.toggle("hidden", !open);
    };
    $("btnMobileDrawer").addEventListener("click", () => toggleDrawer(!$("sidebarPanel").classList.contains("open")));
    $("drawerBackdrop").addEventListener("click", () => toggleDrawer(false));

    // Desktop collapsible sidebar
    const workspaceEl = document.querySelector(".workspace");
    const btnToggleSidebar = $("btnToggleSidebar");
    const setSidebarCollapsed = (collapsed) => {
      if (!workspaceEl || !btnToggleSidebar) return;
      workspaceEl.classList.toggle("sidebar-collapsed", collapsed);
      btnToggleSidebar.setAttribute("aria-expanded", collapsed ? "false" : "true");
      btnToggleSidebar.setAttribute("aria-label", collapsed ? "Tampilkan Sidebar" : "Sembunyikan Sidebar");
      localStorage.setItem("sidebarCollapsed", collapsed ? "1" : "0");
      setTimeout(() => state.map?.resize(), 240);
    };
    if (localStorage.getItem("sidebarCollapsed") === "1") {
      setSidebarCollapsed(true);
    }
    btnToggleSidebar?.addEventListener("click", () => {
      const next = !workspaceEl.classList.contains("sidebar-collapsed");
      setSidebarCollapsed(next);
    });

    // Filter controls
    $("btnApplyFilters").addEventListener("click", () => {
      fetchAndRenderPoints(true);
      toggleDrawer(false);
    });
    $("filterIdInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        if (e.isComposing || e.keyCode === 229) return; // IME-safe: ignore composition-confirming Enter
        fetchAndRenderPoints(true);
      }
    });
    $("lokasiSearchInput").addEventListener("input", () => {
      if (state.meta) renderLokasiChecklist(state.meta.lokasi || []);
    });
    $("btnClearLokasi").addEventListener("click", () => {
      state.selectedLokasi.clear();
      $("btnClearLokasi").classList.add("hidden");
      if (state.meta) renderLokasiChecklist(state.meta.lokasi || []);
      fetchAndRenderPoints(false);
    });
    $("filterMonthSelect").addEventListener("change", () => {
      if ($("filterMonthSelect").value) {
        $("filterDateFrom").value = "";
        $("filterDateTo").value = "";
      }
      fetchAndRenderPoints(true);
    });
    $("filterDateFrom").addEventListener("change", () => { $("filterMonthSelect").value = ""; });
    $("filterDateTo").addEventListener("change", () => { $("filterMonthSelect").value = ""; });
    $("filterAssayStatus").addEventListener("change", () => fetchAndRenderPoints(false));
    $("filterNiMin").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) fetchAndRenderPoints(true);
    });
    $("filterNiMax").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) fetchAndRenderPoints(true);
    });

    $("btnResetFilters").addEventListener("click", resetAllFilters);
    $("btnFitFiltered").addEventListener("click", () => {
      if (state.pointsData) renderPointsToMap(state.pointsData, true);
    });
    $("btnBrandFit").addEventListener("click", () => {
      if (state.viewMode === "geotech") {
        SC.fitGeotechBounds();
      } else if (state.pointsData) {
        renderPointsToMap(state.pointsData, true);
      }
    });

    // Export CSV
    const exportCsv = () => {
      const qs = buildFilterQueryParams().toString();
      window.location.href = `/api/export.csv${qs ? "?" + qs : ""}`;
    };
    $("btnExportCsvDesktop").addEventListener("click", exportCsv);
    $("btnExportCsvMobile").addEventListener("click", exportCsv);

    // Visual styling controls
    $("basemapSelect").addEventListener("change", (e) => applyBasemap(e.target.value));
    $("colorModeSelect").addEventListener("change", applyColorMode);
    $("labelModeSelect").addEventListener("change", applyLabelMode);
    $("pointSizeSlider").addEventListener("input", (e) => {
      $("pointSizeVal").textContent = `${e.target.value} px`;
      applyPointSize(e.target.value);
    });

    SC.setupOrthoControls?.();
    SC.setupDemControls?.();
    SC.setupVectorControls?.();
    SC.setupGeotechControls?.();
  }

  const SC = (window.SC = {
    state,
    $,
    INDO_MONTHS,
    formatNum,
    formatIndoDate,
    escapeHtml,
    openDialog,
    closeDialog,
    copyTextSafe,
    applyBasemap,
    applyColorMode,
    applyLabelMode,
    applyPointSize,
    fetchFilterMetadata,
    fetchAndRenderPoints,
    renderPointsToMap,
    showPointPopup,
  });

  async function boot() {
    initTheme();
    setupDialogLightDismiss();
    try {
      const cfgRes = await fetch("/api/config");
      if (cfgRes.ok) {
        state.config = await cfgRes.json();
        applySiteConfigToUI();
      }
    } catch (err) {
      console.warn("Gagal memuat /api/config, memakai fallback default:", err);
    }
    initMap();
    setupControls();
    setupQuickSearch();
    SC.setupModalsAndUpload?.();
    const mods = new Set(state.config?.modules || ["points", "geotech", "ortho", "dem", "vector"]);
    const bootTasks = [SC.checkAuthSession?.()];
    if (mods.has("points")) bootTasks.push(fetchFilterMetadata());
    if (mods.has("ortho")) bootTasks.push(SC.loadOrthoCatalog?.());
    if (mods.has("dem")) bootTasks.push(SC.loadDemCatalog?.());
    if (mods.has("vector")) bootTasks.push(SC.loadVectorLayers?.());
    if (mods.has("geotech")) bootTasks.push(SC.fetchAndRenderGeotechStakes?.());
    await Promise.all(bootTasks);
    if (mods.has("points")) {
      await fetchAndRenderPoints(true);
    } else {
      setLoading(false);
    }
  }

  document.addEventListener("DOMContentLoaded", boot);
})();
