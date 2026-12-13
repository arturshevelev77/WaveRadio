"""Окно настроек: внешний вид, станции, аккаунт, сервер, звук."""
import threading

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontDatabase
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QComboBox, QDialog,
                               QDoubleSpinBox, QFormLayout, QGroupBox,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QMessageBox, QPushButton, QSlider, QSpinBox,
                               QTableWidget, QTableWidgetItem, QTabWidget,
                               QVBoxLayout, QWidget)

from ...config import save_config, station_key, station_sources
from ...media.youtube import prune_cache
from ...net.client import normalize_url
from ..theme import QSS
from .station import StationDialog

class Settings(QDialog):
    pingDone = Signal(object, str)
    authDone = Signal(object, str)
    delDone = Signal(str)

    def __init__(self, win):
        super().__init__(win)
        self.win, self.cfg, self.eng = win, win.cfg, win.eng
        self.setWindowTitle("Настройки WaveRadio")
        self.resize(700, 620)
        self.setStyleSheet(QSS)
        self.pingDone.connect(self._on_ping, Qt.ConnectionType.QueuedConnection)
        self.authDone.connect(self._on_auth, Qt.ConnectionType.QueuedConnection)
        self.delDone.connect(self._on_del_server, Qt.ConnectionType.QueuedConnection)

        self.tabs = QTabWidget()
        lay = QVBoxLayout(self)
        lay.addWidget(self.tabs)

        def page(title):
            w = QWidget()
            f = QFormLayout(w)
            f.setVerticalSpacing(11)
            self.tabs.addTab(w, title)
            return f

        # 1. Внешний вид
        f = page("Внешний вид")
        self.cmb(f, "Стиль интерфейса", "ui_style", [
            ("Apple — современный стеклянный", "apple"),
            ("Winamp — классический плеер", "winamp"),
            ("Retro FM — ламповый приёмник", "old"),
        ])
        self.chk(f, "Размытая обложка трека на фоне", "blur_bg")
        self.chk(f, "Пульсация в такт музыке", "pulse")
        self.chk(f, "Показывать спектр (Cava)", "show_spectrum")
        self.chk(f, "Показывать BPM и настроение", "show_bpm")
        self.chk(f, "Показывать следующий трек", "show_next")
        self.chk(f, "Показывать время в эфире", "show_elapsed")
        self.chk(f, "24-часовой формат часов", "clock_24h")
        self.chk(f, "Секунды в часах", "show_seconds")
        fams = sorted(QFontDatabase.families())
        cb = QComboBox()
        cb.addItem("Авто (под стиль)", "")
        for fam in fams:
            cb.addItem(fam, fam)
        cb.setCurrentIndex(max(0, cb.findData(self.cfg["font"])))
        cb.currentIndexChanged.connect(lambda _: self.set("font", cb.currentData()))
        f.addRow("Шрифт", cb)

        # 2. Станции
        t = QWidget()
        v = QVBoxLayout(t)
        self.lbl_st_hint = QLabel("Станции: локальные и с сервера. Вы можете создавать свои станции и настраивать их.")
        self.lbl_st_hint.setStyleSheet("color:#9b9ba6")
        v.addWidget(self.lbl_st_hint)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["FM", "Название", "Источник / Владелец", "Тип"])
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        v.addWidget(self.table)
        row = QHBoxLayout()
        for label, fn, obj in (
            ("+ Создать станцию", self.create_station, "primary"),
            ("Настроить", self.edit_station, ""),
            ("Удалить", self.delete_station, "danger"),
            ("Обновить с сервера", self.refresh_all, ""),
        ):
            b = QPushButton(label)
            if obj:
                b.setObjectName(obj)
            b.clicked.connect(fn)
            row.addWidget(b)
        v.addLayout(row)
        self.tabs.addTab(t, "Станции")
        self._reload_stations_table()

        # 3. Аккаунт и сервер
        acc_w = QWidget()
        av = QVBoxLayout(acc_w)
        srv_box = QGroupBox("Сервер")
        sf = QFormLayout(srv_box)
        self.ed_srv = QLineEdit(self.cfg.get("server_url", ""))
        self.ed_srv.setPlaceholderText("Оставьте пустым — сервер запустится сам")
        srv_row = QHBoxLayout()
        srv_row.addWidget(self.ed_srv)
        btn_ping = QPushButton("Подключиться")
        btn_ping.clicked.connect(self.check_server)
        srv_row.addWidget(btn_ping)
        sf.addRow("Адрес сервера", srv_row)
        self.lbl_srv_status = QLabel("Можно ничего не настраивать: WaveRadio сам запустит локальный сервер.")
        self.lbl_srv_status.setStyleSheet("color:#9b9ba6")
        self.lbl_srv_status.setWordWrap(True)
        sf.addRow("", self.lbl_srv_status)
        self.chk_use_srv = QCheckBox("Загружать общие станции с сервера")
        self.chk_use_srv.setChecked(bool(self.cfg.get("use_server", True)))
        self.chk_use_srv.toggled.connect(self._toggle_use_server)
        sf.addRow("", self.chk_use_srv)
        self.chk_auto_srv = QCheckBox("Автоматически запускать локальный сервер")
        self.chk_auto_srv.setChecked(bool(self.cfg.get("auto_start_server", True)))
        self.chk_auto_srv.toggled.connect(
            lambda v: self.set("auto_start_server", bool(v)))
        sf.addRow("", self.chk_auto_srv)
        srv_hint = QLabel(
            "Для друзей: запустите «ngrok http 8765» и вставьте сюда ссылку "
            "вида https://xxxx.ngrok-free.app — клиент всё сделает сам.")
        srv_hint.setStyleSheet("color:#9b9ba6; font-size:11px;")
        srv_hint.setWordWrap(True)
        sf.addRow("", srv_hint)
        av.addWidget(srv_box)

        auth_box = QGroupBox("Аккаунт")
        af = QFormLayout(auth_box)
        self.lbl_auth_state = QLabel()
        af.addRow("Статус", self.lbl_auth_state)
        self.ed_user = QLineEdit()
        self.ed_user.setPlaceholderText("3–24 символа: латиница, цифры, _")
        af.addRow("Логин", self.ed_user)
        self.ed_pass = QLineEdit()
        self.ed_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_pass.setPlaceholderText("От 8 символов")
        af.addRow("Пароль", self.ed_pass)
        self.ed_invite = QLineEdit()
        self.ed_invite.setPlaceholderText("Если сервер требует код приглашения")
        af.addRow("Код приглашения", self.ed_invite)
        ab = QHBoxLayout()
        self.btn_login = QPushButton("Войти")
        self.btn_login.setObjectName("primary")
        self.btn_login.clicked.connect(lambda: self._do_auth("login"))
        self.btn_reg = QPushButton("Регистрация")
        self.btn_reg.clicked.connect(lambda: self._do_auth("register"))
        self.btn_logout = QPushButton("Выйти из аккаунта")
        self.btn_logout.setObjectName("danger")
        self.btn_logout.clicked.connect(self._do_logout)
        ab.addWidget(self.btn_login)
        ab.addWidget(self.btn_reg)
        ab.addWidget(self.btn_logout)
        af.addRow("", ab)
        sec_note = QLabel("Безопасность: пароль не сохраняется на устройстве, на сервере используется PBKDF2-SHA256 и токен сессии.")
        sec_note.setStyleSheet("color:#9b9ba6; font-size:11px;")
        sec_note.setWordWrap(True)
        af.addRow("", sec_note)
        av.addWidget(auth_box)
        av.addStretch()
        self.tabs.addTab(acc_w, "Аккаунт и сервер")
        self._update_auth_ui()
        self.eng.serverState.connect(self._on_server_state, Qt.ConnectionType.QueuedConnection)
        if self.eng.server_online:
            self._on_server_state("online", "")
        elif self.eng.conn.last_error:
            self._on_server_state("offline", self.eng.conn.last_error)

        # 4. Звук и радио
        f = page("Звук и радио")
        self.sld(f, "Громкость шума между станциями", "noise_volume", 0, 100, 100)
        self.cmb(f, "Тип шума", "noise_type", [("Розовый (мягкий)", "pink"), ("Белый (резче)", "white")])
        self.chk(f, "Потрескивание эфира", "crackle")
        self.sp_bmin = self.spn(f, "Начало диапазона, МГц", "band_min", 60, 100, 0.5, 1)
        self.sp_bmax = self.spn(f, "Конец диапазона, МГц", "band_max", 90, 120, 0.5, 1)
        # Не даём выставить начало диапазона выше конца: иначе шкала
        # переворачивается и настройка перестаёт работать.
        self.sp_bmin.valueChanged.connect(
            lambda v: self.sp_bmax.setMinimum(v + 0.1))
        self.sp_bmax.valueChanged.connect(
            lambda v: self.sp_bmin.setMaximum(v - 0.1))
        b_fm = QPushButton("Сбросить диапазон на стандартный FM (87.5 – 108.0)")
        b_fm.clicked.connect(self.reset_fm_band)
        f.addRow("", b_fm)
        self.cmb(f, "Шаг настройки", "step", [("0.1 МГц", 0.1), ("0.05 МГц", 0.05), ("0.2 МГц", 0.2), ("0.5 МГц", 0.5)])
        self.spn(f, "Размер кэша треков, МБ", "cache_max_mb", 100, 5000, 100, 0)
        b = QPushButton("Очистить кэш треков")
        b.clicked.connect(self.clear_cache)
        f.addRow("", b)

        # 5. Для профи
        f = page("Для профи")
        self.cmb(f, "Источник цветов (Apple)", "color_mode",
                 [("По обложке трека", "cover"), ("По BPM и громкости", "bpm"), ("Смесь обоих", "mix")])
        self.sld(f, "Сила влияния BPM", "bpm_influence", 0, 100, 100)
        self.col(f, "Цвет спокойных моментов", "calm_color")
        self.col(f, "Цвет жёстких моментов", "hot_color")
        self.sld(f, "Сила пульсации", "pulse_strength", 0, 100, 100)
        self.sld(f, "Размытие фона", "blur_amount", 0, 100, 1)
        self.sld(f, "Затемнение фона", "bg_dim", 0, 95, 100)
        self.sld(f, "Ширина захвата станции", "lock_width", 10, 100, 250)
        self.sld(f, "Задержка захвата", "dwell", 50, 1500, 1000)
        self.spn(f, "Сдвиг визуала, мс", "sync_ms", -300, 500, 10, 0)
        self.cmb(f, "Куки браузера (YouTube)", "cookies_browser",
                 [("Не использовать", ""), ("Chrome", "chrome"), ("Edge", "edge"), ("Firefox", "firefox"),
                  ("Brave", "brave")])

        keys = QLabel("Горячие клавиши: ← → настройка, Shift ±1 МГц, ↑ ↓ следующая станция, "
                      "T сменить стиль, M звук, C авто-режим, F11 полный экран, S настройки.")
        keys.setWordWrap(True)
        keys.setStyleSheet("color:#9b9ba6")
        lay.addWidget(keys)

    # --- хелперы форм
    def set(self, key, val):
        self.cfg[key] = val
        self.win.apply_cfg(key)

    def reset_fm_band(self):
        self.sp_bmin.setValue(87.5)
        self.sp_bmax.setValue(108.0)

    def chk(self, form, label, key):
        w = QCheckBox()
        w.setChecked(bool(self.cfg[key]))
        w.toggled.connect(lambda v: self.set(key, bool(v)))
        form.addRow(label, w)

    def sld(self, form, label, key, lo, hi, scale):
        w = QSlider(Qt.Orientation.Horizontal)
        w.setRange(lo, hi)
        w.setValue(int(self.cfg[key] * scale))
        w.valueChanged.connect(lambda v: self.set(key, v / scale))
        form.addRow(label, w)

    def cmb(self, form, label, key, items):
        w = QComboBox()
        for text, val in items:
            w.addItem(text, val)
        w.setCurrentIndex(max(0, w.findData(self.cfg[key])))
        w.currentIndexChanged.connect(lambda _: self.set(key, w.currentData()))
        form.addRow(label, w)

    def spn(self, form, label, key, lo, hi, step, dec):
        w = QDoubleSpinBox() if dec else QSpinBox()
        w.setRange(lo, hi)
        w.setSingleStep(step)
        if dec:
            w.setDecimals(dec)
        w.setValue(self.cfg[key])
        w.valueChanged.connect(lambda v: self.set(key, v))
        form.addRow(label, w)
        return w

    def col(self, form, label, key):
        b = QPushButton(self.cfg[key])

        def paint():
            b.setText(self.cfg[key])
            b.setStyleSheet(f"background:{self.cfg[key]}; color:white; font-weight:bold;")

        def pick():
            c = QColorDialog.getColor(QColor(self.cfg[key]), self)
            if c.isValid():
                self.cfg[key] = c.name()
                paint()
                self.win.apply_cfg(key)

        paint()
        b.clicked.connect(pick)
        form.addRow(label, b)

    # --- аккаунт и сервер
    def _toggle_use_server(self, v):
        self.cfg["use_server"] = bool(v)
        save_config(self.cfg)
        if v:
            self.eng.sync_server_async()
        else:
            self.eng.reload_stations()
        self._reload_stations_table()

    def check_server(self):
        self.cfg["server_url"] = normalize_url(self.ed_srv.text())
        self.cfg["auto_start_server"] = self.chk_auto_srv.isChecked()
        save_config(self.cfg)
        self.ed_srv.setText(self.cfg["server_url"])
        self.lbl_srv_status.setText("Подключаюсь...")
        self.lbl_srv_status.setStyleSheet("color:#9b9ba6")

        def worker():
            try:
                res = self.eng.conn.ensure_online()
                self.pingDone.emit(res, "")
            except Exception as ex:
                self.pingDone.emit(None, str(ex))

        threading.Thread(target=worker, daemon=True).start()

    def _on_ping(self, res, err):
        if err:
            self.lbl_srv_status.setText(f"Ошибка: {err}")
            self.lbl_srv_status.setStyleSheet("color:#ff6b6b")
            return
        self.ed_srv.setText(self.eng.conn.url)
        inv = "по инвайту" if res.get("invite") else ("открыта" if res.get("register") else "закрыта")
        self.lbl_srv_status.setText(
            f"Готово: {self.eng.conn.url} (v{res.get('version', 1)}). Регистрация: {inv}.")
        self.lbl_srv_status.setStyleSheet("color:#4cd964")
        self.eng.sync_server_async()

    def _on_server_state(self, state, message):
        if state == "online":
            self.ed_srv.setText(self.eng.conn.url)
            self.lbl_srv_status.setText(f"Подключено: {self.eng.conn.url}")
            self.lbl_srv_status.setStyleSheet("color:#4cd964")
        elif state == "starting":
            self.lbl_srv_status.setText("Подключаюсь к серверу...")
            self.lbl_srv_status.setStyleSheet("color:#9b9ba6")
        elif message:
            self.lbl_srv_status.setText(f"Нет связи: {message}")
            self.lbl_srv_status.setStyleSheet("color:#ff6b6b")

    def _update_auth_ui(self):
        user = self.cfg.get("server_user", "")
        logged = bool(user and self.cfg.get("server_token"))
        self.lbl_auth_state.setText(f"Вы вошли как @{user}" if logged else "Не выполнен вход (локальный режим)")
        self.lbl_auth_state.setStyleSheet("color:#4cd964; font-weight:bold;" if logged else "color:#9b9ba6;")
        self.btn_logout.setVisible(logged)
        self.btn_login.setVisible(not logged)
        self.btn_reg.setVisible(not logged)
        self.ed_user.setEnabled(not logged)
        self.ed_pass.setEnabled(not logged)
        self.ed_invite.setEnabled(not logged)

    def _do_auth(self, mode):
        self.cfg["server_url"] = normalize_url(self.ed_srv.text())
        self.cfg["auto_start_server"] = self.chk_auto_srv.isChecked()
        save_config(self.cfg)
        name = self.ed_user.text().strip()
        pw = self.ed_pass.text()
        inv = self.ed_invite.text().strip()
        if not name or not pw:
            QMessageBox.warning(self, "Аккаунт", "Введите логин и пароль.")
            return
        self.btn_login.setEnabled(False)
        self.btn_reg.setEnabled(False)

        def worker():
            try:
                self.eng.conn.ensure_online()
                cl = self.eng.conn.client()
                res = cl.login(name, pw) if mode == "login" else cl.register(name, pw, inv)
                self.authDone.emit(res, "")
            except Exception as ex:
                self.authDone.emit(None, str(ex))

        threading.Thread(target=worker, daemon=True).start()

    def _on_auth(self, res, err):
        self.btn_login.setEnabled(True)
        self.btn_reg.setEnabled(True)
        if err:
            QMessageBox.warning(self, "Аккаунт", err)
            return
        self.cfg["server_token"] = res["token"]
        self.cfg["server_user"] = res["name"]
        self.ed_pass.clear()
        self.ed_srv.setText(self.eng.conn.url)
        save_config(self.cfg)
        self._update_auth_ui()
        self.eng.sync_server_async()
        QTimer.singleShot(500, self._reload_stations_table)

    def _do_logout(self):
        # Запрос на сервер отправляем в фоне: если он недоступен, интерфейс
        # не должен зависать на таймауте HTTP.
        old = self.eng.conn.client(token=self.cfg.get("server_token", ""))
        self.cfg["server_token"] = ""
        self.cfg["server_user"] = ""
        save_config(self.cfg)
        self._update_auth_ui()
        threading.Thread(target=old.logout, daemon=True).start()
        self.eng.sync_server_async()
        QTimer.singleShot(300, self._reload_stations_table)

    # --- управление станциями
    def _reload_stations_table(self):
        self.table.setRowCount(0)
        for st in self.eng.stations:
            r = self.table.rowCount()
            self.table.insertRow(r)
            is_srv = bool(st.get("is_server"))
            owner = st.get("owner") or ""
            src_txt = f"Сервер (@{owner})" if is_srv else (", ".join(station_sources(st)))
            kind = ("Публичная" if st.get("public", True) else "Приватная") if is_srv else "Локальная"
            for i, v in enumerate((f"{float(st['freq']):.1f}", st["name"], src_txt, kind)):
                self.table.setItem(r, i, QTableWidgetItem(v))

    def _selected_station(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        if not rows or rows[0] >= len(self.eng.stations):
            return None
        return self.eng.stations[rows[0]]

    def create_station(self):
        logged = bool(self.cfg.get("server_token") and self.cfg.get("use_server", True))
        dlg = StationDialog(self, self.cfg, self.eng, station=None, on_server=logged)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_payload:
            if logged:
                self.eng.sync_server_async()
                QTimer.singleShot(600, self._reload_stations_table)
            else:
                self.cfg["stations"].append(dlg.result_payload)
                save_config(self.cfg)
                self.eng.reload_stations()
                self._reload_stations_table()

    def edit_station(self):
        st = self._selected_station()
        if not st:
            QMessageBox.information(self, "Станции", "Выберите станцию в списке.")
            return
        if st.get("is_server"):
            if st.get("owner") != self.cfg.get("server_user"):
                QMessageBox.information(self, "Станции", "Редактировать можно только свои станции.")
                return
            dlg = StationDialog(self, self.cfg, self.eng, station=st, on_server=True)
            if dlg.exec() == QDialog.DialogCode.Accepted:
                self.eng.sync_server_async()
                QTimer.singleShot(600, self._reload_stations_table)
        else:
            dlg = StationDialog(self, self.cfg, self.eng, station=st, on_server=False)
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_payload:
                sk = station_key(st)
                for idx, loc in enumerate(self.cfg["stations"]):
                    if station_key(loc) == sk:
                        self.cfg["stations"][idx] = dlg.result_payload
                        break
                save_config(self.cfg)
                self.eng.reload_stations()
                self._reload_stations_table()

    def delete_station(self):
        st = self._selected_station()
        if not st:
            QMessageBox.information(self, "Станции", "Выберите станцию для удаления.")
            return
        if st.get("is_server"):
            if st.get("owner") != self.cfg.get("server_user"):
                QMessageBox.information(self, "Станции", "Удалять можно только свои станции.")
                return
            if QMessageBox.question(self, "Удаление", f"Удалить станцию «{st['name']}» с сервера?") != QMessageBox.StandardButton.Yes:
                return
            sid = st["id"]
            threading.Thread(target=lambda: self._del_srv_worker(sid), daemon=True).start()
        else:
            if len(self.cfg["stations"]) <= 1:
                QMessageBox.warning(self, "Станции", "Должна остаться хотя бы одна локальная станция.")
                return
            sk = station_key(st)
            self.cfg["stations"] = [loc for loc in self.cfg["stations"] if station_key(loc) != sk]
            save_config(self.cfg)
            self.eng.reload_stations()
            self._reload_stations_table()

    def _del_srv_worker(self, sid):
        try:
            self.eng.client().delete_station(sid)
            self.delDone.emit("")
        except Exception as ex:
            self.delDone.emit(str(ex))

    def _on_del_server(self, err):
        if err:
            QMessageBox.warning(self, "Удаление", err)
            return
        self.eng.sync_server_async()
        QTimer.singleShot(500, self._reload_stations_table)

    def refresh_all(self):
        self.eng.sync_server_async()
        self.eng.resolve_async(force=True)
        QTimer.singleShot(600, self._reload_stations_table)

    def clear_cache(self):
        keep = {self.eng.cur["id"]} if self.eng.cur else set()
        prune_cache(0, keep)
        self.eng.ready.clear()
