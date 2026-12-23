# AGENTS.md — Developer & AI Agent Guide (`geospatial-dashboard`)

Panduan arsitektur, konvensi, dan batasan teknis untuk kontributor maupun AI coding agent yang ingin memahami, menyesuaikan, atau memperluas `geospatial-dashboard`.

---

## 1. Gambaran Arsitektur

Aplikasi ini adalah **WebGIS offline-first** (tanpa Node bundler/build step saat runtime) untuk tim **Mining Survey & Geoteknik** lintas komoditas:

- **Backend (Python 3.12 / Flask / Gunicorn):**
  - `site_config.py` — Config & Commodity Engine 3-lapis:
    1. **Layer 1 (Built-in Presets):** `nickel`, `coal`, `gold`, `bauxite`, `general`, atau `custom` JSON (`COMMODITY_CONFIG_PATH`).
    2. **Layer 2 (`.env`):** `APP_TITLE`, `COMPANY_NAME`, `DEPT_NAME`, `UTM_EPSG`, `MAP_CENTER_*`, `MODULES`, `GEOTECH_*`, `AD_*`, kredensial DB & API key.
    3. **Layer 3 (DB `app_settings`):** Override langsung dari UI Admin (**Tab 6 — Pengaturan Site**) via `GET/PUT/DELETE /api/admin/settings`, tersinkron otomatis lintas worker Gunicorn melalui `sync_site_config_from_db()` di `app.py`.
  - `app.py` — Flask routes, CSP nonce & security headers, Gzip compression, Dual-Origin session cookie (`Secure` hanya saat HTTPS), Auth (Local Admin default + opsional Active Directory/LDAP), serta endpoint upload, export, dan download template dinamis (`/api/templates/<name>`).
  - `db.py` — Dual-engine `DatabaseManager` (**PostgreSQL 17 + PostGIS 3.5** untuk server Docker, **SQLite WAL** untuk laptop & unit test). Menyimpan `survey_points` (dengan `metrics_json` fleksibel + kolom klasik `ni, fe, mgo, sio2, co`), `geotech_stakes`, `geotech_readings`, `vector_layers`, `location_aliases`, `upload_batches`, `users`, dan `app_settings`.
  - `importer.py` — Parser `.xlsx` / `.csv` untuk Titik Survey (dinamis sesuai komoditas aktif, mendukung UTM Utara & Selatan), Update Kadar Lab, dan Workbook Multi-Sheet Patok Geotech.
  - `geotech_report.py` — Generator laporan Excel `.xlsx` Harian & Mingguan (`Ringkasan`, `Detail Pengukuran`, `Grafik`, `Peta Lokasi Orthophoto`, `Resume <AREA>`).
  - `ortho_service.py` — Tile server & bounded LRU disk cache untuk Historical Weekly Orthophoto (`.kmz`, `.tif`/COG, `.mbtiles`, `.ecw`).
  - `dem_service.py` — Tile Terrarium RGB PNG (Hillshade 2D & 3D Terrain), Inspect DEM (`GET /api/dem/point`), dan Cross-Section (`POST /api/dem/profile`).
  - `shapefile_service.py` — Parser `.zip` (Shapefile `.shp/.dbf/.shx/.prj`) & `.geojson` + normalisasi simbologi Point/Line/Polygon.

- **Frontend (Vanilla JS Modular + MapLibre GL JS lokal di `/static/vendor/`):**
  - Seluruh modul berbagi namespace `window.SC` dan di-load via `templates/index.html` dengan auto cache-busting `?v={{ asset_v }}`:
    - `static/js/dashboard.js` — Inisialisasi `/api/config`, peta MapLibre, `latLonToUtm()` dinamis, filter & warna komoditas dinamis, Floating HUD (`i` + `⚙`), floating search (`/`).
    - `static/js/geotech.js` — Mode Patok Geotech, Panel Inspektor Kanan draggable, grafik SVG Time Series & Radius XY, Modal Export Excel.
    - `static/js/auth-admin.js` — Login/Logout, Modal Upload & Kelola (6 tab termasuk **Tab 6 Pengaturan Site**), riwayat batch, manajemen alias lokasi.
    - `static/js/dem.js` — Hillshade 2D, 3D Terrain, Inspect DEM, Cross-Section profil elevasi + Export CSV.
    - `static/js/vector.js` — Upload Shapefile/GeoJSON, live editor simbologi (termasuk panah Aliran Air `▶` & Jalan Tambang).
    - `static/js/ortho.js` — Katalog & overlay Orthophoto historis.
    - `static/css/style.css` & `static/css/geotech.css` — Light/Dark theme tokens & layout Floating HUD.

---

## 2. Panduan Adjustment yang Paling Sering Dilakukan

### Menambah Preset Komoditas Baru
1. Tambahkan entry baru di `COMMODITY_PRESETS` pada `site_config.py` (tentukan `key`, `label`, `points_tab_label`, `primary_metric`, dan daftar `fields` beserta `aliases` & `classes`/`ramp`).
2. Tambahkan contoh nilai default di `_sample_metric_values()` pada `app.py` agar `/api/templates/survey.xlsx` & `assay.xlsx` ikut mendukung komoditas tersebut.
3. Tanpa edit file Python, user juga dapat menggunakan `COMMODITY_PROFILE=custom` + `COMMODITY_CONFIG_PATH=/path/to/custom.json` (lihat `samples/commodity_custom_example.json`).

### Menambah Kolom / Fitur Database
- **Selalu dukung kedua engine (`postgres` dan `sqlite`)** di `db.py` lengkap dengan auto-migration idempoten (`ADD COLUMN IF NOT EXISTS` di Postgres, `_ensure_sqlite_columns()` di SQLite).
- Jangan hapus kolom klasik `ni, fe, mgo, sio2, co` pada `survey_points`; simpan metrik lintas komoditas di `metrics_json` dan sinkronkan agar backward-compatible.

### Menambah File JS / CSS Baru
- Daftarkan path file baru ke daftar `asset_files` di `inject_csp_nonce()` (`app.py`) agar `?v={{ asset_v }}` otomatis memutus cache browser.

---

## 3. Aturan Ketat (Guardrails)

1. **Jangan hardcode data spesifik perusahaan** (IP internal, domain AD, nama perusahaan, nama pit/area, atau `EPSG:32751`). Selalu baca dari `site_config` (backend) atau `state.config` dari `/api/config` (frontend).
2. **Jangan hardcode secret/password fallback** di kode maupun compose file. Semua secret (`SC_DB_PASS`, `SC_SECRET_KEY`, `SC_ADMIN_PASSWORD`, `SC_API_KEY`) wajib fail-fast dari `.env`.
3. **Offline-first & CSP ketat:**
   - Jangan tambahkan `<script>` atau `<link>` eksternal ke CDN.
   - Semua inline `<script>` wajib memakai `nonce="{{ csp_nonce }}"`.
   - Jangan gunakan `innerHTML` untuk data tak tepercaya tanpa `escapeHtml()`, dan gunakan `el.replaceChildren()` (bukan `el.innerHTML = ""`).
4. **Standar HTML/JS modern:**
   - Modal menggunakan `<dialog closedby="any">`.
   - Gunakan `arr.toReversed()` / `arr.toSorted()` alih-alih `arr.slice().reverse()`.
   - Handler `keydown` untuk tombol `Enter` pada input teks wajib mengecek `!e.isComposing && e.keyCode !== 229`.

---

## 4. Menjalankan Uji & Verifikasi

```bash
# 1. Unit test terisolasi (SQLite tmp, tidak menyentuh DB produksi)
pytest tests -v
# atau di dalam container dev:
docker compose -f docker-compose.dev.yml exec geospatial-dashboard-dev pytest tests -v

# 2. Audit pola web modern (target: 0 findings pada file yang diubah)
npx modern-web-guidance legacy-scan . --json

# 3. Jalankan stack dev lokal / server (default port 7106)
docker compose -f docker-compose.dev.yml up -d --build

# 4. Mode Laptop tanpa Docker (SQLite)
run_local.bat   # Windows
./run_local.sh  # Linux/macOS
```

> Catatan untuk test: `tests/test_sc_dashboard.py` mengunci env default (`COMMODITY_PROFILE=nickel`, `UTM_EPSG=32751`, `DB_ENGINE=sqlite`) di awal modul agar hasil test selalu deterministik di environment mana pun.
