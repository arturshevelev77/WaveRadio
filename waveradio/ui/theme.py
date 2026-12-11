"""Общие визуальные константы и помощники интерфейса."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFontDatabase
from PySide6.QtWidgets import QApplication

from ..colors import clamp

MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
          "сентября", "октября", "ноября", "декабря"]
DAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
AL, AR_, AC, AV = (Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignRight,
                   Qt.AlignmentFlag.AlignHCenter, Qt.AlignmentFlag.AlignVCenter)

def qcol(rgb, a=255):
    return QColor(int(clamp(rgb[0], 0, 255)), int(clamp(rgb[1], 0, 255)),
                  int(clamp(rgb[2], 0, 255)), int(clamp(a, 0, 255)))


def wrap_lines(text, fm, width, maxlines):
    words, lines, cur = text.split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if fm.horizontalAdvance(t) <= width or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    if len(lines) > maxlines:
        lines = lines[:maxlines - 1] + [" ".join(lines[maxlines - 1:])]
    return [fm.elidedText(l, Qt.TextElideMode.ElideRight, width) for l in lines] or [""]

def pick_font(cfg):
    fams = set(QFontDatabase.families())
    style = cfg.get("ui_style", "apple")
    if cfg.get("font"):
        prefs = [cfg["font"]]
    elif style == "winamp":
        prefs = ["Consolas", "JetBrains Mono", "Cascadia Mono", "DejaVu Sans Mono", "Courier New"]
    elif style == "old":
        prefs = ["Georgia", "Palatino", "Times New Roman", "DejaVu Serif", "Segoe UI"]
    else:
        prefs = ["SF Pro Display", "SF Pro Text", "Inter", "Segoe UI Variable Display",
                 "Segoe UI", "Helvetica Neue", "Arial"]
    for f in prefs:
        if f in fams:
            return f
    return QApplication.font().family()

def fmt_time(s):
    s = max(0, int(s))
    return f"{s // 60}:{s % 60:02d}"

QSS = """
QDialog, QWidget { background:#1d1d21; color:#ececf1; font-size:13px; }
QGroupBox { border:1px solid #34343b; border-radius:10px; margin-top:10px; padding:12px 10px 10px 10px; font-weight:bold; }
QGroupBox::title { subcontrol-origin: margin; left:10px; padding:0 4px; color:#b8b8c4; }
QTabWidget::pane { border:1px solid #34343b; border-radius:10px; top:-1px; }
QTabBar::tab { padding:8px 14px; background:transparent; color:#9b9ba6; }
QTabBar::tab:selected { color:white; border-bottom:2px solid #4c8dff; }
QPushButton { background:#33333a; border:none; border-radius:10px; padding:8px 14px; }
QPushButton:hover { background:#41414a; }
QPushButton#primary { background:#3b7cff; color:white; font-weight:bold; }
QPushButton#primary:hover { background:#508bff; }
QPushButton#danger { background:#8a2c34; color:white; }
QPushButton#danger:hover { background:#a63640; }
QLineEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTableWidget {
  background:#28282d; border:1px solid #3a3a42; border-radius:8px; padding:5px 8px; color:#ececf1;
}
QSlider::groove:horizontal { height:4px; background:#3a3a42; border-radius:2px; }
QSlider::sub-page:horizontal { background:#4c8dff; border-radius:2px; }
QSlider::handle:horizontal { background:white; width:16px; margin:-6px 0; border-radius:8px; }
QHeaderView::section { background:#25252a; color:#9b9ba6; border:none; padding:6px; }
QCheckBox::indicator { width:18px; height:18px; }
"""
