"""Движок радио: эфир, переключение станций, звук и синхронизация с сервером."""
import json
import math
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PySide6.QtCore import QObject, QTimer, Qt, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QSoundEffect
from PySide6.QtGui import QImage

from .colors import (autocrop_square, clamp, hex2rgb, heat_color, lerp_rgb,
                     palette_from_rgb)
from .config import BASE, PL_FILE, station_key, station_sources
from .media.analysis import (BAND_FPS, ENV_FPS, INT_FPS, NB, make_noise_wav)
from .media.schedule import Schedule
from .media.youtube import fetch_track, find_ffmpeg, prune_cache, resolve_sources
from .net.connection import ConnectionManager

FETCH_SEM = threading.Semaphore(3)

class Engine(QObject):
    plReady = Signal(str)
    fetched = Signal(str, object)
    failed = Signal(str, str)
    stationsSynced = Signal(object, str)
    serverState = Signal(str, str)       # online | offline | starting, сообщение

    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        self.ffmpeg = find_ffmpeg()
        self.stations, self.scheds = [], {}
        self.server_stations = []
        self.conn = ConnectionManager(cfg)
        self.server_online = False
        self.server_message = ""
        self._syncing = False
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
        self.serverState.connect(self._on_server_state, Qt.ConnectionType.QueuedConnection)
        self.set_stations(cfg["stations"])
        self.sync_timer = QTimer(self)
        self.sync_timer.timeout.connect(self.sync_server_async)
        self.sync_timer.start(120_000)       # тихое авто-обновление и авто-переподключение
        if cfg.get("use_server", True):
            self.sync_server_async()

    def set_error(self, msg):
        self.last_error = msg
        self.last_error_t = time.time()
        print("WaveRadio:", msg)

    def client(self):
        return self.conn.client()

    def sync_server_async(self):
        """Тихо подключается/переподключается и загружает станции одним запросом."""
        if not self.cfg.get("use_server", True) or self._syncing:
            return
        self._syncing = True
        if not self.server_online:
            self.serverState.emit("starting", "")

        def worker():
            try:
                info = self.conn.ensure_online()
                cl = self.conn.client()
                sts = cl.list_stations(full=True)
                # Совместимость со старым сервером: догружаем детали, если их нет.
                for i, st in enumerate(sts):
                    if "tracks" not in st:
                        try:
                            sts[i] = cl.get_station(st["id"]) or st
                        except Exception:
                            pass
                self.serverState.emit("online", str(info.get("version", "")))
                self.stationsSynced.emit(sts, "")
            except Exception as ex:
                self.serverState.emit("offline", str(ex))
                self.stationsSynced.emit(None, str(ex))
            finally:
                self._syncing = False

        threading.Thread(target=worker, daemon=True).start()

    def _on_server_state(self, state, message):
        self.server_online = state == "online"
        self.server_message = message or ""
        if state == "offline" and message:
            print("WaveRadio server:", message)

    def _on_server_stations(self, sts, err):
        if sts is None:
            return
        self.server_stations = sts
        self._rebuild_station_list()

    def reload_stations(self):
        """Пересобрать список станций из настроек и уже загруженного сервера."""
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
        self.sync_timer.stop()
        self._stop_player()
        self.noise.stop()
        self.conn.shutdown()
