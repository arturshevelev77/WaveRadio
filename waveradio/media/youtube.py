"""YouTube Music через yt-dlp: плейлисты, обложки, кэш треков."""
import json
import os
import shutil
import urllib.request

import numpy as np

from ..config import CACHE
from .analysis import analyze, decode_mono, pseudo_analysis
from .schedule import split_meta

NOWIN = 0x08000000 if os.name == "nt" else 0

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
            url = src if src.startswith("http") else f"ytsearch60:{src}"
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
