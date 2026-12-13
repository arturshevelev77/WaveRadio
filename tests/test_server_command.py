"""Команда запуска локального сервера в обычном и собранном (frozen) режиме."""
import sys
import unittest
from unittest import mock

from waveradio.net.connection import ConnectionManager


class ServerCommandTests(unittest.TestCase):
    def _cmd(self, frozen):
        mgr = ConnectionManager.__new__(ConnectionManager)
        with mock.patch.object(sys, "frozen", frozen, create=True):
            cmd, _cwd, _env = mgr._server_command(8800)
        return cmd

    def test_frozen_runs_itself_in_serve_mode(self):
        cmd = self._cmd(True)
        self.assertEqual(cmd[0], sys.executable)
        self.assertEqual(cmd[1], "--serve-local")
        self.assertIn("--port", cmd)
        self.assertIn("8800", cmd)

    def test_source_runs_server_module(self):
        cmd = self._cmd(False)
        self.assertEqual(cmd[1:3], ["-m", "wave_radio_server"])
        self.assertNotIn("--serve-local", cmd)


if __name__ == "__main__":
    unittest.main()
