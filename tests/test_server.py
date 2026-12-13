"""Сквозные тесты сервера без внешних зависимостей."""
import http.client
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from waveradio.net.client import ServerClient
from wave_radio_server.__main__ import resolve_invite
from wave_radio_server.config import ServerConfig
from wave_radio_server.server import create_server

TRACK = {"id": "dQw4w9WgXcQ", "title": "Test", "artist": "Artist", "dur": 180.0}


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cfg = ServerConfig(host="127.0.0.1", port=0,
                           db=str(Path(cls.tmp.name) / "test.db"))
        cls.srv = create_server(cfg)
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        cls.thread = threading.Thread(target=cls.srv.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.thread.join(timeout=3)
        cls.tmp.cleanup()

    def req(self, method, path, data=None, token=""):
        body = json.dumps(data).encode() if data is not None else None
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        r = urllib.request.Request(self.base + path, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode())

    def test_flow(self):
        status, ping = self.req("GET", "/api/ping")
        self.assertEqual(status, 200)
        self.assertEqual(ping["app"], "WaveRadio")
        self.assertTrue(ping["register"])

        status, alice = self.req("POST", "/api/register",
                                 {"name": "alice", "password": "password123"})
        self.assertEqual(status, 200, alice)
        at = alice["token"]
        self.assertEqual(self.req("POST", "/api/register",
                                  {"name": "alice", "password": "password123"})[0], 409)

        self.assertEqual(self.req("POST", "/api/login",
                                  {"name": "alice", "password": "wrong-pass"})[0], 401)
        status, login = self.req("POST", "/api/login",
                                 {"name": "alice", "password": "password123"})
        self.assertEqual(status, 200)
        at = login["token"]

        payload = {"name": "Test FM", "freq": 101.5, "desc": "desc",
                   "public": True, "settings": {"shuffle": True},
                   "sources": ["test music"], "tracks": [TRACK]}
        status, created = self.req("POST", "/api/stations", payload, at)
        self.assertEqual(status, 200, created)
        sid = created["id"]

        self.assertEqual(self.req("POST", "/api/stations", payload, at)[0], 409)

        status, listing = self.req("GET", "/api/stations")
        self.assertEqual(status, 200)
        self.assertEqual(len(listing["stations"]), 1)
        self.assertEqual(listing["stations"][0]["count"], 1)
        self.assertNotIn("tracks", listing["stations"][0])

        status, full = self.req("GET", "/api/stations?full=1", token=at)
        st = full["stations"][0]
        self.assertEqual(st["tracks"][0]["id"], TRACK["id"])
        self.assertEqual(st["sources"], ["test music"])

        status, bob = self.req("POST", "/api/register",
                               {"name": "bob", "password": "password123"})
        self.assertEqual(status, 200, bob)
        bt = bob["token"]
        status, full_bob = self.req("GET", "/api/stations?full=1", token=bt)
        self.assertEqual(full_bob["stations"][0]["tracks"][0]["id"], TRACK["id"])
        self.assertEqual(full_bob["stations"][0]["sources"], [])

        self.assertEqual(self.req("PUT", f"/api/stations/{sid}",
                                  {"name": "Hacked"}, bt)[0], 403)
        self.assertEqual(self.req("DELETE", f"/api/stations/{sid}", token=bt)[0], 403)

        status, updated = self.req("PUT", f"/api/stations/{sid}",
                                   {"name": "Test FM 2", "freq": 102.5}, at)
        self.assertEqual(status, 200, updated)
        self.assertEqual(updated["rev"], 2)

        self.assertEqual(self.req("DELETE", f"/api/stations/{sid}", token=at)[0], 200)
        self.assertEqual(self.req("GET", f"/api/stations/{sid}")[0], 404)

    def test_validation(self):
        status, _ = self.req("GET", "/api/stations/0123456789ab")
        self.assertEqual(status, 404)
        self.assertEqual(self.req("POST", "/api/register",
                                  {"name": "x", "password": "short"})[0], 400)

    def test_error_closes_connection(self):
        # Тело запроса при ошибке не читается, поэтому соединение должно
        # закрыться, а не превращаться в мусорный следующий запрос.
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=5)
        try:
            conn.request("POST", "/api/nope", body=json.dumps({"x": 1}),
                         headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            self.assertEqual(resp.status, 404)
            self.assertEqual((resp.getheader("Connection") or "").lower(), "close")
            resp.read()
        finally:
            conn.close()

    def test_client_contract(self):
        cl = ServerClient(self.base)
        self.assertTrue(cl.ping()["ok"])
        user = cl.register("carol", "password123")
        cl.token = user["token"]
        payload = {"name": "Client FM", "freq": 99.9, "desc": "",
                   "public": True, "settings": {}, "sources": ["test"],
                   "tracks": [TRACK]}
        sid = cl.create_station(payload)["id"]
        stations = cl.list_stations(full=True)
        station = next(s for s in stations if s["id"] == sid)
        self.assertEqual(station["tracks"][0]["id"], TRACK["id"])
        self.assertEqual(cl.get_station(sid)["name"], "Client FM")
        cl.delete_station(sid)
        self.assertNotIn(sid, [s["id"] for s in cl.list_stations()])


class InviteTests(unittest.TestCase):
    def test_generated(self):
        first, second = resolve_invite(""), resolve_invite("")
        self.assertTrue(first)
        self.assertNotEqual(first, second)

    def test_explicit_and_none(self):
        self.assertEqual(resolve_invite("МОЙ_КОД"), "МОЙ_КОД")
        self.assertIsNone(resolve_invite(None))


if __name__ == "__main__":
    unittest.main()
