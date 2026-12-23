# Geospatial Survey & Geotech Dashboard (`geospatial-dashboard`)

Aplikasi WebGIS **offline-first**, mandiri, dan **lintas komoditas** untuk tim **Mining Survey & Geoteknik**. Mendukung visualisasi titik koordinat survei `X, Y, Z` (seluruh zona UTM Utara/Selatan), data kadar/kualitas lab lintas komoditas (**Nikel, Batubara, Emas/Tembaga, Bauksit, Umum, maupun Custom JSON**), **Patok Monitoring Lereng (Geotech)** beserta grafik *Time Series*, *Radius Pergeseran XY*, dan *Export Laporan Excel (`.xlsx`)*, **Historical Weekly Orthophoto** (`.kmz` / `.tif` / `.mbtiles` / `.ecw`), **Overlay Terrain / DEM LiDAR** (Hillshade 2D, 3D Terrain, Inspect DEM, Cross-Section), **Layer Shapefile (`.zip` / `.geojson`)** dengan simbologi kustom, serta **UI Pengaturan Site** langsung dari browser.

![Geospatial Survey & Geotech Dashboard](docs/dashboard.png)

---

## 1. Fitur Utama

- **Lintas Komoditas (`COMMODITY_PROFILE`)**:
  - `nickel` *(default)*: `Ni (%)` (5 kelas bijih), `Fe`, `MgO`, `SiO2`, `Co`.
  - `coal`: `CV/GAR (kcal/kg)` (5 kelas kalori), `TM`, `IM`, `Ash`, `TS`.
  - `gold`: `Au (g/t)` (5 kelas *cut-off grade*), `Ag (g/t)`, `Cu (%)`.
  - `bauxite`: `Al2O3 (%)` (5 kelas kadar), `SiO2 (%)`, `Fe2O3 (%)`, `R-SiO2 (%)`.
  - `general`: fokus koordinat `X, Y, Z` (kuari, konstruksi sipil, survey umum tanpa kadar lab).
  - `custom`: definisikan komoditas apa pun via file JSON (`COMMODITY_CONFIG_PATH`, contoh di `samples/commodity_custom_example.json`).
- **Pengaturan Site Langsung di UI Admin (`Tab 6 — Pengaturan Site`)**:
  - Ubah judul aplikasi, nama perusahaan (kop laporan Excel), departemen, **upload logo perusahaan** (PNG/SVG/JPG ≤ 200 KB), profil komoditas, zona UTM, modul aktif, dan ambang TARP Geotech langsung dari browser tanpa edit `.env`.
  - Tersimpan di tabel `app_settings` & otomatis sinkron lintas worker Gunicorn (dilengkapi tombol **Reset ke Default `.env`**).
- **Download Template Upload Dinamis (`/api/templates/*`)**:
  - Tombol unduh template `.xlsx`, `.csv`, dan `.geojson` tersedia langsung di dalam modal **Upload & Kelola** (Tab Survey, Kadar Lab, Patok Geotech, & Layer SHP) dengan kolom & contoh koordinat otomatis mengikuti komoditas dan zona UTM aktif.
- **Modular (`MODULES`)**: aktifkan/nonaktifkan modul sesuai kebutuhan site (`points,geotech,ortho,dem,vector`). Bisa berjalan sebagai **Geotech-Only**, **Survey-Only**, atau **Full Suite**.
- **Sistem Koordinat UTM Dinamis (`UTM_EPSG`)**: mendukung seluruh zona UTM Indonesia & global (`32747`–`32754` Selatan, `32646`–`32654` Utara, dll.) pada importer, kursor peta, DEM Inspect, Cross-Section, dan Peta Lokasi Excel.
- **Patok Monitoring Geotech & TARP Configurable**:
  - Upload workbook `.xlsx` multi-sheet (1 sheet = 1 Area/Pit).
  - Ambang batas TARP harian (`GEOTECH_TARP_THRESHOLDS`, default `1.0,5.0,10.0` cm) & `GEOTECH_SAFETY_RADIUS_CM` (default `10.0` cm) dapat disesuaikan per perusahaan.
  - Export laporan `.xlsx` Harian & Mingguan (`Ringkasan`, `Detail Pengukuran`, `Grafik`, `Peta Lokasi Orthophoto`, dan `Resume <AREA>` lengkap dengan grafik Radius per patok & kop perusahaan).
- **Historical Orthophoto & DEM LiDAR**:
  - Orthophoto mingguan (`YYYY-WeekWW.kmz` / `.tif` / `.mbtiles`) dengan *bounded LRU disk cache*.
  - DEM LiDAR GeoTIFF (`dem/yymmdd_dem_area.tiff`) → Hillshade 2D, 3D Terrain (Terrarium RGB), Inspect DEM (Z, slope, aspect), dan Cross-Section elevasi + Export CSV.
- **Layer Shapefile (`.zip` / `.geojson`)**: baca `.prj` otomatis, label dari atribut `.dbf`, serta live simbologi Point / Line (termasuk panah **Aliran Air ▶** & **Jalan Tambang**) / Polygon.
- **Keamanan & Offline-First**: tanpa CDN runtime (MapLibre & glyph lokal di `/static/vendor/`), CSP nonce ketat, secret fail-fast via `.env`, mendukung **Local Admin Auth** secara default serta **Active Directory / LDAP** secara opsional.

---

## 2. Quick Start

### Opsi A — Docker Compose (Disarankan untuk Server Site / Kantor)

```bash
# 1. Salin template konfigurasi & isi 4 variabel [WAJIB]
cp .env.example .env
# Edit .env: isi SC_DB_PASS, SC_SECRET_KEY, SC_ADMIN_PASSWORD, SC_API_KEY
# Opsional: sesuaikan APP_TITLE, COMPANY_NAME, UTM_EPSG, COMMODITY_PROFILE

# 2. Build & jalankan stack Production (default port 8105)
docker compose up -d --build

# Atau jalankan stack Development / Testing (default port 7106, auto-seed data dummy)
docker compose -f docker-compose.dev.yml up -d --build
```

- Akses aplikasi di `http://localhost:8105` (Prod) atau `http://localhost:7106` (Dev).
- **Login Administrator lokal default:** username **`admin`**, password sesuai `SC_ADMIN_PASSWORD` di `.env`.
- Setelah login, buka **Upload & Kelola → Tab `6. Pengaturan Site`** untuk menyesuaikan branding, logo, komoditas, zona UTM, modul, dan TARP langsung dari browser.

### Opsi B — Mode Laptop / Standalone (SQLite, Tanpa Docker & PostgreSQL)

Cocok untuk surveyor lapangan atau uji coba cepat di PC/laptop:

```bash
# 1. Buat virtualenv & install dependensi
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt   # Windows
# .venv/bin/pip install -r requirements.txt     # Linux/macOS

# 2. Salin .env.example -> .env dan isi 4 variabel [WAJIB]
cp .env.example .env

# 3. Jalankan
run_local.bat      # Windows
./run_local.sh     # Linux/macOS
```

### Opsi C — Integrasi Reverse Proxy / Network Docker Internal

Jika server sudah memiliki Reverse Proxy (Nginx Proxy Manager / Traefik / Caddy) di Docker network eksternal, tambahkan file override `docker-compose.override.yml` yang menghubungkan service `sc-dashboard` ke network reverse proxy tersebut tanpa mengubah `docker-compose.yml` inti.

---

## 3. Contoh Konfigurasi Lintas Komoditas

| Skenario | Pengaturan `.env` *(atau via Tab 6 UI Admin)* |
|---|---|
| **Tambang Nikel (Sulawesi, UTM 51S)** | `COMMODITY_PROFILE=nickel`, `UTM_EPSG=32751` |
| **Tambang Batubara (Kaltim/Kalsel, UTM 50S)** | `COMMODITY_PROFILE=coal`, `UTM_EPSG=32750` |
| **Tambang Emas / Tembaga (Jawa Barat, UTM 48S)** | `COMMODITY_PROFILE=gold`, `UTM_EPSG=32748` |
| **Tambang Bauksit (Kalbar, UTM 49S)** | `COMMODITY_PROFILE=bauxite`, `UTM_EPSG=32749` |
| **Geotech-Only (Semua Komoditas / Sipil)** | `COMMODITY_PROFILE=general`, `MODULES=geotech,ortho,dem,vector` |
| **Komoditas Kustom (mis. Timah / Silika)** | `COMMODITY_PROFILE=custom`, `COMMODITY_CONFIG_PATH=/app/samples/commodity_custom_example.json` |

---

## 4. Data Dummy & Template Upload

Folder `samples/` menyediakan dataset sintetis siap coba (set `SEED_SAMPLE_DATA=true` di `.env` agar otomatis ter-seed saat DB kosong):
- `samples/sample_survey_nickel.csv` (UTM 51S)
- `samples/sample_survey_coal.csv` (UTM 50S)
- `samples/sample_survey_gold.csv` (UTM 48S)
- `samples/sample_survey_general.csv`
- `samples/commodity_custom_example.json`

Template upload (`.xlsx` / `.csv` / `.geojson`) juga dapat diunduh langsung dari modal **Upload & Kelola** atau endpoint:
- `GET /api/templates/survey.xlsx` & `/api/templates/survey.csv`
- `GET /api/templates/assay.xlsx` & `/api/templates/assay.csv`
- `GET /api/templates/geotech.xlsx`
- `GET /api/templates/vector.geojson`

---

## 5. Pengembangan, Panduan AI Agent & Verifikasi

Lihat **[AGENTS.md](AGENTS.md)** untuk panduan arsitektur lengkap, aturan keamanan/CSP, cara menambah preset komoditas, serta konvensi kode untuk kontributor & AI coding agent.

```bash
# Unit test (memakai SQLite terisolasi, tidak menyentuh DB produksi)
.venv/Scripts/python.exe -m pytest tests -v     # Windows
.venv/bin/python -m pytest tests -v             # Linux
# atau di dalam container dev:
docker compose -f docker-compose.dev.yml exec geospatial-dashboard-dev pytest tests -v

# Audit pola web modern
npx modern-web-guidance legacy-scan . --json
```
