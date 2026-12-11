"""HTTP-сервер WaveRadio: лимиты, защита от перебора и запуск."""
import sys
import threading
import time
from collections import defaultdict, deque
from http.server import ThreadingHTTPServer

from .api import Handler
from .config import RATE_PER_MIN, ServerConfig
from .store import Store


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, cfg, store):
        super().__init__(addr, Handler)
        self.cfg, self.store = cfg, store
        self.hits = defaultdict(deque)
        self.fails = {}
        self.glock = threading.Lock()
        self.station_lock = threading.Lock()   # лимит станций и занятость частоты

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

    def server_close(self):
        super().server_close()
        self.store.close()


def _watch_parent(srv):
    """Локальный сервер, запущенный клиентом, живёт пока открыт его stdin-канал."""
    try:
        sys.stdin.buffer.read(1)
    except Exception:
        pass
    srv.shutdown()


def create_server(cfg: ServerConfig):
    """Создаёт готовый к работе сервер (не запускает serve_forever)."""
    store = Store(cfg.db)
    srv = Server((cfg.host, cfg.port), cfg, store)
    if cfg.watch_stdin:
        threading.Thread(target=_watch_parent, args=(srv,), daemon=True).start()
    return srv
