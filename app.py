import base64
import csv
import gzip
import hmac
import io
import json
import os
import secrets
import threading
from functools import wraps
from typing import List

from flask import Flask, Response, g, jsonify, render_template, request, session
from flask.sessions import SecureCookieSessionInterface
from werkzeug.utils import secure_filename

try:
    from ldap3 import ALL, SIMPLE, Connection, Server
except ImportError:
    Server = None
    Connection = None
    ALL = None
    SIMPLE = None

from db import db_manager
from dem_service import dem_service
from geotech_report import build_geotech_excel_report
from importer import parse_assay_file, parse_geotech_file, parse_survey_file
from shapefile_service import normalize_vector_style, parse_vector_upload
from ortho_service import ortho_service
from site_config import site_config

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def required_env(name: str, hint: str = "") -> str:
    """Read a security-critical environment variable or stop the container.

    No secret is kept as a hardcoded fallback in source control: the value must
    come from the runtime environment (see `.env.example`). Fail-fast is
    deliberate -- silently booting with a published default password is worse
    than a container that refuses to start.
    """
    value = (os.environ.get(name) or "").strip()
    if not value:
        suffix = f" - {hint}" if hint else ""
        raise RuntimeError(
            f"Environment variable {name} wajib diisi{suffix}. "
            "Salin .env.example menjadi .env lalu isi nilainya."
        )
    return value


class DualOriginSessionInterface(SecureCookieSessionInterface):
    """Mark the session cookie Secure only when the request arrived over HTTPS (direct or via NPM),
    so LAN HTTP access and the public HTTPS DDNS origin both keep working."""

    def get_cookie_secure(self, app):
        proto = (request.headers.get("X-Forwarded-Proto") or request.scheme or "").split(",")[0].strip().lower()
        return proto == "https"


app = Flask(__name__)
app.session_interface = DualOriginSessionInterface()
app.secret_key = required_env(
    "SECRET_KEY", "kunci penandatangan sesi Flask; buat dengan secrets.token_urlsafe(48)"
)
app.config["MAX_CONTENT_LENGTH"] = int(os.environ.get("MAX_UPLOAD_MB", "100")) * 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

ADMIN_PASSWORD = required_env(
    "ADMIN_PASSWORD", "password bootstrap akun admin lokal (fallback bila LDAP tidak aktif)"
)
SC_API_KEY = required_env(
    "SC_API_KEY", "API key integrasi otomasi (n8n / dashboard BoD)"
)
UTM_EPSG = site_config.utm_epsg
UPLOADS_DIR = os.environ.get("UPLOADS_DIR", os.path.join(BASE_DIR, "uploads-archive"))

# Active Directory Settings (Optional; Local Admin auth is always available)
AD_SERVER = os.environ.get("AD_SERVER", "").strip()
AD_DOMAIN = os.environ.get("AD_DOMAIN", "").strip()
AD_SEARCH_BASE = os.environ.get("AD_SEARCH_BASE", "").strip()
AD_ADMIN_GROUP = os.environ.get("AD_ADMIN_GROUP", "Survey-Admin").strip().lower()
AD_VIEWER_GROUP = os.environ.get("AD_VIEWER_GROUP", "").strip().lower()

SEED_CANDIDATES = [
    os.environ.get("SEED_EXCEL_PATH", ""),
    os.path.join(BASE_DIR, "seed", "Export_Survey_SC.csv"),
    os.path.join(BASE_DIR, "seed", "Database_Survey-SC_2026.xlsx"),
    os.path.abspath(os.path.join(BASE_DIR, "..", "MTD", "Database_Survey-SC_2026.xlsx")),
]


def _get_seed_candidates() -> List[str]:
    cands = list(SEED_CANDIDATES)
    if site_config.seed_sample_data:
        prof = site_config.commodity_profile
        cands.extend(
            [
                os.path.join(BASE_DIR, "samples", f"sample_survey_{prof}.csv"),
                os.path.join(BASE_DIR, "samples", "sample_survey_nickel.csv"),
            ]
        )
    return cands

_boot_lock = threading.Lock()
_bootstrapped = False
_last_settings_sig = None


def sync_site_config_from_db(force: bool = False) -> None:
    """Keep site_config in sync with DB app_settings across Gunicorn workers without clobbering .env defaults."""
    global _last_settings_sig
    overrides = db_manager.get_site_settings()
    sig = json.dumps(overrides, sort_keys=True) if overrides else ""
    if force or (sig != _last_settings_sig):
        if sig:
            site_config.apply_overrides(overrides)
        elif force or (_last_settings_sig is not None and _last_settings_sig != ""):
            site_config.reload()
        _last_settings_sig = sig


def ensure_bootstrapped() -> None:
    global _bootstrapped
    if _bootstrapped:
        return
    with _boot_lock:
        if _bootstrapped:
            return
        db_manager.init_db(admin_password=ADMIN_PASSWORD)
        sync_site_config_from_db()
        if db_manager.get_total_points() == 0:
            aliases = db_manager.get_location_aliases()
            for candidate in _get_seed_candidates():
                if candidate and os.path.isfile(candidate):
                    try:
                        parsed = parse_survey_file(
                            candidate,
                            os.path.basename(candidate),
                            utm_epsg=site_config.utm_epsg,
                            custom_aliases=aliases,
                        )
                        report = db_manager.insert_parsed_batch(
                            parsed,
                            filename=os.path.basename(candidate),
                            uploaded_by="system-seed",
                        )
                        print(
                            f"[SC-Dashboard Seed] Imported {report['inserted_rows']} points "
                            f"(skipped duplicates={report['skipped_duplicates']}, warnings={report['warning_count']}) "
                            f"from {candidate}"
                        )
                    except Exception as err:
                        print(f"[SC-Dashboard Seed Error] {candidate}: {err}")
                    break
        _bootstrapped = True


# ── CSP NONCE, SECURITY HEADERS & GZIP COMPRESSION ───────────────────────────
@app.before_request
def before_any_request() -> None:
    ensure_bootstrapped()
    if not request.path.startswith("/static/") and not request.path.startswith("/api/glyphs/"):
        sync_site_config_from_db()
    g.csp_nonce = base64.b64encode(secrets.token_bytes(16)).decode("ascii")


@app.context_processor
def inject_csp_nonce():
    asset_files = [
        os.path.join(BASE_DIR, "static", "js", "dashboard.js"),
        os.path.join(BASE_DIR, "static", "js", "geotech.js"),
        os.path.join(BASE_DIR, "static", "js", "dem.js"),
        os.path.join(BASE_DIR, "static", "js", "ortho.js"),
        os.path.join(BASE_DIR, "static", "js", "vector.js"),
        os.path.join(BASE_DIR, "static", "js", "auth-admin.js"),
        os.path.join(BASE_DIR, "static", "css", "style.css"),
        os.path.join(BASE_DIR, "static", "css", "geotech.css"),
    ]
    mtimes = [int(os.path.getmtime(p)) for p in asset_files if os.path.isfile(p)]
    asset_v = str(max(mtimes)) if mtimes else "1"
    return {
        "csp_nonce": getattr(g, "csp_nonce", ""),
        "has_local_maplibre": os.path.isfile(os.path.join(BASE_DIR, "static", "vendor", "maplibre-gl.js")),
        "asset_v": asset_v,
        "site_config": site_config,
    }


@app.after_request
def finalize_response(response: Response) -> Response:
    # Automatic Gzip compression for JSON/CSV/JS/CSS payloads > 1 KB
    accept_enc = request.headers.get("Accept-Encoding", "")
    if (
        "gzip" in accept_enc.lower()
        and response.status_code == 200
        and not response.direct_passthrough
        and "Content-Encoding" not in response.headers
        and (
            response.mimetype.startswith("application/json")
            or response.mimetype.startswith("text/")
            or response.mimetype == "application/javascript"
        )
    ):
        data = response.get_data()
        if len(data) > 1024:
            compressed = gzip.compress(data, compresslevel=5)
            response.set_data(compressed)
            response.headers["Content-Encoding"] = "gzip"
            response.headers["Content-Length"] = str(len(compressed))
            vary = response.headers.get("Vary", "")
            if "Accept-Encoding" not in vary:
                response.headers["Vary"] = f"{vary}, Accept-Encoding".strip(", ")

    # Security Headers + WebGL & Basemap-ready CSP
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), payment=()"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    if request.path == "/api/logout":
        response.headers["Clear-Site-Data"] = '"cookies"'
    response.headers.pop("X-Powered-By", None)

    nonce = getattr(g, "csp_nonce", "")
    tile_hosts = (
        "https://server.arcgisonline.com https://services.arcgisonline.com "
        "https://mt0.google.com https://mt1.google.com https://mt2.google.com https://mt3.google.com "
        "https://*.tile.openstreetmap.org https://tile.openstreetmap.org "
        "https://*.tile.opentopomap.org https://*.basemaps.cartocdn.com "
        "https://demotiles.maplibre.org"
    )
    csp_policy = (
        "default-src 'self'; "
        f"script-src 'self' 'nonce-{nonce}'; "
        "style-src 'self' 'unsafe-inline'; "
        "worker-src 'self' blob:; "
        "child-src 'self' blob:; "
        f"img-src 'self' data: blob: {tile_hosts}; "
        f"connect-src 'self' {tile_hosts}; "
        "font-src 'self' data:; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "form-action 'self'; "
        "frame-ancestors 'self';"
    )
    response.headers["Content-Security-Policy"] = csp_policy
    return response


# ── AUTHENTICATION & RBAC (Active Directory Survey-Admin + Local Fallback) ───
def _extract_api_token() -> str:
    header_key = (request.headers.get("X-API-Key") or request.headers.get("X-Api-Key") or "").strip()
    if header_key:
        return header_key
    auth_header = (request.headers.get("Authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return ""


def is_valid_api_token() -> bool:
    if not SC_API_KEY:
        return False
    token = _extract_api_token()
    return bool(token) and hmac.compare_digest(token, SC_API_KEY)


def api_or_admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if is_valid_api_token():
            return f(*args, **kwargs)
        if "user_id" not in session:
            return jsonify({"error": "Unauthorized. Silakan login sebagai Administrator."}), 401
        if session.get("role") != "admin":
            return jsonify({"error": "Forbidden. Akun Anda tidak memiliki hak akses Administrator."}), 403
        return f(*args, **kwargs)

    return decorated


def authenticate_ad_user(username: str, password: str):
    if not AD_SERVER or Server is None:
        return None

    user_principal = f"{username}@{AD_DOMAIN}" if ("@" not in username and "\\" not in username and AD_DOMAIN) else username
    clean_username = username.split("@")[0].split("\\")[-1].strip()

    try:
        server = Server(AD_SERVER, get_info=ALL, connect_timeout=4)
        conn = Connection(server, user=user_principal, password=password, authentication=SIMPLE)
        if not conn.bind():
            return None

        search_filter = f"(sAMAccountName={clean_username})"
        conn.search(AD_SEARCH_BASE, search_filter, attributes=["displayName", "memberOf"])
        if not conn.entries:
            conn.unbind()
            return None

        entry = conn.entries[0]
        groups = [str(grp).lower() for grp in getattr(entry, "memberOf", [])]
        conn.unbind()

        role = None
        if AD_ADMIN_GROUP and any(AD_ADMIN_GROUP in grp for grp in groups):
            role = "admin"
        elif AD_VIEWER_GROUP and any(AD_VIEWER_GROUP in grp for grp in groups):
            role = "viewer"
        elif not AD_ADMIN_GROUP and not AD_VIEWER_GROUP:
            role = "admin"

        if role is None:
            return {
                "error_msg": (
                    f"Akses Ditolak: Akun '{clean_username}' tidak terdaftar dalam grup Active Directory "
                    f"'{os.environ.get('AD_ADMIN_GROUP', 'Survey-Admin')}'."
                )
            }

        display_name = (
            str(entry.displayName)
            if hasattr(entry, "displayName") and entry.displayName
            else clean_username
        )
        return {"username": clean_username, "display_name": display_name, "role": role}
    except Exception as err:
        print(f"[AD Auth Error]: {err}")
        return None


def _parse_multi_arg(param_name: str) -> List[str]:
    values: List[str] = []
    for raw in request.args.getlist(param_name):
        for part in raw.split(","):
            cleaned = part.strip().upper()
            if cleaned:
                values.append(cleaned)
    return values


# ── ROUTES: PAGES & HEALTH ────────────────────────────────────────────────────
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/favicon.ico")
def favicon():
    return app.send_static_file("favicon.svg")


@app.route("/healthz")
def healthz():
    return jsonify(
        {
            "status": "ok",
            "db_engine": db_manager.engine,
            "utm_epsg": site_config.utm_epsg,
            "utm_label": site_config.utm_label,
            "commodity_profile": site_config.commodity_profile,
            "modules": site_config.modules,
            "total_points": db_manager.get_total_points(),
        }
    )


@app.route("/api/config", methods=["GET"])
def api_config():
    return jsonify(site_config.to_public_dict())


UTM_ZONES_COMMON = [
    {"epsg": 32747, "label": "UTM 47S — Sumatera Barat / Bengkulu"},
    {"epsg": 32748, "label": "UTM 48S — Sumatera Selatan / Jawa Barat / Banten"},
    {"epsg": 32749, "label": "UTM 49S — Jawa Tengah / Jatim / Kalteng / Kalbar"},
    {"epsg": 32750, "label": "UTM 50S — Kaltim / Kalsel / Bali / NTB"},
    {"epsg": 32751, "label": "UTM 51S — Sulawesi Selatan / Tenggara / NTT"},
    {"epsg": 32752, "label": "UTM 52S — Maluku / Papua Barat"},
    {"epsg": 32753, "label": "UTM 53S — Papua Tengah"},
    {"epsg": 32754, "label": "UTM 54S — Papua Timur"},
    {"epsg": 32647, "label": "UTM 47N — Aceh / Sumatera Utara"},
    {"epsg": 32650, "label": "UTM 50N — Kalimantan Utara / Kaltim Utara"},
    {"epsg": 32651, "label": "UTM 51N — Sulawesi Utara / Gorontalo"},
    {"epsg": 32652, "label": "UTM 52N — Halmahera Utara / Maluku Utara"},
]


@app.route("/api/admin/settings", methods=["GET"])
@api_or_admin_required
def api_admin_get_settings():
    return jsonify(
        {
            "config": site_config.to_public_dict(),
            "overrides": db_manager.get_site_settings(),
            "presets": site_config.list_presets_summary(),
            "utm_zones": UTM_ZONES_COMMON,
        }
    )


@app.route("/api/admin/settings", methods=["PUT"])
@api_or_admin_required
def api_admin_save_settings():
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        return jsonify({"error": "Payload pengaturan tidak valid."}), 400

    clean: dict = {}
    for text_key, max_len in (("app_title", 120), ("company_name", 120), ("dept_name", 80)):
        if text_key in body and str(body[text_key] or "").strip():
            clean[text_key] = str(body[text_key]).strip()[:max_len]

    if "utm_epsg" in body and str(body["utm_epsg"] or "").strip():
        try:
            epsg_val = int(str(body["utm_epsg"]).strip())
            if not (1000 <= epsg_val <= 99999):
                raise ValueError()
            clean["utm_epsg"] = epsg_val
        except ValueError:
            return jsonify({"error": "Nilai UTM EPSG harus berupa kode integer valid (mis. 32750, 32751)."}), 400

    for num_key, lo, hi in (
        ("map_center_lon", -180.0, 180.0),
        ("map_center_lat", -90.0, 90.0),
        ("map_zoom", 3.0, 20.0),
        ("geotech_safety_radius_cm", 0.5, 500.0),
    ):
        if num_key in body and str(body[num_key] or "").strip() != "":
            try:
                v = float(str(body[num_key]).strip().replace(",", "."))
                if not (lo <= v <= hi):
                    raise ValueError()
                clean[num_key] = v
            except ValueError:
                return jsonify({"error": f"Nilai {num_key} di luar rentang valid ({lo}..{hi})."}), 400

    if "geotech_tarp_thresholds" in body:
        raw_t = body["geotech_tarp_thresholds"]
        if isinstance(raw_t, list) and len(raw_t) == 3:
            try:
                t1, t2, t3 = [float(x) for x in raw_t]
                if not (0 < t1 < t2 < t3):
                    raise ValueError()
                clean["geotech_tarp_thresholds"] = [t1, t2, t3]
            except (TypeError, ValueError):
                return jsonify({"error": "Ambang batas TARP harus 3 angka menaik (mis. 1, 5, 10)."}), 400

    if "commodity_profile" in body and str(body["commodity_profile"] or "").strip():
        clean["commodity_profile"] = str(body["commodity_profile"]).strip().lower()

    if "location_rules_profile" in body and str(body["location_rules_profile"] or "").strip():
        loc_p = str(body["location_rules_profile"]).strip().lower()
        if loc_p in ("none", "ceria"):
            clean["location_rules_profile"] = loc_p

    if "modules" in body and isinstance(body["modules"], list):
        mods = [str(m).strip().lower() for m in body["modules"] if str(m).strip()]
        if not any(m in ("points", "geotech") for m in mods):
            return jsonify({"error": "Minimal satu modul utama (Titik Survey atau Patok Geotech) harus aktif."}), 400
        clean["modules"] = mods

    if "logo_data_url" in body:
        logo_str = str(body["logo_data_url"] or "").strip()
        if logo_str:
            if not logo_str.startswith("data:image/") or len(logo_str) > 300_000:
                return jsonify({"error": "Logo harus berupa gambar PNG/SVG/JPG maksimal 200 KB."}), 400
            clean["logo_data_url"] = logo_str

    actor = session.get("username") or ("api-key" if is_valid_api_token() else "admin")
    db_manager.save_site_settings(clean, actor=actor)
    sync_site_config_from_db(force=True)
    return jsonify({"ok": True, "config": site_config.to_public_dict()})


@app.route("/api/admin/settings", methods=["DELETE"])
@api_or_admin_required
def api_admin_reset_settings():
    db_manager.reset_site_settings()
    sync_site_config_from_db(force=True)
    return jsonify({"ok": True, "config": site_config.to_public_dict()})


# ── ROUTES: AUTHENTICATION ────────────────────────────────────────────────────
@app.route("/api/login", methods=["POST"])
def api_login():
    body = request.get_json(silent=True) or {}
    username = (body.get("username") or "").strip()
    password = body.get("password") or ""

    if not username or not password:
        return jsonify({"error": "Username dan password wajib diisi."}), 400

    ad_result = authenticate_ad_user(username, password)
    if ad_result:
        if "error_msg" in ad_result:
            return jsonify({"error": ad_result["error_msg"]}), 403
        session["user_id"] = f"ad_{ad_result['username']}"
        session["username"] = ad_result["display_name"]
        session["role"] = ad_result["role"]
        session["auth_source"] = "Active Directory"
        return jsonify(
            {
                "ok": True,
                "username": ad_result["display_name"],
                "role": ad_result["role"],
                "auth_source": "Active Directory",
            }
        )

    local_user = db_manager.authenticate_local_user(username, password)
    if local_user:
        session["user_id"] = f"local_{local_user['id']}"
        session["username"] = local_user["username"]
        session["role"] = local_user["role"]
        session["auth_source"] = "Local Admin"
        return jsonify(
            {
                "ok": True,
                "username": local_user["username"],
                "role": local_user["role"],
                "auth_source": "Local Admin",
            }
        )

    return jsonify({"error": "Username atau password tidak sesuai."}), 401


@app.route("/api/logout", methods=["POST"])
def api_logout():
    session.clear()
    return jsonify({"ok": True})


@app.route("/api/me", methods=["GET"])
def api_me():
    if "user_id" in session:
        return jsonify(
            {
                "logged_in": True,
                "username": session.get("username"),
                "role": session.get("role"),
                "auth_source": session.get("auth_source", ""),
            }
        )
    return jsonify({"logged_in": False})


# ── ROUTES: SURVEY GEOSPATIAL DATA & FILTERS ──────────────────────────────────
@app.route("/api/filters", methods=["GET"])
def api_filters():
    return jsonify(db_manager.get_filter_metadata())


def _parse_optional_float(param_name: str):
    raw = (request.args.get(param_name) or "").strip().replace(",", ".")
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


@app.route("/api/points", methods=["GET"])
def api_points():
    id_query = (request.args.get("id") or "").strip()
    lokasi_list = _parse_multi_arg("lokasi")
    contractor_list = _parse_multi_arg("contractor")
    date_from = (request.args.get("date_from") or "").strip()
    date_to = (request.args.get("date_to") or "").strip()
    month = (request.args.get("month") or "").strip()
    assay_status = (request.args.get("assay_status") or "").strip().lower()
    ni_min = _parse_optional_float("ni_min")
    ni_max = _parse_optional_float("ni_max")
    metric_key = (request.args.get("metric_key") or "").strip().lower() or None
    metric_min = _parse_optional_float("metric_min")
    metric_max = _parse_optional_float("metric_max")

    payload = db_manager.query_points_compact(
        id_query=id_query,
        lokasi_list=lokasi_list,
        contractor_list=contractor_list,
        date_from=date_from,
        date_to=date_to,
        month=month,
        assay_status=assay_status,
        ni_min=ni_min,
        ni_max=ni_max,
        metric_key=metric_key,
        metric_min=metric_min,
        metric_max=metric_max,
    )
    return jsonify(payload)


@app.route("/api/search", methods=["GET"])
def api_search():
    q = (request.args.get("q") or "").strip()
    limit = min(max(int(request.args.get("limit", "20") or 20), 1), 50)
    results = db_manager.search_ids(q, limit=limit)
    return jsonify({"query": q, "results": results})


@app.route("/api/export.csv", methods=["GET"])
def api_export_csv():
    id_query = (request.args.get("id") or "").strip()
    lokasi_list = _parse_multi_arg("lokasi")
    contractor_list = _parse_multi_arg("contractor")
    date_from = (request.args.get("date_from") or "").strip()
    date_to = (request.args.get("date_to") or "").strip()
    month = (request.args.get("month") or "").strip()
    assay_status = (request.args.get("assay_status") or "").strip().lower()
    ni_min = _parse_optional_float("ni_min")
    ni_max = _parse_optional_float("ni_max")
    metric_key = (request.args.get("metric_key") or "").strip().lower() or None
    metric_min = _parse_optional_float("metric_min")
    metric_max = _parse_optional_float("metric_max")

    data = db_manager.query_points_compact(
        id_query=id_query,
        lokasi_list=lokasi_list,
        contractor_list=contractor_list,
        date_from=date_from,
        date_to=date_to,
        month=month,
        assay_status=assay_status,
        ni_min=ni_min,
        ni_max=ni_max,
        metric_key=metric_key,
        metric_min=metric_min,
        metric_max=metric_max,
    )
    lok_dict = data["lokasi_dict"]
    con_dict = data["contractor_dict"]
    metric_fields = site_config.metric_fields

    output = io.StringIO()
    writer = csv.writer(output)
    header = ["No", "ID", "X", "Y", "Z", "Lokasi", "Contractor", "Tanggal", "Latitude", "Longitude"]
    header.extend(str(f.get("label") or f["key"]) for f in metric_fields)
    writer.writerow(header)

    for idx, r in enumerate(data["rows"], start=1):
        # columns: ["id", "lon", "lat", "x", "y", "z", "fid", "lok", "con", "dt", "ni", "fe", "mgo", "sio2", "co", "metrics"]
        m_dict = r[15] if len(r) > 15 and isinstance(r[15], dict) else {}
        row_out = [
            idx,
            r[6],
            r[3],
            r[4],
            "" if r[5] is None else r[5],
            lok_dict[r[7]],
            con_dict[r[8]],
            r[9],
            r[2],
            r[1],
        ]
        for f in metric_fields:
            fk = str(f["key"]).strip().lower()
            val = m_dict.get(fk)
            row_out.append("" if val is None else val)
        writer.writerow(row_out)

    csv_bytes = output.getvalue().encode("utf-8-sig")
    export_fname = "Export_Survey_SC.csv" if site_config.commodity_profile == "nickel" else f"Export_Survey_{site_config.commodity_profile}.csv"
    return Response(
        csv_bytes,
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={export_fname}"},
    )


# ── ROUTES: UPLOAD TEMPLATES (EXCEL / CSV / GEOJSON) ─────────────────────────
def _sample_utm_origin(epsg: int):
    """Return realistic sample (x, y) in the configured UTM zone for template examples."""
    if epsg == 32748:
        return 695120.500, 9235410.250
    if epsg == 32750:
        return 548120.250, 9821450.500
    if 32601 <= epsg <= 32660:
        return 500120.500, 125410.250
    return 312120.500, 9572710.250


def _sample_metric_values(fields, row_idx: int):
    defaults = {
        "ni": (1.85, 1.32),
        "fe": (18.40, 32.10),
        "mgo": (16.20, 6.50),
        "sio2": (38.10, 24.40),
        "co": (0.06, 0.11),
        "cv": (5850, 4720),
        "tm": (18.50, 27.40),
        "im": (10.20, 14.10),
        "ash": (4.80, 6.90),
        "ts": (0.42, 0.68),
        "au": (2.45, 0.72),
        "ag": (14.20, 5.10),
        "cu": (0.35, 0.14),
        "al2o3": (49.50, 43.20),
        "fe2o3": (14.20, 19.80),
        "r_sio2": (3.10, 5.40),
    }
    vals = []
    for f in fields:
        fk = str(f.get("key") or "").strip().lower()
        pair = defaults.get(fk, (1.50, 0.80))
        vals.append(pair[row_idx % 2])
    return vals


@app.route("/api/templates/<template_name>", methods=["GET"])
def api_download_template(template_name: str):
    """Generate downloadable .xlsx / .csv / .geojson upload templates matching active site_config."""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill

    name = (template_name or "").strip().lower()
    fields = site_config.metric_fields
    x0, y0 = _sample_utm_origin(site_config.utm_epsg)
    prof = site_config.commodity_profile

    if name in ("survey.csv", "survey.xlsx"):
        headers = ["No", "ID", "X", "Y", "Z", "Lokasi", "Contractor", "Tanggal"] + [
            str(f.get("label") or f["key"]) for f in fields
        ]
        sample_rows = [
            [1, "PT-001", x0, y0, 185.250, "PIT ALPHA", "CONT-A", "2026-12-01", *_sample_metric_values(fields, 0)],
            [2, "PT-002", round(x0 + 45.5, 3), round(y0 + 32.2, 3), 181.400, "PIT ALPHA", "CONT-B", "2026-12-02", *_sample_metric_values(fields, 1)],
        ]
        if name.endswith(".csv"):
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(headers)
            w.writerows(sample_rows)
            return Response(
                buf.getvalue().encode("utf-8-sig"),
                mimetype="text/csv",
                headers={"Content-Disposition": f"attachment; filename=Template_Survey_{prof}.csv"},
            )
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Data_Survey"
        ws.append(headers)
        for cell in ws[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="0F172A")
            cell.alignment = Alignment(horizontal="center")
        for r in sample_rows:
            ws.append(r)
        out = io.BytesIO()
        wb.save(out)
        return Response(
            out.getvalue(),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename=Template_Survey_{prof}.xlsx"},
        )

    if name in ("assay.csv", "assay.xlsx"):
        if not fields:
            return jsonify({"error": "Profil komoditas aktif tidak menggunakan kolom kadar lab."}), 400
        headers = ["ID"] + [str(f.get("label") or f["key"]) for f in fields]
        sample_rows = [
            ["PT-001", *_sample_metric_values(fields, 0)],
            ["PT-002", *_sample_metric_values(fields, 1)],
        ]
        if name.endswith(".csv"):
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(headers)
            w.writerows(sample_rows)
            return Response(
                buf.getvalue().encode("utf-8-sig"),
                mimetype="text/csv",
                headers={"Content-Disposition": f"attachment; filename=Template_Assay_{prof}.csv"},
            )
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Update_Assay"
        ws.append(headers)
        for cell in ws[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="0F172A")
            cell.alignment = Alignment(horizontal="center")
        for r in sample_rows:
            ws.append(r)
        out = io.BytesIO()
        wb.save(out)
        return Response(
            out.getvalue(),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename=Template_Assay_{prof}.xlsx"},
        )

    if name == "geotech.xlsx":
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "PIT ALPHA"
        ws.append(["NAMA PATOK", "GT-01", None, None, None, "NAMA PATOK", "GT-02"])
        ws.append(["Koordinat", "Y", "X", "Z", None, "Koordinat", "Y", "X", "Z"])
        ws.append(["BASE KOORDINAT", y0, x0, 185.500, None, "BASE KOORDINAT", round(y0 + 30.0, 3), round(x0 + 40.0, 3), 182.100])
        ws.append(["2026-12-01", round(y0 + 0.004, 3), round(x0 + 0.003, 3), 185.498, None, "2026-12-01", round(y0 + 30.008, 3), round(x0 + 40.006, 3), 182.095])
        ws.append(["2026-12-02", round(y0 + 0.009, 3), round(x0 + 0.007, 3), 185.495, None, "2026-12-02", round(y0 + 30.025, 3), round(x0 + 40.018, 3), 182.088])
        ws.append(["2026-12-03", round(y0 + 0.014, 3), round(x0 + 0.011, 3), 185.492, None, "2026-12-03", round(y0 + 30.048, 3), round(x0 + 40.032, 3), 182.080])
        for cell in ws[1]:
            if cell.value:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="0F172A")
        for cell in ws[2]:
            if cell.value:
                cell.font = Font(bold=True)
                cell.fill = PatternFill("solid", fgColor="E2E8F0")
        out = io.BytesIO()
        wb.save(out)
        return Response(
            out.getvalue(),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": "attachment; filename=Template_Monitoring_Geotech.xlsx"},
        )

    if name == "vector.geojson":
        from importer import transform_utm_to_wgs84

        lons, lats = transform_utm_to_wgs84(
            [x0, x0 + 60.0, x0 + 120.0],
            [y0, y0 + 40.0, y0 + 90.0],
            utm_epsg=site_config.utm_epsg,
        )
        gj = {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "properties": {"Nama_Layer": "CONTOH_ALIRAN_AIR", "Tipe": "Drainage"},
                    "geometry": {
                        "type": "LineString",
                        "coordinates": [[round(lo, 6), round(la, 6)] for lo, la in zip(lons, lats)],
                    },
                }
            ],
        }
        return Response(
            json.dumps(gj, indent=2).encode("utf-8"),
            mimetype="application/geo+json",
            headers={"Content-Disposition": "attachment; filename=Template_Layer_Vector.geojson"},
        )

    return jsonify({"error": "Template tidak dikenal. Pilih: survey.xlsx, survey.csv, assay.xlsx, assay.csv, geotech.xlsx, atau vector.geojson."}), 404


# ── ROUTES: WEEKLY/MONTHLY UPLOAD, ASSAY UPDATE & ADMIN LOCATION CLEANUP ─────
@app.route("/api/batches", methods=["GET"])
def api_batches():
    limit = min(max(int(request.args.get("limit", "30") or 30), 1), 100)
    return jsonify({"batches": db_manager.list_batches(limit=limit)})


@app.route("/api/upload", methods=["POST"])
@api_or_admin_required
def api_upload():
    if "file" not in request.files:
        return jsonify({"error": "File (.xlsx atau .csv) wajib dilampirkan."}), 400

    uploaded = request.files["file"]
    raw_filename = uploaded.filename or "upload.xlsx"
    lower_name = raw_filename.lower()
    if not (lower_name.endswith(".xlsx") or lower_name.endswith(".csv")):
        return jsonify({"error": "Format file tidak didukung. Harap unggah file .xlsx atau .csv."}), 400

    raw_bytes = uploaded.read()
    if not raw_bytes:
        return jsonify({"error": "File kosong."}), 400

    uploader = session.get("username") or ("api-key" if is_valid_api_token() else "admin")
    safe_name = secure_filename(raw_filename) or "survey_upload.xlsx"

    try:
        aliases = db_manager.get_location_aliases()
        parsed = parse_survey_file(io.BytesIO(raw_bytes), safe_name, utm_epsg=site_config.utm_epsg, custom_aliases=aliases)
        report = db_manager.insert_parsed_batch(parsed, filename=raw_filename, uploaded_by=uploader)
    except ValueError as err:
        return jsonify({"error": str(err)}), 400
    except Exception as err:
        return jsonify({"error": f"Gagal memproses file: {err}"}), 500

    try:
        os.makedirs(UPLOADS_DIR, exist_ok=True)
        archive_path = os.path.join(UPLOADS_DIR, f"batch_{report['batch_id']}_{safe_name}")
        with open(archive_path, "wb") as fh:
            fh.write(raw_bytes)
    except OSError:
        pass

    return jsonify({"ok": True, "report": report})


@app.route("/api/upload/assay", methods=["POST"])
@api_or_admin_required
def api_upload_assay():
    """Mode 2 Upload: Update Ni, Fe, MgO, SiO2 by Feature ID without wiping empty cells."""
    if "file" not in request.files:
        return jsonify({"error": "File kadar (.xlsx atau .csv) wajib dilampirkan."}), 400

    uploaded = request.files["file"]
    raw_filename = uploaded.filename or "assay_upload.csv"
    lower_name = raw_filename.lower()
    if not (lower_name.endswith(".xlsx") or lower_name.endswith(".csv")):
        return jsonify({"error": "Format file tidak didukung. Harap unggah file .xlsx atau .csv."}), 400

    raw_bytes = uploaded.read()
    if not raw_bytes:
        return jsonify({"error": "File kosong."}), 400

    uploader = session.get("username") or ("api-key" if is_valid_api_token() else "admin")
    safe_name = secure_filename(raw_filename) or "assay_upload.csv"

    try:
        parsed = parse_assay_file(io.BytesIO(raw_bytes), safe_name)
        report = db_manager.update_assay_batch(parsed, filename=raw_filename, uploaded_by=uploader)
    except ValueError as err:
        return jsonify({"error": str(err)}), 400
    except Exception as err:
        return jsonify({"error": f"Gagal memproses file kadar: {err}"}), 500

    try:
        os.makedirs(UPLOADS_DIR, exist_ok=True)
        archive_path = os.path.join(UPLOADS_DIR, f"assay_{report['batch_id']}_{safe_name}")
        with open(archive_path, "wb") as fh:
            fh.write(raw_bytes)
    except OSError:
        pass

    return jsonify({"ok": True, "report": report})


# ── ROUTES: GEOTECH SLOPE MONITORING STAKES ──────────────────────────────────
@app.route("/api/geotech/stakes", methods=["GET"])
def api_geotech_stakes():
    return jsonify(db_manager.list_geotech_stakes())


@app.route("/api/geotech/stakes/<int:stake_id>/history", methods=["GET"])
def api_geotech_stake_history(stake_id: int):
    data = db_manager.get_geotech_stake_history(stake_id)
    if not data:
        return jsonify({"error": "Patok monitoring geotech tidak ditemukan."}), 404
    return jsonify(data)


@app.route("/api/geotech/export.xlsx", methods=["GET"])
@api_or_admin_required
def api_geotech_export_xlsx():
    """Export Daily (1 date) or Weekly (date range) Geotech report to formatted Excel (.xlsx)."""
    mode = (request.args.get("mode") or "daily").strip().lower()
    if mode not in ("daily", "weekly"):
        return jsonify({"error": "Parameter mode harus 'daily' atau 'weekly'."}), 400

    target_date = (request.args.get("date") or "").strip() or None
    start_date = (request.args.get("start_date") or "").strip() or None
    end_date = (request.args.get("end_date") or "").strip() or None
    area = (request.args.get("area") or "").strip()

    report_data = db_manager.get_geotech_report_data(
        mode=mode,
        target_date=target_date,
        start_date=start_date,
        end_date=end_date,
        area=area,
    )
    xlsx_bytes, filename = build_geotech_excel_report(report_data, ortho_service=ortho_service)
    return Response(
        xlsx_bytes,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@app.route("/api/upload/geotech", methods=["POST"])
@api_or_admin_required
def api_upload_geotech():
    """Mode 3 Upload: Upload Slope Monitoring Geotech workbook (.xlsx)."""
    if "file" not in request.files:
        return jsonify({"error": "File monitoring geotech (.xlsx) wajib dilampirkan."}), 400

    uploaded = request.files["file"]
    raw_filename = uploaded.filename or "monitoring_geotech.xlsx"
    if not raw_filename.lower().endswith(".xlsx"):
        return jsonify({"error": "Format file tidak didukung. Harap unggah file .xlsx (contoh: 2026_Monitoring_Geotech.xlsx)."}), 400

    raw_bytes = uploaded.read()
    if not raw_bytes:
        return jsonify({"error": "File kosong."}), 400

    uploader = session.get("username") or ("api-key" if is_valid_api_token() else "admin")
    safe_name = secure_filename(raw_filename) or "monitoring_geotech.xlsx"

    try:
        parsed = parse_geotech_file(
            io.BytesIO(raw_bytes),
            safe_name,
            utm_epsg=site_config.utm_epsg,
            safety_radius_cm=site_config.geotech_safety_radius_cm,
        )
        report = db_manager.upsert_geotech_batch(parsed, filename=raw_filename, uploaded_by=uploader)
    except ValueError as err:
        return jsonify({"error": str(err)}), 400
    except Exception as err:
        return jsonify({"error": f"Gagal memproses file geotech: {err}"}), 500

    try:
        os.makedirs(UPLOADS_DIR, exist_ok=True)
        archive_path = os.path.join(UPLOADS_DIR, f"geotech_{report['batch_id']}_{safe_name}")
        with open(archive_path, "wb") as fh:
            fh.write(raw_bytes)
    except OSError:
        pass

    return jsonify({"ok": True, "report": report})


@app.route("/api/admin/locations", methods=["GET"])
@api_or_admin_required
def api_admin_locations():
    return jsonify(db_manager.list_locations_admin())


@app.route("/api/admin/locations/merge", methods=["POST"])
@api_or_admin_required
def api_admin_locations_merge():
    body = request.get_json(silent=True) or {}
    sources = body.get("sources") or []
    target = body.get("target") or ""
    save_alias = bool(body.get("save_alias", True))
    actor = session.get("username") or "admin"
    try:
        result = db_manager.merge_locations(sources=sources, target=target, save_alias=save_alias, actor=actor)
        return jsonify({"ok": True, **result})
    except ValueError as err:
        return jsonify({"error": str(err)}), 400


@app.route("/api/admin/locations/aliases/<path:alias>", methods=["DELETE"])
@api_or_admin_required
def api_admin_delete_alias(alias: str):
    removed = db_manager.delete_location_alias(alias)
    if not removed:
        return jsonify({"error": "Aturan alias tidak ditemukan."}), 404
    return jsonify({"ok": True, "alias": alias})


@app.route("/api/points/<int:point_id>/lokasi", methods=["PATCH"])
@api_or_admin_required
def api_update_point_lokasi(point_id: int):
    body = request.get_json(silent=True) or {}
    new_lokasi = body.get("lokasi") or ""
    try:
        updated = db_manager.update_point_lokasi(point_id, new_lokasi)
        if not updated:
            return jsonify({"error": "Titik survei tidak ditemukan."}), 404
        return jsonify({"ok": True, **updated})
    except ValueError as err:
        return jsonify({"error": str(err)}), 400


@app.route("/api/batches/<int:batch_id>", methods=["DELETE"])
@api_or_admin_required
def api_delete_batch(batch_id: int):
    deleted = db_manager.delete_batch(batch_id)
    if not deleted:
        return jsonify({"error": "Batch upload tidak ditemukan."}), 404
    return jsonify({"ok": True, **deleted})


@app.route("/api/glyphs/<fontstack>/<range_pbf>.pbf", methods=["GET"])
def api_glyphs(fontstack: str, range_pbf: str):
    """Serve bundled local MapLibre PBF glyphs so feature ID labels always render offline & fast."""
    local_pbf = os.path.join(BASE_DIR, "static", "vendor", "fonts", "Noto Sans Bold", f"{range_pbf}.pbf")
    if os.path.isfile(local_pbf):
        with open(local_pbf, "rb") as fh:
            data = fh.read()
        return Response(
            data,
            mimetype="application/x-protobuf",
            headers={"Cache-Control": "public, max-age=604800"},
        )
    # Valid empty protobuf for unused Unicode ranges (Survey IDs are ASCII 0-255)
    return Response(b"", mimetype="application/x-protobuf", headers={"Cache-Control": "public, max-age=86400"})


# ── ROUTES: HISTORICAL WEEKLY ORTHOPHOTO (NAS) ────────────────────────────────
@app.route("/api/ortho/layers", methods=["GET"])
def api_ortho_layers():
    return jsonify(ortho_service.list_catalog())


@app.route("/api/ortho/<layer_id>/tiles/<int:z>/<int:x>/<int:y>.webp", methods=["GET"])
@app.route("/api/ortho/<layer_id>/tiles/<int:z>/<int:x>/<int:y>.png", methods=["GET"])
def api_ortho_tile(layer_id: str, z: int, x: int, y: int):
    if z < 0 or z > 24 or x < 0 or y < 0:
        tile_bytes, mime = ortho_service.get_transparent_tile()
        return Response(tile_bytes, mimetype=mime)

    tile_bytes, mime = ortho_service.render_tile(layer_id, z, x, y)
    return Response(
        tile_bytes,
        mimetype=mime,
        headers={"Cache-Control": "public, max-age=86400"},
    )


# ── ROUTES: LIDAR DEM TERRAIN & HILLSHADE (NAS /data/orthophoto/dem) ─────────
@app.route("/api/dem/layers", methods=["GET"])
def api_dem_layers():
    return jsonify(dem_service.list_catalog())


@app.route("/api/dem/<layer_id>/tiles/<int:z>/<int:x>/<int:y>.png", methods=["GET"])
def api_dem_tile(layer_id: str, z: int, x: int, y: int):
    if z < 0 or z > 22 or x < 0 or y < 0:
        tile_bytes, mime = dem_service.get_flat_tile()
        return Response(tile_bytes, mimetype=mime)

    tile_bytes, mime = dem_service.render_terrarium_tile(layer_id, z, x, y)
    return Response(
        tile_bytes,
        mimetype=mime,
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.route("/api/dem/point", methods=["GET"])
def api_dem_point():
    try:
        lon = float(request.args.get("lon", ""))
        lat = float(request.args.get("lat", ""))
    except (TypeError, ValueError):
        return jsonify({"error": "Parameter lon dan lat wajib berupa angka valid."}), 400
    if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
        return jsonify({"error": "Koordinat lon/lat di luar rentang valid."}), 400
    layer_id = (request.args.get("layer_id") or "all").strip()
    return jsonify(dem_service.sample_point(lon, lat, layer_id=layer_id))


@app.route("/api/dem/profile", methods=["POST"])
def api_dem_profile():
    body = request.get_json(silent=True) or {}
    raw_points = body.get("points")
    if not isinstance(raw_points, list) or len(raw_points) < 2:
        return jsonify({"error": "Minimal 2 titik [lon, lat] diperlukan untuk cross-section."}), 400
    parsed_pts = []
    for item in raw_points:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            return jsonify({"error": "Format titik harus [lon, lat]."}), 400
        try:
            lon = float(item[0])
            lat = float(item[1])
        except (TypeError, ValueError):
            return jsonify({"error": "Koordinat titik cross-section tidak valid."}), 400
        if not (-180.0 <= lon <= 180.0 and -90.0 <= lat <= 90.0):
            return jsonify({"error": "Koordinat titik cross-section di luar rentang valid."}), 400
        parsed_pts.append((lon, lat))
    layer_id = str(body.get("layer_id") or "all").strip()
    try:
        samples = int(body.get("samples", 200))
    except (TypeError, ValueError):
        samples = 200
    try:
        result = dem_service.sample_profile(parsed_pts, layer_id=layer_id, num_samples=samples)
    except ValueError as err:
        return jsonify({"error": str(err)}), 400
    return jsonify(result)


# ── ROUTES: SHAPEFILE / VECTOR OVERLAY LAYERS ────────────────────────────────
@app.route("/api/vectors", methods=["GET"])
def api_vectors_list():
    layers = db_manager.list_vector_layers()
    return jsonify({"count": len(layers), "layers": layers})


@app.route("/api/vectors/<int:layer_id>/geojson", methods=["GET"])
def api_vectors_geojson(layer_id: int):
    raw_json = db_manager.get_vector_layer_geojson(layer_id)
    if raw_json is None:
        return jsonify({"error": "Layer shapefile tidak ditemukan."}), 404
    return Response(
        raw_json,
        mimetype="application/geo+json",
        headers={"Cache-Control": "public, max-age=300"},
    )


@app.route("/api/vectors/inspect", methods=["POST"])
@api_or_admin_required
def api_vectors_inspect():
    """Inspect an uploaded .zip (Shapefile) or .geojson before saving to preview geometry & .dbf fields."""
    if "file" not in request.files:
        return jsonify({"error": "File .zip (Shapefile) atau .geojson wajib dilampirkan."}), 400
    uploaded = request.files["file"]
    raw_filename = uploaded.filename or "layer.zip"
    raw_bytes = uploaded.read()
    if not raw_bytes:
        return jsonify({"error": "File kosong."}), 400
    crs_override = (request.form.get("crs") or "auto").strip()
    try:
        parsed = parse_vector_upload(raw_bytes, raw_filename, crs_override=crs_override, default_epsg=site_config.utm_epsg)
    except (ValueError, RuntimeError) as err:
        return jsonify({"error": str(err)}), 400
    return jsonify(
        {
            "ok": True,
            "filename": raw_filename,
            "geom_type": parsed["geom_type"],
            "feature_count": parsed["feature_count"],
            "fields": parsed["fields"],
            "crs_source": parsed["crs_source"],
            "bbox_wgs84": parsed["bbox_wgs84"],
            "default_style": normalize_vector_style(parsed["geom_type"], None),
        }
    )


@app.route("/api/vectors", methods=["POST"])
@api_or_admin_required
def api_vectors_create():
    """Upload and persist a Shapefile (.zip) or GeoJSON overlay with custom symbology & label column."""
    if "file" not in request.files:
        return jsonify({"error": "File .zip (Shapefile) atau .geojson wajib dilampirkan."}), 400
    uploaded = request.files["file"]
    raw_filename = uploaded.filename or "layer.zip"
    raw_bytes = uploaded.read()
    if not raw_bytes:
        return jsonify({"error": "File kosong."}), 400

    layer_name = (request.form.get("name") or os.path.splitext(os.path.basename(raw_filename))[0]).strip()
    if not layer_name:
        layer_name = "Layer SHP"
    crs_override = (request.form.get("crs") or "auto").strip()
    visible_default = str(request.form.get("visible_default") or "false").strip().lower() in ("1", "true", "yes")

    raw_style_str = request.form.get("style_json") or "{}"
    try:
        raw_style = json.loads(raw_style_str) if raw_style_str else {}
    except Exception:
        raw_style = {}

    try:
        parsed = parse_vector_upload(raw_bytes, raw_filename, crs_override=crs_override, default_epsg=site_config.utm_epsg)
    except (ValueError, RuntimeError) as err:
        return jsonify({"error": str(err)}), 400

    style = normalize_vector_style(parsed["geom_type"], raw_style)
    uploader = session.get("username") or ("api-key" if is_valid_api_token() else "admin")
    meta = db_manager.create_vector_layer(
        name=layer_name,
        filename=raw_filename,
        geom_type=parsed["geom_type"],
        feature_count=parsed["feature_count"],
        crs_source=parsed["crs_source"],
        fields=parsed["fields"],
        bbox_wgs84=parsed["bbox_wgs84"],
        style=style,
        geojson_obj=parsed["geojson"],
        visible_default=visible_default,
        uploaded_by=uploader,
    )
    return jsonify({"ok": True, "layer": meta})


@app.route("/api/vectors/<int:layer_id>", methods=["PATCH"])
@api_or_admin_required
def api_vectors_update(layer_id: int):
    existing = db_manager.get_vector_layer_meta(layer_id)
    if not existing:
        return jsonify({"error": "Layer shapefile tidak ditemukan."}), 404
    body = request.get_json(silent=True) or {}
    new_name = body.get("name")
    if new_name is not None:
        new_name = str(new_name).strip()
        if not new_name:
            return jsonify({"error": "Nama layer tidak boleh kosong."}), 400
    new_style = None
    if isinstance(body.get("style"), dict):
        merged = dict(existing.get("style") or {})
        merged.update(body["style"])
        new_style = normalize_vector_style(existing["geom_type"], merged)
    vis_def = body.get("visible_default")
    if vis_def is not None:
        vis_def = bool(vis_def)
    updated = db_manager.update_vector_layer(layer_id, name=new_name, style=new_style, visible_default=vis_def)
    return jsonify({"ok": True, "layer": updated})


@app.route("/api/vectors/<int:layer_id>", methods=["DELETE"])
@api_or_admin_required
def api_vectors_delete(layer_id: int):
    ok = db_manager.delete_vector_layer(layer_id)
    if not ok:
        return jsonify({"error": "Layer shapefile tidak ditemukan."}), 404
    return jsonify({"ok": True, "deleted_id": layer_id})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8105"))
    app.run(host="0.0.0.0", port=port, debug=False)
