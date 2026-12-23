# Panduan Dukungan Format `.ecw` & Konversi Cepat ke Cloud-Optimized GeoTIFF (`.tif`)

Secara bawaan, container `sc-dashboard` langsung mendukung format orthophoto mingguan:
- **Cloud-Optimized GeoTIFF / GeoTIFF (`2026-Week48.tif`)** *(Sangat Direkomendasikan)*
- **MBTiles (`2026-Week48.mbtiles`)**
- **JPEG2000 (`2026-Week48.jp2`)**

## Opsi 1 (Paling Stabil & Cepat untuk NAS): Export atau Konversi ke `.tif` (COG)
Software drone/fotogrametri tambang (Agisoft Metashape, Pix4D, DJI Terra, Global Mapper, QGIS) dapat langsung melakukan export ke `.tif` (GeoTIFF).
Jika Anda sudah terlanjur memiliki file `2026-Week48.ecw`, Anda juga dapat mengonversinya di PC Survey (QGIS / OSGeo4W Shell) menjadi COG yang ukurannya sama hematnya dengan `.ecw`:

```bat
gdal_translate -of COG -co COMPRESS=JPEG -co QUALITY=85 -co BIGTIFF=IF_SAFER 2026-Week48.ecw 2026-Week48.tif
```

Keunggulan `.tif` (COG) di NAS:
1. Tidak memerlukan lisensi/driver proprietary di Linux server.
2. Mendukung *internal tiling & overviews* sehingga pembacaan via jaringan NAS 3-5x lebih ringan dibanding `.ecw`.

## Opsi 2: Membaca `.ecw` Mentah Langsung di Dalam Container Linux
Jika ingin container membaca file `.ecw` mentah secara langsung tanpa konversi:
1. Unduh **ERDAS ECW JP2 SDK v5.5 (Linux x64 Read-Only Redistributable)** dari portal resmi Hexagon Geospatial.
2. Salin library `libNCSEcw.so*` beserta plugin `gdal_ECW_JP2ECW.so` (sesuai versi `gdal-config --version` di Debian Bookworm) ke dalam folder `ecw-sdk/` ini.
3. Jalankan ulang `docker compose build && docker compose up -d`. Script `install_ecw_if_present.sh` akan otomatis mendaftarkan driver `ECW` ke GDAL.
