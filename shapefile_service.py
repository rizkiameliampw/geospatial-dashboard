import datetime
import io
import json
import math
import os
import re
import zipfile
from typing import Any, Dict, List, Optional, Tuple

try:
    import shapefile as pyshp
except ImportError:
    pyshp = None

try:
    from pyproj import CRS, Transformer
except ImportError:
    CRS = None
    Transformer = None

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

ALLOWED_LINE_STYLES = {"solid", "dashed", "flow_arrow", "road_casing"}
ALLOWED_POINT_SHAPES = {"circle", "triangle", "square", "diamond", "star"}


def _safe_hex(val: Any, default: str) -> str:
    s = str(val or "").strip()
    return s if HEX_COLOR_RE.match(s) else default


def _safe_float(val: Any, default: float, lo: float, hi: float) -> float:
    try:
        num = float(val)
        if not math.isfinite(num):
            return default
        return max(lo, min(hi, num))
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(round(float(val)))))
    except (TypeError, ValueError):
        return default


def default_vector_style(geom_type: str) -> Dict[str, Any]:
    gt = (geom_type or "polygon").lower()
    if gt == "line":
        return {
            "color": "#2dd4bf",
            "casing_color": "#0f172a",
            "line_width": 2.8,
            "line_style": "solid",  # solid | dashed | flow_arrow | road_casing
            "opacity": 0.95,
            "arrow_spacing": 85,
            "arrow_reverse": False,
            "label_field": "",
            "label_color": "#0f172a",
            "label_halo_color": "#ffffff",
            "label_size": 11,
        }
    if gt == "point":
        return {
            "color": "#f97316",
            "stroke_color": "#ffffff",
            "point_shape": "circle",  # circle | triangle | square | diamond | star
            "point_size": 7.0,
            "opacity": 0.95,
            "label_field": "",
            "label_color": "#0f172a",
            "label_halo_color": "#ffffff",
            "label_size": 11,
        }
    return {
        "color": "#facc15",  # outline color
        "fill_color": "#facc15",
        "fill_opacity": 0.16,
        "line_width": 2.2,
        "line_style": "solid",  # solid | dashed
        "opacity": 0.95,
        "label_field": "",
        "label_color": "#0f172a",
        "label_halo_color": "#ffffff",
        "label_size": 12,
    }


def normalize_vector_style(geom_type: str, raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    gt = (geom_type or "polygon").lower()
    base = default_vector_style(gt)
    if not isinstance(raw, dict):
        return base

    out = dict(base)
    out["color"] = _safe_hex(raw.get("color"), base["color"])
    out["opacity"] = _safe_float(raw.get("opacity"), base.get("opacity", 0.95), 0.1, 1.0)
    out["label_field"] = str(raw.get("label_field") or "").strip()[:80]
    out["label_color"] = _safe_hex(raw.get("label_color"), base["label_color"])
    out["label_halo_color"] = _safe_hex(raw.get("label_halo_color"), base["label_halo_color"])
    out["label_size"] = _safe_int(raw.get("label_size"), base["label_size"], 9, 20)

    if gt == "line":
        ls = str(raw.get("line_style") or base["line_style"]).strip().lower()
        out["line_style"] = ls if ls in ALLOWED_LINE_STYLES else "solid"
        out["line_width"] = _safe_float(raw.get("line_width"), base["line_width"], 1.0, 10.0)
        out["casing_color"] = _safe_hex(raw.get("casing_color"), base["casing_color"])
        out["arrow_spacing"] = _safe_int(raw.get("arrow_spacing"), base["arrow_spacing"], 35, 250)
        out["arrow_reverse"] = bool(raw.get("arrow_reverse", False))
    elif gt == "point":
        ps = str(raw.get("point_shape") or base["point_shape"]).strip().lower()
        out["point_shape"] = ps if ps in ALLOWED_POINT_SHAPES else "circle"
        out["point_size"] = _safe_float(raw.get("point_size"), base["point_size"], 3.0, 20.0)
        out["stroke_color"] = _safe_hex(raw.get("stroke_color"), base["stroke_color"])
    else:
        ls = str(raw.get("line_style") or base["line_style"]).strip().lower()
        out["line_style"] = "dashed" if ls == "dashed" else "solid"
        out["line_width"] = _safe_float(raw.get("line_width"), base["line_width"], 0.5, 8.0)
        out["fill_color"] = _safe_hex(raw.get("fill_color"), out["color"])
        out["fill_opacity"] = _safe_float(raw.get("fill_opacity"), base["fill_opacity"], 0.0, 0.85)

    return out


def _clean_prop_value(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, (datetime.date, datetime.datetime)):
        return val.isoformat()
    if isinstance(val, bytes):
        for enc in ("utf-8", "latin-1"):
            try:
                return val.decode(enc).strip()
            except UnicodeDecodeError:
                continue
        return ""
    if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
        return None
    if isinstance(val, str):
        return val.strip()
    return val


def _classify_geom_type(geom_types: List[str]) -> str:
    counts = {"point": 0, "line": 0, "polygon": 0}
    for gt in geom_types:
        gl = (gt or "").lower()
        if "polygon" in gl:
            counts["polygon"] += 1
        elif "line" in gl:
            counts["line"] += 1
        elif "point" in gl:
            counts["point"] += 1
    best = max(counts.items(), key=lambda kv: kv[1])
    return best[0] if best[1] > 0 else "polygon"


def _build_transformer(
    prj_wkt: Optional[str],
    crs_override: str,
    default_epsg: int,
    sample_coord: Optional[Tuple[float, float]] = None,
) -> Tuple[Optional[Any], str]:
    if CRS is None or Transformer is None:
        return None, "EPSG:4326"

    ov = (crs_override or "auto").strip().upper()
    if ov == "EPSG:4326" or ov == "WGS84":
        return None, "EPSG:4326"
    if ov.startswith("EPSG:"):
        src_crs = CRS.from_user_input(ov)
        if src_crs.to_epsg() == 4326:
            return None, "EPSG:4326"
        return Transformer.from_crs(src_crs, "EPSG:4326", always_xy=True), ov

    # Auto mode: inspect .prj first
    if prj_wkt and prj_wkt.strip():
        try:
            src_crs = CRS.from_wkt(prj_wkt.strip())
            if src_crs.is_geographic and (src_crs.to_epsg() == 4326 or "WGS" in (src_crs.name or "").upper()):
                return None, "EPSG:4326"
            crs_label = f"EPSG:{src_crs.to_epsg()}" if src_crs.to_epsg() else (src_crs.name or "Custom PRJ")
            return Transformer.from_crs(src_crs, "EPSG:4326", always_xy=True), crs_label
        except Exception:
            pass

    # Heuristic fallback when .prj is missing: check if sample coordinate is already WGS84 lon/lat
    if sample_coord is not None:
        sx, sy = sample_coord
        if -180.0 <= sx <= 180.0 and -90.0 <= sy <= 90.0:
            return None, "EPSG:4326"

    fallback_str = f"EPSG:{default_epsg}"
    return Transformer.from_crs(fallback_str, "EPSG:4326", always_xy=True), fallback_str


def _extract_first_coord(coords: Any) -> Optional[Tuple[float, float]]:
    if not isinstance(coords, (list, tuple)) or not coords:
        return None
    if isinstance(coords[0], (int, float)) and len(coords) >= 2:
        return float(coords[0]), float(coords[1])
    for item in coords:
        found = _extract_first_coord(item)
        if found is not None:
            return found
    return None


def _reproject_coords(coords: Any, transformer: Optional[Any], bbox: List[float]) -> Any:
    if not isinstance(coords, (list, tuple)) or not coords:
        return coords
    if isinstance(coords[0], (int, float)) and len(coords) >= 2:
        x_in, y_in = float(coords[0]), float(coords[1])
        if transformer is not None:
            lon, lat = transformer.transform(x_in, y_in)
        else:
            lon, lat = x_in, y_in
        lon_r = round(float(lon), 7)
        lat_r = round(float(lat), 7)
        if math.isfinite(lon_r) and math.isfinite(lat_r):
            if lon_r < bbox[0]:
                bbox[0] = lon_r
            if lat_r < bbox[1]:
                bbox[1] = lat_r
            if lon_r > bbox[2]:
                bbox[2] = lon_r
            if lat_r > bbox[3]:
                bbox[3] = lat_r
        return [lon_r, lat_r]
    return [_reproject_coords(item, transformer, bbox) for item in coords]


def _parse_geojson_bytes(raw_bytes: bytes, crs_override: str, default_epsg: int) -> Dict[str, Any]:
    try:
        payload = json.loads(raw_bytes.decode("utf-8-sig"))
    except Exception as err:
        raise ValueError(f"File GeoJSON tidak valid: {err}") from err

    if isinstance(payload, dict) and payload.get("type") == "FeatureCollection":
        raw_features = payload.get("features") or []
    elif isinstance(payload, dict) and payload.get("type") == "Feature":
        raw_features = [payload]
    else:
        raise ValueError("GeoJSON harus berupa FeatureCollection atau Feature.")

    if not raw_features:
        raise ValueError("File GeoJSON tidak memiliki fitur geometri.")

    sample_coord = None
    for feat in raw_features:
        geom = (feat or {}).get("geometry") or {}
        sample_coord = _extract_first_coord(geom.get("coordinates"))
        if sample_coord is not None:
            break

    transformer, crs_label = _build_transformer(None, crs_override, default_epsg, sample_coord)
    bbox = [float("inf"), float("inf"), float("-inf"), float("-inf")]
    features: List[Dict[str, Any]] = []
    geom_types: List[str] = []
    field_order: List[str] = []
    field_seen = set()

    for feat in raw_features:
        if not isinstance(feat, dict):
            continue
        geom = feat.get("geometry")
        if not isinstance(geom, dict) or not geom.get("type") or "coordinates" not in geom:
            continue
        gtype = str(geom["type"])
        geom_types.append(gtype)
        new_coords = _reproject_coords(geom["coordinates"], transformer, bbox)
        props_in = feat.get("properties") if isinstance(feat.get("properties"), dict) else {}
        props_clean: Dict[str, Any] = {}
        for k, v in props_in.items():
            ks = str(k).strip()
            if not ks:
                continue
            props_clean[ks] = _clean_prop_value(v)
            if ks not in field_seen:
                field_seen.add(ks)
                field_order.append(ks)
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": gtype, "coordinates": new_coords},
                "properties": props_clean,
            }
        )

    if not features:
        raise ValueError("Tidak ada fitur geometri valid di dalam GeoJSON.")

    geom_cat = _classify_geom_type(geom_types)
    bbox_out = [round(v, 6) for v in bbox] if all(math.isfinite(v) for v in bbox) else None
    return {
        "geom_type": geom_cat,
        "feature_count": len(features),
        "fields": field_order,
        "crs_source": crs_label,
        "bbox_wgs84": bbox_out,
        "geojson": {"type": "FeatureCollection", "features": features},
    }


def parse_vector_upload(
    raw_bytes: bytes,
    filename: str,
    crs_override: str = "auto",
    default_epsg: int = 32751,
) -> Dict[str, Any]:
    """Parse an uploaded Shapefile (.zip containing .shp/.dbf/.shx/.prj) or .geojson into WGS84 GeoJSON."""
    ext = os.path.splitext(filename or "")[1].lower()
    if ext in (".geojson", ".json"):
        return _parse_geojson_bytes(raw_bytes, crs_override=crs_override, default_epsg=default_epsg)

    if ext != ".zip":
        raise ValueError("Format tidak didukung. Unggah file Shapefile dalam arsip .zip (berisi .shp, .dbf, .shx, .prj) atau .geojson.")

    if pyshp is None:
        raise RuntimeError("Paket pyshp belum terpasang di server.")

    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile as err:
        raise ValueError("Arsip .zip rusak atau tidak valid.") from err

    with zf:
        members = [m for m in zf.namelist() if not m.endswith("/") and "__MACOSX" not in m]
        shp_candidates = [m for m in members if m.lower().endswith(".shp")]
        if not shp_candidates:
            raise ValueError("File .shp tidak ditemukan di dalam arsip .zip.")

        shp_name = shp_candidates[0]
        base_no_ext = shp_name[:-4].lower()

        def find_companion(target_ext: str) -> Optional[str]:
            exact = next((m for m in members if m.lower() == base_no_ext + target_ext), None)
            if exact:
                return exact
            return next((m for m in members if m.lower().endswith(target_ext)), None)

        dbf_name = find_companion(".dbf")
        shx_name = find_companion(".shx")
        prj_name = find_companion(".prj")

        shp_buf = io.BytesIO(zf.read(shp_name))
        dbf_buf = io.BytesIO(zf.read(dbf_name)) if dbf_name else None
        shx_buf = io.BytesIO(zf.read(shx_name)) if shx_name else None
        prj_wkt = None
        if prj_name:
            try:
                prj_wkt = zf.read(prj_name).decode("utf-8", errors="ignore")
            except Exception:
                prj_wkt = None

    try:
        reader = pyshp.Reader(shp=shp_buf, dbf=dbf_buf, shx=shx_buf)
    except Exception as err:
        raise ValueError(f"Gagal membaca Shapefile: {err}") from err

    # Extract field names (skip DeletionFlag at index 0)
    fields = [str(f[0]).strip() for f in (reader.fields[1:] if len(reader.fields) > 1 else []) if str(f[0]).strip()]

    raw_geoms: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    sample_coord = None
    for sr in reader.iterShapeRecords():
        shape = sr.shape
        if shape is None or shape.shapeType == pyshp.NULL:
            continue
        geom_dict = shape.__geo_interface__
        if not isinstance(geom_dict, dict) or not geom_dict.get("type") or "coordinates" not in geom_dict:
            continue
        if sample_coord is None:
            sample_coord = _extract_first_coord(geom_dict.get("coordinates"))

        props: Dict[str, Any] = {}
        rec = sr.record
        for idx, fname in enumerate(fields):
            val = rec[idx] if idx < len(rec) else None
            props[fname] = _clean_prop_value(val)
        raw_geoms.append((geom_dict, props))

    if not raw_geoms:
        raise ValueError("Shapefile tidak berisi fitur geometri yang valid.")

    transformer, crs_label = _build_transformer(prj_wkt, crs_override, default_epsg, sample_coord)
    bbox = [float("inf"), float("inf"), float("-inf"), float("-inf")]
    features: List[Dict[str, Any]] = []
    geom_types: List[str] = []

    for geom_dict, props in raw_geoms:
        gtype = str(geom_dict["type"])
        geom_types.append(gtype)
        new_coords = _reproject_coords(geom_dict["coordinates"], transformer, bbox)
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": gtype, "coordinates": new_coords},
                "properties": props,
            }
        )

    geom_cat = _classify_geom_type(geom_types)
    bbox_out = [round(v, 6) for v in bbox] if all(math.isfinite(v) for v in bbox) else None
    return {
        "geom_type": geom_cat,
        "feature_count": len(features),
        "fields": fields,
        "crs_source": crs_label,
        "bbox_wgs84": bbox_out,
        "geojson": {"type": "FeatureCollection", "features": features},
    }
