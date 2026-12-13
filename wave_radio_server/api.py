"""HTTP API сервера WaveRadio."""
import hmac
import json
import re
import secrets
import sqlite3
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler

from .config import (ITERS, MAX_BODY, MAX_STATIONS_PER_USER, MIN_GAP, NAME_RE,
                     VERSION)
from .security import hash_pw, new_session, session_user, sha, verify_password
from .validation import ApiErr, clean_station

HOME_HTML = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>WaveRadio Server</title>
<style>
  body {{ margin:0; min-height:100vh; display:grid; place-items:center;
         background:radial-gradient(circle at 30% 20%, #21335c, #0d1018 60%);
         color:#ececf1; font:16px/1.5 system-ui, Segoe UI, sans-serif; }}
  main {{ max-width:560px; padding:32px; border:1px solid #ffffff22;
          border-radius:20px; background:#ffffff0d; backdrop-filter:blur(12px); }}
  h1 {{ margin:0 0 8px; font-size:32px; letter-spacing:-.5px; }}
  .ok {{ color:#4cd964; font-weight:700; }}
  code {{ background:#ffffff14; padding:2px 6px; border-radius:6px; }}
  p {{ color:#b9bcc9; }}
</style></head>
<body><main>
  <h1>WaveRadio Server</h1>
  <p class="ok">Сервер работает.</p>
  <p>Версия: <b>{version}</b><br>Регистрация: <b>{registration}</b></p>
  <p>Откройте приложение WaveRadio и оставьте адрес
     <code>http://127.0.0.1:8765</code> — подключение произойдёт само.</p>
</main></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "WaveRadio"
    protocol_version = "HTTP/1.1"
    timeout = 30          # не держим поток, если клиент завис на середине запроса

    def log_message(self, fmt, *a):
        if self.server.cfg.verbose:
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % a))

    # ------------------------------------------------------------------ ответы
    def reply(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def reply_html(self, code, html):
        body = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.close_connection:
            self.send_header("Connection", "close")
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

    # ------------------------------------------------------------------ авторизация
    def ip(self):
        if self.server.cfg.behind_proxy:
            xf = self.headers.get("X-Forwarded-For")
            if xf:
                return xf.split(",")[0].strip()[:64]
        return self.client_address[0]

    def token(self):
        h = self.headers.get("Authorization", "")
        return h[7:].strip() if h.startswith("Bearer ") else ""

    def user(self, required=True):
        row = session_user(self.server.store, self.token())
        if row:
            return {"id": row["id"], "name": row["name"]}
        if required:
            raise ApiErr(401, "Нужно войти в аккаунт")
        return None

    # ------------------------------------------------------------------ маршруты
    def do_GET(self): self.route("GET")
    def do_POST(self): self.route("POST")
    def do_PUT(self): self.route("PUT")
    def do_DELETE(self): self.route("DELETE")

    def route(self, method):
        try:
            if not self.server.rate_ok(self.ip()):
                raise ApiErr(429, "Слишком много запросов, подождите минуту")
            parts = urllib.parse.urlsplit(self.path)
            path = parts.path.rstrip("/")
            self.query = urllib.parse.parse_qs(parts.query)
            self.dispatch(method, path)
        except ApiErr as e:
            # На ошибке закрываем соединение: тело запроса могло остаться
            # непрочитанным (лимит, 404) и иначе попадёт в следующий запрос.
            self.close_connection = True
            self.reply(e.code, {"error": e.msg})
        except Exception as e:                      # noqa: BLE001
            sys.stderr.write("server error: %r\n" % (e,))
            self.close_connection = True
            self.reply(500, {"error": "Внутренняя ошибка сервера"})

    def dispatch(self, method, path):
        cfg, store = self.server.cfg, self.server.store
        if method == "GET" and path in ("", "/"):
            reg = ("закрыта" if cfg.no_register
                   else "по приглашению" if cfg.invite else "открыта")
            return self.reply_html(200, HOME_HTML.format(version=VERSION, registration=reg))
        if method == "GET" and path == "/api/ping":
            return self.reply(200, {"ok": True, "app": "WaveRadio", "time": time.time(),
                                    "version": VERSION, "register": not cfg.no_register,
                                    "invite": bool(cfg.invite)})
        if method == "POST" and path == "/api/register":
            return self.register()
        if method == "POST" and path == "/api/login":
            return self.login()
        if method == "POST" and path == "/api/logout":
            if self.token():
                store.q("DELETE FROM sessions WHERE th = ?", (sha(self.token()),), commit=True)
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

    # ------------------------------------------------------------------ аккаунты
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
            raise ApiErr(409, "Такое имя уже занято") from None
        uid = store.q("SELECT id FROM users WHERE name = ?", (name,), one=True)["id"]
        self.reply(200, {"token": new_session(store, uid), "name": name})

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
            good = verify_password(pw, row)
        else:
            hash_pw(pw, b"0" * 16)                       # одинаковое время для несуществующего имени
            good = False
        if not good:
            self.server.fail(keys)
            raise ApiErr(401, "Неверное имя или пароль")
        self.server.ok(keys)
        self.reply(200, {"token": new_session(store, row["id"]), "name": row["name"]})

    # ------------------------------------------------------------------ станции
    @staticmethod
    def summary(r, owner, full=False, is_owner=False):
        tracks = json.loads(r["tracks"])
        out = {"id": r["id"], "owner": owner, "name": r["name"], "freq": r["freq"],
               "desc": r["descr"], "public": bool(r["public"]),
               "settings": json.loads(r["settings"]), "rev": r["rev"],
               "count": len(tracks), "updated": r["updated"]}
        if full:
            out["tracks"] = tracks
            out["sources"] = json.loads(r["sources"]) if is_owner else []
        return out

    def list_stations(self):
        store, u = self.server.store, self.user(required=False)
        full = self.query.get("full", ["0"])[0].lower() in ("1", "true", "yes")
        rows = store.q(
            "SELECT s.*, u.name AS oname FROM stations s JOIN users u ON u.id = s.owner_id "
            "WHERE s.public = 1 OR s.owner_id = ? ORDER BY s.freq",
            (u["id"] if u else -1,))
        self.reply(200, {"stations": [
            self.summary(r, r["oname"], full, bool(u and u["id"] == r["owner_id"]))
            for r in rows]})

    def get_station(self, sid):
        store, u = self.server.store, self.user(required=False)
        r = store.q("SELECT s.*, u.name AS oname FROM stations s JOIN users u ON u.id = s.owner_id "
                    "WHERE s.id = ?", (sid,), one=True)
        if not r or (not r["public"] and (not u or u["id"] != r["owner_id"])):
            raise ApiErr(404, "Станция не найдена")
        st = self.summary(r, r["oname"], full=True, is_owner=bool(u and u["id"] == r["owner_id"]))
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
                    (sid, u["id"], s["name"], s["freq"], s["desc"], s["public"],
                     json.dumps(s["settings"]),
                     json.dumps(s["sources"], ensure_ascii=False),
                     json.dumps(s["tracks"], ensure_ascii=False),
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


__all__ = ["Handler", "ApiErr"]
