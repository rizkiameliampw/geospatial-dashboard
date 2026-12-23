import copy
import json
import os
from typing import Any, Dict, List, Optional, Tuple


ALL_MODULES = ("points", "geotech", "ortho", "dem", "vector")

COMMODITY_PRESETS: Dict[str, Dict[str, Any]] = {
    "nickel": {
        "key": "nickel",
        "label": "Nickel Laterite",
        "points_tab_label": "Sample Check (SC)",
        "primary_metric": "ni",
        "fields": [
            {
                "key": "ni",
                "label": "Ni",
                "unit": "%",
                "decimals": 2,
                "step": 0.05,
                "color_mode": "step",
                "aliases": ["ni", "ni_pct", "ni_percent", "kadar_ni", "nickel"],
                "classes": [
                    {"max": 1.1, "color": "#3b82f6", "label": "< 1,10% (Low Grade / Waste)"},
                    {"min": 1.1, "max": 1.4, "color": "#22c55e", "label": "1,10 – 1,39% (Limonite / HPAL)"},
                    {"min": 1.4, "max": 1.7, "color": "#f59e0b", "label": "1,40 – 1,69% (Med Saprolite)"},
                    {"min": 1.7, "max": 2.0, "color": "#ef4444", "label": "1,70 – 1,99% (High Saprolite)"},
                    {"min": 2.0, "color": "#a855f7", "label": "≥ 2,00% (Very High Grade)"},
                ],
            },
            {
                "key": "fe",
                "label": "Fe",
                "unit": "%",
                "decimals": 2,
                "step": 0.5,
                "color_mode": "ramp",
                "aliases": ["fe", "fe_pct", "fe_percent", "kadar_fe", "iron"],
            },
            {
                "key": "mgo",
                "label": "MgO",
                "unit": "%",
                "decimals": 2,
                "step": 0.5,
                "color_mode": "ramp",
                "aliases": ["mgo", "mgo_pct", "mgo_percent", "kadar_mgo"],
            },
            {
                "key": "sio2",
                "label": "SiO2",
                "unit": "%",
                "decimals": 2,
                "step": 0.5,
                "color_mode": "ramp",
                "aliases": ["sio2", "sio2_pct", "sio2_percent", "kadar_sio2", "sio_2"],
            },
            {
                "key": "co",
                "label": "Co",
                "unit": "%",
                "decimals": 2,
                "step": 0.01,
                "color_mode": "ramp",
                "aliases": ["co", "co_pct", "co_percent", "kadar_co", "cobalt", "cobalt_pct"],
            },
        ],
    },
    "coal": {
        "key": "coal",
        "label": "Coal (Batubara)",
        "points_tab_label": "Coal Quality",
        "primary_metric": "cv",
        "fields": [
            {
                "key": "cv",
                "label": "CV (GAR)",
                "unit": "kcal/kg",
                "decimals": 0,
                "step": 50,
                "color_mode": "step",
                "aliases": ["cv", "gar", "kcal", "calorific_value", "kalori", "gcv", "nar", "cv_gar"],
                "classes": [
                    {"max": 4200, "color": "#3b82f6", "label": "< 4.200 kcal/kg (Low Rank)"},
                    {"min": 4200, "max": 5000, "color": "#22c55e", "label": "4.200 – 4.999 kcal/kg (Sub-Bit C)"},
                    {"min": 5000, "max": 5800, "color": "#f59e0b", "label": "5.000 – 5.799 kcal/kg (Sub-Bit B/A)"},
                    {"min": 5800, "max": 6300, "color": "#ef4444", "label": "5.800 – 6.299 kcal/kg (Bituminous)"},
                    {"min": 6300, "color": "#a855f7", "label": "≥ 6.300 kcal/kg (High CV)"},
                ],
            },
            {
                "key": "tm",
                "label": "TM",
                "unit": "%",
                "decimals": 2,
                "step": 0.5,
                "color_mode": "ramp",
                "aliases": ["tm", "total_moisture", "moisture"],
            },
            {
                "key": "im",
                "label": "IM",
                "unit": "%",
                "decimals": 2,
                "step": 0.5,
                "color_mode": "ramp",
                "aliases": ["im", "inherent_moisture"],
            },
            {
                "key": "ash",
                "label": "Ash",
                "unit": "%",
                "decimals": 2,
                "step": 0.5,
                "color_mode": "ramp",
                "aliases": ["ash", "ash_content", "abu"],
            },
            {
                "key": "ts",
                "label": "TS",
                "unit": "%",
                "decimals": 2,
                "step": 0.1,
                "color_mode": "ramp",
                "aliases": ["ts", "total_sulfur", "sulfur", "sulphur"],
            },
        ],
    },
    "gold": {
        "key": "gold",
        "label": "Gold & Copper (Au/Cu)",
        "points_tab_label": "Sample Assay",
        "primary_metric": "au",
        "fields": [
            {
                "key": "au",
                "label": "Au",
                "unit": "g/t",
                "decimals": 2,
                "step": 0.1,
                "color_mode": "step",
                "aliases": ["au", "au_gt", "au_ppm", "gold", "emas"],
                "classes": [
                    {"max": 0.3, "color": "#3b82f6", "label": "< 0,30 g/t (Waste)"},
                    {"min": 0.3, "max": 0.8, "color": "#22c55e", "label": "0,30 – 0,79 g/t (Low Grade)"},
                    {"min": 0.8, "max": 1.5, "color": "#f59e0b", "label": "0,80 – 1,49 g/t (Medium Grade)"},
                    {"min": 1.5, "max": 3.0, "color": "#ef4444", "label": "1,50 – 2,99 g/t (High Grade)"},
                    {"min": 3.0, "color": "#a855f7", "label": "≥ 3,00 g/t (Very High Grade)"},
                ],
            },
            {
                "key": "ag",
                "label": "Ag",
                "unit": "g/t",
                "decimals": 2,
                "step": 0.5,
                "color_mode": "ramp",
                "aliases": ["ag", "ag_gt", "ag_ppm", "silver", "perak"],
            },
            {
                "key": "cu",
                "label": "Cu",
                "unit": "%",
                "decimals": 2,
                "step": 0.05,
                "color_mode": "ramp",
                "aliases": ["cu", "cu_pct", "copper", "tembaga"],
            },
        ],
    },
    "bauxite": {
        "key": "bauxite",
        "label": "Bauxite (Bauksit)",
        "points_tab_label": "Sample Assay",
        "primary_metric": "al2o3",
        "fields": [
            {
                "key": "al2o3",
                "label": "Al2O3",
                "unit": "%",
                "decimals": 2,
                "step": 0.5,
                "color_mode": "step",
                "aliases": ["al2o3", "alumina", "al_2o_3"],
                "classes": [
                    {"max": 40.0, "color": "#3b82f6", "label": "< 40,0% (Low Grade)"},
                    {"min": 40.0, "max": 44.0, "color": "#22c55e", "label": "40,0 – 43,9% (Marginal)"},
                    {"min": 44.0, "max": 48.0, "color": "#f59e0b", "label": "44,0 – 47,9% (Medium Grade)"},
                    {"min": 48.0, "max": 52.0, "color": "#ef4444", "label": "48,0 – 51,9% (High Grade)"},
                    {"min": 52.0, "color": "#a855f7", "label": "≥ 52,0% (Premium)"},
                ],
            },
            {
                "key": "sio2",
                "label": "SiO2",
                "unit": "%",
                "decimals": 2,
                "step": 0.5,
                "color_mode": "ramp",
                "aliases": ["sio2", "sio_2", "silica"],
            },
            {
                "key": "fe2o3",
                "label": "Fe2O3",
                "unit": "%",
                "decimals": 2,
                "step": 0.5,
                "color_mode": "ramp",
                "aliases": ["fe2o3", "fe_2o_3"],
            },
            {
                "key": "r_sio2",
                "label": "R-SiO2",
                "unit": "%",
                "decimals": 2,
                "step": 0.2,
                "color_mode": "ramp",
                "aliases": ["r_sio2", "rsio2", "reactive_silica"],
            },
        ],
    },
    "general": {
        "key": "general",
        "label": "General Survey",
        "points_tab_label": "Titik Survey",
        "primary_metric": None,
        "fields": [],
    },
}


def describe_epsg(epsg: int) -> str:
    """Return human-readable CRS label such as 'UTM 51S', 'UTM 50N', or 'EPSG:xxxx'."""
    if 32701 <= epsg <= 32760:
        return f"UTM {epsg - 32700}S"
    if 32601 <= epsg <= 32660:
        return f"UTM {epsg - 32600}N"
    return f"EPSG:{epsg}"


def _parse_bool(val: Optional[str], default: bool = False) -> bool:
    if val is None:
        return default
    s = str(val).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    return default


def _parse_float(val: Optional[str], default: float) -> float:
    if val is None or not str(val).strip():
        return default
    try:
        return float(str(val).strip().replace(",", "."))
    except ValueError:
        return default


def _parse_int(val: Optional[str], default: int) -> int:
    if val is None or not str(val).strip():
        return default
    try:
        return int(str(val).strip())
    except ValueError:
        return default


def _parse_tarp_thresholds(raw: Optional[str]) -> Tuple[float, float, float]:
    """Parse 3 ascending cm thresholds (Aman<t1, Medium t1..t2, Tinggi t2..t3, Extreme>t3)."""
    default = (1.0, 5.0, 10.0)
    if not raw or not str(raw).strip():
        return default
    parts = [p.strip() for p in str(raw).split(",") if p.strip()]
    if len(parts) != 3:
        return default
    try:
        t1, t2, t3 = float(parts[0]), float(parts[1]), float(parts[2])
        if 0 < t1 < t2 < t3:
            return (t1, t2, t3)
    except ValueError:
        pass
    return default


def _parse_modules(raw: Optional[str]) -> List[str]:
    if not raw or not str(raw).strip():
        return list(ALL_MODULES)
    chosen = []
    for item in str(raw).split(","):
        k = item.strip().lower()
        if k in ALL_MODULES and k not in chosen:
            chosen.append(k)
    if not chosen:
        return list(ALL_MODULES)
    if "points" not in chosen and "geotech" not in chosen:
        chosen.insert(0, "points")
    return chosen


def _load_commodity_schema(profile_name: str, custom_path: str = "") -> Dict[str, Any]:
    key = (profile_name or "nickel").strip().lower()
    if custom_path and os.path.isfile(custom_path):
        try:
            with open(custom_path, "r", encoding="utf-8") as fh:
                custom = json.load(fh)
            if isinstance(custom, dict) and isinstance(custom.get("fields"), list):
                out = {
                    "key": str(custom.get("key") or "custom").strip().lower(),
                    "label": str(custom.get("label") or "Custom Commodity").strip(),
                    "points_tab_label": str(custom.get("points_tab_label") or "Titik Survey").strip(),
                    "primary_metric": custom.get("primary_metric"),
                    "fields": custom["fields"],
                }
                if not out["primary_metric"] and out["fields"]:
                    out["primary_metric"] = out["fields"][0].get("key")
                return out
        except Exception as err:
            print(f"[SiteConfig] Gagal memuat COMMODITY_CONFIG_PATH ({custom_path}): {err}")

    preset = COMMODITY_PRESETS.get(key) or COMMODITY_PRESETS["nickel"]
    return copy.deepcopy(preset)


class SiteConfig:
    """Centralized, reloadable site & commodity configuration for geospatial-dashboard."""

    def __init__(self) -> None:
        self.reload()

    def reload(self) -> "SiteConfig":
        self.app_title: str = (os.environ.get("APP_TITLE") or "Geospatial Survey & Geotech Dashboard").strip()
        self.company_name: str = (os.environ.get("COMPANY_NAME") or "Mining Survey & Geotech").strip()
        self.dept_name: str = (os.environ.get("DEPT_NAME") or "SURVEY / GEOTECH").strip()
        self.tz: str = (os.environ.get("TZ") or "Asia/Makassar").strip()

        self.utm_epsg: int = _parse_int(os.environ.get("UTM_EPSG"), 32751)
        self.utm_label: str = describe_epsg(self.utm_epsg)

        self.map_center_lon: float = _parse_float(os.environ.get("MAP_CENTER_LON"), 117.5)
        self.map_center_lat: float = _parse_float(os.environ.get("MAP_CENTER_LAT"), -2.0)
        self.map_zoom: float = _parse_float(os.environ.get("MAP_ZOOM"), 5.2)

        self.modules: List[str] = _parse_modules(os.environ.get("MODULES"))
        self.default_view_mode: str = "sc" if "points" in self.modules else "geotech"

        self.commodity_profile: str = (os.environ.get("COMMODITY_PROFILE") or "nickel").strip().lower()
        self.commodity_config_path: str = (os.environ.get("COMMODITY_CONFIG_PATH") or "").strip()
        self.commodity: Dict[str, Any] = _load_commodity_schema(
            self.commodity_profile, self.commodity_config_path
        )

        self.location_rules_profile: str = (os.environ.get("LOCATION_RULES_PROFILE") or "none").strip().lower()
        self.fix_typo_year_2002: bool = _parse_bool(os.environ.get("FIX_TYPO_YEAR_2002"), default=False)
        self.seed_sample_data: bool = _parse_bool(os.environ.get("SEED_SAMPLE_DATA"), default=False)

        self.geotech_safety_radius_cm: float = _parse_float(os.environ.get("GEOTECH_SAFETY_RADIUS_CM"), 10.0)
        self.geotech_tarp_thresholds: Tuple[float, float, float] = _parse_tarp_thresholds(
            os.environ.get("GEOTECH_TARP_THRESHOLDS")
        )

        self.logo_data_url: str = ""
        self.ad_enabled: bool = bool((os.environ.get("AD_SERVER") or "").strip())
        self.ad_admin_group_label: str = (os.environ.get("AD_ADMIN_GROUP") or "Survey-Admin").strip()
        return self

    def apply_overrides(self, overrides: Optional[Dict[str, Any]]) -> "SiteConfig":
        """Reload .env defaults then apply DB-backed UI Admin overrides (Layer 3)."""
        self.reload()
        if not isinstance(overrides, dict) or not overrides:
            return self

        if str(overrides.get("app_title") or "").strip():
            self.app_title = str(overrides["app_title"]).strip()[:120]
        if str(overrides.get("company_name") or "").strip():
            self.company_name = str(overrides["company_name"]).strip()[:120]
        if str(overrides.get("dept_name") or "").strip():
            self.dept_name = str(overrides["dept_name"]).strip()[:80]

        if overrides.get("utm_epsg") is not None and str(overrides.get("utm_epsg")).strip():
            epsg = _parse_int(str(overrides["utm_epsg"]), self.utm_epsg)
            if 1000 <= epsg <= 99999:
                self.utm_epsg = epsg
                self.utm_label = describe_epsg(epsg)

        if overrides.get("map_center_lon") is not None and str(overrides.get("map_center_lon")).strip():
            self.map_center_lon = _parse_float(str(overrides["map_center_lon"]), self.map_center_lon)
        if overrides.get("map_center_lat") is not None and str(overrides.get("map_center_lat")).strip():
            self.map_center_lat = _parse_float(str(overrides["map_center_lat"]), self.map_center_lat)
        if overrides.get("map_zoom") is not None and str(overrides.get("map_zoom")).strip():
            self.map_zoom = max(3.0, min(20.0, _parse_float(str(overrides["map_zoom"]), self.map_zoom)))

        if isinstance(overrides.get("modules"), list) and overrides["modules"]:
            self.modules = _parse_modules(",".join(str(m) for m in overrides["modules"]))
            self.default_view_mode = "sc" if "points" in self.modules else "geotech"
        elif isinstance(overrides.get("modules"), str) and overrides["modules"].strip():
            self.modules = _parse_modules(overrides["modules"])
            self.default_view_mode = "sc" if "points" in self.modules else "geotech"

        if str(overrides.get("commodity_profile") or "").strip():
            prof = str(overrides["commodity_profile"]).strip().lower()
            if prof in COMMODITY_PRESETS or prof == "custom":
                self.commodity_profile = prof
                self.commodity = _load_commodity_schema(prof, self.commodity_config_path)

        if str(overrides.get("location_rules_profile") or "").strip():
            loc_p = str(overrides["location_rules_profile"]).strip().lower()
            if loc_p in ("none", "ceria"):
                self.location_rules_profile = loc_p

        if overrides.get("geotech_safety_radius_cm") is not None and str(overrides.get("geotech_safety_radius_cm")).strip():
            val_sr = _parse_float(str(overrides["geotech_safety_radius_cm"]), self.geotech_safety_radius_cm)
            if 0.5 <= val_sr <= 500.0:
                self.geotech_safety_radius_cm = val_sr

        tarp_raw = overrides.get("geotech_tarp_thresholds")
        if isinstance(tarp_raw, (list, tuple)) and len(tarp_raw) == 3:
            self.geotech_tarp_thresholds = _parse_tarp_thresholds(",".join(str(x) for x in tarp_raw))
        elif isinstance(tarp_raw, str) and tarp_raw.strip():
            self.geotech_tarp_thresholds = _parse_tarp_thresholds(tarp_raw)

        logo_val = overrides.get("logo_data_url")
        if isinstance(logo_val, str) and logo_val.startswith("data:image/") and len(logo_val) <= 300_000:
            self.logo_data_url = logo_val

        return self

    @staticmethod
    def list_presets_summary() -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for key, schema in COMMODITY_PRESETS.items():
            out.append(
                {
                    "key": key,
                    "label": schema["label"],
                    "points_tab_label": schema["points_tab_label"],
                    "fields": [f"{f['label']} ({f['unit']})" if f.get("unit") else f["label"] for f in schema.get("fields", [])],
                }
            )
        return out

    @property
    def metric_fields(self) -> List[Dict[str, Any]]:
        return self.commodity.get("fields") or []

    @property
    def metric_keys(self) -> List[str]:
        return [str(f["key"]).strip().lower() for f in self.metric_fields if f.get("key")]

    @property
    def primary_metric(self) -> Optional[str]:
        pm = self.commodity.get("primary_metric")
        if pm and str(pm).strip().lower() in self.metric_keys:
            return str(pm).strip().lower()
        return self.metric_keys[0] if self.metric_keys else None

    @property
    def has_metrics(self) -> bool:
        return len(self.metric_keys) > 0

    def get_metric_field(self, key: str) -> Optional[Dict[str, Any]]:
        k = (key or "").strip().lower()
        for f in self.metric_fields:
            if str(f.get("key") or "").strip().lower() == k:
                return f
        return None

    def is_module_enabled(self, module_name: str) -> bool:
        return (module_name or "").strip().lower() in self.modules

    def to_public_dict(self) -> Dict[str, Any]:
        """Serialize non-secret site configuration for GET /api/config and template injection."""
        t1, t2, t3 = self.geotech_tarp_thresholds
        return {
            "app_title": self.app_title,
            "company_name": self.company_name,
            "dept_name": self.dept_name,
            "logo_data_url": self.logo_data_url,
            "location_rules_profile": self.location_rules_profile,
            "tz": self.tz,
            "utm_epsg": self.utm_epsg,
            "utm_label": self.utm_label,
            "map_center": [self.map_center_lon, self.map_center_lat],
            "map_zoom": self.map_zoom,
            "modules": list(self.modules),
            "default_view_mode": self.default_view_mode,
            "commodity": copy.deepcopy(self.commodity),
            "geotech": {
                "safety_radius_cm": self.geotech_safety_radius_cm,
                "tarp_thresholds": [t1, t2, t3],
            },
            "auth": {
                "ad_enabled": self.ad_enabled,
                "admin_group_label": self.ad_admin_group_label if self.ad_enabled else "Administrator",
            },
        }


site_config = SiteConfig()
