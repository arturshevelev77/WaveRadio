"""Запуск приложения WaveRadio."""
import importlib.util
import sys

from PySide6.QtWidgets import QApplication

from .config import APP, load_config
from .engine import Engine
from .ui.window import Window


def main():
    if importlib.util.find_spec("yt_dlp") is None:
        print("Не найден yt-dlp. Установите: pip install yt-dlp")
        sys.exit(1)
    app = QApplication(sys.argv)
    app.setApplicationName(APP)
    cfg = load_config()
    eng = Engine(cfg)
    w = Window(eng, cfg)
    w.show()
    w.setFocus()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
