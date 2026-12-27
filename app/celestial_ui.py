"""CloudHime 天宮書房：星月玻璃美學與微動態介面引擎。

THESIS: 小窗負責翻譯，大窗按任務分頁；以統一的天宮星月玻璃質感與柔和微動態貫穿整體。
OWN-WORLD: 雲端白晝珍珠玻璃／星夜天宮紫金星輝，搭配活靈活現的偵探公主插畫。
STORY: 選擇引擎，設定擷取與顯示，需要時研究作品，再回小窗翻譯。
FIRST VIEWPORT: 左側四分頁操作區、右側帶星輝微動態與視差的公主插畫、固定玻璃儲存列。
FORM: 沿用 PySide6 原生控制與既有訊號，並在高對比模式下完整保留無干擾純色介面。
"""
from __future__ import annotations

import math
import tempfile
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTabBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)


def _parse_rgba(color) -> QColor:
    text = str(color or "").strip()
    if text.startswith("rgba(") and text.endswith(")"):
        channels = text[5:-1].split(",")
        if len(channels) == 4:
            rgb = tuple(int(float(ch.strip())) for ch in channels[:3])
            alpha_text = channels[3].strip()
            alpha_value = float(alpha_text)
            is_fractional = any(marker in alpha_text.lower() for marker in (".", "e"))
            if is_fractional and 0.0 <= alpha_value <= 1.0:
                alpha_value *= 255.0
            return QColor(*rgb, max(0, min(255, int(round(alpha_value)))))
        if len(channels) == 3:
            return QColor(*(int(float(ch.strip())) for ch in channels))
    return QColor(text)


def _draw_four_point_star(painter: QPainter, cx: float, cy: float, radius: float, color: QColor):
    """Draw a delicate 4-point celestial sparkle."""
    if radius <= 0.4 or color.alpha() <= 1:
        return
    inner = radius * 0.24
    path = QPainterPath()
    path.moveTo(cx, cy - radius)
    path.quadTo(cx + inner * 0.45, cy - inner * 0.45, cx + radius, cy)
    path.quadTo(cx + inner * 0.45, cy + inner * 0.45, cx, cy + radius)
    path.quadTo(cx - inner * 0.45, cy + inner * 0.45, cx - radius, cy)
    path.quadTo(cx - inner * 0.45, cy - inner * 0.45, cx, cy - radius)
    path.closeSubpath()
    painter.setPen(Qt.NoPen)
    painter.setBrush(color)
    painter.drawPath(path)


def _draw_crescent_moon(painter: QPainter, cx: float, cy: float, radius: float, color: QColor):
    """Draw a tiny delicate crescent moon ornament."""
    outer = QPainterPath()
    outer.addEllipse(QPointF(cx, cy), radius, radius)
    cutout = QPainterPath()
    cutout.addEllipse(QPointF(cx + radius * 0.42, cy - radius * 0.22), radius * 0.82, radius * 0.82)
    crescent = outer.subtracted(cutout)
    painter.setPen(Qt.NoPen)
    painter.setBrush(color)
    painter.drawPath(crescent)


def chrome_icon(kind, color):
    """Crisp vector window controls that do not depend on a symbol font."""
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    ink = _parse_rgba(color)
    pen = QPen(ink, 2.4)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    if kind == "close":
        painter.drawLine(10, 10, 22, 22)
        painter.drawLine(22, 10, 10, 22)
    elif kind == "minimize":
        painter.drawLine(9, 16, 23, 16)
    elif kind == "settings":
        painter.drawEllipse(QPointF(16, 16), 5.2, 5.2)
        for step in range(6):
            angle = step * math.pi / 3.0
            x1 = 16 + math.cos(angle) * 7.2
            y1 = 16 + math.sin(angle) * 7.2
            x2 = 16 + math.cos(angle) * 9.8
            y2 = 16 + math.sin(angle) * 9.8
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
    else:
        painter.drawLine(8, 16, 24, 16)
    painter.end()
    pixmap.setDevicePixelRatio(2)
    return QIcon(pixmap)




_ICON_CACHE: dict[tuple[str, str], str] = {}


def _cached_vector_icon_path(kind: str, color_str: str) -> str:
    """Render a crisp 2x vector chevron or checkmark PNG to temp storage for QSS."""
    ink = _parse_rgba(color_str)
    key = (kind, ink.name(QColor.HexArgb))
    cached = _ICON_CACHE.get(key)
    if cached and Path(cached).is_file():
        return cached
    icon_dir = Path(tempfile.gettempdir()) / "cloudhime_ui_icons"
    icon_dir.mkdir(parents=True, exist_ok=True)
    safe_hex = ink.name(QColor.HexArgb).lstrip("#")
    target = icon_dir / f"{kind}_{safe_hex}.png"
    if not target.is_file():
        pixmap = QPixmap(24, 24)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)
        pen = QPen(ink, 3.0)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen)
        if kind == "chevron_down":
            painter.drawLine(QPointF(5.0, 9.0), QPointF(12.0, 16.0))
            painter.drawLine(QPointF(12.0, 16.0), QPointF(19.0, 9.0))
        elif kind == "check_mark":
            painter.drawLine(QPointF(5.0, 12.5), QPointF(10.0, 17.5))
            painter.drawLine(QPointF(10.0, 17.5), QPointF(19.0, 7.0))
        painter.end()
        pixmap.save(str(target), "PNG")
    posix = target.as_posix()
    _ICON_CACHE[key] = posix
    return posix


def style_combo_chevrons(root_widget, color):
    """Apply a crisp vector down-arrow icon via QSS to QComboBox children (GC-safe)."""
    if root_widget is None:
        return
    icon_url = _cached_vector_icon_path("chevron_down", color)
    arrow_rule = f" QComboBox::down-arrow {{ image: url('{icon_url}'); width: 12px; height: 12px; margin-right: 6px; }}"
    for combo in root_widget.findChildren(QComboBox):
        qss = combo.styleSheet() or ""
        if "QComboBox::down-arrow { image: none; }" in qss:
            combo.setStyleSheet(qss.replace("QComboBox::down-arrow { image: none; }", arrow_rule.strip()))
        elif "QComboBox::down-arrow" not in qss:
            combo.setStyleSheet(qss + arrow_rule)


class CelestialChevronButton(QToolButton):
    """Sleek rotating vector chevron toggle button (smooth 0deg -> 90deg)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._angle = 0.0
        self._target_angle = 0.0
        self._ink = QColor("#342962")
        self._high_contrast = False
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._step)
        self.toggled.connect(self._on_toggled)

    def set_chevron_color(self, color, *, high_contrast=False):
        self._ink = _parse_rgba(color)
        self._high_contrast = bool(high_contrast)
        self.update()

    def setArrowType(self, arrow_type):
        super().setArrowType(arrow_type)
        self._target_angle = 90.0 if arrow_type == Qt.DownArrow else 0.0
        if self._high_contrast or not self.isVisible():
            self._angle = self._target_angle
            self.update()
        elif not self._timer.isActive():
            self._timer.start()

    def _on_toggled(self, checked):
        self._target_angle = 90.0 if checked else 0.0
        if self._high_contrast or not self.isVisible():
            self._angle = self._target_angle
            self.update()
        elif not self._timer.isActive():
            self._timer.start()

    def _step(self):
        diff = self._target_angle - self._angle
        if abs(diff) < 1.0:
            self._angle = self._target_angle
            self._timer.stop()
        else:
            self._angle += diff * 0.30
        self.update()

    def hideEvent(self, event):
        super().hideEvent(event)
        if self._timer.isActive():
            self._timer.stop()

    def paintEvent(self, event):
        # Let Qt paint the styled button frame (background, hover, focus border) without default arrow
        saved_arrow = self.arrowType()
        super().setArrowType(Qt.NoArrow)
        try:
            super().paintEvent(event)
        finally:
            super().setArrowType(saved_arrow)

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.translate(self.width() / 2.0, self.height() / 2.0)
        painter.rotate(self._angle)
        pen = QPen(self._ink, 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        painter.setPen(pen)
        painter.drawLine(QPointF(-2.2, -4.5), QPointF(2.8, 0.0))
        painter.drawLine(QPointF(2.8, 0.0), QPointF(-2.2, 4.5))
        painter.end()

# Deterministic starfield descriptors (x_ratio, y_ratio, size, speed, phase, is_gold)
_AMBIENT_STARS = (
    (0.11, 0.14, 4.2, 1.35, 0.2, True),
    (0.26, 0.08, 2.8, 1.80, 1.4, False),
    (0.46, 0.12, 3.6, 1.15, 2.7, True),
    (0.74, 0.10, 4.6, 1.45, 0.9, True),
    (0.89, 0.18, 3.0, 2.05, 3.8, False),
    (0.08, 0.56, 3.4, 1.55, 4.5, False),
    (0.92, 0.64, 4.0, 1.25, 2.1, True),
    (0.18, 0.88, 3.2, 1.65, 5.1, True),
    (0.84, 0.89, 3.6, 1.40, 1.7, False),
)

_PORTRAIT_STARS = (
    (0.15, 0.12, 6.2, 1.25, 0.3, True),
    (0.28, 0.22, 3.8, 1.85, 1.9, False),
    (0.84, 0.14, 5.6, 1.40, 2.8, True),
    (0.76, 0.28, 3.4, 2.10, 4.1, False),
    (0.12, 0.44, 4.4, 1.55, 5.2, True),
    (0.89, 0.52, 4.2, 1.30, 0.8, True),
    (0.20, 0.76, 5.0, 1.65, 3.3, False),
    (0.82, 0.78, 4.6, 1.50, 1.1, True),
    (0.50, 0.09, 3.6, 1.95, 4.7, True),
)


class CelestialRemoteFrame(QFrame):
    """Main floating remote shell with layered celestial glass & ambient starlight."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._theme_key = "light"
        self._phase = 0.0
        self._active = False
        self._timer = QTimer(self)
        self._timer.setInterval(45)
        self._timer.timeout.connect(self._tick)

    def set_theme_key(self, theme_key: str):
        self._theme_key = str(theme_key or "light")
        self._sync_timer()
        self.update()

    def set_active(self, active: bool):
        self._active = bool(active)
        self.update()

    def _sync_timer(self):
        if self._theme_key == "high_contrast" or not self.isVisible():
            if self._timer.isActive():
                self._timer.stop()
        elif not self._timer.isActive():
            self._timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_timer()

    def hideEvent(self, event):
        super().hideEvent(event)
        if self._timer.isActive():
            self._timer.stop()

    def _tick(self):
        step = 0.075 if self._active else 0.032
        self._phase = (self._phase + step) % (math.tau * 8.0)
        self.update()

    def paintEvent(self, event):
        if self._theme_key == "high_contrast":
            super().paintEvent(event)
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        radius = 18.0
        clip = QPainterPath()
        clip.addRoundedRect(rect, radius, radius)
        painter.setClipPath(clip)

        dark = self._theme_key == "dark"
        # Layered celestial backdrop gradient
        bg = QLinearGradient(rect.topLeft(), rect.bottomRight())
        if dark:
            bg.setColorAt(0.0, QColor(24, 24, 52, 248))
            bg.setColorAt(0.45, QColor(30, 29, 62, 248))
            bg.setColorAt(1.0, QColor(21, 22, 46, 250))
        else:
            bg.setColorAt(0.0, QColor(253, 251, 255, 250))
            bg.setColorAt(0.52, QColor(246, 243, 255, 248))
            bg.setColorAt(1.0, QColor(239, 236, 252, 250))
        painter.fillPath(clip, bg)

        # Soft ambient aurora orb behind top-left avatar & bottom-right corner
        pulse = 0.5 + 0.5 * math.sin(self._phase * 0.9)
        orb1 = QRadialGradient(QPointF(rect.left() + 44, rect.top() + 34), 135)
        if dark:
            orb1.setColorAt(0.0, QColor(168, 138, 255, int(42 + 24 * pulse)))
            orb1.setColorAt(0.55, QColor(242, 202, 107, int(14 + 12 * pulse)))
            orb1.setColorAt(1.0, QColor(0, 0, 0, 0))
        else:
            orb1.setColorAt(0.0, QColor(156, 128, 255, int(36 + 18 * pulse)))
            orb1.setColorAt(0.6, QColor(232, 196, 112, int(20 + 10 * pulse)))
            orb1.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.fillRect(rect, orb1)

        orb2 = QRadialGradient(QPointF(rect.right() - 36, rect.bottom() - 28), 150)
        if dark:
            orb2.setColorAt(0.0, QColor(110, 186, 255, int(26 + 18 * (1.0 - pulse))))
            orb2.setColorAt(1.0, QColor(0, 0, 0, 0))
        else:
            orb2.setColorAt(0.0, QColor(138, 176, 255, int(28 + 14 * (1.0 - pulse))))
            orb2.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.fillRect(rect, orb2)

        # Top glass reflection sheen
        sheen = QLinearGradient(rect.topLeft(), QPointF(rect.left(), rect.top() + 52))
        sheen.setColorAt(0.0, QColor(255, 255, 255, 36 if dark else 155))
        sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.fillRect(QRectF(rect.left(), rect.top(), rect.width(), 52), sheen)

        # Ambient twinkling starlight motes
        for rx, ry, size, speed, offset, is_gold in _AMBIENT_STARS:
            twinkle = 0.25 + 0.75 * (0.5 + 0.5 * math.sin(self._phase * speed + offset))
            drift_y = math.sin(self._phase * 0.45 + offset) * 2.4
            cx = rect.left() + rect.width() * rx
            cy = rect.top() + rect.height() * ry + drift_y
            if dark:
                base = QColor(250, 218, 128) if is_gold else QColor(198, 184, 255)
                alpha = int((95 if is_gold else 80) * twinkle)
            else:
                base = QColor(214, 168, 68) if is_gold else QColor(136, 108, 228)
                alpha = int((85 if is_gold else 68) * twinkle)
            base.setAlpha(alpha)
            _draw_four_point_star(painter, cx, cy, size * (0.75 + 0.3 * twinkle), base)

        painter.setClipping(False)

        # Outer celestial rim + inner golden filigree highlight
        border_grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        if dark:
            border_grad.setColorAt(0.0, QColor(242, 202, 107, 165 if self._active else 120))
            border_grad.setColorAt(0.5, QColor(173, 154, 255, 145))
            border_grad.setColorAt(1.0, QColor(122, 188, 255, 115))
        else:
            border_grad.setColorAt(0.0, QColor(218, 174, 82, 145 if self._active else 108))
            border_grad.setColorAt(0.5, QColor(138, 114, 224, 125))
            border_grad.setColorAt(1.0, QColor(168, 148, 238, 105))
        painter.setPen(QPen(QBrush(border_grad), 1.6))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(rect, radius, radius)

        inner_pen = QPen(QColor(255, 255, 255, 34 if dark else 190), 1.0)
        painter.setPen(inner_pen)
        painter.drawRoundedRect(rect.adjusted(1.5, 1.5, -1.5, -1.5), radius - 1.5, radius - 1.5)
        painter.end()


class CelestialBackdropPanel(QFrame):
    """Settings backdrop with subtle celestial gold rim & ambient sky starlight."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._theme_key = "light"
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(55)
        self._timer.timeout.connect(self._tick)

    def set_theme_key(self, theme_key: str):
        self._theme_key = str(theme_key or "light")
        self._sync_timer()
        self.update()

    def _sync_timer(self):
        if self._theme_key == "high_contrast" or not self.isVisible():
            if self._timer.isActive():
                self._timer.stop()
        elif not self._timer.isActive():
            self._timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_timer()

    def hideEvent(self, event):
        super().hideEvent(event)
        if self._timer.isActive():
            self._timer.stop()

    def _tick(self):
        self._phase = (self._phase + 0.03) % (math.tau * 8.0)
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._theme_key == "high_contrast":
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        clip = QPainterPath()
        clip.addRoundedRect(rect, 18.0, 18.0)
        painter.setClipPath(clip)

        dark = self._theme_key == "dark"
        # Soft atmospheric veil so the palace background harmonizes with frosted cards
        veil = QLinearGradient(rect.topLeft(), rect.bottomRight())
        if dark:
            veil.setColorAt(0.0, QColor(18, 18, 42, 118))
            veil.setColorAt(0.55, QColor(24, 23, 52, 76))
            veil.setColorAt(1.0, QColor(16, 17, 38, 112))
        else:
            veil.setColorAt(0.0, QColor(250, 247, 255, 116))
            veil.setColorAt(0.55, QColor(244, 240, 255, 76))
            veil.setColorAt(1.0, QColor(238, 233, 252, 108))
        painter.fillPath(clip, veil)

        # Ambient floating sparkles across the palace header/edges
        for rx, ry, size, speed, offset, is_gold in _AMBIENT_STARS:
            twinkle = 0.25 + 0.75 * (0.5 + 0.5 * math.sin(self._phase * speed + offset))
            cx = rect.left() + rect.width() * rx
            cy = rect.top() + rect.height() * ry + math.sin(self._phase * 0.5 + offset) * 3.0
            color = (
                QColor(252, 222, 134) if (dark and is_gold)
                else QColor(202, 188, 255) if dark
                else QColor(220, 176, 76) if is_gold
                else QColor(146, 118, 234)
            )
            color.setAlpha(int((110 if dark else 95) * twinkle))
            _draw_four_point_star(painter, cx, cy, size * 1.1 * (0.75 + 0.3 * twinkle), color)

        painter.setClipping(False)
        # Luminous celestial gold-lavender outer border
        border_grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        if dark:
            border_grad.setColorAt(0.0, QColor(242, 202, 107, 155))
            border_grad.setColorAt(0.5, QColor(173, 154, 255, 135))
            border_grad.setColorAt(1.0, QColor(242, 202, 107, 135))
        else:
            border_grad.setColorAt(0.0, QColor(218, 176, 86, 145))
            border_grad.setColorAt(0.5, QColor(142, 118, 226, 135))
            border_grad.setColorAt(1.0, QColor(218, 176, 86, 130))
        painter.setPen(QPen(QBrush(border_grad), 1.8))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(rect, 18.0, 18.0)
        painter.end()


class CelestialCrest(QWidget):
    """Tiny glowing moon-and-star emblem beside the CloudHime title."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._theme_key = "light"
        self._phase = 0.0
        self.setFixedSize(26, 26)
        self._timer = QTimer(self)
        self._timer.setInterval(55)
        self._timer.timeout.connect(self._tick)

    def set_theme_key(self, theme_key: str):
        self._theme_key = str(theme_key or "light")
        self.setVisible(self._theme_key != "high_contrast")
        self._sync_timer()
        self.update()

    def _sync_timer(self):
        if self._theme_key == "high_contrast" or not self.isVisible():
            if self._timer.isActive():
                self._timer.stop()
        elif not self._timer.isActive():
            self._timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_timer()

    def hideEvent(self, event):
        super().hideEvent(event)
        if self._timer.isActive():
            self._timer.stop()

    def _tick(self):
        self._phase = (self._phase + 0.05) % math.tau
        self.update()

    def paintEvent(self, event):
        if self._theme_key == "high_contrast":
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        dark = self._theme_key == "dark"
        cx, cy = self.width() / 2.0, self.height() / 2.0
        pulse = 0.5 + 0.5 * math.sin(self._phase)

        glow = QRadialGradient(QPointF(cx, cy), 13.0)
        glow.setColorAt(0.0, QColor(242, 202, 107, int(92 + 52 * pulse) if dark else int(74 + 42 * pulse)))
        glow.setColorAt(0.65, QColor(152, 124, 245, 42))
        glow.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.setPen(Qt.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(QPointF(cx, cy), 12.5, 12.5)

        moon_color = QColor("#F8D878") if dark else QColor("#C6932E")
        _draw_crescent_moon(painter, cx - 1.0, cy + 0.5, 7.2, moon_color)

        star_color = QColor("#E4D8FF") if dark else QColor("#7B5CE6")
        star_color.setAlpha(int(175 + 75 * pulse))
        _draw_four_point_star(painter, cx + 6.0, cy - 5.2, 3.6 + 0.7 * pulse, star_color)
        painter.end()


class PrincessPortrait(QWidget):
    """Living right-hand CloudHime character with celestial frame, parallax & sparkles."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._image = QPixmap()
        self._theme_key = "light"
        self._badge_text = "✦ CloudHime · 天宮書房 ✦"
        self._phase = 0.0
        self._hover_target = QPointF(0.0, 0.0)
        self._hover_current = QPointF(0.0, 0.0)
        self._ripples: list[tuple[QPointF, float]] = []
        self.setMinimumWidth(250)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName("CloudHime")
        self._timer = QTimer(self)
        self._timer.setInterval(33)
        self._timer.timeout.connect(self._tick)

    def set_art(self, path):
        self._image = QPixmap(str(path)) if path else QPixmap()
        self.update()

    def set_theme_key(self, theme_key: str):
        self._theme_key = str(theme_key or "light")
        self._sync_timer()
        self.update()

    def set_badge_text(self, text: str):
        self._badge_text = str(text or "✦ CloudHime ✦")
        self.update()

    def _sync_timer(self):
        if self._theme_key == "high_contrast" or not self.isVisible():
            if self._timer.isActive():
                self._timer.stop()
        elif not self._timer.isActive():
            self._timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_timer()

    def hideEvent(self, event):
        super().hideEvent(event)
        if self._timer.isActive():
            self._timer.stop()

    def mouseMoveEvent(self, event):
        w = max(1.0, float(self.width()))
        h = max(1.0, float(self.height()))
        pos = event.position()
        nx = max(-1.0, min(1.0, (pos.x() / w) * 2.0 - 1.0))
        ny = max(-1.0, min(1.0, (pos.y() / h) * 2.0 - 1.0))
        self._hover_target = QPointF(nx, ny)
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._hover_target = QPointF(0.0, 0.0)
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self._theme_key != "high_contrast":
            self._ripples.append((event.position(), 0.0))
            if len(self._ripples) > 4:
                self._ripples.pop(0)
            self.update()
        super().mousePressEvent(event)

    def _tick(self):
        self._phase = (self._phase + 0.036) % (math.tau * 12.0)
        # Smooth spring easing for mouse parallax
        self._hover_current = QPointF(
            self._hover_current.x() + (self._hover_target.x() - self._hover_current.x()) * 0.12,
            self._hover_current.y() + (self._hover_target.y() - self._hover_current.y()) * 0.12,
        )
        if self._ripples:
            self._ripples = [(pt, p + 0.045) for pt, p in self._ripples if p + 0.045 < 1.0]
        self.update()

    def paintEvent(self, event):
        if self._image.isNull():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)

        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        radius = 16.0
        clip = QPainterPath()
        clip.addRoundedRect(rect, radius, radius)
        painter.setClipPath(clip)

        # The authored character occupies the right 44% of the landscape asset.
        source = QRectF(
            self._image.width() * 0.56,
            0.0,
            self._image.width() * 0.44,
            float(self._image.height()),
        )
        ratio = rect.width() / max(1.0, rect.height())
        if source.width() / source.height() > ratio:
            width = source.height() * ratio
            source.setLeft(source.center().x() - width / 2.0)
            source.setWidth(width)
        else:
            height = source.width() / ratio
            source.setTop((source.height() - height) / 2.0)
            source.setHeight(height)

        # Gentle breathing zoom + interactive parallax (clamped inside image bounds)
        zoom = 1.028 + 0.008 * math.sin(self._phase * 0.55)
        zw = source.width() / zoom
        zh = source.height() / zoom
        max_dx = (source.width() - zw) * 0.45
        max_dy = (source.height() - zh) * 0.45
        float_y = math.sin(self._phase * 0.7) * max_dy * 0.35
        dx = self._hover_current.x() * max_dx
        dy = self._hover_current.y() * max_dy + float_y
        anim_source = QRectF(
            source.center().x() - zw / 2.0 + dx,
            source.center().y() - zh / 2.0 + dy,
            zw,
            zh,
        )
        # Keep top edge safe so her detective hat is never clipped
        if anim_source.top() < 0.0:
            anim_source.moveTop(0.0)
        if anim_source.right() > self._image.width():
            anim_source.moveRight(float(self._image.width()))
        if anim_source.bottom() > self._image.height():
            anim_source.moveBottom(float(self._image.height()))

        painter.drawPixmap(rect, self._image, anim_source)

        dark = self._theme_key == "dark"
        # Soft luminous atmospheric rim glow at top & bottom vignette for nameplate legibility
        top_glow = QLinearGradient(rect.topLeft(), QPointF(rect.left(), rect.top() + 54))
        top_glow.setColorAt(0.0, QColor(246, 224, 152, 46 if dark else 68))
        top_glow.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.fillRect(QRectF(rect.left(), rect.top(), rect.width(), 54), top_glow)

        bottom_veil = QLinearGradient(QPointF(rect.left(), rect.bottom() - 84), rect.bottomLeft())
        if dark:
            bottom_veil.setColorAt(0.0, QColor(18, 17, 42, 0))
            bottom_veil.setColorAt(1.0, QColor(18, 17, 42, 185))
        else:
            bottom_veil.setColorAt(0.0, QColor(56, 40, 108, 0))
            bottom_veil.setColorAt(1.0, QColor(48, 34, 96, 138))
        painter.fillRect(QRectF(rect.left(), rect.bottom() - 84, rect.width(), 84), bottom_veil)

        # Twinkling celestial sparkles drifting gently across the portrait sky
        for rx, ry, size, speed, offset, is_gold in _PORTRAIT_STARS:
            twinkle = 0.22 + 0.78 * (0.5 + 0.5 * math.sin(self._phase * speed + offset))
            drift_y = math.sin(self._phase * 0.55 + offset) * 4.5
            drift_x = math.cos(self._phase * 0.4 + offset) * 2.5
            cx = rect.left() + rect.width() * rx + drift_x
            cy = rect.top() + rect.height() * ry + drift_y
            star_col = QColor(255, 232, 148) if is_gold else QColor(235, 224, 255)
            star_col.setAlpha(int((195 if dark else 175) * twinkle))
            _draw_four_point_star(painter, cx, cy, size * (0.72 + 0.34 * twinkle), star_col)

        # Interactive starlight click ripples
        for pt, prog in self._ripples:
            fade = (1.0 - prog) ** 1.5
            r = 8.0 + prog * 54.0
            ring_col = QColor(255, 224, 130, int(190 * fade))
            painter.setPen(QPen(ring_col, 1.8))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(pt, r, r)
            for idx in range(4):
                ang = idx * (math.pi / 2.0) + prog * 1.4
                sx = pt.x() + math.cos(ang) * r
                sy = pt.y() + math.sin(ang) * r
                _draw_four_point_star(painter, sx, sy, 4.8 * fade, QColor(255, 240, 185, int(230 * fade)))

        # Delicate frosted celestial nameplate at the bottom
        badge_font = QFont(self.font())
        badge_font.setPointSize(9)
        badge_font.setWeight(QFont.DemiBold)
        painter.setFont(badge_font)
        fm = QFontMetrics(badge_font)
        text_w = fm.horizontalAdvance(self._badge_text)
        pill_w = min(rect.width() - 24.0, text_w + 26.0)
        pill_h = 26.0
        pill_rect = QRectF(
            rect.center().x() - pill_w / 2.0,
            rect.bottom() - pill_h - 12.0,
            pill_w,
            pill_h,
        )
        painter.setPen(QPen(QColor(248, 214, 128, 165), 1.0))
        painter.setBrush(QColor(22, 20, 48, 168) if dark else QColor(42, 30, 82, 146))
        painter.drawRoundedRect(pill_rect, pill_h / 2.0, pill_h / 2.0)
        painter.setPen(QColor("#FFF6DE"))
        painter.drawText(pill_rect, Qt.AlignCenter, self._badge_text)

        painter.setClipping(False)

        # Sculpted double celestial gold-lavender frame
        frame_grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        if dark:
            frame_grad.setColorAt(0.0, QColor(246, 208, 114, 215))
            frame_grad.setColorAt(0.5, QColor(186, 166, 255, 190))
            frame_grad.setColorAt(1.0, QColor(246, 208, 114, 205))
        else:
            frame_grad.setColorAt(0.0, QColor(222, 178, 86, 210))
            frame_grad.setColorAt(0.5, QColor(148, 122, 232, 185))
            frame_grad.setColorAt(1.0, QColor(222, 178, 86, 195))
        painter.setPen(QPen(QBrush(frame_grad), 1.8))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(rect, radius, radius)

        inner_frame = rect.adjusted(4.5, 4.5, -4.5, -4.5)
        painter.setPen(QPen(QColor(255, 238, 188, 110 if dark else 135), 0.9))
        painter.drawRoundedRect(inner_frame, radius - 3.5, radius - 3.5)

        # Delicate corner star ornaments
        ornament_col = QColor(255, 224, 134, 225) if dark else QColor(248, 214, 118, 235)
        _draw_four_point_star(painter, rect.left() + 14, rect.top() + 14, 5.2, ornament_col)
        _draw_four_point_star(painter, rect.right() - 14, rect.top() + 14, 5.2, ornament_col)
        painter.end()


class PrincessAvatar(PrincessPortrait):
    """Luminous circular mascot badge with an orbiting golden-lavender star halo."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(0)
        self.setFixedSize(44, 44)
        self.setCursor(Qt.ArrowCursor)
        self._orbit_angle = 0.0
        self._active = False
        self._timer.setInterval(40)

    def set_active(self, active: bool):
        self._active = bool(active)
        self.update()

    def _tick(self):
        step = 0.11 if self._active else 0.032
        self._orbit_angle = (self._orbit_angle + step) % math.tau
        self._phase = (self._phase + step * 0.8) % math.tau
        self.update()

    def paintEvent(self, event):
        if self._image.isNull():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)

        cx = self.width() / 2.0
        cy = self.height() / 2.0
        dark = self._theme_key == "dark"
        pulse = 0.5 + 0.5 * math.sin(self._phase)

        # Soft halo aura behind portrait
        aura = QRadialGradient(QPointF(cx, cy), cx)
        if self._active:
            aura.setColorAt(0.55, QColor(248, 212, 118, int(115 + 65 * pulse)))
            aura.setColorAt(0.85, QColor(168, 136, 255, int(90 + 50 * pulse)))
        else:
            aura.setColorAt(0.62, QColor(176, 148, 255, int(72 + 34 * pulse) if dark else int(62 + 28 * pulse)))
            aura.setColorAt(0.88, QColor(242, 202, 107, int(44 + 24 * pulse)))
        aura.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.setPen(Qt.NoPen)
        painter.setBrush(aura)
        painter.drawEllipse(QPointF(cx, cy), cx, cy)

        # Circular clipped portrait
        avatar_rect = QRectF(3.5, 3.5, self.width() - 7.0, self.height() - 7.0)
        clip = QPainterPath()
        clip.addEllipse(avatar_rect)
        painter.setClipPath(clip)
        side = self._image.height() * 0.36
        source = QRectF(
            self._image.width() * 0.79 - side / 2.0,
            self._image.height() * 0.13,
            side,
            side,
        )
        painter.drawPixmap(avatar_rect, self._image, source)
        painter.setClipping(False)

        # Celestial golden-lavender rim
        rim = QLinearGradient(avatar_rect.topLeft(), avatar_rect.bottomRight())
        rim.setColorAt(0.0, QColor("#FFE294") if dark else QColor("#E2B34B"))
        rim.setColorAt(0.55, QColor("#B99EFF") if dark else QColor("#7B5CE6"))
        rim.setColorAt(1.0, QColor("#F6CA66") if dark else QColor("#D8A642"))
        painter.setPen(QPen(QBrush(rim), 1.7))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(avatar_rect)

        # Orbiting tiny golden star mote on the rim
        orbit_r = avatar_rect.width() / 2.0 + 0.6
        ox = cx + math.cos(self._orbit_angle) * orbit_r
        oy = cy + math.sin(self._orbit_angle) * orbit_r
        _draw_four_point_star(
            painter,
            ox,
            oy,
            4.2 if self._active else 3.2,
            QColor("#FFF0B8") if dark else QColor("#F2BE48"),
        )
        painter.end()


class CelestialTabBar(QTabBar):
    """QTabBar with spring-gliding glowing indicator & clean non-mnemonic text."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._theme_key = "light"
        self._accent = QColor("#7052D6")
        self._gold = QColor("#D8AF56")
        self._text_color = QColor("#1C1C1E")
        self._hover_bg = QColor(112, 82, 214, 24)
        self._focus_color = QColor("#007AFF")
        self._hover_index = -1
        self._ind_x = 0.0
        self._ind_w = 0.0
        self._ind_initialized = False
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(16)
        self._anim_timer.timeout.connect(self._step_indicator)
        self.currentChanged.connect(self._on_tab_changed)

    def set_celestial_palette(self, theme_key: str, *, accent: str, text: str, hover_bg: str, focus: str):
        self._theme_key = str(theme_key or "light")
        self._accent = _parse_rgba(accent)
        self._gold = QColor("#F2CA6B") if self._theme_key == "dark" else QColor("#D8AF56")
        self._text_color = _parse_rgba(text)
        self._hover_bg = _parse_rgba(hover_bg)
        self._focus_color = _parse_rgba(focus)
        self._snap_indicator()
        self.update()

    def _target_indicator(self) -> tuple[float, float]:
        idx = self.currentIndex()
        if idx < 0 or idx >= self.count():
            return 0.0, 0.0
        rect = self.tabRect(idx)
        pad = 12.0
        return float(rect.left() + pad), max(16.0, float(rect.width() - pad * 2.0))

    def _snap_indicator(self):
        tx, tw = self._target_indicator()
        if tw > 0:
            self._ind_x, self._ind_w = tx, tw
            self._ind_initialized = True

    def _on_tab_changed(self, _index: int):
        if self._theme_key == "high_contrast" or not self.isVisible():
            self._snap_indicator()
            self.update()
            return
        if not self._ind_initialized:
            self._snap_indicator()
            self.update()
            return
        if not self._anim_timer.isActive():
            self._anim_timer.start()

    def _step_indicator(self):
        tx, tw = self._target_indicator()
        dx = tx - self._ind_x
        dw = tw - self._ind_w
        if abs(dx) < 0.6 and abs(dw) < 0.6:
            self._ind_x, self._ind_w = tx, tw
            self._anim_timer.stop()
        else:
            self._ind_x += dx * 0.28
            self._ind_w += dw * 0.28
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._snap_indicator()

    def showEvent(self, event):
        super().showEvent(event)
        self._snap_indicator()

    def hideEvent(self, event):
        super().hideEvent(event)
        if self._anim_timer.isActive():
            self._anim_timer.stop()

    def mouseMoveEvent(self, event):
        idx = self.tabAt(event.position().toPoint())
        if idx != self._hover_index:
            self._hover_index = idx
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self._hover_index != -1:
            self._hover_index = -1
            self.update()
        super().leaveEvent(event)

    def tabSizeHint(self, index: int) -> QSize:
        font = QFont(self.font())
        font.setWeight(QFont.DemiBold)
        fm = QFontMetrics(font)
        text = self.tabText(index)
        return QSize(fm.horizontalAdvance(text) + 34, 42)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        high = self._theme_key == "high_contrast"
        dark = self._theme_key == "dark"

        if not self._ind_initialized and self.count() > 0:
            self._snap_indicator()

        # Draw each tab pill & label cleanly (no Qt '&' mnemonic underscore!)
        for idx in range(self.count()):
            rect = QRectF(self.tabRect(idx))
            selected = idx == self.currentIndex()
            hovered = idx == self._hover_index
            pill_rect = rect.adjusted(3.0, 5.0, -3.0, -6.0)

            if selected:
                if high:
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(QColor(255, 212, 0, 42))
                    painter.drawRoundedRect(pill_rect, 8.0, 8.0)
                else:
                    sel_bg = QColor(173, 154, 255, 38) if dark else QColor(114, 84, 220, 24)
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(sel_bg)
                    painter.drawRoundedRect(pill_rect, 9.0, 9.0)
            elif hovered:
                painter.setPen(Qt.NoPen)
                painter.setBrush(self._hover_bg)
                painter.drawRoundedRect(pill_rect, 9.0, 9.0)

            if self.hasFocus() and selected:
                painter.setPen(QPen(self._focus_color, 1.8))
                painter.setBrush(Qt.NoBrush)
                painter.drawRoundedRect(pill_rect, 9.0, 9.0)

            font = QFont(self.font())
            font.setWeight(QFont.Bold if selected else QFont.Medium)
            painter.setFont(font)
            if selected:
                painter.setPen(self._accent)
            else:
                col = QColor(self._text_color)
                if not high and not hovered:
                    col.setAlpha(int(col.alpha() * 0.78))
                painter.setPen(col)
            # Qt.TextSingleLine prevents '&' from rendering as an underline mnemonic.
            painter.drawText(rect.adjusted(0, 0, 0, -2), Qt.AlignCenter | Qt.TextSingleLine, self.tabText(idx))

        # Sliding glowing celestial indicator bar at bottom of active tab
        if self._ind_w > 0 and self.count() > 0:
            bar_y = float(self.height()) - 3.5
            bar_rect = QRectF(self._ind_x, bar_y, self._ind_w, 3.0)
            if high:
                painter.setPen(Qt.NoPen)
                painter.setBrush(self._accent)
                painter.drawRoundedRect(bar_rect, 1.5, 1.5)
            else:
                # Subtle soft bloom underneath the indicator
                glow_rect = bar_rect.adjusted(-4.0, -3.0, 4.0, 2.0)
                glow = QLinearGradient(glow_rect.left(), 0, glow_rect.right(), 0)
                glow.setColorAt(0.0, QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 0))
                glow.setColorAt(0.5, QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 85))
                glow.setColorAt(1.0, QColor(self._accent.red(), self._accent.green(), self._accent.blue(), 0))
                painter.setPen(Qt.NoPen)
                painter.setBrush(glow)
                painter.drawRoundedRect(glow_rect, 3.0, 3.0)

                grad = QLinearGradient(bar_rect.topLeft(), bar_rect.topRight())
                grad.setColorAt(0.0, self._accent)
                grad.setColorAt(0.5, self._gold)
                grad.setColorAt(1.0, self._accent)
                painter.setBrush(grad)
                painter.drawRoundedRect(bar_rect, 1.5, 1.5)
        painter.end()


class _PageTransitionOverlay(QWidget):
    """Transient pixmap overlay for silky crossfade + micro-slide tab transitions."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._pixmap = QPixmap()
        self._progress = 1.0
        self._direction = 1
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._step)
        self.hide()

    def start(self, snapshot: QPixmap, direction: int):
        self._pixmap = snapshot
        self._progress = 0.0
        self._direction = 1 if direction >= 0 else -1
        self.setGeometry(self.parentWidget().rect())
        self.raise_()
        self.show()
        if not self._timer.isActive():
            self._timer.start()
        self.update()

    def _step(self):
        self._progress += 0.10
        if self._progress >= 1.0:
            self._progress = 1.0
            self._timer.stop()
            self._pixmap = QPixmap()
            self.hide()
            return
        self.update()

    def paintEvent(self, event):
        if self._pixmap.isNull():
            return
        painter = QPainter(self)
        eased = 1.0 - (1.0 - self._progress) ** 3
        painter.setOpacity(max(0.0, 1.0 - eased))
        dx = -self._direction * eased * 18.0
        painter.drawPixmap(QPointF(dx, 0.0), self._pixmap)
        painter.end()


class AnimatedStackedWidget(QStackedWidget):
    """QStackedWidget with non-intrusive crossfade-slide transitions."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._animations_enabled = True
        self._overlay = _PageTransitionOverlay(self)

    def set_animations_enabled(self, enabled: bool):
        self._animations_enabled = bool(enabled)
        if not self._animations_enabled:
            self._overlay.hide()

    def setCurrentIndex(self, index: int):
        prev = self.currentIndex()
        if (
            self._animations_enabled
            and self.isVisible()
            and prev >= 0
            and index != prev
            and self.width() > 20
            and self.height() > 20
        ):
            prev_widget = self.widget(prev)
            if prev_widget is not None and prev_widget.isVisible():
                snapshot = prev_widget.grab()
                super().setCurrentIndex(index)
                self._overlay.start(snapshot, 1 if index > prev else -1)
                return
        super().setCurrentIndex(index)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._overlay.isVisible():
            self._overlay.setGeometry(self.rect())


class _ThemeSwatchButton(QPushButton):
    """Visual miniature palace swatch card for picking Light / Dark / High Contrast."""

    def __init__(self, mode_key: str, parent=None):
        super().__init__(parent)
        self.mode_key = mode_key
        self._title = mode_key
        self._subtitle = ""
        self._host_theme_key = "light"
        self._hovered = False
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(88)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_copy(self, title: str, subtitle: str):
        self._title = title
        self._subtitle = subtitle
        self.setAccessibleName(f"{title} — {subtitle}")
        self.setToolTip(subtitle)
        self.update()

    def set_host_theme(self, host_theme_key: str):
        self._host_theme_key = host_theme_key
        self.update()

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(2.0, 2.0, -2.0, -2.0)
        selected = self.isChecked()
        host_dark = self._host_theme_key == "dark"
        host_high = self._host_theme_key == "high_contrast"

        # Card surface
        if host_high:
            bg = QColor("#202020") if selected else QColor("#000000")
            border = QColor("#FFD400") if selected else QColor("#FFFFFF")
            title_col = QColor("#FFD400") if selected else QColor("#FFFFFF")
            sub_col = QColor("#E5E5E5")
        elif host_dark:
            bg = QColor(42, 40, 82, 220) if selected else QColor(28, 28, 56, 185)
            border = QColor("#F2CA6B") if selected else (QColor("#AD9AFF") if self._hovered else QColor(156, 144, 214, 92))
            title_col = QColor("#FFFFFF")
            sub_col = QColor("#C8C3DC")
        else:
            bg = QColor(246, 242, 255, 245) if selected else QColor(255, 255, 255, 214)
            border = QColor("#7052D6") if selected else (QColor("#D8AF56") if self._hovered else QColor(148, 132, 212, 92))
            title_col = QColor("#252044")
            sub_col = QColor("#645C7E")

        painter.setPen(QPen(border, 2.0 if selected else 1.2))
        painter.setBrush(bg)
        painter.drawRoundedRect(rect, 12.0, 12.0)

        # Mini celestial theme preview banner at top of card
        preview = QRectF(rect.left() + 8.0, rect.top() + 8.0, rect.width() - 16.0, 32.0)
        preview_clip = QPainterPath()
        preview_clip.addRoundedRect(preview, 7.0, 7.0)
        painter.save()
        painter.setClipPath(preview_clip)
        if self.mode_key == "light":
            grad = QLinearGradient(preview.topLeft(), preview.bottomRight())
            grad.setColorAt(0.0, QColor("#E5ECFF"))
            grad.setColorAt(0.55, QColor("#F6EEFF"))
            grad.setColorAt(1.0, QColor("#FFF4D8"))
            painter.fillRect(preview, grad)
            dot_colors = (QColor("#7052D6"), QColor("#D8AF56"), QColor("#7EA8F8"))
        elif self.mode_key == "dark":
            grad = QLinearGradient(preview.topLeft(), preview.bottomRight())
            grad.setColorAt(0.0, QColor("#151634"))
            grad.setColorAt(0.55, QColor("#29255A"))
            grad.setColorAt(1.0, QColor("#3D2F72"))
            painter.fillRect(preview, grad)
            dot_colors = (QColor("#AD9AFF"), QColor("#F2CA6B"), QColor("#7BD8F8"))
            _draw_four_point_star(painter, preview.right() - 12, preview.top() + 10, 4.0, QColor("#FFE496"))
            _draw_crescent_moon(painter, preview.right() - 24, preview.top() + 14, 4.2, QColor("#FFF0C0"))
        else:
            painter.fillRect(preview, QColor("#121212"))
            dot_colors = (QColor("#FFD400"), QColor("#FFFFFF"), QColor("#202020"))
        for i, col in enumerate(dot_colors):
            painter.setPen(QPen(QColor(255, 255, 255, 160), 0.9))
            painter.setBrush(col)
            painter.drawEllipse(QPointF(preview.left() + 13.0 + i * 15.0, preview.center().y()), 5.0, 5.0)
        painter.restore()

        # Check badge when active
        if selected:
            badge_r = QRectF(rect.right() - 22.0, rect.top() + 11.0, 14.0, 14.0)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor("#FFD400") if host_high else (QColor("#F2CA6B") if host_dark else QColor("#7052D6")))
            painter.drawEllipse(badge_r)
            painter.setPen(QPen(QColor("#121212") if (host_high or host_dark) else QColor("#FFFFFF"), 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            painter.drawLine(QPointF(badge_r.left() + 3.5, badge_r.center().y()), QPointF(badge_r.center().x() - 0.5, badge_r.bottom() - 3.8))
            painter.drawLine(QPointF(badge_r.center().x() - 0.5, badge_r.bottom() - 3.8), QPointF(badge_r.right() - 3.2, badge_r.top() + 4.0))

        # Title & subtitle (elided cleanly so compact sizes never clip)
        text_w = max(20, int(rect.width() - 18.0))
        title_font = QFont(self.font())
        title_font.setPointSize(9)
        title_font.setWeight(QFont.Bold)
        painter.setFont(title_font)
        painter.setPen(title_col)
        elided_title = QFontMetrics(title_font).elidedText(self._title, Qt.ElideRight, text_w)
        painter.drawText(QRectF(rect.left() + 9.0, preview.bottom() + 5.0, text_w, 18.0), Qt.AlignLeft | Qt.AlignVCenter, elided_title)

        sub_font = QFont(self.font())
        sub_font.setPointSize(8)
        painter.setFont(sub_font)
        painter.setPen(sub_col)
        elided_sub = QFontMetrics(sub_font).elidedText(self._subtitle, Qt.ElideRight, text_w)
        painter.drawText(QRectF(rect.left() + 9.0, preview.bottom() + 23.0, text_w, 16.0), Qt.AlignLeft | Qt.AlignVCenter, elided_sub)
        painter.end()


class ThemePreviewSelector(QFrame):
    """Interactive celestial theme gallery synced with cmb_theme_mode_chip."""

    mode_chosen = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("celestialThemeGallery")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(8)

        self.heading = QLabel()
        self.heading.setObjectName("celestialThemeGalleryHeading")
        layout.addWidget(self.heading)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        self.swatches: dict[str, _ThemeSwatchButton] = {}
        for key in ("light", "dark", "high_contrast"):
            btn = _ThemeSwatchButton(key, self)
            btn.clicked.connect(lambda _checked=False, k=key: self.mode_chosen.emit(k))
            self.swatches[key] = btn
            row.addWidget(btn, 1)
        layout.addLayout(row)

    def set_language(self, language: str):
        if language == "ja":
            self.heading.setText("✦ テーマプレビュー")
            copy = {
                "light": ("白昼の天宮", "真珠ガラスと柔らかな光"),
                "dark": ("星夜の天宮", "深い夜空と紫金の星輝"),
                "high_contrast": ("ハイコントラスト", "くっきり見やすい単色"),
            }
        elif language == "en":
            self.heading.setText("✦ Theme Atmosphere")
            copy = {
                "light": ("Daylight Palace", "Pearl glass & wisteria"),
                "dark": ("Starlight Palace", "Midnight & gold glow"),
                "high_contrast": ("High Contrast", "Crisp plain contrast"),
            }
        else:
            self.heading.setText("✦ 天宮氛圍預覽")
            copy = {
                "light": ("白晝天宮", "珍珠玻璃與柔紫晨光"),
                "dark": ("星夜天宮", "深邃夜空與紫金星輝"),
                "high_contrast": ("高對比模式", "清晰純色無干擾"),
            }
        for key, (title, sub) in copy.items():
            self.swatches[key].set_copy(title, sub)

    def sync_theme(self, active_mode: str, text_color: str):
        for key, btn in self.swatches.items():
            btn.blockSignals(True)
            btn.setChecked(key == active_mode)
            btn.set_host_theme(active_mode)
            btn.blockSignals(False)
        self.heading.setStyleSheet(
            f"color: {text_color}; font-size: 12px; font-weight: 700; background: transparent; border: none;"
        )


def _page(*widgets):
    content = QWidget()
    content.setObjectName("celestialPageContent")
    layout = QVBoxLayout(content)
    layout.setContentsMargins(16, 14, 16, 24)
    layout.setSpacing(14)
    for widget in widgets:
        layout.addWidget(widget)
    layout.addStretch()
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QScrollArea.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setWidget(content)
    return scroll


def compose_settings(
    window,
    top,
    theme_chip,
    language_chip,
    knowledge_chip,
    knowledge_options,
    body,
    footer_layout,
):
    """Move controls into the Celestial Observatory four-tab workspace."""
    window.setMinimumSize(760, 520)
    window.resize(1120, 760)
    window.lbl_page_subtitle.setWordWrap(True)
    window.lbl_page_subtitle.hide()
    window.lbl_brand_icon.hide()

    # Add a subtle celestial crescent crest beside the CloudHime title
    top_row = top.itemAt(0).layout() if top.count() > 0 else None
    if top_row is not None:
        window.celestial_crest = CelestialCrest()
        insert_pos = max(0, top_row.indexOf(window.lbl_brand_icon))
        top_row.insertWidget(insert_pos, window.celestial_crest)

    footer_layout.insertWidget(0, window.btn_export_history)
    window.btn_reset_defaults.setMinimumWidth(0)
    window.btn_reset_defaults.setMaximumWidth(220)
    for button in (window.btn_save, window.btn_cancel, window.btn_reset_defaults, window.btn_export_history):
        button.setMinimumHeight(38)

    # Detach old top-level rows before installing the research page.
    top.removeItem(knowledge_options)
    research_options = QWidget()
    research_options.setLayout(knowledge_options)
    research_options.layout().setContentsMargins(0, 0, 0, 0)
    knowledge_options.setDirection(QBoxLayout.TopToBottom)
    if knowledge_options.itemAt(0).spacerItem() is not None:
        knowledge_options.takeAt(0)
    knowledge_options.setSpacing(10)
    knowledge_chip.layout().setDirection(QBoxLayout.TopToBottom)
    knowledge_chip.layout().setSpacing(8)
    window.research_title_label = QLabel()
    window.research_title_label.setBuddy(window.input_knowledge_title)
    knowledge_chip.layout().insertWidget(0, window.research_title_label)
    window.research_model_label = QLabel()
    window.research_model_label.setBuddy(window.cmb_knowledge_model)
    knowledge_options.insertWidget(0, window.research_model_label)
    window.research_source_label = QLabel()
    window.research_source_label.setBuddy(window.input_knowledge_sources)
    knowledge_options.insertWidget(2, window.research_source_label)
    window.lbl_knowledge_work.hide()
    window.input_knowledge_title.setMaximumWidth(16777215)
    window.input_knowledge_title.setMinimumHeight(36)
    window.input_knowledge_sources.setMinimumHeight(36)
    window.cmb_knowledge_model.setMinimumHeight(36)
    window.btn_knowledge_action.setMinimumHeight(38)
    window.lbl_knowledge_status.setMaximumWidth(16777215)
    window.lbl_knowledge_status.setWordWrap(True)

    window.research_hint = QLabel()
    window.research_hint.setWordWrap(True)
    window.research_hint.hide()
    window.research_heading = QLabel()
    window.research_heading.hide()
    window.appearance_heading = QLabel()
    window.appearance_heading.hide()
    window.appearance_hint = QLabel()
    window.appearance_hint.setWordWrap(True)
    window.appearance_hint.hide()

    # Dedicated frosted cards for Work Research & Appearance tabs
    window.research_card = QFrame()
    window.research_card.setObjectName("celestialResearchCard")
    research_card_layout = QVBoxLayout(window.research_card)
    research_card_layout.setContentsMargins(20, 18, 20, 20)
    research_card_layout.setSpacing(14)
    window.research_card_banner = QLabel()
    window.research_card_banner.setWordWrap(True)
    research_card_layout.addWidget(window.research_card_banner)
    research_card_layout.addWidget(knowledge_chip)
    research_card_layout.addWidget(research_options)

    window.appearance_card = QFrame()
    window.appearance_card.setObjectName("celestialAppearanceCard")
    appearance_card_layout = QVBoxLayout(window.appearance_card)
    appearance_card_layout.setContentsMargins(20, 18, 20, 20)
    appearance_card_layout.setSpacing(14)
    window.cmb_theme_mode_chip.setMinimumHeight(36)
    window.cmb_ui_language_chip.setMinimumHeight(36)
    appearance_card_layout.addWidget(theme_chip)
    appearance_card_layout.addWidget(language_chip)
    window.theme_preview_selector = ThemePreviewSelector(window.appearance_card)
    window.theme_preview_selector.mode_chosen.connect(
        lambda mode_key: _select_theme_from_swatch(window, mode_key)
    )
    appearance_card_layout.addWidget(window.theme_preview_selector)

    window.screenshot_prompt_toggle = QToolButton()
    window.screenshot_prompt_toggle.setCheckable(True)
    window.screenshot_prompt_toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
    window.screenshot_prompt_toggle.setArrowType(Qt.RightArrow)
    window.screenshot_prompt_body = QWidget()
    prompt_layout = QVBoxLayout(window.screenshot_prompt_body)
    prompt_layout.setContentsMargins(0, 6, 0, 0)
    prompt_layout.addWidget(window.input_screenshot_gemma_prompt)
    window.screenshot_prompt_body.hide()
    window.screenshot_prompt_toggle.toggled.connect(window.toggle_screenshot_prompt)
    window.card_region_render.layout().addWidget(window.screenshot_prompt_toggle)
    window.card_region_render.layout().addWidget(window.screenshot_prompt_body)

    window.settings_tabs = CelestialTabBar()
    window.settings_tabs.setExpanding(False)
    window.settings_tabs.setDrawBase(False)
    window.settings_tabs.setObjectName("celestialTabs")
    for _ in range(4):
        window.settings_tabs.addTab("")
    top.addWidget(window.settings_tabs)

    window.settings_pages = AnimatedStackedWidget()
    window.settings_pages.setObjectName("celestialPages")
    window.settings_pages.addWidget(window.translation_panel)
    window.settings_pages.addWidget(_page(window.card_ocr, window.card_region_render, window.card_relief))
    window.settings_pages.addWidget(_page(window.research_heading, window.research_hint, window.research_card))
    window.settings_pages.addWidget(_page(window.appearance_heading, window.appearance_card, window.appearance_hint))
    window.settings_pages.widget(2).widget().setObjectName("celestialResearchContent")
    window.settings_pages.widget(3).widget().setObjectName("celestialAppearanceContent")
    window.settings_tabs.currentChanged.connect(window.settings_pages.setCurrentIndex)
    window.settings_tabs.currentChanged.connect(
        lambda index: window.btn_save.setVisible(index == 2)
    )
    window.btn_save.setVisible(window.settings_tabs.currentIndex() == 2)

    window.lbl_ocr_hint.hide()
    window.lbl_auto_scan_hint.hide()
    window.lbl_relief_hint.hide()
    window.lbl_relief_summary.hide()
    window.translation_panel.lbl_translate_hint.hide()
    window.translation_panel.lbl_translate.hide()
    window.ocr_backend_panel.lbl_title.hide()

    # An empty legacy row has no useful minimum height.
    for index in range(top.count() - 1, -1, -1):
        item = top.itemAt(index)
        if item.layout() is not None and item.layout().count() <= 1:
            top.removeItem(item)

    body.hide()
    host = window.body_host.layout()
    host.removeWidget(body)
    while host.count():
        host.takeAt(0)
    window.princess_portrait = PrincessPortrait()
    host.addWidget(window.settings_pages, 3)
    host.addWidget(window.princess_portrait, 2)
    host.setSpacing(18)
    window.shell_panel.layout().setContentsMargins(18, 4, 18, 16)
    top.setContentsMargins(22, 14, 22, 0)
    top.setSpacing(8)
    window.backdrop_panel.layout().setStretch(1, 1)
    window.frame.layout().setStretch(0, 1)


def _select_theme_from_swatch(window, mode_key: str):
    combo = getattr(window, "cmb_theme_mode_chip", None)
    if combo is None:
        return
    idx = combo.findData(mode_key)
    if idx >= 0 and combo.currentIndex() != idx:
        combo.setCurrentIndex(idx)


def localize_settings(window, language):
    if not hasattr(window, "settings_tabs"):
        return
    if language == "ja":
        save_hint = "設定は自動保存されます。作品名は「保存」で有効になりますよ (◍•ᴗ•◍)"
        save_label = "作品設定を保存"
        labels = ("翻訳", "キャプチャと表示", "作品リサーチ", "外観")
        work_title, research_model = "作品名", "調査モデル"
        sources = "公開ソース URL（任意）"
        screenshot_prompt = "スクリーンショット翻訳プロンプト"
        research_hint = "作品名を入力すると登場人物や用語を調査し、物語の文脈に沿った翻訳を支援します。公開ソース URL は任意です (・ω・)"
        appearance_hint = "読書のペースに合わせてライトとダークを切り替えられます。ハイコントラストでは見やすい画面を表示します (´▽｀)"
        theme_label, language_label = "テーマ", "表示言語"
        portrait_badge = "✦ CloudHime · 天宮書斎 ✦"
    elif language == "en":
        save_hint = "Options save automatically. Click Save to apply the work title. (◍•ᴗ•◍)"
        save_label = "Save work settings"
        labels = ("Translation", "Capture & display", "Work research", "Appearance")
        work_title, research_model = "Work title", "Research model"
        sources = "Public source URLs (optional)"
        screenshot_prompt = "Screenshot translation prompt"
        research_hint = "Research characters and terminology to keep translations in context. Public source URLs are optional. (・ω・)"
        appearance_hint = "Choose daylight or starlight for your reading. High contrast provides a clean, plain surface. (´▽｀)"
        theme_label, language_label = "Theme", "Language"
        portrait_badge = "✦ CloudHime · Celestial Study ✦"
    else:
        save_hint = "選項即時套用並自動儲存；作品名稱點擊「儲存」後生效喔～ (◍•ᴗ•◍)"
        save_label = "儲存作品設定"
        labels = ("翻譯引擎", "擷取與顯示", "作品研究", "外觀")
        work_title, research_model = "作品名稱", "研究模型"
        sources = "公開來源網址（選填）"
        screenshot_prompt = "截圖翻譯提示詞"
        research_hint = "輸入作品名稱即可整理角色與專有名詞，協助翻譯保留故事脈絡喔～公開來源網址為選填 (・ω・)"
        appearance_hint = "白晝與星夜，隨主人的閱讀步調自由切換；高對比模式提供乾淨純色介面喔～ (´▽｀)"
        theme_label, language_label = "主題", "語言"
        portrait_badge = "✦ CloudHime · 天宮書房 ✦"

    for index, text in enumerate(labels):
        window.settings_tabs.setTabText(index, text)
    window.lbl_page_subtitle.setText(save_hint)
    window.btn_cancel.setToolTip(save_hint)
    window.btn_save.setText(save_label)
    window.research_heading.setText(labels[2])
    window.research_title_label.setText(work_title)
    window.research_model_label.setText(research_model)
    window.research_source_label.setText(sources)
    window.screenshot_prompt_toggle.setText(screenshot_prompt)
    window.research_hint.setText(research_hint)
    if hasattr(window, "research_card_banner"):
        window.research_card_banner.setText(research_hint)
    if hasattr(window, "princess_portrait"):
        window.princess_portrait.set_badge_text(portrait_badge)
    if hasattr(window, "theme_preview_selector"):
        window.theme_preview_selector.set_language(language)
    window.settings_tabs.setTabToolTip(2, research_hint)
    window.appearance_heading.setText(labels[3])
    window.appearance_hint.setText(appearance_hint)
    window.cmb_theme_mode_chip.setToolTip(appearance_hint)
    window.lbl_theme_mode.setText(theme_label)
    window.lbl_ui_language.setText(language_label)
    window.lbl_theme_mode.setFixedWidth(80)
    window.lbl_ui_language.setFixedWidth(80)
    language_hint = window.controller._tr("controller.language.tooltip")
    window.cmb_ui_language_chip.setToolTip(language_hint)
    window.cmb_ui_language_chip.setAccessibleDescription(language_hint)
    window.settings_tabs.setTabToolTip(0, window.translation_panel.lbl_translate_hint.text())
    window.spin_random_scan_center.setToolTip(window.lbl_ocr_hint.text())
    window.slider_random_scan_jitter.setToolTip(window.lbl_auto_scan_hint.text())
    relief_hint = window.lbl_relief_hint.text()
    window.slider_relief_offset_x.setToolTip(relief_hint)
    window.slider_relief_offset_y.setToolTip(relief_hint)
    window.spin_relief_offset_x.setToolTip(relief_hint)
    window.spin_relief_offset_y.setToolTip(relief_hint)
    window.spin_relief_opacity.setToolTip(window.lbl_relief_opacity.text())
    window.spin_relief_font.setToolTip(relief_hint)
    window.slider_relief_opacity.setToolTip(relief_hint)


def style_settings(window, theme, image_path):
    if not hasattr(window, "settings_tabs"):
        return
    dark = theme.key != "light"
    high = theme.key == "high_contrast"
    surface = "#121212" if high else ("#23263D" if dark else "#F8F7FD")
    accent = theme.accent if high else ("#AD9AFF" if dark else "#7052D6")
    secondary_text = theme.text if high else ("#C5C2D7" if dark else "#615B72")
    card_border = (
        theme.border if high
        else ("rgba(173, 154, 255, 108)" if dark else "rgba(136, 114, 224, 92)")
    )
    card_bg = (
        "#202020" if high
        else ("rgba(24, 24, 48, 174)" if dark else "rgba(255, 255, 255, 188)")
    )

    window.princess_portrait.set_art(image_path)
    window.princess_portrait.set_theme_key(theme.key)
    if hasattr(window, "backdrop_panel") and hasattr(window.backdrop_panel, "set_theme_key"):
        window.backdrop_panel.set_theme_key(theme.key)
    if hasattr(window, "celestial_crest"):
        window.celestial_crest.set_theme_key(theme.key)
    if hasattr(window.settings_pages, "set_animations_enabled"):
        window.settings_pages.set_animations_enabled(not high)

    window._celestial_theme = theme
    window._celestial_image_path = image_path
    window.btn_close.setText("")
    window.btn_close.setIcon(chrome_icon("close", theme.text))
    window.btn_close.setAccessibleName(window.btn_close.toolTip())
    window.lbl_page_subtitle.setStyleSheet(
        f"color: {secondary_text}; font-size:12px; background:transparent; border:none;"
    )

    hover_bg = (
        theme.accent_soft if high
        else ("rgba(173, 154, 255, 28)" if dark else "rgba(114, 84, 220, 18)")
    )
    if hasattr(window.settings_tabs, "set_celestial_palette"):
        window.settings_tabs.set_celestial_palette(
            theme.key,
            accent=accent,
            text=theme.text,
            hover_bg=hover_bg,
            focus=theme.focus,
        )
    window.settings_tabs.setStyleSheet(
        f"QTabBar::tab {{ color:{theme.text}; padding:11px 16px; border-bottom:2px solid transparent; }}"
        f"QTabBar::tab:selected {{color:{accent}; border-bottom:2px solid {accent}; font-weight:600;}}"
        f"QTabBar::tab:hover {{background:{hover_bg};}}"
        f"QTabBar::tab:focus {{border:1px solid {accent};}}"
    )

    page_surface = surface if high else ("rgba(24, 24, 48, 174)" if dark else "rgba(255, 255, 255, 188)")
    window.princess_portrait.setStyleSheet("background:transparent; border:none;")
    window.settings_pages.setStyleSheet(
        "QStackedWidget#celestialPages, QWidget#celestialPageContent {background:transparent; border:none;} "
        f"QWidget#celestialResearchContent, QWidget#celestialAppearanceContent {{background:{page_surface}; border:none; border-radius:16px; color:{theme.text};}} "
        "QScrollArea {border:none; background:transparent;}"
    )

    if hasattr(window, "research_card"):
        window.research_card.setStyleSheet(
            f"QFrame#celestialResearchCard {{ background-color: {card_bg}; border: 1px solid {card_border}; border-radius: 14px; }}"
        )
    if hasattr(window, "research_card_banner"):
        banner_bg = (
            "#000000" if high
            else ("rgba(173, 154, 255, 24)" if dark else "rgba(114, 84, 220, 16)")
        )
        window.research_card_banner.setStyleSheet(
            f"color: {secondary_text}; background-color: {banner_bg}; border: 1px solid {card_border}; "
            "border-radius: 10px; padding: 10px 12px; font-size: 12px;"
        )
    if hasattr(window, "appearance_card"):
        window.appearance_card.setStyleSheet(
            f"QFrame#celestialAppearanceCard {{ background-color: {card_bg}; border: 1px solid {card_border}; border-radius: 14px; }}"
        )
    if hasattr(window, "theme_preview_selector"):
        window.theme_preview_selector.sync_theme(theme.key, theme.text)

    handle_col = theme.border if high else ("rgba(173, 154, 255, 120)" if dark else "rgba(126, 102, 218, 110)")
    handle_hover = accent
    scroll_style = (
        "QScrollArea {border:none; background:transparent;}"
        "QScrollBar:vertical {background:transparent; width:7px; margin:4px 0;}"
        f"QScrollBar::handle:vertical {{background:{handle_col}; min-height:32px; border-radius:3px;}}"
        f"QScrollBar::handle:vertical:hover {{background:{handle_hover};}}"
        "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {height:0;}"
        "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {background:transparent;}"
    )
    for index in range(1, window.settings_pages.count()):
        window.settings_pages.widget(index).setStyleSheet(scroll_style)
    for label in window.settings_pages.findChildren(QLabel):
        if theme.subtext in label.styleSheet():
            label.setStyleSheet(label.styleSheet().replace(theme.subtext, secondary_text))
    window.research_hint.setStyleSheet(f"color:{secondary_text}; background:transparent;")
    for label in (window.research_title_label, window.research_model_label, window.research_source_label):
        label.setStyleSheet(f"color:{theme.text}; font-size:12px; font-weight:700; background:transparent;")
    window.appearance_hint.setStyleSheet(f"color:{secondary_text}; background:transparent;")
    window.screenshot_prompt_toggle.setStyleSheet(
        f"QToolButton {{color:{theme.text}; background:{hover_bg}; padding:8px 12px; "
        f"border:1px solid {card_border}; border-radius:9px; font-weight:600;}} "
        f"QToolButton:hover {{border-color:{accent};}} "
        f"QToolButton:focus {{border:2px solid {theme.focus};}}"
    )
    for label in (
        window.lbl_translate,
        window.lbl_ocr,
        window.lbl_region_render,
        window.lbl_relief,
        window.research_heading,
        window.appearance_heading,
    ):
        label.setStyleSheet(
            f"color:{accent if not high else theme.text}; font-size:16px; font-weight:800; background:transparent; border:none;"
        )
    window.btn_save.setStyleSheet(theme.jelly_button_qss("primary"))
    chevron_col = theme.text if high else ("#D4C6FF" if dark else "#5E46B8")
    style_combo_chevrons(window, chevron_col)
    if not high:
        chk_bg = "rgba(36, 36, 68, 214)" if dark else "rgba(255, 255, 255, 236)"
        chk_border = "rgba(164, 146, 230, 130)" if dark else "rgba(136, 114, 214, 128)"
        chk_checked_bg = "#AD9AFF" if dark else "#7052D6"
        check_icon_url = _cached_vector_icon_path("check_mark", "#FFFFFF")
        chk_style = (
            f"QCheckBox {{ color: {theme.text}; spacing: 8px; font-weight: 600; background: transparent; }} "
            f"QCheckBox::indicator {{ width: 17px; height: 17px; border-radius: 5px; border: 1.5px solid {chk_border}; background: {chk_bg}; }} "
            f"QCheckBox::indicator:hover {{ border-color: {accent}; }} "
            f"QCheckBox::indicator:checked {{ background: {chk_checked_bg}; border-color: {chk_checked_bg}; image: url('{check_icon_url}'); }}"
        )
        for chk_name in ("chk_manga_mode", "chk_region_pass_through"):
            chk = getattr(window, chk_name, None)
            if chk is not None:
                chk.setStyleSheet(chk_style)
    adapt_settings(window)


def adapt_settings(window):
    """Give the work area the full width on small Windows desktops."""
    theme = getattr(window, "_celestial_theme", None)
    if theme is None:
        return
    high = theme.key == "high_contrast"
    window.princess_portrait.setVisible(not high)
    surface = "#121212" if high else ("#23263D" if theme.key == "dark" else "#F8F7FD")
    if high:
        backdrop = f"background-color:{surface};"
        image_rule = ""
    else:
        image_path = getattr(window, "_celestial_image_path", "")
        backdrop = f"background-color:{theme.get('settings_fallback_bg', surface)};"
        image_rule = (
            f"background-image: url('{image_path}'); background-position: center; "
            "background-repeat: no-repeat;"
        ) if image_path else ""
    window.backdrop_panel.setStyleSheet(
        f"QFrame#settingsBackdropPanel {{ {backdrop} {image_rule} "
        f"border: 1px solid {theme.border}; border-radius: 18px; }}"
    )
