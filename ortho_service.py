from collections import OrderedDict
import datetime
import hashlib
import io
import json
import math
import os
import posixpath
import re
import shutil
import sqlite3
import subprocess
import threading
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Dict, List, Optional, Tuple

try:
    import numpy as np
except ImportError:
    np = None

try:
    from PIL import Image
except ImportError:
    Image = None

try:
    # Ensure rasterio uses its own bundled proj_data / gdal_data instead of legacy host CAD/Surpac env vars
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
    from rasterio.warp import transform_bounds
except ImportError:
    rasterio = None

SUPPORTED_ORTHO_EXTS = {".kmz", ".tif", ".tiff", ".ecw", ".jp2", ".mbtiles"}
SHORT_MONTHS_ID = ["", "Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]

WEEK_FILENAME_RE = re.compile(
    r"(?P<year>20\d{2})[-_\s]*(?:week|wk|w)[-_\s]*(?P<week>\d{1,2})(?:[-_\s]+(?P<area>.+))?$",
    re.IGNORECASE,
)

WEB_MERCATOR_HALF_WORLD = 20037508.342789244
EARTH_RADIUS_M = 6378137.0


def xyz_to_mercator_bounds(z: int, x: int, y: int) -> Tuple[float, float, float, float]:
    """Convert XYZ slippy map tile indices into EPSG:3857 (minx, miny, maxx, maxy)."""
    n = 2**z
    tile_size = (2.0 * WEB_MERCATOR_HALF_WORLD) / n
    minx = -WEB_MERCATOR_HALF_WORLD + x * tile_size
    maxx = minx + tile_size
    maxy = WEB_MERCATOR_HALF_WORLD - y * tile_size
    miny = maxy - tile_size
    return minx, miny, maxx, maxy


def xyz_to_wgs84_bounds(z: int, x: int, y: int) -> Tuple[float, float, float, float]:
    """Convert XYZ slippy map tile indices into WGS84 (west, south, east, north)."""
    n = float(2**z)
    west = (x / n) * 360.0 - 180.0
    east = ((x + 1) / n) * 360.0 - 180.0
    north_rad = math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n)))
    south_rad = math.atan(math.sinh(math.pi * (1.0 - 2.0 * (y + 1) / n)))
    return west, math.degrees(south_rad), east, math.degrees(north_rad)


def wgs84_to_mercator_bounds(west: float, south: float, east: float, north: float) -> List[float]:
    def lon_to_x(lon: float) -> float:
        return math.radians(lon) * EARTH_RADIUS_M

    def lat_to_y(lat: float) -> float:
        clamped = max(-85.05112878, min(85.05112878, lat))
        return math.log(math.tan(math.pi / 4.0 + math.radians(clamped) / 2.0)) * EARTH_RADIUS_M

    return [lon_to_x(west), lat_to_y(south), lon_to_x(east), lat_to_y(north)]


def iso_week_date_range(year: int, week: int) -> Tuple[Optional[str], Optional[str], str]:
    try:
        start_dt = datetime.date.fromisocalendar(year, week, 1)
        end_dt = datetime.date.fromisocalendar(year, week, 7)
        if start_dt.month == end_dt.month:
            human = f"{start_dt.day}–{end_dt.day} {SHORT_MONTHS_ID[end_dt.month]} {end_dt.year}"
        else:
            human = (
                f"{start_dt.day} {SHORT_MONTHS_ID[start_dt.month]} – "
                f"{end_dt.day} {SHORT_MONTHS_ID[end_dt.month]} {end_dt.year}"
            )
        return start_dt.isoformat(), end_dt.isoformat(), human
    except ValueError:
        return None, None, f"Minggu {week}"


def parse_ortho_filename(filename: str, fallback_mtime: float = 0.0) -> Dict[str, Any]:
    stem, ext = os.path.splitext(os.path.basename(filename))
    m = WEEK_FILENAME_RE.match(stem.strip())
    if m:
        year = int(m.group("year"))
        week = max(1, min(53, int(m.group("week"))))
        raw_area = (m.group("area") or "").strip(" -_")
        area = " ".join(raw_area.replace("_", " ").split()).upper() if raw_area else ""
        is_standard = True
    else:
        dt = datetime.datetime.fromtimestamp(fallback_mtime) if fallback_mtime > 0 else datetime.datetime.now()
        iso_cal = dt.isocalendar()
        year = int(iso_cal[0])
        week = int(iso_cal[1])
        area = stem.strip().upper()
        is_standard = False

    w_start, w_end, range_label = iso_week_date_range(year, week)
    if area:
        week_display = f"Week {week:02d} ({area}) • {range_label}"
        short_title = f"{year}-Week{week:02d} ({area})"
    else:
        week_display = f"Week {week:02d} • {range_label}"
        short_title = f"{year}-Week{week:02d}"

    return {
        "year": year,
        "week": week,
        "area": area,
        "is_standard_name": is_standard,
        "week_start": w_start,
        "week_end": w_end,
        "date_range_label": range_label,
        "week_label": week_display,
        "title": short_title,
        "ext": ext.lower(),
    }


def _make_transparent_tile_bytes() -> bytes:
    if Image is not None:
        img = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
        buf = io.BytesIO()
        img.save(buf, format="WEBP", lossless=True)
        return buf.getvalue()
    return (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
        b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
    )


# ── NATIVE KMZ (GROUND OVERLAY & SUPEROVERLAY PYRAMID) PARSER ─────────────────
def _local_tag(elem: ET.Element) -> str:
    t = elem.tag
    return t.split("}", 1)[1] if "}" in t else t


def _find_child_text(parent: ET.Element, name: str) -> Optional[str]:
    for ch in parent:
        if _local_tag(ch) == name and ch.text:
            return ch.text.strip()
    return None


def _resolve_zip_href(current_kml_path: str, href: str, zip_names_set: set, lower_map: Dict[str, str]) -> Optional[str]:
    if not href or href.startswith(("http://", "https://")):
        return None
    clean_href = href.split("#", 1)[0].split("?", 1)[0].replace("\\", "/").strip()
    base_dir = posixpath.dirname(current_kml_path)
    joined = posixpath.normpath(posixpath.join(base_dir, clean_href)) if base_dir else posixpath.normpath(clean_href)
    joined = joined.lstrip("/")
    if joined in zip_names_set:
        return joined
    if clean_href.lstrip("/") in zip_names_set:
        return clean_href.lstrip("/")
    return lower_map.get(joined.lower()) or lower_map.get(clean_href.lstrip("/").lower())


def index_kmz_overlays(kmz_path: str) -> Dict[str, Any]:
    """
    Parse a .kmz archive (both single GroundOverlay and multi-level nested SuperOverlay pyramids
    exported by Agisoft Metashape / Pix4D / Global Mapper / DJI Terra / Google Earth).
    """
    overlays: List[Dict[str, Any]] = []
    with zipfile.ZipFile(kmz_path, "r") as zf:
        namelist = zf.namelist()
        zip_names_set = set(namelist)
        lower_map = {n.lower(): n for n in namelist}

        kml_candidates = [n for n in namelist if n.lower().endswith(".kml")]
        if not kml_candidates:
            raise ValueError("Tidak ditemukan file .kml di dalam arsip .kmz.")

        root_kml = next((n for n in kml_candidates if os.path.basename(n).lower() == "doc.kml"), kml_candidates[0])
        queue = [root_kml]
        visited_kmls = set()

        while queue:
            kml_name = queue.pop(0)
            if kml_name in visited_kmls:
                continue
            visited_kmls.add(kml_name)

            try:
                raw_xml = zf.read(kml_name)
                root_el = ET.fromstring(raw_xml)
            except Exception:
                continue

            for elem in root_el.iter():
                tag = _local_tag(elem)

                if tag == "NetworkLink":
                    for sub in elem:
                        if _local_tag(sub) in ("Link", "Url"):
                            href = _find_child_text(sub, "href")
                            if href:
                                target_kml = _resolve_zip_href(kml_name, href, zip_names_set, lower_map)
                                if target_kml and target_kml.lower().endswith(".kml") and target_kml not in visited_kmls:
                                    queue.append(target_kml)

                elif tag == "GroundOverlay":
                    icon_href = None
                    west = south = east = north = None
                    rotation = 0.0
                    draw_order = 0

                    do_txt = _find_child_text(elem, "drawOrder")
                    if do_txt:
                        try:
                            draw_order = int(float(do_txt))
                        except ValueError:
                            pass

                    for sub in elem:
                        stag = _local_tag(sub)
                        if stag == "Icon":
                            icon_href = _find_child_text(sub, "href")
                        elif stag == "LatLonBox":
                            try:
                                north = float(_find_child_text(sub, "north") or "")
                                south = float(_find_child_text(sub, "south") or "")
                                east = float(_find_child_text(sub, "east") or "")
                                west = float(_find_child_text(sub, "west") or "")
                                rot_txt = _find_child_text(sub, "rotation")
                                if rot_txt:
                                    rotation = float(rot_txt)
                            except ValueError:
                                pass
                        elif stag == "LatLonQuad":
                            coords_txt = _find_child_text(sub, "coordinates")
                            if coords_txt:
                                pts = []
                                for tok in coords_txt.split():
                                    parts = tok.split(",")
                                    if len(parts) >= 2:
                                        try:
                                            pts.append((float(parts[0]), float(parts[1])))
                                        except ValueError:
                                            pass
                                if len(pts) >= 4:
                                    west = min(p[0] for p in pts)
                                    east = max(p[0] for p in pts)
                                    south = min(p[1] for p in pts)
                                    north = max(p[1] for p in pts)

                    if icon_href and None not in (west, south, east, north):
                        img_member = _resolve_zip_href(kml_name, icon_href, zip_names_set, lower_map)
                        if img_member and east > west and north > south:
                            overlays.append(
                                {
                                    "href": img_member,
                                    "west": west,
                                    "south": south,
                                    "east": east,
                                    "north": north,
                                    "lon_span": east - west,
                                    "lat_span": north - south,
                                    "rotation": rotation,
                                    "draw_order": draw_order,
                                }
                            )

        # If a non-standard KMZ kept separate KMLs without NetworkLink tags, scan remaining KMLs too
        if not overlays and len(kml_candidates) > 1:
            for extra_kml in kml_candidates:
                if extra_kml in visited_kmls:
                    continue
                try:
                    root_el = ET.fromstring(zf.read(extra_kml))
                except Exception:
                    continue
                for elem in root_el.iter():
                    if _local_tag(elem) == "GroundOverlay":
                        icon_href = None
                        west = south = east = north = None
                        for sub in elem:
                            stag = _local_tag(sub)
                            if stag == "Icon":
                                icon_href = _find_child_text(sub, "href")
                            elif stag == "LatLonBox":
                                try:
                                    north = float(_find_child_text(sub, "north") or "")
                                    south = float(_find_child_text(sub, "south") or "")
                                    east = float(_find_child_text(sub, "east") or "")
                                    west = float(_find_child_text(sub, "west") or "")
                                except ValueError:
                                    pass
                        if icon_href and None not in (west, south, east, north):
                            img_member = _resolve_zip_href(extra_kml, icon_href, zip_names_set, lower_map)
                            if img_member and east > west and north > south:
                                overlays.append(
                                    {
                                        "href": img_member,
                                        "west": west,
                                        "south": south,
                                        "east": east,
                                        "north": north,
                                        "lon_span": east - west,
                                        "lat_span": north - south,
                                        "rotation": 0.0,
                                        "draw_order": 0,
                                    }
                                )

    if not overlays:
        raise ValueError("Tidak ditemukan GroundOverlay citra raster di dalam file .kmz.")

    min_w = min(o["west"] for o in overlays)
    min_s = min(o["south"] for o in overlays)
    max_e = max(o["east"] for o in overlays)
    max_n = max(o["north"] for o in overlays)

    return {
        "bounds_wgs84": [round(min_w, 6), round(min_s, 6), round(max_e, 6), round(max_n, 6)],
        "bounds_3857": wgs84_to_mercator_bounds(min_w, min_s, max_e, max_n),
        "overlays": overlays,
    }


class OrthoTileService:
    def __init__(
        self,
        ortho_dir: Optional[str] = None,
        cache_dir: Optional[str] = None,
        max_cache_gb: float = 10.0,
        default_epsg: int = 32751,
    ) -> None:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        self.ortho_dir = ortho_dir or os.environ.get("ORTHO_DIR", os.path.join(base_dir, "ortho-data"))
        self.cache_dir = cache_dir or os.environ.get("TILE_CACHE_DIR", os.path.join(base_dir, "tile-cache"))
        self.max_cache_bytes = int(float(os.environ.get("MAX_TILE_CACHE_GB", max_cache_gb)) * (1024**3))
        self.default_epsg = int(os.environ.get("UTM_EPSG", default_epsg))
        self._meta_cache: Dict[str, Tuple[float, int, Dict[str, Any]]] = {}
        self._id_to_path: Dict[str, str] = {}
        self._kmz_img_lru: "OrderedDict[Tuple[str, str], Any]" = OrderedDict()
        self._lock = threading.Lock()
        self._writes_since_prune = 0
        self._transparent_tile: Optional[bytes] = None

    def configure(
        self,
        ortho_dir: Optional[str] = None,
        cache_dir: Optional[str] = None,
        max_cache_bytes: Optional[int] = None,
    ) -> None:
        with self._lock:
            if ortho_dir is not None:
                self.ortho_dir = ortho_dir
            if cache_dir is not None:
                self.cache_dir = cache_dir
            if max_cache_bytes is not None:
                self.max_cache_bytes = max_cache_bytes
            self._meta_cache.clear()
            self._id_to_path.clear()
            self._kmz_img_lru.clear()

    def get_transparent_tile(self) -> Tuple[bytes, str]:
        if self._transparent_tile is None:
            self._transparent_tile = _make_transparent_tile_bytes()
        mime = "image/webp" if Image is not None else "image/png"
        return self._transparent_tile, mime

    def _inspect_file_metadata(self, full_path: str, rel_path: str, mtime: float, fsize: int) -> Dict[str, Any]:
        parsed = parse_ortho_filename(os.path.basename(full_path), fallback_mtime=mtime)
        rel_norm = rel_path.replace("\\", "/")
        slug_base = re.sub(r"[^a-zA-Z0-9_-]+", "_", os.path.splitext(rel_norm)[0]).strip("_")
        short_hash = hashlib.sha1(rel_norm.encode("utf-8")).hexdigest()[:6]
        layer_id = f"{slug_base}_{short_hash}" if ("/" in rel_norm or parsed["ext"] != ".tif") else slug_base

        ext = parsed["ext"]
        bounds_wgs84: Optional[List[float]] = None
        bounds_3857: Optional[List[float]] = None
        kmz_overlays: Optional[List[Dict[str, Any]]] = None
        driver_ready = False
        driver_note = ""

        if ext == ".kmz":
            if Image is None or np is None:
                driver_ready = False
                driver_note = "Pillow / NumPy belum tersedia untuk membaca .kmz."
            else:
                try:
                    kmz_info = index_kmz_overlays(full_path)
                    driver_ready = True
                    bounds_wgs84 = kmz_info["bounds_wgs84"]
                    bounds_3857 = kmz_info["bounds_3857"]
                    kmz_overlays = kmz_info["overlays"]
                except Exception as err:
                    driver_ready = False
                    driver_note = f"KMZ tidak berisi GroundOverlay raster: {err}"
        elif ext == ".mbtiles":
            try:
                conn = sqlite3.connect(f"file:{full_path}?mode=ro", uri=True, timeout=5.0)
                meta = dict(conn.execute("SELECT name, value FROM metadata").fetchall())
                conn.close()
                driver_ready = True
                if "bounds" in meta:
                    parts = [float(x) for x in meta["bounds"].split(",")]
                    if len(parts) == 4:
                        bounds_wgs84 = [round(v, 6) for v in parts]
            except Exception as err:
                driver_ready = False
                driver_note = f"Gagal membaca metadata MBTiles: {err}"
        elif rasterio is not None:
            try:
                with rasterio.open(full_path) as src:
                    driver_ready = True
                    src_crs = src.crs or f"EPSG:{self.default_epsg}"
                    b_wgs = transform_bounds(src_crs, "EPSG:4326", *src.bounds, densify_pts=8)
                    b_3857 = transform_bounds(src_crs, "EPSG:3857", *src.bounds, densify_pts=8)
                    bounds_wgs84 = [round(float(v), 6) for v in b_wgs]
                    bounds_3857 = [float(v) for v in b_3857]
            except Exception as err:
                sys_meta = self._inspect_via_system_gdal(full_path) if ext == ".ecw" else None
                if sys_meta is not None:
                    driver_ready = True
                    bounds_wgs84 = sys_meta["bounds_wgs84"]
                    bounds_3857 = sys_meta["bounds_3857"]
                else:
                    driver_ready = False
                    if ext == ".ecw":
                        driver_note = (
                            "Format .ecw memerlukan SDK proprietary. Gunakan file .kmz atau .tif (COG) "
                            "agar langsung tampil ringan tanpa SDK tambahan."
                        )
                    else:
                        driver_note = f"Raster belum dapat dibuka: {err}"
        else:
            driver_ready = False
            driver_note = "Modul rasterio belum terpasang."

        return {
            "id": layer_id,
            "filename": os.path.basename(full_path),
            "rel_path": rel_norm,
            "size_mb": round(fsize / (1024 * 1024), 2),
            "mtime": int(mtime),
            "driver_ready": driver_ready,
            "driver_note": driver_note,
            "bounds_wgs84": bounds_wgs84,
            "_bounds_3857": bounds_3857,
            "_kmz_overlays": kmz_overlays,
            "_cache_sig": hashlib.sha1(f"{rel_norm}|{int(mtime)}|{fsize}".encode("utf-8")).hexdigest()[:12],
            **parsed,
        }

    def _inspect_via_system_gdal(self, full_path: str) -> Optional[Dict[str, List[float]]]:
        gdalinfo_bin = shutil.which("gdalinfo")
        if not gdalinfo_bin:
            return None
        try:
            proc = subprocess.run(
                [gdalinfo_bin, "-json", full_path],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if proc.returncode != 0:
                return None
            info = json.loads(proc.stdout)
            wgs_ext = info.get("wgs84Extent", {}).get("coordinates", [])
            if wgs_ext and wgs_ext[0]:
                lons = [pt[0] for pt in wgs_ext[0]]
                lats = [pt[1] for pt in wgs_ext[0]]
                b_wgs = [round(min(lons), 6), round(min(lats), 6), round(max(lons), 6), round(max(lats), 6)]
                b_3857 = wgs84_to_mercator_bounds(*b_wgs)
                return {"bounds_wgs84": b_wgs, "bounds_3857": b_3857}
        except Exception:
            return None
        return None

    def _ensure_cog_for_ecw(self, full_path: str, layer_id: str, cache_sig: str) -> Optional[str]:
        cog_dir = os.path.join(self.cache_dir, "_cog")
        os.makedirs(cog_dir, exist_ok=True)
        cog_path = os.path.join(cog_dir, f"{layer_id}_{cache_sig}.tif")
        if os.path.isfile(cog_path):
            return cog_path

        gdal_translate_bin = shutil.which("gdal_translate")
        if not gdal_translate_bin:
            return None

        with self._lock:
            if os.path.isfile(cog_path):
                return cog_path
            tmp_cog = f"{cog_path}.building.tif"
            proc = subprocess.run(
                [
                    gdal_translate_bin,
                    "-of", "COG",
                    "-co", "COMPRESS=JPEG",
                    "-co", "QUALITY=85",
                    "-co", "BIGTIFF=IF_SAFER",
                    "-co", "NUM_THREADS=ALL_CPUS",
                    "-a_srs", f"EPSG:{self.default_epsg}",
                    full_path,
                    tmp_cog,
                ],
                capture_output=True,
                text=True,
                timeout=900,
            )
            if proc.returncode == 0 and os.path.isfile(tmp_cog):
                os.replace(tmp_cog, cog_path)
                return cog_path
            return None

    def list_catalog(self) -> Dict[str, Any]:
        layers: List[Dict[str, Any]] = []
        id_map: Dict[str, str] = {}

        if os.path.isdir(self.ortho_dir):
            for root, dirs, files in os.walk(self.ortho_dir):
                # Exclude LiDAR DEM subfolders so DEM GeoTIFFs never appear in the Orthophoto dropdown
                dirs[:] = [
                    d for d in dirs
                    if d.lower() not in ("dem", "dems", "lidar", "terrain") and not d.startswith(".")
                ]
                for fname in files:
                    ext = os.path.splitext(fname)[1].lower()
                    if ext not in SUPPORTED_ORTHO_EXTS or fname.startswith(".") or fname.startswith("~$"):
                        continue
                    stem = os.path.splitext(fname)[0]
                    if re.search(r"(?:^|[-_\s])dem(?:[-_\s]|$)", stem, re.IGNORECASE):
                        continue
                    full_path = os.path.join(root, fname)
                    try:
                        st = os.stat(full_path)
                    except OSError:
                        continue
                    rel_path = os.path.relpath(full_path, self.ortho_dir)

                    with self._lock:
                        cached = self._meta_cache.get(full_path)
                        if cached and cached[0] == st.st_mtime and cached[1] == st.st_size:
                            meta = cached[2]
                        else:
                            meta = self._inspect_file_metadata(full_path, rel_path, st.st_mtime, st.st_size)
                            self._meta_cache[full_path] = (st.st_mtime, st.st_size, meta)

                    id_map[meta["id"]] = full_path
                    public_meta = {k: v for k, v in meta.items() if not k.startswith("_")}
                    layers.append(public_meta)

        # Prefer ready layers (.kmz / .tif) ahead of unready .ecw if both exist for the exact same week!
        with self._lock:
            self._id_to_path = id_map

        layers.sort(
            key=lambda item: (
                -item["year"],
                -item["week"],
                0 if item["driver_ready"] else 1,
                item["area"],
                item["filename"],
            )
        )
        years = sorted({item["year"] for item in layers}, reverse=True)

        by_year: Dict[str, List[Dict[str, Any]]] = {}
        for item in layers:
            yk = str(item["year"])
            by_year.setdefault(yk, []).append(item)

        return {
            "ortho_dir": self.ortho_dir,
            "total_layers": len(layers),
            "years": years,
            "by_year": by_year,
            "layers": layers,
        }

    def _resolve_layer(self, layer_id: str) -> Optional[Tuple[str, Dict[str, Any]]]:
        with self._lock:
            path = self._id_to_path.get(layer_id)
        if not path or not os.path.isfile(path):
            self.list_catalog()
            with self._lock:
                path = self._id_to_path.get(layer_id)
        if not path or not os.path.isfile(path):
            return None
        with self._lock:
            cached = self._meta_cache.get(path)
        if not cached:
            return None
        return path, cached[2]

    def _load_kmz_member_rgba(self, kmz_path: str, member_href: str, total_overlays: int) -> Optional[Any]:
        """Decode an image inside a KMZ into a numpy RGBA uint8 array, caching large single-image KMZs."""
        cache_key = (kmz_path, member_href)
        if total_overlays <= 8:
            with self._lock:
                if cache_key in self._kmz_img_lru:
                    self._kmz_img_lru.move_to_end(cache_key)
                    return self._kmz_img_lru[cache_key]

        try:
            with zipfile.ZipFile(kmz_path, "r") as zf:
                raw_img = zf.read(member_href)
            Image.MAX_IMAGE_PIXELS = 400_000_000
            pil_img = Image.open(io.BytesIO(raw_img))
            has_alpha = pil_img.mode in ("RGBA", "LA") or ("transparency" in pil_img.info)
            rgba_img = pil_img.convert("RGBA")
            arr = np.array(rgba_img, dtype=np.uint8)
            if not has_alpha:
                # Make pure black [0,0,0] unmasked collar transparent
                black_mask = (arr[:, :, 0] == 0) & (arr[:, :, 1] == 0) & (arr[:, :, 2] == 0)
                if np.any(black_mask):
                    arr = arr.copy()
                    arr[black_mask, 3] = 0
        except Exception as err:
            print(f"[KMZ Image Error] {kmz_path}:{member_href}: {err}")
            return None

        if total_overlays <= 8:
            with self._lock:
                self._kmz_img_lru[cache_key] = arr
                while len(self._kmz_img_lru) > 3:
                    self._kmz_img_lru.popitem(last=False)
        return arr

    def _render_kmz_tile(self, full_path: str, meta: Dict[str, Any], z: int, x: int, y: int) -> Optional[bytes]:
        overlays: List[Dict[str, Any]] = meta.get("_kmz_overlays") or []
        if not overlays or np is None or Image is None:
            return None

        t_west, t_south, t_east, t_north = xyz_to_wgs84_bounds(z, x, y)
        b_wgs = meta.get("bounds_wgs84")
        if b_wgs:
            if t_east <= b_wgs[0] or t_west >= b_wgs[2] or t_north <= b_wgs[1] or t_south >= b_wgs[3]:
                return None

        # 1. Filter overlays intersecting this XYZ tile
        hits = [
            ov
            for ov in overlays
            if not (t_east <= ov["west"] or t_west >= ov["east"] or t_north <= ov["south"] or t_south >= ov["north"])
        ]
        if not hits:
            return None

        # 2. Smart LOD selection for SuperOverlay pyramids:
        # Target tile longitude span is (t_east - t_west). Pick the best matching pyramid tier!
        if len(hits) > 1:
            tile_lon_span = t_east - t_west
            # Overlays with lon_span <= tile_lon_span * 1.45 have >= 1:1 sharpness (assuming >=256px KMZ tiles)
            sharp_enough = [ov for ov in hits if ov["lon_span"] <= tile_lon_span * 1.45]
            if sharp_enough:
                # Choose the coarsest tier among sharp-enough overlays so we read 1-4 tiles instead of hundreds!
                best_span = max(ov["lon_span"] for ov in sharp_enough)
                selected = [ov for ov in sharp_enough if ov["lon_span"] >= best_span * 0.52]
            else:
                # Zoomed in deeper than leaf level (e.g. Zoom 19-22): choose ONLY the finest leaf overlays!
                min_span = min(ov["lon_span"] for ov in hits)
                selected = [ov for ov in hits if ov["lon_span"] <= min_span * 1.85]
        else:
            selected = hits

        selected.sort(key=lambda ov: (ov["draw_order"], -ov["lon_span"]))

        # Precompute exact WGS84 coordinates for each pixel center of this 256x256 Web Mercator tile
        minx, miny, maxx, maxy = xyz_to_mercator_bounds(z, x, y)
        cols_lon = t_west + (np.arange(256, dtype=np.float64) + 0.5) / 256.0 * (t_east - t_west)
        rows_merc_y = maxy - (np.arange(256, dtype=np.float64) + 0.5) / 256.0 * (maxy - miny)
        rows_lat = np.degrees(np.arctan(np.sinh(rows_merc_y / EARTH_RADIUS_M)))

        canvas = np.zeros((256, 256, 4), dtype=np.uint8)
        total_ov_count = len(overlays)

        for ov in selected[:64]:
            src_arr = self._load_kmz_member_rgba(full_path, ov["href"], total_ov_count)
            if src_arr is None:
                continue
            img_h, img_w = src_arr.shape[:2]
            if img_h == 0 or img_w == 0:
                continue

            ov_w, ov_s, ov_e, ov_n = ov["west"], ov["south"], ov["east"], ov["north"]
            rot_deg = ov.get("rotation", 0.0)

            if abs(rot_deg) < 1e-4:
                # Fast vectorized bilinear sampling for standard north-up GroundOverlays
                col_mask = (cols_lon >= ov_w) & (cols_lon <= ov_e)
                row_mask = (rows_lat >= ov_s) & (rows_lat <= ov_n)
                if not (np.any(col_mask) and np.any(row_mask)):
                    continue

                c_idx = np.where(col_mask)[0]
                r_idx = np.where(row_mask)[0]

                fx = (cols_lon[c_idx] - ov_w) / (ov_e - ov_w) * img_w - 0.5
                fy = (ov_n - rows_lat[r_idx]) / (ov_n - ov_s) * img_h - 0.5

                x0 = np.clip(np.floor(fx).astype(np.int32), 0, img_w - 1)
                x1 = np.clip(x0 + 1, 0, img_w - 1)
                wx = np.clip(fx - np.floor(fx), 0.0, 1.0).astype(np.float32)[np.newaxis, :, np.newaxis]

                y0 = np.clip(np.floor(fy).astype(np.int32), 0, img_h - 1)
                y1 = np.clip(y0 + 1, 0, img_h - 1)
                wy = np.clip(fy - np.floor(fy), 0.0, 1.0).astype(np.float32)[:, np.newaxis, np.newaxis]

                p00 = src_arr[np.ix_(y0, x0)].astype(np.float32)
                p01 = src_arr[np.ix_(y0, x1)].astype(np.float32)
                p10 = src_arr[np.ix_(y1, x0)].astype(np.float32)
                p11 = src_arr[np.ix_(y1, x1)].astype(np.float32)

                top = p00 * (1.0 - wx) + p01 * wx
                bot = p10 * (1.0 - wx) + p11 * wx
                patch = np.clip(top * (1.0 - wy) + bot * wy, 0, 255).astype(np.uint8)

                dst_slice = canvas[np.ix_(r_idx, c_idx)]
                src_a = patch[:, :, 3:4].astype(np.float32) / 255.0
                dst_a = dst_slice[:, :, 3:4].astype(np.float32) / 255.0
                out_a = src_a + dst_a * (1.0 - src_a)
                safe_out_a = np.where(out_a > 1e-5, out_a, 1.0)

                out_rgb = (patch[:, :, :3].astype(np.float32) * src_a + dst_slice[:, :, :3].astype(np.float32) * dst_a * (1.0 - src_a)) / safe_out_a
                merged = np.concatenate([np.clip(out_rgb, 0, 255).astype(np.uint8), np.clip(out_a * 255.0, 0, 255).astype(np.uint8)], axis=2)
                canvas[np.ix_(r_idx, c_idx)] = np.where(patch[:, :, 3:4] > 0, merged, dst_slice)
            else:
                # Rotated KML GroundOverlay (CCW degrees around center)
                cx_deg = 0.5 * (ov_w + ov_e)
                cy_deg = 0.5 * (ov_s + ov_n)
                rad = math.radians(rot_deg)
                cos_r, sin_r = math.cos(rad), math.sin(rad)

                grid_lon, grid_lat = np.meshgrid(cols_lon - cx_deg, rows_lat - cy_deg)
                # Inverse rotate by -rot_deg
                unrot_lon = grid_lon * cos_r + grid_lat * sin_r + cx_deg
                unrot_lat = -grid_lon * sin_r + grid_lat * cos_r + cy_deg

                valid = (unrot_lon >= ov_w) & (unrot_lon <= ov_e) & (unrot_lat >= ov_s) & (unrot_lat <= ov_n)
                if not np.any(valid):
                    continue
                sx = np.clip(((unrot_lon - ov_w) / (ov_e - ov_w) * img_w).astype(np.int32), 0, img_w - 1)
                sy = np.clip(((ov_n - unrot_lat) / (ov_n - ov_s) * img_h).astype(np.int32), 0, img_h - 1)
                sampled = src_arr[sy, sx]
                mask = valid & (sampled[:, :, 3] > 0)
                canvas[mask] = sampled[mask]

        if not np.any(canvas[:, :, 3] > 0):
            return None

        img = Image.fromarray(canvas, mode="RGBA")
        buf = io.BytesIO()
        img.save(buf, format="WEBP", quality=86, method=4)
        return buf.getvalue()

    def render_tile(self, layer_id: str, z: int, x: int, y: int) -> Tuple[bytes, str]:
        resolved = self._resolve_layer(layer_id)
        if not resolved:
            return self.get_transparent_tile()

        full_path, meta = resolved
        if not meta.get("driver_ready"):
            return self.get_transparent_tile()

        cache_subdir = os.path.join(self.cache_dir, f"{layer_id}_{meta['_cache_sig']}")
        cache_file = os.path.join(cache_subdir, str(z), str(x), f"{y}.webp")
        if os.path.isfile(cache_file):
            try:
                os.utime(cache_file, None)
                with open(cache_file, "rb") as fh:
                    return fh.read(), "image/webp"
            except OSError:
                pass

        ext = meta["ext"]
        if ext == ".mbtiles":
            return self._render_mbtiles_tile(full_path, z, x, y)

        if ext == ".kmz":
            tile_bytes = self._render_kmz_tile(full_path, meta, z, x, y)
            if not tile_bytes:
                return self.get_transparent_tile()
            self._save_tile_to_cache(cache_file, tile_bytes)
            return tile_bytes, "image/webp"

        if rasterio is None or np is None or Image is None:
            return self.get_transparent_tile()

        minx, miny, maxx, maxy = xyz_to_mercator_bounds(z, x, y)
        b3857 = meta.get("_bounds_3857")
        if b3857:
            if maxx <= b3857[0] or minx >= b3857[2] or maxy <= b3857[1] or miny >= b3857[3]:
                return self.get_transparent_tile()

        try:
            open_target = full_path
            if ext == ".ecw":
                try:
                    rasterio.open(full_path).close()
                except Exception:
                    converted = self._ensure_cog_for_ecw(full_path, layer_id, meta["_cache_sig"])
                    if not converted:
                        return self.get_transparent_tile()
                    open_target = converted

            tile_transform = transform_from_bounds(minx, miny, maxx, maxy, 256, 256)
            with rasterio.open(open_target) as src:
                has_explicit_alpha = src.count >= 4
                vrt_opts: Dict[str, Any] = {
                    "crs": "EPSG:3857",
                    "transform": tile_transform,
                    "width": 256,
                    "height": 256,
                    "resampling": Resampling.bilinear,
                    "add_alpha": not has_explicit_alpha,
                }
                with WarpedVRT(src, **vrt_opts) as vrt:
                    band_count = vrt.count
                    if band_count >= 4:
                        data = vrt.read([1, 2, 3, 4])
                        rgb = data[:3]
                        alpha = data[3]
                    elif band_count == 2:
                        data = vrt.read([1, 2])
                        rgb = np.stack([data[0], data[0], data[0]], axis=0)
                        alpha = data[1]
                    elif band_count == 3:
                        rgb = vrt.read([1, 2, 3])
                        alpha = vrt.read_masks(1)
                    else:
                        single = vrt.read(1)
                        rgb = np.stack([single, single, single], axis=0)
                        alpha = vrt.read_masks(1)

                    if rgb.dtype != np.uint8:
                        rgb_f = rgb.astype(np.float32)
                        valid_max = float(np.percentile(rgb_f, 99)) if np.any(alpha > 0) else 255.0
                        if valid_max <= 0:
                            valid_max = 255.0
                        if valid_max > 255.0:
                            rgb = np.clip((rgb_f / valid_max) * 255.0, 0, 255).astype(np.uint8)
                        else:
                            rgb = np.clip(rgb_f, 0, 255).astype(np.uint8)

                    if alpha.dtype != np.uint8:
                        alpha = np.clip(alpha, 0, 255).astype(np.uint8)

                    if src.nodata is None and band_count == 3:
                        near_black = (rgb[0] == 0) & (rgb[1] == 0) & (rgb[2] == 0)
                        alpha = np.where(near_black, np.uint8(0), alpha)

                    if not np.any(alpha > 0):
                        return self.get_transparent_tile()

                    rgba = np.transpose(np.concatenate([rgb, alpha[np.newaxis, :, :]], axis=0), (1, 2, 0))
                    img = Image.fromarray(rgba, mode="RGBA")
                    buf = io.BytesIO()
                    img.save(buf, format="WEBP", quality=86, method=4)
                    tile_bytes = buf.getvalue()
        except Exception as err:
            print(f"[OrthoTile Error] {layer_id} z={z} x={x} y={y}: {err}")
            return self.get_transparent_tile()

        self._save_tile_to_cache(cache_file, tile_bytes)
        return tile_bytes, "image/webp"

    def _save_tile_to_cache(self, cache_file: str, tile_bytes: bytes) -> None:
        try:
            os.makedirs(os.path.dirname(cache_file), exist_ok=True)
            tmp_file = f"{cache_file}.{os.getpid()}.tmp"
            with open(tmp_file, "wb") as fh:
                fh.write(tile_bytes)
            os.replace(tmp_file, cache_file)
            self._maybe_prune_cache()
        except OSError:
            pass

    def _render_mbtiles_tile(self, full_path: str, z: int, x: int, y: int) -> Tuple[bytes, str]:
        tms_y = (1 << z) - 1 - y
        try:
            conn = sqlite3.connect(f"file:{full_path}?mode=ro", uri=True, timeout=5.0)
            row = conn.execute(
                "SELECT tile_data FROM tiles WHERE zoom_level = ? AND tile_column = ? AND tile_row = ?",
                (z, x, tms_y),
            ).fetchone()
            conn.close()
            if not row or not row[0]:
                return self.get_transparent_tile()
            raw = bytes(row[0])
            mime = "image/png" if raw[:4] == b"\x89PNG" else ("image/webp" if raw[:4] == b"RIFF" else "image/jpeg")
            return raw, mime
        except Exception:
            return self.get_transparent_tile()

    def _maybe_prune_cache(self) -> None:
        with self._lock:
            self._writes_since_prune += 1
            if self._writes_since_prune < 100:
                return
            self._writes_since_prune = 0
        self.prune_cache_to_quota()

    def prune_cache_to_quota(self) -> int:
        if not os.path.isdir(self.cache_dir):
            return 0
        entries: List[Tuple[float, int, str]] = []
        total_bytes = 0
        for root, _, files in os.walk(self.cache_dir):
            for fname in files:
                fpath = os.path.join(root, fname)
                try:
                    st = os.stat(fpath)
                    total_bytes += st.st_size
                    entries.append((st.st_mtime, st.st_size, fpath))
                except OSError:
                    continue

        if total_bytes <= self.max_cache_bytes:
            return 0

        entries.sort(key=lambda item: item[0])
        removed = 0
        target_bytes = int(self.max_cache_bytes * 0.85)
        for _, sz, fpath in entries:
            if total_bytes <= target_bytes:
                break
            try:
                os.remove(fpath)
                total_bytes -= sz
                removed += 1
            except OSError:
                continue
        return removed


ortho_service = OrthoTileService()
