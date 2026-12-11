#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Сервер WaveRadio: аккаунты и общие радиостанции.

Звук сервер не хранит и не передаёт. Он хранит список станций и треков (id, названия,
длительность), а приложения сами скачивают звук с YouTube Music. Поэтому все слушатели
одной станции слышат один и тот же эфир в одно и то же время.

Только стандартная библиотека Python.

    python radio_server.py                    # http://127.0.0.1:8765, только этот компьютер
    python radio_server.py --invite МОЙ_КОД   # регистрация только по коду приглашения
    ngrok http 8765                           # потом вставьте https-ссылку ngrok в приложение

Безопасность:
  * пароли хранятся только как PBKDF2-SHA256 (600 000 итераций, своя соль у каждого)
  * сессии: случайные токены, в базе лежит только их хэш, срок 30 дней
  * блокировка перебора пароля по IP и по имени, лимит запросов на IP
  * владелец станции может менять и удалять только свои станции
  * по умолчанию слушает 127.0.0.1; наружу его выставляет только ngrok (https)
"""
import argparse
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import sys
import threading
import time
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = 1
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


class ApiErr(Exception):
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code, self.msg = code, msg


def hash_pw(password, salt, iters=ITERS):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iters)


def sha(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS users(
                id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE NOT NULL,
                salt BLOB NOT NULL, hash BLOB NOT NULL, iters INTEGER NOT NULL, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions(
                th TEXT PRIMARY KEY, user_id INTEGER NOT NULL, expires REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS stations(
                id TEXT PRIMARY KEY, owner_id INTEGER NOT NULL, name TEXT NOT NULL, freq REAL NOT NULL,
                descr TEXT NOT NULL, public INTEGER NOT NULL, settings TEXT NOT NULL,
                sources TEXT NOT NULL, tracks TEXT NOT NULL, rev INTEGER NOT NULL,
                created REAL NOT NULL, updated REAL NOT NULL);
            """)
            self.db.commit()

    def q(self, sql, args=(), one=False, commit=False):
        with self.lock:
            cur = self.db.execute(sql, args)
            rows = cur.fetchone() if one else cur.fetchall()
            if commit:
                self.db.commit()
            return rows


# ------------------------------------------------------------------ проверка данных
def clean_tracks(raw):
    if not isinstance(raw, list) or not raw:
        raise ApiErr(400, "Нужен непустой список треков")
    out, seen = [], set()
    for t in raw[:MAX_TRACKS]:
        if not isinstance(t, dict):
            continue
        vid = str(t.get("id", ""))
        try:
            dur = float(t.get("dur"))
        except (TypeError, ValueError):
            continue
        if not VID_RE.match(vid) or vid in seen or not (30 <= dur <= 3600):
            continue
        seen.add(vid)
        out.append({"id": vid, "title": str(t.get("title", ""))[:120],
                    "artist": str(t.get("artist", ""))[:80], "dur": round(dur, 1)})
    if not out:
        raise ApiErr(400, "В списке нет подходящих треков")
    return out


def clean_station(d, creating):
    if not isinstance(d, dict):
        raise ApiErr(400, "Неверный формат")
    out = {}
    if creating or "name" in d:
        name = str(d.get("name", "")).strip()
        if not (1 <= len(name) <= 40):
            raise ApiErr(400, "Название от 1 до 40 символов")
        out["name"] = name
    if "desc" in d or creating:
        out["desc"] = str(d.get("desc", "")).strip()[:200]
    if creating or "freq" in d:
        try:
            f = round(float(d.get("freq")), 1)
        except (TypeError, ValueError):
            raise ApiErr(400, "Неверная частота")
        if not (BAND_MIN <= f <= BAND_MAX):
            raise ApiErr(400, f"Частота должна быть от {BAND_MIN} до {BAND_MAX} МГц")
        out["freq"] = f
    if creating or "public" in d:
        out["public"] = 1 if d.get("public", True) else 0
    if creating or "settings" in d:
        s = d.get("settings") if isinstance(d.get("settings"), dict) else {}
        try:
            maxlen = int(min(30, max(3, float(s.get("maxlen", 12)))))
            minlen = int(min(10, max(0, float(s.get("minlen", 1)))))
        except (TypeError, ValueError):
            maxlen, minlen = 12, 1
        out["settings"] = {"shuffle": bool(s.get("shuffle", True)), "maxlen": maxlen, "minlen": minlen}
    if creating or "sources" in d:
        src = d.get("sources")
        src = [str(x).strip()[:300] for x in src if str(x).strip()][:8] if isinstance(src, list) else []
        if creating and not src:
            raise ApiErr(400, "Добавьте хотя бы один источник")
        out["sources"] = src
    if creating or "tracks" in d:
        out["tracks"] = clean_tracks(d.get("tracks"))
    return out


# ------------------------------------------------------------------ сервер
class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, cfg, store):
        super().__init__(addr, Handler)
        self.cfg, self.store = cfg, store
        self.hits = defaultdict(deque)
        self.fails = {}
        self.glock = threading.Lock()
        self.station_lock = threading.Lock()   # защита от гонки: лимит станций и занятость частоты

    def rate_ok(self, ip):
        now = time.time()
        with self.glock:
            dq = self.hits[ip]
            while dq and now - dq[0] > 60:
                dq.popleft()
            if len(dq) >= RATE_PER_MIN:
                return False
            dq.append(now)
            if len(self.hits) > 5000:
                for k in [k for k, v in self.hits.items() if not v or now - v[-1] > 60]:
                    self.hits.pop(k, None)
        return True

    def lock_left(self, keys):
        now = time.time()
        with self.glock:
            return max([self.fails.get(k, (0, 0))[1] - now for k in keys] + [0])

    def fail(self, keys):
        now = time.time()
        with self.glock:
            for k in keys:
                n, _ = self.fails.get(k, (0, 0))
                n += 1
                wait = 0 if n < 5 else min(900, 30 * 2 ** (n - 5))
                self.fails[k] = (n, now + wait)

    def ok(self, keys):
        with self.glock:
            for k in keys:
                self.fails.pop(k, None)


class Handler(BaseHTTPRequestHandler):
    server_version = "WaveRadio"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):
        if self.server.cfg.verbose:
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % a))

    def ip(self):
        if self.server.cfg.behind_proxy:
            xf = self.headers.get("X-Forwarded-For")
            if xf:
                return xf.split(",")[0].strip()[:64]
        return self.client_address[0]

    def reply(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0 or n > MAX_BODY:
            self.close_connection = True
            raise ApiErr(413, "Слишком большой запрос")
        raw = self.rfile.read(n) if n else b"{}"
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            raise ApiErr(400, "Неверный JSON")
        if not isinstance(data, dict):
            raise ApiErr(400, "Ожидался объект JSON")
        return data

    def user(self, required=True):
        h = self.headers.get("Authorization", "")
        if h.startswith("Bearer "):
            row = self.server.store.q(
                "SELECT u.id, u.name FROM sessions s JOIN users u ON u.id = s.user_id "
                "WHERE s.th = ? AND s.expires > ?", (sha(h[7:].strip()), time.time()), one=True)
            if row:
                return {"id": row["id"], "name": row["name"]}
        if required:
            raise ApiErr(401, "Нужно войти в аккаунт")
        return None

    def new_session(self, uid):
        tok = secrets.token_urlsafe(32)
        st = self.server.store
        st.q("DELETE FROM sessions WHERE expires < ?", (time.time(),), commit=True)
        st.q("INSERT INTO sessions(th, user_id, expires) VALUES(?,?,?)",
             (sha(tok), uid, time.time() + SESSION_SEC), commit=True)
        return tok

    def do_GET(self): self.route("GET")
    def do_POST(self): self.route("POST")
    def do_PUT(self): self.route("PUT")
    def do_DELETE(self): self.route("DELETE")

    def route(self, method):
        try:
            if not self.server.rate_ok(self.ip()):
                raise ApiErr(429, "Слишком много запросов, подождите минуту")
            path = self.path.split("?", 1)[0].rstrip("/")
            self.dispatch(method, path)
        except ApiErr as e:
            self.reply(e.code, {"error": e.msg})
        except Exception as e:                      # noqa: BLE001
            sys.stderr.write("server error: %r\n" % (e,))
            self.reply(500, {"error": "Внутренняя ошибка сервера"})

    # --- маршруты
    def dispatch(self, method, path):
        cfg, store = self.server.cfg, self.server.store
        if method == "GET" and path == "/api/ping":
            return self.reply(200, {"ok": True, "time": time.time(), "version": VERSION,
                                    "register": not cfg.no_register, "invite": bool(cfg.invite)})
        if method == "POST" and path == "/api/register":
            return self.register()
        if method == "POST" and path == "/api/login":
            return self.login()
        if method == "POST" and path == "/api/logout":
            h = self.headers.get("Authorization", "")
            if h.startswith("Bearer "):
                store.q("DELETE FROM sessions WHERE th = ?", (sha(h[7:].strip()),), commit=True)
            return self.reply(200, {"ok": True})
        if method == "GET" and path == "/api/me":
            u = self.user()
            return self.reply(200, {"name": u["name"]})
        if path == "/api/stations":
            if method == "GET":
                return self.list_stations()
            if method == "POST":
                return self.create_station()
        m = re.match(r"^/api/stations/([0-9a-f]{12})$", path)
        if m:
            sid = m.group(1)
            if method == "GET":
                return self.get_station(sid)
            if method == "PUT":
                return self.update_station(sid)
            if method == "DELETE":
                return self.delete_station(sid)
        raise ApiErr(404, "Не найдено")

    def register(self):
        cfg, store = self.server.cfg, self.server.store
        d = self.read_json()
        if cfg.no_register:
            raise ApiErr(403, "Регистрация закрыта")
        if cfg.invite and not hmac.compare_digest(str(d.get("invite", "")).encode(), cfg.invite.encode()):
            self.server.fail([("ip", self.ip())])
            raise ApiErr(403, "Нужен верный код приглашения")
        name, pw = str(d.get("name", "")), str(d.get("password", ""))
        if not NAME_RE.match(name):
            raise ApiErr(400, "Имя: 3–24 символа, латиница, цифры и _")
        if not (8 <= len(pw) <= 128) or pw.lower() == name.lower():
            raise ApiErr(400, "Пароль: от 8 до 128 символов и не такой же, как имя")
        salt = secrets.token_bytes(16)
        try:
            store.q("INSERT INTO users(name, salt, hash, iters, created) VALUES(?,?,?,?,?)",
                    (name, salt, hash_pw(pw, salt), ITERS, time.time()), commit=True)
        except sqlite3.IntegrityError:
            raise ApiErr(409, "Такое имя уже занято")
        uid = store.q("SELECT id FROM users WHERE name = ?", (name,), one=True)["id"]
        self.reply(200, {"token": self.new_session(uid), "name": name})

    def login(self):
        store = self.server.store
        d = self.read_json()
        name, pw = str(d.get("name", ""))[:40], str(d.get("password", ""))[:200]
        keys = [("ip", self.ip()), ("name", name.lower())]
        wait = self.server.lock_left(keys)
        if wait > 0:
            raise ApiErr(429, f"Слишком много попыток. Подождите {int(wait) + 1} с")
        row = store.q("SELECT * FROM users WHERE name = ?", (name,), one=True)
        if row:
            good = hmac.compare_digest(hash_pw(pw, row["salt"], row["iters"]), row["hash"])
        else:
            hash_pw(pw, b"0" * 16)                       # одинаковое время для несуществующего имени
            good = False
        if not good:
            self.server.fail(keys)
            raise ApiErr(401, "Неверное имя или пароль")
        self.server.ok(keys)
        self.reply(200, {"token": self.new_session(row["id"]), "name": row["name"]})

    @staticmethod
    def summary(r, owner):
        return {"id": r["id"], "owner": owner, "name": r["name"], "freq": r["freq"], "desc": r["descr"],
                "public": bool(r["public"]), "settings": json.loads(r["settings"]), "rev": r["rev"],
                "count": len(json.loads(r["tracks"])), "updated": r["updated"]}

    def list_stations(self):
        store, u = self.server.store, self.user(required=False)
        rows = store.q("SELECT s.*, u.name AS oname FROM stations s JOIN users u ON u.id = s.owner_id "
                       "WHERE s.public = 1 OR s.owner_id = ? ORDER BY s.freq", (u["id"] if u else -1,))
        self.reply(200, {"stations": [self.summary(r, r["oname"]) for r in rows]})

    def get_station(self, sid):
        store, u = self.server.store, self.user(required=False)
        r = store.q("SELECT s.*, u.name AS oname FROM stations s JOIN users u ON u.id = s.owner_id "
                    "WHERE s.id = ?", (sid,), one=True)
        if not r or (not r["public"] and (not u or u["id"] != r["owner_id"])):
            raise ApiErr(404, "Станция не найдена")
        st = self.summary(r, r["oname"])
        st["tracks"] = json.loads(r["tracks"])
        st["sources"] = json.loads(r["sources"]) if (u and u["id"] == r["owner_id"]) else []
        self.reply(200, {"station": st})

    def check_freq(self, freq, skip_id=None):
        for r in self.server.store.q("SELECT id, name, freq FROM stations"):
            if r["id"] != skip_id and abs(r["freq"] - freq) < MIN_GAP - 1e-9:
                raise ApiErr(409, f"Частота {freq:.1f} занята станцией «{r['name']}»")

    def create_station(self):
        store, u = self.server.store, self.user()
        s = clean_station(self.read_json(), creating=True)
        sid, now = secrets.token_hex(6), time.time()
        with self.server.station_lock:
            n = store.q("SELECT COUNT(*) AS n FROM stations WHERE owner_id = ?", (u["id"],), one=True)["n"]
            if n >= MAX_STATIONS_PER_USER:
                raise ApiErr(403, f"Не больше {MAX_STATIONS_PER_USER} станций на аккаунт")
            self.check_freq(s["freq"])
            store.q("INSERT INTO stations VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (sid, u["id"], s["name"], s["freq"], s["desc"], s["public"], json.dumps(s["settings"]),
                     json.dumps(s["sources"], ensure_ascii=False), json.dumps(s["tracks"], ensure_ascii=False),
                     1, now, now), commit=True)
        self.reply(200, {"id": sid, "rev": 1})

    def owned(self, sid):
        u = self.user()
        r = self.server.store.q("SELECT * FROM stations WHERE id = ?", (sid,), one=True)
        if not r:
            raise ApiErr(404, "Станция не найдена")
        if r["owner_id"] != u["id"]:
            raise ApiErr(403, "Это чужая станция")
        return r

    def update_station(self, sid):
        r = self.owned(sid)
        s = clean_station(self.read_json(), creating=False)
        cols = {"name": "name", "desc": "descr", "freq": "freq", "public": "public"}
        sets, args = [], []
        for k, col in cols.items():
            if k in s:
                sets.append(f"{col} = ?")
                args.append(s[k])
        for k in ("settings", "sources", "tracks"):
            if k in s:
                sets.append(f"{k} = ?")
                args.append(json.dumps(s[k], ensure_ascii=False))
        if not sets:
            return self.reply(200, {"id": sid, "rev": r["rev"]})
        sets += ["rev = rev + 1", "updated = ?"]
        args += [time.time(), sid]
        with self.server.station_lock:
            if "freq" in s:
                self.check_freq(s["freq"], skip_id=sid)
            self.server.store.q(f"UPDATE stations SET {', '.join(sets)} WHERE id = ?", args, commit=True)
        self.reply(200, {"id": sid, "rev": r["rev"] + 1})

    def delete_station(self, sid):
        self.owned(sid)
        self.server.store.q("DELETE FROM stations WHERE id = ?", (sid,), commit=True)
        self.reply(200, {"ok": True})


def main():
    ap = argparse.ArgumentParser(description="Сервер WaveRadio")
    ap.add_argument("--host", default="127.0.0.1", help="адрес (по умолчанию только этот компьютер)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--db", default=str(Path(__file__).with_name("radio_server.db")))
    ap.add_argument("--invite", default="", help="код приглашения для регистрации")
    ap.add_argument("--no-register", action="store_true", help="закрыть регистрацию новых аккаунтов")
    ap.add_argument("--behind-proxy", action="store_true", help="брать IP из X-Forwarded-For (за ngrok)")
    ap.add_argument("--verbose", action="store_true")
    cfg = ap.parse_args()
    srv = Server((cfg.host, cfg.port), cfg, Store(cfg.db))
    print(f"WaveRadio server: http://{cfg.host}:{cfg.port}")
    print("База:", cfg.db)
    if cfg.invite:
        print("Регистрация только по коду приглашения.")
    if cfg.host not in ("127.0.0.1", "localhost"):
        print("ВНИМАНИЕ: сервер слушает не только этот компьютер. Для интернета лучше ngrok (https).")
    print("Для интернета: ngrok http", cfg.port, "(и --behind-proxy)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановлен.")


if __name__ == "__main__":
    main()
