"""Автоматическое подключение клиента к серверу.

Пользователю не нужно вручную запускать сервер, искать порт или писать
``http://``. Менеджер сам:

* нормализует адрес;
* проверяет, отвечает ли сервер WaveRadio;
* если адрес локальный и сервер не запущен — поднимает его в фоне;
* если порт занят чужой программой — находит свободный;
* переиспользует уже запущенный сервер на соседнем порту.
"""
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path

from ..config import BASE, SERVER_LOG, save_config
from .client import DEFAULT_LOCAL_URL, ServerClient, normalize_url

PROJECT_ROOT = Path(__file__).resolve().parents[2]
START_PORTS = (8765, 8766, 8767, 8768, 8769, 8770, 8771, 8772, 8773, 8774)
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class ConnectionManager:
    def __init__(self, cfg):
        self.cfg = cfg
        self.url = normalize_url(cfg.get("server_url"))
        self.status = "unknown"          # unknown | online | offline | starting
        self.last_error = ""
        self.info = {}
        self.started_here = False
        self._proc = None
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ клиент
    def client(self, token=None):
        return ServerClient(self.url, self.cfg.get("server_token", "") if token is None else token)

    def is_local(self, url=None):
        host = (urllib.parse.urlsplit(url or self.url).hostname or "").lower()
        return host in ("localhost", "127.0.0.1", "0.0.0.0", "::1", "::")

    def _save_url(self, url):
        self.url = normalize_url(url)
        if self.cfg.get("server_url") != self.url:
            self.cfg["server_url"] = self.url
            save_config(self.cfg)

    # ------------------------------------------------------------------ проверка
    def ping(self, timeout=3.0):
        try:
            info = ServerClient(self.url).ping(timeout=timeout)
            if not isinstance(info, dict) or not info.get("ok"):
                raise RuntimeError("по этому адресу отвечает не WaveRadio")
            self.info = info
            self.status = "online"
            self.last_error = ""
            return info
        except Exception as ex:
            self.status = "offline"
            self.last_error = str(ex)
            return None

    def ensure_online(self, timeout=8.0):
        """Гарантирует рабочий сервер. Возвращает ответ /api/ping."""
        with self._lock:
            self._save_url(self.cfg.get("server_url") or DEFAULT_LOCAL_URL)
            local = self.is_local(self.url)
            # Для локального адреса не ждём HTTP-таймаут, если порт просто закрыт.
            if local and not self._port_open(self._preferred_port()):
                self.status, self.last_error = "offline", "локальный сервер не запущен"
            else:
                info = self.ping(timeout=min(3.0, max(0.8, timeout)))
                if info:
                    return info
            if not local:
                raise RuntimeError(
                    f"Не удалось подключиться к {self.url}. {self.last_error}")
            if not self.cfg.get("auto_start_server", True):
                raise RuntimeError(
                    "Локальный сервер не запущен. Запустите python radio_server.py "
                    "или включите автозапуск в настройках.")
            return self._start_local(timeout)

    # ------------------------------------------------------------------ локальный сервер
    def _preferred_port(self):
        try:
            return urllib.parse.urlsplit(self.url).port or START_PORTS[0]
        except ValueError:
            return START_PORTS[0]

    @staticmethod
    def _port_open(port):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                return True
        except OSError:
            return False

    def _find_existing(self, ports=None):
        # Проверяем только реально ожидаемые порты: полный перебор на Windows
        # заметно тормозит запуск приложения.
        ports = list(ports or [self._preferred_port()])
        for port in ports:
            if not self._port_open(port):
                continue
            url = f"http://127.0.0.1:{port}"
            try:
                info = ServerClient(url).ping(timeout=1.2)
                if not isinstance(info, dict) or not info.get("ok"):
                    continue
            except Exception:
                continue
            self._save_url(url)
            self.status, self.last_error, self.info = "online", "", info
            return info
        return None

    @staticmethod
    def _free_port():
        for port in START_PORTS:
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                    s.bind(("127.0.0.1", port))
                    return port
            except OSError:
                continue
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    def _server_command(self, port):
        root = PROJECT_ROOT
        env = dict(os.environ)
        env["PYTHONPATH"] = str(root) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        db = (root / "radio_server.db") if (root / "wave_radio.py").exists() \
            else (BASE / "radio_server.db")
        common = ["--host", "127.0.0.1", "--port", str(port), "--db", str(db), "--watch-stdin"]
        if getattr(sys, "frozen", False):
            # В собранной версии (PyInstaller, в т.ч. AppImage) исходников сервера
            # нет, поэтому запускаем сами себя в режиме сервера.
            cmd = [sys.executable, "--serve-local"] + common
        elif (root / "wave_radio_server" / "__main__.py").exists():
            cmd = [sys.executable, "-m", "wave_radio_server"] + common
        else:
            script = root / "radio_server.py"
            cmd = [sys.executable, str(script)] + common
        return cmd, (root if root.exists() else Path.cwd()), env

    def _tail_log(self, lines=6):
        for enc in ("utf-8", "cp1251"):
            try:
                text = SERVER_LOG.read_text(encoding=enc, errors="replace")
                return "\n".join(text.strip().splitlines()[-lines:])
            except Exception:
                continue
        return ""

    def _start_local(self, timeout=8.0):
        existing = self._find_existing()
        if existing:
            return existing
        port = self._free_port()
        cmd, cwd, env = self._server_command(port)
        self.status = "starting"
        SERVER_LOG.parent.mkdir(parents=True, exist_ok=True)
        try:
            log = open(SERVER_LOG, "ab", buffering=0)
            self._proc = subprocess.Popen(
                cmd, cwd=str(cwd), env=env, stdin=subprocess.PIPE,
                stdout=log, stderr=log, creationflags=CREATE_NO_WINDOW,
                start_new_session=(os.name != "nt"),
            )
            log.close()
            self.started_here = True
        except Exception as ex:
            self.status = "offline"
            self.last_error = str(ex)
            raise RuntimeError(f"Не удалось запустить локальный сервер: {ex}") from None

        self.url = f"http://127.0.0.1:{port}"
        deadline = time.time() + max(3.0, timeout)
        while time.time() < deadline:
            info = self.ping(timeout=0.8)
            if info:
                self._save_url(self.url)
                return info
            if self._proc.poll() is not None:
                # Возможно, параллельный запуск уже занял порт — проверим ещё раз.
                again = self._find_existing([port, START_PORTS[0]])
                if again:
                    return again
                break
            time.sleep(0.2)

        self.status = "offline"
        tail = self._tail_log()
        detail = f"\n{tail}" if tail else ""
        self.last_error = (
            f"Локальный сервер не ответил. Подробности: {SERVER_LOG}{detail}")
        raise RuntimeError(self.last_error)

    def shutdown(self):
        """Останавливает сервер, только если его запустило это приложение."""
        proc = self._proc
        if not proc or proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        self._proc = None
