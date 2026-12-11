#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WaveRadio Server: точка входа.

Обычно запускать вручную не нужно: клиент поднимает локальный сервер сам.
Для друзей через интернет:

    python radio_server.py --host 127.0.0.1 --port 8765
    ngrok http 8765

и вставьте https-ссылку ngrok в настройках приложения.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from wave_radio_server.__main__ import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
