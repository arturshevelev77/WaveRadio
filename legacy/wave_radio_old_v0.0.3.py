#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Эфир (WaveRadio): виртуальное радио на Python.

Каждая станция живёт по своему расписанию: плейлист с YouTube Music (через yt-dlp)
«играет» сам по часам, даже когда вы его не слушаете. Звук появляется только когда вы
настроились на частоту, и сразу с того места, где трек сейчас идёт в эфире.

Возможности:
  * Плавное переключение и склейка треков без потери звука на 2-м и последующих треках
  * Быстрая параллельная загрузка плейлистов и умный фоновый прогрев станций
    (частые и соседние станции всегда готовы мгновенно, редкие — подгружаются реже)
  * Сервер и аккаунты (локально или через ngrok): регистрация, вход, публикация и удаление станций
  * Настройки внутри каждой станции (частота FM, описание, доступ, перемешивание, длина треков)
  * 3 стиля интерфейса: Apple (современный), Winamp (классика), Retro FM (ламповый приёмник)

Установка:   pip install PySide6 yt-dlp numpy imageio-ffmpeg
Запуск:      python wave_radio.py
"""
import sys, os, re, json, time, math, random, bisect, hashlib, shutil, subprocess
import threading, urllib.request, urllib.error, wave, colorsys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import numpy as np

APP = "WaveRadio"
BASE = (Path(os.environ.get("APPDATA") or Path.home()) / APP) if os.name == "nt" \
    else (Path.home() / ".config" / APP)
CACHE = BASE / "cache"
CFG_FILE = BASE / "config.json"
PL_FILE = BASE / "playlists.json"
for _d in (BASE, CACHE):
    _d.mkdir(parents=True, exist_ok=True)

NOWIN = 0x08000000 if os.name == "nt" else 0      # не показывать окно ffmpeg
SR, HOP, WIN, NB = 11025, 128, 512, 32            # параметры анализа звука
ENV_FPS = SR / HOP
INT_FPS = ENV_FPS / 8
BAND_FPS = ENV_FPS / 4
FETCH_SEM = threading.Semaphore(3)

DEFAULT_STATIONS = [
    {"freq": 88.3,  "name": "Lo-Fi ночь",       "src": "lofi hip hop songs"},
    {"freq": 90.1,  "name": "Synthwave",        "src": "synthwave songs"},
    {"freq": 92.5,  "name": "Инди",             "src": "indie chill songs"},
    {"freq": 94.8,  "name": "Phonk драйв",      "src": "phonk songs"},
    {"freq": 97.2,  "name": "Классический рок", "src": "classic rock hits"},
    {"freq": 99.5,  "name": "Поп-хиты",         "src": "pop hits songs"},
    {"freq": 101.7, "name": "Deep house",       "src": "deep house songs"},
    {"freq": 103.4, "name": "Метал",            "src": "heavy metal songs"},
    {"freq": 105.6, "name": "Русский рэп",      "src": "русский рэп песни"},
    {"freq": 107.0, "name": "Джаз",             "src": "smooth jazz songs"},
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
    "server_url": "http://127.0.0.1:8765",
    "server_token": "",
    "server_user": "",
    "use_server": True,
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


# ------------------------------------------------------------------ цвета
def clamp(x, a=0.0, b=1.0):
    return a if x < a else b if x > b else x


def lerp(a, b, t):
    return a + (b - a) * t


def lerp_rgb(c1, c2, t):
    return tuple(lerp(x, y, t) for x, y in zip(c1, c2))


def hex2rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def heat_color(t, calm, hot):
    h1, s1, v1 = colorsys.rgb_to_hsv(*[c / 255 for c in calm])
    h2, s2, v2 = colorsys.rgb_to_hsv(*[c / 255 for c in hot])
    dh = (h2 - h1 + 0.5) % 1.0 - 0.5
    r, g, b = colorsys.hsv_to_rgb((h1 + dh * t) % 1.0, lerp(s1, s2, t), lerp(v1, v2, t))
    return (r * 255, g * 255, b * 255)


def palette_from_rgb(arr):
    px = arr.reshape(-1, 3).astype(np.float32) / 255.0
    mx, mn = px.max(1), px.min(1)
    d = mx - mn
    s = np.where(mx > 1e-6, d / np.maximum(mx, 1e-6), 0.0)
    h = np.zeros_like(mx)
    r, g, b = px[:, 0], px[:, 1], px[:, 2]
    m = d > 1e-6
    rc = m & (mx == r)
    gc = m & (mx == g) & ~rc
    bc = m & ~rc & ~gc
    h[rc] = ((g - b)[rc] / d[rc]) % 6
    h[gc] = (b - r)[gc] / d[gc] + 2
    h[bc] = (r - g)[bc] / d[bc] + 4
    h = h / 6.0
    w = (s ** 1.2) * (mx ** 0.8) * (mx > 0.12)
    bins = np.minimum((h * 12).astype(int), 11)
    ws = np.bincount(bins, weights=w, minlength=12)
    sm = ws + 0.5 * np.roll(ws, 1) + 0.5 * np.roll(ws, -1)

    def boost(rgb):
        hh, ss, vv = colorsys.rgb_to_hsv(*rgb)
        ss = clamp(ss * 1.15, 0.45, 1.0)
        vv = clamp(vv * 1.1, 0.62, 1.0)
        return tuple(x * 255 for x in colorsys.hsv_to_rgb(hh, ss, vv))

    def around(i):
        mask = (bins == i) | (bins == (i + 1) % 12) | (bins == (i - 1) % 12)
        ww = w * mask
        if ww.sum() < 1e-6:
            return None
        return tuple((px * ww[:, None]).sum(0) / ww.sum())

    i = int(np.argmax(sm))
    if sm[i] < 0.5:
        mean = px.mean(0)
        v = clamp(float(mean.max()), 0.55, 0.85)
        dom = (v * 255,) * 3
        return {"dom": dom, "sec": lerp_rgb(dom, (255, 255, 255), 0.25)}
    dom = boost(around(i) or tuple(px.mean(0)))
    sm2 = sm.copy()
    for k in (i - 1, i, i + 1):
        sm2[k % 12] = 0
    j = int(np.argmax(sm2))
    col2 = around(j) if sm2[j] > 0.25 * sm[i] else None
    if col2:
        sec = boost(col2)
    else:
        hh, ss, vv = colorsys.rgb_to_hsv(*[c / 255 for c in dom])
        sec = tuple(x * 255 for x in colorsys.hsv_to_rgb((hh + 0.08) % 1.0, ss, vv))
    return {"dom": dom, "sec": sec}


def autocrop_square(arr):
    a = arr
    for _ in range(2):
        rows = a.mean(axis=(1, 2))
        cols = a.mean(axis=(0, 2))
        r = np.where(rows > 10)[0]
        c = np.where(cols > 10)[0]
        if len(r) < 20 or len(c) < 20:
            break
        a = a[r[0]:r[-1] + 1, c[0]:c[-1] + 1]
    h, w = a.shape[:2]
    s = min(h, w)
    y0, x0 = (h - s) // 2, (w - s) // 2
    return np.ascontiguousarray(a[y0:y0 + s, x0:x0 + s])


# ------------------------------------------------------------------ расписание станции
_JUNK = re.compile(r"\s*[\(\[]\s*(official|lyrics?|audio|video|music video|hd|hq|4k|visuali[sz]er|"
                   r"remaster(ed)?|clip|clean|explicit|full)[^\)\]]*[\)\]]", re.I)


def clean_title(t):
    return _JUNK.sub("", t or "").strip(" -–—")


def split_meta(title, uploader):
    t = clean_title(title or "")
    a = re.sub(r"\s*-\s*Topic$", "", uploader or "").strip()
    if " - " in t:
        left, right = t.split(" - ", 1)
        if left.strip() and right.strip():
            return left.strip(), right.strip()
    return a, t


class Schedule:
    """Плейлист станции, перемешанный одинаково при каждом запуске (если shuffle=True), и «часы эфира»."""

    def __init__(self, tracks, key, shuffle=True):
        self.tracks = list(tracks)
        if shuffle:
            rnd = random.Random(int(hashlib.md5(key.encode("utf-8")).hexdigest()[:12], 16))
            rnd.shuffle(self.tracks)
        self.cum, t = [], 0.0
        for tr in self.tracks:
            self.cum.append(t)
            t += float(tr["dur"])
        self.total = max(t, 1.0)

    def locate(self, now):
        x = now % self.total
        i = bisect.bisect_right(self.cum, x) - 1
        return max(i, 0), x - self.cum[max(i, 0)]

    def pick(self, now, bad=()):
        i, off = self.locate(now)
        n = len(self.tracks)
        for _ in range(n):
            if self.tracks[i]["id"] not in bad:
                return self.tracks[i], off
            i, off = (i + 1) % n, 0.0
        return self.tracks[i], off

    def next_of(self, vid):
        for i, tr in enumerate(self.tracks):
            if tr["id"] == vid:
                return self.tracks[(i + 1) % len(self.tracks)]
        return self.tracks[0]


# ------------------------------------------------------------------ клиент сервера WaveRadio
class ServerClient:
    """Клиент для radio_server.py (локально или через ngrok)."""

    def __init__(self, base_url="", token=""):
        self.base_url = (base_url or "").strip().rstrip("/")
        self.token = token or ""

    def req(self, method, path, data=None, timeout=10):
        if not self.base_url:
            raise RuntimeError("Адрес сервера не задан")
        url = self.base_url + path
        body = json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else None
        headers = {
            "User-Agent": "WaveRadio/2.0",
            "Accept": "application/json",
            "ngrok-skip-browser-warning": "1",
        }
        if body is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        r = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(r, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            try:
                msg = json.loads(raw).get("error") or f"HTTP {e.code}"
            except Exception:
                msg = f"HTTP {e.code}"
            raise RuntimeError(msg) from None
        except Exception as e:
            raise RuntimeError(f"Нет связи с сервером: {e}") from None

    def ping(self):
        return self.req("GET", "/api/ping", timeout=5)

    def register(self, name, password, invite=""):
        d = {"name": name, "password": password}
        if invite:
            d["invite"] = invite
        return self.req("POST", "/api/register", d)

    def login(self, name, password):
        return self.req("POST", "/api/login", {"name": name, "password": password})

    def logout(self):
        try:
            return self.req("POST", "/api/logout", {})
        except Exception:
            return {"ok": True}

    def me(self):
        return self.req("GET", "/api/me")

    def list_stations(self):
        return self.req("GET", "/api/stations").get("stations", [])

    def get_station(self, sid):
        return self.req("GET", f"/api/stations/{sid}").get("station")

    def create_station(self, payload):
        return self.req("POST", "/api/stations", payload, timeout=15)

    def update_station(self, sid, payload):
        return self.req("PUT", f"/api/stations/{sid}", payload, timeout=15)

    def delete_station(self, sid):
        return self.req("DELETE", f"/api/stations/{sid}")


# ------------------------------------------------------------------ yt-dlp / сеть
def find_ffmpeg():
    p = shutil.which("ffmpeg")
    if p:
        return p
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def http_get(url, timeout=10):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def resolve_sources(sources, cookies_browser="", min_min=1, max_min=12):
    """Список фраз или ссылок YouTube Music -> список треков с длительностью."""
    import yt_dlp
    if isinstance(sources, str):
        sources = [sources]
    lo_s = max(30, int(min_min) * 60)
    hi_s = min(3600, max(lo_s + 30, int(max_min) * 60))
    opts = {"quiet": True, "no_warnings": True, "extract_flat": "in_playlist",
            "skip_download": True, "playlistend": 80, "ignoreerrors": True,
            "socket_timeout": 12}
    if cookies_browser:
        opts["cookiesfrombrowser"] = (cookies_browser,)
    out, seen = [], set()
    with yt_dlp.YoutubeDL(opts) as y:
        for src in sources:
            src = str(src).strip()
            if not src:
                continue
            url = src if src.startswith("http") else f"ytsearch25:{src}"
            info = y.extract_info(url, download=False) or {}
            for e in info.get("entries") or []:
                if not e:
                    continue
                vid, dur = e.get("id"), e.get("duration")
                if not vid or not dur or vid in seen or not (lo_s <= dur <= hi_s):
                    continue
                seen.add(vid)
                artist, title = split_meta(e.get("title"), e.get("uploader") or e.get("channel"))
                out.append({"id": vid, "title": title or "Без названия", "artist": artist, "dur": float(dur)})
    return out


def fetch_cover(vid, dest):
    for name in ("hqdefault", "mqdefault", "maxresdefault"):
        try:
            data = http_get(f"https://i.ytimg.com/vi/{vid}/{name}.jpg", timeout=8)
            if len(data) > 4000:
                dest.write_bytes(data)
                return True
        except Exception:
            pass
    return False


def decode_mono(path, ffmpeg):
    cmd = [ffmpeg, "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    p = subprocess.run(cmd, capture_output=True, creationflags=NOWIN)
    return np.frombuffer(p.stdout, dtype=np.float32)


def smooth(x, k):
    if k <= 1 or len(x) == 0:
        return x
    xp = np.pad(x, (k // 2, k - 1 - k // 2), mode="edge")
    return np.convolve(xp, np.ones(k) / k, mode="valid")


def analyze(y):
    n = (len(y) - WIN) // HOP + 1
    if n < 400:
        return None
    win = np.hanning(WIN).astype(np.float32)
    nb = WIN // 2 + 1
    mags = np.empty((n, nb), np.float32)
    rms = np.empty(n, np.float32)
    ar = np.arange(WIN)
    for s in range(0, n, 2048):
        e = min(n, s + 2048)
        seg = y[(np.arange(s, e) * HOP)[:, None] + ar[None, :]]
        rms[s:e] = np.sqrt((seg * seg).mean(1))
        mags[s:e] = np.abs(np.fft.rfft(seg * win, axis=1))
    lm = np.log1p(mags[:, :160] * 4)
    flux = np.concatenate([[0.0], np.maximum(lm[1:] - lm[:-1], 0).sum(1)])
    env = np.maximum(flux - smooth(flux, 32), 0)
    env_n = np.clip(env / (np.percentile(env, 98) + 1e-6), 0, 1)

    x = flux - flux.mean()
    L = len(x)
    F = np.fft.rfft(x, 2 * L)
    ac = np.fft.irfft(F * np.conj(F))[:L]
    lags = np.arange(int(ENV_FPS * 60 / 190), min(int(ENV_FPS * 60 / 60), L - 2) + 1)
    bpms = 60 * ENV_FPS / lags
    sc = ac[lags] / (L - lags) * np.exp(-0.5 * (np.log2(bpms / 120) / 0.8) ** 2)
    j = int(np.argmax(sc))
    lag = float(lags[j])
    if 0 < j < len(lags) - 1:
        a, b, c = sc[j - 1], sc[j], sc[j + 1]
        den = a - 2 * b + c
        if den != 0:
            lag += 0.5 * (a - c) / den
    bpm = 60 * ENV_FPS / lag

    g = 8
    m = n // g
    db = 20 * np.log10(rms[:m * g].reshape(m, g).mean(1) + 1e-5)
    lo, hi = np.percentile(db, [8, 95])
    rel = np.clip((db - lo) / max(hi - lo, 6.0), 0, 1)
    absl = np.clip((db + 42) / 26, 0, 1)
    dens = smooth(env_n[:m * g].reshape(m, g).mean(1), 40)
    dens_n = np.clip(dens / (np.percentile(dens, 95) + 1e-6), 0, 1)
    bpm_n = clamp((bpm - 70) / 100)
    inten = 0.35 * rel + 0.2 * absl + 0.25 * dens_n + 0.2 * bpm_n
    inten = np.clip((smooth(inten, 24) - 0.12) / 0.75, 0, 1)

    edges = np.round(np.geomspace(2, 250, NB + 1)).astype(int)
    for i in range(1, len(edges)):
        edges[i] = max(edges[i], edges[i - 1] + 1)
    edges = np.minimum(edges, nb)
    mb = n // 4
    mg = mags[:mb * 4].reshape(mb, 4, nb).mean(1)
    bands = np.stack([mg[:, edges[i]:max(edges[i + 1], edges[i] + 1)].mean(1) for i in range(NB)], axis=1)
    bands = np.log1p(bands * 8) * np.linspace(0.8, 1.6, NB)[None, :]
    bands = np.clip(bands / (np.percentile(bands, 99) + 1e-6), 0, 1)
    return {"bpm": float(bpm), "env": env_n.astype(np.float16), "inten": inten.astype(np.float16),
            "bands": bands.astype(np.float16)}


def pseudo_analysis(vid, dur):
    rnd = random.Random(vid)
    bpm = rnd.uniform(78, 150)
    t = np.arange(int(dur * ENV_FPS)) / ENV_FPS
    env = np.exp(-((t * bpm / 60) % 1.0) * 6)
    ti = np.arange(int(dur * INT_FPS)) / INT_FPS
    inten = np.clip(0.5 * (0.5 + 0.5 * np.sin(2 * math.pi * ti / rnd.uniform(40, 90) + rnd.uniform(0, 6)))
                    + 0.5 * clamp((bpm - 70) / 100), 0, 1)
    tb = np.arange(int(dur * BAND_FPS)) / BAND_FPS
    shape = np.linspace(1.0, 0.35, NB)[None, :]
    bands = np.clip(shape * (0.35 + 0.5 * np.exp(-((tb * bpm / 60) % 1.0) * 3))[:, None]
                    * (0.8 + 0.4 * np.random.default_rng(1).random((len(tb), NB))), 0, 1)
    return {"bpm": float(bpm), "env": env.astype(np.float16), "inten": inten.astype(np.float16),
            "bands": bands.astype(np.float16), "fake": True}


def fetch_track(tr, ffmpeg, cookies_browser=""):
    vid = tr["id"]
    d = CACHE / vid
    d.mkdir(exist_ok=True)
    meta_f, ana_f, cover = d / "meta.json", d / "ana.npz", d / "cover.jpg"

    def find_audio():
        return next((p for p in d.glob("audio.*") if p.suffix not in (".part", ".ytdl", ".temp")), None)

    audio = find_audio()
    meta = None
    if meta_f.exists():
        try:
            meta = json.loads(meta_f.read_text(encoding="utf-8"))
        except Exception:
            meta = None
    if audio is None or meta is None:
        import yt_dlp
        opts = {"format": "bestaudio[ext=m4a]/bestaudio[acodec=opus]/bestaudio/best",
                "outtmpl": str(d / "audio.%(ext)s"),
                "quiet": True, "no_warnings": True, "noplaylist": True, "retries": 2,
                "concurrent_fragment_downloads": 4, "socket_timeout": 12}
        if ffmpeg:
            opts["ffmpeg_location"] = ffmpeg
        if cookies_browser:
            opts["cookiesfrombrowser"] = (cookies_browser,)
        with yt_dlp.YoutubeDL(opts) as y:
            info = y.extract_info(f"https://www.youtube.com/watch?v={vid}", download=True)
        audio = find_audio()
        if audio is None:
            raise RuntimeError("yt-dlp не вернул аудиофайл")
        meta = {"title": info.get("track") or tr["title"],
                "artist": info.get("artist") or info.get("creator") or tr["artist"],
                "dur": float(info.get("duration") or tr["dur"])}
        meta_f.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    if not cover.exists():
        fetch_cover(vid, cover)
    ana = None
    if ana_f.exists():
        try:
            z = np.load(ana_f)
            ana = {k: (float(z[k]) if k == "bpm" else z[k]) for k in ("bpm", "env", "inten", "bands")}
        except Exception:
            ana = None
    if ana is None and ffmpeg:
        try:
            ana = analyze(decode_mono(audio, ffmpeg))
            if ana:
                np.savez_compressed(ana_f, **ana)
        except Exception as e:
            print("analysis failed:", e)
    if ana is None:
        ana = pseudo_analysis(vid, meta["dur"])
    try:
        os.utime(d)
    except OSError:
        pass
    return {"id": vid, "path": str(audio), "cover": str(cover) if cover.exists() else None,
            "meta": meta, "ana": ana}


def prune_cache(max_mb, keep=()):
    items, total = [], 0
    for d in CACHE.iterdir():
        if not d.is_dir():
            continue
        size = sum(f.stat().st_size for f in d.iterdir() if f.is_file())
        items.append((d.stat().st_mtime, d, size))
        total += size
    for _, d, size in sorted(items, key=lambda x: x[0]):
        if total <= max_mb * 1024 * 1024:
            break
        if d.name in keep:
            continue
        shutil.rmtree(d, ignore_errors=True)
        total -= size


def make_noise_wav(path, kind="white", crackle=True, secs=4, sr=44100):
    rng = np.random.default_rng(7)
    n = secs * sr
    w = rng.standard_normal(n)
    if kind == "pink":
        X = np.fft.rfft(w)
        f = np.arange(len(X), dtype=np.float64)
        f[0] = 1
        w = np.fft.irfft(X / np.sqrt(f), n)
        w /= w.std() * 4
    else:
        w /= 4
    t = np.arange(n) / sr
    w *= 0.8 + 0.2 * np.sin(2 * np.pi * 0.6 * t)
    if crackle:
        idx = rng.integers(0, n - 400, 60)
        for i in idx:
            k = np.exp(-np.arange(300) / 40.0) * rng.uniform(0.5, 1.0) * rng.choice([-1, 1])
            w[i:i + 300] += k * rng.standard_normal(300)
    pcm = (np.clip(w, -1, 1) * 32767 * 0.9).astype(np.int16)
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(sr)
        f.writeframes(pcm.tobytes())


def fmt_time(s):
    s = max(0, int(s))
    return f"{s // 60}:{s % 60:02d}"


# ===== UI =====
from PySide6.QtCore import (Qt, QObject, Signal, QTimer, QUrl, QRectF, QPointF, QSize,
                            QVariantAnimation, QEasingCurve)
from PySide6.QtGui import (QPainter, QColor, QFont, QFontDatabase, QImage, QPixmap, QPainterPath,
                           QRadialGradient, QLinearGradient, QPen, QFontMetricsF)
from PySide6.QtWidgets import (QApplication, QWidget, QDialog, QTabWidget, QFormLayout, QVBoxLayout,
                               QHBoxLayout, QCheckBox, QSlider, QComboBox, QPushButton, QColorDialog,
                               QTableWidget, QTableWidgetItem, QHeaderView, QDoubleSpinBox, QSpinBox,
                               QLabel, QMessageBox, QLineEdit, QPlainTextEdit, QGroupBox)
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput, QSoundEffect

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
          "сентября", "октября", "ноября", "декабря"]
DAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
AL, AR_, AC, AV = (Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignRight,
                   Qt.AlignmentFlag.AlignHCenter, Qt.AlignmentFlag.AlignVCenter)


def qcol(rgb, a=255):
    return QColor(int(clamp(rgb[0], 0, 255)), int(clamp(rgb[1], 0, 255)),
                  int(clamp(rgb[2], 0, 255)), int(clamp(a, 0, 255)))


def ui_col(rgb):
    h, s, v = colorsys.rgb_to_hsv(*[c / 255 for c in rgb])
    return tuple(x * 255 for x in colorsys.hsv_to_rgb(h, max(s, 0.35), min(v, 0.82)))


def wrap_lines(text, fm, width, maxlines):
    words, lines, cur = text.split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if fm.horizontalAdvance(t) <= width or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    if len(lines) > maxlines:
        lines = lines[:maxlines - 1] + [" ".join(lines[maxlines - 1:])]
    return [fm.elidedText(l, Qt.TextElideMode.ElideRight, width) for l in lines] or [""]


def pick_font(cfg):
    fams = set(QFontDatabase.families())
    style = cfg.get("ui_style", "apple")
    if cfg.get("font"):
        prefs = [cfg["font"]]
    elif style == "winamp":
        prefs = ["Consolas", "JetBrains Mono", "Cascadia Mono", "DejaVu Sans Mono", "Courier New"]
    elif style == "old":
        prefs = ["Georgia", "Palatino", "Times New Roman", "DejaVu Serif", "Segoe UI"]
    else:
        prefs = ["SF Pro Display", "SF Pro Text", "Inter", "Segoe UI Variable Display",
                 "Segoe UI", "Helvetica Neue", "Arial"]
    for f in prefs:
        if f in fams:
            return f
    return QApplication.font().family()


# ------------------------------------------------------------------ движок: эфир, настройка, звук
class Engine(QObject):
    plReady = Signal(str)
    fetched = Signal(str, object)
    failed = Signal(str, str)
    stationsSynced = Signal(object, str)

    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        self.ffmpeg = find_ffmpeg()
        self.stations, self.scheds = [], {}
        self.server_stations = []
        self.pl_cache = {}
        try:
            self.pl_cache = json.loads(PL_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
        self.pl_lock = threading.Lock()
        self.resolving = set()
        self.freq = float(cfg["freq"])
        self.cand, self.cand_t = None, 0.0
        self.near = None
        self.locked, self.lost_t, self.lock_t = None, 0.0, 0.0
        self.counted_listen = False
        self.status = "searching"           # searching | loading | playing
        self.cur, self.want = None, None
        self.ready, self.inflight, self.bad = {}, set(), set()
        self.retry_after, self.load_deadline = 0.0, 0.0
        self.pending_seek = False
        self.track_gen = 0
        self.sig_near = self.sig_lock = self.play_fade = 0.0
        self.heat, self.pulse = 0.15, 0.0
        self.bands = np.zeros(NB, np.float32)
        self.peaks = np.zeros(NB, np.float32)
        calm = hex2rgb(cfg["calm_color"])
        self.pal = {"dom": calm, "sec": lerp_rgb(calm, (255, 255, 255), 0.2)}
        self.col_dom, self.col_sec = self.pal["dom"], self.pal["sec"]
        self.accent, self.accent2 = self.col_dom, self.col_sec
        self.cover, self.cover_gen = None, 0
        self.warm_done, self.rare_warm_t, self.freq_warm_t = {}, 0.0, 0.0
        self.last_error, self.last_error_t = "", 0.0
        self.q = 0.0

        self.audio = QAudioOutput()
        self.player = QMediaPlayer()
        self.player.setAudioOutput(self.audio)
        self.player.mediaStatusChanged.connect(self._on_status)
        self.player.errorOccurred.connect(self._on_player_error)
        self.noise = QSoundEffect()
        self.noise.setLoopCount(-2)
        self.noise.statusChanged.connect(self._noise_ready)
        self.apply_noise()

        self.fetched.connect(self._on_fetched, Qt.ConnectionType.QueuedConnection)
        self.failed.connect(self._on_failed, Qt.ConnectionType.QueuedConnection)
        self.plReady.connect(self._on_playlist, Qt.ConnectionType.QueuedConnection)
        self.stationsSynced.connect(self._on_server_stations, Qt.ConnectionType.QueuedConnection)
        self.set_stations(cfg["stations"])
        if cfg.get("use_server", True) and cfg.get("server_url"):
            self.sync_server_async()

    def set_error(self, msg):
        self.last_error = msg
        self.last_error_t = time.time()
        print("WaveRadio:", msg)

    def client(self):
        return ServerClient(self.cfg.get("server_url", ""), self.cfg.get("server_token", ""))

    def sync_server_async(self):
        url = (self.cfg.get("server_url") or "").strip()
        if not url:
            return
        tok = self.cfg.get("server_token", "")

        def worker():
            try:
                cl = ServerClient(url, tok)
                sts = cl.list_stations()
                full = []
                for s in sts:
                    try:
                        det = cl.get_station(s["id"])
                        if det:
                            full.append(det)
                    except Exception:
                        full.append(s)
                self.stationsSynced.emit(full, "")
            except Exception as ex:
                self.stationsSynced.emit(None, str(ex))

        threading.Thread(target=worker, daemon=True).start()

    def _on_server_stations(self, sts, err):
        if sts is None:
            return
        self.server_stations = sts
        self._rebuild_station_list()

    def _rebuild_station_list(self):
        local = [dict(s, is_server=False) for s in self.cfg.get("stations", [])]
        if not self.cfg.get("use_server", True) or not self.server_stations:
            self.set_stations(local)
            return
        srv = []
        srv_freqs = set()
        for s in self.server_stations:
            st = dict(s)
            st["is_server"] = True
            if not st.get("src"):
                srcs = st.get("sources") or []
                st["src"] = srcs[0] if srcs else f"srv:{st['id']}"
            srv.append(st)
            srv_freqs.add(round(float(st["freq"]), 1))
        merged = srv + [s for s in local if round(float(s["freq"]), 1) not in srv_freqs]
        self.set_stations(merged)

    # --- шум
    def apply_noise(self):
        p = BASE / f"noise_{self.cfg['noise_type']}_{int(bool(self.cfg['crackle']))}.wav"
        if not p.exists():
            make_noise_wav(p, self.cfg["noise_type"], bool(self.cfg["crackle"]))
        self.noise.stop()
        self.noise.setVolume(0.0)
        self.noise.setSource(QUrl.fromLocalFile(str(p)))
        self._noise_ready()

    def _noise_ready(self):
        if self.noise.status() == QSoundEffect.Status.Ready and not self.noise.isPlaying():
            self.noise.play()

    # --- станции и плейлисты
    def set_stations(self, stations):
        self.stations = sorted([dict(s) for s in stations], key=lambda s: float(s["freq"]))
        self.scheds = {}
        for st in self.stations:
            self._build_sched(st)
        if self.locked and station_key(self.locked) not in {station_key(s) for s in self.stations}:
            self._unlock()
        self.resolve_async()

    def _build_sched(self, st):
        sk = station_key(st)
        settings = st.get("settings") or {}
        shuf = bool(settings.get("shuffle", True))
        if st.get("tracks"):
            self.scheds[sk] = Schedule(st["tracks"], sk, shuffle=shuf)
            return
        e = self.pl_cache.get(sk) or self.pl_cache.get(st.get("src", ""))
        if e and e.get("tracks"):
            self.scheds[sk] = Schedule(e["tracks"], sk, shuffle=shuf)

    def resolve_async(self, force=False):
        lk = station_key(self.locked) if self.locked else None
        # Приоритет: текущая -> ближайшие к частоте -> частые -> остальные
        stats = self.cfg.get("station_stats", {})
        order = sorted(
            self.stations,
            key=lambda s: (
                0 if lk and station_key(s) == lk else 1,
                -stats.get(station_key(s), {}).get("plays", 0),
                abs(float(s["freq"]) - self.freq),
            ),
        )
        todo = []
        for st in order:
            if st.get("tracks"):
                continue
            sk = station_key(st)
            srcs = station_sources(st)
            if not srcs:
                continue
            e = self.pl_cache.get(sk) or self.pl_cache.get(st.get("src", ""))
            old = not e or time.time() - e.get("ts", 0) > 14 * 86400
            if (force or old) and sk not in self.resolving:
                todo.append(st)
        if todo:
            for st in todo:
                self.resolving.add(station_key(st))
            threading.Thread(target=self._pl_worker, args=(todo,), daemon=True).start()

    def _resolve_one(self, st):
        sk = station_key(st)
        try:
            settings = st.get("settings") or {}
            tracks = resolve_sources(
                station_sources(st),
                self.cfg.get("cookies_browser", ""),
                min_min=settings.get("minlen", 1),
                max_min=settings.get("maxlen", 12),
            )
            if tracks:
                with self.pl_lock:
                    self.pl_cache[sk] = {"ts": time.time(), "tracks": tracks}
                    PL_FILE.write_text(json.dumps(self.pl_cache, ensure_ascii=False), encoding="utf-8")
                self.plReady.emit(sk)
            else:
                self.set_error(f"Плейлист «{st['name']}» пуст")
        except Exception as ex:
            self.set_error(f"Плейлист «{st['name']}»: {ex}")
        finally:
            self.resolving.discard(sk)

    def _pl_worker(self, todo):
        # Параллельное разрешение плейлистов ускоряет старт в ~4 раза
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(self._resolve_one, todo))

    def _on_playlist(self, sk):
        for st in self.stations:
            if station_key(st) == sk:
                self._build_sched(st)
        if self.locked and station_key(self.locked) == sk and self.status == "loading" and not self.want:
            self._load_now()

    def now_on(self, st):
        sch = self.scheds.get(station_key(st))
        if not sch:
            return None
        i, off = sch.locate(time.time())
        tr = sch.tracks[i]
        return tr, off, sch.tracks[(i + 1) % len(sch.tracks)]

    # --- настройка
    def nearest(self, f):
        best, bd = None, 9e9
        for st in self.stations:
            d = abs(float(st["freq"]) - f)
            if d < bd:
                best, bd = st, d
        return best, bd

    def set_freq(self, f):
        self.freq = clamp(f, self.cfg["band_min"], self.cfg["band_max"])

    def _stop_player(self):
        self.track_gen += 1
        self.pending_seek = False
        self.player.stop()
        self.player.setSource(QUrl())

    def _lock(self, st):
        self._stop_player()
        self.locked, self.status, self.cur, self.want = st, "loading", None, None
        self.play_fade, self.lost_t = 0.0, 0.0
        self.lock_t, self.counted_listen = time.time(), False
        self.pal = {"dom": hex2rgb(self.cfg["calm_color"]),
                    "sec": lerp_rgb(hex2rgb(self.cfg["calm_color"]), (255, 255, 255), 0.2)}
        self._load_now()

    def _unlock(self):
        self._stop_player()
        self.locked, self.status, self.cur, self.want = None, "searching", None, None
        calm = hex2rgb(self.cfg["calm_color"])
        self.pal = {"dom": calm, "sec": lerp_rgb(calm, (255, 255, 255), 0.2)}

    def _load_now(self):
        sch = self.scheds.get(station_key(self.locked)) if self.locked else None
        if not sch:
            self.want = None
            return
        now = time.time()
        tr, off = sch.pick(now, self.bad)
        self.want = (tr, now - off)
        if tr["id"] in self.ready:
            self._start(self.ready[tr["id"]], now - off)
        else:
            self._request(tr)

    def _request(self, tr):
        vid = tr["id"]
        if vid in self.ready or vid in self.inflight:
            return
        self.inflight.add(vid)
        threading.Thread(target=self._fetch_worker, args=(tr,), daemon=True).start()

    def _fetch_worker(self, tr):
        try:
            with FETCH_SEM:
                res = fetch_track(tr, self.ffmpeg, self.cfg.get("cookies_browser", ""))
            self.fetched.emit(tr["id"], res)
        except Exception as ex:
            self.failed.emit(tr["id"], str(ex))

    def _on_fetched(self, vid, res):
        self.inflight.discard(vid)
        self.ready[vid] = res
        if len(self.ready) > 24:
            for k in list(self.ready)[:-24]:
                self.ready.pop(k, None)
        if self.status == "loading" and self.want and self.want[0]["id"] == vid and not self.cur:
            self._start(res, self.want[1])
        threading.Thread(target=prune_cache, args=(self.cfg["cache_max_mb"], set(self.ready)),
                         daemon=True).start()

    def _on_failed(self, vid, err):
        self.inflight.discard(vid)
        self.bad.add(vid)
        self.set_error(err)
        if self.locked and self.want and self.want[0]["id"] == vid:
            self.want = None
            self.retry_after = time.time() + 1.0
            sch = self.scheds.get(station_key(self.locked))
            if sch and len(self.bad) >= len(sch.tracks):
                self.bad.clear()
                self.retry_after = time.time() + 8.0

    def _start(self, res, t0):
        now = time.time()
        meta = res["meta"]
        if now - t0 > meta["dur"] - 2:
            sch = self.scheds.get(station_key(self.locked)) if self.locked else None
            if sch:
                nxt = sch.next_of(res["id"])
                self.want = (nxt, now)
                if nxt["id"] in self.ready:
                    self._start(self.ready[nxt["id"]], now)
                else:
                    self._request(nxt)
            return

        self.cur = {"id": res["id"], "title": meta["title"], "artist": meta["artist"],
                    "dur": meta["dur"], "t0": t0, "ana": res["ana"], "pref": False}
        img = QImage(res["cover"]) if res.get("cover") else QImage()
        if not img.isNull():
            img = img.convertToFormat(QImage.Format.Format_RGB888)
            w, h = img.width(), img.height()
            a = np.frombuffer(img.constBits(), np.uint8).reshape(h, img.bytesPerLine())[:, :w * 3]
            sq = autocrop_square(a.reshape(h, w, 3))
            img = QImage(sq.data, sq.shape[1], sq.shape[0], sq.shape[1] * 3,
                         QImage.Format.Format_RGB888).copy()
            small = img.scaled(48, 48, Qt.AspectRatioMode.IgnoreAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
            sa = np.frombuffer(small.constBits(), np.uint8).reshape(48, small.bytesPerLine())[:, :144]
            self.pal = palette_from_rgb(sa.reshape(48, 48, 3))
            self.cover = img
        else:
            self.cover = None
        self.cover_gen += 1

        self._stop_player()
        self.pending_seek = True
        self.load_deadline = now + 10
        gen = self.track_gen
        path = res["path"]
        QTimer.singleShot(25, lambda g=gen, p=path: self._load_source(g, p))

    def _load_source(self, gen, path):
        if gen != self.track_gen or not self.cur:
            return
        self.player.setAudioOutput(self.audio)
        self.player.setSource(QUrl.fromLocalFile(path))

    def _on_status(self, s):
        MS = QMediaPlayer.MediaStatus
        if s in (MS.LoadedMedia, MS.BufferedMedia) and self.pending_seek and self.cur:
            self.pending_seek = False
            pos = max(0.0, time.time() - self.cur["t0"])
            if pos >= 0.4:
                self.player.setPosition(int(pos * 1000))
            self.player.play()
            self.status, self.play_fade = "playing", 0.0
        elif s == MS.EndOfMedia and self.status == "playing" and self.locked:
            QTimer.singleShot(0, self._advance)
        elif s == MS.InvalidMedia and self.cur:
            self._on_failed(self.cur["id"], "плеер не смог открыть файл")
            self.cur, self.status = None, "loading"

    def _on_player_error(self, err, msg):
        if err != QMediaPlayer.Error.NoError:
            self.set_error(msg)

    def _advance(self):
        if not self.locked or not self.cur:
            return
        sch = self.scheds.get(station_key(self.locked))
        if not sch:
            return
        nxt = sch.next_of(self.cur["id"])
        now = time.time()
        self.cur, self.status, self.want = None, "loading", (nxt, now)
        if nxt["id"] in self.ready:
            self._start(self.ready[nxt["id"]], now)
        else:
            self._request(nxt)

    # --- умный прогрев станций: частые и соседние сразу, редкие — лениво
    def _warm_station(self, st, now):
        sk = station_key(st)
        sch = self.scheds.get(sk)
        if not sch:
            return False
        tr, off = sch.pick(now, self.bad)
        if tr["id"] in self.ready or tr["id"] in self.inflight:
            return False
        if off > tr["dur"] - 12:
            tr = sch.next_of(tr["id"])
        self._request(tr)
        self.warm_done[sk] = now
        return True

    def _smart_prewarm(self, now):
        if len(self.inflight) >= 2:
            return
        stats = self.cfg.get("station_stats", {})
        lk = station_key(self.locked) if self.locked else None

        # 1) Частые/любимые станции и ближайшие 2 по частоте — прогреваем каждые 12 сек по одной, если ещё не готовы
        if now - self.freq_warm_t > 6.0:
            self.freq_warm_t = now
            by_dist = sorted(self.stations, key=lambda s: abs(float(s["freq"]) - self.freq))
            priority = by_dist[:2] + [
                s for s in self.stations
                if stats.get(station_key(s), {}).get("plays", 0) >= 2
            ]
            for st in priority:
                sk = station_key(st)
                if sk == lk:
                    continue
                if now - self.warm_done.get(sk, 0) > 25 and self._warm_station(st, now):
                    return

        # 2) Редкие станции — прогреваем по одной раз в 25 секунд в фоне, чтобы не забивать канал
        if now - self.rare_warm_t > 25.0 and len(self.inflight) == 0:
            self.rare_warm_t = now
            for st in self.stations:
                sk = station_key(st)
                if sk == lk:
                    continue
                if now - self.warm_done.get(sk, 0) > 90 and self._warm_station(st, now):
                    return

    # --- такт
    def tick(self, dt):
        cfg, now = self.cfg, time.time()
        lw = max(0.05, float(cfg["lock_width"]))
        st, dist = self.nearest(self.freq)
        self.near = st
        tgt = clamp((1 - dist / lw) * 1.6) if st else 0.0
        self.sig_near += (tgt - self.sig_near) * min(1, dt * 14)

        if st is not None and dist < lw * 0.7:
            if not self.locked or station_key(self.locked) != station_key(st):
                if self.cand is None or station_key(self.cand) != station_key(st):
                    self.cand, self.cand_t = st, now
                elif now - self.cand_t > float(cfg["dwell"]):
                    self._lock(st)
        else:
            self.cand = None

        if self.locked:
            d = abs(float(self.locked["freq"]) - self.freq)
            self.sig_lock += (clamp((1 - d / lw) * 1.6) - self.sig_lock) * min(1, dt * 14)
            if d > lw * 1.05:
                self.lost_t = self.lost_t or now
                if now - self.lost_t > 0.4:
                    self._unlock()
            else:
                self.lost_t = 0.0
                if not self.counted_listen and self.status == "playing" and now - self.lock_t > 6.0:
                    self.counted_listen = True
                    sk = station_key(self.locked)
                    stats = cfg.setdefault("station_stats", {})
                    rec = stats.get(sk, {"plays": 0, "last": 0})
                    rec["plays"] = int(rec.get("plays", 0)) + 1
                    rec["last"] = now
                    stats[sk] = rec
        else:
            self.sig_lock *= max(0.0, 1 - dt * 10)

        if (self.status == "playing" and self.cur and not self.pending_seek
                and now - self.cur["t0"] < self.cur["dur"] - 2.0
                and self.player.playbackState() == QMediaPlayer.PlaybackState.StoppedState
                and self.player.mediaStatus() in (QMediaPlayer.MediaStatus.LoadedMedia,
                                                  QMediaPlayer.MediaStatus.BufferedMedia)):
            self.player.play()

        # подгрузка следующего трека активной станции + умный прогрев остальных FM
        if self.status == "playing" and self.cur and not self.cur["pref"]:
            if self.cur["dur"] - (now - self.cur["t0"]) < 50:
                self.cur["pref"] = True
                sch = self.scheds.get(station_key(self.locked)) if self.locked else None
                if sch:
                    self._request(sch.next_of(self.cur["id"]))
        self._smart_prewarm(now)

        if self.status == "loading" and self.locked:
            if self.want is None and now >= self.retry_after:
                self._load_now()
            if self.pending_seek and now > self.load_deadline:
                if self.cur:
                    self._on_failed(self.cur["id"], "таймаут открытия файла")
                self.pending_seek, self.cur = False, None

        # звук
        if self.status == "playing":
            self.play_fade = min(1.0, self.play_fade + dt / 1.2)
        q = self.sig_lock * self.play_fade if self.status == "playing" else 0.0
        vol = 0.0 if cfg["muted"] else clamp(cfg["volume"])
        v = vol * vol
        self.audio.setVolume(float(v * q ** 1.2))
        jit = 1.0 + (random.random() - 0.5) * 0.4 * (1 - q)
        if random.random() < 0.02 * (1 - q):
            jit *= 0.3
        self.noise.setVolume(float(clamp(v * float(cfg["noise_volume"]) * (1 - q) ** 1.3 * jit)))
        self.q = q

        # цвет и пульс
        th, rp, tb = 0.12, 0.0, np.zeros(NB, np.float32)
        if self.status == "playing" and self.cur:
            pos = now - self.cur["t0"] + cfg["sync_ms"] / 1000.0
            a = self.cur["ana"]
            ii = int(clamp(pos * INT_FPS, 0, len(a["inten"]) - 1))
            th = float(a["inten"][ii])
            rp = float(a["env"][int(clamp(pos * ENV_FPS, 0, len(a["env"]) - 1))]) * q
            tb = a["bands"][int(clamp(pos * BAND_FPS, 0, len(a["bands"]) - 1))].astype(np.float32) * q
        self.heat += (th - self.heat) * min(1, dt * 2.2)
        self.pulse = max(rp, self.pulse * math.exp(-dt * 8))
        self.bands = np.maximum(tb, self.bands * math.exp(-dt * 6))
        self.peaks = np.maximum(self.bands, self.peaks - dt * 0.45)
        k = min(1, dt * 2.5)
        self.col_dom = lerp_rgb(self.col_dom, self.pal["dom"], k)
        self.col_sec = lerp_rgb(self.col_sec, self.pal["sec"], k)
        calm, hot = hex2rgb(cfg["calm_color"]), hex2rgb(cfg["hot_color"])
        hc, hc2 = heat_color(self.heat, calm, hot), heat_color(clamp(self.heat - 0.25), calm, hot)
        mode, bi = cfg["color_mode"], float(cfg["bpm_influence"])
        if mode == "cover":
            self.accent, self.accent2 = self.col_dom, self.col_sec
        elif mode == "bpm":
            self.accent, self.accent2 = hc, hc2
        else:
            self.accent, self.accent2 = lerp_rgb(self.col_dom, hc, bi), lerp_rgb(self.col_sec, hc2, bi)

    def shutdown(self):
        self._stop_player()
        self.noise.stop()


# ------------------------------------------------------------------ окно
class Window(QWidget):
    def __init__(self, eng, cfg):
        super().__init__()
        self.eng, self.cfg = eng, cfg
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(980, 640)
        self.resize(1080, 700)
        self.setWindowTitle("Эфир")
        self.fam = pick_font(cfg)
        self.hits, self.hover, self.drag = [], None, None
        self.sb_scroll, self.sb_rect = 0.0, QRectF()
        self.cache, self.cur_cov, self.prev_cov, self.cgen, self.fade = {}, None, None, -1, 1.0
        self.rng = np.random.default_rng()
        self.settings = None
        self.anim = QVariantAnimation(self)
        self.anim.valueChanged.connect(lambda v: self.eng.set_freq(float(v)))
        self.last = time.time()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.on_tick)
        self.timer.start(33)
        if cfg["car_mode"]:
            self.showFullScreen()

    def style(self):
        return self.cfg.get("ui_style", "apple")

    def cycle_style(self):
        order = ["apple", "winamp", "old"]
        cur = self.style()
        nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else "apple"
        self.cfg["ui_style"] = nxt
        self.apply_cfg("ui_style")

    # --- управление
    def on_tick(self):
        now = time.time()
        dt = min(0.1, now - self.last)
        self.last = now
        self.eng.tick(dt)
        if self.eng.cover_gen != self.cgen:
            self.prev_cov, self.cur_cov = self.cur_cov, (self.eng.cover_gen, self.eng.cover)
            self.cgen, self.fade = self.eng.cover_gen, 0.0
        self.fade = min(1.0, self.fade + dt / 0.9)
        self.update()

    def tune_to(self, f):
        a = self.anim
        a.stop()
        a.setStartValue(float(self.eng.freq))
        a.setEndValue(float(f))
        a.setDuration(int(250 + 650 * min(1.0, abs(f - self.eng.freq) / 12)))
        a.setEasingCurve(QEasingCurve.Type.InOutCubic)
        a.start()

    def nudge(self, delta):
        self.anim.stop()
        step = float(self.cfg["step"])
        self.eng.set_freq(round((self.eng.freq + delta) / step) * step)

    def seek(self, direction):
        sts = self.eng.stations
        if not sts:
            return
        f = self.eng.freq
        if direction > 0:
            c = [s for s in sts if float(s["freq"]) > f + 0.05] or [sts[0]]
        else:
            c = [s for s in reversed(sts) if float(s["freq"]) < f - 0.05] or [sts[-1]]
        self.tune_to(c[0]["freq"])

    def toggle_mute(self):
        self.cfg["muted"] = not self.cfg["muted"]

    def toggle_full(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    def toggle_car(self):
        self.cfg["car_mode"] = not self.cfg["car_mode"]
        self.showFullScreen() if self.cfg["car_mode"] else self.showNormal()

    def open_settings(self, tab_idx=None):
        if self.settings is None or not self.settings.isVisible():
            self.settings = Settings(self)
        if tab_idx is not None:
            self.settings.tabs.setCurrentIndex(tab_idx)
        self.settings.show()
        self.settings.raise_()

    def apply_cfg(self, key=None):
        if key in ("noise_type", "crackle"):
            self.eng.apply_noise()
        if key in ("font", "ui_style"):
            self.fam = pick_font(self.cfg)
        if key in ("blur_amount", "blur_bg"):
            self.cache.clear()
        save_config(self.cfg)
        self.update()

    def closeEvent(self, e):
        self.cfg["freq"] = round(self.eng.freq, 2)
        save_config(self.cfg)
        self.eng.shutdown()
        super().closeEvent(e)

    # --- мышь и клавиши
    def hit_at(self, pos):
        for name, rect, data in reversed(self.hits):
            if rect.contains(pos):
                return name, data
        return None, None

    def edges_at(self, pos):
        if self.isFullScreen():
            return Qt.Edge(0)
        m, e = 8, Qt.Edge(0)
        if pos.x() < m: e |= Qt.Edge.LeftEdge
        if pos.x() > self.width() - m: e |= Qt.Edge.RightEdge
        if pos.y() < m: e |= Qt.Edge.TopEdge
        if pos.y() > self.height() - m: e |= Qt.Edge.BottomEdge
        return e

    def mousePressEvent(self, ev):
        if ev.button() != Qt.MouseButton.LeftButton:
            return
        pos = ev.position()
        ed = self.edges_at(pos)
        if ed:
            self.windowHandle().startSystemResize(ed)
            return
        name, data = self.hit_at(pos)
        if name == "close": self.close()
        elif name == "min": self.showMinimized()
        elif name == "max": self.toggle_full()
        elif name == "drag":
            if not self.isFullScreen():
                self.windowHandle().startSystemMove()
        elif name == "station": self.tune_to(data)
        elif name == "seek": self.seek(data)
        elif name == "mute": self.toggle_mute()
        elif name == "car": self.toggle_car()
        elif name == "theme": self.cycle_style()
        elif name == "account": self.open_settings(2)
        elif name == "settings": self.open_settings()
        elif name == "vol":
            self.drag = ("vol", data)
            self.set_vol(pos.x(), data)
        elif name == "dial":
            self.drag = ("dial", data)
            self.anim.stop()
            self.set_dial(pos.x(), data)

    def mouseDoubleClickEvent(self, ev):
        if self.hit_at(ev.position())[0] == "drag":
            self.toggle_full()

    def set_vol(self, x, rect):
        self.cfg["volume"] = clamp((x - rect.left()) / rect.width())
        self.cfg["muted"] = False

    def set_dial(self, x, rect):
        c = self.cfg
        f = c["band_min"] + (x - rect.left()) / rect.width() * (c["band_max"] - c["band_min"])
        step = float(c["step"])
        self.eng.set_freq(round(f / step) * step)

    def mouseMoveEvent(self, ev):
        pos = ev.position()
        if self.drag:
            kind, rect = self.drag
            (self.set_vol if kind == "vol" else self.set_dial)(pos.x(), rect)
            return
        ed = self.edges_at(pos)
        if ed:
            horiz = bool(ed & (Qt.Edge.LeftEdge | Qt.Edge.RightEdge))
            vert = bool(ed & (Qt.Edge.TopEdge | Qt.Edge.BottomEdge))
            diag = (bool(ed & Qt.Edge.LeftEdge) == bool(ed & Qt.Edge.TopEdge))
            self.setCursor(Qt.CursorShape.SizeFDiagCursor if (horiz and vert and diag) else
                           Qt.CursorShape.SizeBDiagCursor if (horiz and vert) else
                           Qt.CursorShape.SizeHorCursor if horiz else Qt.CursorShape.SizeVerCursor)
            return
        name, data = self.hit_at(pos)
        self.hover = (name, data)
        clickable = name not in (None, "drag")
        self.setCursor(Qt.CursorShape.PointingHandCursor if clickable else Qt.CursorShape.ArrowCursor)

    def mouseReleaseEvent(self, ev):
        self.drag = None

    def wheelEvent(self, ev):
        d = ev.angleDelta().y() / 120.0
        if self.sb_rect.contains(ev.position()) and not self.cfg["car_mode"]:
            self.sb_scroll = max(0.0, self.sb_scroll - d * 40)
        else:
            self.nudge(d * float(self.cfg["step"]) * (10 if ev.modifiers() & Qt.KeyboardModifier.ControlModifier else 1))

    def keyPressEvent(self, ev):
        k, sh = ev.key(), bool(ev.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        st = float(self.cfg["step"])
        if k == Qt.Key.Key_Left: self.nudge(-1.0 if sh else -st)
        elif k == Qt.Key.Key_Right: self.nudge(1.0 if sh else st)
        elif k in (Qt.Key.Key_Up, Qt.Key.Key_PageUp): self.seek(1)
        elif k in (Qt.Key.Key_Down, Qt.Key.Key_PageDown): self.seek(-1)
        elif k == Qt.Key.Key_M: self.toggle_mute()
        elif k == Qt.Key.Key_C: self.toggle_car()
        elif k == Qt.Key.Key_T: self.cycle_style()
        elif k in (Qt.Key.Key_F, Qt.Key.Key_F11): self.toggle_full()
        elif k == Qt.Key.Key_S: self.open_settings()
        elif k in (Qt.Key.Key_Plus, Qt.Key.Key_Equal): self.cfg["volume"] = clamp(self.cfg["volume"] + 0.05)
        elif k == Qt.Key.Key_Minus: self.cfg["volume"] = clamp(self.cfg["volume"] - 0.05)
        elif k == Qt.Key.Key_Escape:
            if self.cfg["car_mode"]: self.toggle_car()
            elif self.isFullScreen(): self.showNormal()

    # --- рисование: утилиты
    def mkfont(self, px, weight=QFont.Weight.Normal, spacing=0.0):
        f = QFont(self.fam)
        f.setPixelSize(int(px))
        f.setWeight(weight)
        if spacing:
            f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
        return f

    def text(self, p, s, rect, px, color, weight=QFont.Weight.Normal, align=AL, elide=True, spacing=0.0):
        f = self.mkfont(px, weight, spacing)
        p.setFont(f)
        p.setPen(color)
        if elide:
            s = QFontMetricsF(f).elidedText(s, Qt.TextElideMode.ElideRight, rect.width())
        flags = (int(align.value | AV.value) if not isinstance(align, int) else align) | int(Qt.TextFlag.TextSingleLine.value)
        p.drawText(rect.adjusted(0, 1, 0, 1), flags, s)

    def wtext(self, p, s, rect, px, color, weight, maxlines, lh=1.18):
        f = self.mkfont(px, weight)
        fm = QFontMetricsF(f)
        lines = wrap_lines(s, fm, rect.width(), maxlines)
        p.setFont(f)
        p.setPen(color)
        step = px * lh
        for i, l in enumerate(lines):
            p.drawText(QRectF(rect.left(), rect.top() + i * step + 1, rect.width(), step),
                       int(AL.value | AV.value | Qt.TextFlag.TextSingleLine.value), l)
        return step * len(lines)

    def fit(self, s, width, maxpx, minpx, weight, maxlines):
        px = maxpx
        while px > minpx:
            fm = QFontMetricsF(self.mkfont(px, weight))
            ls = []
            words, cur = s.split(), ""
            for w in words:
                t = (cur + " " + w).strip()
                if fm.horizontalAdvance(t) <= width or not cur:
                    cur = t
                else:
                    ls.append(cur)
                    cur = w
            ls.append(cur)
            if len(ls) <= maxlines and all(fm.horizontalAdvance(l) <= width for l in ls):
                return px
            px -= 2
        return minpx

    def hit(self, name, rect, data=None):
        self.hits.append((name, rect, data))

    def bevel_rect(self, p, r, fill, hi=QColor(92, 96, 114), lo=QColor(12, 13, 18), sunken=False):
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill)
        p.drawRect(r)
        tl, br = (lo, hi) if sunken else (hi, lo)
        p.setPen(QPen(tl, 1.5))
        p.drawLine(r.topLeft(), r.topRight())
        p.drawLine(r.topLeft(), r.bottomLeft())
        p.setPen(QPen(br, 1.5))
        p.drawLine(r.bottomLeft(), r.bottomRight())
        p.drawLine(r.topRight(), r.bottomRight())

    def pill(self, p, name, rect, label=None, icon=None, on=False, data=None, px=14, dot=None):
        st = self.style()
        hov = self.hover and self.hover[0] == name and (name != "seek" or self.hover[1] == data)
        if st == "winamp":
            fill = QColor(42, 62, 110) if on else (QColor(68, 72, 86) if hov else QColor(50, 53, 64))
            self.bevel_rect(p, rect, fill, sunken=on)
            col = QColor(0, 255, 102) if on else QColor(220, 224, 235)
        elif st == "old":
            p.setPen(QPen(QColor(184, 134, 66, 150), 1))
            fill = QColor(180, 110, 35, 210) if on else QColor(56, 42, 28, 220 if hov else 185)
            p.setBrush(fill)
            p.drawRoundedRect(rect, 8, 8)
            col = QColor(255, 226, 170)
        else:
            p.setPen(Qt.PenStyle.NoPen)
            base = 60 if on else (34 if hov else 20)
            p.setBrush(qcol(ui_col(self.eng.accent), 215) if on else QColor(255, 255, 255, base))
            p.drawRoundedRect(rect, rect.height() / 2.5, rect.height() / 2.5)
            col = QColor(255, 255, 255, 235)
        c = rect.center()
        if label:
            if dot is not None:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(dot)
                p.drawEllipse(QPointF(rect.left() + 14, c.y()), 3.5, 3.5)
                self.text(p, label, rect.adjusted(14, 0, -4, 0), px, col, QFont.Weight.DemiBold, AC, elide=True)
            else:
                self.text(p, label, rect, px, col, QFont.Weight.DemiBold, AC, elide=False)
        if icon:
            self.icon(p, icon, c, rect.height() * 0.32, col)
        self.hit(name, rect, data)

    def icon(self, p, kind, c, r, col):
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        if kind in ("prev", "next"):
            s = -1 if kind == "prev" else 1
            for dx in (-r * 0.55, r * 0.55):
                path = QPainterPath()
                x = c.x() + dx
                path.moveTo(x + s * r * 0.55, c.y())
                path.lineTo(x - s * r * 0.45, c.y() - r * 0.75)
                path.lineTo(x - s * r * 0.45, c.y() + r * 0.75)
                path.closeSubpath()
                p.drawPath(path)
        elif kind in ("speaker", "muted"):
            path = QPainterPath()
            path.moveTo(c.x() - r, c.y() - r * 0.4)
            path.lineTo(c.x() - r * 0.45, c.y() - r * 0.4)
            path.lineTo(c.x() + r * 0.15, c.y() - r * 0.95)
            path.lineTo(c.x() + r * 0.15, c.y() + r * 0.95)
            path.lineTo(c.x() - r * 0.45, c.y() + r * 0.4)
            path.lineTo(c.x() - r, c.y() + r * 0.4)
            path.closeSubpath()
            p.drawPath(path)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(col, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            if kind == "speaker":
                p.drawArc(QRectF(c.x() - r * 0.2, c.y() - r * 0.6, r * 1.1, r * 1.2), -50 * 16, 100 * 16)
            else:
                p.drawLine(QPointF(c.x() + r * 0.45, c.y() - r * 0.5), QPointF(c.x() + r * 1.15, c.y() + r * 0.5))
                p.drawLine(QPointF(c.x() + r * 0.45, c.y() + r * 0.5), QPointF(c.x() + r * 1.15, c.y() - r * 0.5))
        elif kind == "gear":
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(col, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.translate(c)
            for _ in range(8):
                p.drawLine(QPointF(r * 0.72, 0), QPointF(r * 1.0, 0))
                p.rotate(45)
            p.drawEllipse(QPointF(0, 0), r * 0.62, r * 0.62)
            p.drawEllipse(QPointF(0, 0), r * 0.22, r * 0.22)
        p.restore()

    def panel(self, p, r, radius=16, alpha=16):
        st = self.style()
        if st == "winamp":
            self.bevel_rect(p, r, QColor(24, 26, 33), sunken=True)
        elif st == "old":
            p.setPen(QPen(QColor(168, 120, 62, 110), 1.2))
            p.setBrush(QColor(22, 16, 11, 210))
            p.drawRoundedRect(r, 10, 10)
        else:
            p.setPen(QPen(QColor(255, 255, 255, 18), 1))
            p.setBrush(QColor(255, 255, 255, alpha))
            p.drawRoundedRect(r, radius, radius)

    def cover_pix(self, gen, img, side):
        dpr = self.devicePixelRatioF()
        key = ("c", gen, side, dpr)
        if key not in self.cache:
            if len(self.cache) > 16:
                self.cache.clear()
            pm = QPixmap.fromImage(img).scaled(int(side * dpr), int(side * dpr),
                                               Qt.AspectRatioMode.IgnoreAspectRatio,
                                               Qt.TransformationMode.SmoothTransformation)
            pm.setDevicePixelRatio(dpr)
            self.cache[key] = pm
        return self.cache[key]

    def bg_pix(self, gen, img, w, h):
        blur = int(self.cfg["blur_amount"])
        dpr = self.devicePixelRatioF()
        key = ("b", gen, w, h, blur, dpr)
        if key not in self.cache:
            if len(self.cache) > 16:
                self.cache.clear()
            sn = int(8 + (100 - blur) * 0.5)
            s1 = img.scaled(sn, sn, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            s2 = s1.scaled(sn * 6, sn * 6, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            big = s2.scaled(QSize(int(w * dpr), int(h * dpr)), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                            Qt.TransformationMode.SmoothTransformation)
            x, y = (big.width() - int(w * dpr)) // 2, (big.height() - int(h * dpr)) // 2
            pm = QPixmap.fromImage(big.copy(x, y, int(w * dpr), int(h * dpr)))
            pm.setDevicePixelRatio(dpr)
            self.cache[key] = pm
        return self.cache[key]

    # --- рисование: сцена
    def paintEvent(self, ev):
        c = self.cfg
        st = self.style()
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing |
                         QPainter.RenderHint.SmoothPixmapTransform)
        self.hits = []
        W, H = self.width(), self.height()
        full = self.isFullScreen()
        m = 0 if full else 14
        body = QRectF(m, m, W - 2 * m, H - 2 * m)
        rad = 0 if full else (4 if st == "winamp" else 10 if st == "old" else 18)
        if m:
            p.setPen(Qt.PenStyle.NoPen)
            for i in range(m, 0, -1):
                p.setBrush(QColor(0, 0, 0, 5))
                p.drawRoundedRect(body.adjusted(-i, -i + 4, i, i + 4), rad + i, rad + i)
        clip = QPainterPath()
        clip.addRoundedRect(body, rad, rad)
        p.setClipPath(clip)
        self.draw_bg(p, body)
        if c["car_mode"]:
            self.draw_car(p, body)
        else:
            self.draw_main(p, body)
        p.setClipping(False)
        border_col = (QColor(92, 96, 114, 220) if st == "winamp"
                      else QColor(184, 134, 66, 140) if st == "old"
                      else QColor(255, 255, 255, 38))
        p.setPen(QPen(border_col, 1.5 if st != "apple" else 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(body.adjusted(.5, .5, -.5, -.5), rad, rad)
        p.end()

    def pulse_v(self):
        return self.eng.pulse * float(self.cfg["pulse_strength"]) if self.cfg["pulse"] else 0.0

    def draw_bg(self, p, body):
        e, c = self.eng, self.cfg
        st = self.style()
        pv = self.pulse_v()
        if st == "winamp":
            g = QLinearGradient(body.topLeft(), body.bottomLeft())
            g.setColorAt(0, QColor(42, 45, 56))
            g.setColorAt(1, QColor(24, 26, 32))
            p.fillRect(body, g)
            return
        if st == "old":
            g = QLinearGradient(body.topLeft(), body.bottomLeft())
            g.setColorAt(0, QColor(46, 31, 20))
            g.setColorAt(0.5, QColor(32, 22, 15))
            g.setColorAt(1, QColor(22, 15, 10))
            p.fillRect(body, g)
            rg = QRadialGradient(QPointF(body.center().x(), body.top() + body.height() * 0.35), body.width() * 0.65)
            rg.setColorAt(0, QColor(255, 165, 55, int(38 + 25 * pv)))
            rg.setColorAt(1, QColor(255, 140, 30, 0))
            p.fillRect(body, rg)
            return

        h, s, v = colorsys.rgb_to_hsv(*[x / 255 for x in e.accent])
        p.fillRect(body, QColor.fromHsvF(h, 0.55 * min(1, s + 0.2), 0.08 + 0.02 * pv))
        if c["blur_bg"]:
            op = (1 - float(c["bg_dim"])) * 0.85
            w, hh = int(body.width()), int(body.height())
            if self.prev_cov and self.prev_cov[1] is not None and self.fade < 1:
                p.setOpacity(op)
                p.drawPixmap(body.topLeft(), self.bg_pix(self.prev_cov[0], self.prev_cov[1], w, hh))
            if self.cur_cov and self.cur_cov[1] is not None:
                a = e.status == "playing"
                p.setOpacity(op * (self.fade if self.prev_cov else 1.0) * (1.0 if a else 0.0))
                p.drawPixmap(body.topLeft(), self.bg_pix(self.cur_cov[0], self.cur_cov[1], w, hh))
            p.setOpacity(1.0)
        for (cx, cy, rr, col) in ((0.25, 0.3, 0.7, e.accent), (0.85, 0.95, 0.6, e.accent2)):
            g = QRadialGradient(QPointF(body.left() + body.width() * cx, body.top() + body.height() * cy),
                                body.width() * rr)
            g.setColorAt(0, qcol(col, 78 + 70 * pv))
            g.setColorAt(1, qcol(col, 0))
            p.fillRect(body, g)

    def lights(self, p, body):
        L, T = body.left(), body.top()
        st = self.style()
        if st == "winamp":
            bar = QRectF(L + 4, T + 4, body.width() - 8, 28)
            g = QLinearGradient(bar.topLeft(), bar.bottomLeft())
            g.setColorAt(0, QColor(34, 52, 108))
            g.setColorAt(1, QColor(20, 32, 68))
            self.bevel_rect(p, bar, g)
            self.text(p, "WAVEAMP // ЭФИР FM", QRectF(bar.left() + 10, bar.top(), 260, 28), 12,
                      QColor(225, 232, 248), QFont.Weight.Bold)
            for idx, (sym, name) in enumerate((("×", "close"), ("□", "max"), ("_", "min"))):
                r = QRectF(bar.right() - 24 - idx * 24, bar.top() + 4, 20, 20)
                hov = self.hover and self.hover[0] == name
                self.bevel_rect(p, r, QColor(80, 84, 102) if hov else QColor(56, 60, 74))
                self.text(p, sym, r, 12, QColor(235, 240, 250), QFont.Weight.Bold, AC, False)
                self.hit(name, r)
            return
        x, y = L + 22, T + 24
        for i, (col, name) in enumerate((((255, 95, 87), "close"), ((254, 188, 46), "min"), ((40, 200, 64), "max"))):
            r = QRectF(x + i * 20 - 7, y - 7, 14, 14)
            p.setPen(Qt.PenStyle.NoPen)
            hov = self.hover and self.hover[0] == name
            p.setBrush(qcol(col, 255 if self.isActiveWindow() or hov else 120))
            p.drawEllipse(r)
            self.hit(name, r.adjusted(-3, -3, 3, 3))
        if st == "old":
            self.text(p, "ЭФИР • ЛАМПОВЫЙ ПРИЁМНИК", QRectF(L + 84, T + 12, 320, 24), 12,
                      QColor(218, 174, 110, 180), QFont.Weight.DemiBold, AL, False, spacing=1.5)

    def draw_top_badges(self, p, r):
        e, c = self.eng, self.cfg
        style_names = {"apple": "Стиль: Apple", "winamp": "Стиль: Winamp", "old": "Стиль: Retro FM"}
        s_lbl = style_names.get(self.style(), "Стиль")
        user = c.get("server_user") or ""
        u_lbl = f"@{user}" if user else "Локально"
        dot = QColor(76, 217, 100) if user else QColor(170, 175, 190, 160)
        w1, w2 = 118, 112
        y = r.top()
        self.pill(p, "theme", QRectF(r.right() - w1 - w2 - 8, y, w1, 24), label=s_lbl, px=11)
        self.pill(p, "account", QRectF(r.right() - w2, y, w2, 24), label=u_lbl, px=11, dot=dot)
        if e.last_error and time.time() - e.last_error_t < 7.0:
            self.text(p, f"! {e.last_error}", QRectF(r.left() + 72, y, r.width() - w1 - w2 - 96, 24),
                      11, QColor(255, 130, 120, 230), QFont.Weight.Medium)

    def draw_main(self, p, body):
        L, T, R, B = body.left(), body.top(), body.right(), body.bottom()
        self.hit("drag", QRectF(L, T, body.width(), 44))
        self.lights(p, body)
        if self.style() != "winamp":
            self.draw_top_badges(p, QRectF(L + 16, T + 12, body.width() - 32, 24))
        else:
            self.draw_top_badges(p, QRectF(L + 16, T + 36, body.width() - 32, 24))

        top_off = 66 if self.style() == "winamp" else 52
        sbw = clamp(body.width() * 0.24, 210, 255)
        sb = QRectF(L + 12, T + top_off, sbw, body.height() - top_off - 12)
        self.draw_sidebar(p, sb)
        mx = sb.right() + 20
        mw = R - 24 - mx
        dial = QRectF(mx, B - 192, mw, 178)
        self.draw_dial(p, dial)
        self.draw_now(p, QRectF(mx, T + top_off, mw, dial.top() - T - top_off - 14))

    # --- боковой список станций
    def draw_sidebar(self, p, r):
        e = self.eng
        st_mode = self.style()
        self.sb_rect = r
        self.panel(p, r, 14, 14)
        p.save()
        p.setClipRect(r, Qt.ClipOperation.IntersectClip)
        hdr_col = (QColor(0, 255, 102, 200) if st_mode == "winamp"
                   else QColor(235, 185, 115, 200) if st_mode == "old"
                   else QColor(255, 255, 255, 120))
        self.text(p, "PLAYLIST // СТАНЦИИ" if st_mode == "winamp" else "Станции",
                  QRectF(r.left() + 16, r.top() + 8, r.width() - 32, 26), 12 if st_mode == "winamp" else 13,
                  hdr_col, QFont.Weight.DemiBold)
        rh = 58
        top = r.top() + 38
        self.sb_scroll = clamp(self.sb_scroll, 0, max(0, len(e.stations) * rh - (r.height() - 44)))
        acc = (QColor(22, 62, 130) if st_mode == "winamp"
               else QColor(175, 105, 30, 215) if st_mode == "old"
               else qcol(ui_col(e.accent), 225))
        for i, st in enumerate(e.stations):
            row = QRectF(r.left() + 8, top + i * rh - self.sb_scroll, r.width() - 16, rh - 4)
            if row.bottom() < r.top() + 34 or row.top() > r.bottom():
                continue
            active = e.locked is not None and station_key(e.locked) == station_key(st) and e.status != "searching"
            hov = self.hover and self.hover[0] == "station" and abs(self.hover[1] - float(st["freq"])) < 1e-6
            if active or hov:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(acc if active else QColor(255, 255, 255, 22))
                p.drawRoundedRect(row, 4 if st_mode == "winamp" else 10, 4 if st_mode == "winamp" else 10)
            freq_col = (QColor(0, 255, 102) if st_mode == "winamp"
                        else QColor(255, 210, 130) if st_mode == "old"
                        else QColor(255, 255, 255))
            name_col = (QColor(255, 255, 255) if active else
                        (QColor(0, 235, 95) if st_mode == "winamp" else QColor(255, 240, 220, 230)))
            self.text(p, f"{float(st['freq']):.1f}", QRectF(row.left() + 12, row.top() + 6, 52, 24), 16,
                      freq_col, QFont.Weight.DemiBold)
            if st.get("is_server"):
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(76, 217, 100, 220))
                p.drawEllipse(QPointF(row.left() + 6, row.top() + 18), 2.5, 2.5)
            name_w = row.width() - (100 if active else 78)
            self.text(p, st["name"], QRectF(row.left() + 66, row.top() + 6, name_w, 24), 14,
                      name_col, QFont.Weight.Medium)
            sub = "Ищем эфир"
            if active and e.cur and e.status == "playing":
                sub = f"{e.cur['artist']}  {e.cur['title']}".strip()
            else:
                n = e.now_on(st)
                if n:
                    sub = f"{n[0]['artist']}  {n[0]['title']}".strip()
            sub_col = (QColor(160, 220, 180, 175) if st_mode == "winamp"
                       else QColor(225, 185, 130, 165 if active else 110) if st_mode == "old"
                       else QColor(255, 255, 255, 170 if active else 110))
            self.text(p, sub, QRectF(row.left() + 66, row.top() + 29, row.width() - 78, 20), 12, sub_col)
            if active and e.status == "playing":
                for k in range(3):
                    hgt = 4 + 12 * float(e.bands[(k * 6) % NB]) + 2
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(freq_col)
                    p.drawRoundedRect(QRectF(row.right() - 26 + k * 6, row.top() + 22 - hgt / 2, 3.5, hgt), 1.7, 1.7)
            self.hit("station", row, float(st["freq"]))
        p.restore()

    # --- центральная часть
    def clock_texts(self):
        t = time.localtime()
        if self.cfg["clock_24h"]:
            s = time.strftime("%H:%M" + (":%S" if self.cfg["show_seconds"] else ""), t)
        else:
            s = time.strftime("%I:%M" + (":%S" if self.cfg["show_seconds"] else "") + " %p", t).lstrip("0")
        return s, f"{DAYS[t.tm_wday]}, {t.tm_mday} {MONTHS[t.tm_mon - 1]}"

    def draw_now(self, p, r):
        e = self.eng
        st_mode = self.style()
        tm, date = self.clock_texts()
        tm_col = (QColor(0, 255, 102) if st_mode == "winamp"
                  else QColor(255, 214, 140) if st_mode == "old"
                  else QColor(255, 255, 255, 240))
        sub_col = (QColor(0, 200, 85, 170) if st_mode == "winamp"
                   else QColor(220, 175, 115, 160) if st_mode == "old"
                   else QColor(255, 255, 255, 130))
        self.text(p, tm, QRectF(r.right() - 260, r.top(), 260, 40), 34, tm_col, QFont.Weight.Light, AR_)
        self.text(p, date, QRectF(r.right() - 260, r.top() + 38, 260, 20), 13, sub_col, QFont.Weight.Normal, AR_)
        st = e.locked if e.status != "searching" else None
        self.text(p, st["name"] if st else "Нет сигнала", QRectF(r.left(), r.top() + 2, r.width() - 280, 32), 24,
                  tm_col if st_mode != "apple" else QColor(255, 255, 255, 245), QFont.Weight.DemiBold)
        owner = f" • @{st['owner']}" if (st and st.get("owner")) else ""
        self.text(p, f"FM {e.freq:.1f} МГц{owner}", QRectF(r.left(), r.top() + 36, r.width() - 280, 20), 13, sub_col)
        area = QRectF(r.left(), r.top() + 72, r.width(), r.height() - 72)
        side = min(area.height(), area.width() * 0.42)
        cov = QRectF(area.left(), area.top() + (area.height() - side) / 2, side, side)
        self.draw_cover(p, cov)
        tx = cov.right() + 28
        self.draw_info(p, QRectF(tx, area.top(), area.right() - tx, area.height()), big=False)

    def draw_cover(self, p, rect):
        e = self.eng
        st_mode = self.style()
        pv = self.pulse_v()
        sc = 1 + 0.03 * pv
        base = int(rect.width())
        c = rect.center()
        rect = QRectF(0, 0, rect.width() * sc, rect.height() * sc)
        rect.moveCenter(c)
        if st_mode == "apple":
            g = QRadialGradient(c, rect.width() * 0.85)
            g.setColorAt(0, qcol(e.accent, 90 + 110 * pv))
            g.setColorAt(1, qcol(e.accent, 0))
            p.fillRect(rect.adjusted(-rect.width() * .5, -rect.height() * .5, rect.width() * .5, rect.height() * .5), g)
        rr = 4.0 if st_mode == "winamp" else (10.0 if st_mode == "old" else rect.width() * 0.055)
        path = QPainterPath()
        path.addRoundedRect(rect, rr, rr)
        p.save()
        p.setClipPath(path, Qt.ClipOperation.IntersectClip)
        p.fillRect(rect, QColor(10, 12, 10) if st_mode == "winamp" else QColor(18, 18, 22))
        playing = e.status == "playing"
        if playing and self.cur_cov and self.cur_cov[1] is not None:
            if self.prev_cov and self.prev_cov[1] is not None and self.fade < 1:
                pm = self.cover_pix(self.prev_cov[0], self.prev_cov[1], base)
                p.drawPixmap(rect, pm, QRectF(0, 0, pm.width(), pm.height()))
                p.setOpacity(self.fade)
            pm = self.cover_pix(self.cur_cov[0], self.cur_cov[1], base)
            p.drawPixmap(rect, pm, QRectF(0, 0, pm.width(), pm.height()))
            p.setOpacity(1.0)
        elif playing:
            self.text(p, "♪", rect, rect.width() * 0.4, QColor(255, 255, 255, 60), QFont.Weight.Light, AC, False)
        sa = 1.0 if not playing else clamp(1 - e.sig_lock * e.play_fade * 1.1)
        if sa > 0.02:
            self.draw_static(p, rect, sa)
        p.restore()
        bcol = (QColor(82, 88, 105) if st_mode == "winamp"
                else QColor(184, 134, 66, 170) if st_mode == "old"
                else QColor(255, 255, 255, 40))
        p.setPen(QPen(bcol, 2.0 if st_mode != "apple" else 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect, rr, rr)

    def draw_static(self, p, rect, alpha):
        nw, nh = int(clamp(rect.width() / 5, 40, 200)), int(clamp(rect.height() / 5, 30, 200))
        arr = self.rng.integers(0, 256, (nh, nw), dtype=np.uint8).astype(np.float32)
        tint_src = (0, 255, 102) if self.style() == "winamp" else ((255, 180, 75) if self.style() == "old" else self.eng.accent)
        tint = np.array([0.55 + 0.45 * x / 255 for x in tint_src], np.float32)
        rgb = (arr[..., None] * tint[None, None, :] * 0.85).astype(np.uint8)
        img = QImage(rgb.data, nw, nh, nw * 3, QImage.Format.Format_RGB888).copy()
        p.save()
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        p.setOpacity(alpha)
        p.drawImage(rect, img)
        y = ((time.time() * 0.35) % 1.4 - 0.2) * rect.height()
        p.fillRect(QRectF(rect.left(), rect.top() + y, rect.width(), rect.height() * 0.12), QColor(255, 255, 255, 22))
        p.restore()
        if alpha > 0.55:
            dots = "." * (int(time.time() * 2) % 4)
            self.text(p, "Ищем сигнал" + dots, QRectF(rect.left(), rect.center().y() - 20, rect.width(), 40),
                      max(13, rect.width() * 0.06), QColor(255, 255, 255, int(235 * alpha)),
                      QFont.Weight.DemiBold, AC, False)

    def chip(self, p, x, y, s, col, px=13):
        f = self.mkfont(px, QFont.Weight.Medium)
        w = QFontMetricsF(f).horizontalAdvance(s) + 38
        r = QRectF(x, y, w, px + 14)
        st_mode = self.style()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(12, 16, 14) if st_mode == "winamp" else QColor(255, 255, 255, 22))
        p.drawRoundedRect(r, 3 if st_mode == "winamp" else r.height() / 2, 3 if st_mode == "winamp" else r.height() / 2)
        p.setBrush(qcol(col))
        p.drawEllipse(QPointF(x + 15, r.center().y()), 4.5, 4.5)
        tcol = QColor(0, 255, 102) if st_mode == "winamp" else QColor(255, 255, 255, 235)
        self.text(p, s, QRectF(x + 28, y, w - 28, r.height()), px, tcol, QFont.Weight.Medium, AL, False)
        return w + 8

    def draw_info(self, p, r, big):
        e, c = self.eng, self.cfg
        st_mode = self.style()
        playing = e.status == "playing" and e.cur and e.sig_lock > 0.3
        y = r.top() + (0 if big else 6)
        tpx = self.fit(e.cur["title"] if playing else "Поиск сигнала", r.width(), 52 if big else 34,
                       22, QFont.Weight.Bold, 2)
        title = e.cur["title"] if playing else "Поиск сигнала"
        t_col = (QColor(0, 255, 102) if st_mode == "winamp"
                 else QColor(255, 230, 185) if st_mode == "old"
                 else QColor(255, 255, 255, 250))
        a_col = (QColor(255, 185, 50) if st_mode == "winamp"
                 else QColor(235, 185, 120) if st_mode == "old"
                 else QColor(255, 255, 255, 190))
        m_col = (QColor(0, 210, 90, 180) if st_mode == "winamp"
                 else QColor(210, 165, 110, 160) if st_mode == "old"
                 else QColor(255, 255, 255, 125))

        h = self.wtext(p, title, QRectF(r.left(), y, r.width(), tpx * 2.4), tpx, t_col, QFont.Weight.Bold, 2)
        y += h + 6
        apx = 28 if big else 19
        sub = (e.cur["artist"] or "Неизвестный исполнитель") if playing else "Покрутите частоту или выберите станцию"
        self.text(p, sub, QRectF(r.left(), y, r.width(), apx * 1.5), apx, a_col)
        y += apx * 1.5 + 14
        if playing and c["show_bpm"]:
            ana = e.cur["ana"]
            mood = "Спокойно" if e.heat < 0.33 else "Бодро" if e.heat < 0.66 else "Жёстко"
            cpx = 18 if big else 13
            x = r.left()
            x += self.chip(p, x, y, f"{'~' if ana.get('fake') else ''}{ana['bpm']:.0f} BPM", e.accent, cpx)
            self.chip(p, x, y, mood, heat_color(e.heat, hex2rgb(c["calm_color"]), hex2rgb(c["hot_color"])), cpx)
        bottom = r.bottom()
        if c["show_spectrum"]:
            sh = min(86 if big else 70, r.height() * 0.24)
            self.draw_spectrum(p, QRectF(r.left(), bottom - sh, r.width(), sh))
            bottom -= sh + 12
        if playing and c["show_next"]:
            sch = e.scheds.get(station_key(e.locked))
            if sch:
                nx = sch.next_of(e.cur["id"])
                left = e.cur["dur"] - (time.time() - e.cur["t0"])
                npx = 18 if big else 13
                self.text(p, f"Дальше через {fmt_time(left)}: {nx['artist']} – {nx['title']}",
                          QRectF(r.left(), bottom - npx * 1.6, r.width(), npx * 1.6), npx, m_col)
                bottom -= npx * 1.6 + 2
        if playing and c["show_elapsed"]:
            npx = 18 if big else 13
            self.text(p, f"В эфире {fmt_time(time.time() - e.cur['t0'])} из {fmt_time(e.cur['dur'])}",
                      QRectF(r.left(), bottom - npx * 1.6, r.width(), npx * 1.6), npx, m_col)

    def draw_spectrum(self, p, r):
        e = self.eng
        st_mode = self.style()
        n = NB
        gap = max(2.0, r.width() / 160)
        bw = (r.width() - gap * (n - 1)) / n
        p.setPen(Qt.PenStyle.NoPen)
        if st_mode == "winamp":
            p.fillRect(r.adjusted(-2, -2, 2, 2), QColor(8, 10, 12))
            segs = 12
            sh = (r.height() - (segs - 1) * 1.5) / segs
            for i in range(n):
                val = float(e.bands[i]) ** 0.85
                lit = int(round(val * segs))
                x = r.left() + i * (bw + gap)
                for s in range(lit):
                    frac = s / max(1, segs - 1)
                    col = QColor(0, 235, 95) if frac < 0.55 else (QColor(255, 215, 0) if frac < 0.82 else QColor(255, 55, 45))
                    p.setBrush(col)
                    y = r.bottom() - (s + 1) * sh - s * 1.5
                    p.drawRect(QRectF(x, y, bw, sh))
                pk = int(clamp(float(e.peaks[i]) ** 0.85, 0, 1) * (segs - 1))
                if pk > 0:
                    p.setBrush(QColor(235, 255, 235))
                    py = r.bottom() - (pk + 1) * sh - pk * 1.5
                    p.drawRect(QRectF(x, py, bw, max(2.0, sh * 0.6)))
            return
        if st_mode == "old":
            for i in range(n):
                hh = max(3.0, r.height() * float(e.bands[i]) ** 0.9)
                col = lerp_rgb((200, 110, 25), (255, 215, 110), i / (n - 1))
                p.setBrush(qcol(col, 220))
                p.drawRoundedRect(QRectF(r.left() + i * (bw + gap), r.bottom() - hh, bw, hh), 2, 2)
            return
        for i in range(n):
            hh = max(3.0, r.height() * float(e.bands[i]) ** 0.9)
            col = lerp_rgb(e.accent2, e.accent, i / (n - 1))
            p.setBrush(qcol(col, 215))
            p.drawRoundedRect(QRectF(r.left() + i * (bw + gap), r.bottom() - hh, bw, hh), bw / 2, bw / 2)

    # --- шкала частот
    def draw_dial(self, p, r):
        e, c = self.eng, self.cfg
        st_mode = self.style()
        self.panel(p, r, 16, 16)
        pad = 22
        acc = ((0, 255, 102) if st_mode == "winamp"
               else (255, 178, 64) if st_mode == "old"
               else e.accent)
        ft = self.mkfont(56, QFont.Weight.Light)
        fm = QFontMetricsF(ft)
        wd = fm.horizontalAdvance("108.0") + 6
        fcol = (QColor(0, 255, 102) if st_mode == "winamp"
                else QColor(255, 215, 130) if st_mode == "old"
                else QColor(255, 255, 255, 250))
        self.text(p, f"{e.freq:.1f}", QRectF(r.left() + pad, r.top() + 8, wd, 68), 56, fcol,
                  QFont.Weight.Light, AR_, False)
        fx = r.left() + pad + wd + 10
        self.text(p, "FM", QRectF(fx, r.top() + 20, 40, 22), 16, fcol, QFont.Weight.Bold, AL, False)
        self.text(p, "МГц", QRectF(fx, r.top() + 41, 40, 18), 12,
                  QColor(255, 255, 255, 120) if st_mode == "apple" else fcol, QFont.Weight.Normal, AL, False)
        bx = fx + 46
        cnt = int(math.ceil(e.sig_near * 5 - 0.05))
        for i in range(5):
            hh = 7 + i * 5
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(qcol(acc, 255) if i < cnt else QColor(255, 255, 255, 40))
            p.drawRoundedRect(QRectF(bx + i * 8, r.top() + 57 - hh, 5, hh), 2, 2)

        # Кнопки справа налево: settings <- car <- vol_slider <- mute <- next <- prev
        x, y, hb = r.right() - pad, r.top() + 22, 36

        def put(w):
            nonlocal x
            x -= w
            rect = QRectF(x, y, w, hb)
            x -= 8
            return rect

        self.pill(p, "settings", put(40), icon="gear")
        self.pill(p, "car", put(66), label="Авто", on=c["car_mode"])
        vr = put(88)
        track = QRectF(vr.left(), vr.center().y() - 2.5, vr.width(), 5)
        v = 0.0 if c["muted"] else c["volume"]
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 40))
        p.drawRoundedRect(track, 2.5, 2.5)
        p.setBrush(qcol(acc, 230) if st_mode != "apple" else QColor(255, 255, 255, 220))
        p.drawRoundedRect(QRectF(track.left(), track.top(), track.width() * v, 5), 2.5, 2.5)
        p.drawEllipse(QPointF(track.left() + track.width() * v, track.center().y()), 7, 7)
        self.hit("vol", QRectF(vr.left() - 6, y, vr.width() + 12, hb), vr)
        self.pill(p, "mute", put(40), icon="muted" if c["muted"] else "speaker")
        self.pill(p, "seek", put(46), icon="next", data=1)
        self.pill(p, "seek", put(46), icon="prev", data=-1)

        sx0, sx1 = r.left() + pad, r.right() - pad
        sy = r.top() + 96
        if st_mode == "old":
            glass = QRectF(sx0 - 8, sy - 10, sx1 - sx0 + 16, 66)
            p.setPen(QPen(QColor(184, 134, 66, 130), 1))
            p.setBrush(QColor(35, 24, 14, 210))
            p.drawRoundedRect(glass, 8, 8)
        fmin, fmax = c["band_min"], c["band_max"]
        X = lambda f: sx0 + (f - fmin) / (fmax - fmin) * (sx1 - sx0)

        # Точки станций рисуем всегда, а подписи — с защитой от наложения (приоритет у активной/ближайшей)
        lbl_font = self.mkfont(11, QFont.Weight.Normal)
        lbl_fm = QFontMetricsF(lbl_font)
        occupied = []
        lk = station_key(e.locked) if e.locked else None
        sts_ordered = sorted(
            e.stations,
            key=lambda s: (0 if lk and station_key(s) == lk else 1, abs(float(s["freq"]) - e.freq)),
        )
        for st in sts_ordered:
            f_val = float(st["freq"])
            if f_val < fmin or f_val > fmax:
                continue
            sx = X(f_val)
            active = lk == station_key(st) and e.status != "searching"
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(qcol(acc) if active else QColor(255, 255, 255, 130))
            p.drawEllipse(QPointF(sx, sy + 20), 3.5 if active else 2.5, 3.5 if active else 2.5)

            tw = min(82.0, lbl_fm.horizontalAdvance(st["name"]) + 8.0)
            x0, x1 = clamp(sx - tw / 2, sx0, sx1 - tw), 0.0
            x1 = x0 + tw
            if not any(not (x1 + 6 < ox0 or x0 - 6 > ox1) for ox0, ox1 in occupied):
                occupied.append((x0, x1))
                self.text(p, st["name"], QRectF(x0, sy - 4, tw, 16), 11,
                          qcol(acc, 245) if active else QColor(255, 255, 255, 130),
                          QFont.Weight.DemiBold if active else QFont.Weight.Normal, AC)

        n = int(round((fmax - fmin) / 0.1))
        stepw = (sx1 - sx0) / max(1, n)
        base = sy + 28
        for i in range(n + 1):
            f = fmin + i * 0.1
            nearint = abs(f - round(f)) < 0.02
            half = abs(f * 2 - round(f * 2)) < 0.02
            if not nearint and not half and stepw < 2.4:
                continue
            ln = 15 if nearint else 10 if half else 5
            p.setPen(QPen(QColor(255, 255, 255, 150 if nearint else 80 if half else 45), 1))
            p.drawLine(QPointF(X(f), base), QPointF(X(f), base + ln))
            if nearint and int(round(f)) % 2 == 0 and X(f) - sx0 > 14 and sx1 - X(f) > 14:
                self.text(p, str(int(round(f))), QRectF(X(f) - 16, base + 17, 32, 16), 11,
                          QColor(255, 255, 255, 115), QFont.Weight.Normal, AC, False)
        nx = X(e.freq)
        needle_col = (255, 70, 50) if st_mode == "old" else acc
        p.setPen(QPen(qcol(needle_col, 70), 8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(nx, sy + 14), QPointF(nx, base + 18))
        p.setPen(QPen(qcol(needle_col, 255), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(nx, sy + 14), QPointF(nx, base + 18))
        self.hit("dial", QRectF(sx0 - 6, sy - 8, sx1 - sx0 + 12, 64), QRectF(sx0, sy, sx1 - sx0, 40))

    # --- режим «автомобильное радио»
    def draw_car(self, p, body):
        e, c = self.eng, self.cfg
        L, T, R, B = body.left(), body.top(), body.right(), body.bottom()
        W = body.width()
        self.hit("drag", QRectF(L, T, W, 90))
        pad = max(28.0, W * 0.03)
        tm, date = self.clock_texts()
        self.text(p, tm, QRectF(L + pad, T + 14, 420, 64), 52, QColor(255, 255, 255, 240), QFont.Weight.Light)
        self.text(p, date, QRectF(L + pad, T + 74, 420, 22), 15, QColor(255, 255, 255, 130))
        st = e.locked if e.status != "searching" else None
        self.text(p, st["name"] if st else "Нет сигнала", QRectF(L + W * 0.3, T + 22, W * 0.4, 44), 30,
                  QColor(255, 255, 255, 245), QFont.Weight.DemiBold, AC)
        self.pill(p, "settings", QRectF(R - pad - 48, T + 24, 48, 44), icon="gear")
        self.pill(p, "car", QRectF(R - pad - 48 - 12 - 110, T + 24, 110, 44), label="Выйти", px=16)

        pres_h = 66
        pres = QRectF(L + pad, B - pad - pres_h, W - 2 * pad, pres_h)
        sts = e.stations
        if sts:
            wch = clamp((pres.width() - 10 * (len(sts) - 1)) / len(sts), 110, 190)
            vis = max(1, int((pres.width() + 10) // (wch + 10)))
            idx = min(range(len(sts)), key=lambda i: abs(float(sts[i]["freq"]) - e.freq))
            start = max(0, min(idx - vis // 2, len(sts) - vis))
            for k, s in enumerate(sts[start:start + vis]):
                rect = QRectF(pres.left() + k * (wch + 10), pres.top(), wch, pres_h)
                on = e.locked is not None and station_key(e.locked) == station_key(s) and e.status != "searching"
                p.setPen(Qt.PenStyle.NoPen)
                hov = self.hover and self.hover[0] == "station" and abs(self.hover[1] - float(s["freq"])) < 1e-6
                p.setBrush(qcol(ui_col(e.accent), 225) if on else QColor(255, 255, 255, 34 if hov else 20))
                p.drawRoundedRect(rect, 16, 16)
                self.text(p, f"{float(s['freq']):.1f}", QRectF(rect.left() + 14, rect.top() + 8, rect.width() - 28, 26), 20,
                          QColor(255, 255, 255), QFont.Weight.Bold)
                self.text(p, s["name"], QRectF(rect.left() + 14, rect.top() + 34, rect.width() - 28, 22), 14,
                          QColor(255, 255, 255, 190))
                self.hit("station", rect, float(s["freq"]))
        ctrl = QRectF(L + pad, pres.top() - 18 - 76, W - 2 * pad, 76)
        self.pill(p, "seek", QRectF(ctrl.left(), ctrl.top(), 150, 76), icon="prev", data=-1)
        self.pill(p, "seek", QRectF(ctrl.right() - 150, ctrl.top(), 150, 76), icon="next", data=1)
        self.pill(p, "mute", QRectF(ctrl.left() + 166, ctrl.top(), 76, 76),
                  icon="muted" if c["muted"] else "speaker")
        vr = QRectF(ctrl.left() + 266, ctrl.center().y() - 4, ctrl.width() - 300 - 120, 8)
        v = 0.0 if c["muted"] else c["volume"]
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 40))
        p.drawRoundedRect(vr, 4, 4)
        p.setBrush(QColor(255, 255, 255, 230))
        p.drawRoundedRect(QRectF(vr.left(), vr.top(), vr.width() * v, 8), 4, 4)
        p.drawEllipse(QPointF(vr.left() + vr.width() * v, vr.center().y()), 14, 14)
        self.hit("vol", QRectF(vr.left() - 14, ctrl.top(), vr.width() + 28, 76), vr)
        content = QRectF(L + pad, T + 110, W - 2 * pad, ctrl.top() - 20 - T - 110)
        side = min(content.height(), W * 0.34)
        cov = QRectF(content.left(), content.top() + (content.height() - side) / 2, side, side)
        self.draw_cover(p, cov)
        tx = cov.right() + pad * 1.2
        tr = QRectF(tx, content.top(), content.right() - tx, content.height())
        fpx = clamp(content.height() * 0.3, 60, 170)
        self.text(p, f"{e.freq:.1f}", QRectF(tr.left(), tr.top() - fpx * 0.1, tr.width(), fpx * 1.1), fpx,
                  QColor(255, 255, 255, 250), QFont.Weight.Light)
        info = QRectF(tr.left(), tr.top() + fpx * 1.05, tr.width(), tr.height() - fpx * 1.05)
        self.draw_info(p, info, big=True)


# ------------------------------------------------------------------ настройки и редактор станций
QSS = """
QDialog, QWidget { background:#1d1d21; color:#ececf1; font-size:13px; }
QGroupBox { border:1px solid #34343b; border-radius:10px; margin-top:10px; padding:12px 10px 10px 10px; font-weight:bold; }
QGroupBox::title { subcontrol-origin: margin; left:10px; padding:0 4px; color:#b8b8c4; }
QTabWidget::pane { border:1px solid #34343b; border-radius:10px; top:-1px; }
QTabBar::tab { padding:8px 14px; background:transparent; color:#9b9ba6; }
QTabBar::tab:selected { color:white; border-bottom:2px solid #4c8dff; }
QPushButton { background:#33333a; border:none; border-radius:10px; padding:8px 14px; }
QPushButton:hover { background:#41414a; }
QPushButton#primary { background:#3b7cff; color:white; font-weight:bold; }
QPushButton#primary:hover { background:#508bff; }
QPushButton#danger { background:#8a2c34; color:white; }
QPushButton#danger:hover { background:#a63640; }
QLineEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTableWidget {
  background:#28282d; border:1px solid #3a3a42; border-radius:8px; padding:5px 8px; color:#ececf1;
}
QSlider::groove:horizontal { height:4px; background:#3a3a42; border-radius:2px; }
QSlider::sub-page:horizontal { background:#4c8dff; border-radius:2px; }
QSlider::handle:horizontal { background:white; width:16px; margin:-6px 0; border-radius:8px; }
QHeaderView::section { background:#25252a; color:#9b9ba6; border:none; padding:6px; }
QCheckBox::indicator { width:18px; height:18px; }
"""


class StationDialog(QDialog):
    """Дружелюбный редактор станции (создание / настройка внутри станции)."""
    resolved = Signal(object, str)

    def __init__(self, parent, cfg, eng, station=None, on_server=False):
        super().__init__(parent)
        self.cfg, self.eng = cfg, eng
        self.station = station
        self.on_server = on_server
        self.result_payload = None
        self.setWindowTitle("Новая станция" if not station else f"Станция: {station['name']}")
        self.resize(500, 520)
        self.setStyleSheet(QSS)
        self.resolved.connect(self._on_resolved, Qt.ConnectionType.QueuedConnection)

        lay = QVBoxLayout(self)
        form = QFormLayout()
        form.setVerticalSpacing(10)

        self.ed_name = QLineEdit(station["name"] if station else "")
        self.ed_name.setPlaceholderText("Например: Ночной синтвейв")
        form.addRow("Название", self.ed_name)

        self.sp_freq = QDoubleSpinBox()
        self.sp_freq.setRange(float(cfg["band_min"]), float(cfg["band_max"]))
        self.sp_freq.setSingleStep(0.1)
        self.sp_freq.setDecimals(1)
        self.sp_freq.setSuffix(" МГц")
        self.sp_freq.setValue(float(station["freq"]) if station else self._free_freq())
        form.addRow("Частота FM", self.sp_freq)

        self.ed_desc = QLineEdit(station.get("desc", "") if station else "")
        self.ed_desc.setPlaceholderText("Короткое описание (необязательно)")
        form.addRow("Описание", self.ed_desc)

        srcs = station_sources(station) if station else []
        self.ed_sources = QPlainTextEdit("\n".join(srcs))
        self.ed_sources.setPlaceholderText("По одному на строку: поисковый запрос или ссылка на плейлист YouTube Music")
        self.ed_sources.setFixedHeight(90)
        form.addRow("Источники музыки", self.ed_sources)

        st_set = (station.get("settings") or {}) if station else {}
        self.chk_shuffle = QCheckBox("Перемешивать треки в эфире")
        self.chk_shuffle.setChecked(bool(st_set.get("shuffle", True)))
        form.addRow("", self.chk_shuffle)

        dur_row = QHBoxLayout()
        self.sp_min = QSpinBox()
        self.sp_min.setRange(0, 10)
        self.sp_min.setSuffix(" мин")
        self.sp_min.setValue(int(st_set.get("minlen", 1)))
        self.sp_max = QSpinBox()
        self.sp_max.setRange(3, 30)
        self.sp_max.setSuffix(" мин")
        self.sp_max.setValue(int(st_set.get("maxlen", 12)))
        dur_row.addWidget(QLabel("от"))
        dur_row.addWidget(self.sp_min)
        dur_row.addWidget(QLabel("до"))
        dur_row.addWidget(self.sp_max)
        dur_row.addStretch()
        form.addRow("Длина треков", dur_row)

        self.chk_public = QCheckBox("Публичная станция (слышат все на сервере)")
        self.chk_public.setChecked(bool(station.get("public", True)) if station else True)
        self.chk_public.setVisible(on_server)
        form.addRow("", self.chk_public)

        lay.addLayout(form)
        self.lbl_status = QLabel("")
        self.lbl_status.setStyleSheet("color:#9b9ba6;")
        self.lbl_status.setWordWrap(True)
        lay.addWidget(self.lbl_status)

        btns = QHBoxLayout()
        self.btn_save = QPushButton("Сохранить станцию" if not on_server else "Сохранить и опубликовать")
        self.btn_save.setObjectName("primary")
        self.btn_save.clicked.connect(self._save)
        btn_cancel = QPushButton("Отмена")
        btn_cancel.clicked.connect(self.reject)
        btns.addStretch()
        btns.addWidget(btn_cancel)
        btns.addWidget(self.btn_save)
        lay.addLayout(btns)

    def _free_freq(self):
        used = {round(float(s["freq"]), 1) for s in self.eng.stations}
        f = 88.0
        while f <= 107.8:
            if all(abs(f - u) >= 0.4 for u in used):
                return round(f, 1)
            f = round(f + 0.3, 1)
        return 100.0

    def _save(self):
        name = self.ed_name.text().strip()
        if not name:
            QMessageBox.warning(self, "Станция", "Введите название станции.")
            return
        srcs = [x.strip() for x in self.ed_sources.toPlainText().splitlines() if x.strip()]
        if not srcs and not (self.station and self.station.get("tracks")):
            QMessageBox.warning(self, "Станция", "Укажите хотя бы один источник музыки.")
            return
        freq = round(float(self.sp_freq.value()), 1)
        settings = {
            "shuffle": self.chk_shuffle.isChecked(),
            "minlen": int(self.sp_min.value()),
            "maxlen": int(self.sp_max.value()),
        }
        payload = {
            "name": name,
            "freq": freq,
            "desc": self.ed_desc.text().strip(),
            "public": self.chk_public.isChecked(),
            "settings": settings,
            "sources": srcs,
        }
        if not self.on_server:
            payload["src"] = srcs[0] if srcs else ""
            self.result_payload = payload
            self.accept()
            return

        self.btn_save.setEnabled(False)
        self.lbl_status.setText("Ищем треки на YouTube Music и проверяем сервер...")

        def worker():
            try:
                tracks = resolve_sources(
                    srcs, self.cfg.get("cookies_browser", ""),
                    min_min=settings["minlen"], max_min=settings["maxlen"],
                )
                if not tracks:
                    raise RuntimeError("Не удалось найти подходящие треки по этим источникам")
                payload["tracks"] = tracks
                cl = self.eng.client()
                if self.station and self.station.get("id"):
                    cl.update_station(self.station["id"], payload)
                else:
                    cl.create_station(payload)
                self.resolved.emit(payload, "")
            except Exception as ex:
                self.resolved.emit(None, str(ex))

        threading.Thread(target=worker, daemon=True).start()

    def _on_resolved(self, payload, err):
        self.btn_save.setEnabled(True)
        if err:
            self.lbl_status.setText(f"Ошибка: {err}")
            QMessageBox.warning(self, "Станция", err)
            return
        self.result_payload = payload
        self.accept()


class Settings(QDialog):
    pingDone = Signal(object, str)
    authDone = Signal(object, str)
    delDone = Signal(str)

    def __init__(self, win):
        super().__init__(win)
        self.win, self.cfg, self.eng = win, win.cfg, win.eng
        self.setWindowTitle("Настройки WaveRadio")
        self.resize(700, 620)
        self.setStyleSheet(QSS)
        self.pingDone.connect(self._on_ping, Qt.ConnectionType.QueuedConnection)
        self.authDone.connect(self._on_auth, Qt.ConnectionType.QueuedConnection)
        self.delDone.connect(self._on_del_server, Qt.ConnectionType.QueuedConnection)

        self.tabs = QTabWidget()
        lay = QVBoxLayout(self)
        lay.addWidget(self.tabs)

        def page(title):
            w = QWidget()
            f = QFormLayout(w)
            f.setVerticalSpacing(11)
            self.tabs.addTab(w, title)
            return f

        # 1. Внешний вид
        f = page("Внешний вид")
        self.cmb(f, "Стиль интерфейса", "ui_style", [
            ("Apple — современный стеклянный", "apple"),
            ("Winamp — классический плеер", "winamp"),
            ("Retro FM — ламповый приёмник", "old"),
        ])
        self.chk(f, "Размытая обложка трека на фоне", "blur_bg")
        self.chk(f, "Пульсация в такт музыке", "pulse")
        self.chk(f, "Показывать спектр (Cava)", "show_spectrum")
        self.chk(f, "Показывать BPM и настроение", "show_bpm")
        self.chk(f, "Показывать следующий трек", "show_next")
        self.chk(f, "Показывать время в эфире", "show_elapsed")
        self.chk(f, "24-часовой формат часов", "clock_24h")
        self.chk(f, "Секунды в часах", "show_seconds")
        fams = sorted(QFontDatabase.families())
        cb = QComboBox()
        cb.addItem("Авто (под стиль)", "")
        for fam in fams:
            cb.addItem(fam, fam)
        cb.setCurrentIndex(max(0, cb.findData(self.cfg["font"])))
        cb.currentIndexChanged.connect(lambda _: self.set("font", cb.currentData()))
        f.addRow("Шрифт", cb)

        # 2. Станции
        t = QWidget()
        v = QVBoxLayout(t)
        self.lbl_st_hint = QLabel("Станции: локальные и с сервера. Вы можете создавать свои станции и настраивать их.")
        self.lbl_st_hint.setStyleSheet("color:#9b9ba6")
        v.addWidget(self.lbl_st_hint)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["FM", "Название", "Источник / Владелец", "Тип"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        v.addWidget(self.table)
        row = QHBoxLayout()
        for label, fn, obj in (
            ("+ Создать станцию", self.create_station, "primary"),
            ("Настроить", self.edit_station, ""),
            ("Удалить", self.delete_station, "danger"),
            ("Обновить с сервера", self.refresh_all, ""),
        ):
            b = QPushButton(label)
            if obj:
                b.setObjectName(obj)
            b.clicked.connect(fn)
            row.addWidget(b)
        v.addLayout(row)
        self.tabs.addTab(t, "Станции")
        self._reload_stations_table()

        # 3. Аккаунт и сервер
        acc_w = QWidget()
        av = QVBoxLayout(acc_w)
        srv_box = QGroupBox("Сервер (локальный или ngrok)")
        sf = QFormLayout(srv_box)
        self.ed_srv = QLineEdit(self.cfg.get("server_url", "http://127.0.0.1:8765"))
        self.ed_srv.setPlaceholderText("http://127.0.0.1:8765 или https://xxxx.ngrok-free.app")
        srv_row = QHBoxLayout()
        srv_row.addWidget(self.ed_srv)
        btn_ping = QPushButton("Проверить")
        btn_ping.clicked.connect(self.check_server)
        srv_row.addWidget(btn_ping)
        sf.addRow("Адрес сервера", srv_row)
        self.lbl_srv_status = QLabel("Нажмите «Проверить» для проверки связи.")
        self.lbl_srv_status.setStyleSheet("color:#9b9ba6")
        sf.addRow("", self.lbl_srv_status)
        self.chk_use_srv = QCheckBox("Загружать общие станции с сервера")
        self.chk_use_srv.setChecked(bool(self.cfg.get("use_server", True)))
        self.chk_use_srv.toggled.connect(self._toggle_use_server)
        sf.addRow("", self.chk_use_srv)
        av.addWidget(srv_box)

        auth_box = QGroupBox("Аккаунт")
        af = QFormLayout(auth_box)
        self.lbl_auth_state = QLabel()
        af.addRow("Статус", self.lbl_auth_state)
        self.ed_user = QLineEdit()
        self.ed_user.setPlaceholderText("3–24 символа: латиница, цифры, _")
        af.addRow("Логин", self.ed_user)
        self.ed_pass = QLineEdit()
        self.ed_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_pass.setPlaceholderText("От 8 символов")
        af.addRow("Пароль", self.ed_pass)
        self.ed_invite = QLineEdit()
        self.ed_invite.setPlaceholderText("Если сервер требует код приглашения")
        af.addRow("Код приглашения", self.ed_invite)
        ab = QHBoxLayout()
        self.btn_login = QPushButton("Войти")
        self.btn_login.setObjectName("primary")
        self.btn_login.clicked.connect(lambda: self._do_auth("login"))
        self.btn_reg = QPushButton("Регистрация")
        self.btn_reg.clicked.connect(lambda: self._do_auth("register"))
        self.btn_logout = QPushButton("Выйти из аккаунта")
        self.btn_logout.setObjectName("danger")
        self.btn_logout.clicked.connect(self._do_logout)
        ab.addWidget(self.btn_login)
        ab.addWidget(self.btn_reg)
        ab.addWidget(self.btn_logout)
        af.addRow("", ab)
        sec_note = QLabel("Безопасность: пароль не сохраняется на устройстве, на сервере используется PBKDF2-SHA256 и токен сессии.")
        sec_note.setStyleSheet("color:#9b9ba6; font-size:11px;")
        sec_note.setWordWrap(True)
        af.addRow("", sec_note)
        av.addWidget(auth_box)
        av.addStretch()
        self.tabs.addTab(acc_w, "Аккаунт и сервер")
        self._update_auth_ui()

        # 4. Звук и радио
        f = page("Звук и радио")
        self.sld(f, "Громкость шума между станциями", "noise_volume", 0, 100, 100)
        self.cmb(f, "Тип шума", "noise_type", [("Розовый (мягкий)", "pink"), ("Белый (резче)", "white")])
        self.chk(f, "Потрескивание эфира", "crackle")
        self.sp_bmin = self.spn(f, "Начало диапазона, МГц", "band_min", 60, 100, 0.5, 1)
        self.sp_bmax = self.spn(f, "Конец диапазона, МГц", "band_max", 90, 120, 0.5, 1)
        b_fm = QPushButton("Сбросить диапазон на стандартный FM (87.5 – 108.0)")
        b_fm.clicked.connect(self.reset_fm_band)
        f.addRow("", b_fm)
        self.cmb(f, "Шаг настройки", "step", [("0.1 МГц", 0.1), ("0.05 МГц", 0.05), ("0.2 МГц", 0.2), ("0.5 МГц", 0.5)])
        self.spn(f, "Размер кэша треков, МБ", "cache_max_mb", 100, 5000, 100, 0)
        b = QPushButton("Очистить кэш треков")
        b.clicked.connect(self.clear_cache)
        f.addRow("", b)

        # 5. Для профи
        f = page("Для профи")
        self.cmb(f, "Источник цветов (Apple)", "color_mode",
                 [("По обложке трека", "cover"), ("По BPM и громкости", "bpm"), ("Смесь обоих", "mix")])
        self.sld(f, "Сила влияния BPM", "bpm_influence", 0, 100, 100)
        self.col(f, "Цвет спокойных моментов", "calm_color")
        self.col(f, "Цвет жёстких моментов", "hot_color")
        self.sld(f, "Сила пульсации", "pulse_strength", 0, 100, 100)
        self.sld(f, "Размытие фона", "blur_amount", 0, 100, 1)
        self.sld(f, "Затемнение фона", "bg_dim", 0, 95, 100)
        self.sld(f, "Ширина захвата станции", "lock_width", 10, 100, 250)
        self.sld(f, "Задержка захвата", "dwell", 50, 1500, 1000)
        self.spn(f, "Сдвиг визуала, мс", "sync_ms", -300, 500, 10, 0)
        self.cmb(f, "Куки браузера (YouTube)", "cookies_browser",
                 [("Не использовать", ""), ("Chrome", "chrome"), ("Edge", "edge"), ("Firefox", "firefox"),
                  ("Brave", "brave")])

        keys = QLabel("Горячие клавиши: ← → настройка, Shift ±1 МГц, ↑ ↓ следующая станция, "
                      "T сменить стиль, M звук, C авто-режим, F11 полный экран, S настройки.")
        keys.setWordWrap(True)
        keys.setStyleSheet("color:#9b9ba6")
        lay.addWidget(keys)

    # --- хелперы форм
    def set(self, key, val):
        self.cfg[key] = val
        self.win.apply_cfg(key)

    def reset_fm_band(self):
        self.sp_bmin.setValue(87.5)
        self.sp_bmax.setValue(108.0)

    def chk(self, form, label, key):
        w = QCheckBox()
        w.setChecked(bool(self.cfg[key]))
        w.toggled.connect(lambda v: self.set(key, bool(v)))
        form.addRow(label, w)

    def sld(self, form, label, key, lo, hi, scale):
        w = QSlider(Qt.Orientation.Horizontal)
        w.setRange(lo, hi)
        w.setValue(int(self.cfg[key] * scale))
        w.valueChanged.connect(lambda v: self.set(key, v / scale))
        form.addRow(label, w)

    def cmb(self, form, label, key, items):
        w = QComboBox()
        for text, val in items:
            w.addItem(text, val)
        w.setCurrentIndex(max(0, w.findData(self.cfg[key])))
        w.currentIndexChanged.connect(lambda _: self.set(key, w.currentData()))
        form.addRow(label, w)

    def spn(self, form, label, key, lo, hi, step, dec):
        w = QDoubleSpinBox() if dec else QSpinBox()
        w.setRange(lo, hi)
        w.setSingleStep(step)
        if dec:
            w.setDecimals(dec)
        w.setValue(self.cfg[key])
        w.valueChanged.connect(lambda v: self.set(key, v))
        form.addRow(label, w)
        return w

    def col(self, form, label, key):
        b = QPushButton(self.cfg[key])

        def paint():
            b.setText(self.cfg[key])
            b.setStyleSheet(f"background:{self.cfg[key]}; color:white; font-weight:bold;")

        def pick():
            c = QColorDialog.getColor(QColor(self.cfg[key]), self)
            if c.isValid():
                self.cfg[key] = c.name()
                paint()
                self.win.apply_cfg(key)

        paint()
        b.clicked.connect(pick)
        form.addRow(label, b)

    # --- аккаунт и сервер
    def _toggle_use_server(self, v):
        self.cfg["use_server"] = bool(v)
        save_config(self.cfg)
        if v:
            self.eng.sync_server_async()
        else:
            self.eng._rebuild_station_list()
        self._reload_stations_table()

    def check_server(self):
        url = self.ed_srv.text().strip().rstrip("/")
        self.cfg["server_url"] = url
        save_config(self.cfg)
        self.lbl_srv_status.setText("Проверяем соединение...")

        def worker():
            try:
                res = ServerClient(url).ping()
                self.pingDone.emit(res, "")
            except Exception as ex:
                self.pingDone.emit(None, str(ex))

        threading.Thread(target=worker, daemon=True).start()

    def _on_ping(self, res, err):
        if err:
            self.lbl_srv_status.setText(f"Ошибка: {err}")
            self.lbl_srv_status.setStyleSheet("color:#ff6b6b")
        else:
            inv = "по инвайту" if res.get("invite") else ("открыта" if res.get("register") else "закрыта")
            self.lbl_srv_status.setText(f"Сервер в сети (v{res.get('version', 1)}). Регистрация: {inv}.")
            self.lbl_srv_status.setStyleSheet("color:#4cd964")
            self.eng.sync_server_async()

    def _update_auth_ui(self):
        user = self.cfg.get("server_user", "")
        logged = bool(user and self.cfg.get("server_token"))
        self.lbl_auth_state.setText(f"Вы вошли как @{user}" if logged else "Не выполнен вход (локальный режим)")
        self.lbl_auth_state.setStyleSheet("color:#4cd964; font-weight:bold;" if logged else "color:#9b9ba6;")
        self.btn_logout.setVisible(logged)
        self.btn_login.setVisible(not logged)
        self.btn_reg.setVisible(not logged)
        self.ed_user.setEnabled(not logged)
        self.ed_pass.setEnabled(not logged)
        self.ed_invite.setEnabled(not logged)

    def _do_auth(self, mode):
        url = self.ed_srv.text().strip().rstrip("/")
        self.cfg["server_url"] = url
        name = self.ed_user.text().strip()
        pw = self.ed_pass.text()
        inv = self.ed_invite.text().strip()
        if not name or not pw:
            QMessageBox.warning(self, "Аккаунт", "Введите логин и пароль.")
            return
        self.btn_login.setEnabled(False)
        self.btn_reg.setEnabled(False)

        def worker():
            try:
                cl = ServerClient(url)
                res = cl.login(name, pw) if mode == "login" else cl.register(name, pw, inv)
                self.authDone.emit(res, "")
            except Exception as ex:
                self.authDone.emit(None, str(ex))

        threading.Thread(target=worker, daemon=True).start()

    def _on_auth(self, res, err):
        self.btn_login.setEnabled(True)
        self.btn_reg.setEnabled(True)
        if err:
            QMessageBox.warning(self, "Аккаунт", err)
            return
        self.cfg["server_token"] = res["token"]
        self.cfg["server_user"] = res["name"]
        self.ed_pass.clear()
        save_config(self.cfg)
        self._update_auth_ui()
        self.eng.sync_server_async()
        QTimer.singleShot(500, self._reload_stations_table)

    def _do_logout(self):
        self.eng.client().logout()
        self.cfg["server_token"] = ""
        self.cfg["server_user"] = ""
        save_config(self.cfg)
        self._update_auth_ui()
        self.eng.sync_server_async()
        QTimer.singleShot(300, self._reload_stations_table)

    # --- управление станциями
    def _reload_stations_table(self):
        self.table.setRowCount(0)
        for st in self.eng.stations:
            r = self.table.rowCount()
            self.table.insertRow(r)
            is_srv = bool(st.get("is_server"))
            owner = st.get("owner") or ""
            src_txt = f"Сервер (@{owner})" if is_srv else (", ".join(station_sources(st)))
            kind = ("Публичная" if st.get("public", True) else "Приватная") if is_srv else "Локальная"
            for i, v in enumerate((f"{float(st['freq']):.1f}", st["name"], src_txt, kind)):
                self.table.setItem(r, i, QTableWidgetItem(v))

    def _selected_station(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        if not rows or rows[0] >= len(self.eng.stations):
            return None
        return self.eng.stations[rows[0]]

    def create_station(self):
        logged = bool(self.cfg.get("server_token") and self.cfg.get("use_server", True))
        dlg = StationDialog(self, self.cfg, self.eng, station=None, on_server=logged)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_payload:
            if logged:
                self.eng.sync_server_async()
                QTimer.singleShot(600, self._reload_stations_table)
            else:
                self.cfg["stations"].append(dlg.result_payload)
                save_config(self.cfg)
                self.eng._rebuild_station_list()
                self._reload_stations_table()

    def edit_station(self):
        st = self._selected_station()
        if not st:
            QMessageBox.information(self, "Станции", "Выберите станцию в списке.")
            return
        if st.get("is_server"):
            if st.get("owner") != self.cfg.get("server_user"):
                QMessageBox.information(self, "Станции", "Редактировать можно только свои станции.")
                return
            dlg = StationDialog(self, self.cfg, self.eng, station=st, on_server=True)
            if dlg.exec() == QDialog.DialogCode.Accepted:
                self.eng.sync_server_async()
                QTimer.singleShot(600, self._reload_stations_table)
        else:
            dlg = StationDialog(self, self.cfg, self.eng, station=st, on_server=False)
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_payload:
                sk = station_key(st)
                for idx, loc in enumerate(self.cfg["stations"]):
                    if station_key(loc) == sk:
                        self.cfg["stations"][idx] = dlg.result_payload
                        break
                save_config(self.cfg)
                self.eng._rebuild_station_list()
                self._reload_stations_table()

    def delete_station(self):
        st = self._selected_station()
        if not st:
            QMessageBox.information(self, "Станции", "Выберите станцию для удаления.")
            return
        if st.get("is_server"):
            if st.get("owner") != self.cfg.get("server_user"):
                QMessageBox.information(self, "Станции", "Удалять можно только свои станции.")
                return
            if QMessageBox.question(self, "Удаление", f"Удалить станцию «{st['name']}» с сервера?") != QMessageBox.StandardButton.Yes:
                return
            sid = st["id"]
            threading.Thread(target=lambda: self._del_srv_worker(sid), daemon=True).start()
        else:
            if len(self.cfg["stations"]) <= 1:
                QMessageBox.warning(self, "Станции", "Должна остаться хотя бы одна локальная станция.")
                return
            sk = station_key(st)
            self.cfg["stations"] = [loc for loc in self.cfg["stations"] if station_key(loc) != sk]
            save_config(self.cfg)
            self.eng._rebuild_station_list()
            self._reload_stations_table()

    def _del_srv_worker(self, sid):
        try:
            self.eng.client().delete_station(sid)
            self.delDone.emit("")
        except Exception as ex:
            self.delDone.emit(str(ex))

    def _on_del_server(self, err):
        if err:
            QMessageBox.warning(self, "Удаление", err)
            return
        self.eng.sync_server_async()
        QTimer.singleShot(500, self._reload_stations_table)

    def refresh_all(self):
        self.eng.sync_server_async()
        self.eng.resolve_async(force=True)
        QTimer.singleShot(600, self._reload_stations_table)

    def clear_cache(self):
        keep = {self.eng.cur["id"]} if self.eng.cur else set()
        prune_cache(0, keep)
        self.eng.ready.clear()


def main():
    try:
        import yt_dlp  # noqa: F401
    except ImportError:
        print("Не найден yt-dlp. Установите: pip install yt-dlp")
        sys.exit(1)
    app = QApplication(sys.argv)
    app.setApplicationName(APP)
    cfg = load_config()
    eng = Engine(cfg)
    w = Window(eng, cfg)
    w.show()
    w.setFocus()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()