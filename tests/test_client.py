"""Тесты нормализации адреса сервера."""
import unittest

from waveradio.net.client import DEFAULT_LOCAL_URL, normalize_url


class UrlTests(unittest.TestCase):
    def test_empty_is_local(self):
        self.assertEqual(normalize_url(""), DEFAULT_LOCAL_URL)
        self.assertEqual(normalize_url("   "), DEFAULT_LOCAL_URL)

    def test_adds_scheme(self):
        self.assertEqual(normalize_url("127.0.0.1:8765"), "http://127.0.0.1:8765")
        self.assertEqual(normalize_url("localhost:8765"), "http://localhost:8765")
        self.assertEqual(normalize_url("example.ngrok-free.app"), "https://example.ngrok-free.app")

    def test_strips_noise(self):
        self.assertEqual(normalize_url(" https://x.ngrok-free.app/ "), "https://x.ngrok-free.app")
        self.assertEqual(normalize_url("https://x.ngrok-free.app/api/ping"),
                         "https://x.ngrok-free.app")
        self.assertEqual(normalize_url("//x.ngrok-free.app"), "https://x.ngrok-free.app")
        self.assertEqual(normalize_url("http://0.0.0.0:8765"), "http://127.0.0.1:8765")


if __name__ == "__main__":
    unittest.main()
