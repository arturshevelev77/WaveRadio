#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WaveRadio: точка входа.

Запуск:  python wave_radio.py

Локальный сервер запускается автоматически при первом обращении клиента —
отдельно запускать radio_server.py не нужно.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from waveradio.app import main  # noqa: E402

if __name__ == "__main__":
    main()
