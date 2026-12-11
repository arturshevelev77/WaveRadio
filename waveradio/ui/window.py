"""Главное окно: эфир, шкала частот, список станций, автомобильный режим."""
import colorsys
import math
import time

import numpy as np
from PySide6.QtCore import (QEasingCurve, QPointF, QRectF, QSize, Qt, QTimer,
                            QVariantAnimation)
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QImage, QLinearGradient,
                           QPainter, QPainterPath, QPixmap, QRadialGradient, QPen)
from PySide6.QtWidgets import QWidget

from ..colors import clamp, heat_color, hex2rgb, lerp_rgb, ui_col
from ..config import save_config, station_key
from ..media.analysis import NB
from .dialogs import Settings
from .theme import AC, AL, AR_, AV, DAYS, MONTHS, fmt_time, pick_font, qcol, wrap_lines

class Window(QWidget):
    def __init__(self, eng, cfg):
        super().__init__()
        self.eng, self.cfg = eng, cfg
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(980, 640)
        self.resize(1080, 700)
        self.setWindowTitle("Эфир")
        self.fam = pick_font(cfg)
        self.hits, self.hover, self.drag = [], None, None
        self.sb_scroll, self.sb_rect = 0.0, QRectF()
        self.cache, self.cur_cov, self.prev_cov, self.cgen, self.fade = {}, None, None, -1, 1.0
        self.rng = np.random.default_rng()
        self.settings = None
        self.anim = QVariantAnimation(self)
        self.anim.valueChanged.connect(lambda v: self.eng.set_freq(float(v)))
        self.last = time.time()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.on_tick)
        self.timer.start(33)
        if cfg["car_mode"]:
            self.showFullScreen()

    def style(self):
        return self.cfg.get("ui_style", "apple")

    def cycle_style(self):
        order = ["apple", "winamp", "old"]
        cur = self.style()
        nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else "apple"
        self.cfg["ui_style"] = nxt
        self.apply_cfg("ui_style")

    # --- управление
    def on_tick(self):
        now = time.time()
        dt = min(0.1, now - self.last)
        self.last = now
        self.eng.tick(dt)
        if self.eng.cover_gen != self.cgen:
            self.prev_cov, self.cur_cov = self.cur_cov, (self.eng.cover_gen, self.eng.cover)
            self.cgen, self.fade = self.eng.cover_gen, 0.0
        self.fade = min(1.0, self.fade + dt / 0.9)
        self.update()

    def tune_to(self, f):
        a = self.anim
        a.stop()
        a.setStartValue(float(self.eng.freq))
        a.setEndValue(float(f))
        a.setDuration(int(250 + 650 * min(1.0, abs(f - self.eng.freq) / 12)))
        a.setEasingCurve(QEasingCurve.Type.InOutCubic)
        a.start()

    def nudge(self, delta):
        self.anim.stop()
        step = float(self.cfg["step"])
        self.eng.set_freq(round((self.eng.freq + delta) / step) * step)

    def seek(self, direction):
        sts = self.eng.stations
        if not sts:
            return
        f = self.eng.freq
        if direction > 0:
            c = [s for s in sts if float(s["freq"]) > f + 0.05] or [sts[0]]
        else:
            c = [s for s in reversed(sts) if float(s["freq"]) < f - 0.05] or [sts[-1]]
        self.tune_to(c[0]["freq"])

    def toggle_mute(self):
        self.cfg["muted"] = not self.cfg["muted"]

    def toggle_full(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    def toggle_car(self):
        self.cfg["car_mode"] = not self.cfg["car_mode"]
        self.showFullScreen() if self.cfg["car_mode"] else self.showNormal()

    def open_settings(self, tab_idx=None):
        if self.settings is None or not self.settings.isVisible():
            self.settings = Settings(self)
        if tab_idx is not None:
            self.settings.tabs.setCurrentIndex(tab_idx)
        self.settings.show()
        self.settings.raise_()

    def apply_cfg(self, key=None):
        if key in ("noise_type", "crackle"):
            self.eng.apply_noise()
        if key in ("font", "ui_style"):
            self.fam = pick_font(self.cfg)
        if key in ("blur_amount", "blur_bg"):
            self.cache.clear()
        save_config(self.cfg)
        self.update()

    def closeEvent(self, e):
        self.cfg["freq"] = round(self.eng.freq, 2)
        save_config(self.cfg)
        self.eng.shutdown()
        super().closeEvent(e)

    # --- мышь и клавиши
    def hit_at(self, pos):
        for name, rect, data in reversed(self.hits):
            if rect.contains(pos):
                return name, data
        return None, None

    def edges_at(self, pos):
        if self.isFullScreen():
            return Qt.Edge(0)
        m, e = 8, Qt.Edge(0)
        if pos.x() < m: e |= Qt.Edge.LeftEdge
        if pos.x() > self.width() - m: e |= Qt.Edge.RightEdge
        if pos.y() < m: e |= Qt.Edge.TopEdge
        if pos.y() > self.height() - m: e |= Qt.Edge.BottomEdge
        return e

    def mousePressEvent(self, ev):
        if ev.button() != Qt.MouseButton.LeftButton:
            return
        pos = ev.position()
        ed = self.edges_at(pos)
        if ed:
            self.windowHandle().startSystemResize(ed)
            return
        name, data = self.hit_at(pos)
        if name == "close": self.close()
        elif name == "min": self.showMinimized()
        elif name == "max": self.toggle_full()
        elif name == "drag":
            if not self.isFullScreen():
                self.windowHandle().startSystemMove()
        elif name == "station": self.tune_to(data)
        elif name == "seek": self.seek(data)
        elif name == "mute": self.toggle_mute()
        elif name == "car": self.toggle_car()
        elif name == "theme": self.cycle_style()
        elif name == "account": self.open_settings(2)
        elif name == "settings": self.open_settings()
        elif name == "vol":
            self.drag = ("vol", data)
            self.set_vol(pos.x(), data)
        elif name == "dial":
            self.drag = ("dial", data)
            self.anim.stop()
            self.set_dial(pos.x(), data)

    def mouseDoubleClickEvent(self, ev):
        if self.hit_at(ev.position())[0] == "drag":
            self.toggle_full()

    def set_vol(self, x, rect):
        self.cfg["volume"] = clamp((x - rect.left()) / rect.width())
        self.cfg["muted"] = False

    def set_dial(self, x, rect):
        c = self.cfg
        f = c["band_min"] + (x - rect.left()) / rect.width() * (c["band_max"] - c["band_min"])
        step = float(c["step"])
        self.eng.set_freq(round(f / step) * step)

    def mouseMoveEvent(self, ev):
        pos = ev.position()
        if self.drag:
            kind, rect = self.drag
            (self.set_vol if kind == "vol" else self.set_dial)(pos.x(), rect)
            return
        ed = self.edges_at(pos)
        if ed:
            horiz = bool(ed & (Qt.Edge.LeftEdge | Qt.Edge.RightEdge))
            vert = bool(ed & (Qt.Edge.TopEdge | Qt.Edge.BottomEdge))
            diag = (bool(ed & Qt.Edge.LeftEdge) == bool(ed & Qt.Edge.TopEdge))
            self.setCursor(Qt.CursorShape.SizeFDiagCursor if (horiz and vert and diag) else
                           Qt.CursorShape.SizeBDiagCursor if (horiz and vert) else
                           Qt.CursorShape.SizeHorCursor if horiz else Qt.CursorShape.SizeVerCursor)
            return
        name, data = self.hit_at(pos)
        self.hover = (name, data)
        clickable = name not in (None, "drag")
        self.setCursor(Qt.CursorShape.PointingHandCursor if clickable else Qt.CursorShape.ArrowCursor)

    def mouseReleaseEvent(self, ev):
        self.drag = None

    def wheelEvent(self, ev):
        d = ev.angleDelta().y() / 120.0
        if self.sb_rect.contains(ev.position()) and not self.cfg["car_mode"]:
            self.sb_scroll = max(0.0, self.sb_scroll - d * 40)
        else:
            self.nudge(d * float(self.cfg["step"]) * (10 if ev.modifiers() & Qt.KeyboardModifier.ControlModifier else 1))

    def keyPressEvent(self, ev):
        k, sh = ev.key(), bool(ev.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        st = float(self.cfg["step"])
        if k == Qt.Key.Key_Left: self.nudge(-1.0 if sh else -st)
        elif k == Qt.Key.Key_Right: self.nudge(1.0 if sh else st)
        elif k in (Qt.Key.Key_Up, Qt.Key.Key_PageUp): self.seek(1)
        elif k in (Qt.Key.Key_Down, Qt.Key.Key_PageDown): self.seek(-1)
        elif k == Qt.Key.Key_M: self.toggle_mute()
        elif k == Qt.Key.Key_C: self.toggle_car()
        elif k == Qt.Key.Key_T: self.cycle_style()
        elif k in (Qt.Key.Key_F, Qt.Key.Key_F11): self.toggle_full()
        elif k == Qt.Key.Key_S: self.open_settings()
        elif k in (Qt.Key.Key_Plus, Qt.Key.Key_Equal): self.cfg["volume"] = clamp(self.cfg["volume"] + 0.05)
        elif k == Qt.Key.Key_Minus: self.cfg["volume"] = clamp(self.cfg["volume"] - 0.05)
        elif k == Qt.Key.Key_Escape:
            if self.cfg["car_mode"]: self.toggle_car()
            elif self.isFullScreen(): self.showNormal()

    # --- рисование: утилиты
    def mkfont(self, px, weight=QFont.Weight.Normal, spacing=0.0):
        f = QFont(self.fam)
        f.setPixelSize(int(px))
        f.setWeight(weight)
        if spacing:
            f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
        return f

    def text(self, p, s, rect, px, color, weight=QFont.Weight.Normal, align=AL, elide=True, spacing=0.0):
        f = self.mkfont(px, weight, spacing)
        p.setFont(f)
        p.setPen(color)
        if elide:
            s = QFontMetricsF(f).elidedText(s, Qt.TextElideMode.ElideRight, rect.width())
        flags = (int(align.value | AV.value) if not isinstance(align, int) else align) | int(Qt.TextFlag.TextSingleLine.value)
        p.drawText(rect.adjusted(0, 1, 0, 1), flags, s)

    def wtext(self, p, s, rect, px, color, weight, maxlines, lh=1.18):
        f = self.mkfont(px, weight)
        fm = QFontMetricsF(f)
        lines = wrap_lines(s, fm, rect.width(), maxlines)
        p.setFont(f)
        p.setPen(color)
        step = px * lh
        for i, l in enumerate(lines):
            p.drawText(QRectF(rect.left(), rect.top() + i * step + 1, rect.width(), step),
                       int(AL.value | AV.value | Qt.TextFlag.TextSingleLine.value), l)
        return step * len(lines)

    def fit(self, s, width, maxpx, minpx, weight, maxlines):
        px = maxpx
        while px > minpx:
            fm = QFontMetricsF(self.mkfont(px, weight))
            ls = []
            words, cur = s.split(), ""
            for w in words:
                t = (cur + " " + w).strip()
                if fm.horizontalAdvance(t) <= width or not cur:
                    cur = t
                else:
                    ls.append(cur)
                    cur = w
            ls.append(cur)
            if len(ls) <= maxlines and all(fm.horizontalAdvance(l) <= width for l in ls):
                return px
            px -= 2
        return minpx

    def hit(self, name, rect, data=None):
        self.hits.append((name, rect, data))

    def bevel_rect(self, p, r, fill, hi=QColor(92, 96, 114), lo=QColor(12, 13, 18), sunken=False):
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill)
        p.drawRect(r)
        tl, br = (lo, hi) if sunken else (hi, lo)
        p.setPen(QPen(tl, 1.5))
        p.drawLine(r.topLeft(), r.topRight())
        p.drawLine(r.topLeft(), r.bottomLeft())
        p.setPen(QPen(br, 1.5))
        p.drawLine(r.bottomLeft(), r.bottomRight())
        p.drawLine(r.topRight(), r.bottomRight())

    def pill(self, p, name, rect, label=None, icon=None, on=False, data=None, px=14, dot=None):
        st = self.style()
        hov = self.hover and self.hover[0] == name and (name != "seek" or self.hover[1] == data)
        if st == "winamp":
            fill = QColor(42, 62, 110) if on else (QColor(68, 72, 86) if hov else QColor(50, 53, 64))
            self.bevel_rect(p, rect, fill, sunken=on)
            col = QColor(0, 255, 102) if on else QColor(220, 224, 235)
        elif st == "old":
            p.setPen(QPen(QColor(184, 134, 66, 150), 1))
            fill = QColor(180, 110, 35, 210) if on else QColor(56, 42, 28, 220 if hov else 185)
            p.setBrush(fill)
            p.drawRoundedRect(rect, 8, 8)
            col = QColor(255, 226, 170)
        else:
            p.setPen(Qt.PenStyle.NoPen)
            base = 60 if on else (34 if hov else 20)
            p.setBrush(qcol(ui_col(self.eng.accent), 215) if on else QColor(255, 255, 255, base))
            p.drawRoundedRect(rect, rect.height() / 2.5, rect.height() / 2.5)
            col = QColor(255, 255, 255, 235)
        c = rect.center()
        if label:
            if dot is not None:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(dot)
                p.drawEllipse(QPointF(rect.left() + 14, c.y()), 3.5, 3.5)
                self.text(p, label, rect.adjusted(14, 0, -4, 0), px, col, QFont.Weight.DemiBold, AC, elide=True)
            else:
                self.text(p, label, rect, px, col, QFont.Weight.DemiBold, AC, elide=False)
        if icon:
            self.icon(p, icon, c, rect.height() * 0.32, col)
        self.hit(name, rect, data)

    def icon(self, p, kind, c, r, col):
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        if kind in ("prev", "next"):
            s = -1 if kind == "prev" else 1
            for dx in (-r * 0.55, r * 0.55):
                path = QPainterPath()
                x = c.x() + dx
                path.moveTo(x + s * r * 0.55, c.y())
                path.lineTo(x - s * r * 0.45, c.y() - r * 0.75)
                path.lineTo(x - s * r * 0.45, c.y() + r * 0.75)
                path.closeSubpath()
                p.drawPath(path)
        elif kind in ("speaker", "muted"):
            path = QPainterPath()
            path.moveTo(c.x() - r, c.y() - r * 0.4)
            path.lineTo(c.x() - r * 0.45, c.y() - r * 0.4)
            path.lineTo(c.x() + r * 0.15, c.y() - r * 0.95)
            path.lineTo(c.x() + r * 0.15, c.y() + r * 0.95)
            path.lineTo(c.x() - r * 0.45, c.y() + r * 0.4)
            path.lineTo(c.x() - r, c.y() + r * 0.4)
            path.closeSubpath()
            p.drawPath(path)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(col, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            if kind == "speaker":
                p.drawArc(QRectF(c.x() - r * 0.2, c.y() - r * 0.6, r * 1.1, r * 1.2), -50 * 16, 100 * 16)
            else:
                p.drawLine(QPointF(c.x() + r * 0.45, c.y() - r * 0.5), QPointF(c.x() + r * 1.15, c.y() + r * 0.5))
                p.drawLine(QPointF(c.x() + r * 0.45, c.y() + r * 0.5), QPointF(c.x() + r * 1.15, c.y() - r * 0.5))
        elif kind == "gear":
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(col, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.translate(c)
            for _ in range(8):
                p.drawLine(QPointF(r * 0.72, 0), QPointF(r * 1.0, 0))
                p.rotate(45)
            p.drawEllipse(QPointF(0, 0), r * 0.62, r * 0.62)
            p.drawEllipse(QPointF(0, 0), r * 0.22, r * 0.22)
        p.restore()

    def panel(self, p, r, radius=16, alpha=16):
        st = self.style()
        if st == "winamp":
            self.bevel_rect(p, r, QColor(24, 26, 33), sunken=True)
        elif st == "old":
            p.setPen(QPen(QColor(168, 120, 62, 110), 1.2))
            p.setBrush(QColor(22, 16, 11, 210))
            p.drawRoundedRect(r, 10, 10)
        else:
            p.setPen(QPen(QColor(255, 255, 255, 18), 1))
            p.setBrush(QColor(255, 255, 255, alpha))
            p.drawRoundedRect(r, radius, radius)

    def cover_pix(self, gen, img, side):
        dpr = self.devicePixelRatioF()
        key = ("c", gen, side, dpr)
        if key not in self.cache:
            if len(self.cache) > 16:
                self.cache.clear()
            pm = QPixmap.fromImage(img).scaled(int(side * dpr), int(side * dpr),
                                               Qt.AspectRatioMode.IgnoreAspectRatio,
                                               Qt.TransformationMode.SmoothTransformation)
            pm.setDevicePixelRatio(dpr)
            self.cache[key] = pm
        return self.cache[key]

    def bg_pix(self, gen, img, w, h):
        blur = int(self.cfg["blur_amount"])
        dpr = self.devicePixelRatioF()
        key = ("b", gen, w, h, blur, dpr)
        if key not in self.cache:
            if len(self.cache) > 16:
                self.cache.clear()
            sn = int(8 + (100 - blur) * 0.5)
            s1 = img.scaled(sn, sn, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            s2 = s1.scaled(sn * 6, sn * 6, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            big = s2.scaled(QSize(int(w * dpr), int(h * dpr)), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                            Qt.TransformationMode.SmoothTransformation)
            x, y = (big.width() - int(w * dpr)) // 2, (big.height() - int(h * dpr)) // 2
            pm = QPixmap.fromImage(big.copy(x, y, int(w * dpr), int(h * dpr)))
            pm.setDevicePixelRatio(dpr)
            self.cache[key] = pm
        return self.cache[key]

    # --- рисование: сцена
    def paintEvent(self, ev):
        c = self.cfg
        st = self.style()
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing |
                         QPainter.RenderHint.SmoothPixmapTransform)
        self.hits = []
        W, H = self.width(), self.height()
        full = self.isFullScreen()
        m = 0 if full else 14
        body = QRectF(m, m, W - 2 * m, H - 2 * m)
        rad = 0 if full else (4 if st == "winamp" else 10 if st == "old" else 18)
        if m:
            p.setPen(Qt.PenStyle.NoPen)
            for i in range(m, 0, -1):
                p.setBrush(QColor(0, 0, 0, 5))
                p.drawRoundedRect(body.adjusted(-i, -i + 4, i, i + 4), rad + i, rad + i)
        clip = QPainterPath()
        clip.addRoundedRect(body, rad, rad)
        p.setClipPath(clip)
        self.draw_bg(p, body)
        if c["car_mode"]:
            self.draw_car(p, body)
        else:
            self.draw_main(p, body)
        p.setClipping(False)
        border_col = (QColor(92, 96, 114, 220) if st == "winamp"
                      else QColor(184, 134, 66, 140) if st == "old"
                      else QColor(255, 255, 255, 38))
        p.setPen(QPen(border_col, 1.5 if st != "apple" else 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(body.adjusted(.5, .5, -.5, -.5), rad, rad)
        p.end()

    def pulse_v(self):
        return self.eng.pulse * float(self.cfg["pulse_strength"]) if self.cfg["pulse"] else 0.0

    def draw_bg(self, p, body):
        e, c = self.eng, self.cfg
        st = self.style()
        pv = self.pulse_v()
        if st == "winamp":
            g = QLinearGradient(body.topLeft(), body.bottomLeft())
            g.setColorAt(0, QColor(42, 45, 56))
            g.setColorAt(1, QColor(24, 26, 32))
            p.fillRect(body, g)
            return
        if st == "old":
            g = QLinearGradient(body.topLeft(), body.bottomLeft())
            g.setColorAt(0, QColor(46, 31, 20))
            g.setColorAt(0.5, QColor(32, 22, 15))
            g.setColorAt(1, QColor(22, 15, 10))
            p.fillRect(body, g)
            rg = QRadialGradient(QPointF(body.center().x(), body.top() + body.height() * 0.35), body.width() * 0.65)
            rg.setColorAt(0, QColor(255, 165, 55, int(38 + 25 * pv)))
            rg.setColorAt(1, QColor(255, 140, 30, 0))
            p.fillRect(body, rg)
            return

        h, s, v = colorsys.rgb_to_hsv(*[x / 255 for x in e.accent])
        p.fillRect(body, QColor.fromHsvF(h, 0.55 * min(1, s + 0.2), 0.08 + 0.02 * pv))
        if c["blur_bg"]:
            op = (1 - float(c["bg_dim"])) * 0.85
            w, hh = int(body.width()), int(body.height())
            if self.prev_cov and self.prev_cov[1] is not None and self.fade < 1:
                p.setOpacity(op)
                p.drawPixmap(body.topLeft(), self.bg_pix(self.prev_cov[0], self.prev_cov[1], w, hh))
            if self.cur_cov and self.cur_cov[1] is not None:
                a = e.status == "playing"
                p.setOpacity(op * (self.fade if self.prev_cov else 1.0) * (1.0 if a else 0.0))
                p.drawPixmap(body.topLeft(), self.bg_pix(self.cur_cov[0], self.cur_cov[1], w, hh))
            p.setOpacity(1.0)
        for (cx, cy, rr, col) in ((0.25, 0.3, 0.7, e.accent), (0.85, 0.95, 0.6, e.accent2)):
            g = QRadialGradient(QPointF(body.left() + body.width() * cx, body.top() + body.height() * cy),
                                body.width() * rr)
            g.setColorAt(0, qcol(col, 78 + 70 * pv))
            g.setColorAt(1, qcol(col, 0))
            p.fillRect(body, g)

    def lights(self, p, body):
        L, T = body.left(), body.top()
        st = self.style()
        if st == "winamp":
            bar = QRectF(L + 4, T + 4, body.width() - 8, 28)
            g = QLinearGradient(bar.topLeft(), bar.bottomLeft())
            g.setColorAt(0, QColor(34, 52, 108))
            g.setColorAt(1, QColor(20, 32, 68))
            self.bevel_rect(p, bar, g)
            self.text(p, "WAVEAMP // ЭФИР FM", QRectF(bar.left() + 10, bar.top(), 260, 28), 12,
                      QColor(225, 232, 248), QFont.Weight.Bold)
            for idx, (sym, name) in enumerate((("×", "close"), ("□", "max"), ("_", "min"))):
                r = QRectF(bar.right() - 24 - idx * 24, bar.top() + 4, 20, 20)
                hov = self.hover and self.hover[0] == name
                self.bevel_rect(p, r, QColor(80, 84, 102) if hov else QColor(56, 60, 74))
                self.text(p, sym, r, 12, QColor(235, 240, 250), QFont.Weight.Bold, AC, False)
                self.hit(name, r)
            return
        x, y = L + 22, T + 24
        for i, (col, name) in enumerate((((255, 95, 87), "close"), ((254, 188, 46), "min"), ((40, 200, 64), "max"))):
            r = QRectF(x + i * 20 - 7, y - 7, 14, 14)
            p.setPen(Qt.PenStyle.NoPen)
            hov = self.hover and self.hover[0] == name
            p.setBrush(qcol(col, 255 if self.isActiveWindow() or hov else 120))
            p.drawEllipse(r)
            self.hit(name, r.adjusted(-3, -3, 3, 3))
        if st == "old":
            self.text(p, "ЭФИР • ЛАМПОВЫЙ ПРИЁМНИК", QRectF(L + 84, T + 12, 320, 24), 12,
                      QColor(218, 174, 110, 180), QFont.Weight.DemiBold, AL, False, spacing=1.5)

    def draw_top_badges(self, p, r):
        e, c = self.eng, self.cfg
        style_names = {"apple": "Стиль: Apple", "winamp": "Стиль: Winamp", "old": "Стиль: Retro FM"}
        s_lbl = style_names.get(self.style(), "Стиль")
        user = c.get("server_user") or ""
        state = self.eng.conn.status
        if not c.get("use_server", True):
            u_lbl, dot = "Локально", QColor(170, 175, 190, 160)
        elif self.eng.server_online:
            u_lbl = f"@{user}" if user else "Сервер"
            dot = QColor(76, 217, 100)
        elif state == "starting":
            u_lbl, dot = "Подключаю…", QColor(255, 204, 0)
        elif state == "offline":
            u_lbl, dot = "Нет связи", QColor(255, 95, 87)
        else:
            u_lbl, dot = f"@{user}" if user else "Локально", QColor(170, 175, 190, 160)
        w1, w2 = 118, 112
        y = r.top()
        self.pill(p, "theme", QRectF(r.right() - w1 - w2 - 8, y, w1, 24), label=s_lbl, px=11)
        self.pill(p, "account", QRectF(r.right() - w2, y, w2, 24), label=u_lbl, px=11, dot=dot)
        if e.last_error and time.time() - e.last_error_t < 7.0:
            self.text(p, f"! {e.last_error}", QRectF(r.left() + 72, y, r.width() - w1 - w2 - 96, 24),
                      11, QColor(255, 130, 120, 230), QFont.Weight.Medium)

    def draw_main(self, p, body):
        L, T, R, B = body.left(), body.top(), body.right(), body.bottom()
        self.hit("drag", QRectF(L, T, body.width(), 44))
        self.lights(p, body)
        if self.style() != "winamp":
            self.draw_top_badges(p, QRectF(L + 16, T + 12, body.width() - 32, 24))
        else:
            self.draw_top_badges(p, QRectF(L + 16, T + 36, body.width() - 32, 24))

        top_off = 66 if self.style() == "winamp" else 52
        sbw = clamp(body.width() * 0.24, 210, 255)
        sb = QRectF(L + 12, T + top_off, sbw, body.height() - top_off - 12)
        self.draw_sidebar(p, sb)
        mx = sb.right() + 20
        mw = R - 24 - mx
        dial = QRectF(mx, B - 192, mw, 178)
        self.draw_dial(p, dial)
        self.draw_now(p, QRectF(mx, T + top_off, mw, dial.top() - T - top_off - 14))

    # --- боковой список станций
    def draw_sidebar(self, p, r):
        e = self.eng
        st_mode = self.style()
        self.sb_rect = r
        self.panel(p, r, 14, 14)
        p.save()
        p.setClipRect(r, Qt.ClipOperation.IntersectClip)
        hdr_col = (QColor(0, 255, 102, 200) if st_mode == "winamp"
                   else QColor(235, 185, 115, 200) if st_mode == "old"
                   else QColor(255, 255, 255, 120))
        self.text(p, "PLAYLIST // СТАНЦИИ" if st_mode == "winamp" else "Станции",
                  QRectF(r.left() + 16, r.top() + 8, r.width() - 32, 26), 12 if st_mode == "winamp" else 13,
                  hdr_col, QFont.Weight.DemiBold)
        rh = 58
        top = r.top() + 38
        self.sb_scroll = clamp(self.sb_scroll, 0, max(0, len(e.stations) * rh - (r.height() - 44)))
        acc = (QColor(22, 62, 130) if st_mode == "winamp"
               else QColor(175, 105, 30, 215) if st_mode == "old"
               else qcol(ui_col(e.accent), 225))
        for i, st in enumerate(e.stations):
            row = QRectF(r.left() + 8, top + i * rh - self.sb_scroll, r.width() - 16, rh - 4)
            if row.bottom() < r.top() + 34 or row.top() > r.bottom():
                continue
            active = e.locked is not None and station_key(e.locked) == station_key(st) and e.status != "searching"
            hov = self.hover and self.hover[0] == "station" and abs(self.hover[1] - float(st["freq"])) < 1e-6
            if active or hov:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(acc if active else QColor(255, 255, 255, 22))
                p.drawRoundedRect(row, 4 if st_mode == "winamp" else 10, 4 if st_mode == "winamp" else 10)
            freq_col = (QColor(0, 255, 102) if st_mode == "winamp"
                        else QColor(255, 210, 130) if st_mode == "old"
                        else QColor(255, 255, 255))
            name_col = (QColor(255, 255, 255) if active else
                        (QColor(0, 235, 95) if st_mode == "winamp" else QColor(255, 240, 220, 230)))
            self.text(p, f"{float(st['freq']):.1f}", QRectF(row.left() + 12, row.top() + 6, 52, 24), 16,
                      freq_col, QFont.Weight.DemiBold)
            if st.get("is_server"):
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(76, 217, 100, 220))
                p.drawEllipse(QPointF(row.left() + 6, row.top() + 18), 2.5, 2.5)
            name_w = row.width() - (100 if active else 78)
            self.text(p, st["name"], QRectF(row.left() + 66, row.top() + 6, name_w, 24), 14,
                      name_col, QFont.Weight.Medium)
            sub = "Ищем эфир"
            if active and e.cur and e.status == "playing":
                sub = f"{e.cur['artist']}  {e.cur['title']}".strip()
            else:
                n = e.now_on(st)
                if n:
                    sub = f"{n[0]['artist']}  {n[0]['title']}".strip()
            sub_col = (QColor(160, 220, 180, 175) if st_mode == "winamp"
                       else QColor(225, 185, 130, 165 if active else 110) if st_mode == "old"
                       else QColor(255, 255, 255, 170 if active else 110))
            self.text(p, sub, QRectF(row.left() + 66, row.top() + 29, row.width() - 78, 20), 12, sub_col)
            if active and e.status == "playing":
                for k in range(3):
                    hgt = 4 + 12 * float(e.bands[(k * 6) % NB]) + 2
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(freq_col)
                    p.drawRoundedRect(QRectF(row.right() - 26 + k * 6, row.top() + 22 - hgt / 2, 3.5, hgt), 1.7, 1.7)
            self.hit("station", row, float(st["freq"]))
        p.restore()

    # --- центральная часть
    def clock_texts(self):
        t = time.localtime()
        if self.cfg["clock_24h"]:
            s = time.strftime("%H:%M" + (":%S" if self.cfg["show_seconds"] else ""), t)
        else:
            s = time.strftime("%I:%M" + (":%S" if self.cfg["show_seconds"] else "") + " %p", t).lstrip("0")
        return s, f"{DAYS[t.tm_wday]}, {t.tm_mday} {MONTHS[t.tm_mon - 1]}"

    def draw_now(self, p, r):
        e = self.eng
        st_mode = self.style()
        tm, date = self.clock_texts()
        tm_col = (QColor(0, 255, 102) if st_mode == "winamp"
                  else QColor(255, 214, 140) if st_mode == "old"
                  else QColor(255, 255, 255, 240))
        sub_col = (QColor(0, 200, 85, 170) if st_mode == "winamp"
                   else QColor(220, 175, 115, 160) if st_mode == "old"
                   else QColor(255, 255, 255, 130))
        self.text(p, tm, QRectF(r.right() - 260, r.top(), 260, 40), 34, tm_col, QFont.Weight.Light, AR_)
        self.text(p, date, QRectF(r.right() - 260, r.top() + 38, 260, 20), 13, sub_col, QFont.Weight.Normal, AR_)
        st = e.locked if e.status != "searching" else None
        self.text(p, st["name"] if st else "Нет сигнала", QRectF(r.left(), r.top() + 2, r.width() - 280, 32), 24,
                  tm_col if st_mode != "apple" else QColor(255, 255, 255, 245), QFont.Weight.DemiBold)
        owner = f" • @{st['owner']}" if (st and st.get("owner")) else ""
        self.text(p, f"FM {e.freq:.1f} МГц{owner}", QRectF(r.left(), r.top() + 36, r.width() - 280, 20), 13, sub_col)
        area = QRectF(r.left(), r.top() + 72, r.width(), r.height() - 72)
        side = min(area.height(), area.width() * 0.42)
        cov = QRectF(area.left(), area.top() + (area.height() - side) / 2, side, side)
        self.draw_cover(p, cov)
        tx = cov.right() + 28
        self.draw_info(p, QRectF(tx, area.top(), area.right() - tx, area.height()), big=False)

    def draw_cover(self, p, rect):
        e = self.eng
        st_mode = self.style()
        pv = self.pulse_v()
        sc = 1 + 0.03 * pv
        base = int(rect.width())
        c = rect.center()
        rect = QRectF(0, 0, rect.width() * sc, rect.height() * sc)
        rect.moveCenter(c)
        if st_mode == "apple":
            g = QRadialGradient(c, rect.width() * 0.85)
            g.setColorAt(0, qcol(e.accent, 90 + 110 * pv))
            g.setColorAt(1, qcol(e.accent, 0))
            p.fillRect(rect.adjusted(-rect.width() * .5, -rect.height() * .5, rect.width() * .5, rect.height() * .5), g)
        rr = 4.0 if st_mode == "winamp" else (10.0 if st_mode == "old" else rect.width() * 0.055)
        path = QPainterPath()
        path.addRoundedRect(rect, rr, rr)
        p.save()
        p.setClipPath(path, Qt.ClipOperation.IntersectClip)
        p.fillRect(rect, QColor(10, 12, 10) if st_mode == "winamp" else QColor(18, 18, 22))
        playing = e.status == "playing"
        if playing and self.cur_cov and self.cur_cov[1] is not None:
            if self.prev_cov and self.prev_cov[1] is not None and self.fade < 1:
                pm = self.cover_pix(self.prev_cov[0], self.prev_cov[1], base)
                p.drawPixmap(rect, pm, QRectF(0, 0, pm.width(), pm.height()))
                p.setOpacity(self.fade)
            pm = self.cover_pix(self.cur_cov[0], self.cur_cov[1], base)
            p.drawPixmap(rect, pm, QRectF(0, 0, pm.width(), pm.height()))
            p.setOpacity(1.0)
        elif playing:
            self.text(p, "♪", rect, rect.width() * 0.4, QColor(255, 255, 255, 60), QFont.Weight.Light, AC, False)
        sa = 1.0 if not playing else clamp(1 - e.sig_lock * e.play_fade * 1.1)
        if sa > 0.02:
            self.draw_static(p, rect, sa)
        p.restore()
        bcol = (QColor(82, 88, 105) if st_mode == "winamp"
                else QColor(184, 134, 66, 170) if st_mode == "old"
                else QColor(255, 255, 255, 40))
        p.setPen(QPen(bcol, 2.0 if st_mode != "apple" else 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect, rr, rr)

    def draw_static(self, p, rect, alpha):
        nw, nh = int(clamp(rect.width() / 5, 40, 200)), int(clamp(rect.height() / 5, 30, 200))
        arr = self.rng.integers(0, 256, (nh, nw), dtype=np.uint8).astype(np.float32)
        tint_src = (0, 255, 102) if self.style() == "winamp" else ((255, 180, 75) if self.style() == "old" else self.eng.accent)
        tint = np.array([0.55 + 0.45 * x / 255 for x in tint_src], np.float32)
        rgb = (arr[..., None] * tint[None, None, :] * 0.85).astype(np.uint8)
        img = QImage(rgb.data, nw, nh, nw * 3, QImage.Format.Format_RGB888).copy()
        p.save()
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        p.setOpacity(alpha)
        p.drawImage(rect, img)
        y = ((time.time() * 0.35) % 1.4 - 0.2) * rect.height()
        p.fillRect(QRectF(rect.left(), rect.top() + y, rect.width(), rect.height() * 0.12), QColor(255, 255, 255, 22))
        p.restore()
        if alpha > 0.55:
            dots = "." * (int(time.time() * 2) % 4)
            self.text(p, "Ищем сигнал" + dots, QRectF(rect.left(), rect.center().y() - 20, rect.width(), 40),
                      max(13, rect.width() * 0.06), QColor(255, 255, 255, int(235 * alpha)),
                      QFont.Weight.DemiBold, AC, False)

    def chip(self, p, x, y, s, col, px=13):
        f = self.mkfont(px, QFont.Weight.Medium)
        w = QFontMetricsF(f).horizontalAdvance(s) + 38
        r = QRectF(x, y, w, px + 14)
        st_mode = self.style()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(12, 16, 14) if st_mode == "winamp" else QColor(255, 255, 255, 22))
        p.drawRoundedRect(r, 3 if st_mode == "winamp" else r.height() / 2, 3 if st_mode == "winamp" else r.height() / 2)
        p.setBrush(qcol(col))
        p.drawEllipse(QPointF(x + 15, r.center().y()), 4.5, 4.5)
        tcol = QColor(0, 255, 102) if st_mode == "winamp" else QColor(255, 255, 255, 235)
        self.text(p, s, QRectF(x + 28, y, w - 28, r.height()), px, tcol, QFont.Weight.Medium, AL, False)
        return w + 8

    def draw_info(self, p, r, big):
        e, c = self.eng, self.cfg
        st_mode = self.style()
        playing = e.status == "playing" and e.cur and e.sig_lock > 0.3
        y = r.top() + (0 if big else 6)
        tpx = self.fit(e.cur["title"] if playing else "Поиск сигнала", r.width(), 52 if big else 34,
                       22, QFont.Weight.Bold, 2)
        title = e.cur["title"] if playing else "Поиск сигнала"
        t_col = (QColor(0, 255, 102) if st_mode == "winamp"
                 else QColor(255, 230, 185) if st_mode == "old"
                 else QColor(255, 255, 255, 250))
        a_col = (QColor(255, 185, 50) if st_mode == "winamp"
                 else QColor(235, 185, 120) if st_mode == "old"
                 else QColor(255, 255, 255, 190))
        m_col = (QColor(0, 210, 90, 180) if st_mode == "winamp"
                 else QColor(210, 165, 110, 160) if st_mode == "old"
                 else QColor(255, 255, 255, 125))

        h = self.wtext(p, title, QRectF(r.left(), y, r.width(), tpx * 2.4), tpx, t_col, QFont.Weight.Bold, 2)
        y += h + 6
        apx = 28 if big else 19
        sub = (e.cur["artist"] or "Неизвестный исполнитель") if playing else "Покрутите частоту или выберите станцию"
        self.text(p, sub, QRectF(r.left(), y, r.width(), apx * 1.5), apx, a_col)
        y += apx * 1.5 + 14
        if playing and c["show_bpm"]:
            ana = e.cur["ana"]
            mood = "Спокойно" if e.heat < 0.33 else "Бодро" if e.heat < 0.66 else "Жёстко"
            cpx = 18 if big else 13
            x = r.left()
            x += self.chip(p, x, y, f"{'~' if ana.get('fake') else ''}{ana['bpm']:.0f} BPM", e.accent, cpx)
            self.chip(p, x, y, mood, heat_color(e.heat, hex2rgb(c["calm_color"]), hex2rgb(c["hot_color"])), cpx)
        bottom = r.bottom()
        if c["show_spectrum"]:
            sh = min(86 if big else 70, r.height() * 0.24)
            self.draw_spectrum(p, QRectF(r.left(), bottom - sh, r.width(), sh))
            bottom -= sh + 12
        if playing and c["show_next"]:
            sch = e.scheds.get(station_key(e.locked))
            if sch:
                nx = sch.next_of(e.cur["id"])
                left = e.cur["dur"] - (time.time() - e.cur["t0"])
                npx = 18 if big else 13
                self.text(p, f"Дальше через {fmt_time(left)}: {nx['artist']} – {nx['title']}",
                          QRectF(r.left(), bottom - npx * 1.6, r.width(), npx * 1.6), npx, m_col)
                bottom -= npx * 1.6 + 2
        if playing and c["show_elapsed"]:
            npx = 18 if big else 13
            self.text(p, f"В эфире {fmt_time(time.time() - e.cur['t0'])} из {fmt_time(e.cur['dur'])}",
                      QRectF(r.left(), bottom - npx * 1.6, r.width(), npx * 1.6), npx, m_col)

    def draw_spectrum(self, p, r):
        e = self.eng
        st_mode = self.style()
        n = NB
        gap = max(2.0, r.width() / 160)
        bw = (r.width() - gap * (n - 1)) / n
        p.setPen(Qt.PenStyle.NoPen)
        if st_mode == "winamp":
            p.fillRect(r.adjusted(-2, -2, 2, 2), QColor(8, 10, 12))
            segs = 12
            sh = (r.height() - (segs - 1) * 1.5) / segs
            for i in range(n):
                val = float(e.bands[i]) ** 0.85
                lit = int(round(val * segs))
                x = r.left() + i * (bw + gap)
                for s in range(lit):
                    frac = s / max(1, segs - 1)
                    col = QColor(0, 235, 95) if frac < 0.55 else (QColor(255, 215, 0) if frac < 0.82 else QColor(255, 55, 45))
                    p.setBrush(col)
                    y = r.bottom() - (s + 1) * sh - s * 1.5
                    p.drawRect(QRectF(x, y, bw, sh))
                pk = int(clamp(float(e.peaks[i]) ** 0.85, 0, 1) * (segs - 1))
                if pk > 0:
                    p.setBrush(QColor(235, 255, 235))
                    py = r.bottom() - (pk + 1) * sh - pk * 1.5
                    p.drawRect(QRectF(x, py, bw, max(2.0, sh * 0.6)))
            return
        if st_mode == "old":
            for i in range(n):
                hh = max(3.0, r.height() * float(e.bands[i]) ** 0.9)
                col = lerp_rgb((200, 110, 25), (255, 215, 110), i / (n - 1))
                p.setBrush(qcol(col, 220))
                p.drawRoundedRect(QRectF(r.left() + i * (bw + gap), r.bottom() - hh, bw, hh), 2, 2)
            return
        for i in range(n):
            hh = max(3.0, r.height() * float(e.bands[i]) ** 0.9)
            col = lerp_rgb(e.accent2, e.accent, i / (n - 1))
            p.setBrush(qcol(col, 215))
            p.drawRoundedRect(QRectF(r.left() + i * (bw + gap), r.bottom() - hh, bw, hh), bw / 2, bw / 2)

    # --- шкала частот
    def draw_dial(self, p, r):
        e, c = self.eng, self.cfg
        st_mode = self.style()
        self.panel(p, r, 16, 16)
        pad = 22
        acc = ((0, 255, 102) if st_mode == "winamp"
               else (255, 178, 64) if st_mode == "old"
               else e.accent)
        ft = self.mkfont(56, QFont.Weight.Light)
        fm = QFontMetricsF(ft)
        wd = fm.horizontalAdvance("108.0") + 6
        fcol = (QColor(0, 255, 102) if st_mode == "winamp"
                else QColor(255, 215, 130) if st_mode == "old"
                else QColor(255, 255, 255, 250))
        self.text(p, f"{e.freq:.1f}", QRectF(r.left() + pad, r.top() + 8, wd, 68), 56, fcol,
                  QFont.Weight.Light, AR_, False)
        fx = r.left() + pad + wd + 10
        self.text(p, "FM", QRectF(fx, r.top() + 20, 40, 22), 16, fcol, QFont.Weight.Bold, AL, False)
        self.text(p, "МГц", QRectF(fx, r.top() + 41, 40, 18), 12,
                  QColor(255, 255, 255, 120) if st_mode == "apple" else fcol, QFont.Weight.Normal, AL, False)
        bx = fx + 46
        cnt = int(math.ceil(e.sig_near * 5 - 0.05))
        for i in range(5):
            hh = 7 + i * 5
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(qcol(acc, 255) if i < cnt else QColor(255, 255, 255, 40))
            p.drawRoundedRect(QRectF(bx + i * 8, r.top() + 57 - hh, 5, hh), 2, 2)

        # Кнопки справа налево: settings <- car <- vol_slider <- mute <- next <- prev
        x, y, hb = r.right() - pad, r.top() + 22, 36

        def put(w):
            nonlocal x
            x -= w
            rect = QRectF(x, y, w, hb)
            x -= 8
            return rect

        self.pill(p, "settings", put(40), icon="gear")
        self.pill(p, "car", put(66), label="Авто", on=c["car_mode"])
        vr = put(88)
        track = QRectF(vr.left(), vr.center().y() - 2.5, vr.width(), 5)
        v = 0.0 if c["muted"] else c["volume"]
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 40))
        p.drawRoundedRect(track, 2.5, 2.5)
        p.setBrush(qcol(acc, 230) if st_mode != "apple" else QColor(255, 255, 255, 220))
        p.drawRoundedRect(QRectF(track.left(), track.top(), track.width() * v, 5), 2.5, 2.5)
        p.drawEllipse(QPointF(track.left() + track.width() * v, track.center().y()), 7, 7)
        self.hit("vol", QRectF(vr.left() - 6, y, vr.width() + 12, hb), vr)
        self.pill(p, "mute", put(40), icon="muted" if c["muted"] else "speaker")
        self.pill(p, "seek", put(46), icon="next", data=1)
        self.pill(p, "seek", put(46), icon="prev", data=-1)

        sx0, sx1 = r.left() + pad, r.right() - pad
        sy = r.top() + 96
        if st_mode == "old":
            glass = QRectF(sx0 - 8, sy - 10, sx1 - sx0 + 16, 66)
            p.setPen(QPen(QColor(184, 134, 66, 130), 1))
            p.setBrush(QColor(35, 24, 14, 210))
            p.drawRoundedRect(glass, 8, 8)
        fmin, fmax = c["band_min"], c["band_max"]
        X = lambda f: sx0 + (f - fmin) / (fmax - fmin) * (sx1 - sx0)

        # Точки станций рисуем всегда, а подписи — с защитой от наложения (приоритет у активной/ближайшей)
        lbl_font = self.mkfont(11, QFont.Weight.Normal)
        lbl_fm = QFontMetricsF(lbl_font)
        occupied = []
        lk = station_key(e.locked) if e.locked else None
        sts_ordered = sorted(
            e.stations,
            key=lambda s: (0 if lk and station_key(s) == lk else 1, abs(float(s["freq"]) - e.freq)),
        )
        for st in sts_ordered:
            f_val = float(st["freq"])
            if f_val < fmin or f_val > fmax:
                continue
            sx = X(f_val)
            active = lk == station_key(st) and e.status != "searching"
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(qcol(acc) if active else QColor(255, 255, 255, 130))
            p.drawEllipse(QPointF(sx, sy + 20), 3.5 if active else 2.5, 3.5 if active else 2.5)

            tw = min(82.0, lbl_fm.horizontalAdvance(st["name"]) + 8.0)
            x0, x1 = clamp(sx - tw / 2, sx0, sx1 - tw), 0.0
            x1 = x0 + tw
            if not any(not (x1 + 6 < ox0 or x0 - 6 > ox1) for ox0, ox1 in occupied):
                occupied.append((x0, x1))
                self.text(p, st["name"], QRectF(x0, sy - 4, tw, 16), 11,
                          qcol(acc, 245) if active else QColor(255, 255, 255, 130),
                          QFont.Weight.DemiBold if active else QFont.Weight.Normal, AC)

        n = int(round((fmax - fmin) / 0.1))
        stepw = (sx1 - sx0) / max(1, n)
        base = sy + 28
        for i in range(n + 1):
            f = fmin + i * 0.1
            nearint = abs(f - round(f)) < 0.02
            half = abs(f * 2 - round(f * 2)) < 0.02
            if not nearint and not half and stepw < 2.4:
                continue
            ln = 15 if nearint else 10 if half else 5
            p.setPen(QPen(QColor(255, 255, 255, 150 if nearint else 80 if half else 45), 1))
            p.drawLine(QPointF(X(f), base), QPointF(X(f), base + ln))
            if nearint and int(round(f)) % 2 == 0 and X(f) - sx0 > 14 and sx1 - X(f) > 14:
                self.text(p, str(int(round(f))), QRectF(X(f) - 16, base + 17, 32, 16), 11,
                          QColor(255, 255, 255, 115), QFont.Weight.Normal, AC, False)
        nx = X(e.freq)
        needle_col = (255, 70, 50) if st_mode == "old" else acc
        p.setPen(QPen(qcol(needle_col, 70), 8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(nx, sy + 14), QPointF(nx, base + 18))
        p.setPen(QPen(qcol(needle_col, 255), 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(QPointF(nx, sy + 14), QPointF(nx, base + 18))
        self.hit("dial", QRectF(sx0 - 6, sy - 8, sx1 - sx0 + 12, 64), QRectF(sx0, sy, sx1 - sx0, 40))

    # --- режим «автомобильное радио»
    def draw_car(self, p, body):
        e, c = self.eng, self.cfg
        L, T, R, B = body.left(), body.top(), body.right(), body.bottom()
        W = body.width()
        self.hit("drag", QRectF(L, T, W, 90))
        pad = max(28.0, W * 0.03)
        tm, date = self.clock_texts()
        self.text(p, tm, QRectF(L + pad, T + 14, 420, 64), 52, QColor(255, 255, 255, 240), QFont.Weight.Light)
        self.text(p, date, QRectF(L + pad, T + 74, 420, 22), 15, QColor(255, 255, 255, 130))
        st = e.locked if e.status != "searching" else None
        self.text(p, st["name"] if st else "Нет сигнала", QRectF(L + W * 0.3, T + 22, W * 0.4, 44), 30,
                  QColor(255, 255, 255, 245), QFont.Weight.DemiBold, AC)
        self.pill(p, "settings", QRectF(R - pad - 48, T + 24, 48, 44), icon="gear")
        self.pill(p, "car", QRectF(R - pad - 48 - 12 - 110, T + 24, 110, 44), label="Выйти", px=16)

        pres_h = 66
        pres = QRectF(L + pad, B - pad - pres_h, W - 2 * pad, pres_h)
        sts = e.stations
        if sts:
            wch = clamp((pres.width() - 10 * (len(sts) - 1)) / len(sts), 110, 190)
            vis = max(1, int((pres.width() + 10) // (wch + 10)))
            idx = min(range(len(sts)), key=lambda i: abs(float(sts[i]["freq"]) - e.freq))
            start = max(0, min(idx - vis // 2, len(sts) - vis))
            for k, s in enumerate(sts[start:start + vis]):
                rect = QRectF(pres.left() + k * (wch + 10), pres.top(), wch, pres_h)
                on = e.locked is not None and station_key(e.locked) == station_key(s) and e.status != "searching"
                p.setPen(Qt.PenStyle.NoPen)
                hov = self.hover and self.hover[0] == "station" and abs(self.hover[1] - float(s["freq"])) < 1e-6
                p.setBrush(qcol(ui_col(e.accent), 225) if on else QColor(255, 255, 255, 34 if hov else 20))
                p.drawRoundedRect(rect, 16, 16)
                self.text(p, f"{float(s['freq']):.1f}", QRectF(rect.left() + 14, rect.top() + 8, rect.width() - 28, 26), 20,
                          QColor(255, 255, 255), QFont.Weight.Bold)
                self.text(p, s["name"], QRectF(rect.left() + 14, rect.top() + 34, rect.width() - 28, 22), 14,
                          QColor(255, 255, 255, 190))
                self.hit("station", rect, float(s["freq"]))
        ctrl = QRectF(L + pad, pres.top() - 18 - 76, W - 2 * pad, 76)
        self.pill(p, "seek", QRectF(ctrl.left(), ctrl.top(), 150, 76), icon="prev", data=-1)
        self.pill(p, "seek", QRectF(ctrl.right() - 150, ctrl.top(), 150, 76), icon="next", data=1)
        self.pill(p, "mute", QRectF(ctrl.left() + 166, ctrl.top(), 76, 76),
                  icon="muted" if c["muted"] else "speaker")
        vr = QRectF(ctrl.left() + 266, ctrl.center().y() - 4, ctrl.width() - 300 - 120, 8)
        v = 0.0 if c["muted"] else c["volume"]
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(255, 255, 255, 40))
        p.drawRoundedRect(vr, 4, 4)
        p.setBrush(QColor(255, 255, 255, 230))
        p.drawRoundedRect(QRectF(vr.left(), vr.top(), vr.width() * v, 8), 4, 4)
        p.drawEllipse(QPointF(vr.left() + vr.width() * v, vr.center().y()), 14, 14)
        self.hit("vol", QRectF(vr.left() - 14, ctrl.top(), vr.width() + 28, 76), vr)
        content = QRectF(L + pad, T + 110, W - 2 * pad, ctrl.top() - 20 - T - 110)
        side = min(content.height(), W * 0.34)
        cov = QRectF(content.left(), content.top() + (content.height() - side) / 2, side, side)
        self.draw_cover(p, cov)
        tx = cov.right() + pad * 1.2
        tr = QRectF(tx, content.top(), content.right() - tx, content.height())
        fpx = clamp(content.height() * 0.3, 60, 170)
        self.text(p, f"{e.freq:.1f}", QRectF(tr.left(), tr.top() - fpx * 0.1, tr.width(), fpx * 1.1), fpx,
                  QColor(255, 255, 255, 250), QFont.Weight.Light)
        info = QRectF(tr.left(), tr.top() + fpx * 1.05, tr.width(), tr.height() - fpx * 1.05)
        self.draw_info(p, info, big=True)
