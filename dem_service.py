import datetime
import hashlib
import io
import math
import os
import re
import threading
from typing import Any, Dict, List, Optional, Tuple

try:
    from pyproj import Transformer
except ImportError:
    Transformer = None

try:
    import numpy as np
except ImportError:
    np = None

try:
    from PIL import Image
except ImportError:
    Image = None

try:
    import importlib.util

    _rio_spec = importlib.util.find_spec("rasterio")
    if _rio_spec and _rio_spec.submodule_search_locations:
        _rio_root = list(_rio_spec.submodule_search_locations)[0]
        _rio_proj = os.path.join(_rio_root, "proj_data")
        _rio_gdal = os.path.join(_rio_root, "gdal_data")
        if os.path.isdir(_rio_proj):
            os.environ["PROJ_DATA"] = _rio_proj
            os.environ["PROJ_LIB"] = _rio_proj
        if os.path.isdir(_rio_gdal):
            os.environ["GDAL_DATA"] = _rio_gdal

    import rasterio
    from rasterio.enums import Resampling
    from rasterio.transform import from_bounds as transform_from_bounds
    from rasterio.vrt import WarpedVRT
    from rasterio.warp import transform as warp_transform
    from rasterio.warp import transform_bounds
    from rasterio.windows import Window
except ImportError:
    rasterio = None
    warp_transform = None
    Window = None

from ortho_service import SHORT_MONTHS_ID, xyz_to_mercator_bounds
from site_config import site_config

SUPPORTED_DEM_EXTS = {".tif", ".tiff"}

# Standard naming: yymmdd_dem_area.tiff (also accepts yyyymmdd_dem_area.tif/.tiff)
DEM_FILENAME_RE = re.compile(
    r"^(?P<ymd>\d{6}|\d{8})[-_\s]+dem[-_\s]+(?P<area>.+)$",
    re.IGNORECASE,
)


def parse_dem_filename(filename: str, fallback_mtime: float = 0.0) -> Dict[str, Any]:
    """
    Parse LiDAR DEM filename following `yymmdd_dem_area.tiff` (e.g. `261218_dem_hanoman.tiff`).
    Falls back gracefully for non-standard `.tif`/`.tiff` names so any GeoTIFF in `dem/` still works.
    """
    stem, ext = os.path.splitext(os.path.basename(filename))
    m = DEM_FILENAME_RE.match(stem.strip())
    if m:
        raw_ymd = m.group("ymd")
        if len(raw_ymd) == 6:
            year = 2000 + int(raw_ymd[0:2])
            month = int(raw_ymd[2:4])
            day = int(raw_ymd[4:6])
        else:
            year = int(raw_ymd[0:4])
            month = int(raw_ymd[4:6])
            day = int(raw_ymd[6:8])

        try:
            dt = datetime.date(year, month, day)
            date_iso = dt.isoformat()
            date_label = f"{dt.day} {SHORT_MONTHS_ID[dt.month]} {dt.year}"
        except ValueError:
            dt = datetime.datetime.fromtimestamp(fallback_mtime).date() if fallback_mtime > 0 else datetime.date.today()
            date_iso = dt.isoformat()
            date_label = f"{dt.day} {SHORT_MONTHS_ID[dt.month]} {dt.year}"

        raw_area = (m.group("area") or "").strip(" -_")
        area = " ".join(raw_area.replace("_", " ").replace("-", " ").split()).upper() or "UMUM"
        is_standard = True
    else:
        dt = datetime.datetime.fromtimestamp(fallback_mtime).date() if fallback_mtime > 0 else datetime.date.today()
        date_iso = dt.isoformat()
        date_label = f"{dt.day} {SHORT_MONTHS_ID[dt.month]} {dt.year}"
        cleaned = re.sub(r"(?i)^dem[-_\s]*", "", stem.strip())
        area = " ".join(cleaned.replace("_", " ").replace("-", " ").split()).upper() or "UMUM"
        is_standard = False

    return {
        "area": area,
        "date_iso": date_iso,
        "date_label": date_label,
        "label": f"{area} ({date_label})",
        "ext": ext.lower(),
        "is_standard": is_standard,
    }


def encode_terrarium_rgb(elev_m: "np.ndarray") -> "np.ndarray":
    """
    Encode a 2D float elevation array (meters) into uint8 RGB Terrarium format:
      v = clamp(elev + 32768.0, 0, 65535.996)
      R = floor(v / 256)
      G = floor(v) % 256
      B = floor((v - floor(v)) * 256)
    """
    v = np.clip(elev_m.astype(np.float64) + 32768.0, 0.0, 65535.996)
    v_floor = np.floor(v)
    r = np.floor(v_floor / 256.0).astype(np.uint8)
    g = (v_floor % 256.0).astype(np.uint8)
    b = np.floor((v - v_floor) * 256.0).astype(np.uint8)
    return np.stack([r, g, b], axis=-1)


def _build_flat_terrarium_png(tile_size: int = 256) -> bytes:
    """Flat 0.0m elevation Terrarium PNG (R=128, G=0, B=0) for areas outside DEM coverage."""
    if Image is not None:
        img = Image.new("RGB", (tile_size, tile_size), (128, 0, 0))
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    return b""


class DemTileService:
    """
    Serves MapLibre-compatible lossless Terrarium RGB (`raster-dem`) PNG tiles
    directly from per-area LiDAR GeoTIFF DEM files stored in NAS (`<ORTHO_DIR>/dem/`).
    Supports both single-area selection and automatic multi-area mosaic (`layer_id="all"`).
    """

    def __init__(
        self,
        dem_dir: str,
        cache_dir: str,
        max_cache_bytes: int = 1 * 1024 * 1024 * 1024,
    ) -> None:
        self.dem_dir = dem_dir
        self.cache_dir = cache_dir
        self.max_cache_bytes = max_cache_bytes
        self._lock = threading.Lock()
        self._meta_cache: Dict[str, Tuple[float, int, Dict[str, Any]]] = {}
        self._flat_png: Optional[bytes] = None

    def configure(
        self,
        dem_dir: Optional[str] = None,
        cache_dir: Optional[str] = None,
        max_cache_bytes: Optional[int] = None,
    ) -> None:
        with self._lock:
            if dem_dir is not None:
                self.dem_dir = dem_dir
            if cache_dir is not None:
                self.cache_dir = cache_dir
            if max_cache_bytes is not None:
                self.max_cache_bytes = max_cache_bytes
            self._meta_cache.clear()

    def get_flat_tile(self) -> Tuple[bytes, str]:
        if self._flat_png is None:
            self._flat_png = _build_flat_terrarium_png(256)
        return self._flat_png, "image/png"

    def _inspect_dem_file(self, path: str, st_mtime: float, st_size: int) -> Optional[Dict[str, Any]]:
        cached = self._meta_cache.get(path)
        if cached and cached[0] == st_mtime and cached[1] == st_size:
            return cached[2]

        filename = os.path.basename(path)
        parsed = parse_dem_filename(filename, fallback_mtime=st_mtime)
        layer_id = "dem_" + hashlib.md5(f"{filename}:{int(st_mtime)}".encode("utf-8")).hexdigest()[:12]

        bounds_3857: Optional[List[float]] = None
        bounds_wgs84: Optional[List[float]] = None
        crs_str = ""
        driver_ready = rasterio is not None and np is not None and Image is not None

        if rasterio is not None:
            try:
                with rasterio.open(path) as src:
                    if src.crs is not None:
                        crs_str = str(src.crs)
                        b_3857 = transform_bounds(src.crs, "EPSG:3857", *src.bounds, densify_pts=21)
                        b_4326 = transform_bounds(src.crs, "EPSG:4326", *src.bounds, densify_pts=21)
                        bounds_3857 = [float(v) for v in b_3857]
                        bounds_wgs84 = [round(float(v), 6) for v in b_4326]
            except Exception:
                driver_ready = False

        meta = {
            "id": layer_id,
            "path": path,
            "filename": filename,
            "area": parsed["area"],
            "date_iso": parsed["date_iso"],
            "date_label": parsed["date_label"],
            "label": parsed["label"],
            "ext": parsed["ext"],
            "is_standard": parsed["is_standard"],
            "size_mb": round(st_size / (1024 * 1024), 2),
            "mtime": int(st_mtime),
            "crs": crs_str,
            "bounds_3857": bounds_3857,
            "bounds_wgs84": bounds_wgs84,
            "driver_ready": driver_ready and bounds_3857 is not None,
        }
        self._meta_cache[path] = (st_mtime, st_size, meta)
        return meta

    def _scan_layers(self) -> List[Dict[str, Any]]:
        if not self.dem_dir or not os.path.isdir(self.dem_dir):
            return []

        found: List[Dict[str, Any]] = []
        try:
            for entry in os.scandir(self.dem_dir):
                if not entry.is_file():
                    continue
                ext = os.path.splitext(entry.name)[1].lower()
                if ext not in SUPPORTED_DEM_EXTS:
                    continue
                try:
                    st = entry.stat()
                except OSError:
                    continue
                meta = self._inspect_dem_file(entry.path, st.st_mtime, st.st_size)
                if meta:
                    found.append(meta)
        except OSError:
            return []

        # Newest date first, then area A-Z
        found.sort(key=lambda item: (item["date_iso"], item["mtime"], item["area"]), reverse=True)
        return found

    def list_catalog(self) -> Dict[str, Any]:
        layers = self._scan_layers()
        ready_layers = [l for l in layers if l.get("bounds_wgs84")]

        bbox_wgs84 = None
        if ready_layers:
            min_lon = min(l["bounds_wgs84"][0] for l in ready_layers)
            min_lat = min(l["bounds_wgs84"][1] for l in ready_layers)
            max_lon = max(l["bounds_wgs84"][2] for l in ready_layers)
            max_lat = max(l["bounds_wgs84"][3] for l in ready_layers)
            bbox_wgs84 = [min_lon, min_lat, max_lon, max_lat]

        # Build a mosaic cache-version hash so newly added/replaced DEM files auto-bust browser & disk cache
        sig_str = "|".join(f"{l['filename']}:{l['mtime']}" for l in layers)
        mosaic_sig = hashlib.md5(sig_str.encode("utf-8")).hexdigest()[:10] if sig_str else "empty"

        public_layers = [
            {
                "id": l["id"],
                "filename": l["filename"],
                "area": l["area"],
                "date_iso": l["date_iso"],
                "date_label": l["date_label"],
                "label": l["label"],
                "size_mb": l["size_mb"],
                "crs": l["crs"],
                "bounds_wgs84": l["bounds_wgs84"],
                "driver_ready": l["driver_ready"],
                "is_standard": l["is_standard"],
            }
            for l in layers
        ]

        return {
            "dem_dir": self.dem_dir,
            "driver_ready": rasterio is not None and np is not None and Image is not None,
            "count": len(public_layers),
            "mosaic_sig": mosaic_sig,
            "bbox_wgs84": bbox_wgs84,
            "layers": public_layers,
        }

    def render_terrarium_tile(self, layer_id: str, z: int, x: int, y: int) -> Tuple[bytes, str]:
        if rasterio is None or np is None or Image is None:
            return self.get_flat_tile()

        layers = self._scan_layers()
        if not layers:
            return self.get_flat_tile()

        if layer_id == "all":
            candidates = [l for l in layers if l.get("driver_ready") and l.get("bounds_3857")]
            sig = hashlib.md5(
                "|".join(f"{l['filename']}:{l['mtime']}" for l in candidates).encode("utf-8")
            ).hexdigest()[:10]
            cache_key = f"all_{sig}"
        else:
            candidates = [l for l in layers if l["id"] == layer_id and l.get("driver_ready") and l.get("bounds_3857")]
            cache_key = layer_id

        if not candidates:
            return self.get_flat_tile()

        minx, miny, maxx, maxy = xyz_to_mercator_bounds(z, x, y)

        # Filter to layers whose 3857 bounds intersect this tile
        intersecting = []
        for l in candidates:
            b = l["bounds_3857"]
            if b[2] < minx or b[0] > maxx or b[3] < miny or b[1] > maxy:
                continue
            intersecting.append(l)

        if not intersecting:
            return self.get_flat_tile()

        # Check disk cache
        cache_path = os.path.join(self.cache_dir, cache_key, str(z), str(x), f"{y}.png")
        if os.path.isfile(cache_path):
            try:
                with open(cache_path, "rb") as fh:
                    return fh.read(), "image/png"
            except OSError:
                pass

        tile_size = 256
        dst_transform = transform_from_bounds(minx, miny, maxx, maxy, tile_size, tile_size)
        mosaic = np.zeros((tile_size, tile_size), dtype=np.float32)
        filled = np.zeros((tile_size, tile_size), dtype=bool)

        # Iterate newest-first so newer DEM takes priority where two files overlap
        for l in intersecting:
            try:
                with rasterio.open(l["path"]) as src:
                    if src.crs is None:
                        continue
                    with WarpedVRT(
                        src,
                        crs="EPSG:3857",
                        transform=dst_transform,
                        width=tile_size,
                        height=tile_size,
                        resampling=Resampling.bilinear,
                        src_nodata=src.nodata,
                        nodata=np.nan,
                    ) as vrt:
                        arr = vrt.read(1, out_dtype="float32")
                        valid = np.isfinite(arr) & (arr > -500.0) & (arr < 9000.0)
                        if src.nodata is not None and not np.isnan(src.nodata):
                            valid &= arr != np.float32(src.nodata)
                        write_mask = valid & (~filled)
                        if np.any(write_mask):
                            mosaic[write_mask] = arr[write_mask]
                            filled[write_mask] = True
                        if np.all(filled):
                            break
            except Exception:
                continue

        if not np.any(filled):
            return self.get_flat_tile()

        rgb = encode_terrarium_rgb(mosaic)
        img = Image.fromarray(rgb, mode="RGB")
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        png_bytes = buf.getvalue()

        try:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            with open(cache_path, "wb") as fh:
                fh.write(png_bytes)
        except OSError:
            pass

        return png_bytes, "image/png"

    def _get_candidates(self, layer_id: str) -> List[Dict[str, Any]]:
        layers = self._scan_layers()
        if not layers:
            return []
        if layer_id == "all" or not layer_id:
            return [l for l in layers if l.get("driver_ready") and l.get("bounds_wgs84")]
        return [l for l in layers if l["id"] == layer_id and l.get("driver_ready") and l.get("bounds_wgs84")]

    @staticmethod
    def _wgs84_to_utm(lon: float, lat: float, utm_epsg: Optional[int] = None) -> Tuple[float, float]:
        epsg = int(utm_epsg or site_config.utm_epsg)
        crs_str = f"EPSG:{epsg}"
        if Transformer is not None:
            tr = Transformer.from_crs("EPSG:4326", crs_str, always_xy=True)
            x, y = tr.transform(lon, lat)
            return float(x), float(y)
        if warp_transform is not None:
            xs, ys = warp_transform("EPSG:4326", crs_str, [lon], [lat])
            return float(xs[0]), float(ys[0])
        return 0.0, 0.0

    @classmethod
    def _wgs84_to_utm51s(cls, lon: float, lat: float) -> Tuple[float, float]:
        return cls._wgs84_to_utm(lon, lat)

    @staticmethod
    def _utm_to_wgs84_batch(
        xs: List[float], ys: List[float], utm_epsg: Optional[int] = None
    ) -> Tuple[List[float], List[float]]:
        epsg = int(utm_epsg or site_config.utm_epsg)
        crs_str = f"EPSG:{epsg}"
        if Transformer is not None:
            tr = Transformer.from_crs(crs_str, "EPSG:4326", always_xy=True)
            lons, lats = tr.transform(xs, ys)
            return [float(v) for v in lons], [float(v) for v in lats]
        if warp_transform is not None:
            lons, lats = warp_transform(crs_str, "EPSG:4326", xs, ys)
            return [float(v) for v in lons], [float(v) for v in lats]
        return [0.0] * len(xs), [0.0] * len(ys)

    @classmethod
    def _utm51s_to_wgs84_batch(cls, xs: List[float], ys: List[float]) -> Tuple[List[float], List[float]]:
        return cls._utm_to_wgs84_batch(xs, ys)

    @staticmethod
    def _is_valid_elev(val: float, nodata: Any) -> bool:
        if not math.isfinite(val) or val <= -500.0 or val >= 9000.0:
            return False
        if nodata is not None:
            try:
                nd = float(nodata)
                if math.isfinite(nd) and abs(val - nd) < 1e-6:
                    return False
            except (TypeError, ValueError):
                pass
        return True

    def sample_point(self, lon: float, lat: float, layer_id: str = "all") -> Dict[str, Any]:
        """Sample exact elevation (m) and local slope directly from native GeoTIFF DEM."""
        x_utm, y_utm = self._wgs84_to_utm(lon, lat)
        base_resp: Dict[str, Any] = {
            "found": False,
            "utm_epsg": site_config.utm_epsg,
            "utm_label": site_config.utm_label,
            "lon": round(float(lon), 7),
            "lat": round(float(lat), 7),
            "x_utm": round(x_utm, 3),
            "y_utm": round(y_utm, 3),
            "z_m": None,
            "slope_deg": None,
            "slope_pct": None,
            "aspect_deg": None,
            "source_label": None,
            "source_area": None,
            "source_date": None,
            "filename": None,
            "layer_id": None,
        }

        if rasterio is None or np is None or Window is None:
            base_resp["message"] = "Driver rasterio/numpy belum tersedia di server."
            return base_resp

        candidates = self._get_candidates(layer_id)
        if not candidates:
            base_resp["message"] = "Belum ada file DEM LiDAR di NAS."
            return base_resp

        eps = 1e-5
        for layer in candidates:
            b = layer["bounds_wgs84"]
            if lon < b[0] - eps or lon > b[2] + eps or lat < b[1] - eps or lat > b[3] + eps:
                continue
            try:
                with rasterio.open(layer["path"]) as src:
                    if src.crs is None:
                        continue
                    xs, ys = warp_transform("EPSG:4326", src.crs, [lon], [lat])
                    rx, ry = float(xs[0]), float(ys[0])
                    col_f, row_f = (~src.transform) * (rx, ry)
                    if row_f < 0 or row_f >= src.height or col_f < 0 or col_f >= src.width:
                        continue

                    r0 = int(math.floor(row_f))
                    c0 = int(math.floor(col_f))
                    win = Window(c0 - 1, r0 - 1, 3, 3)
                    arr = src.read(1, window=win, boundless=True, fill_value=np.nan).astype(np.float64)

                    if src.nodata is not None:
                        try:
                            nd = float(src.nodata)
                            if math.isfinite(nd):
                                arr[np.isclose(arr, nd, atol=1e-6)] = np.nan
                        except (TypeError, ValueError):
                            pass
                    arr[(~np.isfinite(arr)) | (arr <= -500.0) | (arr >= 9000.0)] = np.nan

                    center_val = float(arr[1, 1])
                    if not math.isfinite(center_val):
                        continue

                    # Bilinear interpolation using pixel-center fractional offset
                    dx_f = (col_f - 0.5) - math.floor(col_f - 0.5)
                    dy_f = (row_f - 0.5) - math.floor(row_f - 0.5)
                    c_lo = 0 if (col_f - r0 * 0 - (c0 + 0.5)) < 0 else 1
                    r_lo = 0 if (row_f - (r0 + 0.5)) < 0 else 1
                    z00 = arr[r_lo, c_lo]
                    z10 = arr[r_lo, c_lo + 1]
                    z01 = arr[r_lo + 1, c_lo]
                    z11 = arr[r_lo + 1, c_lo + 1]
                    if all(math.isfinite(float(v)) for v in (z00, z10, z01, z11)):
                        z_m = (
                            float(z00) * (1.0 - dx_f) * (1.0 - dy_f)
                            + float(z10) * dx_f * (1.0 - dy_f)
                            + float(z01) * (1.0 - dx_f) * dy_f
                            + float(z11) * dx_f * dy_f
                        )
                    else:
                        z_m = center_val

                    # Local slope from 3x3 Horn/central-difference gradient
                    res_x = abs(float(src.res[0]))
                    res_y = abs(float(src.res[1]))
                    if getattr(src.crs, "is_geographic", False):
                        res_x *= 111320.0 * max(0.1, math.cos(math.radians(lat)))
                        res_y *= 111320.0

                    slope_deg = None
                    slope_pct = None
                    aspect_deg = None
                    if res_x > 0 and res_y > 0:
                        dz_dx = None
                        dz_dy = None
                        if math.isfinite(arr[1, 0]) and math.isfinite(arr[1, 2]):
                            dz_dx = (float(arr[1, 2]) - float(arr[1, 0])) / (2.0 * res_x)
                        elif math.isfinite(arr[1, 2]):
                            dz_dx = (float(arr[1, 2]) - center_val) / res_x
                        elif math.isfinite(arr[1, 0]):
                            dz_dx = (center_val - float(arr[1, 0])) / res_x

                        if math.isfinite(arr[0, 1]) and math.isfinite(arr[2, 1]):
                            dz_dy = (float(arr[0, 1]) - float(arr[2, 1])) / (2.0 * res_y)
                        elif math.isfinite(arr[0, 1]):
                            dz_dy = (float(arr[0, 1]) - center_val) / res_y
                        elif math.isfinite(arr[2, 1]):
                            dz_dy = (center_val - float(arr[2, 1])) / res_y

                        if dz_dx is not None and dz_dy is not None:
                            grad = math.hypot(dz_dx, dz_dy)
                            slope_deg = round(math.degrees(math.atan(grad)), 2)
                            slope_pct = round(grad * 100.0, 2)
                            if grad > 1e-6:
                                # Downslope azimuth clockwise from North
                                asp = math.degrees(math.atan2(-dz_dx, -dz_dy))
                                aspect_deg = round((asp + 360.0) % 360.0, 1)

                    return {
                        "found": True,
                        "utm_epsg": site_config.utm_epsg,
                        "utm_label": site_config.utm_label,
                        "lon": round(float(lon), 7),
                        "lat": round(float(lat), 7),
                        "x_utm": round(x_utm, 3),
                        "y_utm": round(y_utm, 3),
                        "z_m": round(float(z_m), 3),
                        "slope_deg": slope_deg,
                        "slope_pct": slope_pct,
                        "aspect_deg": aspect_deg,
                        "source_label": layer["label"],
                        "source_area": layer["area"],
                        "source_date": layer["date_label"],
                        "filename": layer["filename"],
                        "layer_id": layer["id"],
                    }
            except Exception:
                continue

        base_resp["message"] = "Titik berada di luar cakupan data DEM LiDAR."
        return base_resp

    def sample_profile(
        self,
        points: List[Tuple[float, float]],
        layer_id: str = "all",
        num_samples: int = 200,
    ) -> Dict[str, Any]:
        """Sample an elevation cross-section along a polyline [(lon, lat), ...] in UTM 51S."""
        if len(points) < 2:
            raise ValueError("Minimal 2 titik koordinat diperlukan untuk membuat cross-section.")
        if len(points) > 50:
            raise ValueError("Maksimal 50 titik simpul per cross-section.")

        n_samples = max(20, min(400, int(num_samples or 200)))

        # Convert vertices to UTM 51S for metric distance interpolation
        vx: List[float] = []
        vy: List[float] = []
        for lon, lat in points:
            ux, uy = self._wgs84_to_utm51s(float(lon), float(lat))
            vx.append(ux)
            vy.append(uy)

        cum_dists = [0.0]
        for i in range(1, len(vx)):
            seg_len = math.hypot(vx[i] - vx[i - 1], vy[i] - vy[i - 1])
            cum_dists.append(cum_dists[-1] + seg_len)
        total_len = cum_dists[-1]
        if total_len < 0.05:
            raise ValueError("Panjang garis cross-section terlalu pendek (< 5 cm).")

        sample_dists = [total_len * i / (n_samples - 1) for i in range(n_samples)]
        sx: List[float] = []
        sy: List[float] = []
        seg_idx = 0
        for d in sample_dists:
            while seg_idx < len(cum_dists) - 2 and d > cum_dists[seg_idx + 1]:
                seg_idx += 1
            d0 = cum_dists[seg_idx]
            d1 = cum_dists[seg_idx + 1]
            t = 0.0 if (d1 - d0) <= 1e-9 else (d - d0) / (d1 - d0)
            sx.append(vx[seg_idx] + t * (vx[seg_idx + 1] - vx[seg_idx]))
            sy.append(vy[seg_idx] + t * (vy[seg_idx + 1] - vy[seg_idx]))

        slons, slats = self._utm51s_to_wgs84_batch(sx, sy)
        z_vals: List[Optional[float]] = [None] * n_samples
        src_labels: List[Optional[str]] = [None] * n_samples

        if rasterio is not None and np is not None:
            candidates = self._get_candidates(layer_id)
            min_lon, max_lon = min(slons), max(slons)
            min_lat, max_lat = min(slats), max(slats)
            eps = 1e-5
            for layer in candidates:
                b = layer["bounds_wgs84"]
                if b[2] < min_lon - eps or b[0] > max_lon + eps or b[3] < min_lat - eps or b[1] > max_lat + eps:
                    continue
                pending_idx = [
                    i
                    for i in range(n_samples)
                    if z_vals[i] is None
                    and (b[0] - eps <= slons[i] <= b[2] + eps)
                    and (b[1] - eps <= slats[i] <= b[3] + eps)
                ]
                if not pending_idx:
                    continue
                try:
                    with rasterio.open(layer["path"]) as src:
                        if src.crs is None:
                            continue
                        p_lons = [slons[i] for i in pending_idx]
                        p_lats = [slats[i] for i in pending_idx]
                        rxs, rys = warp_transform("EPSG:4326", src.crs, p_lons, p_lats)
                        sampled = list(src.sample(zip(rxs, rys)))
                        for idx_pos, raw_arr in zip(pending_idx, sampled):
                            val = float(raw_arr[0]) if len(raw_arr) else float("nan")
                            if self._is_valid_elev(val, src.nodata):
                                z_vals[idx_pos] = round(val, 3)
                                src_labels[idx_pos] = layer["label"]
                except Exception:
                    continue
                if all(v is not None for v in z_vals):
                    break

        samples: List[Dict[str, Any]] = []
        valid_zs: List[float] = []
        sources_seen: List[str] = []
        for i in range(n_samples):
            z_cur = z_vals[i]
            if z_cur is not None:
                valid_zs.append(z_cur)
            if src_labels[i] and src_labels[i] not in sources_seen:
                sources_seen.append(src_labels[i])

            slope_deg = None
            if i > 0 and z_cur is not None and z_vals[i - 1] is not None:
                dd = sample_dists[i] - sample_dists[i - 1]
                if dd > 1e-6:
                    slope_deg = round(math.degrees(math.atan(abs(z_cur - z_vals[i - 1]) / dd)), 2)

            samples.append(
                {
                    "dist_m": round(sample_dists[i], 2),
                    "x_utm": round(sx[i], 3),
                    "y_utm": round(sy[i], 3),
                    "lon": round(slons[i], 7),
                    "lat": round(slats[i], 7),
                    "z_m": z_cur,
                    "slope_deg": slope_deg,
                    "source": src_labels[i],
                }
            )

        first_valid = next((s for s in samples if s["z_m"] is not None), None)
        last_valid = next((s for s in reversed(samples) if s["z_m"] is not None), None)
        min_z = round(min(valid_zs), 3) if valid_zs else None
        max_z = round(max(valid_zs), 3) if valid_zs else None
        relief_m = round(max_z - min_z, 3) if (min_z is not None and max_z is not None) else None
        delta_z_m = (
            round(last_valid["z_m"] - first_valid["z_m"], 3)
            if (first_valid is not None and last_valid is not None)
            else None
        )
        overall_slope_deg = None
        overall_slope_pct = None
        if first_valid is not None and last_valid is not None:
            span_d = last_valid["dist_m"] - first_valid["dist_m"]
            if span_d > 1e-6:
                grad = abs(last_valid["z_m"] - first_valid["z_m"]) / span_d
                overall_slope_deg = round(math.degrees(math.atan(grad)), 2)
                overall_slope_pct = round(grad * 100.0, 2)

        # Build vertex markers (A, B, C, ...) with exact cumulative distance and interpolated elevation on profile
        vertices: List[Dict[str, Any]] = []
        for v_idx, d_v in enumerate(cum_dists):
            lbl = chr(65 + v_idx) if v_idx < 26 else f"P{v_idx + 1}"
            v_z: Optional[float] = None
            if samples:
                # Find nearest sample by distance
                nearest = min(samples, key=lambda s: abs(s["dist_m"] - d_v))
                v_z = nearest["z_m"]
            vertices.append(
                {
                    "label": lbl,
                    "dist_m": round(d_v, 2),
                    "x_utm": round(vx[v_idx], 3),
                    "y_utm": round(vy[v_idx], 3),
                    "lon": round(float(points[v_idx][0]), 7),
                    "lat": round(float(points[v_idx][1]), 7),
                    "z_m": v_z,
                }
            )

        return {
            "total_length_m": round(total_len, 2),
            "sample_count": n_samples,
            "valid_samples": len(valid_zs),
            "min_z": min_z,
            "max_z": max_z,
            "relief_m": relief_m,
            "delta_z_m": delta_z_m,
            "overall_slope_deg": overall_slope_deg,
            "overall_slope_pct": overall_slope_pct,
            "sources": sources_seen,
            "vertices": vertices,
            "samples": samples,
        }


_default_ortho_dir = os.environ.get("ORTHO_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "ortho-data"))
_default_dem_dir = os.environ.get("DEM_DIR") or os.path.join(_default_ortho_dir, "dem")
_default_cache_dir = os.path.join(
    os.environ.get("TILE_CACHE_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "tile-cache")),
    "dem",
)
dem_service = DemTileService(dem_dir=_default_dem_dir, cache_dir=_default_cache_dir)
