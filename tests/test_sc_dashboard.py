import gzip
import io
import json
import os
import sys
import tempfile
from unittest.mock import patch

import openpyxl
import pytest

# Ensure sc-dashboard root is importable
APP_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if APP_ROOT not in sys.path:
    sys.path.insert(0, APP_ROOT)

# Configure test SQLite engine before importing app
TEST_TMP_DIR = tempfile.mkdtemp(prefix="sc_dash_test_")
os.environ["DB_ENGINE"] = "sqlite"
os.environ["SQLITE_PATH"] = os.path.join(TEST_TMP_DIR, "test_survey.db")
os.environ["SEED_EXCEL_PATH"] = "__disable_auto_seed__"
os.environ["ADMIN_PASSWORD"] = "TestAdmin#2026"
os.environ["SC_API_KEY"] = "test-api-key-123"
os.environ["SECRET_KEY"] = "test-secret-key-not-for-production"
os.environ["COMMODITY_PROFILE"] = "nickel"
os.environ["UTM_EPSG"] = "32751"
os.environ["LOCATION_RULES_PROFILE"] = "none"
os.environ["MODULES"] = "points,geotech,ortho,dem,vector"

import app as sc_app
from db import db_manager
from importer import parse_survey_date, parse_survey_file, sanitize_upper, transform_utm_to_wgs84
from ortho_service import OrthoTileService, parse_ortho_filename


@pytest.fixture()
def client(tmp_path):
    db_file = str(tmp_path / "isolated.db")
    ortho_dir = str(tmp_path / "ortho")
    cache_dir = str(tmp_path / "tile_cache")
    os.makedirs(ortho_dir, exist_ok=True)
    os.makedirs(cache_dir, exist_ok=True)

    db_manager.configure(engine="sqlite", sqlite_path=db_file)
    db_manager.init_db(admin_password="TestAdmin#2026")
    sc_app.ortho_service.configure(ortho_dir=ortho_dir, cache_dir=cache_dir, max_cache_bytes=5 * 1024 * 1024)
    sc_app._bootstrapped = True

    sc_app.app.config["TESTING"] = True
    with sc_app.app.test_client() as c:
        yield c, ortho_dir, cache_dir


def test_utm51s_projection_and_sanitization():
    lons, lats = transform_utm_to_wgs84([312124.311], [9572709.866], utm_epsg=32751)
    assert len(lons) == 1 and len(lats) == 1
    # Wolo, Kolaka, Southeast Sulawesi (~ -3.864 deg S, ~ 121.308 deg E)
    assert -3.875 < lats[0] < -3.855
    assert 121.295 < lons[0] < 121.320

    assert sanitize_upper("  Arjuna  ") == "ARJUNA"
    assert sanitize_upper("sam   b3") == "SAM B3"
    assert sanitize_upper(None, default="-") == "-"

    # Excel serial date 46235 -> 2026-08-01
    assert parse_survey_date(46235) == "2026-08-01"
    assert parse_survey_date("26/11/2026") == "2026-11-26"
    assert parse_survey_date("6 September 2026") == "2026-09-06"


_LOCAL_MTD_FIXTURE = os.environ.get("LOCAL_MTD_FIXTURE", "")


@pytest.mark.skipif(
    not (_LOCAL_MTD_FIXTURE and os.path.isfile(_LOCAL_MTD_FIXTURE)),
    reason="Optional local MTD Excel fixture not configured",
)
def test_real_mtd_excel_import_handles_anomalies_and_duplicates(tmp_path):
    mtd_file = _LOCAL_MTD_FIXTURE
    assert os.path.isfile(mtd_file), "File master MTD harus tersedia"

    parsed = parse_survey_file(mtd_file, "Database_Survey-SC_2026.xlsx", utm_epsg=32751)
    # 13,367 rows in sheet, 62 exact (ID + X + Y + Date) duplicates -> 13,305 unique valid records
    assert parsed["total_valid_in_file"] == 13367
    assert parsed["in_file_duplicates"] == 62
    assert len(parsed["records"]) == 13305

    # Row 5075 (SC162210) has Z='x' -> should be retained with z_elev = None!
    sc162210 = [r for r in parsed["records"] if r["feature_id"] == "SC162210"]
    assert len(sc162210) >= 1
    assert any(r["z_elev"] is None for r in sc162210)

    # Lokasi casing variations ('Arjuna' & 'ARJUNA') must all be sanitized to 'ARJUNA'
    distinct_lokasi = {r["lokasi"] for r in parsed["records"]}
    assert "ARJUNA" in distinct_lokasi
    assert "Arjuna" not in distinct_lokasi


def test_upload_filters_gzip_csv_export_and_rollback(client):
    c, _, _ = client

    # 1. Unauthenticated upload must fail 401
    csv_content = (
        "No,X,Y,Z,ID,Lokasi,Contractor,Tanggal\n"
        "1,312124.311,9572709.866,207.092,sc001,Arjuna,cni,2026-11-01\n"
        "2,313449.506,9570910.042,x,sc002,mrp04,bkm,2026-11-15\n"
        "3,312124.311,9572709.866,207.092,SC001,ARJUNA,CNI,2026-11-01\n"  # exact duplicate of row 1
    ).encode("utf-8")

    res_unauth = c.post(
        "/api/upload",
        data={"file": (io.BytesIO(csv_content), "Nov_2026.csv")},
        content_type="multipart/form-data",
    )
    assert res_unauth.status_code == 401

    # 2. Mock AD login: non-Survey-Admin denied 403, Survey-Admin allowed 200
    with patch.object(
        sc_app,
        "authenticate_ad_user",
        return_value={"error_msg": "Akses Ditolak: bukan anggota Survey-Admin"},
    ):
        r_deny = c.post("/api/login", json={"username": "budi", "password": "pw"})
        assert r_deny.status_code == 403

    with patch.object(
        sc_app,
        "authenticate_ad_user",
        return_value={"username": "laila.survey", "display_name": "Laila (Survey)", "role": "admin"},
    ):
        r_ok = c.post("/api/login", json={"username": "laila.survey", "password": "pw"})
        assert r_ok.status_code == 200
        assert r_ok.get_json()["auth_source"] == "Active Directory"

    # 3. Upload monthly CSV as logged-in Survey-Admin
    res_up = c.post(
        "/api/upload",
        data={"file": (io.BytesIO(csv_content), "Nov_2026.csv")},
        content_type="multipart/form-data",
    )
    assert res_up.status_code == 200
    rep = res_up.get_json()["report"]
    assert rep["inserted_rows"] == 2
    assert rep["skipped_duplicates"] == 1
    batch_id = rep["batch_id"]

    # 4. Query filters & points (with Gzip header test)
    meta = c.get("/api/filters").get_json()
    assert meta["total_points"] == 2
    assert [x["value"] for x in meta["lokasi"]] == ["ARJUNA", "MRP04"]
    assert [x["value"] for x in meta["contractors"]] == ["BKM", "CNI"]

    pts_filtered = c.get("/api/points?lokasi=arjuna&contractor=CNI").get_json()
    assert pts_filtered["count"] == 1
    assert pts_filtered["rows"][0][6] == "SC001"

    # Search endpoint
    srch = c.get("/api/search?q=sc002").get_json()
    assert len(srch["results"]) == 1
    assert srch["results"][0]["lokasi"] == "MRP04"

    # Export CSV
    exp = c.get("/api/export.csv?contractor=BKM")
    assert exp.status_code == 200
    assert "SC002" in exp.get_data(as_text=True)

    # 5. Rollback / delete batch
    del_res = c.delete(f"/api/batches/{batch_id}")
    assert del_res.status_code == 200
    assert del_res.get_json()["deleted_points"] == 2
    assert c.get("/api/filters").get_json()["total_points"] == 0


def test_historical_weekly_orthophoto_naming_catalog_and_tile_rendering(client):
    c, ortho_dir, _ = client

    # Test filename parser for YYYY-WeekWW.ecw
    p1 = parse_ortho_filename("2026-Week48.ecw")
    assert p1["year"] == 2026
    assert p1["week"] == 48
    assert p1["week_start"] == "2026-11-23"
    assert p1["week_end"] == "2026-11-29"

    p2 = parse_ortho_filename("2026-Week05_Arjuna.tif")
    assert p2["year"] == 2026
    assert p2["week"] == 5
    assert p2["area"] == "ARJUNA"

    # If rasterio + numpy + PIL are installed, generate 2 real historical UTM 51S GeoTIFFs and render a tile!
    rasterio = pytest.importorskip("rasterio")
    np = pytest.importorskip("numpy")
    from PIL import Image
    from rasterio.transform import from_bounds

    for wk, color_val in [(46, 120), (48, 210)]:
        tif_path = os.path.join(ortho_dir, f"2026-Week{wk}.tif")
        transform = from_bounds(311800.0, 9572400.0, 312600.0, 9573200.0, 128, 128)
        arr = np.full((3, 128, 128), color_val, dtype=np.uint8)
        with rasterio.open(
            tif_path,
            "w",
            driver="GTiff",
            height=128,
            width=128,
            count=3,
            dtype="uint8",
            crs="EPSG:32751",
            transform=transform,
        ) as dst:
            dst.write(arr)

    cat_res = c.get("/api/ortho/layers").get_json()
    assert cat_res["years"] == [2026]
    assert cat_res["total_layers"] == 2
    # Newest week (48) comes first
    w48 = cat_res["by_year"]["2026"][0]
    assert w48["week"] == 48
    assert w48["driver_ready"] is True
    assert w48["bounds_wgs84"] is not None

    # Compute XYZ tile at zoom 15 covering center of (312200, 9572800)
    min_lon, min_lat, max_lon, max_lat = w48["bounds_wgs84"]
    mid_lon = (min_lon + max_lon) / 2.0
    mid_lat = (min_lat + max_lat) / 2.0
    import math

    z = 15
    n = 2**z
    tx = int((mid_lon + 180.0) / 360.0 * n)
    lat_rad = math.radians(mid_lat)
    ty = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)

    tile_resp = c.get(f"/api/ortho/{w48['id']}/tiles/{z}/{tx}/{ty}.webp")
    assert tile_resp.status_code == 200
    assert tile_resp.mimetype == "image/webp"
    img = Image.open(io.BytesIO(tile_resp.data))
    assert img.size == (256, 256)
    # Center pixels must be non-transparent
    alpha_extrema = img.getchannel("A").getextrema()
    assert alpha_extrema[1] == 255


def test_kmz_superoverlay_and_local_glyphs(client):
    import math
    import zipfile
    from PIL import Image

    c, ortho_dir, _ = client

    # 1. Verify bundled local PBF glyph endpoint works for ID labels
    g_res = c.get("/api/glyphs/Noto%20Sans%20Bold/0-255.pbf")
    assert g_res.status_code == 200
    assert len(g_res.data) > 1000

    # 2. Build a realistic nested SuperOverlay KMZ (2026-Week49.kmz) in Wolo coordinates
    kmz_path = os.path.join(ortho_dir, "2026-Week49.kmz")
    ov_img = Image.new("RGBA", (128, 128), (40, 180, 90, 255))
    img_buf = io.BytesIO()
    ov_img.save(img_buf, format="PNG")

    root_kml = """<?xml version="1.0" encoding="UTF-8"?>
    <kml xmlns="http://www.opengis.net/kml/2.2">
      <Document>
        <NetworkLink>
          <Link><href>tiles/sub_level.kml</href></Link>
        </NetworkLink>
      </Document>
    </kml>"""

    sub_kml = """<?xml version="1.0" encoding="UTF-8"?>
    <kml xmlns="http://www.opengis.net/kml/2.2">
      <Document>
        <GroundOverlay>
          <Icon><href>patch_01.png</href></Icon>
          <LatLonBox>
            <north>-3.8580</north>
            <south>-3.8680</south>
            <east>121.3120</east>
            <west>121.3020</west>
          </LatLonBox>
        </GroundOverlay>
      </Document>
    </kml>"""

    with zipfile.ZipFile(kmz_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("doc.kml", root_kml)
        zf.writestr("tiles/sub_level.kml", sub_kml)
        zf.writestr("tiles/patch_01.png", img_buf.getvalue())

    cat = c.get("/api/ortho/layers").get_json()
    w49 = next(item for item in cat["layers"] if item["week"] == 49)
    assert w49["driver_ready"] is True
    assert w49["ext"] == ".kmz"

    # Request tile at zoom 16 right inside (-3.863, 121.307)
    z = 16
    n = 2**z
    tx = int((121.307 + 180.0) / 360.0 * n)
    lat_rad = math.radians(-3.863)
    ty = int((1.0 - math.asinh(math.tan(lat_rad)) / math.pi) / 2.0 * n)

    t_res = c.get(f"/api/ortho/{w49['id']}/tiles/{z}/{tx}/{ty}.webp")
    assert t_res.status_code == 200
    rendered = Image.open(io.BytesIO(t_res.data))
    assert rendered.size == (256, 256)
    assert rendered.getchannel("A").getextrema()[1] == 255


def test_geotech_monitoring_upload_and_deviations(client):
    c, _, _ = client

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "HANOMAN"
    # Horizontal block format matching 2026_Monitoring_Geotech.xlsx
    ws.append([
        "NAMA PATOK", "HNM-01", None, None, "Deviasi Harian (cm)", None, None, "Deviasi dari Base (cm)", None, None, None,
        "NAMA PATOK", "HNM-02", None, None, "Deviasi Harian (cm)",
    ])
    ws.append([
        "Koordinat", "Y", "X", "Z", "Y", "X", "Z", "Y", "X", "Z", None,
        "Koordinat", "Y", "X", "Z",
    ])
    ws.append([
        "BASE KOORDINAT", 9572677.570, 311029.260, 130.186, None, None, None, None, None, None, None,
        "BASE KOORDINAT", 9572707.326, 311050.404, 131.841,
    ])
    # Day 1 = base, Day 2 = shifted +5.9 cm Y, +0.1 cm X on HNM-02; +5.1 cm Y on HNM-01
    ws.append([
        46357, 9572677.570, 311029.260, 130.186, 0, 0, 0, 0, 0, 0, None,
        46357, 9572707.326, 311050.404, 131.841,
    ])
    ws.append([
        46358, 9572677.621, 311029.259, 130.183, None, None, None, None, None, None, None,
        46358, 9572707.385, 311050.405, 131.831,
    ])
    ws.append([
        46359, 9572677.555, 311029.260, 130.187, None, None, None, None, None, None, None,
        46359, 9572707.315, 311050.416, 131.841,
    ])

    buf = io.BytesIO()
    wb.save(buf)
    xlsx_bytes = buf.getvalue()

    # 1. Unauthenticated upload rejected
    r_unauth = c.post(
        "/api/upload/geotech",
        data={"file": (io.BytesIO(xlsx_bytes), "2026_Monitoring_Geotech.xlsx")},
        content_type="multipart/form-data",
    )
    assert r_unauth.status_code == 401

    # 2. Authenticated upload via API key succeeds
    r_up = c.post(
        "/api/upload/geotech",
        headers={"X-API-Key": "test-api-key-123"},
        data={"file": (io.BytesIO(xlsx_bytes), "2026_Monitoring_Geotech.xlsx")},
        content_type="multipart/form-data",
    )
    assert r_up.status_code == 200
    rep = r_up.get_json()["report"]
    assert rep["stakes_count"] == 2
    assert rep["inserted_rows"] == 6
    assert "HANOMAN" in rep["areas"]

    # 3. List stakes returns computed latest daily & base deviations in cm
    r_list = c.get("/api/geotech/stakes")
    assert r_list.status_code == 200
    list_data = r_list.get_json()
    assert list_data["count"] == 2
    hnm2 = next(s for s in list_data["stakes"] if s["stake_name"] == "HNM-02")
    assert -3.88 < hnm2["lat"] < -3.85
    assert 121.28 < hnm2["lon"] < 121.33
    assert hnm2["dx_base_cm"] == pytest.approx(1.2, abs=0.05)
    assert hnm2["dy_base_cm"] == pytest.approx(-1.1, abs=0.05)
    assert hnm2["within_safety_radius"] is True

    # 4. Stake history returns full chronological time series
    r_hist = c.get(f"/api/geotech/stakes/{hnm2['id']}/history")
    assert r_hist.status_code == 200
    hist = r_hist.get_json()
    assert len(hist["readings"]) == 3
    # Day 2 (index 1): Y shifted +5.9 cm from base -> Tinggi (5-10 cm)
    assert hist["readings"][1]["dy_daily_cm"] == pytest.approx(5.9, abs=0.05)
    assert hist["readings"][1]["status_category"] == "Tinggi"
    # Day 3 (index 2): Y moved from 9572707.385 to 9572707.315 (-7.0 cm)
    assert hist["readings"][2]["dy_daily_cm"] == pytest.approx(-7.0, abs=0.05)


def test_lidar_dem_filename_terrarium_encoding_and_api(client, tmp_path):
    import numpy as np
    from dem_service import encode_terrarium_rgb, parse_dem_filename

    c, _, _ = client

    parsed = parse_dem_filename("261218_dem_hanoman.tiff")
    assert parsed["date_iso"] == "2026-12-18"
    assert parsed["area"] == "HANOMAN"
    assert parsed["is_standard"] is True

    parsed2 = parse_dem_filename("261215_dem_mega_stockpile.tiff")
    assert parsed2["date_iso"] == "2026-12-15"
    assert parsed2["area"] == "MEGA STOCKPILE"

    rgb = encode_terrarium_rgb(np.array([[0.0, 150.5]], dtype=np.float32))
    assert tuple(rgb[0, 0]) == (128, 0, 0)
    assert tuple(rgb[0, 1]) == (128, 150, 128)

    dem_dir = str(tmp_path / "dem")
    dem_cache = str(tmp_path / "dem_cache")
    os.makedirs(dem_dir, exist_ok=True)
    os.makedirs(dem_cache, exist_ok=True)
    sc_app.dem_service.configure(dem_dir=dem_dir, cache_dir=dem_cache)

    r_empty = c.get("/api/dem/layers")
    assert r_empty.status_code == 200
    assert r_empty.get_json()["count"] == 0

    r_flat = c.get("/api/dem/all/tiles/15/27425/16736.png")
    assert r_flat.status_code == 200
    assert r_flat.mimetype == "image/png"


def test_dem_point_inspect_and_cross_section_profile(client, tmp_path):
    import numpy as np
    import rasterio
    from pyproj import Transformer
    from rasterio.transform import from_origin

    c, _, _ = client
    dem_dir = str(tmp_path / "dem_inspect")
    dem_cache = str(tmp_path / "dem_inspect_cache")
    os.makedirs(dem_dir, exist_ok=True)
    os.makedirs(dem_cache, exist_ok=True)

    # Create a synthetic 40x40 m sloped GeoTIFF in EPSG:32751 (1 m pixel resolution)
    x0, y_top = 313100.0, 9572260.0
    cols, rows = 40, 40
    # Linear slope along X: z = 100 + 0.5 * col (slope ~ 26.57 deg)
    elev = np.tile(np.arange(cols, dtype=np.float32) * 0.5 + 100.0, (rows, 1))
    tif_path = os.path.join(dem_dir, "261218_dem_hanoman.tiff")
    with rasterio.open(
        tif_path,
        "w",
        driver="GTiff",
        height=rows,
        width=cols,
        count=1,
        dtype="float32",
        crs="EPSG:32751",
        transform=from_origin(x0, y_top, 1.0, 1.0),
        nodata=-9999.0,
    ) as dst:
        dst.write(elev, 1)

    sc_app.dem_service.configure(dem_dir=dem_dir, cache_dir=dem_cache)

    tr_wgs = Transformer.from_crs("EPSG:32751", "EPSG:4326", always_xy=True)
    lon_mid, lat_mid = tr_wgs.transform(x0 + 20.5, y_top - 20.5)

    r_pt = c.get(f"/api/dem/point?lon={lon_mid}&lat={lat_mid}")
    assert r_pt.status_code == 200
    pt_data = r_pt.get_json()
    assert pt_data["found"] is True
    assert pt_data["z_m"] == pytest.approx(110.0, abs=0.4)
    assert pt_data["slope_deg"] == pytest.approx(26.57, abs=1.0)
    assert pt_data["source_area"] == "HANOMAN"

    # Cross-section across the slope (col 5 -> col 35)
    lon_a, lat_a = tr_wgs.transform(x0 + 5.5, y_top - 20.5)
    lon_b, lat_b = tr_wgs.transform(x0 + 35.5, y_top - 20.5)
    r_prof = c.post(
        "/api/dem/profile",
        json={"points": [[lon_a, lat_a], [lon_b, lat_b]], "samples": 31},
    )
    assert r_prof.status_code == 200
    prof = r_prof.get_json()
    assert prof["total_length_m"] == pytest.approx(30.0, abs=0.5)
    assert prof["valid_samples"] == 31
    assert prof["max_z"] > prof["min_z"]
    assert prof["overall_slope_deg"] == pytest.approx(26.57, abs=1.5)


def test_geotech_excel_export_daily_and_weekly_admin_only(client):
    from openpyxl import load_workbook

    c, _, _ = client

    # Unauthenticated export must be rejected (admin-only)
    r_unauth = c.get("/api/geotech/export.xlsx?mode=daily&date=2026-12-03")
    assert r_unauth.status_code == 401

    # Seed minimal geotech data using existing upload endpoint
    from openpyxl import Workbook

    wb_in = Workbook()
    ws = wb_in.active
    ws.title = "MGSP"
    ws.append(["", "NAMA PATOK", "MGSP-01", "", ""])
    ws.append(["", "Koordinat", "Y", "X", "Z"])
    ws.append(["", "BASE KOORDINAT", 9572210.000, 313140.000, 120.000])
    ws.append(["", "2026-12-01", 9572210.005, 313140.004, 120.001])
    ws.append(["", "2026-12-02", 9572210.015, 313140.010, 119.998])
    ws.append(["", "2026-12-03", 9572210.025, 313140.012, 119.995])
    buf = io.BytesIO()
    wb_in.save(buf)

    r_up = c.post(
        "/api/upload/geotech",
        headers={"X-API-Key": "test-api-key-123"},
        data={"file": (io.BytesIO(buf.getvalue()), "2026_Monitoring_Geotech.xlsx")},
        content_type="multipart/form-data",
    )
    assert r_up.status_code == 200

    # Daily export (admin)
    r_daily = c.get(
        "/api/geotech/export.xlsx?mode=daily&date=2026-12-03&area=MGSP",
        headers={"X-API-Key": "test-api-key-123"},
    )
    assert r_daily.status_code == 200
    assert "spreadsheetml" in r_daily.mimetype
    wb_daily = load_workbook(io.BytesIO(r_daily.data))
    assert wb_daily.sheetnames == ["Ringkasan", "Detail Pengukuran", "Grafik", "Peta Lokasi", "Resume MGSP"]
    assert wb_daily["Ringkasan"]["C9"].value == "MGSP-01"
    assert wb_daily["Resume MGSP"]["E8"].value == "MGSP-01"

    # Weekly export with custom date range (admin)
    r_weekly = c.get(
        "/api/geotech/export.xlsx?mode=weekly&start_date=2026-12-01&end_date=2026-12-03&area=MGSP",
        headers={"X-API-Key": "test-api-key-123"},
    )
    assert r_weekly.status_code == 200
    wb_weekly = load_workbook(io.BytesIO(r_weekly.data))
    assert wb_weekly.sheetnames == ["Ringkasan", "Detail Pengukuran", "Grafik", "Peta Lokasi", "Resume MGSP"]
    # 3 days of readings -> rows 2, 3, 4 in Detail Pengukuran
    assert wb_weekly["Detail Pengukuran"].max_row == 4


def test_shapefile_zip_upload_symbology_and_crud(client):
    import json
    import zipfile
    import shapefile as pyshp

    c, _, _ = client

    # Build a synthetic Water Flow LineString Shapefile (.zip) in UTM 51S (EPSG:32751)
    shp_buf = io.BytesIO()
    shx_buf = io.BytesIO()
    dbf_buf = io.BytesIO()
    w = pyshp.Writer(shp=shp_buf, shx=shx_buf, dbf=dbf_buf, shapeType=pyshp.POLYLINE)
    w.field("Nama_Pit", "C", size=40)
    w.field("Tipe", "C", size=20)
    w.line([[[313100.0, 9572200.0], [313150.0, 9572220.0], [313200.0, 9572250.0]]])
    w.record("SAM01_FLOW", "Aliran Air")
    w.close()

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("aliran_air.shp", shp_buf.getvalue())
        zf.writestr("aliran_air.shx", shx_buf.getvalue())
        zf.writestr("aliran_air.dbf", dbf_buf.getvalue())
    zip_bytes = zip_buf.getvalue()

    # 1. Inspect requires admin
    r_unauth = c.post(
        "/api/vectors/inspect",
        data={"file": (io.BytesIO(zip_bytes), "aliran_air.zip")},
        content_type="multipart/form-data",
    )
    assert r_unauth.status_code == 401

    # 2. Inspect detects Line + .dbf fields
    r_ins = c.post(
        "/api/vectors/inspect",
        headers={"X-API-Key": "test-api-key-123"},
        data={"file": (io.BytesIO(zip_bytes), "aliran_air.zip"), "crs": "EPSG:32751"},
        content_type="multipart/form-data",
    )
    assert r_ins.status_code == 200
    ins = r_ins.get_json()
    assert ins["geom_type"] == "line"
    assert ins["feature_count"] == 1
    assert "Nama_Pit" in ins["fields"]

    # 3. Upload with Water Flow arrow symbology + label_field='Nama_Pit', default OFF
    style_in = {
        "color": "#2dd4bf",
        "line_style": "flow_arrow",
        "line_width": 3.0,
        "arrow_spacing": 80,
        "arrow_reverse": False,
        "label_field": "Nama_Pit",
    }
    r_up = c.post(
        "/api/vectors",
        headers={"X-API-Key": "test-api-key-123"},
        data={
            "file": (io.BytesIO(zip_bytes), "aliran_air.zip"),
            "name": "Aliran Air SAM01",
            "crs": "EPSG:32751",
            "visible_default": "false",
            "style_json": json.dumps(style_in),
        },
        content_type="multipart/form-data",
    )
    assert r_up.status_code == 200
    lyr = r_up.get_json()["layer"]
    lid = lyr["id"]
    assert lyr["visible_default"] is False
    assert lyr["style"]["line_style"] == "flow_arrow"
    assert lyr["style"]["label_field"] == "Nama_Pit"

    # 4. List & GeoJSON retrieval (verify reprojected WGS84 coordinates)
    r_list = c.get("/api/vectors")
    assert r_list.status_code == 200
    assert any(x["id"] == lid for x in r_list.get_json()["layers"])

    r_gj = c.get(f"/api/vectors/{lid}/geojson")
    assert r_gj.status_code == 200
    gj = json.loads(r_gj.data.decode("utf-8"))
    assert gj["type"] == "FeatureCollection"
    assert gj["features"][0]["properties"]["Nama_Pit"] == "SAM01_FLOW"
    lon0, lat0 = gj["features"][0]["geometry"]["coordinates"][0]
    assert 121.0 < lon0 < 122.0 and -4.2 < lat0 < -3.5

    # 5. Live update symbology (reverse arrow) & Delete
    r_patch = c.patch(
        f"/api/vectors/{lid}",
        headers={"X-API-Key": "test-api-key-123"},
        json={"style": {"arrow_reverse": True}},
    )
    assert r_patch.status_code == 200
    assert r_patch.get_json()["layer"]["style"]["arrow_reverse"] is True

    r_del = c.delete(f"/api/vectors/{lid}", headers={"X-API-Key": "test-api-key-123"})
    assert r_del.status_code == 200
    assert c.get(f"/api/vectors/{lid}/geojson").status_code == 404


def test_cobalt_assay_upload_points_search_and_csv_export(client):
    c, _, _ = client

    # 1. Seed 1 survey point via Mode 1 upload
    csv_pts = (
        "X,Y,Z,ID,Lokasi,Contractor,Tanggal\n"
        "313140.5,9572210.2,125.4,SC_CO_01,HANOMAN,CNI,2026-12-20\n"
    ).encode("utf-8")
    r_p = c.post(
        "/api/upload",
        headers={"X-API-Key": "test-api-key-123"},
        data={"file": (io.BytesIO(csv_pts), "pts_co.csv")},
        content_type="multipart/form-data",
    )
    assert r_p.status_code == 200

    # 2. Update assay via Mode 2 upload including Co (Cobalt)
    csv_assay = "ID,Ni,Fe,MgO,SiO2,Co\nSC_CO_01,1.65,22.40,14.20,38.10,0.08\n".encode("utf-8")
    r_a = c.post(
        "/api/upload/assay",
        headers={"X-API-Key": "test-api-key-123"},
        data={"file": (io.BytesIO(csv_assay), "assay_co.csv")},
        content_type="multipart/form-data",
    )
    assert r_a.status_code == 200
    assert r_a.get_json()["report"]["updated_points"] >= 1

    # 3. Verify /api/points includes 'co' at index 14 and co_min/co_max in stats
    r_pts = c.get("/api/points?q_id=SC_CO_01")
    assert r_pts.status_code == 200
    pdata = r_pts.get_json()
    assert pdata["columns"][14] == "co"
    assert pdata["rows"][0][14] == pytest.approx(0.08, abs=0.001)
    assert pdata["stats"]["co_min"] == pytest.approx(0.08, abs=0.001)
    assert pdata["stats"]["co_max"] == pytest.approx(0.08, abs=0.001)

    # 4. Verify /api/search includes co
    r_srch = c.get("/api/search?q=SC_CO_01")
    assert r_srch.status_code == 200
    assert r_srch.get_json()["results"][0]["co"] == pytest.approx(0.08, abs=0.001)

    # 5. Verify /api/export.csv includes Co column after SiO2
    r_csv = c.get("/api/export.csv?q_id=SC_CO_01")
    assert r_csv.status_code == 200
    text = r_csv.data.decode("utf-8-sig")
    header_line = text.splitlines()[0]
    assert header_line.endswith("Ni,Fe,MgO,SiO2,Co")
    assert "0.08" in text.splitlines()[1]


def test_api_config_and_site_config_presets(client, monkeypatch):
    from site_config import describe_epsg, site_config

    c, _, _ = client
    assert describe_epsg(32751) == "UTM 51S"
    assert describe_epsg(32750) == "UTM 50S"
    assert describe_epsg(32652) == "UTM 52N"
    assert describe_epsg(4326) == "EPSG:4326"

    res = c.get("/api/config")
    assert res.status_code == 200
    cfg = res.get_json()
    assert cfg["commodity"]["key"] == "nickel"
    assert cfg["utm_epsg"] == 32751
    assert cfg["utm_label"] == "UTM 51S"
    assert "points" in cfg["modules"] and "geotech" in cfg["modules"]

    # Switch to Geotech-only + Coal + UTM 50S
    monkeypatch.setenv("COMMODITY_PROFILE", "coal")
    monkeypatch.setenv("UTM_EPSG", "32750")
    monkeypatch.setenv("MODULES", "geotech,ortho,dem")
    monkeypatch.setenv("COMPANY_NAME", "PT. Tambang Nusantara")
    site_config.reload()
    try:
        cfg2 = c.get("/api/config").get_json()
        assert cfg2["commodity"]["key"] == "coal"
        assert cfg2["commodity"]["primary_metric"] == "cv"
        assert cfg2["utm_label"] == "UTM 50S"
        assert cfg2["default_view_mode"] == "geotech"
        assert cfg2["company_name"] == "PT. Tambang Nusantara"
    finally:
        monkeypatch.undo()
        site_config.reload()


def test_coal_commodity_upload_filter_and_csv_export(client, monkeypatch):
    from site_config import site_config

    c, _, _ = client
    monkeypatch.setenv("COMMODITY_PROFILE", "coal")
    monkeypatch.setenv("UTM_EPSG", "32750")
    site_config.reload()
    try:
        csv_coal = (
            "ID,X,Y,Z,Lokasi,Contractor,Tanggal,CV,TM,IM,Ash,TS\n"
            "CL-01,548120.25,9821450.50,64.2,SEAM A,MINING-1,2026-12-01,5650,21.4,12.1,5.2,0.45\n"
            "CL-02,548250.10,9821410.75,58.4,SEAM B,MINING-2,2026-12-02,4400,29.5,15.2,6.8,0.72\n"
        ).encode("utf-8")
        r_up = c.post(
            "/api/upload",
            headers={"X-API-Key": "test-api-key-123"},
            data={"file": (io.BytesIO(csv_coal), "coal_pts.csv")},
            content_type="multipart/form-data",
        )
        assert r_up.status_code == 200
        assert r_up.get_json()["report"]["inserted_rows"] == 2

        # Filter by generic metric_key=cv & metric_min=5000
        r_pts = c.get("/api/points?metric_key=cv&metric_min=5000")
        assert r_pts.status_code == 200
        pdata = r_pts.get_json()
        assert pdata["count"] == 1
        assert pdata["rows"][0][6] == "CL-01"
        assert pdata["rows"][0][15]["cv"] == pytest.approx(5650.0, abs=0.1)
        assert pdata["stats"]["primary_metric_key"] == "cv"
        assert pdata["stats"]["primary_metric_avg"] == pytest.approx(5650.0, abs=0.1)

        # CSV export uses Coal headers
        r_csv = c.get("/api/export.csv")
        assert r_csv.status_code == 200
        header = r_csv.data.decode("utf-8-sig").splitlines()[0]
        assert header.endswith("CV (GAR),TM,IM,Ash,TS")
    finally:
        monkeypatch.undo()
        site_config.reload()


def test_location_rules_isolation_and_custom_tarp_report(client, monkeypatch):
    from geotech_report import build_geotech_excel_report
    from importer import classify_geotech_daily_shift, sanitize_lokasi
    from site_config import site_config

    # Default profile 'none' must NOT rewrite generic pit names using Ceria rules
    assert sanitize_lokasi("ZAM7", rules_profile="none") == "ZAM7"
    assert sanitize_lokasi("ZAM7", rules_profile="ceria") == "ZAMRUD07"

    # Custom TARP thresholds & company branding in Excel report
    monkeypatch.setenv("COMPANY_NAME", "PT. Geotech Mandiri")
    monkeypatch.setenv("DEPT_NAME", "GEOTECH DIVISION")
    monkeypatch.setenv("UTM_EPSG", "32750")
    monkeypatch.setenv("GEOTECH_TARP_THRESHOLDS", "2.0,6.0,12.0")
    monkeypatch.setenv("GEOTECH_SAFETY_RADIUS_CM", "15.0")
    site_config.reload()
    try:
        assert classify_geotech_daily_shift(1.5)[0] == "Aman"
        assert classify_geotech_daily_shift(3.0)[0] == "Medium"
        assert classify_geotech_daily_shift(8.0)[0] == "Tinggi"
        assert classify_geotech_daily_shift(13.0)[0] == "Extreme"

        xlsx_bytes, _ = build_geotech_excel_report(
            {
                "mode": "daily",
                "area": "PIT UTARA",
                "target_date": "2026-12-20",
                "start_date": "2026-12-20",
                "end_date": "2026-12-20",
                "summary": [],
                "details": [],
            }
        )
        wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
        ws_sum = wb["Ringkasan"]
        assert "PT. Geotech Mandiri" in str(ws_sum["A2"].value)
        assert "Aman (<2 cm)" == str(ws_sum["B5"].value)
        ws_map = wb["Peta Lokasi"]
        assert "UTM 50S (EPSG:32750)" in str(ws_map["A2"].value)
    finally:
        monkeypatch.undo()
        site_config.reload()


def test_download_templates_and_roundtrip_import(client, monkeypatch):
    from site_config import site_config

    c, _, _ = client
    monkeypatch.setenv("COMMODITY_PROFILE", "gold")
    monkeypatch.setenv("UTM_EPSG", "32748")
    site_config.reload()
    try:
        # 1. Survey template (.xlsx & .csv) reflect Gold (Au, Ag, Cu) and import cleanly
        r_sx = c.get("/api/templates/survey.xlsx")
        assert r_sx.status_code == 200
        r_up = c.post(
            "/api/upload",
            headers={"X-API-Key": "test-api-key-123"},
            data={"file": (io.BytesIO(r_sx.data), "Template_Survey_gold.xlsx")},
            content_type="multipart/form-data",
        )
        assert r_up.status_code == 200
        assert r_up.get_json()["report"]["inserted_rows"] == 2

        # 2. Assay template (.csv) reflects Gold headers and updates cleanly
        r_ac = c.get("/api/templates/assay.csv")
        assert r_ac.status_code == 200
        assert "Au,Ag,Cu" in r_ac.data.decode("utf-8-sig").splitlines()[0]
        r_aup = c.post(
            "/api/upload/assay",
            headers={"X-API-Key": "test-api-key-123"},
            data={"file": (io.BytesIO(r_ac.data), "Template_Assay_gold.csv")},
            content_type="multipart/form-data",
        )
        assert r_aup.status_code == 200
        assert r_aup.get_json()["report"]["matched_ids"] == 2

        # 3. Geotech template (.xlsx) imports cleanly into /api/upload/geotech
        r_gx = c.get("/api/templates/geotech.xlsx")
        assert r_gx.status_code == 200
        r_gup = c.post(
            "/api/upload/geotech",
            headers={"X-API-Key": "test-api-key-123"},
            data={"file": (io.BytesIO(r_gx.data), "Template_Monitoring_Geotech.xlsx")},
            content_type="multipart/form-data",
        )
        assert r_gup.status_code == 200
        assert r_gup.get_json()["report"]["stakes_count"] == 2

        # 4. Vector sample GeoJSON template
        r_vj = c.get("/api/templates/vector.geojson")
        assert r_vj.status_code == 200
        assert json.loads(r_vj.data.decode("utf-8"))["type"] == "FeatureCollection"
    finally:
        monkeypatch.undo()
        site_config.reload()


def test_admin_site_settings_crud_and_reset(client):
    c, _, _ = client

    # 1. Requires admin auth
    assert c.get("/api/admin/settings").status_code == 401
    assert c.put("/api/admin/settings", json={"company_name": "PT. Test"}).status_code == 401

    # 2. Save DB-backed overrides via PUT /api/admin/settings
    r_put = c.put(
        "/api/admin/settings",
        headers={"X-API-Key": "test-api-key-123"},
        json={
            "app_title": "Bauxite Geo Dashboard",
            "company_name": "PT. Bauksit Kalbar",
            "dept_name": "MINE SURVEY",
            "commodity_profile": "bauxite",
            "utm_epsg": 32749,
            "modules": ["points", "geotech", "vector"],
            "geotech_safety_radius_cm": 12.5,
            "geotech_tarp_thresholds": [1.5, 4.5, 9.5],
        },
    )
    assert r_put.status_code == 200
    cfg = r_put.get_json()["config"]
    assert cfg["company_name"] == "PT. Bauksit Kalbar"
    assert cfg["commodity"]["key"] == "bauxite"
    assert cfg["utm_label"] == "UTM 49S"
    assert cfg["geotech"]["safety_radius_cm"] == 12.5
    assert cfg["geotech"]["tarp_thresholds"] == [1.5, 4.5, 9.5]

    # 3. Public /api/config and /api/templates/assay.csv immediately reflect DB overrides
    pub = c.get("/api/config").get_json()
    assert pub["commodity"]["key"] == "bauxite"
    assert pub["utm_epsg"] == 32749
    tpl_hdr = c.get("/api/templates/assay.csv").data.decode("utf-8-sig").splitlines()[0]
    assert "Al2O3" in tpl_hdr and "R-SiO2" in tpl_hdr

    # 4. Invalid TARP thresholds rejected with 400
    r_bad = c.put(
        "/api/admin/settings",
        headers={"X-API-Key": "test-api-key-123"},
        json={"geotech_tarp_thresholds": [10, 5, 1]},
    )
    assert r_bad.status_code == 400

    # 5. Reset via DELETE /api/admin/settings reverts cleanly to .env default (nickel, UTM 51S)
    r_del = c.delete("/api/admin/settings", headers={"X-API-Key": "test-api-key-123"})
    assert r_del.status_code == 200
    rev = c.get("/api/config").get_json()
    assert rev["commodity"]["key"] == "nickel"
    assert rev["utm_epsg"] == 32751



