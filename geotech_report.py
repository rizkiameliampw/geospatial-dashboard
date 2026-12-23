import datetime
import io
import math
import os
from typing import Any, Dict, List, Optional, Tuple

from openpyxl import Workbook
from openpyxl.chart import LineChart, Reference
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

try:
    import numpy as np
except ImportError:
    np = None

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    Image = None
    ImageDraw = None
    ImageFont = None

try:
    from pyproj import Transformer
except ImportError:
    Transformer = None

try:
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.transform import from_bounds as transform_from_bounds
    from rasterio.vrt import WarpedVRT
except ImportError:
    rasterio = None

from ortho_service import wgs84_to_mercator_bounds, xyz_to_mercator_bounds
from site_config import site_config

INDO_MONTHS = [
    "",
    "Januari",
    "Februari",
    "Maret",
    "April",
    "Mei",
    "Juni",
    "Juli",
    "Agustus",
    "September",
    "Oktober",
    "November",
    "Desember",
]

COMPASS_8 = ["U", "TL", "T", "TG", "S", "BD", "B", "BL"]

STATUS_STYLE = {
    "Aman": ("DCFCE7", "166534"),
    "Medium": ("FEF9C3", "854D0E"),
    "Tinggi": ("FFEDD5", "9A3412"),
    "Extreme": ("FEE2E2", "991B1B"),
    "Tidak Diukur": ("F1F5F9", "64748B"),
}


def format_indo_date(iso_str: Optional[str]) -> str:
    if not iso_str:
        return "-"
    try:
        dt = datetime.date.fromisoformat(str(iso_str)[:10])
        return f"{dt.day} {INDO_MONTHS[dt.month]} {dt.year}"
    except ValueError:
        return str(iso_str)


def compute_azimuth_label(dx_cm: Optional[float], dy_cm: Optional[float]) -> str:
    if dx_cm is None or dy_cm is None:
        return "-"
    r = math.hypot(float(dx_cm), float(dy_cm))
    if r < 1e-4:
        return "0.0° (Tetap)"
    az = (math.degrees(math.atan2(float(dx_cm), float(dy_cm))) + 360.0) % 360.0
    idx = int(((az + 22.5) % 360.0) // 45.0)
    return f"{az:.1f}° ({COMPASS_8[idx]})"


def _load_font(size: int, bold: bool = False):
    if ImageFont is None:
        return None
    candidates = (
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "C:/Windows/Fonts/arial.ttf",
        ]
    )
    for path in candidates:
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def _choose_grid_step(span_m: float) -> float:
    target = max(1.0, span_m / 4.2)
    for step in (5.0, 10.0, 20.0, 25.0, 50.0, 100.0, 200.0, 250.0, 500.0, 1000.0):
        if step >= target:
            return step
    return 1000.0


def _lonlat_to_tile_xy(lon: float, lat: float, z: int) -> Tuple[int, int]:
    n = 2**z
    tx = int(math.floor((lon + 180.0) / 360.0 * n))
    lat_rad = math.radians(max(-85.0511, min(85.0511, lat)))
    ty = int(math.floor((1.0 - math.log(math.tan(lat_rad) + 1.0 / math.cos(lat_rad)) / math.pi) / 2.0 * n))
    return max(0, min(n - 1, tx)), max(0, min(n - 1, ty))


def _render_ortho_background_utm(
    ortho_service: Any,
    xmin: float,
    ymin: float,
    xmax: float,
    ymax: float,
    width_px: int,
    height_px: int,
    utm_epsg: Optional[int] = None,
) -> Optional["Image.Image"]:
    """
    Render latest Orthophoto background covering configured UTM bounds.
    Uses `ortho_service.list_catalog()` + `render_tile()` so ALL formats
    (.kmz, .mbtiles, .tif, .tiff, .ecw, .jp2) work seamlessly with disk cache.
    """
    if ortho_service is None or Image is None:
        return None

    try:
        catalog = ortho_service.list_catalog()
    except Exception:
        return None

    layers = [l for l in (catalog.get("layers") or []) if l.get("driver_ready")]
    if not layers:
        return None

    epsg = int(utm_epsg or site_config.utm_epsg)
    # Convert UTM bbox to WGS84 (west, south, east, north)
    if Transformer is not None:
        tr = Transformer.from_crs(f"EPSG:{epsg}", "EPSG:4326", always_xy=True)
        w1, s1 = tr.transform(xmin, ymin)
        e1, n1 = tr.transform(xmax, ymax)
        w2, n2 = tr.transform(xmin, ymax)
        e2, s2 = tr.transform(xmax, ymin)
        west, east = min(w1, w2, e1, e2), max(w1, w2, e1, e2)
        south, north = min(s1, s2, n1, n2), max(s1, s2, n1, n2)
    else:
        return None

    # Filter layers whose WGS84 bounds intersect the requested bbox
    matching = []
    for lyr in layers:
        b = lyr.get("bounds")
        if b and len(b) == 4:
            if b[2] < west or b[0] > east or b[3] < south or b[1] > north:
                continue
        matching.append(lyr)

    if not matching:
        return None

    # Pick zoom level so stitched mosaic has good resolution (~3-6 tiles wide, max 36 tiles)
    chosen_z = 17
    for z_try in range(19, 11, -1):
        tx0, ty0 = _lonlat_to_tile_xy(west, north, z_try)
        tx1, ty1 = _lonlat_to_tile_xy(east, south, z_try)
        nx = tx1 - tx0 + 1
        ny = ty1 - ty0 + 1
        if nx <= 6 and ny <= 5 and (nx * ny) <= 30:
            chosen_z = z_try
            break

    tx0, ty0 = _lonlat_to_tile_xy(west, north, chosen_z)
    tx1, ty1 = _lonlat_to_tile_xy(east, south, chosen_z)
    nx = tx1 - tx0 + 1
    ny = ty1 - ty0 + 1

    mosaic = Image.new("RGBA", (nx * 256, ny * 256), (0, 0, 0, 0))
    has_any_pixel = False

    # Composite newest-first: place newer layer on top, fill gaps with older layers behind
    for lyr in matching:
        lid = lyr["id"]
        layer_img = Image.new("RGBA", (nx * 256, ny * 256), (0, 0, 0, 0))
        layer_hit = False
        for tx in range(tx0, tx1 + 1):
            for ty in range(ty0, ty1 + 1):
                try:
                    t_bytes, _ = ortho_service.render_tile(lid, chosen_z, tx, ty)
                    if not t_bytes:
                        continue
                    t_im = Image.open(io.BytesIO(t_bytes)).convert("RGBA")
                    alpha_extrema = t_im.getchannel("A").getextrema()
                    if alpha_extrema and alpha_extrema[1] > 5:
                        layer_img.paste(t_im, ((tx - tx0) * 256, (ty - ty0) * 256))
                        layer_hit = True
                except Exception:
                    continue
        if layer_hit:
            # Newest already in `mosaic` stays on top; `layer_img` fills underneath
            mosaic = Image.alpha_composite(layer_img, mosaic)
            has_any_pixel = True
            # Check if fully opaque
            a_ext = mosaic.getchannel("A").getextrema()
            if a_ext and a_ext[0] >= 250:
                break

    if not has_any_pixel:
        return None

    # Crop exact Mercator sub-rectangle corresponding to (west, south, east, north)
    m_minx, _, _, m_maxy = xyz_to_mercator_bounds(chosen_z, tx0, ty0)
    _, m_miny, m_maxx, _ = xyz_to_mercator_bounds(chosen_z, tx1, ty1)
    req_minx, req_miny, req_maxx, req_maxy = wgs84_to_mercator_bounds(west, south, east, north)

    span_mx = max(1e-6, m_maxx - m_minx)
    span_my = max(1e-6, m_maxy - m_miny)
    crop_l = max(0, int(round(((req_minx - m_minx) / span_mx) * mosaic.width)))
    crop_r = min(mosaic.width, int(round(((req_maxx - m_minx) / span_mx) * mosaic.width)))
    crop_t = max(0, int(round(((m_maxy - req_maxy) / span_my) * mosaic.height)))
    crop_b = min(mosaic.height, int(round(((m_maxy - req_miny) / span_my) * mosaic.height)))

    if crop_r <= crop_l + 4 or crop_b <= crop_t + 4:
        return None

    cropped = mosaic.crop((crop_l, crop_t, crop_r, crop_b))
    bg_base = Image.new("RGBA", cropped.size, (236, 240, 244, 255))
    merged = Image.alpha_composite(bg_base, cropped).convert("RGB")
    resamp = getattr(Image, "Resampling", Image).LANCZOS
    return merged.resize((width_px, height_px), resamp)


def render_geotech_map_capture_png(
    summary_rows: List[Dict[str, Any]],
    ortho_service: Any = None,
    title: str = "",
) -> Optional[bytes]:
    """
    Generate an engineering UTM 51S Orthophoto map capture matching the Ceria Geotech slide style:
    double black frame, UTM 51S Easting/Northing ticks & labels, '+' crosshairs,
    stake square markers, black leader lines, and pale-yellow callout boxes `NAME (radius_cm)`.
    """
    if Image is None or ImageDraw is None or not summary_rows:
        return None

    valid_stakes = [
        r for r in summary_rows if r.get("base_x") is not None and r.get("base_y") is not None
    ]
    if not valid_stakes:
        return None

    xs = [float(r["base_x"]) for r in valid_stakes]
    ys = [float(r["base_y"]) for r in valid_stakes]
    cx = (min(xs) + max(xs)) / 2.0
    cy = (min(ys) + max(ys)) / 2.0
    span_x = max(120.0, (max(xs) - min(xs)) * 2.2)
    span_y = max(90.0, (max(ys) - min(ys)) * 2.2)

    # Match 1100 x 800 inner map aspect ratio (~1.375)
    map_w = 1040
    map_h = 740
    pad = 24
    total_w = map_w + pad * 2
    total_h = map_h + pad * 2
    aspect = map_w / float(map_h)

    if span_x / span_y < aspect:
        span_x = span_y * aspect
    else:
        span_y = span_x / aspect

    xmin = cx - span_x / 2.0
    xmax = cx + span_x / 2.0
    ymin = cy - span_y / 2.0
    ymax = cy + span_y / 2.0

    def to_px(x_utm: float, y_utm: float) -> Tuple[float, float]:
        px = pad + ((x_utm - xmin) / (xmax - xmin)) * map_w
        py = pad + ((ymax - y_utm) / (ymax - ymin)) * map_h
        return px, py

    img = Image.new("RGB", (total_w, total_h), (255, 255, 255))
    bg = _render_ortho_background_utm(ortho_service, xmin, ymin, xmax, ymax, map_w, map_h)
    has_ortho = bg is not None
    if bg is None:
        bg = Image.new("RGB", (map_w, map_h), (241, 245, 249))
    img.paste(bg, (pad, pad))

    draw = ImageDraw.Draw(img)
    font_tick = _load_font(14, bold=True)
    font_lbl = _load_font(14, bold=True)
    font_val = _load_font(13, bold=False)

    # Outer & inner map frame (double black border)
    draw.rectangle([pad - 8, pad - 8, pad + map_w + 8, pad + map_h + 8], outline=(15, 23, 42), width=2)
    draw.rectangle([pad, pad, pad + map_w, pad + map_h], outline=(15, 23, 42), width=2)

    # UTM 51S grid ticks, labels & '+' crosshairs
    step = _choose_grid_step(span_x)
    x_start = math.ceil(xmin / step) * step
    y_start = math.ceil(ymin / step) * step
    tick_text_col = (255, 255, 255) if has_ortho else (30, 41, 59)
    tick_shadow_col = (15, 23, 42) if has_ortho else None
    cross_col = (15, 23, 42)

    def draw_text_outlined(pos: Tuple[float, float], text: str, font: Any, fill: Tuple[int, int, int]):
        tx, ty = pos
        if tick_shadow_col:
            for ox, oy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                draw.text((tx + ox, ty + oy), text, font=font, fill=tick_shadow_col)
        draw.text((tx, ty), text, font=font, fill=fill)

    x_ticks: List[float] = []
    xv = x_start
    while xv <= xmax - step * 0.15:
        if xv >= xmin + step * 0.15:
            x_ticks.append(xv)
        xv += step

    y_ticks: List[float] = []
    yv = y_start
    while yv <= ymax - step * 0.15:
        if yv >= ymin + step * 0.15:
            y_ticks.append(yv)
        yv += step

    for xv in x_ticks:
        px, _ = to_px(xv, ymin)
        lbl = f"{int(round(xv))}"
        # Top & bottom tick marks
        draw.line([(px, pad), (px, pad + 10)], fill=tick_text_col, width=2)
        draw.line([(px, pad + map_h - 10), (px, pad + map_h)], fill=tick_text_col, width=2)
        bbox = draw.textbbox((0, 0), lbl, font=font_tick)
        tw = bbox[2] - bbox[0]
        draw_text_outlined((px - tw / 2, pad + 13), lbl, font_tick, tick_text_col)
        draw_text_outlined((px - tw / 2, pad + map_h - 28), lbl, font_tick, tick_text_col)

    for yv in y_ticks:
        _, py = to_px(xmin, yv)
        lbl = f"{int(round(yv))}"
        draw.line([(pad, py), (pad + 10, py)], fill=tick_text_col, width=2)
        draw.line([(pad + map_w - 10, py), (pad + map_w, py)], fill=tick_text_col, width=2)
        # Render vertical rotated Northing label
        tmp = Image.new("RGBA", (110, 26), (0, 0, 0, 0))
        tdraw = ImageDraw.Draw(tmp)
        if tick_shadow_col:
            for ox, oy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                tdraw.text((6 + ox, 4 + oy), lbl, font=font_tick, fill=tick_shadow_col + (255,))
        tdraw.text((6, 4), lbl, font=font_tick, fill=tick_text_col + (255,))
        rot = tmp.rotate(90, expand=True)
        img.paste(rot, (pad + 10, int(py - rot.height / 2)), rot)
        img.paste(rot, (pad + map_w - 34, int(py - rot.height / 2)), rot)

    # '+' crosshairs at intersections
    for xv in x_ticks:
        for yv in y_ticks:
            px, py = to_px(xv, yv)
            draw.line([(px - 6, py), (px + 6, py)], fill=cross_col, width=1)
            draw.line([(px, py - 6), (px, py + 6)], fill=cross_col, width=1)

    # Draw stake markers + anti-overlap yellow callout boxes
    placed_boxes: List[Tuple[float, float, float, float]] = []
    marker_fill = (244, 114, 182)  # Pink/magenta square matching reference capture
    box_fill = (254, 249, 195)  # Pale yellow callout box
    box_border = (30, 41, 59)

    def overlaps_any(b1: Tuple[float, float, float, float]) -> bool:
        for b2 in placed_boxes:
            if not (b1[2] + 4 < b2[0] or b1[0] - 4 > b2[2] or b1[3] + 4 < b2[1] or b1[1] - 4 > b2[3]):
                return True
        return False

    # Candidate callout offsets (dx, dy) in pixels
    offsets = [
        (24, -44),
        (24, 10),
        (-118, -44),
        (-118, 10),
        (36, -72),
        (-128, -72),
        (36, 36),
        (-128, 36),
        (60, -20),
        (-154, -20),
    ]

    for row in valid_stakes:
        px, py = to_px(float(row["base_x"]), float(row["base_y"]))
        name = str(row["stake_name"])
        r_val = row.get("r_base_cm")
        val_txt = f"({float(r_val):.2f})" if r_val is not None else "(-)"

        # Square marker
        half = 11
        draw.rectangle(
            [px - half, py - half, px + half, py + half],
            fill=marker_fill,
            outline=(157, 23, 77),
            width=1,
        )

        # Measure callout box size
        bb1 = draw.textbbox((0, 0), name, font=font_lbl)
        bb2 = draw.textbbox((0, 0), val_txt, font=font_val)
        bw = max(bb1[2] - bb1[0], bb2[2] - bb2[0]) + 18
        bh = (bb1[3] - bb1[1]) + (bb2[3] - bb2[1]) + 16

        chosen = None
        for odx, ody in offsets:
            bx0 = px + odx
            by0 = py + ody
            bx1 = bx0 + bw
            by1 = by0 + bh
            if bx0 < pad + 38 or bx1 > pad + map_w - 38 or by0 < pad + 36 or by1 > pad + map_h - 36:
                continue
            cand = (bx0, by0, bx1, by1)
            if not overlaps_any(cand):
                chosen = cand
                break
        if chosen is None:
            bx0 = min(max(px + 20, pad + 40), pad + map_w - bw - 40)
            by0 = min(max(py - bh - 12, pad + 38), pad + map_h - bh - 38)
            chosen = (bx0, by0, bx0 + bw, by0 + bh)

        placed_boxes.append(chosen)
        bx0, by0, bx1, by1 = chosen

        # Leader line (elbow style matching reference)
        anchor_x = bx0 if bx0 > px else bx1
        anchor_y = (by0 + by1) / 2.0
        elbow_x = px - 10 if anchor_x > px else px + 10
        draw.line([(px, py), (elbow_x, anchor_y), (anchor_x, anchor_y)], fill=(15, 23, 42), width=2)

        # Callout box
        draw.rectangle([bx0, by0, bx1, by1], fill=box_fill, outline=box_border, width=1)
        draw.text((bx0 + 8, by0 + 5), name, font=font_lbl, fill=(15, 23, 42))
        draw.text((bx0 + 8, by0 + 22), val_txt, font=font_val, fill=(15, 23, 42))

    # Optional subtle footer badge inside map bottom-left
    if title:
        f_sub = _load_font(12, bold=True)
        bb = draw.textbbox((0, 0), title, font=f_sub)
        tw = bb[2] - bb[0]
        draw.rectangle([pad + 44, pad + map_h - 58, pad + 60 + tw, pad + map_h - 34], fill=(255, 255, 255), outline=(15, 23, 42), width=1)
        draw.text((pad + 52, pad + map_h - 53), title, font=f_sub, fill=(15, 23, 42))

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _compass_indo_full(dx_cm: Optional[float], dy_cm: Optional[float]) -> str:
    if dx_cm is None or dy_cm is None:
        return "-"
    r = math.hypot(float(dx_cm), float(dy_cm))
    if r < 1e-4:
        return "TETAP"
    az = (math.degrees(math.atan2(float(dx_cm), float(dy_cm))) + 360.0) % 360.0
    names = ["UTARA", "TIMUR LAUT", "TIMUR", "TENGGARA", "SELATAN", "BARAT DAYA", "BARAT", "BARAT LAUT"]
    return names[int(((az + 22.5) % 360.0) // 45.0)]


def render_stake_radius_chart_png(row: Dict[str, Any]) -> Optional[bytes]:
    """
    Render per-stake Radius Pergeseran chart PNG matching Ceria's Resume slide style:
    fine 1 cm minor grid, 5 cm major grid, bold black axes (-15.00 to 15.00),
    green 10 cm Safety Radius circle, Center Point dot, red dotted arrow trajectory,
    and right-side legend (Stake Name, Center Point, Safety Radius).
    """
    if Image is None or ImageDraw is None:
        return None

    W, H = 600, 460
    side = 370
    ox = 54
    oy = 44
    cx = ox + side / 2.0
    cy = oy + side / 2.0

    stake_name = str(row.get("stake_name") or "PATOK")
    safety_r = float(row.get("safety_radius_cm") or 10.0)
    traj = row.get("trajectory") or []

    pts: List[Tuple[float, float]] = [(0.0, 0.0)]
    for t in traj:
        if t.get("dx_base_cm") is not None and t.get("dy_base_cm") is not None:
            pts.append((float(t["dx_base_cm"]), float(t["dy_base_cm"])))
    if len(pts) == 1 and row.get("dx_base_cm") is not None and row.get("dy_base_cm") is not None:
        pts.append((float(row["dx_base_cm"]), float(row["dy_base_cm"])))

    max_abs = max(15.0, safety_r * 1.5)
    for px_cm, py_cm in pts:
        max_abs = max(max_abs, abs(px_cm), abs(py_cm))
    limit = math.ceil(max_abs / 5.0) * 5.0
    scale = (side / 2.0) / limit

    def to_px(x_cm: float, y_cm: float) -> Tuple[float, float]:
        return cx + x_cm * scale, cy - y_cm * scale

    img = Image.new("RGB", (W, H), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    f_title = _load_font(13, bold=True)
    f_tick = _load_font(10, bold=False)
    f_axis = _load_font(11, bold=True)
    f_leg = _load_font(11, bold=False)

    # Top title
    r_base = row.get("r_base_cm")
    r_daily = row.get("r_daily_cm")
    sub_r = f"Base: {float(r_base):.3f} cm" if r_base is not None else "Base: -"
    sub_d = f"Harian: {float(r_daily):.3f} cm" if r_daily is not None else "Harian: -"
    draw.text((ox, 12), f"{stake_name}  ({sub_r} | {sub_d})", font=f_title, fill=(15, 23, 42))

    # Fine minor grid (every 1 cm if limit <= 20 else 2 cm)
    minor_step = 1.0 if limit <= 20.0 else 2.0
    major_step = 5.0 if limit <= 25.0 else 10.0

    v = -limit
    while v <= limit + 1e-6:
        gx, _ = to_px(v, 0)
        _, gy = to_px(0, v)
        is_major = abs(v % major_step) < 1e-4 or abs(abs(v % major_step) - major_step) < 1e-4
        col = (148, 163, 184) if is_major else (203, 213, 225)
        draw.line([(gx, oy), (gx, oy + side)], fill=col, width=1)
        draw.line([(ox, gy), (ox + side, gy)], fill=col, width=1)
        v += minor_step

    # Outer plot border
    draw.rectangle([ox, oy, ox + side, oy + side], outline=(71, 85, 105), width=1)

    # Bold black X and Y axes through (0, 0)
    draw.line([(cx, oy), (cx, oy + side)], fill=(15, 23, 42), width=2)
    draw.line([(ox, cy), (ox + side, cy)], fill=(15, 23, 42), width=2)

    # Axis ticks & labels: 15.00, 10.00, 5.00, (5.00), (10.00), (15.00)
    mv = -limit
    while mv <= limit + 1e-6:
        if abs(mv) > 1e-4:
            gx, _ = to_px(mv, 0)
            _, gy = to_px(0, mv)
            lbl = f"({abs(mv):.2f})" if mv < 0 else f"{mv:.2f}"
            draw.line([(gx, cy - 3), (gx, cy + 3)], fill=(15, 23, 42), width=2)
            draw.line([(cx - 3, gy), (cx + 3, gy)], fill=(15, 23, 42), width=2)
            bb = draw.textbbox((0, 0), lbl, font=f_tick)
            tw = bb[2] - bb[0]
            th = bb[3] - bb[1]
            draw.text((gx - tw / 2, cy + 5), lbl, font=f_tick, fill=(15, 23, 42))
            draw.text((cx - tw - 6, gy - th / 2), lbl, font=f_tick, fill=(15, 23, 42))
        mv += major_step

    # Green Safety Radius circle (10 cm)
    r_px = safety_r * scale
    draw.ellipse([cx - r_px, cy - r_px, cx + r_px, cy + r_px], outline=(0, 176, 80), width=3)

    # Red dotted trajectory + arrowhead
    if len(pts) >= 2:
        screen_pts = [to_px(px_cm, py_cm) for px_cm, py_cm in pts]
        for i in range(1, len(screen_pts)):
            x1, y1 = screen_pts[i - 1]
            x2, y2 = screen_pts[i]
            dist = math.hypot(x2 - x1, y2 - y1)
            if dist < 0.5:
                continue
            steps = max(2, int(dist / 4.0))
            for k in range(0, steps, 2):
                t0 = k / float(steps)
                t1 = min(1.0, (k + 1) / float(steps))
                sx0 = x1 + (x2 - x1) * t0
                sy0 = y1 + (y2 - y1) * t0
                sx1 = x1 + (x2 - x1) * t1
                sy1 = y1 + (y2 - y1) * t1
                draw.line([(sx0, sy0), (sx1, sy1)], fill=(239, 68, 68), width=2)

        # Arrowhead at last movement vector
        x1, y1 = screen_pts[-2]
        x2, y2 = screen_pts[-1]
        seg = math.hypot(x2 - x1, y2 - y1)
        if seg >= 3.0:
            ux, uy = (x2 - x1) / seg, (y2 - y1) / seg
            asz = 8.0
            bx, by = x2 - ux * asz, y2 - uy * asz
            px_v, py_v = -uy * (asz * 0.48), ux * (asz * 0.48)
            draw.polygon([(x2, y2), (bx + px_v, by + py_v), (bx - px_v, by - py_v)], fill=(220, 38, 38))

    # Center Point dot (cyan with green ring matching Gambar 1)
    draw.ellipse([cx - 4, cy - 4, cx + 4, cy + 4], fill=(14, 165, 233), outline=(132, 204, 22), width=2)

    # Axis titles & compass U/S/T/B
    draw.text((ox + side / 2 - 18, oy + side + 10), "x (cm)", font=f_axis, fill=(15, 23, 42))
    draw.text((cx - 4, oy - 16), "U", font=f_axis, fill=(2, 132, 199))
    draw.text((ox + side + 6, cy - 6), "T", font=f_axis, fill=(71, 85, 105))
    draw.text((ox - 16, cy - 6), "B", font=f_axis, fill=(71, 85, 105))

    # Right-side Legend matching Gambar 1
    leg_x = ox + side + 26
    leg_y = int(cy - 34)
    # 1. Stake dotted red arrow
    draw.ellipse([leg_x, leg_y + 4, leg_x + 5, leg_y + 9], fill=(239, 68, 68))
    for k in range(0, 22, 5):
        draw.line([(leg_x + 7 + k, leg_y + 6), (leg_x + 10 + k, leg_y + 6)], fill=(239, 68, 68), width=2)
    draw.polygon([(leg_x + 34, leg_y + 6), (leg_x + 27, leg_y + 2), (leg_x + 27, leg_y + 10)], fill=(239, 68, 68))
    draw.text((leg_x + 40, leg_y), stake_name, font=f_leg, fill=(15, 23, 42))

    # 2. Center Point
    ly2 = leg_y + 26
    draw.line([(leg_x, ly2 + 6), (leg_x + 32, ly2 + 6)], fill=(132, 204, 22), width=2)
    draw.ellipse([leg_x + 13, ly2 + 3, leg_x + 19, ly2 + 9], fill=(14, 165, 233), outline=(132, 204, 22), width=1)
    draw.text((leg_x + 40, ly2), "Center Point", font=f_leg, fill=(15, 23, 42))

    # 3. Safety Radius
    ly3 = leg_y + 52
    draw.line([(leg_x, ly3 + 6), (leg_x + 32, ly3 + 6)], fill=(0, 176, 80), width=3)
    draw.text((leg_x + 40, ly3), "Safety Radius", font=f_leg, fill=(15, 23, 42))

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _sanitize_sheet_name(raw: str, existing: List[str]) -> str:
    cleaned = "".join("_" if ch in '[]:*?/\\' else ch for ch in raw).strip() or "Resume"
    base = cleaned[:31]
    if base not in existing:
        return base
    for n in range(2, 99):
        cand = f"{base[:28]}_{n}"
        if cand not in existing:
            return cand
    return base[:31]


def _build_resume_area_sheet(
    wb: Workbook,
    area_name: str,
    area_rows: List[Dict[str, Any]],
    period_label: str,
    mode: str,
    ortho_service: Any,
    styles: Dict[str, Any],
) -> None:
    """Create a 'Resume <AREA>' sheet modeled after Ceria's 'Resume PIT ARJUNA02' slide + per-stake Radius PNGs."""
    sheet_title = _sanitize_sheet_name(f"Resume {area_name}", wb.sheetnames)
    ws = wb.create_sheet(sheet_title)

    border_cell = styles["border"]
    header_fill = styles["header_fill"]
    subhead_fill = styles["subhead_fill"]
    font_title = styles["font_title"]
    font_sub = styles["font_sub"]
    font_hdr = styles["font_hdr"]
    font_bold = styles["font_bold"]
    font_cell = styles["font_cell"]

    # Header block matching 'Resume PIT ARJUNA02'
    ws.merge_cells("A1:L1")
    ws["A1"] = "Slope Stability Control"
    ws["A1"].font = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
    ws["A1"].fill = header_fill
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 26

    meta_rows = [
        ("Location", area_name, f"Geoteknik — {site_config.company_name}"),
        ("Dept./ Section", site_config.dept_name, site_config.app_title),
        ("Activity/Process", "Slope Monitoring", f"Mode: {'Harian' if mode == 'daily' else 'Mingguan'}"),
        ("Period", period_label, f"Jumlah Patok: {len(area_rows)}"),
    ]
    for idx_m, (k_lbl, v_lbl, r_lbl) in enumerate(meta_rows, start=2):
        ws.cell(row=idx_m, column=1, value=k_lbl).font = font_bold
        ws.cell(row=idx_m, column=2, value=":").alignment = Alignment(horizontal="center")
        ws.merge_cells(start_row=idx_m, start_column=3, end_row=idx_m, end_column=8)
        ws.cell(row=idx_m, column=3, value=v_lbl).font = font_bold if idx_m == 2 else font_cell
        ws.merge_cells(start_row=idx_m, start_column=9, end_row=idx_m, end_column=12)
        c_right = ws.cell(row=idx_m, column=9, value=r_lbl)
        c_right.font = font_bold if idx_m == 2 else font_sub
        c_right.alignment = Alignment(horizontal="right", vertical="center")

    # Table headers (Row 7): Left = MAP (A:D), Right = Monitoring table (E:L)
    hdr_r = 7
    ws.row_dimensions[hdr_r].height = 26
    ws.merge_cells(f"A{hdr_r}:D{hdr_r}")
    c_map_h = ws.cell(row=hdr_r, column=1, value="MAP")
    c_map_h.font = font_hdr
    c_map_h.fill = header_fill
    c_map_h.alignment = Alignment(horizontal="center", vertical="center")
    for ci in range(1, 5):
        ws.cell(row=hdr_r, column=ci).border = border_cell

    tbl_headers = [
        (5, "MONITORING"),
        (6, "LOCATION"),
        (7, "POLE TARGET"),
        (8, "RADIUS BASE (CM)"),
        (9, "DEVIASI HARIAN (CM)" if mode == "daily" else "MAKS HARIAN (CM)"),
        (10, "ARAH GESER"),
        (11, "STATUS"),
        (12, "REMARKS"),
    ]
    for ci, h_txt in tbl_headers:
        c = ws.cell(row=hdr_r, column=ci, value=h_txt)
        c.font = font_hdr
        c.fill = header_fill
        c.border = border_cell
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    # Embed Orthophoto map capture in A8:D23
    map_png = render_geotech_map_capture_png(
        area_rows,
        ortho_service=ortho_service,
        title=f"{area_name} | {period_label}",
    )
    if map_png:
        xl_map = XLImage(io.BytesIO(map_png))
        xl_map.width = 430
        xl_map.height = 310
        ws.add_image(xl_map, "A8")

    # Stake rows on right side (E8:L...)
    measured_rows = [r for r in area_rows if r.get("has_data")]
    for idx_s, row in enumerate(area_rows):
        rn = 8 + idx_s
        ws.row_dimensions[rn].height = 20
        r_daily_val = row["r_daily_cm"] if mode == "daily" else row["max_r_daily_cm"]
        az_lbl = compute_azimuth_label(row.get("dx_base_cm"), row.get("dy_base_cm"))
        rem_txt = (
            f"Deviasi harian = {float(r_daily_val):.3f} cm"
            if r_daily_val is not None
            else "Belum ada pengukuran pada tanggal ini"
        )
        vals = [
            (5, row["stake_name"]),
            (6, row["area"]),
            (7, "Reflective sheet"),
            (8, row["r_base_cm"]),
            (9, r_daily_val),
            (10, az_lbl),
            (11, row["status_category"]),
            (12, rem_txt),
        ]
        for ci, val in vals:
            cell = ws.cell(row=rn, column=ci, value=val)
            cell.border = border_cell
            cell.font = font_bold if ci in (5, 8, 9) else font_cell
            if ci in (8, 9):
                cell.alignment = Alignment(horizontal="right", vertical="center")
                if val is not None:
                    cell.number_format = "0.000"
            elif ci in (5, 7, 10, 11):
                cell.alignment = Alignment(horizontal="center", vertical="center")
            if ci == 11:
                bg_h, fg_h = STATUS_STYLE.get(str(val), ("F1F5F9", "334155"))
                cell.fill = PatternFill("solid", fgColor=bg_h)
                cell.font = Font(name="Calibri", size=10, bold=True, color=fg_h)

    # Average row & Auto-generated Remarks / Kesimpulan bullets (matching Resume PIT ARJUNA02)
    avg_r = 8 + len(area_rows) + 1
    avg_base = (
        sum(float(r["r_base_cm"]) for r in measured_rows if r.get("r_base_cm") is not None)
        / max(1, len(measured_rows))
        if measured_rows
        else 0.0
    )
    avg_daily = (
        sum(
            float((r["r_daily_cm"] if mode == "daily" else r["max_r_daily_cm"]) or 0.0)
            for r in measured_rows
        )
        / max(1, len(measured_rows))
        if measured_rows
        else 0.0
    )
    ws.cell(row=avg_r, column=7, value="Average =").font = font_bold
    ws.cell(row=avg_r, column=7).alignment = Alignment(horizontal="right")
    c_ab = ws.cell(row=avg_r, column=8, value=round(avg_base, 3))
    c_ab.font = font_bold
    c_ab.number_format = "0.000"
    c_ab.fill = subhead_fill
    c_ab.border = border_cell
    c_ad = ws.cell(row=avg_r, column=9, value=round(avg_daily, 3))
    c_ad.font = font_bold
    c_ad.number_format = "0.000"
    c_ad.fill = subhead_fill
    c_ad.border = border_cell

    safety_r_cfg = site_config.geotech_safety_radius_cm
    all_safe = all(bool(r.get("within_safety_radius", True)) for r in measured_rows)
    bullets = [
        f"- PERGERAKAN PATOK MONITORING DALAM RADIUS AMAN (<= {safety_r_cfg:g} CM)."
        if all_safe
        else f"- PERHATIAN: TERDAPAT PATOK YANG MELEWATI SAFETY RADIUS (> {safety_r_cfg:g} CM)!",
    ]
    if measured_rows:
        top_stake = max(measured_rows, key=lambda r: float(r.get("r_base_cm") or 0.0))
        top_dir = _compass_indo_full(top_stake.get("dx_base_cm"), top_stake.get("dy_base_cm"))
        bullets.append(
            f"- PERGERAKAN TERBESAR TERJADI PADA PATOK {top_stake['stake_name']} YAITU "
            f"{float(top_stake.get('r_base_cm') or 0.0):.2f} CM RELATIF BERARAH {top_dir}."
        )
        bullets.append(
            f"- RATA-RATA RADIUS BASE SEMUA PATOK {avg_base:.2f} CM "
            f"(RATA-RATA HARIAN {avg_daily:.2f} CM)."
        )
    else:
        bullets.append("- BELUM ADA DATA PENGUKURAN PADA PERIODE TANGGAL TERPILIH.")

    for b_idx, b_txt in enumerate(bullets, start=avg_r + 2):
        ws.merge_cells(start_row=b_idx, start_column=5, end_row=b_idx, end_column=12)
        cb = ws.cell(row=b_idx, column=5, value=b_txt)
        cb.font = Font(name="Calibri", size=10, bold=True, color="0F172A" if all_safe else "991B1B")

    # Section below: Per-Stake Radius Pergeseran Charts (matching Gambar 1, 2 per row)
    chart_start_row = max(25, avg_r + len(bullets) + 3)
    ws.merge_cells(f"A{chart_start_row}:L{chart_start_row}")
    c_ch = ws.cell(
        row=chart_start_row,
        column=1,
        value=f"Grafik Radius Pergeseran per Patok — {area_name} ({period_label})",
    )
    c_ch.font = font_title
    c_ch.fill = subhead_fill
    ws.row_dimensions[chart_start_row].height = 24

    cur_row = chart_start_row + 2
    for idx_c, row in enumerate(area_rows):
        png_bytes = render_stake_radius_chart_png(row)
        if not png_bytes:
            continue
        xl_chart = XLImage(io.BytesIO(png_bytes))
        xl_chart.width = 450
        xl_chart.height = 345
        anchor_col = "A" if (idx_c % 2 == 0) else "G"
        ws.add_image(xl_chart, f"{anchor_col}{cur_row}")
        if idx_c % 2 == 1:
            cur_row += 19

    # Column widths balanced for Map (A:D) + Monitoring Table (E:L)
    col_widths = [14, 14, 16, 16, 14, 18, 16, 16, 18, 16, 14, 28]
    for ci, w in enumerate(col_widths, start=1):
        ws.column_dimensions[get_column_letter(ci)].width = w


def build_geotech_excel_report(
    report_data: Dict[str, Any],
    ortho_service: Any = None,
) -> Tuple[bytes, str]:
    """Build formatted Daily or Weekly Geotech Excel (.xlsx) report with summary, details, chart, and UTM map capture."""
    mode = report_data.get("mode", "daily")
    area = report_data.get("area") or "SEMUA AREA"
    start_date = report_data.get("start_date") or ""
    end_date = report_data.get("end_date") or ""
    target_date = report_data.get("target_date") or end_date
    summary = report_data.get("summary") or []
    details = report_data.get("details") or []

    wb = Workbook()
    ws_sum = wb.active
    ws_sum.title = "Ringkasan"

    thin_side = Side(style="thin", color="CBD5E1")
    border_cell = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    header_fill = PatternFill("solid", fgColor="0F172A")
    subhead_fill = PatternFill("solid", fgColor="E2E8F0")
    zebra_fill = PatternFill("solid", fgColor="F8FAFC")

    font_title = Font(name="Calibri", size=14, bold=True, color="0F172A")
    font_sub = Font(name="Calibri", size=10, bold=False, color="334155")
    font_hdr = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    font_bold = Font(name="Calibri", size=10, bold=True, color="0F172A")
    font_cell = Font(name="Calibri", size=10, color="0F172A")

    period_label = (
        f"Harian — {format_indo_date(target_date)}"
        if mode == "daily"
        else f"Mingguan — {format_indo_date(start_date)} s/d {format_indo_date(end_date)}"
    )

    ws_sum.merge_cells("A1:P1")
    ws_sum["A1"] = "LAPORAN MONITORING PERGESERAN LERENG (PATOK GEOTECH)"
    ws_sum["A1"].font = font_title
    ws_sum["A1"].alignment = Alignment(horizontal="left", vertical="center")

    ws_sum.merge_cells("A2:P2")
    ws_sum["A2"] = f"{site_config.company_name}  |  Periode: {period_label}  |  Area: {area}"
    ws_sum["A2"].font = font_sub

    ws_sum.merge_cells("A3:P3")
    ws_sum["A3"] = f"Dicetak otomatis dari {site_config.app_title} pada {datetime.datetime.now().strftime('%d-%m-%Y %H:%M')}"
    ws_sum["A3"].font = Font(name="Calibri", size=9, italic=True, color="64748B")

    # KPI Status counts
    counts = {"Aman": 0, "Medium": 0, "Tinggi": 0, "Extreme": 0, "Tidak Diukur": 0}
    for row in summary:
        st_cat = row.get("status_category") or "Aman"
        counts[st_cat] = counts.get(st_cat, 0) + 1

    t1, t2, t3 = site_config.geotech_tarp_thresholds
    kpi_items = [
        ("Total Patok", len(summary), "E2E8F0", "0F172A"),
        (f"Aman (<{t1:g} cm)", counts["Aman"], "DCFCE7", "166534"),
        (f"Medium ({t1:g}–{t2:g} cm)", counts["Medium"], "FEF9C3", "854D0E"),
        (f"Tinggi ({t2:g}–{t3:g} cm)", counts["Tinggi"], "FFEDD5", "9A3412"),
        (f"Extreme (>{t3:g} cm)", counts["Extreme"], "FEE2E2", "991B1B"),
        ("Tidak Diukur", counts["Tidak Diukur"], "F1F5F9", "64748B"),
    ]
    col_cursor = 1
    for label, val, bg_hex, fg_hex in kpi_items:
        c_lbl = ws_sum.cell(row=5, column=col_cursor, value=label)
        c_val = ws_sum.cell(row=6, column=col_cursor, value=val)
        fill = PatternFill("solid", fgColor=bg_hex)
        for c in (c_lbl, c_val):
            c.fill = fill
            c.border = border_cell
            c.alignment = Alignment(horizontal="center", vertical="center")
        c_lbl.font = Font(name="Calibri", size=9, bold=True, color=fg_hex)
        c_val.font = Font(name="Calibri", size=13, bold=True, color=fg_hex)
        col_cursor += 1
    ws_sum.row_dimensions[5].height = 20
    ws_sum.row_dimensions[6].height = 24

    # Summary table header
    sum_headers = [
        "No",
        "Area",
        "Nama Patok",
        "Tanggal Akhir",
        "Base X (m)",
        "Base Y (m)",
        "Base Z (m)",
        "ΔX Harian (cm)",
        "ΔY Harian (cm)",
        "ΔZ Harian (cm)",
        "Resultan Harian (cm)" if mode == "daily" else "Maks Harian (cm)",
        "ΔX Base (cm)",
        "ΔY Base (cm)",
        "Radius Base (cm)",
        "Arah Geser (Base)",
        "Status Keamanan",
    ]
    header_row = 8
    ws_sum.row_dimensions[header_row].height = 26
    for idx, h in enumerate(sum_headers, start=1):
        cell = ws_sum.cell(row=header_row, column=idx, value=h)
        cell.font = font_hdr
        cell.fill = header_fill
        cell.border = border_cell
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for idx, row in enumerate(summary, start=1):
        r_num = header_row + idx
        r_daily_val = row["r_daily_cm"] if mode == "daily" else row["max_r_daily_cm"]
        az_lbl = compute_azimuth_label(row.get("dx_base_cm"), row.get("dy_base_cm"))
        values = [
            idx,
            row["area"],
            row["stake_name"],
            row["latest_date_indo"],
            row["base_x"],
            row["base_y"],
            row["base_z"],
            row["dx_daily_cm"],
            row["dy_daily_cm"],
            row["dz_daily_cm"],
            r_daily_val,
            row["dx_base_cm"],
            row["dy_base_cm"],
            row["r_base_cm"],
            az_lbl,
            row["status_category"],
        ]
        for c_idx, val in enumerate(values, start=1):
            cell = ws_sum.cell(row=r_num, column=c_idx, value=val)
            cell.font = font_bold if c_idx in (3, 11, 14) else font_cell
            cell.border = border_cell
            if idx % 2 == 0 and c_idx != 16:
                cell.fill = zebra_fill
            if c_idx in (1, 4, 15, 16):
                cell.alignment = Alignment(horizontal="center", vertical="center")
            elif c_idx in (5, 6, 7, 8, 9, 10, 11, 12, 13, 14):
                cell.alignment = Alignment(horizontal="right", vertical="center")
                if val is not None:
                    cell.number_format = "0.000"
            if c_idx == 16:
                bg_h, fg_h = STATUS_STYLE.get(str(val), ("F1F5F9", "334155"))
                cell.fill = PatternFill("solid", fgColor=bg_h)
                cell.font = Font(name="Calibri", size=10, bold=True, color=fg_h)

    ws_sum.freeze_panes = "A9"
    ws_sum.auto_filter.ref = f"A8:P{max(8, header_row + len(summary))}"
    sum_widths = [5, 16, 14, 15, 13, 14, 11, 13, 13, 13, 15, 13, 13, 14, 17, 15]
    for i, w in enumerate(sum_widths, start=1):
        ws_sum.column_dimensions[get_column_letter(i)].width = w

    # ── SHEET 2: DETAIL PENGUKURAN ────────────────────────────────────────────
    ws_det = wb.create_sheet("Detail Pengukuran")
    det_headers = [
        "Tanggal",
        "Area",
        "Nama Patok",
        "Pembanding Harian",
        "X UTM (m)",
        "Y UTM (m)",
        "Z Elev (m)",
        "ΔX Harian (cm)",
        "ΔY Harian (cm)",
        "ΔZ Harian (cm)",
        "Resultan Harian (cm)",
        "ΔX Base (cm)",
        "ΔY Base (cm)",
        "ΔZ Base (cm)",
        "Radius Base (cm)",
        "Status",
    ]
    ws_det.row_dimensions[1].height = 24
    for idx, h in enumerate(det_headers, start=1):
        cell = ws_det.cell(row=1, column=idx, value=h)
        cell.font = font_hdr
        cell.fill = header_fill
        cell.border = border_cell
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for idx, d in enumerate(details, start=2):
        vals = [
            d["obs_date"],
            d["area"],
            d["stake_name"],
            d["prev_date"],
            d["x_utm"],
            d["y_utm"],
            d["z_elev"],
            d["dx_daily_cm"],
            d["dy_daily_cm"],
            d["dz_daily_cm"],
            d["r_daily_cm"],
            d["dx_base_cm"],
            d["dy_base_cm"],
            d["dz_base_cm"],
            d["r_base_cm"],
            d["status_category"],
        ]
        for c_idx, val in enumerate(vals, start=1):
            cell = ws_det.cell(row=idx, column=c_idx, value=val)
            cell.font = font_cell
            cell.border = border_cell
            if c_idx in (5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15):
                cell.alignment = Alignment(horizontal="right", vertical="center")
                if val is not None:
                    cell.number_format = "0.000"
            elif c_idx in (1, 4, 16):
                cell.alignment = Alignment(horizontal="center", vertical="center")
            if c_idx == 16:
                bg_h, fg_h = STATUS_STYLE.get(str(val), ("F1F5F9", "334155"))
                cell.fill = PatternFill("solid", fgColor=bg_h)
                cell.font = Font(name="Calibri", size=10, bold=True, color=fg_h)

    ws_det.freeze_panes = "A2"
    ws_det.auto_filter.ref = f"A1:P{max(1, len(details) + 1)}"
    det_widths = [13, 15, 14, 15, 13, 14, 11, 13, 13, 13, 15, 13, 13, 13, 14, 13]
    for i, w in enumerate(det_widths, start=1):
        ws_det.column_dimensions[get_column_letter(i)].width = w

    # ── SHEET 3: GRAFIK (NATIVE EXCEL CHART) ─────────────────────────────────
    ws_chart = wb.create_sheet("Grafik")
    ws_chart["A1"] = f"Tren Pergeseran Patok Geotech ({period_label})"
    ws_chart["A1"].font = font_title

    pivot_dates = sorted({str(d["obs_date"])[:10] for d in details})
    pivot_stakes = sorted({str(d["stake_name"]) for d in details})
    lookup_r_base = {(str(d["obs_date"])[:10], str(d["stake_name"])): d["r_base_cm"] for d in details}

    if pivot_dates and pivot_stakes:
        ws_chart.cell(row=3, column=1, value="Tanggal").font = font_bold
        ws_chart.cell(row=3, column=1).fill = subhead_fill
        ws_chart.cell(row=3, column=1).border = border_cell
        for s_idx, s_name in enumerate(pivot_stakes, start=2):
            c = ws_chart.cell(row=3, column=s_idx, value=s_name)
            c.font = font_bold
            c.fill = subhead_fill
            c.border = border_cell
            c.alignment = Alignment(horizontal="center")

        for r_idx, dt_str in enumerate(pivot_dates, start=4):
            c_dt = ws_chart.cell(row=r_idx, column=1, value=dt_str)
            c_dt.font = font_cell
            c_dt.border = border_cell
            for s_idx, s_name in enumerate(pivot_stakes, start=2):
                val = lookup_r_base.get((dt_str, s_name))
                c = ws_chart.cell(row=r_idx, column=s_idx, value=val)
                c.font = font_cell
                c.border = border_cell
                if val is not None:
                    c.number_format = "0.000"

        chart = LineChart()
        chart.title = "Radius Pergeseran dari Base (cm)"
        chart.y_axis.title = "Radius XY (cm)"
        chart.x_axis.title = "Tanggal"
        chart.width = 24
        chart.height = 12
        data_ref = Reference(
            ws_chart,
            min_col=2,
            max_col=1 + len(pivot_stakes),
            min_row=3,
            max_row=3 + len(pivot_dates),
        )
        cats_ref = Reference(ws_chart, min_col=1, min_row=4, max_row=3 + len(pivot_dates))
        chart.add_data(data_ref, titles_from_data=True)
        chart.set_categories(cats_ref)
        ws_chart.add_chart(chart, f"A{6 + len(pivot_dates)}")
        ws_chart.column_dimensions["A"].width = 14
        for s_idx in range(2, 2 + len(pivot_stakes)):
            ws_chart.column_dimensions[get_column_letter(s_idx)].width = 12
    else:
        ws_chart["A3"] = "Tidak ada data pengukuran pada periode tanggal yang dipilih."
        ws_chart["A3"].font = font_sub

    # ── SHEET 4: PETA LOKASI (ORTHOPHOTO UTM 51S CAPTURE PER AREA) ────────────
    ws_map = wb.create_sheet("Peta Lokasi")
    ws_map["A1"] = f"Peta Lokasi & Pergeseran Patok Geotech — {area}"
    ws_map["A1"].font = font_title
    ws_map["A2"] = (
        f"Periode: {period_label}  |  Koordinat: {site_config.utm_label} (EPSG:{site_config.utm_epsg})  |  "
        "Angka dalam kurung = Radius Base (cm)"
    )
    ws_map["A2"].font = font_sub

    # Group by area so multi-area exports produce 1 zoomed-in Orthophoto map per area (no clumping!)
    by_area: Dict[str, List[Dict[str, Any]]] = {}
    for row in summary:
        a_name = str(row.get("area") or "UMUM").strip() or "UMUM"
        by_area.setdefault(a_name, []).append(row)

    if by_area:
        row_anchor = 4
        for a_name in sorted(by_area.keys()):
            a_rows = by_area[a_name]
            ws_map.cell(row=row_anchor, column=1, value=f"Area: {a_name} ({len(a_rows)} patok)").font = font_bold
            map_png = render_geotech_map_capture_png(
                a_rows,
                ortho_service=ortho_service,
                title=f"{a_name} | {period_label}",
            )
            if map_png:
                xl_img = XLImage(io.BytesIO(map_png))
                xl_img.width = 880
                xl_img.height = 635
                ws_map.add_image(xl_img, f"A{row_anchor + 1}")
                row_anchor += 35
            else:
                ws_map.cell(row=row_anchor + 1, column=1, value="Capture peta tidak tersedia.").font = font_sub
                row_anchor += 3
    else:
        ws_map["A4"] = "Capture peta tidak tersedia (belum ada patok dengan koordinat valid)."
        ws_map["A4"].font = font_sub

    # ── SHEET 5+: RESUME PER AREA (MODEL 'Resume PIT ARJUNA02' + GRAFIK PER PATOK) ──
    shared_styles = {
        "border": border_cell,
        "header_fill": header_fill,
        "subhead_fill": subhead_fill,
        "font_title": font_title,
        "font_sub": font_sub,
        "font_hdr": font_hdr,
        "font_bold": font_bold,
        "font_cell": font_cell,
    }
    for a_name in sorted(by_area.keys()):
        _build_resume_area_sheet(
            wb,
            area_name=a_name,
            area_rows=by_area[a_name],
            period_label=period_label,
            mode=mode,
            ortho_service=ortho_service,
            styles=shared_styles,
        )

    out = io.BytesIO()
    wb.save(out)
    safe_area = "".join(ch if ch.isalnum() else "_" for ch in area).strip("_") or "ALL"
    if mode == "daily":
        fname = f"Laporan_Geotech_Daily_{target_date.replace('-', '')}_{safe_area}.xlsx"
    else:
        fname = f"Laporan_Geotech_Weekly_{start_date.replace('-', '')}_{end_date.replace('-', '')}_{safe_area}.xlsx"
    return out.getvalue(), fname
