#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WaveRadio: точка входа.

Запуск:  python wave_radio.py

Локальный сервер запускается автоматически при первом обращении клиента —
отдельно запускать radio_server.py не нужно.

Флаг --serve-local запускает только сервер (его использует собранная версия,
где нет отдельных .py-файлов сервера).
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _run():
    if "--serve-local" in sys.argv[1:]:
        from wave_radio_server.__main__ import main as serve
        args = [a for a in sys.argv[1:] if a != "--serve-local"]
        raise SystemExit(serve(args))
    from waveradio.app import main
    main()


if __name__ == "__main__":
    _run()
