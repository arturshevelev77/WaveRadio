"""Диалог создания и редактирования станции."""
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QDialog, QDoubleSpinBox, QFormLayout,
                               QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                               QPlainTextEdit, QPushButton, QSpinBox, QVBoxLayout)

from ...config import station_sources
from ...media.youtube import resolve_sources
from ..theme import QSS

class StationDialog(QDialog):
    """Дружелюбный редактор станции (создание / настройка внутри станции)."""
    resolved = Signal(object, str)

    def __init__(self, parent, cfg, eng, station=None, on_server=False):
        super().__init__(parent)
        self.cfg, self.eng = cfg, eng
        self.station = station
        self.on_server = on_server
        self.result_payload = None
        self.setWindowTitle("Новая станция" if not station else f"Станция: {station['name']}")
        self.resize(500, 520)
        self.setStyleSheet(QSS)
        self.resolved.connect(self._on_resolved, Qt.ConnectionType.QueuedConnection)

        lay = QVBoxLayout(self)
        form = QFormLayout()
        form.setVerticalSpacing(10)

        self.ed_name = QLineEdit(station["name"] if station else "")
        self.ed_name.setPlaceholderText("Например: Ночной синтвейв")
        form.addRow("Название", self.ed_name)

        self.sp_freq = QDoubleSpinBox()
        self.sp_freq.setRange(float(cfg["band_min"]), float(cfg["band_max"]))
        self.sp_freq.setSingleStep(0.1)
        self.sp_freq.setDecimals(1)
        self.sp_freq.setSuffix(" МГц")
        self.sp_freq.setValue(float(station["freq"]) if station else self._free_freq())
        form.addRow("Частота FM", self.sp_freq)

        self.ed_desc = QLineEdit(station.get("desc", "") if station else "")
        self.ed_desc.setPlaceholderText("Короткое описание (необязательно)")
        form.addRow("Описание", self.ed_desc)

        srcs = station_sources(station) if station else []
        self.ed_sources = QPlainTextEdit("\n".join(srcs))
        self.ed_sources.setPlaceholderText("По одному на строку: поисковый запрос или ссылка на плейлист YouTube Music")
        self.ed_sources.setFixedHeight(90)
        form.addRow("Источники музыки", self.ed_sources)

        st_set = (station.get("settings") or {}) if station else {}
        self.chk_shuffle = QCheckBox("Перемешивать треки в эфире")
        self.chk_shuffle.setChecked(bool(st_set.get("shuffle", True)))
        form.addRow("", self.chk_shuffle)

        dur_row = QHBoxLayout()
        self.sp_min = QSpinBox()
        self.sp_min.setRange(0, 10)
        self.sp_min.setSuffix(" мин")
        self.sp_min.setValue(int(st_set.get("minlen", 1)))
        self.sp_max = QSpinBox()
        self.sp_max.setRange(3, 30)
        self.sp_max.setSuffix(" мин")
        self.sp_max.setValue(int(st_set.get("maxlen", 12)))
        dur_row.addWidget(QLabel("от"))
        dur_row.addWidget(self.sp_min)
        dur_row.addWidget(QLabel("до"))
        dur_row.addWidget(self.sp_max)
        dur_row.addStretch()
        form.addRow("Длина треков", dur_row)

        self.chk_public = QCheckBox("Публичная станция (слышат все на сервере)")
        self.chk_public.setChecked(bool(station.get("public", True)) if station else True)
        self.chk_public.setVisible(on_server)
        form.addRow("", self.chk_public)

        lay.addLayout(form)
        self.lbl_status = QLabel("")
        self.lbl_status.setStyleSheet("color:#9b9ba6;")
        self.lbl_status.setWordWrap(True)
        lay.addWidget(self.lbl_status)

        btns = QHBoxLayout()
        self.btn_save = QPushButton("Сохранить станцию" if not on_server else "Сохранить и опубликовать")
        self.btn_save.setObjectName("primary")
        self.btn_save.clicked.connect(self._save)
        btn_cancel = QPushButton("Отмена")
        btn_cancel.clicked.connect(self.reject)
        btns.addStretch()
        btns.addWidget(btn_cancel)
        btns.addWidget(self.btn_save)
        lay.addLayout(btns)

    def _free_freq(self):
        used = {round(float(s["freq"]), 1) for s in self.eng.stations}
        f = 88.0
        while f <= 107.8:
            if all(abs(f - u) >= 0.4 for u in used):
                return round(f, 1)
            f = round(f + 0.3, 1)
        return 100.0

    def _save(self):
        name = self.ed_name.text().strip()
        if not name:
            QMessageBox.warning(self, "Станция", "Введите название станции.")
            return
        srcs = [x.strip() for x in self.ed_sources.toPlainText().splitlines() if x.strip()]
        if not srcs and not (self.station and self.station.get("tracks")):
            QMessageBox.warning(self, "Станция", "Укажите хотя бы один источник музыки.")
            return
        freq = round(float(self.sp_freq.value()), 1)
        settings = {
            "shuffle": self.chk_shuffle.isChecked(),
            "minlen": int(self.sp_min.value()),
            "maxlen": int(self.sp_max.value()),
        }
        payload = {
            "name": name,
            "freq": freq,
            "desc": self.ed_desc.text().strip(),
            "public": self.chk_public.isChecked(),
            "settings": settings,
            "sources": srcs,
        }
        if not self.on_server:
            payload["src"] = srcs[0] if srcs else ""
            self.result_payload = payload
            self.accept()
            return

        self.btn_save.setEnabled(False)
        self.lbl_status.setText("Ищем треки на YouTube Music и проверяем сервер...")

        def worker():
            try:
                tracks = resolve_sources(
                    srcs, self.cfg.get("cookies_browser", ""),
                    min_min=settings["minlen"], max_min=settings["maxlen"],
                )
                if not tracks:
                    raise RuntimeError("Не удалось найти подходящие треки по этим источникам")
                payload["tracks"] = tracks
                cl = self.eng.client()
                if self.station and self.station.get("id"):
                    cl.update_station(self.station["id"], payload)
                else:
                    cl.create_station(payload)
                self.resolved.emit(payload, "")
            except Exception as ex:
                self.resolved.emit(None, str(ex))

        threading.Thread(target=worker, daemon=True).start()

    def _on_resolved(self, payload, err):
        self.btn_save.setEnabled(True)
        if err:
            self.lbl_status.setText(f"Ошибка: {err}")
            QMessageBox.warning(self, "Станция", err)
            return
        self.result_payload = payload
        self.accept()
