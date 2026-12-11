"""HTTP-клиент сервера WaveRadio.

Клиент максимально снисходителен к тому, что вводит пользователь:
``ngrok-free.app``, ``localhost:8765/``, ссылка с ``/api/...`` — всё приводится
к нормальному базовому адресу.
"""
import json
import re
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_LOCAL_URL = "http://127.0.0.1:8765"
_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")
_IP_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")


def _is_local_host(host):
    host = (host or "").lower()
    return host in ("localhost", "127.0.0.1", "0.0.0.0", "::1", "::") or bool(_IP_RE.match(host))


def normalize_url(raw):
    """Приводит любой пользовательский ввод к виду ``scheme://host[:port][/path]``."""
    s = str(raw or "").strip().strip('"').strip("'")
    if not s:
        return DEFAULT_LOCAL_URL
    if s.startswith("//"):
        s = "https:" + s
    if not _SCHEME_RE.match(s):
        host_part = s.split("/", 1)[0].rsplit("@", 1)[-1]
        host = host_part.split(":", 1)[0].lower()
        s = ("http://" if _is_local_host(host) else "https://") + s
    try:
        parts = urllib.parse.urlsplit(s)
        port = parts.port
    except ValueError:
        return DEFAULT_LOCAL_URL
    scheme = (parts.scheme or "http").lower()
    host = parts.hostname or "127.0.0.1"
    if host in ("0.0.0.0", "::"):
        host = "127.0.0.1"
    netloc = f"[{host}]" if ":" in host else host
    if port:
        netloc += f":{port}"
    path = parts.path.rstrip("/")
    if path == "/api":
        path = ""
    elif "/api/" in path:
        path = path.split("/api/", 1)[0]
    return urllib.parse.urlunsplit((scheme, netloc, path, "", ""))


class ServerClient:
    """Клиент для wave_radio_server (локально или через ngrok)."""

    def __init__(self, base_url="", token=""):
        self.base_url = normalize_url(base_url)
        self.token = token or ""

    def __repr__(self):
        return f"ServerClient({self.base_url!r})"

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
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="replace")
            try:
                msg = json.loads(raw).get("error") or f"HTTP {e.code}"
            except Exception:
                msg = f"HTTP {e.code}"
            raise RuntimeError(msg) from None
        except urllib.error.URLError as e:
            raise RuntimeError(f"Нет связи с сервером ({self.base_url}): {e.reason}") from None
        except Exception as e:
            raise RuntimeError(f"Нет связи с сервером ({self.base_url}): {e}") from None

    def ping(self, timeout=5):
        return self.req("GET", "/api/ping", timeout=timeout)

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

    def list_stations(self, full=False):
        path = "/api/stations?full=1" if full else "/api/stations"
        return self.req("GET", path).get("stations", [])

    def get_station(self, sid):
        return self.req("GET", f"/api/stations/{sid}").get("station")

    def create_station(self, payload):
        return self.req("POST", "/api/stations", payload, timeout=15)

    def update_station(self, sid, payload):
        return self.req("PUT", f"/api/stations/{sid}", payload, timeout=15)

    def delete_station(self, sid):
        return self.req("DELETE", f"/api/stations/{sid}")
