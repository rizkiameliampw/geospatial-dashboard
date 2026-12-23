import json
import math
import os
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Dict, List, Optional, Sequence, Tuple

from werkzeug.security import check_password_hash, generate_password_hash

from importer import classify_geotech_daily_shift, format_indo_date, sanitize_lokasi, sanitize_upper
from site_config import site_config

try:
    import psycopg2
    import psycopg2.extras
    import psycopg2.pool
except ImportError:
    psycopg2 = None


class DatabaseManager:
    """
    Dual-capable Database Manager:
    - Primary production/dev container engine: PostgreSQL + PostGIS ('postgres')
    - Local standalone/test fallback engine: SQLite WAL ('sqlite')
    """

    def __init__(self) -> None:
        self.engine = os.environ.get("DB_ENGINE", "postgres").strip().lower()
        self.pg_pool: Any = None
        self.sqlite_path = os.environ.get(
            "SQLITE_PATH",
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "data-local", "sc_survey.db"),
        )

    def configure(self, engine: Optional[str] = None, sqlite_path: Optional[str] = None) -> None:
        if engine:
            self.engine = engine.strip().lower()
        if sqlite_path:
            self.sqlite_path = sqlite_path
        if self.pg_pool is not None:
            try:
                self.pg_pool.closeall()
            except Exception:
                pass
            self.pg_pool = None

    def _ensure_pg_pool(self) -> Any:
        if self.pg_pool is not None:
            return self.pg_pool
        if psycopg2 is None:
            raise RuntimeError("psycopg2 belum terpasang untuk koneksi PostgreSQL/PostGIS.")

        host = os.environ.get("DB_HOST", "sc-dashboard-db")
        port = int(os.environ.get("DB_PORT", "5432"))
        dbname = os.environ.get("DB_NAME", "sc_survey")
        user = os.environ.get("DB_USER", "sc_user")
        password = (os.environ.get("DB_PASS") or "").strip()
        if not password:
            raise RuntimeError(
                "Environment variable DB_PASS wajib diisi - tidak ada password database default. "
                "Lihat .env.example."
            )

        last_err = None
        for _ in range(15):
            try:
                self.pg_pool = psycopg2.pool.ThreadedConnectionPool(
                    minconn=1,
                    maxconn=12,
                    host=host,
                    port=port,
                    dbname=dbname,
                    user=user,
                    password=password,
                )
                return self.pg_pool
            except Exception as err:
                last_err = err
                time.sleep(1.5)
        raise RuntimeError(f"Gagal terhubung ke PostgreSQL ({host}:{port}/{dbname}): {last_err}")

    @contextmanager
    def connection(self):
        if self.engine == "postgres":
            pool = self._ensure_pg_pool()
            conn = pool.getconn()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                pool.putconn(conn)
        else:
            db_dir = os.path.dirname(self.sqlite_path)
            if db_dir:
                os.makedirs(db_dir, exist_ok=True)
            conn = sqlite3.connect(self.sqlite_path, timeout=30.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA busy_timeout = 30000")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _ensure_sqlite_columns(self, conn: sqlite3.Connection, table: str, columns: List[Tuple[str, str]]) -> None:
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        for col_name, col_def in columns:
            if col_name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")

    def init_db(self, admin_password: str) -> None:
        if not admin_password:
            raise RuntimeError(
                "admin_password wajib diisi - tidak ada password admin default di source code."
            )
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor() as cur:
                    cur.execute("CREATE EXTENSION IF NOT EXISTS postgis;")
                    cur.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm;")
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS users (
                            id SERIAL PRIMARY KEY,
                            username TEXT NOT NULL UNIQUE,
                            password_hash TEXT NOT NULL,
                            role TEXT DEFAULT 'admin',
                            created_at TIMESTAMPTZ DEFAULT NOW()
                        );

                        CREATE TABLE IF NOT EXISTS upload_batches (
                            id SERIAL PRIMARY KEY,
                            batch_type TEXT NOT NULL DEFAULT 'survey',
                            filename TEXT NOT NULL,
                            uploaded_by TEXT NOT NULL DEFAULT 'system',
                            uploaded_at TIMESTAMPTZ DEFAULT NOW(),
                            total_rows INTEGER NOT NULL DEFAULT 0,
                            inserted_rows INTEGER NOT NULL DEFAULT 0,
                            updated_rows INTEGER NOT NULL DEFAULT 0,
                            skipped_duplicates INTEGER NOT NULL DEFAULT 0,
                            warning_count INTEGER NOT NULL DEFAULT 0,
                            warnings_json JSONB DEFAULT '[]'::jsonb
                        );

                        CREATE TABLE IF NOT EXISTS location_aliases (
                            alias TEXT PRIMARY KEY,
                            canonical TEXT NOT NULL,
                            updated_by TEXT DEFAULT 'admin',
                            updated_at TIMESTAMPTZ DEFAULT NOW()
                        );

                        CREATE TABLE IF NOT EXISTS app_settings (
                            key TEXT PRIMARY KEY,
                            value_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                            updated_by TEXT DEFAULT 'admin',
                            updated_at TIMESTAMPTZ DEFAULT NOW()
                        );

                        CREATE TABLE IF NOT EXISTS survey_points (
                            id BIGSERIAL PRIMARY KEY,
                            batch_id INTEGER REFERENCES upload_batches(id) ON DELETE CASCADE,
                            feature_id TEXT NOT NULL,
                            x_utm DOUBLE PRECISION NOT NULL,
                            y_utm DOUBLE PRECISION NOT NULL,
                            z_elev DOUBLE PRECISION,
                            lon DOUBLE PRECISION NOT NULL,
                            lat DOUBLE PRECISION NOT NULL,
                            lokasi_raw TEXT,
                            lokasi TEXT NOT NULL,
                            contractor TEXT NOT NULL,
                            survey_date DATE,
                            ni DOUBLE PRECISION,
                            fe DOUBLE PRECISION,
                            mgo DOUBLE PRECISION,
                            sio2 DOUBLE PRECISION,
                            co DOUBLE PRECISION,
                            metrics_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                            assay_updated_at TIMESTAMPTZ,
                            row_hash TEXT UNIQUE NOT NULL,
                            geom GEOMETRY(Point, 4326) NOT NULL
                        );
                        """
                    )
                    # Safe auto-migrations for existing production tables
                    cur.execute(
                        """
                        ALTER TABLE upload_batches ADD COLUMN IF NOT EXISTS batch_type TEXT NOT NULL DEFAULT 'survey';
                        ALTER TABLE upload_batches ADD COLUMN IF NOT EXISTS updated_rows INTEGER NOT NULL DEFAULT 0;

                        ALTER TABLE survey_points ADD COLUMN IF NOT EXISTS lokasi_raw TEXT;
                        ALTER TABLE survey_points ADD COLUMN IF NOT EXISTS ni DOUBLE PRECISION;
                        ALTER TABLE survey_points ADD COLUMN IF NOT EXISTS fe DOUBLE PRECISION;
                        ALTER TABLE survey_points ADD COLUMN IF NOT EXISTS mgo DOUBLE PRECISION;
                        ALTER TABLE survey_points ADD COLUMN IF NOT EXISTS sio2 DOUBLE PRECISION;
                        ALTER TABLE survey_points ADD COLUMN IF NOT EXISTS co DOUBLE PRECISION;
                        ALTER TABLE survey_points ADD COLUMN IF NOT EXISTS metrics_json JSONB NOT NULL DEFAULT '{}'::jsonb;
                        ALTER TABLE survey_points ADD COLUMN IF NOT EXISTS assay_updated_at TIMESTAMPTZ;

                        CREATE INDEX IF NOT EXISTS idx_sp_geom ON survey_points USING GIST (geom);
                        CREATE INDEX IF NOT EXISTS idx_sp_batch ON survey_points (batch_id);
                        CREATE INDEX IF NOT EXISTS idx_sp_date ON survey_points (survey_date);
                        CREATE INDEX IF NOT EXISTS idx_sp_lokasi ON survey_points (lokasi);
                        CREATE INDEX IF NOT EXISTS idx_sp_contractor ON survey_points (contractor);
                        CREATE INDEX IF NOT EXISTS idx_sp_ni ON survey_points (ni);
                        CREATE INDEX IF NOT EXISTS idx_sp_fid_exact ON survey_points (feature_id);
                        CREATE INDEX IF NOT EXISTS idx_sp_fid_trgm ON survey_points USING GIN (feature_id gin_trgm_ops);

                        CREATE TABLE IF NOT EXISTS geotech_stakes (
                            id SERIAL PRIMARY KEY,
                            stake_name TEXT NOT NULL UNIQUE,
                            area TEXT NOT NULL,
                            base_x DOUBLE PRECISION NOT NULL,
                            base_y DOUBLE PRECISION NOT NULL,
                            base_z DOUBLE PRECISION,
                            lon DOUBLE PRECISION NOT NULL,
                            lat DOUBLE PRECISION NOT NULL,
                            safety_radius_cm DOUBLE PRECISION NOT NULL DEFAULT 10.0,
                            updated_at TIMESTAMPTZ DEFAULT NOW()
                        );

                        CREATE TABLE IF NOT EXISTS geotech_readings (
                            id BIGSERIAL PRIMARY KEY,
                            batch_id INTEGER REFERENCES upload_batches(id) ON DELETE CASCADE,
                            stake_id INTEGER NOT NULL REFERENCES geotech_stakes(id) ON DELETE CASCADE,
                            obs_date DATE NOT NULL,
                            x_utm DOUBLE PRECISION NOT NULL,
                            y_utm DOUBLE PRECISION NOT NULL,
                            z_elev DOUBLE PRECISION,
                            UNIQUE (stake_id, obs_date)
                        );

                        CREATE INDEX IF NOT EXISTS idx_geo_readings_stake_date ON geotech_readings (stake_id, obs_date);
                        CREATE INDEX IF NOT EXISTS idx_geo_readings_batch ON geotech_readings (batch_id);

                        CREATE TABLE IF NOT EXISTS vector_layers (
                            id SERIAL PRIMARY KEY,
                            name TEXT NOT NULL,
                            filename TEXT NOT NULL,
                            geom_type TEXT NOT NULL DEFAULT 'polygon',
                            feature_count INTEGER NOT NULL DEFAULT 0,
                            crs_source TEXT DEFAULT 'EPSG:32751',
                            fields_json TEXT NOT NULL DEFAULT '[]',
                            bbox_json TEXT,
                            style_json TEXT NOT NULL DEFAULT '{}',
                            geojson_text TEXT NOT NULL,
                            visible_default BOOLEAN NOT NULL DEFAULT FALSE,
                            uploaded_by TEXT NOT NULL DEFAULT 'admin',
                            created_at TIMESTAMPTZ DEFAULT NOW()
                        );
                        """
                    )
                    cur.execute("SELECT COUNT(*) FROM users;")
                    if cur.fetchone()[0] == 0:
                        cur.execute(
                            "INSERT INTO users (username, password_hash, role) VALUES (%s, %s, %s);",
                            ("admin", generate_password_hash(admin_password), "admin"),
                        )
            else:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS users (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        username TEXT NOT NULL UNIQUE,
                        password_hash TEXT NOT NULL,
                        role TEXT DEFAULT 'admin',
                        created_at TEXT DEFAULT (datetime('now','localtime'))
                    );

                    CREATE TABLE IF NOT EXISTS upload_batches (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        batch_type TEXT NOT NULL DEFAULT 'survey',
                        filename TEXT NOT NULL,
                        uploaded_by TEXT NOT NULL DEFAULT 'system',
                        uploaded_at TEXT DEFAULT (datetime('now','localtime')),
                        total_rows INTEGER NOT NULL DEFAULT 0,
                        inserted_rows INTEGER NOT NULL DEFAULT 0,
                        updated_rows INTEGER NOT NULL DEFAULT 0,
                        skipped_duplicates INTEGER NOT NULL DEFAULT 0,
                        warning_count INTEGER NOT NULL DEFAULT 0,
                        warnings_json TEXT DEFAULT '[]'
                    );

                    CREATE TABLE IF NOT EXISTS location_aliases (
                        alias TEXT PRIMARY KEY,
                        canonical TEXT NOT NULL,
                        updated_by TEXT DEFAULT 'admin',
                        updated_at TEXT DEFAULT (datetime('now','localtime'))
                    );

                    CREATE TABLE IF NOT EXISTS app_settings (
                        key TEXT PRIMARY KEY,
                        value_json TEXT NOT NULL DEFAULT '{}',
                        updated_by TEXT DEFAULT 'admin',
                        updated_at TEXT DEFAULT (datetime('now','localtime'))
                    );

                    CREATE TABLE IF NOT EXISTS survey_points (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        batch_id INTEGER REFERENCES upload_batches(id) ON DELETE CASCADE,
                        feature_id TEXT NOT NULL,
                        x_utm REAL NOT NULL,
                        y_utm REAL NOT NULL,
                        z_elev REAL,
                        lon REAL NOT NULL,
                        lat REAL NOT NULL,
                        lokasi_raw TEXT,
                        lokasi TEXT NOT NULL,
                        contractor TEXT NOT NULL,
                        survey_date TEXT,
                        ni REAL,
                        fe REAL,
                        mgo REAL,
                        sio2 REAL,
                        co REAL,
                        metrics_json TEXT NOT NULL DEFAULT '{}',
                        assay_updated_at TEXT,
                        row_hash TEXT UNIQUE NOT NULL
                    );
                    """
                )
                self._ensure_sqlite_columns(
                    conn,
                    "upload_batches",
                    [
                        ("batch_type", "TEXT NOT NULL DEFAULT 'survey'"),
                        ("updated_rows", "INTEGER NOT NULL DEFAULT 0"),
                    ],
                )
                self._ensure_sqlite_columns(
                    conn,
                    "survey_points",
                    [
                        ("lokasi_raw", "TEXT"),
                        ("ni", "REAL"),
                        ("fe", "REAL"),
                        ("mgo", "REAL"),
                        ("sio2", "REAL"),
                        ("co", "REAL"),
                        ("metrics_json", "TEXT NOT NULL DEFAULT '{}'"),
                        ("assay_updated_at", "TEXT"),
                    ],
                )
                conn.executescript(
                    """
                    CREATE INDEX IF NOT EXISTS idx_sp_batch ON survey_points (batch_id);
                    CREATE INDEX IF NOT EXISTS idx_sp_date ON survey_points (survey_date);
                    CREATE INDEX IF NOT EXISTS idx_sp_lokasi ON survey_points (lokasi);
                    CREATE INDEX IF NOT EXISTS idx_sp_contractor ON survey_points (contractor);
                    CREATE INDEX IF NOT EXISTS idx_sp_fid ON survey_points (feature_id);
                    CREATE INDEX IF NOT EXISTS idx_sp_ni ON survey_points (ni);

                    CREATE TABLE IF NOT EXISTS geotech_stakes (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        stake_name TEXT NOT NULL UNIQUE,
                        area TEXT NOT NULL,
                        base_x REAL NOT NULL,
                        base_y REAL NOT NULL,
                        base_z REAL,
                        lon REAL NOT NULL,
                        lat REAL NOT NULL,
                        safety_radius_cm REAL NOT NULL DEFAULT 10.0,
                        updated_at TEXT DEFAULT (datetime('now','localtime'))
                    );

                    CREATE TABLE IF NOT EXISTS geotech_readings (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        batch_id INTEGER REFERENCES upload_batches(id) ON DELETE CASCADE,
                        stake_id INTEGER NOT NULL REFERENCES geotech_stakes(id) ON DELETE CASCADE,
                        obs_date TEXT NOT NULL,
                        x_utm REAL NOT NULL,
                        y_utm REAL NOT NULL,
                        z_elev REAL,
                        UNIQUE (stake_id, obs_date)
                    );

                    CREATE INDEX IF NOT EXISTS idx_geo_readings_stake_date ON geotech_readings (stake_id, obs_date);
                    CREATE INDEX IF NOT EXISTS idx_geo_readings_batch ON geotech_readings (batch_id);

                    CREATE TABLE IF NOT EXISTS vector_layers (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        name TEXT NOT NULL,
                        filename TEXT NOT NULL,
                        geom_type TEXT NOT NULL DEFAULT 'polygon',
                        feature_count INTEGER NOT NULL DEFAULT 0,
                        crs_source TEXT DEFAULT 'EPSG:32751',
                        fields_json TEXT NOT NULL DEFAULT '[]',
                        bbox_json TEXT,
                        style_json TEXT NOT NULL DEFAULT '{}',
                        geojson_text TEXT NOT NULL,
                        visible_default INTEGER NOT NULL DEFAULT 0,
                        uploaded_by TEXT NOT NULL DEFAULT 'admin',
                        created_at TEXT DEFAULT (datetime('now','localtime'))
                    );
                    """
                )
                if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
                    conn.execute(
                        "INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
                        ("admin", generate_password_hash(admin_password), "admin"),
                    )

        # Clean up any legacy non-canonical Lokasi names already stored in DB
        self.resanitize_existing_locations()
        # Optionally normalize known typo survey year 2002 -> 2026 when enabled
        if site_config.fix_typo_year_2002:
            self.fix_typo_survey_years()

    def fix_typo_survey_years(self) -> int:
        """Update any Sample Check points with typo year 2002 -> 2026 (preserving month & day)."""
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE survey_points
                        SET survey_date = (survey_date + INTERVAL '24 years')::date
                        WHERE EXTRACT(YEAR FROM survey_date) = 2002;
                        """
                    )
                    updated = cur.rowcount or 0
            else:
                cur = conn.execute(
                    """
                    UPDATE survey_points
                    SET survey_date = '2026' || substr(survey_date, 5)
                    WHERE survey_date LIKE '2002-%'
                    """
                )
                updated = cur.rowcount or 0
            conn.commit()
        if updated:
            print(f"[SC-Dashboard Migration] Fixed {updated} Sample Check point(s) with typo year 2002 -> 2026.")
        return updated

    def get_location_aliases(self) -> Dict[str, str]:
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor() as cur:
                    cur.execute("SELECT alias, canonical FROM location_aliases;")
                    return {r[0]: r[1] for r in cur.fetchall()}
            rows = conn.execute("SELECT alias, canonical FROM location_aliases").fetchall()
            return {r[0]: r[1] for r in rows}

    def get_site_settings(self) -> Dict[str, Any]:
        """Return DB-backed UI Admin site overrides dict (or empty dict if none saved)."""
        try:
            with self.connection() as conn:
                if self.engine == "postgres":
                    with conn.cursor() as cur:
                        cur.execute("SELECT value_json FROM app_settings WHERE key = 'site_overrides';")
                        row = cur.fetchone()
                        if not row or not row[0]:
                            return {}
                        return row[0] if isinstance(row[0], dict) else json.loads(row[0])
                row = conn.execute("SELECT value_json FROM app_settings WHERE key = 'site_overrides'").fetchone()
                if not row or not row[0]:
                    return {}
                return json.loads(row[0]) if isinstance(row[0], str) else dict(row[0])
        except Exception:
            return {}

    def save_site_settings(self, overrides: Dict[str, Any], actor: str = "admin") -> Dict[str, Any]:
        payload = json.dumps(overrides or {})
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO app_settings (key, value_json, updated_by, updated_at)
                        VALUES ('site_overrides', %s::jsonb, %s, NOW())
                        ON CONFLICT (key) DO UPDATE SET
                            value_json = EXCLUDED.value_json,
                            updated_by = EXCLUDED.updated_by,
                            updated_at = NOW();
                        """,
                        (payload, actor),
                    )
            else:
                conn.execute(
                    """
                    INSERT INTO app_settings (key, value_json, updated_by, updated_at)
                    VALUES ('site_overrides', ?, ?, datetime('now','localtime'))
                    ON CONFLICT(key) DO UPDATE SET
                        value_json = excluded.value_json,
                        updated_by = excluded.updated_by,
                        updated_at = datetime('now','localtime')
                    """,
                    (payload, actor),
                )
        return dict(overrides or {})

    def reset_site_settings(self) -> bool:
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM app_settings WHERE key = 'site_overrides';")
                    return cur.rowcount > 0
            cur = conn.execute("DELETE FROM app_settings WHERE key = 'site_overrides'")
            return cur.rowcount > 0

    def resanitize_existing_locations(self) -> int:
        aliases = self.get_location_aliases()
        updated_total = 0
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor() as cur:
                    cur.execute("SELECT DISTINCT lokasi FROM survey_points;")
                    distinct_loks = [r[0] for r in cur.fetchall()]
                    for old_lok in distinct_loks:
                        new_lok = sanitize_lokasi(old_lok, custom_aliases=aliases)
                        if new_lok != old_lok:
                            cur.execute(
                                """
                                UPDATE survey_points
                                SET lokasi_raw = COALESCE(lokasi_raw, lokasi),
                                    lokasi = %s
                                WHERE lokasi = %s;
                                """,
                                (new_lok, old_lok),
                            )
                            updated_total += cur.rowcount
            else:
                distinct_loks = [r[0] for r in conn.execute("SELECT DISTINCT lokasi FROM survey_points").fetchall()]
                for old_lok in distinct_loks:
                    new_lok = sanitize_lokasi(old_lok, custom_aliases=aliases)
                    if new_lok != old_lok:
                        cur = conn.execute(
                            """
                            UPDATE survey_points
                            SET lokasi_raw = COALESCE(lokasi_raw, lokasi),
                                lokasi = ?
                            WHERE lokasi = ?
                            """,
                            (new_lok, old_lok),
                        )
                        updated_total += cur.rowcount
        return updated_total

    def get_total_points(self) -> int:
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor() as cur:
                    cur.execute("SELECT COUNT(*) FROM survey_points;")
                    return int(cur.fetchone()[0])
            return int(conn.execute("SELECT COUNT(*) FROM survey_points").fetchone()[0])

    def authenticate_local_user(self, username: str, password: str) -> Optional[Dict[str, Any]]:
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute("SELECT * FROM users WHERE username = %s;", (username,))
                    row = cur.fetchone()
            else:
                r = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
                row = dict(r) if r else None

            if row and check_password_hash(row["password_hash"], password):
                return {"id": row["id"], "username": row["username"], "role": row["role"]}
        return None

    @staticmethod
    def _extract_record_metrics(rec: Dict[str, Any]) -> Dict[str, float]:
        out: Dict[str, float] = {}
        raw_m = rec.get("metrics")
        if isinstance(raw_m, dict):
            for k, v in raw_m.items():
                if v is not None:
                    try:
                        out[str(k).strip().lower()] = round(float(v), 3)
                    except (TypeError, ValueError):
                        pass
        for legacy_k in ("ni", "fe", "mgo", "sio2", "co"):
            if rec.get(legacy_k) is not None and legacy_k not in out:
                try:
                    out[legacy_k] = round(float(rec[legacy_k]), 3)
                except (TypeError, ValueError):
                    pass
        return out

    @staticmethod
    def _parse_metrics_json(raw: Any) -> Dict[str, float]:
        if not raw:
            return {}
        if isinstance(raw, dict):
            data = raw
        elif isinstance(raw, str):
            try:
                data = json.loads(raw)
            except Exception:
                return {}
        else:
            return {}
        if not isinstance(data, dict):
            return {}
        out: Dict[str, float] = {}
        for k, v in data.items():
            if v is not None:
                try:
                    out[str(k).strip().lower()] = round(float(v), 3)
                except (TypeError, ValueError):
                    pass
        return out

    def insert_parsed_batch(
        self,
        parsed: Dict[str, Any],
        filename: str,
        uploaded_by: str,
    ) -> Dict[str, Any]:
        """
        Mode 1 Upload (Survey Coordinates + optional commodity assay/quality columns).
        Uses non-destructive COALESCE / JSONB merge upsert so empty cells NEVER wipe existing lab assays.
        """
        records: List[Dict[str, Any]] = parsed["records"]
        warnings: List[str] = parsed["warnings"]
        in_file_dups: int = parsed["in_file_duplicates"]
        total_rows: int = parsed["total_valid_in_file"]

        inserted = 0
        updated_existing = 0

        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO upload_batches (batch_type, filename, uploaded_by, total_rows, warning_count, warnings_json)
                        VALUES ('survey', %s, %s, %s, %s, %s::jsonb)
                        RETURNING id;
                        """,
                        (filename, uploaded_by, total_rows, len(warnings), json.dumps(warnings[:50])),
                    )
                    batch_id = int(cur.fetchone()[0])

                    chunk_size = 2500
                    for i in range(0, len(records), chunk_size):
                        chunk = records[i : i + chunk_size]
                        values = []
                        for r in chunk:
                            m_dict = self._extract_record_metrics(r)
                            values.append(
                                (
                                    batch_id,
                                    r["feature_id"],
                                    r["x_utm"],
                                    r["y_utm"],
                                    r["z_elev"],
                                    r["lon"],
                                    r["lat"],
                                    r.get("lokasi_raw") or r["lokasi"],
                                    r["lokasi"],
                                    r["contractor"],
                                    r["survey_date"],
                                    m_dict.get("ni"),
                                    m_dict.get("fe"),
                                    m_dict.get("mgo"),
                                    m_dict.get("sio2"),
                                    m_dict.get("co"),
                                    json.dumps(m_dict),
                                    r["row_hash"],
                                    r["lon"],
                                    r["lat"],
                                )
                            )
                        ret = psycopg2.extras.execute_values(
                            cur,
                            """
                            INSERT INTO survey_points (
                                batch_id, feature_id, x_utm, y_utm, z_elev, lon, lat,
                                lokasi_raw, lokasi, contractor, survey_date,
                                ni, fe, mgo, sio2, co, metrics_json, row_hash, geom
                            )
                            VALUES %s
                            ON CONFLICT (row_hash) DO UPDATE SET
                                ni = COALESCE(EXCLUDED.ni, survey_points.ni),
                                fe = COALESCE(EXCLUDED.fe, survey_points.fe),
                                mgo = COALESCE(EXCLUDED.mgo, survey_points.mgo),
                                sio2 = COALESCE(EXCLUDED.sio2, survey_points.sio2),
                                co = COALESCE(EXCLUDED.co, survey_points.co),
                                metrics_json = COALESCE(survey_points.metrics_json, '{}'::jsonb) || EXCLUDED.metrics_json,
                                assay_updated_at = CASE
                                    WHEN EXCLUDED.metrics_json <> '{}'::jsonb
                                      OR EXCLUDED.ni IS NOT NULL OR EXCLUDED.fe IS NOT NULL
                                      OR EXCLUDED.mgo IS NOT NULL OR EXCLUDED.sio2 IS NOT NULL
                                      OR EXCLUDED.co IS NOT NULL
                                    THEN NOW()
                                    ELSE survey_points.assay_updated_at
                                END
                            WHERE (
                                (EXCLUDED.metrics_json <> '{}'::jsonb AND (COALESCE(survey_points.metrics_json, '{}'::jsonb) || EXCLUDED.metrics_json) IS DISTINCT FROM COALESCE(survey_points.metrics_json, '{}'::jsonb)) OR
                                (EXCLUDED.ni IS NOT NULL AND survey_points.ni IS DISTINCT FROM EXCLUDED.ni) OR
                                (EXCLUDED.fe IS NOT NULL AND survey_points.fe IS DISTINCT FROM EXCLUDED.fe) OR
                                (EXCLUDED.mgo IS NOT NULL AND survey_points.mgo IS DISTINCT FROM EXCLUDED.mgo) OR
                                (EXCLUDED.sio2 IS NOT NULL AND survey_points.sio2 IS DISTINCT FROM EXCLUDED.sio2) OR
                                (EXCLUDED.co IS NOT NULL AND survey_points.co IS DISTINCT FROM EXCLUDED.co)
                            )
                            RETURNING (xmax = 0) AS is_insert;
                            """,
                            values,
                            template=(
                                "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, "
                                "ST_SetSRID(ST_MakePoint(%s, %s), 4326))"
                            ),
                            page_size=2500,
                            fetch=True,
                        )
                        for row_ret in ret:
                            if row_ret[0]:
                                inserted += 1
                            else:
                                updated_existing += 1

                    skipped_total = in_file_dups + max(0, len(records) - inserted - updated_existing)
                    cur.execute(
                        """
                        UPDATE upload_batches
                        SET inserted_rows = %s, updated_rows = %s, skipped_duplicates = %s
                        WHERE id = %s;
                        """,
                        (inserted, updated_existing, skipped_total, batch_id),
                    )
            else:
                cur = conn.execute(
                    """
                    INSERT INTO upload_batches (batch_type, filename, uploaded_by, total_rows, warning_count, warnings_json)
                    VALUES ('survey', ?, ?, ?, ?, ?)
                    """,
                    (filename, uploaded_by, total_rows, len(warnings), json.dumps(warnings[:50])),
                )
                batch_id = int(cur.lastrowid)

                hashes = [r["row_hash"] for r in records]
                existing_map: Dict[str, Dict[str, float]] = {}
                for i in range(0, len(hashes), 900):
                    sub = hashes[i : i + 900]
                    ph = ",".join(["?"] * len(sub))
                    for row in conn.execute(
                        f"SELECT row_hash, metrics_json FROM survey_points WHERE row_hash IN ({ph})", sub
                    ):
                        existing_map[row[0]] = self._parse_metrics_json(row[1])

                to_insert = []
                to_update = []
                for r in records:
                    m_dict = self._extract_record_metrics(r)
                    if r["row_hash"] not in existing_map:
                        to_insert.append(
                            (
                                batch_id,
                                r["feature_id"],
                                r["x_utm"],
                                r["y_utm"],
                                r["z_elev"],
                                r["lon"],
                                r["lat"],
                                r.get("lokasi_raw") or r["lokasi"],
                                r["lokasi"],
                                r["contractor"],
                                r["survey_date"],
                                m_dict.get("ni"),
                                m_dict.get("fe"),
                                m_dict.get("mgo"),
                                m_dict.get("sio2"),
                                m_dict.get("co"),
                                json.dumps(m_dict),
                                r["row_hash"],
                            )
                        )
                    elif m_dict:
                        merged = dict(existing_map[r["row_hash"]])
                        merged.update(m_dict)
                        existing_map[r["row_hash"]] = merged
                        to_update.append(
                            (
                                m_dict.get("ni"),
                                m_dict.get("fe"),
                                m_dict.get("mgo"),
                                m_dict.get("sio2"),
                                m_dict.get("co"),
                                json.dumps(merged),
                                r["row_hash"],
                            )
                        )

                if to_insert:
                    before_ins = conn.total_changes
                    conn.executemany(
                        """
                        INSERT OR IGNORE INTO survey_points (
                            batch_id, feature_id, x_utm, y_utm, z_elev, lon, lat,
                            lokasi_raw, lokasi, contractor, survey_date,
                            ni, fe, mgo, sio2, co, metrics_json, row_hash
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        to_insert,
                    )
                    inserted = conn.total_changes - before_ins

                if to_update:
                    before_upd = conn.total_changes
                    conn.executemany(
                        """
                        UPDATE survey_points
                        SET ni = COALESCE(?, ni),
                            fe = COALESCE(?, fe),
                            mgo = COALESCE(?, mgo),
                            sio2 = COALESCE(?, sio2),
                            co = COALESCE(?, co),
                            metrics_json = ?,
                            assay_updated_at = datetime('now','localtime')
                        WHERE row_hash = ?
                        """,
                        to_update,
                    )
                    updated_existing = conn.total_changes - before_upd

                skipped_total = in_file_dups + max(0, len(records) - inserted - updated_existing)
                conn.execute(
                    """
                    UPDATE upload_batches
                    SET inserted_rows = ?, updated_rows = ?, skipped_duplicates = ?
                    WHERE id = ?
                    """,
                    (inserted, updated_existing, skipped_total, batch_id),
                )

        return {
            "batch_id": batch_id,
            "batch_type": "survey",
            "filename": filename,
            "uploaded_by": uploaded_by,
            "total_rows": total_rows,
            "inserted_rows": inserted,
            "updated_rows": updated_existing,
            "skipped_duplicates": skipped_total,
            "warning_count": len(warnings),
            "warnings": warnings[:30],
        }

    def update_assay_batch(
        self,
        parsed: Dict[str, Any],
        filename: str,
        uploaded_by: str,
    ) -> Dict[str, Any]:
        """
        Mode 2 Upload (Lab Assay / Quality update by Feature ID).
        Never overwrites existing non-null assay values with NULL; reports unmatched IDs.
        """
        records: List[Dict[str, Any]] = parsed["records"]
        warnings: List[str] = parsed["warnings"]
        total_rows: int = parsed["total_rows"]
        skipped_empty: int = parsed["skipped_empty"]

        fids = [r["feature_id"] for r in records]
        matched_fids = set()
        updated_points = 0

        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor() as cur:
                    for i in range(0, len(fids), 2000):
                        chunk_fids = fids[i : i + 2000]
                        cur.execute(
                            "SELECT DISTINCT feature_id FROM survey_points WHERE feature_id = ANY(%s);",
                            (chunk_fids,),
                        )
                        for row in cur.fetchall():
                            matched_fids.add(row[0])

                    matched_recs = [r for r in records if r["feature_id"] in matched_fids]
                    for i in range(0, len(matched_recs), 2000):
                        chunk = matched_recs[i : i + 2000]
                        vals = []
                        for r in chunk:
                            m_dict = self._extract_record_metrics(r)
                            vals.append(
                                (
                                    r["feature_id"],
                                    m_dict.get("ni"),
                                    m_dict.get("fe"),
                                    m_dict.get("mgo"),
                                    m_dict.get("sio2"),
                                    m_dict.get("co"),
                                    json.dumps(m_dict),
                                )
                            )
                        psycopg2.extras.execute_values(
                            cur,
                            """
                            UPDATE survey_points AS sp
                            SET ni = COALESCE(v.ni, sp.ni),
                                fe = COALESCE(v.fe, sp.fe),
                                mgo = COALESCE(v.mgo, sp.mgo),
                                sio2 = COALESCE(v.sio2, sp.sio2),
                                co = COALESCE(v.co, sp.co),
                                metrics_json = COALESCE(sp.metrics_json, '{}'::jsonb) || v.metrics_json::jsonb,
                                assay_updated_at = NOW()
                            FROM (VALUES %s) AS v(feature_id, ni, fe, mgo, sio2, co, metrics_json)
                            WHERE sp.feature_id = v.feature_id;
                            """,
                            vals,
                            template="(%s, %s::double precision, %s::double precision, %s::double precision, %s::double precision, %s::double precision, %s)",
                            page_size=2000,
                        )
                        updated_points += cur.rowcount

                    cur.execute(
                        """
                        INSERT INTO upload_batches (
                            batch_type, filename, uploaded_by, total_rows,
                            inserted_rows, updated_rows, skipped_duplicates, warning_count, warnings_json
                        )
                        VALUES ('assay', %s, %s, %s, 0, %s, %s, %s, %s::jsonb)
                        RETURNING id;
                        """,
                        (
                            filename,
                            uploaded_by,
                            total_rows,
                            updated_points,
                            skipped_empty,
                            len(warnings),
                            json.dumps(warnings[:50]),
                        ),
                    )
                    batch_id = int(cur.fetchone()[0])
            else:
                existing_by_fid: Dict[str, List[Tuple[int, Dict[str, float]]]] = {}
                for i in range(0, len(fids), 900):
                    chunk_fids = fids[i : i + 900]
                    ph = ",".join(["?"] * len(chunk_fids))
                    for row in conn.execute(
                        f"SELECT id, feature_id, metrics_json FROM survey_points WHERE feature_id IN ({ph})",
                        chunk_fids,
                    ):
                        matched_fids.add(row[1])
                        existing_by_fid.setdefault(row[1], []).append((int(row[0]), self._parse_metrics_json(row[2])))

                matched_recs = [r for r in records if r["feature_id"] in matched_fids]
                if matched_recs:
                    update_rows = []
                    for r in matched_recs:
                        m_dict = self._extract_record_metrics(r)
                        for pid, prev_m in existing_by_fid.get(r["feature_id"], []):
                            merged = dict(prev_m)
                            merged.update(m_dict)
                            update_rows.append(
                                (
                                    m_dict.get("ni"),
                                    m_dict.get("fe"),
                                    m_dict.get("mgo"),
                                    m_dict.get("sio2"),
                                    m_dict.get("co"),
                                    json.dumps(merged),
                                    pid,
                                )
                            )
                    if update_rows:
                        before_changes = conn.total_changes
                        conn.executemany(
                            """
                            UPDATE survey_points
                            SET ni = COALESCE(?, ni),
                                fe = COALESCE(?, fe),
                                mgo = COALESCE(?, mgo),
                                sio2 = COALESCE(?, sio2),
                                co = COALESCE(?, co),
                                metrics_json = ?,
                                assay_updated_at = datetime('now','localtime')
                            WHERE id = ?
                            """,
                            update_rows,
                        )
                        updated_points = conn.total_changes - before_changes

                cur = conn.execute(
                    """
                    INSERT INTO upload_batches (
                        batch_type, filename, uploaded_by, total_rows,
                        inserted_rows, updated_rows, skipped_duplicates, warning_count, warnings_json
                    )
                    VALUES ('assay', ?, ?, ?, 0, ?, ?, ?, ?)
                    """,
                    (
                        filename,
                        uploaded_by,
                        total_rows,
                        updated_points,
                        skipped_empty,
                        len(warnings),
                        json.dumps(warnings[:50]),
                    ),
                )
                batch_id = int(cur.lastrowid)

        unmatched = [fid for fid in fids if fid not in matched_fids]
        return {
            "batch_id": batch_id,
            "batch_type": "assay",
            "filename": filename,
            "uploaded_by": uploaded_by,
            "total_rows": total_rows,
            "matched_ids": len(matched_fids),
            "updated_points": updated_points,
            "skipped_empty_rows": skipped_empty,
            "unmatched_ids_count": len(unmatched),
            "unmatched_ids_sample": unmatched[:25],
            "warning_count": len(warnings),
            "warnings": warnings[:30],
        }

    def list_locations_admin(self) -> Dict[str, Any]:
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor() as cur:
                    cur.execute("SELECT lokasi, COUNT(*) FROM survey_points GROUP BY lokasi ORDER BY lokasi ASC;")
                    locations = [{"value": r[0], "count": int(r[1])} for r in cur.fetchall()]
                    cur.execute(
                        """
                        SELECT alias, canonical, updated_by,
                               TO_CHAR(updated_at AT TIME ZONE 'Asia/Makassar', 'YYYY-MM-DD HH24:MI')
                        FROM location_aliases
                        ORDER BY canonical ASC, alias ASC;
                        """
                    )
                    aliases = [
                        {"alias": r[0], "canonical": r[1], "updated_by": r[2], "updated_at": r[3]}
                        for r in cur.fetchall()
                    ]
            else:
                locations = [
                    {"value": r[0], "count": int(r[1])}
                    for r in conn.execute(
                        "SELECT lokasi, COUNT(*) FROM survey_points GROUP BY lokasi ORDER BY lokasi ASC"
                    ).fetchall()
                ]
                aliases = [
                    {"alias": r[0], "canonical": r[1], "updated_by": r[2], "updated_at": r[3]}
                    for r in conn.execute(
                        "SELECT alias, canonical, updated_by, updated_at FROM location_aliases ORDER BY canonical ASC, alias ASC"
                    ).fetchall()
                ]
        return {"locations": locations, "aliases": aliases}

    def merge_locations(
        self,
        sources: Sequence[str],
        target: str,
        save_alias: bool = True,
        actor: str = "admin",
    ) -> Dict[str, Any]:
        clean_target = sanitize_upper(target, default="")
        if not clean_target:
            raise ValueError("Nama lokasi tujuan tidak boleh kosong.")
        clean_sources = sorted({sanitize_upper(s) for s in sources if sanitize_upper(s) and sanitize_upper(s) != clean_target})
        if not clean_sources:
            raise ValueError("Pilih minimal satu lokasi asal yang berbeda dari lokasi tujuan.")

        updated_points = 0
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE survey_points
                        SET lokasi_raw = COALESCE(lokasi_raw, lokasi),
                            lokasi = %s
                        WHERE lokasi = ANY(%s);
                        """,
                        (clean_target, clean_sources),
                    )
                    updated_points = cur.rowcount
                    if save_alias:
                        for src in clean_sources:
                            cur.execute(
                                """
                                INSERT INTO location_aliases (alias, canonical, updated_by, updated_at)
                                VALUES (%s, %s, %s, NOW())
                                ON CONFLICT (alias) DO UPDATE SET
                                    canonical = EXCLUDED.canonical,
                                    updated_by = EXCLUDED.updated_by,
                                    updated_at = NOW();
                                """,
                                (src, clean_target, actor),
                            )
            else:
                ph = ",".join(["?"] * len(clean_sources))
                cur = conn.execute(
                    f"""
                    UPDATE survey_points
                    SET lokasi_raw = COALESCE(lokasi_raw, lokasi),
                        lokasi = ?
                    WHERE lokasi IN ({ph})
                    """,
                    [clean_target, *clean_sources],
                )
                updated_points = cur.rowcount
                if save_alias:
                    for src in clean_sources:
                        conn.execute(
                            """
                            INSERT INTO location_aliases (alias, canonical, updated_by, updated_at)
                            VALUES (?, ?, ?, datetime('now','localtime'))
                            ON CONFLICT(alias) DO UPDATE SET
                                canonical = excluded.canonical,
                                updated_by = excluded.updated_by,
                                updated_at = datetime('now','localtime')
                            """,
                            (src, clean_target, actor),
                        )

        return {
            "sources": clean_sources,
            "target": clean_target,
            "updated_points": updated_points,
            "saved_alias": save_alias,
        }

    def delete_location_alias(self, alias: str) -> bool:
        clean_alias = sanitize_upper(alias, default="")
        if not clean_alias:
            return False
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM location_aliases WHERE alias = %s;", (clean_alias,))
                    return cur.rowcount > 0
            cur = conn.execute("DELETE FROM location_aliases WHERE alias = ?", (clean_alias,))
            return cur.rowcount > 0

    def update_point_lokasi(self, point_id: int, new_lokasi: str) -> Optional[Dict[str, Any]]:
        clean_lok = sanitize_upper(new_lokasi, default="")
        if not clean_lok:
            raise ValueError("Nama lokasi baru tidak boleh kosong.")
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(
                        """
                        UPDATE survey_points
                        SET lokasi_raw = COALESCE(lokasi_raw, lokasi),
                            lokasi = %s
                        WHERE id = %s
                        RETURNING id, feature_id, lokasi;
                        """,
                        (clean_lok, point_id),
                    )
                    row = cur.fetchone()
                    return dict(row) if row else None
            row = conn.execute("SELECT id, feature_id FROM survey_points WHERE id = ?", (point_id,)).fetchone()
            if not row:
                return None
            conn.execute(
                """
                UPDATE survey_points
                SET lokasi_raw = COALESCE(lokasi_raw, lokasi),
                    lokasi = ?
                WHERE id = ?
                """,
                (clean_lok, point_id),
            )
            return {"id": int(row["id"]), "feature_id": row["feature_id"], "lokasi": clean_lok}

    def list_batches(self, limit: int = 30) -> List[Dict[str, Any]]:
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(
                        """
                        SELECT b.id, b.batch_type, b.filename, b.uploaded_by,
                               TO_CHAR(b.uploaded_at AT TIME ZONE 'Asia/Makassar', 'YYYY-MM-DD HH24:MI') AS uploaded_at,
                               b.total_rows, b.inserted_rows, b.updated_rows, b.skipped_duplicates,
                               b.warning_count, b.warnings_json,
                               COUNT(p.id) AS active_points
                        FROM upload_batches b
                        LEFT JOIN survey_points p ON p.batch_id = b.id
                        GROUP BY b.id
                        ORDER BY b.id DESC
                        LIMIT %s;
                        """,
                        (limit,),
                    )
                    rows = [dict(r) for r in cur.fetchall()]
            else:
                cur = conn.execute(
                    """
                    SELECT b.id, b.batch_type, b.filename, b.uploaded_by, b.uploaded_at,
                           b.total_rows, b.inserted_rows, b.updated_rows, b.skipped_duplicates,
                           b.warning_count, b.warnings_json,
                           COUNT(p.id) AS active_points
                    FROM upload_batches b
                    LEFT JOIN survey_points p ON p.batch_id = b.id
                    GROUP BY b.id
                    ORDER BY b.id DESC
                    LIMIT ?
                    """,
                    (limit,),
                )
                rows = [dict(r) for r in cur.fetchall()]

        for r in rows:
            if isinstance(r.get("warnings_json"), str):
                try:
                    r["warnings"] = json.loads(r["warnings_json"])
                except Exception:
                    r["warnings"] = []
            else:
                r["warnings"] = r.get("warnings_json") or []
            r.pop("warnings_json", None)
            r["active_points"] = int(r.get("active_points") or 0)
            r["updated_rows"] = int(r.get("updated_rows") or 0)
        return rows

    def delete_batch(self, batch_id: int) -> Optional[Dict[str, Any]]:
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute("SELECT id, filename, batch_type FROM upload_batches WHERE id = %s;", (batch_id,))
                    batch = cur.fetchone()
                    if not batch:
                        return None
                    cur.execute("SELECT COUNT(*) AS cnt FROM survey_points WHERE batch_id = %s;", (batch_id,))
                    deleted_pts = int(cur.fetchone()["cnt"])
                    cur.execute("DELETE FROM upload_batches WHERE id = %s;", (batch_id,))
                    return {"batch_id": batch_id, "filename": batch["filename"], "deleted_points": deleted_pts}
            else:
                batch = conn.execute(
                    "SELECT id, filename, batch_type FROM upload_batches WHERE id = ?", (batch_id,)
                ).fetchone()
                if not batch:
                    return None
                deleted_pts = int(
                    conn.execute("SELECT COUNT(*) FROM survey_points WHERE batch_id = ?", (batch_id,)).fetchone()[0]
                )
                conn.execute("DELETE FROM upload_batches WHERE id = ?", (batch_id,))
                return {"batch_id": batch_id, "filename": batch["filename"], "deleted_points": deleted_pts}

    def get_filter_metadata(self) -> Dict[str, Any]:
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor() as cur:
                    cur.execute("SELECT lokasi, COUNT(*) FROM survey_points GROUP BY lokasi ORDER BY lokasi ASC;")
                    lokasi = [{"value": r[0], "count": int(r[1])} for r in cur.fetchall()]

                    cur.execute("SELECT contractor, COUNT(*) FROM survey_points GROUP BY contractor ORDER BY contractor ASC;")
                    contractors = [{"value": r[0], "count": int(r[1])} for r in cur.fetchall()]

                    cur.execute(
                        """
                        SELECT COUNT(*), MIN(survey_date)::text, MAX(survey_date)::text,
                               MIN(z_elev), MAX(z_elev),
                               COUNT(CASE WHEN ni IS NOT NULL OR fe IS NOT NULL OR mgo IS NOT NULL OR sio2 IS NOT NULL OR co IS NOT NULL
                                           OR (metrics_json IS NOT NULL AND metrics_json <> '{}'::jsonb) THEN 1 END),
                               MIN(ni), MAX(ni)
                        FROM survey_points;
                        """
                    )
                    total, min_dt, max_dt, min_z, max_z, assay_cnt, min_ni, max_ni = cur.fetchone()

                    cur.execute(
                        """
                        SELECT TO_CHAR(survey_date, 'YYYY-MM') AS ym, COUNT(*)
                        FROM survey_points
                        WHERE survey_date IS NOT NULL
                        GROUP BY ym
                        ORDER BY ym DESC;
                        """
                    )
                    months = [{"ym": r[0], "count": int(r[1])} for r in cur.fetchall()]
            else:
                lokasi = [
                    {"value": r[0], "count": int(r[1])}
                    for r in conn.execute(
                        "SELECT lokasi, COUNT(*) FROM survey_points GROUP BY lokasi ORDER BY lokasi ASC"
                    ).fetchall()
                ]
                contractors = [
                    {"value": r[0], "count": int(r[1])}
                    for r in conn.execute(
                        "SELECT contractor, COUNT(*) FROM survey_points GROUP BY contractor ORDER BY contractor ASC"
                    ).fetchall()
                ]
                total, min_dt, max_dt, min_z, max_z, assay_cnt, min_ni, max_ni = conn.execute(
                    """
                    SELECT COUNT(*), MIN(survey_date), MAX(survey_date),
                           MIN(z_elev), MAX(z_elev),
                           SUM(CASE WHEN ni IS NOT NULL OR fe IS NOT NULL OR mgo IS NOT NULL OR sio2 IS NOT NULL OR co IS NOT NULL
                                     OR (metrics_json IS NOT NULL AND metrics_json != '{}' AND metrics_json != '') THEN 1 ELSE 0 END),
                           MIN(ni), MAX(ni)
                    FROM survey_points
                    """
                ).fetchone()
                months = [
                    {"ym": r[0], "count": int(r[1])}
                    for r in conn.execute(
                        """
                        SELECT substr(survey_date, 1, 7) AS ym, COUNT(*)
                        FROM survey_points
                        WHERE survey_date IS NOT NULL AND survey_date != ''
                        GROUP BY ym
                        ORDER BY ym DESC
                        """
                    ).fetchall()
                ]

        batches = self.list_batches(limit=1)
        return {
            "total_points": int(total or 0),
            "assay_points": int(assay_cnt or 0),
            "lokasi": lokasi,
            "contractors": contractors,
            "min_date": min_dt,
            "max_date": max_dt,
            "min_date_indo": format_indo_date(min_dt),
            "max_date_indo": format_indo_date(max_dt),
            "min_z": round(float(min_z), 3) if min_z is not None else None,
            "max_z": round(float(max_z), 3) if max_z is not None else None,
            "min_ni": round(float(min_ni), 3) if min_ni is not None else None,
            "max_ni": round(float(max_ni), 3) if max_ni is not None else None,
            "months": months,
            "last_batch": batches[0] if batches else None,
        }

    def _build_where_clause(
        self,
        id_query: str = "",
        lokasi_list: Optional[Sequence[str]] = None,
        contractor_list: Optional[Sequence[str]] = None,
        date_from: str = "",
        date_to: str = "",
        month: str = "",
        assay_status: str = "",
        ni_min: Optional[float] = None,
        ni_max: Optional[float] = None,
    ) -> Tuple[str, List[Any]]:
        ph = "%s" if self.engine == "postgres" else "?"
        clauses: List[str] = []
        params: List[Any] = []

        if id_query:
            tokens = [t.strip().upper() for t in id_query.replace(",", " ").split() if t.strip()]
            if len(tokens) == 1:
                op = "ILIKE" if self.engine == "postgres" else "LIKE"
                clauses.append(f"feature_id {op} {ph}")
                params.append(f"%{tokens[0]}%")
            elif len(tokens) > 1:
                sub = []
                op = "ILIKE" if self.engine == "postgres" else "LIKE"
                for tok in tokens[:25]:
                    sub.append(f"feature_id {op} {ph}")
                    params.append(f"%{tok}%")
                clauses.append("(" + " OR ".join(sub) + ")")

        if lokasi_list:
            clean_lok = [v.strip().upper() for v in lokasi_list if v and v.strip()]
            if clean_lok:
                placeholders = ", ".join([ph] * len(clean_lok))
                clauses.append(f"lokasi IN ({placeholders})")
                params.extend(clean_lok)

        if contractor_list:
            clean_con = [v.strip().upper() for v in contractor_list if v and v.strip()]
            if clean_con:
                placeholders = ", ".join([ph] * len(clean_con))
                clauses.append(f"contractor IN ({placeholders})")
                params.extend(clean_con)

        if month and len(month) == 7:
            if self.engine == "postgres":
                clauses.append(f"TO_CHAR(survey_date, 'YYYY-MM') = {ph}")
            else:
                clauses.append(f"substr(survey_date, 1, 7) = {ph}")
            params.append(month)
        else:
            if date_from:
                clauses.append(f"survey_date >= {ph}")
                params.append(date_from)
            if date_to:
                clauses.append(f"survey_date <= {ph}")
                params.append(date_to)

        if assay_status == "filled":
            if self.engine == "postgres":
                clauses.append(
                    "(ni IS NOT NULL OR fe IS NOT NULL OR mgo IS NOT NULL OR sio2 IS NOT NULL OR co IS NOT NULL "
                    "OR (metrics_json IS NOT NULL AND metrics_json <> '{}'::jsonb))"
                )
            else:
                clauses.append(
                    "(ni IS NOT NULL OR fe IS NOT NULL OR mgo IS NOT NULL OR sio2 IS NOT NULL OR co IS NOT NULL "
                    "OR (metrics_json IS NOT NULL AND metrics_json != '{}' AND metrics_json != ''))"
                )
        elif assay_status == "empty":
            if self.engine == "postgres":
                clauses.append(
                    "(ni IS NULL AND fe IS NULL AND mgo IS NULL AND sio2 IS NULL AND co IS NULL "
                    "AND (metrics_json IS NULL OR metrics_json = '{}'::jsonb))"
                )
            else:
                clauses.append(
                    "(ni IS NULL AND fe IS NULL AND mgo IS NULL AND sio2 IS NULL AND co IS NULL "
                    "AND (metrics_json IS NULL OR metrics_json = '{}' OR metrics_json = ''))"
                )

        if ni_min is not None:
            clauses.append(f"ni >= {ph}")
            params.append(float(ni_min))
        if ni_max is not None:
            clauses.append(f"ni <= {ph}")
            params.append(float(ni_max))

        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        return where_sql, params

    def query_points_compact(
        self,
        id_query: str = "",
        lokasi_list: Optional[Sequence[str]] = None,
        contractor_list: Optional[Sequence[str]] = None,
        date_from: str = "",
        date_to: str = "",
        month: str = "",
        assay_status: str = "",
        ni_min: Optional[float] = None,
        ni_max: Optional[float] = None,
        metric_key: Optional[str] = None,
        metric_min: Optional[float] = None,
        metric_max: Optional[float] = None,
    ) -> Dict[str, Any]:
        # Support both legacy ni_min/ni_max and generic metric_key/metric_min/metric_max
        eff_metric_key = (metric_key or site_config.primary_metric or "ni").strip().lower()
        sql_ni_min = ni_min
        sql_ni_max = ni_max
        post_metric_key = None
        post_metric_min = None
        post_metric_max = None

        if metric_min is not None or metric_max is not None:
            if eff_metric_key == "ni":
                sql_ni_min = metric_min if sql_ni_min is None else sql_ni_min
                sql_ni_max = metric_max if sql_ni_max is None else sql_ni_max
            else:
                post_metric_key = eff_metric_key
                post_metric_min = metric_min
                post_metric_max = metric_max

        where_sql, params = self._build_where_clause(
            id_query=id_query,
            lokasi_list=lokasi_list,
            contractor_list=contractor_list,
            date_from=date_from,
            date_to=date_to,
            month=month,
            assay_status=assay_status,
            ni_min=sql_ni_min,
            ni_max=sql_ni_max,
        )
        date_expr = "survey_date::text" if self.engine == "postgres" else "survey_date"
        sql = f"""
            SELECT id, lon, lat, x_utm, y_utm, z_elev, feature_id, lokasi, contractor, {date_expr},
                   ni, fe, mgo, sio2, co, metrics_json
            FROM survey_points
            {where_sql}
            ORDER BY survey_date ASC, id ASC
        """

        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    raw_rows = cur.fetchall()
            else:
                raw_rows = conn.execute(sql, params).fetchall()

        lokasi_dict: List[str] = []
        lokasi_idx_map: Dict[str, int] = {}
        contractor_dict: List[str] = []
        contractor_idx_map: Dict[str, int] = {}

        compact_rows: List[List[Any]] = []
        min_lon, min_lat = 999.0, 999.0
        max_lon, max_lat = -999.0, -999.0
        z_sum = 0.0
        z_count = 0
        z_min: Optional[float] = None
        z_max: Optional[float] = None

        assay_count = 0
        ni_sum = 0.0
        ni_cnt = 0
        active_metric_keys = site_config.metric_keys
        primary_key = site_config.primary_metric
        elem_bounds: Dict[str, List[Optional[float]]] = {
            "ni": [None, None],
            "fe": [None, None],
            "mgo": [None, None],
            "sio2": [None, None],
            "co": [None, None],
        }
        metric_accum: Dict[str, List[Any]] = {}  # key -> [min, max, sum, count]

        for r in raw_rows:
            pid, lon, lat, x_utm, y_utm, z_elev, fid, lok, con, dt_str, ni, fe, mgo, sio2, co, m_raw = r
            m_dict = self._parse_metrics_json(m_raw)
            ni_out = round(float(ni), 3) if ni is not None else m_dict.get("ni")
            fe_out = round(float(fe), 3) if fe is not None else m_dict.get("fe")
            mgo_out = round(float(mgo), 3) if mgo is not None else m_dict.get("mgo")
            sio2_out = round(float(sio2), 3) if sio2 is not None else m_dict.get("sio2")
            co_out = round(float(co), 3) if co is not None else m_dict.get("co")

            for lk, lv in (("ni", ni_out), ("fe", fe_out), ("mgo", mgo_out), ("sio2", sio2_out), ("co", co_out)):
                if lv is not None and lk not in m_dict:
                    m_dict[lk] = lv

            if post_metric_key is not None:
                val_pm = m_dict.get(post_metric_key)
                if val_pm is None:
                    continue
                if post_metric_min is not None and val_pm < float(post_metric_min):
                    continue
                if post_metric_max is not None and val_pm > float(post_metric_max):
                    continue

            lon_f = float(lon)
            lat_f = float(lat)
            if lon_f < min_lon:
                min_lon = lon_f
            if lon_f > max_lon:
                max_lon = lon_f
            if lat_f < min_lat:
                min_lat = lat_f
            if lat_f > max_lat:
                max_lat = lat_f

            if z_elev is not None:
                zf = float(z_elev)
                z_sum += zf
                z_count += 1
                if z_min is None or zf < z_min:
                    z_min = zf
                if z_max is None or zf > z_max:
                    z_max = zf
                z_out: Optional[float] = round(zf, 3)
            else:
                z_out = None

            if m_dict:
                assay_count += 1
            if ni_out is not None:
                ni_sum += ni_out
                ni_cnt += 1

            for key, val in (("ni", ni_out), ("fe", fe_out), ("mgo", mgo_out), ("sio2", sio2_out), ("co", co_out)):
                if val is not None:
                    b = elem_bounds[key]
                    if b[0] is None or val < b[0]:
                        b[0] = val
                    if b[1] is None or val > b[1]:
                        b[1] = val

            for mk, mv in m_dict.items():
                if mv is None:
                    continue
                acc = metric_accum.get(mk)
                if acc is None:
                    metric_accum[mk] = [mv, mv, mv, 1]
                else:
                    if mv < acc[0]:
                        acc[0] = mv
                    if mv > acc[1]:
                        acc[1] = mv
                    acc[2] += mv
                    acc[3] += 1

            l_idx = lokasi_idx_map.get(lok)
            if l_idx is None:
                l_idx = len(lokasi_dict)
                lokasi_idx_map[lok] = l_idx
                lokasi_dict.append(lok)

            c_idx = contractor_idx_map.get(con)
            if c_idx is None:
                c_idx = len(contractor_dict)
                contractor_idx_map[con] = c_idx
                contractor_dict.append(con)

            compact_rows.append(
                [
                    int(pid),
                    round(lon_f, 7),
                    round(lat_f, 7),
                    round(float(x_utm), 3),
                    round(float(y_utm), 3),
                    z_out,
                    fid,
                    l_idx,
                    c_idx,
                    dt_str or "",
                    ni_out,
                    fe_out,
                    mgo_out,
                    sio2_out,
                    co_out,
                    m_dict,
                ]
            )

        metric_stats: Dict[str, Dict[str, Any]] = {}
        for mk, acc in metric_accum.items():
            metric_stats[mk] = {
                "min": round(acc[0], 3),
                "max": round(acc[1], 3),
                "avg": round(acc[2] / acc[3], 2) if acc[3] > 0 else None,
                "count": acc[3],
            }
        primary_avg = metric_stats[primary_key]["avg"] if (primary_key and primary_key in metric_stats) else None

        bbox = [min_lon, min_lat, max_lon, max_lat] if compact_rows else None
        return {
            "count": len(compact_rows),
            "bbox": bbox,
            "stats": {
                "z_min": round(z_min, 3) if z_min is not None else None,
                "z_max": round(z_max, 3) if z_max is not None else None,
                "z_avg": round(z_sum / z_count, 2) if z_count > 0 else None,
                "lokasi_count": len(lokasi_dict),
                "contractor_count": len(contractor_dict),
                "assay_count": assay_count,
                "ni_avg": round(ni_sum / ni_cnt, 2) if ni_cnt > 0 else None,
                "ni_min": elem_bounds["ni"][0],
                "ni_max": elem_bounds["ni"][1],
                "fe_min": elem_bounds["fe"][0],
                "fe_max": elem_bounds["fe"][1],
                "mgo_min": elem_bounds["mgo"][0],
                "mgo_max": elem_bounds["mgo"][1],
                "sio2_min": elem_bounds["sio2"][0],
                "sio2_max": elem_bounds["sio2"][1],
                "co_min": elem_bounds["co"][0],
                "co_max": elem_bounds["co"][1],
                "primary_metric_key": primary_key,
                "primary_metric_avg": primary_avg,
                "metric_stats": metric_stats,
            },
            "metric_keys": active_metric_keys,
            "lokasi_dict": lokasi_dict,
            "contractor_dict": contractor_dict,
            "columns": ["id", "lon", "lat", "x", "y", "z", "fid", "lok", "con", "dt", "ni", "fe", "mgo", "sio2", "co", "metrics"],
            "rows": compact_rows,
        }

    def search_ids(self, query: str, limit: int = 20) -> List[Dict[str, Any]]:
        q = query.strip().upper()
        if not q:
            return []
        ph = "%s" if self.engine == "postgres" else "?"
        op = "ILIKE" if self.engine == "postgres" else "LIKE"
        date_expr = "survey_date::text" if self.engine == "postgres" else "survey_date"
        sql = f"""
            SELECT id, feature_id, lon, lat, x_utm, y_utm, z_elev, lokasi, contractor,
                   {date_expr} AS survey_date, ni, fe, mgo, sio2, co, metrics_json
            FROM survey_points
            WHERE feature_id {op} {ph}
            ORDER BY
                CASE WHEN feature_id = {ph} THEN 0
                     WHEN feature_id LIKE {ph} THEN 1
                     ELSE 2 END,
                survey_date DESC NULLS LAST,
                id DESC
            LIMIT {int(limit)}
        """
        if self.engine == "sqlite":
            sql = sql.replace(" NULLS LAST", "")
        params = [f"%{q}%", q, f"{q}%"]

        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(sql, params)
                    rows = [dict(r) for r in cur.fetchall()]
            else:
                rows = [dict(r) for r in conn.execute(sql, params).fetchall()]

        for r in rows:
            m_dict = self._parse_metrics_json(r.pop("metrics_json", None))
            for lk in ("ni", "fe", "mgo", "sio2", "co"):
                if r.get(lk) is not None and lk not in m_dict:
                    m_dict[lk] = round(float(r[lk]), 3)
            r["metrics"] = m_dict
            r["date_indo"] = format_indo_date(r.get("survey_date"))
        return rows

    # ── GEOTECH SLOPE MONITORING STAKES ───────────────────────────────────────
    @staticmethod
    def _enrich_geotech_series(stake: Dict[str, Any], raw_readings: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        base_x = float(stake["base_x"])
        base_y = float(stake["base_y"])
        base_z = float(stake["base_z"]) if stake.get("base_z") is not None else None
        safety_r = float(stake.get("safety_radius_cm") or site_config.geotech_safety_radius_cm)

        enriched: List[Dict[str, Any]] = []
        prev_x = base_x
        prev_y = base_y
        prev_z = base_z

        for idx, rd in enumerate(raw_readings):
            x = float(rd["x_utm"])
            y = float(rd["y_utm"])
            z = float(rd["z_elev"]) if rd.get("z_elev") is not None else None

            dx_base_cm = round((x - base_x) * 100.0, 3)
            dy_base_cm = round((y - base_y) * 100.0, 3)
            dz_base_cm = round((z - base_z) * 100.0, 3) if (z is not None and base_z is not None) else None
            r_base_cm = round(math.hypot(dx_base_cm, dy_base_cm), 3)

            if idx == 0:
                dx_daily_cm = dx_base_cm
                dy_daily_cm = dy_base_cm
                dz_daily_cm = dz_base_cm
            else:
                dx_daily_cm = round((x - prev_x) * 100.0, 3)
                dy_daily_cm = round((y - prev_y) * 100.0, 3)
                dz_daily_cm = round((z - prev_z) * 100.0, 3) if (z is not None and prev_z is not None) else None
            r_daily_cm = round(math.hypot(dx_daily_cm, dy_daily_cm), 3)

            cat, color = classify_geotech_daily_shift(r_daily_cm)
            obs_date = str(rd["obs_date"])[:10]
            enriched.append(
                {
                    "obs_date": obs_date,
                    "date_indo": format_indo_date(obs_date),
                    "x_utm": round(x, 4),
                    "y_utm": round(y, 4),
                    "z_elev": round(z, 4) if z is not None else None,
                    "dx_daily_cm": dx_daily_cm,
                    "dy_daily_cm": dy_daily_cm,
                    "dz_daily_cm": dz_daily_cm,
                    "r_daily_cm": r_daily_cm,
                    "dx_base_cm": dx_base_cm,
                    "dy_base_cm": dy_base_cm,
                    "dz_base_cm": dz_base_cm,
                    "r_base_cm": r_base_cm,
                    "status_category": cat,
                    "status_color": color,
                    "within_safety_radius": r_base_cm <= safety_r,
                }
            )
            prev_x, prev_y, prev_z = x, y, z

        return enriched

    def upsert_geotech_batch(
        self,
        parsed: Dict[str, Any],
        filename: str,
        uploaded_by: str = "admin",
    ) -> Dict[str, Any]:
        stakes = parsed.get("stakes") or []
        readings = parsed.get("readings") or []
        warnings = parsed.get("warnings") or []
        areas = parsed.get("areas") or []

        inserted_rows = 0
        updated_rows = 0

        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO upload_batches
                            (batch_type, filename, uploaded_by, total_rows, inserted_rows, updated_rows,
                             skipped_duplicates, warning_count, warnings_json)
                        VALUES (%s, %s, %s, %s, 0, 0, 0, %s, %s::jsonb)
                        RETURNING id;
                        """,
                        ("geotech", filename, uploaded_by, len(readings), len(warnings), json.dumps(warnings)),
                    )
                    batch_id = cur.fetchone()[0]

                    stake_id_map: Dict[str, int] = {}
                    for st in stakes:
                        cur.execute(
                            """
                            INSERT INTO geotech_stakes
                                (stake_name, area, base_x, base_y, base_z, lon, lat, safety_radius_cm, updated_at)
                            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())
                            ON CONFLICT (stake_name) DO UPDATE SET
                                area = EXCLUDED.area,
                                base_x = EXCLUDED.base_x,
                                base_y = EXCLUDED.base_y,
                                base_z = EXCLUDED.base_z,
                                lon = EXCLUDED.lon,
                                lat = EXCLUDED.lat,
                                safety_radius_cm = EXCLUDED.safety_radius_cm,
                                updated_at = NOW()
                            RETURNING id;
                            """,
                            (
                                st["stake_name"],
                                st["area"],
                                st["base_x"],
                                st["base_y"],
                                st["base_z"],
                                st["lon"],
                                st["lat"],
                                st.get("safety_radius_cm", 10.0),
                            ),
                        )
                        stake_id_map[st["stake_name"]] = int(cur.fetchone()[0])

                    for rd in readings:
                        sid = stake_id_map.get(rd["stake_name"])
                        if sid is None:
                            continue
                        cur.execute(
                            """
                            INSERT INTO geotech_readings (batch_id, stake_id, obs_date, x_utm, y_utm, z_elev)
                            VALUES (%s, %s, %s, %s, %s, %s)
                            ON CONFLICT (stake_id, obs_date) DO UPDATE SET
                                batch_id = EXCLUDED.batch_id,
                                x_utm = EXCLUDED.x_utm,
                                y_utm = EXCLUDED.y_utm,
                                z_elev = EXCLUDED.z_elev
                            RETURNING (xmax = 0) AS is_insert;
                            """,
                            (batch_id, sid, rd["obs_date"], rd["x_utm"], rd["y_utm"], rd["z_elev"]),
                        )
                        is_insert = bool(cur.fetchone()[0])
                        if is_insert:
                            inserted_rows += 1
                        else:
                            updated_rows += 1

                    cur.execute(
                        "UPDATE upload_batches SET inserted_rows = %s, updated_rows = %s WHERE id = %s;",
                        (inserted_rows, updated_rows, batch_id),
                    )
            else:
                cur = conn.execute(
                    """
                    INSERT INTO upload_batches
                        (batch_type, filename, uploaded_by, total_rows, inserted_rows, updated_rows,
                         skipped_duplicates, warning_count, warnings_json)
                    VALUES (?, ?, ?, ?, 0, 0, 0, ?, ?)
                    """,
                    ("geotech", filename, uploaded_by, len(readings), len(warnings), json.dumps(warnings)),
                )
                batch_id = int(cur.lastrowid)

                stake_id_map = {}
                for st in stakes:
                    conn.execute(
                        """
                        INSERT INTO geotech_stakes
                            (stake_name, area, base_x, base_y, base_z, lon, lat, safety_radius_cm, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now','localtime'))
                        ON CONFLICT(stake_name) DO UPDATE SET
                            area = excluded.area,
                            base_x = excluded.base_x,
                            base_y = excluded.base_y,
                            base_z = excluded.base_z,
                            lon = excluded.lon,
                            lat = excluded.lat,
                            safety_radius_cm = excluded.safety_radius_cm,
                            updated_at = datetime('now','localtime')
                        """,
                        (
                            st["stake_name"],
                            st["area"],
                            st["base_x"],
                            st["base_y"],
                            st["base_z"],
                            st["lon"],
                            st["lat"],
                            st.get("safety_radius_cm", 10.0),
                        ),
                    )
                    row = conn.execute(
                        "SELECT id FROM geotech_stakes WHERE stake_name = ?",
                        (st["stake_name"],),
                    ).fetchone()
                    stake_id_map[st["stake_name"]] = int(row[0])

                for rd in readings:
                    sid = stake_id_map.get(rd["stake_name"])
                    if sid is None:
                        continue
                    ex = conn.execute(
                        "SELECT id FROM geotech_readings WHERE stake_id = ? AND obs_date = ?",
                        (sid, rd["obs_date"]),
                    ).fetchone()
                    if ex:
                        conn.execute(
                            """
                            UPDATE geotech_readings
                            SET batch_id = ?, x_utm = ?, y_utm = ?, z_elev = ?
                            WHERE id = ?
                            """,
                            (batch_id, rd["x_utm"], rd["y_utm"], rd["z_elev"], int(ex[0])),
                        )
                        updated_rows += 1
                    else:
                        conn.execute(
                            """
                            INSERT INTO geotech_readings (batch_id, stake_id, obs_date, x_utm, y_utm, z_elev)
                            VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            (batch_id, sid, rd["obs_date"], rd["x_utm"], rd["y_utm"], rd["z_elev"]),
                        )
                        inserted_rows += 1

                conn.execute(
                    "UPDATE upload_batches SET inserted_rows = ?, updated_rows = ? WHERE id = ?",
                    (inserted_rows, updated_rows, batch_id),
                )

        return {
            "batch_id": batch_id,
            "filename": filename,
            "areas": areas,
            "stakes_count": len(stakes),
            "total_rows": len(readings),
            "inserted_rows": inserted_rows,
            "updated_rows": updated_rows,
            "warning_count": len(warnings),
            "warnings": warnings[:25],
        }

    def list_geotech_stakes(self) -> Dict[str, Any]:
        date_expr = "obs_date::text" if self.engine == "postgres" else "obs_date"
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(
                        """
                        SELECT id, stake_name, area, base_x, base_y, base_z, lon, lat, safety_radius_cm
                        FROM geotech_stakes
                        ORDER BY area ASC, stake_name ASC;
                        """
                    )
                    stakes = [dict(r) for r in cur.fetchall()]
                    cur.execute(
                        f"""
                        SELECT stake_id, {date_expr} AS obs_date, x_utm, y_utm, z_elev
                        FROM geotech_readings
                        ORDER BY stake_id ASC, obs_date ASC;
                        """
                    )
                    all_readings = [dict(r) for r in cur.fetchall()]
            else:
                stakes = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT id, stake_name, area, base_x, base_y, base_z, lon, lat, safety_radius_cm
                        FROM geotech_stakes
                        ORDER BY area ASC, stake_name ASC
                        """
                    ).fetchall()
                ]
                all_readings = [
                    dict(r)
                    for r in conn.execute(
                        f"""
                        SELECT stake_id, {date_expr} AS obs_date, x_utm, y_utm, z_elev
                        FROM geotech_readings
                        ORDER BY stake_id ASC, obs_date ASC
                        """
                    ).fetchall()
                ]

        readings_by_stake: Dict[int, List[Dict[str, Any]]] = {}
        for rd in all_readings:
            readings_by_stake.setdefault(int(rd["stake_id"]), []).append(rd)

        result_stakes: List[Dict[str, Any]] = []
        min_lon = min_lat = float("inf")
        max_lon = max_lat = float("-inf")
        areas = set()

        for st in stakes:
            sid = int(st["id"])
            series = self._enrich_geotech_series(st, readings_by_stake.get(sid, []))
            latest = series[-1] if series else None
            lon_f = float(st["lon"])
            lat_f = float(st["lat"])
            if lon_f < min_lon:
                min_lon = lon_f
            if lon_f > max_lon:
                max_lon = lon_f
            if lat_f < min_lat:
                min_lat = lat_f
            if lat_f > max_lat:
                max_lat = lat_f
            areas.add(st["area"])

            result_stakes.append(
                {
                    "id": sid,
                    "stake_name": st["stake_name"],
                    "area": st["area"],
                    "base_x": round(float(st["base_x"]), 4),
                    "base_y": round(float(st["base_y"]), 4),
                    "base_z": round(float(st["base_z"]), 4) if st["base_z"] is not None else None,
                    "lon": round(lon_f, 7),
                    "lat": round(lat_f, 7),
                    "safety_radius_cm": float(st.get("safety_radius_cm") or 10.0),
                    "reading_count": len(series),
                    "latest_date": latest["obs_date"] if latest else None,
                    "latest_date_indo": latest["date_indo"] if latest else "-",
                    "dx_daily_cm": latest["dx_daily_cm"] if latest else 0.0,
                    "dy_daily_cm": latest["dy_daily_cm"] if latest else 0.0,
                    "dz_daily_cm": latest["dz_daily_cm"] if latest else None,
                    "r_daily_cm": latest["r_daily_cm"] if latest else 0.0,
                    "dx_base_cm": latest["dx_base_cm"] if latest else 0.0,
                    "dy_base_cm": latest["dy_base_cm"] if latest else 0.0,
                    "dz_base_cm": latest["dz_base_cm"] if latest else None,
                    "r_base_cm": latest["r_base_cm"] if latest else 0.0,
                    "status_category": latest["status_category"] if latest else "Aman",
                    "status_color": latest["status_color"] if latest else "#16a34a",
                    "within_safety_radius": latest["within_safety_radius"] if latest else True,
                }
            )

        bbox = [min_lon, min_lat, max_lon, max_lat] if result_stakes else None
        return {
            "count": len(result_stakes),
            "areas": sorted(areas),
            "bbox": bbox,
            "stakes": result_stakes,
        }

    def get_geotech_stake_history(self, stake_id: int) -> Optional[Dict[str, Any]]:
        ph = "%s" if self.engine == "postgres" else "?"
        date_expr = "obs_date::text" if self.engine == "postgres" else "obs_date"
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(
                        f"""
                        SELECT id, stake_name, area, base_x, base_y, base_z, lon, lat, safety_radius_cm
                        FROM geotech_stakes
                        WHERE id = {ph};
                        """,
                        (stake_id,),
                    )
                    st = cur.fetchone()
                    if not st:
                        return None
                    st = dict(st)
                    cur.execute(
                        f"""
                        SELECT {date_expr} AS obs_date, x_utm, y_utm, z_elev
                        FROM geotech_readings
                        WHERE stake_id = {ph}
                        ORDER BY obs_date ASC;
                        """,
                        (stake_id,),
                    )
                    raw_readings = [dict(r) for r in cur.fetchall()]
            else:
                row = conn.execute(
                    f"""
                    SELECT id, stake_name, area, base_x, base_y, base_z, lon, lat, safety_radius_cm
                    FROM geotech_stakes
                    WHERE id = {ph}
                    """,
                    (stake_id,),
                ).fetchone()
                if not row:
                    return None
                st = dict(row)
                raw_readings = [
                    dict(r)
                    for r in conn.execute(
                        f"""
                        SELECT {date_expr} AS obs_date, x_utm, y_utm, z_elev
                        FROM geotech_readings
                        WHERE stake_id = {ph}
                        ORDER BY obs_date ASC
                        """,
                        (stake_id,),
                    ).fetchall()
                ]

        series = self._enrich_geotech_series(st, raw_readings)
        latest = series[-1] if series else None
        return {
            "stake": {
                "id": int(st["id"]),
                "stake_name": st["stake_name"],
                "area": st["area"],
                "base_x": round(float(st["base_x"]), 4),
                "base_y": round(float(st["base_y"]), 4),
                "base_z": round(float(st["base_z"]), 4) if st["base_z"] is not None else None,
                "lon": round(float(st["lon"]), 7),
                "lat": round(float(st["lat"]), 7),
                "safety_radius_cm": float(st.get("safety_radius_cm") or 10.0),
                "reading_count": len(series),
                "latest": latest,
            },
            "readings": series,
        }

    def get_geotech_report_data(
        self,
        mode: str = "daily",
        target_date: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        area: str = "",
    ) -> Dict[str, Any]:
        """Collect enriched Geotech stake readings for Daily (1 date) or Weekly (date range) Excel reports."""
        date_expr = "obs_date::text" if self.engine == "postgres" else "obs_date"
        area_clean = (area or "").strip().upper()

        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(
                        """
                        SELECT id, stake_name, area, base_x, base_y, base_z, lon, lat, safety_radius_cm
                        FROM geotech_stakes
                        ORDER BY area ASC, stake_name ASC;
                        """
                    )
                    stakes = [dict(r) for r in cur.fetchall()]
                    cur.execute(
                        f"""
                        SELECT stake_id, {date_expr} AS obs_date, x_utm, y_utm, z_elev
                        FROM geotech_readings
                        ORDER BY stake_id ASC, obs_date ASC;
                        """
                    )
                    all_readings = [dict(r) for r in cur.fetchall()]
            else:
                stakes = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT id, stake_name, area, base_x, base_y, base_z, lon, lat, safety_radius_cm
                        FROM geotech_stakes
                        ORDER BY area ASC, stake_name ASC
                        """
                    ).fetchall()
                ]
                all_readings = [
                    dict(r)
                    for r in conn.execute(
                        f"""
                        SELECT stake_id, {date_expr} AS obs_date, x_utm, y_utm, z_elev
                        FROM geotech_readings
                        ORDER BY stake_id ASC, obs_date ASC
                        """
                    ).fetchall()
                ]

        if area_clean:
            stakes = [s for s in stakes if (s.get("area") or "").strip().upper() == area_clean]

        readings_by_stake: Dict[int, List[Dict[str, Any]]] = {}
        all_dates_set = set()
        for rd in all_readings:
            readings_by_stake.setdefault(int(rd["stake_id"]), []).append(rd)
            if rd.get("obs_date"):
                all_dates_set.add(str(rd["obs_date"])[:10])

        sorted_dates = sorted(all_dates_set)
        latest_available = sorted_dates[-1] if sorted_dates else datetime.date.today().isoformat()

        mode_norm = "weekly" if str(mode or "").lower() == "weekly" else "daily"
        if mode_norm == "daily":
            eff_date = (target_date or "").strip()[:10] or latest_available
            eff_start = eff_date
            eff_end = eff_date
        else:
            eff_end = (end_date or "").strip()[:10] or latest_available
            if (start_date or "").strip():
                eff_start = start_date.strip()[:10]
            else:
                try:
                    dt_end = datetime.date.fromisoformat(eff_end)
                    eff_start = (dt_end - datetime.timedelta(days=6)).isoformat()
                except ValueError:
                    eff_start = eff_end
            if eff_start > eff_end:
                eff_start, eff_end = eff_end, eff_start
            eff_date = eff_end

        status_rank = {"Aman": 0, "Medium": 1, "Tinggi": 2, "Extreme": 3}
        summary_rows: List[Dict[str, Any]] = []
        detail_rows: List[Dict[str, Any]] = []

        for st in stakes:
            sid = int(st["id"])
            series = self._enrich_geotech_series(st, readings_by_stake.get(sid, []))
            if mode_norm == "daily":
                period_series = [r for r in series if str(r["obs_date"])[:10] == eff_date]
            else:
                period_series = [
                    r for r in series if eff_start <= str(r["obs_date"])[:10] <= eff_end
                ]

            for idx_p, r in enumerate(period_series):
                # Find previous date label in full series
                full_idx = next((i for i, x in enumerate(series) if x["obs_date"] == r["obs_date"]), -1)
                prev_dt = series[full_idx - 1]["obs_date"] if full_idx > 0 else "Base"
                detail_rows.append(
                    {
                        "stake_id": sid,
                        "area": st["area"],
                        "stake_name": st["stake_name"],
                        "obs_date": r["obs_date"],
                        "date_indo": r["date_indo"],
                        "prev_date": prev_dt,
                        "x_utm": r["x_utm"],
                        "y_utm": r["y_utm"],
                        "z_elev": r["z_elev"],
                        "dx_daily_cm": r["dx_daily_cm"],
                        "dy_daily_cm": r["dy_daily_cm"],
                        "dz_daily_cm": r["dz_daily_cm"],
                        "r_daily_cm": r["r_daily_cm"],
                        "dx_base_cm": r["dx_base_cm"],
                        "dy_base_cm": r["dy_base_cm"],
                        "dz_base_cm": r["dz_base_cm"],
                        "r_base_cm": r["r_base_cm"],
                        "status_category": r["status_category"],
                        "within_safety_radius": r["within_safety_radius"],
                    }
                )

            if period_series:
                last_r = period_series[-1]
                max_daily_r = max(period_series, key=lambda x: float(x.get("r_daily_cm") or 0.0))
                worst_status = max(
                    (x.get("status_category") or "Aman" for x in period_series),
                    key=lambda c: status_rank.get(c, 0),
                )
                traj_upto = [
                    {
                        "obs_date": x["obs_date"],
                        "dx_base_cm": x["dx_base_cm"],
                        "dy_base_cm": x["dy_base_cm"],
                    }
                    for x in series
                    if str(x["obs_date"])[:10] <= eff_end
                ]
                summary_rows.append(
                    {
                        "stake_id": sid,
                        "area": st["area"],
                        "stake_name": st["stake_name"],
                        "base_x": round(float(st["base_x"]), 4),
                        "base_y": round(float(st["base_y"]), 4),
                        "base_z": round(float(st["base_z"]), 4) if st["base_z"] is not None else None,
                        "lon": round(float(st["lon"]), 7),
                        "lat": round(float(st["lat"]), 7),
                        "safety_radius_cm": float(st.get("safety_radius_cm") or 10.0),
                        "days_measured": len(period_series),
                        "latest_date": last_r["obs_date"],
                        "latest_date_indo": last_r["date_indo"],
                        "dx_daily_cm": last_r["dx_daily_cm"],
                        "dy_daily_cm": last_r["dy_daily_cm"],
                        "dz_daily_cm": last_r["dz_daily_cm"],
                        "r_daily_cm": last_r["r_daily_cm"],
                        "max_r_daily_cm": max_daily_r["r_daily_cm"],
                        "max_r_daily_date": max_daily_r["obs_date"],
                        "dx_base_cm": last_r["dx_base_cm"],
                        "dy_base_cm": last_r["dy_base_cm"],
                        "dz_base_cm": last_r["dz_base_cm"],
                        "r_base_cm": last_r["r_base_cm"],
                        "status_category": worst_status if mode_norm == "weekly" else last_r["status_category"],
                        "within_safety_radius": last_r["within_safety_radius"],
                        "trajectory": traj_upto,
                        "has_data": True,
                    }
                )
            else:
                traj_upto = [
                    {
                        "obs_date": x["obs_date"],
                        "dx_base_cm": x["dx_base_cm"],
                        "dy_base_cm": x["dy_base_cm"],
                    }
                    for x in series
                    if str(x["obs_date"])[:10] <= eff_end
                ]
                summary_rows.append(
                    {
                        "stake_id": sid,
                        "area": st["area"],
                        "stake_name": st["stake_name"],
                        "base_x": round(float(st["base_x"]), 4),
                        "base_y": round(float(st["base_y"]), 4),
                        "base_z": round(float(st["base_z"]), 4) if st["base_z"] is not None else None,
                        "lon": round(float(st["lon"]), 7),
                        "lat": round(float(st["lat"]), 7),
                        "safety_radius_cm": float(st.get("safety_radius_cm") or 10.0),
                        "days_measured": 0,
                        "latest_date": None,
                        "latest_date_indo": "-",
                        "dx_daily_cm": None,
                        "dy_daily_cm": None,
                        "dz_daily_cm": None,
                        "r_daily_cm": None,
                        "max_r_daily_cm": None,
                        "max_r_daily_date": None,
                        "dx_base_cm": None,
                        "dy_base_cm": None,
                        "dz_base_cm": None,
                        "r_base_cm": None,
                        "status_category": "Tidak Diukur",
                        "within_safety_radius": True,
                        "trajectory": traj_upto,
                        "has_data": False,
                    }
                )

        return {
            "mode": mode_norm,
            "target_date": eff_date,
            "start_date": eff_start,
            "end_date": eff_end,
            "area": area_clean or "SEMUA AREA",
            "available_dates": sorted_dates,
            "summary": summary_rows,
            "details": detail_rows,
        }

    # ── VECTOR / SHAPEFILE OVERLAY LAYERS ─────────────────────────────────────
    @staticmethod
    def _row_to_vector_meta(row: Dict[str, Any]) -> Dict[str, Any]:
        try:
            fields = json.loads(row.get("fields_json") or "[]")
        except Exception:
            fields = []
        try:
            bbox = json.loads(row.get("bbox_json")) if row.get("bbox_json") else None
        except Exception:
            bbox = None
        try:
            style = json.loads(row.get("style_json") or "{}")
        except Exception:
            style = {}
        return {
            "id": int(row["id"]),
            "name": row["name"],
            "filename": row["filename"],
            "geom_type": row["geom_type"],
            "feature_count": int(row.get("feature_count") or 0),
            "crs_source": row.get("crs_source") or "EPSG:32751",
            "fields": fields,
            "bbox_wgs84": bbox,
            "style": style,
            "visible_default": bool(row.get("visible_default")),
            "uploaded_by": row.get("uploaded_by") or "admin",
            "created_at": str(row.get("created_at") or ""),
        }

    def list_vector_layers(self) -> List[Dict[str, Any]]:
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(
                        """
                        SELECT id, name, filename, geom_type, feature_count, crs_source,
                               fields_json, bbox_json, style_json, visible_default, uploaded_by,
                               created_at::text AS created_at
                        FROM vector_layers
                        ORDER BY id DESC;
                        """
                    )
                    rows = [dict(r) for r in cur.fetchall()]
            else:
                rows = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT id, name, filename, geom_type, feature_count, crs_source,
                               fields_json, bbox_json, style_json, visible_default, uploaded_by, created_at
                        FROM vector_layers
                        ORDER BY id DESC
                        """
                    ).fetchall()
                ]
        return [self._row_to_vector_meta(r) for r in rows]

    def get_vector_layer_meta(self, layer_id: int) -> Optional[Dict[str, Any]]:
        ph = "%s" if self.engine == "postgres" else "?"
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                    cur.execute(
                        f"""
                        SELECT id, name, filename, geom_type, feature_count, crs_source,
                               fields_json, bbox_json, style_json, visible_default, uploaded_by,
                               created_at::text AS created_at
                        FROM vector_layers
                        WHERE id = {ph};
                        """,
                        (layer_id,),
                    )
                    row = cur.fetchone()
            else:
                row = conn.execute(
                    f"""
                    SELECT id, name, filename, geom_type, feature_count, crs_source,
                           fields_json, bbox_json, style_json, visible_default, uploaded_by, created_at
                    FROM vector_layers
                    WHERE id = {ph}
                    """,
                    (layer_id,),
                ).fetchone()
        return self._row_to_vector_meta(dict(row)) if row else None

    def get_vector_layer_geojson(self, layer_id: int) -> Optional[str]:
        ph = "%s" if self.engine == "postgres" else "?"
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor() as cur:
                    cur.execute(f"SELECT geojson_text FROM vector_layers WHERE id = {ph};", (layer_id,))
                    row = cur.fetchone()
            else:
                row = conn.execute(f"SELECT geojson_text FROM vector_layers WHERE id = {ph}", (layer_id,)).fetchone()
        return str(row[0]) if row and row[0] is not None else None

    def create_vector_layer(
        self,
        name: str,
        filename: str,
        geom_type: str,
        feature_count: int,
        crs_source: str,
        fields: List[str],
        bbox_wgs84: Optional[List[float]],
        style: Dict[str, Any],
        geojson_obj: Dict[str, Any],
        visible_default: bool = False,
        uploaded_by: str = "admin",
    ) -> Dict[str, Any]:
        fields_s = json.dumps(fields, ensure_ascii=False)
        bbox_s = json.dumps(bbox_wgs84) if bbox_wgs84 else None
        style_s = json.dumps(style, ensure_ascii=False)
        geojson_s = json.dumps(geojson_obj, ensure_ascii=False, separators=(",", ":"))
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO vector_layers
                            (name, filename, geom_type, feature_count, crs_source,
                             fields_json, bbox_json, style_json, geojson_text, visible_default, uploaded_by)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        RETURNING id;
                        """,
                        (
                            name,
                            filename,
                            geom_type,
                            feature_count,
                            crs_source,
                            fields_s,
                            bbox_s,
                            style_s,
                            geojson_s,
                            bool(visible_default),
                            uploaded_by,
                        ),
                    )
                    new_id = int(cur.fetchone()[0])
            else:
                cur = conn.execute(
                    """
                    INSERT INTO vector_layers
                        (name, filename, geom_type, feature_count, crs_source,
                         fields_json, bbox_json, style_json, geojson_text, visible_default, uploaded_by)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        name,
                        filename,
                        geom_type,
                        feature_count,
                        crs_source,
                        fields_s,
                        bbox_s,
                        style_s,
                        geojson_s,
                        1 if visible_default else 0,
                        uploaded_by,
                    ),
                )
                new_id = int(cur.lastrowid)
            conn.commit()
        return self.get_vector_layer_meta(new_id) or {"id": new_id, "name": name}

    def update_vector_layer(
        self,
        layer_id: int,
        name: Optional[str] = None,
        style: Optional[Dict[str, Any]] = None,
        visible_default: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        ph = "%s" if self.engine == "postgres" else "?"
        sets: List[str] = []
        params: List[Any] = []
        if name is not None:
            sets.append(f"name = {ph}")
            params.append(name.strip())
        if style is not None:
            sets.append(f"style_json = {ph}")
            params.append(json.dumps(style, ensure_ascii=False))
        if visible_default is not None:
            sets.append(f"visible_default = {ph}")
            params.append(bool(visible_default) if self.engine == "postgres" else (1 if visible_default else 0))
        if not sets:
            return self.get_vector_layer_meta(layer_id)
        params.append(layer_id)
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor() as cur:
                    cur.execute(f"UPDATE vector_layers SET {', '.join(sets)} WHERE id = {ph};", params)
                    updated = cur.rowcount or 0
            else:
                cur = conn.execute(f"UPDATE vector_layers SET {', '.join(sets)} WHERE id = {ph}", params)
                updated = cur.rowcount or 0
            conn.commit()
        if not updated:
            return None
        return self.get_vector_layer_meta(layer_id)

    def delete_vector_layer(self, layer_id: int) -> bool:
        ph = "%s" if self.engine == "postgres" else "?"
        with self.connection() as conn:
            if self.engine == "postgres":
                with conn.cursor() as cur:
                    cur.execute(f"DELETE FROM vector_layers WHERE id = {ph};", (layer_id,))
                    deleted = (cur.rowcount or 0) > 0
            else:
                cur = conn.execute(f"DELETE FROM vector_layers WHERE id = {ph}", (layer_id,))
                deleted = (cur.rowcount or 0) > 0
            conn.commit()
        return deleted


db_manager = DatabaseManager()
