import csv
import datetime
import hashlib
import io
import math
import os
import re
from typing import Any, BinaryIO, Dict, Iterable, List, Optional, Tuple, Union

import openpyxl

from site_config import site_config

# Isolate PROJ_LIB / PROJ_DATA from host CAD/Mining apps (e.g. GEOVIA Surpac) before importing pyproj
try:
    import pyproj.datadir
    _proj_dir = pyproj.datadir.get_data_dir()
    if _proj_dir and os.path.isdir(_proj_dir):
        os.environ["PROJ_DATA"] = _proj_dir
        os.environ["PROJ_LIB"] = _proj_dir
    from pyproj import Transformer
except ImportError:
    Transformer = None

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

INDO_MONTH_MAP = {
    "jan": 1, "januari": 1, "january": 1,
    "feb": 2, "februari": 2, "february": 2,
    "mar": 3, "maret": 3, "march": 3,
    "apr": 4, "april": 4,
    "mei": 5, "may": 5,
    "jun": 6, "juni": 6, "june": 6,
    "jul": 7, "juli": 7, "july": 7,
    "agu": 8, "ags": 8, "agustus": 8, "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "okt": 10, "oktober": 10, "oct": 10, "october": 10,
    "nov": 11, "november": 11, "nop": 11, "nopember": 11,
    "des": 12, "desember": 12, "dec": 12, "december": 12,
}

BASE_HEADER_ALIASES = {
    "x": {"x", "easting", "east", "e", "coord_x", "koordinat_x", "x_utm", "utm_x"},
    "y": {"y", "northing", "north", "n", "coord_y", "koordinat_y", "y_utm", "utm_y"},
    "z": {"z", "elev", "elevation", "elevasi", "rl", "tinggi", "z_elev", "altitude"},
    "id": {"id", "feature_id", "point_id", "id_point", "id_titik", "kode", "label", "no_sc", "sc_id", "sample_id", "sample"},
    "lokasi": {"lokasi", "location", "pit", "area", "blok", "site", "front"},
    "contractor": {"contractor", "kontraktor", "vendor", "mitra", "company", "perusahaan"},
    "tanggal": {"tanggal", "date", "tgl", "survey_date", "waktu", "pickup_date"},
}

HEADER_ALIASES = {
    **BASE_HEADER_ALIASES,
    "ni": {"ni", "ni_pct", "ni_percent", "kadar_ni", "nickel"},
    "fe": {"fe", "fe_pct", "fe_percent", "kadar_fe", "iron"},
    "mgo": {"mgo", "mgo_pct", "mgo_percent", "kadar_mgo"},
    "sio2": {"sio2", "sio2_pct", "sio2_percent", "kadar_sio2", "sio_2"},
    "co": {"co", "co_pct", "co_percent", "kadar_co", "cobalt", "cobalt_pct"},
}


def get_active_header_aliases(metric_fields: Optional[List[Dict[str, Any]]] = None) -> Dict[str, set]:
    aliases: Dict[str, set] = {k: set(v) for k, v in BASE_HEADER_ALIASES.items()}
    fields = site_config.metric_fields if metric_fields is None else metric_fields
    for f in fields:
        fkey = str(f.get("key") or "").strip().lower()
        if not fkey:
            continue
        f_aliases = {fkey}
        for a in f.get("aliases") or []:
            tok = _normalize_header_token(a)
            if tok:
                f_aliases.add(tok)
        aliases[fkey] = f_aliases
    return aliases

KNOWN_CONTRACTOR_PREFIXES = {"CNI", "GSI", "BKM", "CJTP", "ABC", "JTP", "SMA", "MJU"}

# Built-in canonicalization rules for mining pit/block naming consistency
_LOKASI_EXACT_MAP = {
    "AME": "AMETHYST",
    "AMETHYST": "AMETHYST",
    "HJPAL": "HPAL",
    "SAM HPAL": "HPAL",
    "HPAL": "HPAL",
    "HPAL LIM": "HPAL LIM",
    "GRD": "GARUDA",
    "GARUDA": "GARUDA",
    "GRD HILL": "GARUDA HILL",
    "GARUDA HILL": "GARUDA HILL",
    "HNM": "HANOMAN",
    "HAN": "HANOMAN",
    "HANOMAN": "HANOMAN",
    "SAMB3": "SAM B3",
    "SAM B3": "SAM B3",
}

_LOKASI_PREFIX_PATTERNS = [
    # Zamrud series: ZAM, ZAM7, ZAM 01, ZAM01, ZAMRUD 01, ZAMRUD12 -> ZAMRUD, ZAMRUD01, ZAMRUD07, ZAMRUD12...
    (re.compile(r"^(?:ZAM|ZAMRUD)\s*(\d{1,2})$"), lambda m: f"ZAMRUD{int(m.group(1)):02d}"),
    (re.compile(r"^(?:ZAM|ZAMRUD)$"), lambda m: "ZAMRUD"),
    # Arjuna series: ARJ, ARJ02, ARJ 05, ARJUNA 02 -> ARJUNA, ARJUNA02, ARJUNA05...
    (re.compile(r"^(?:ARJ|ARJUNA)\s*(\d{1,2})$"), lambda m: f"ARJUNA{int(m.group(1)):02d}"),
    (re.compile(r"^(?:ARJ|ARJUNA)$"), lambda m: "ARJUNA"),
    # Hanoman series: HAN01, HNM 01, HANOMAN 01, HANOMAN01 -> HANOMAN01
    (re.compile(r"^(?:HAN|HNM|HANOMAN)\s*(\d{1,2})$"), lambda m: f"HANOMAN{int(m.group(1)):02d}"),
    # Kresna series: KRES09, KRISNA09, KRESNA 13 -> KRESNA09, KRESNA13
    (re.compile(r"^(?:KRES|KRISNA|KRESNA)\s*(\d{1,2})$"), lambda m: f"KRESNA{int(m.group(1)):02d}"),
    (re.compile(r"^(?:KRES|KRISNA|KRESNA)$"), lambda m: "KRESNA"),
    # Jessica Ext series: JXT02, JESSC EXT02, JESSICA EXT 02 -> JESSICA EXT02
    (re.compile(r"^(?:JXT|JESSC\s*EXT|JESSICA\s*EXT)\s*(\d{1,2})$"), lambda m: f"JESSICA EXT{int(m.group(1)):02d}"),
    # MRP series: MRP 03, MRP03, MRP 4 -> MRP03, MRP04
    (re.compile(r"^MRP\s*(\d{1,2})$"), lambda m: f"MRP{int(m.group(1)):02d}"),
    # SAM numeric series: SAM 59, SAM59 -> SAM59
    (re.compile(r"^SAM\s*(\d{2})$"), lambda m: f"SAM{int(m.group(1)):02d}"),
    # Garuda Hill variants: GRD HILL, GARUDA HILL
    (re.compile(r"^(?:GRD|GARUDA)\s+HILL$"), lambda m: "GARUDA HILL"),
]


def sanitize_upper(val: Any, default: str = "") -> str:
    if val is None:
        return default
    cleaned = " ".join(str(val).strip().split()).upper()
    return cleaned if cleaned else default


def sanitize_lokasi(
    val: Any,
    custom_aliases: Optional[Dict[str, str]] = None,
    default: str = "TANPA LOKASI",
    rules_profile: Optional[str] = None,
) -> str:
    """
    Normalize mining pit/location names into clean canonical UPPERCASE names.
    Checks admin-defined custom_aliases first, then applies optional site-specific rules
    (e.g. LOCATION_RULES_PROFILE=ceria). Default 'none' keeps generic uppercase names.
    """
    raw = sanitize_upper(val, default="")
    if not raw:
        return default

    # Normalize hyphens/underscores to single space for matching (e.g. GRD-HILL -> GRD HILL)
    norm_space = " ".join(re.sub(r"[-_]+", " ", raw).split())

    if custom_aliases:
        if raw in custom_aliases:
            return custom_aliases[raw]
        if norm_space in custom_aliases:
            return custom_aliases[norm_space]

    profile = (rules_profile if rules_profile is not None else site_config.location_rules_profile).strip().lower()
    if profile == "ceria":
        if norm_space in _LOKASI_EXACT_MAP:
            return _LOKASI_EXACT_MAP[norm_space]

        for pattern, builder in _LOKASI_PREFIX_PATTERNS:
            m = pattern.match(norm_space)
            if m:
                result = builder(m)
                if custom_aliases and result in custom_aliases:
                    return custom_aliases[result]
                return result

    return norm_space


def format_indo_date(iso_date: Optional[str]) -> str:
    if not iso_date:
        return "-"
    try:
        parts = str(iso_date)[:10].split("-")
        if len(parts) == 3:
            y, m, d = int(parts[0]), int(parts[1]), int(parts[2])
            if 1 <= m <= 12:
                return f"{d} {INDO_MONTHS[m]} {y}"
    except Exception:
        pass
    return str(iso_date)


def _normalize_typo_year(iso_date: Optional[str]) -> Optional[str]:
    """Optionally normalize known entry typo year 2002 -> 2026 when FIX_TYPO_YEAR_2002=true."""
    if site_config.fix_typo_year_2002 and iso_date and iso_date.startswith("2002-"):
        return "2026-" + iso_date[5:]
    return iso_date


def parse_survey_date(val: Any) -> Optional[str]:
    """Parse Excel datetime, serial number, or date text into ISO YYYY-MM-DD."""
    return _normalize_typo_year(_parse_survey_date_raw(val))


def _parse_survey_date_raw(val: Any) -> Optional[str]:
    if val is None:
        return None
    if isinstance(val, datetime.datetime):
        return val.date().isoformat()
    if isinstance(val, datetime.date):
        return val.isoformat()
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        if 25000 <= float(val) <= 80000:
            base = datetime.date(1899, 12, 30)
            dt = base + datetime.timedelta(days=int(round(float(val))))
            return dt.isoformat()
        return None

    s = str(val).strip()
    if not s or s in ("-", "x", "X", "NULL", "None", "N/A"):
        return None

    if re.fullmatch(r"\d{5}(?:\.0+)?", s):
        num = int(float(s))
        if 25000 <= num <= 80000:
            return (datetime.date(1899, 12, 30) + datetime.timedelta(days=num)).isoformat()

    s_date = s.split(" ")[0].split("T")[0].strip()

    m_iso = re.fullmatch(r"(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})", s_date)
    if m_iso:
        y, mo, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        try:
            return datetime.date(y, mo, d).isoformat()
        except ValueError:
            return None

    m_dmy = re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](20\d{2}|\d{2})", s_date)
    if m_dmy:
        d, mo, y = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        if y < 100:
            y += 2000
        if mo > 12 and d <= 12:
            d, mo = mo, d
        try:
            return datetime.date(y, mo, d).isoformat()
        except ValueError:
            return None

    m_txt = re.fullmatch(r"(\d{1,2})[\s\-/.]+([A-Za-z]+)[\s\-/.]+(20\d{2}|\d{2})", s)
    if m_txt:
        d = int(m_txt.group(1))
        mo_name = m_txt.group(2).lower()
        y = int(m_txt.group(3))
        if y < 100:
            y += 2000
        mo = INDO_MONTH_MAP.get(mo_name)
        if mo:
            try:
                return datetime.date(y, mo, d).isoformat()
            except ValueError:
                return None

    return None


def parse_float_strict(val: Any) -> float:
    if val is None or isinstance(val, bool):
        raise ValueError("kosong")
    if isinstance(val, (int, float)):
        if math.isnan(val) or math.isinf(val):
            raise ValueError("NaN/Inf")
        return float(val)
    s = str(val).strip().replace("%", "").strip()
    if not s:
        raise ValueError("kosong")
    if "," in s and "." not in s:
        s = s.replace(",", ".")
    else:
        s = s.replace(",", "")
    v = float(s)
    if math.isnan(v) or math.isinf(v):
        raise ValueError("NaN/Inf")
    return v


def parse_float_nullable(val: Any, label: str = "Z") -> Tuple[Optional[float], Optional[str]]:
    if val is None or (isinstance(val, str) and not val.strip()):
        return None, None
    s_clean = str(val).strip().lower()
    if s_clean in ("-", "null", "none", "n/a", "na"):
        return None, None
    try:
        return parse_float_strict(val), None
    except Exception:
        return None, f"Nilai {label} '{val}' bukan angka, disimpan NULL"


def _utm_to_wgs84_math(xs: List[float], ys: List[float], epsg: int) -> Tuple[List[float], List[float]]:
    if 32701 <= epsg <= 32760:
        zone = epsg - 32700
        northern = False
    elif 32601 <= epsg <= 32660:
        zone = epsg - 32600
        northern = True
    else:
        zone = 51
        northern = False

    a = 6378137.0
    ecc_sq = 0.0066943799901413165
    k0 = 0.9996
    e1 = (1.0 - math.sqrt(1.0 - ecc_sq)) / (1.0 + math.sqrt(1.0 - ecc_sq))
    ecc_prime_sq = ecc_sq / (1.0 - ecc_sq)
    lon_origin = (zone - 1) * 6 - 180 + 3
    m_factor = a * (1.0 - ecc_sq / 4.0 - 3.0 * ecc_sq**2 / 64.0 - 5.0 * ecc_sq**3 / 256.0)

    lons: List[float] = []
    lats: List[float] = []
    for easting, northing in zip(xs, ys):
        x = easting - 500000.0
        y = northing if northern else northing - 10000000.0
        mu = (y / k0) / m_factor
        phi1 = (
            mu
            + (3.0 * e1 / 2.0 - 27.0 * e1**3 / 32.0) * math.sin(2.0 * mu)
            + (21.0 * e1**2 / 16.0 - 55.0 * e1**4 / 32.0) * math.sin(4.0 * mu)
            + (151.0 * e1**3 / 96.0) * math.sin(6.0 * mu)
            + (1097.0 * e1**4 / 512.0) * math.sin(8.0 * mu)
        )
        sin_p = math.sin(phi1)
        cos_p = math.cos(phi1)
        tan_p = math.tan(phi1)
        n1 = a / math.sqrt(1.0 - ecc_sq * sin_p * sin_p)
        t1 = tan_p * tan_p
        c1 = ecc_prime_sq * cos_p * cos_p
        r1 = a * (1.0 - ecc_sq) / ((1.0 - ecc_sq * sin_p * sin_p) ** 1.5)
        d = x / (n1 * k0)

        lat_rad = phi1 - (n1 * tan_p / r1) * (
            d**2 / 2.0
            - (5.0 + 3.0 * t1 + 10.0 * c1 - 4.0 * c1**2 - 9.0 * ecc_prime_sq) * d**4 / 24.0
            + (61.0 + 90.0 * t1 + 298.0 * c1 + 45.0 * t1**2 - 252.0 * ecc_prime_sq - 3.0 * c1**2) * d**6 / 720.0
        )
        lon_rad = (
            d
            - (1.0 + 2.0 * t1 + c1) * d**3 / 6.0
            + (5.0 - 2.0 * c1 + 28.0 * t1 - 3.0 * c1**2 + 8.0 * ecc_prime_sq + 24.0 * t1**2) * d**5 / 120.0
        ) / cos_p
        lons.append(lon_origin + math.degrees(lon_rad))
        lats.append(math.degrees(lat_rad))
    return lons, lats


def transform_utm_to_wgs84(xs: List[float], ys: List[float], utm_epsg: int = 32751) -> Tuple[List[float], List[float]]:
    if not xs:
        return [], []
    if Transformer is not None:
        transformer = Transformer.from_crs(f"EPSG:{utm_epsg}", "EPSG:4326", always_xy=True)
        lons, lats = transformer.transform(xs, ys)
        return [float(v) for v in lons], [float(v) for v in lats]
    return _utm_to_wgs84_math(xs, ys, utm_epsg)


def compute_row_hash(feature_id: str, x: float, y: float, survey_date: Optional[str]) -> str:
    payload = f"{feature_id}|{x:.3f}|{y:.3f}|{survey_date or ''}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _normalize_header_token(val: Any) -> str:
    if val is None:
        return ""
    return re.sub(r"[^a-z0-9]+", "_", str(val).strip().lower()).strip("_")


def detect_column_mapping(
    header_row: Iterable[Any],
    require_xy: bool = True,
    metric_fields: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, int]]:
    mapping: Dict[str, int] = {}
    active_aliases = get_active_header_aliases(metric_fields)
    fields = site_config.metric_fields if metric_fields is None else metric_fields
    metric_keys = [str(f["key"]).strip().lower() for f in fields if f.get("key")]

    tokens = [_normalize_header_token(c) for c in header_row]
    for idx, tok in enumerate(tokens):
        if not tok:
            continue
        for canonical, aliases in active_aliases.items():
            if canonical not in mapping and tok in aliases:
                mapping[canonical] = idx
                break
    if require_xy:
        if "x" in mapping and "y" in mapping and "id" in mapping:
            return mapping
        return None
    # Assay-only mode requires ID + at least one active commodity metric column
    if "id" in mapping and any(k in mapping for k in metric_keys):
        return mapping
    return None


def _iter_xlsx_rows(source: Union[str, BinaryIO]) -> Tuple[List[Tuple[int, Tuple[Any, ...]]], str]:
    wb = openpyxl.load_workbook(source, read_only=True, data_only=True)
    try:
        chosen_name = wb.sheetnames[0]
        collected: List[Tuple[int, Tuple[Any, ...]]] = []
        for sname in wb.sheetnames:
            ws = wb[sname]
            rows = list(ws.iter_rows(values_only=True))
            if len(rows) >= 2:
                chosen_name = sname
                collected = [(idx, r) for idx, r in enumerate(rows, start=1)]
                break
        return collected, chosen_name
    finally:
        wb.close()


def _iter_csv_rows(source: Union[str, BinaryIO]) -> Tuple[List[Tuple[int, Tuple[Any, ...]]], str]:
    if isinstance(source, str):
        with open(source, "rb") as fh:
            raw = fh.read()
    else:
        raw = source.read()

    text = None
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("utf-8", errors="replace")

    sample = text[:4096]
    delimiter = ","
    if sample.count(";") > sample.count(","):
        delimiter = ";"
    elif sample.count("\t") > sample.count(","):
        delimiter = "\t"

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = [(idx, tuple(r)) for idx, r in enumerate(reader, start=1)]
    return rows, "CSV"


def _load_tabular_rows(source: Union[str, BinaryIO], filename: str) -> Tuple[List[Tuple[int, Tuple[Any, ...]]], str]:
    lower_name = filename.lower()
    if lower_name.endswith(".xlsx"):
        return _iter_xlsx_rows(source)
    if lower_name.endswith(".csv"):
        return _iter_csv_rows(source)
    raise ValueError("Format file tidak didukung. Gunakan file .xlsx atau .csv.")


def parse_survey_file(
    source: Union[str, BinaryIO],
    filename: str,
    utm_epsg: int = 32751,
    custom_aliases: Optional[Dict[str, str]] = None,
    metric_fields: Optional[List[Dict[str, Any]]] = None,
    location_rules_profile: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Parse .xlsx or .csv survey file (coordinates X, Y, Z, ID, Lokasi, Contractor, Tanggal
    + optional commodity assay/quality columns defined by active site_config).
    """
    indexed_rows, sheet_name = _load_tabular_rows(source, filename)
    if not indexed_rows:
        raise ValueError("File kosong atau tidak memiliki baris data.")

    fields = site_config.metric_fields if metric_fields is None else metric_fields
    metric_specs = [
        (str(f["key"]).strip().lower(), str(f.get("label") or f["key"]).strip())
        for f in fields
        if f.get("key")
    ]
    loc_profile = (
        location_rules_profile if location_rules_profile is not None else site_config.location_rules_profile
    ).strip().lower()

    col_map: Optional[Dict[str, int]] = None
    data_start_pos = 0
    for pos, (_, r) in enumerate(indexed_rows[:10]):
        detected = detect_column_mapping(r, require_xy=True, metric_fields=fields)
        if detected:
            col_map = detected
            data_start_pos = pos + 1
            break

    if not col_map:
        metric_hint = ", ".join(lbl for _, lbl in metric_specs)
        opt_part = f", serta opsional {metric_hint}" if metric_hint else ""
        raise ValueError(
            "Header kolom wajib tidak ditemukan. Pastikan terdapat minimal kolom: X, Y, dan ID "
            f"(beserta Z, Lokasi, Contractor, Tanggal{opt_part})."
        )

    is_south_utm = 32701 <= int(utm_epsg) <= 32760
    is_north_utm = 32601 <= int(utm_epsg) <= 32660

    raw_records: List[Dict[str, Any]] = []
    warnings: List[str] = []
    seen_hash_to_idx: Dict[str, int] = {}
    in_file_duplicates = 0
    swapped_xy_count = 0

    has_contractor_col = "contractor" in col_map

    for row_num, r in indexed_rows[data_start_pos:]:
        if not r or not any(v is not None and str(v).strip() != "" for v in r):
            continue

        def get_cell(key: str) -> Any:
            idx = col_map.get(key)
            if idx is None or idx >= len(r):
                return None
            return r[idx]

        raw_x = get_cell("x")
        raw_y = get_cell("y")
        raw_id = get_cell("id")

        try:
            x = parse_float_strict(raw_x)
            y = parse_float_strict(raw_y)
        except ValueError as err:
            if len(warnings) < 50:
                warnings.append(f"Baris {row_num}: Koordinat X/Y tidak valid ({raw_x}, {raw_y}) — dilewati ({err}).")
            continue

        if is_south_utm and x > 8_000_000 and 100_000 <= y <= 900_000:
            x, y = y, x
            swapped_xy_count += 1

        if is_south_utm:
            valid_xy = 100_000 <= x <= 900_000 and 1_000_000 <= y <= 10_000_000
        elif is_north_utm:
            valid_xy = 100_000 <= x <= 900_000 and 0 <= y <= 10_000_000
        else:
            valid_xy = math.isfinite(x) and math.isfinite(y)

        if not valid_xy:
            if len(warnings) < 50:
                warnings.append(f"Baris {row_num}: Koordinat di luar rentang UTM ({x:.3f}, {y:.3f}) — dilewati.")
            continue

        feature_id = sanitize_upper(raw_id, default="")
        if not feature_id:
            feature_id = f"NO-ID-{row_num}"
            if len(warnings) < 50:
                warnings.append(f"Baris {row_num}: Kolom ID kosong, diberi label '{feature_id}'.")

        z_val, z_warn = parse_float_nullable(get_cell("z"), label="Z")
        if z_warn and len(warnings) < 50:
            warnings.append(f"Baris {row_num} ({feature_id}): {z_warn}.")

        metrics: Dict[str, float] = {}
        for mkey, mlbl in metric_specs:
            if mkey not in col_map:
                continue
            m_val, m_warn = parse_float_nullable(get_cell(mkey), label=mlbl)
            if m_warn and len(warnings) < 50:
                warnings.append(f"Baris {row_num} ({feature_id}): {m_warn}.")
            if m_val is not None:
                metrics[mkey] = round(m_val, 3)

        lokasi_raw_str = sanitize_upper(get_cell("lokasi"), default="TANPA LOKASI")
        contractor = sanitize_upper(get_cell("contractor"), default="-")

        if loc_profile == "ceria" and not has_contractor_col and "-" in lokasi_raw_str:
            prefix, rest = lokasi_raw_str.split("-", 1)
            prefix = prefix.strip()
            rest = rest.strip()
            if prefix in KNOWN_CONTRACTOR_PREFIXES and rest:
                contractor = prefix
                lokasi_raw_str = rest

        lokasi = sanitize_lokasi(lokasi_raw_str, custom_aliases=custom_aliases, rules_profile=loc_profile)

        raw_dt = get_cell("tanggal")
        survey_date = parse_survey_date(raw_dt)
        if raw_dt is not None and str(raw_dt).strip() != "" and survey_date is None:
            if len(warnings) < 50:
                warnings.append(f"Baris {row_num} ({feature_id}): Format tanggal '{raw_dt}' tidak dikenali.")

        r_hash = compute_row_hash(feature_id, x, y, survey_date)
        if r_hash in seen_hash_to_idx:
            # Merge non-null metric values if duplicate row carries assay numbers
            prev = raw_records[seen_hash_to_idx[r_hash]]
            prev_metrics = prev.setdefault("metrics", {})
            for mk, mv in metrics.items():
                if mk not in prev_metrics or prev_metrics[mk] is None:
                    prev_metrics[mk] = mv
                if mk in ("ni", "fe", "mgo", "sio2", "co") and prev.get(mk) is None:
                    prev[mk] = mv
            in_file_duplicates += 1
            continue

        seen_hash_to_idx[r_hash] = len(raw_records)
        raw_records.append(
            {
                "feature_id": feature_id,
                "x_utm": round(x, 3),
                "y_utm": round(y, 3),
                "z_elev": round(z_val, 3) if z_val is not None else None,
                "lokasi_raw": lokasi_raw_str,
                "lokasi": lokasi,
                "contractor": contractor,
                "survey_date": survey_date,
                "ni": metrics.get("ni"),
                "fe": metrics.get("fe"),
                "mgo": metrics.get("mgo"),
                "sio2": metrics.get("sio2"),
                "co": metrics.get("co"),
                "metrics": metrics,
                "row_hash": r_hash,
            }
        )

    if swapped_xy_count > 0:
        warnings.insert(
            0,
            f"Terdeteksi {swapped_xy_count} baris dengan kolom X & Y tertukar (Northing/Easting) dan telah dikoreksi otomatis.",
        )

    if not raw_records:
        raise ValueError("Tidak ada baris koordinat X, Y valid yang dapat diimpor dari file ini.")

    xs = [rec["x_utm"] for rec in raw_records]
    ys = [rec["y_utm"] for rec in raw_records]
    lons, lats = transform_utm_to_wgs84(xs, ys, utm_epsg=utm_epsg)

    for rec, lon, lat in zip(raw_records, lons, lats):
        rec["lon"] = round(lon, 7)
        rec["lat"] = round(lat, 7)

    return {
        "sheet_name": sheet_name,
        "total_valid_in_file": len(raw_records) + in_file_duplicates,
        "in_file_duplicates": in_file_duplicates,
        "records": raw_records,
        "warnings": warnings,
    }


def parse_assay_file(
    source: Union[str, BinaryIO],
    filename: str,
    metric_fields: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Parse .xlsx or .csv assay/quality update file for the active commodity profile.
    Rows with all metric cells empty are safely skipped so existing DB values are never wiped.
    """
    fields = site_config.metric_fields if metric_fields is None else metric_fields
    metric_specs = [
        (str(f["key"]).strip().lower(), str(f.get("label") or f["key"]).strip())
        for f in fields
        if f.get("key")
    ]
    if not metric_specs:
        raise ValueError("Profil komoditas aktif tidak memiliki kolom kadar/kualitas lab.")

    indexed_rows, sheet_name = _load_tabular_rows(source, filename)
    if not indexed_rows:
        raise ValueError("File kosong atau tidak memiliki baris data.")

    col_map: Optional[Dict[str, int]] = None
    data_start_pos = 0
    for pos, (_, r) in enumerate(indexed_rows[:10]):
        detected = detect_column_mapping(r, require_xy=False, metric_fields=fields)
        if detected:
            col_map = detected
            data_start_pos = pos + 1
            break

    metric_hint = ", ".join(lbl for _, lbl in metric_specs)
    if not col_map:
        raise ValueError(
            "Header kolom kadar tidak ditemukan. Pastikan terdapat kolom ID serta minimal satu kolom "
            f"kualitas/kadar: {metric_hint}."
        )

    by_fid: Dict[str, Dict[str, float]] = {}
    warnings: List[str] = []
    total_rows = 0
    skipped_empty = 0

    for row_num, r in indexed_rows[data_start_pos:]:
        if not r or not any(v is not None and str(v).strip() != "" for v in r):
            continue
        total_rows += 1

        def get_cell(key: str) -> Any:
            idx = col_map.get(key)
            if idx is None or idx >= len(r):
                return None
            return r[idx]

        fid = sanitize_upper(get_cell("id"), default="")
        if not fid:
            skipped_empty += 1
            continue

        row_metrics: Dict[str, float] = {}
        for mkey, mlbl in metric_specs:
            if mkey not in col_map:
                continue
            m_val, m_warn = parse_float_nullable(get_cell(mkey), label=mlbl)
            if m_warn and len(warnings) < 50:
                warnings.append(f"Baris {row_num} ({fid}): {m_warn}.")
            if m_val is not None:
                row_metrics[mkey] = round(m_val, 3)

        if not row_metrics:
            skipped_empty += 1
            continue

        existing = by_fid.setdefault(fid, {})
        existing.update(row_metrics)

    if not by_fid:
        raise ValueError(f"Tidak ada baris kadar ({metric_hint}) yang terisi di dalam file ini.")

    records = [
        {
            "feature_id": fid,
            "ni": vals.get("ni"),
            "fe": vals.get("fe"),
            "mgo": vals.get("mgo"),
            "sio2": vals.get("sio2"),
            "co": vals.get("co"),
            "metrics": vals,
        }
        for fid, vals in by_fid.items()
    ]
    return {
        "sheet_name": sheet_name,
        "total_rows": total_rows,
        "skipped_empty": skipped_empty,
        "records": records,
        "warnings": warnings,
    }


def classify_geotech_daily_shift(
    r_daily_cm: Optional[float],
    thresholds: Optional[Tuple[float, float, float]] = None,
) -> Tuple[str, str]:
    """
    Classify daily slope movement magnitude (cm) using configurable TARP thresholds:
    - < t1      -> Aman (Hijau)
    - t1 - t2   -> Medium (Kuning)
    - t2 - t3   -> Tinggi (Orange)
    - > t3      -> Extreme (Merah)
    """
    t1, t2, t3 = thresholds if thresholds is not None else site_config.geotech_tarp_thresholds
    if r_daily_cm is None or math.isnan(r_daily_cm):
        return "Aman", "#16a34a"
    val = abs(float(r_daily_cm))
    if val < t1:
        return "Aman", "#16a34a"
    if val < t2:
        return "Medium", "#eab308"
    if val <= t3:
        return "Tinggi", "#f97316"
    return "Extreme", "#ef4444"


def parse_geotech_file(
    source: Union[str, BinaryIO],
    filename: str,
    utm_epsg: int = 32751,
    safety_radius_cm: float = 10.0,
) -> Dict[str, Any]:
    """
    Parse slope monitoring geotech workbook (format `2026_Monitoring_Geotech.xlsx`):
    - Each sheet represents an Area/Pit (e.g. ARJUNA, MEGA STOCKPILE, HANOMAN).
    - Within each sheet, multiple stakes sit side-by-side in horizontal blocks:
        Row H:   NAMA PATOK | <STAKE_NAME> | ... | Deviasi Harian (cm) | ... | Deviasi dari Base (cm)
        Row H+1: Koordinat  | Y | X | Z | ...
        Row H+2: BASE KOORDINAT | base_y | base_x | base_z
        Row H+3+: <Date> | y_utm | x_utm | z_elev
    - Automatically detects Y/X/Z column order per block and transforms Base (X, Y) to WGS84 (lon, lat).
    """
    lower = (filename or "").lower()
    if not lower.endswith(".xlsx"):
        raise ValueError("Format file monitoring geotech harus .xlsx (contoh: 2026_Monitoring_Geotech.xlsx).")

    wb = openpyxl.load_workbook(source, read_only=True, data_only=True)
    stakes_by_name: Dict[str, Dict[str, Any]] = {}
    readings_by_key: Dict[Tuple[str, str], Dict[str, Any]] = {}
    areas_seen: List[str] = []
    warnings: List[str] = []
    total_rows = 0

    try:
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows = [tuple(r) for r in ws.iter_rows(values_only=True)]
            if not rows:
                continue

            area_name = sanitize_upper(sheet_name, default="UMUM")

            # Scan top rows for blocks starting with "NAMA PATOK"
            header_row_idx: Optional[int] = None
            block_starts: List[int] = []
            for r_idx in range(min(6, len(rows))):
                row_vals = rows[r_idx]
                found_cols = []
                for c_idx, cell in enumerate(row_vals):
                    txt = sanitize_upper(cell, default="")
                    if txt in ("NAMA PATOK", "PATOK ID", "NAMA_PATOK", "PATOK"):
                        found_cols.append(c_idx)
                if found_cols:
                    header_row_idx = r_idx
                    block_starts = found_cols
                    break

            if header_row_idx is None or not block_starts:
                continue

            if area_name not in areas_seen:
                areas_seen.append(area_name)

            header_row = rows[header_row_idx]
            sub_row = rows[header_row_idx + 1] if header_row_idx + 1 < len(rows) else ()

            for c_start in block_starts:
                # Stake name is typically right next to "NAMA PATOK" (c_start + 1)
                stake_raw = header_row[c_start + 1] if c_start + 1 < len(header_row) else None
                stake_name = sanitize_upper(stake_raw, default="")
                if not stake_name:
                    continue

                # Detect X, Y, Z offsets from sub-header row (default: Y=+1, X=+2, Z=+3)
                col_x = c_start + 2
                col_y = c_start + 1
                col_z = c_start + 3
                for offset in (1, 2, 3):
                    idx = c_start + offset
                    if idx < len(sub_row):
                        sub_txt = sanitize_upper(sub_row[idx], default="")
                        if sub_txt in ("X", "EASTING", "X (EASTING)"):
                            col_x = idx
                        elif sub_txt in ("Y", "NORTHING", "Y (NORTHING)"):
                            col_y = idx
                        elif sub_txt in ("Z", "ELEVASI", "Z (ELEVASI)", "RL"):
                            col_z = idx

                base_x: Optional[float] = None
                base_y: Optional[float] = None
                base_z: Optional[float] = None
                stake_readings: List[Dict[str, Any]] = []

                for r_idx in range(header_row_idx + 2, len(rows)):
                    r = rows[r_idx]
                    if c_start >= len(r):
                        continue
                    label_val = r[c_start]
                    if label_val is None or str(label_val).strip() == "":
                        continue

                    x_raw = r[col_x] if col_x < len(r) else None
                    y_raw = r[col_y] if col_y < len(r) else None
                    z_raw = r[col_z] if col_z < len(r) else None

                    x_val, _ = parse_float_nullable(x_raw, label="X")
                    y_val, _ = parse_float_nullable(y_raw, label="Y")
                    z_val, _ = parse_float_nullable(z_raw, label="Z")

                    label_upper = sanitize_upper(label_val, default="")
                    if "BASE" in label_upper:
                        if x_val is not None and y_val is not None and x_val > 1000 and y_val > 1000:
                            base_x = round(x_val, 4)
                            base_y = round(y_val, 4)
                            base_z = round(z_val, 4) if z_val is not None else None
                        continue

                    obs_date = parse_survey_date(label_val)
                    if not obs_date:
                        continue

                    # Skip placeholder zero/empty rows
                    if x_val is None or y_val is None or x_val <= 1000 or y_val <= 1000:
                        continue

                    total_rows += 1
                    stake_readings.append(
                        {
                            "stake_name": stake_name,
                            "obs_date": obs_date,
                            "x_utm": round(x_val, 4),
                            "y_utm": round(y_val, 4),
                            "z_elev": round(z_val, 4) if z_val is not None else None,
                        }
                    )

                # If BASE KOORDINAT row was absent, fall back to earliest reading as base
                if (base_x is None or base_y is None) and stake_readings:
                    earliest = min(stake_readings, key=lambda item: item["obs_date"])
                    base_x = earliest["x_utm"]
                    base_y = earliest["y_utm"]
                    base_z = earliest["z_elev"]
                    if len(warnings) < 50:
                        warnings.append(
                            f"Patok {stake_name} ({area_name}): baris BASE KOORDINAT tidak ditemukan, memakai tanggal terawal ({earliest['obs_date']}) sebagai base."
                        )

                if base_x is None or base_y is None:
                    if len(warnings) < 50:
                        warnings.append(f"Patok {stake_name} ({area_name}): dilewati karena koordinat base tidak valid.")
                    continue

                stakes_by_name[stake_name] = {
                    "stake_name": stake_name,
                    "area": area_name,
                    "base_x": base_x,
                    "base_y": base_y,
                    "base_z": base_z,
                    "safety_radius_cm": float(safety_radius_cm),
                }
                for rd in stake_readings:
                    readings_by_key[(stake_name, rd["obs_date"])] = rd
    finally:
        wb.close()

    if not stakes_by_name:
        raise ValueError(
            "Tidak ditemukan patok monitoring geotech yang valid. Pastikan sheet memiliki blok 'NAMA PATOK', "
            "'Koordinat (Y, X, Z)', dan 'BASE KOORDINAT'."
        )

    stakes_list = list(stakes_by_name.values())
    lons, lats = transform_utm_to_wgs84(
        [s["base_x"] for s in stakes_list],
        [s["base_y"] for s in stakes_list],
        utm_epsg=utm_epsg,
    )
    for idx, stake in enumerate(stakes_list):
        stake["lon"] = round(float(lons[idx]), 7)
        stake["lat"] = round(float(lats[idx]), 7)

    readings_list = sorted(readings_by_key.values(), key=lambda r: (r["stake_name"], r["obs_date"]))
    return {
        "areas": areas_seen,
        "stakes": stakes_list,
        "readings": readings_list,
        "total_rows": total_rows,
        "warnings": warnings,
    }
