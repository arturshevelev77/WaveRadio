"""Константы и настройки сервера WaveRadio."""
import os
import re
from dataclasses import dataclass
from pathlib import Path

VERSION = 2

BAND_MIN, BAND_MAX, MIN_GAP = 87.5, 108.0, 0.3
ITERS = 600_000
SESSION_SEC = 30 * 86400
MAX_BODY = 700_000
MAX_STATIONS_PER_USER = 10
MAX_TRACKS = 600
RATE_PER_MIN = 240

NAME_RE = re.compile(r"^[A-Za-z0-9_]{3,24}$")
VID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
STATION_ID_RE = re.compile(r"^[0-9a-f]{12}$")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SOURCE_ROOT = (PROJECT_ROOT / "wave_radio.py").exists() and \
    (PROJECT_ROOT / "wave_radio_server").is_dir()


def _default_db():
    env = os.environ.get("WAVERADIO_DB")
    if env:
        return Path(env)
    if SOURCE_ROOT:
        return PROJECT_ROOT / "radio_server.db"
    base = Path(os.environ.get("APPDATA") or (Path.home() / ".config")) / "WaveRadio"
    base.mkdir(parents=True, exist_ok=True)
    return base / "radio_server.db"


DEFAULT_DB = _default_db()


@dataclass
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8765
    db: str = str(DEFAULT_DB)
    invite: str = ""
    no_register: bool = False
    behind_proxy: bool = False
    verbose: bool = False
    watch_stdin: bool = False
