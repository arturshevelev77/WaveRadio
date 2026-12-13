"""Пути, настройки по умолчанию и работа с config.json."""
import json
import os
import shutil
from pathlib import Path

APP = "WaveRadio"
BASE = (Path(os.environ.get("APPDATA") or Path.home()) / APP) if os.name == "nt" \
    else (Path.home() / ".config" / APP)
CACHE = BASE / "cache"
CFG_FILE = BASE / "config.json"
PL_FILE = BASE / "playlists.json"
SERVER_LOG = BASE / "server.log"
for _d in (BASE, CACHE):
    _d.mkdir(parents=True, exist_ok=True)

DEFAULT_SERVER_URL = "http://127.0.0.1:8765"

DEFAULT_STATIONS = [
    {"freq": 88.3,  "name": "Lo-Fi ночь",       "src": "lofi hip hop official audio"},
    {"freq": 90.1,  "name": "Synthwave",        "src": "synthwave official audio"},
    {"freq": 92.5,  "name": "Инди",             "src": "indie rock official audio"},
    {"freq": 94.8,  "name": "Phonk драйв",      "src": "phonk official audio"},
    {"freq": 97.2,  "name": "Классический рок", "src": "classic rock official audio"},
    {"freq": 99.5,  "name": "Поп-хиты",         "src": "pop hits official audio"},
    {"freq": 101.7, "name": "Deep house",       "src": "deep house official audio"},
    {"freq": 103.4, "name": "Метал",            "src": "heavy metal official audio"},
    {"freq": 105.6, "name": "Русский рэп",      "src": "русский рэп official audio"},
    {"freq": 107.0, "name": "Джаз",             "src": "smooth jazz official audio"},
]

DEFAULTS = {
    "freq": 101.7, "volume": 0.7, "muted": False,
    "ui_style": "apple",               # apple | winamp | old
    "band_min": 87.5, "band_max": 108.0, "step": 0.1,
    "lock_width": 0.28, "dwell": 0.35,
    "color_mode": "mix",               # cover | bpm | mix
    "bpm_influence": 0.65,
    "calm_color": "#2f7bff", "hot_color": "#ff2d3d",
    "pulse": True, "pulse_strength": 0.7,
    "blur_bg": True, "blur_amount": 60, "bg_dim": 0.55,
    "noise_volume": 0.5, "noise_type": "pink", "crackle": True,
    "sync_ms": 80,
    "clock_24h": True, "show_seconds": True,
    "show_next": True, "show_elapsed": True, "show_bpm": True, "show_spectrum": True,
    "font": "", "car_mode": False, "cache_max_mb": 600,
    "cookies_browser": "",
    "server_url": DEFAULT_SERVER_URL,
    "server_token": "",
    "server_user": "",
    "use_server": True,
    "auto_start_server": True,
    "station_stats": {},
    "stations": DEFAULT_STATIONS,
}


def load_config():
    cfg = json.loads(json.dumps(DEFAULTS))
    if CFG_FILE.exists():
        try:
            cfg.update(json.loads(CFG_FILE.read_text(encoding="utf-8")))
        except Exception as e:
            # Без этого битый config.json тихо затирается дефолтами при первом save_config.
            bad = CFG_FILE.with_suffix(".broken.json")
            try:
                shutil.copy2(CFG_FILE, bad)
            except Exception:
                pass
            print(f"config.json повреждён ({e}); копия сохранена: {bad}")
    if not cfg.get("stations"):
        cfg["stations"] = json.loads(json.dumps(DEFAULT_STATIONS))
    if cfg.get("ui_style") not in ("apple", "winamp", "old"):
        cfg["ui_style"] = "apple"
    if not isinstance(cfg.get("station_stats"), dict):
        cfg["station_stats"] = {}
    if not str(cfg.get("server_url") or "").strip():
        cfg["server_url"] = DEFAULT_SERVER_URL
    # Битые границы диапазона ломают шкалу и настройку (например, min > max).
    try:
        bmin, bmax = float(cfg["band_min"]), float(cfg["band_max"])
    except (KeyError, TypeError, ValueError):
        bmin, bmax = DEFAULTS["band_min"], DEFAULTS["band_max"]
    if not (60.0 <= bmin < bmax <= 120.0):
        bmin, bmax = DEFAULTS["band_min"], DEFAULTS["band_max"]
    cfg["band_min"], cfg["band_max"] = bmin, bmax
    return cfg


def save_config(cfg):
    try:
        tmp = CFG_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(CFG_FILE)
    except Exception as e:
        print("config save failed:", e)


def station_key(st):
    if st.get("id"):
        return f"srv:{st['id']}"
    srcs = st.get("sources") or ([st["src"]] if st.get("src") else [])
    return f"loc:{float(st.get('freq', 0)):.1f}:{'|'.join(srcs)}"


def station_sources(st):
    srcs = st.get("sources")
    if isinstance(srcs, list) and srcs:
        return [str(x).strip() for x in srcs if str(x).strip()]
    s = str(st.get("src", "")).strip()
    return [s] if s else []
