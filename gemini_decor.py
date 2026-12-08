"""Gemini ornaments in device-independent Qt painter coordinates."""
import ctypes
import random
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QPointF, QRect, QSize, Qt, QVariantAnimation
from PySide6.QtGui import QBrush, QColor, QImage, QImageReader, QLinearGradient, QPainter, QPainterPath, QPen, QRegion
from PySide6.QtWidgets import QAbstractButton, QToolTip, QWidget

IRIS = "#7779E8"
LILAC = "#B7A1F5"
ROSE = "#C66BC4"
AMBER = "#F2C477"
STARLIGHT = "#EDF0FF"
CYAN = "#80D9E8"


@lru_cache(maxsize=2)
def portrait_image(name):
    return QImage(str(Path(__file__).resolve().parent / "assets" / f"gemini-{name}.png"))


def read_custom_avatar(path):
    if not path:
        return QImage()
    reader = QImageReader(path)
    reader.setDecideFormatFromContent(True)
    if bytes(reader.format()) not in (b"png", b"jpeg", b"webp"):
        return QImage()
    size = reader.size()
    if size.isEmpty() or size.width() > 4096 or size.height() > 4096:
        return QImage()
    reader.setAutoTransform(True)
    if max(size.width(), size.height()) > 192:
        reader.setScaledSize(size.scaled(QSize(192, 192), Qt.KeepAspectRatio))
    return reader.read()


def draw_portrait(painter, rect, image):
    painter.setRenderHint(QPainter.SmoothPixmapTransform)
    target = QRect(rect.topLeft(), image.size().scaled(rect.size(), Qt.KeepAspectRatio))
    target.moveCenter(rect.center())
    painter.drawImage(target, image)


def motion_enabled():
    # SPI_GETCLIENTAREAANIMATION, read at each event to follow live changes.
    enabled = ctypes.c_int()
    try:
        return bool(ctypes.windll.user32.SystemParametersInfoW(
            0x1042, 0, ctypes.byref(enabled), 0) and enabled.value)
    except (AttributeError, OSError):
        return False


def star(p, x, y, radius, color):
    path = QPainterPath()
    path.moveTo(x, y - radius)
    for dx, dy in ((.24, -.24), (1, 0), (.24, .24), (0, 1),
                   (-.24, .24), (-1, 0), (-.24, -.24)):
        path.lineTo(x + radius * dx, y + radius * dy)
    path.closeSubpath()
    p.fillPath(path, color)


class GeminiBadge(QWidget):
    """Show a Gemini portrait in place of the standard header symbol."""

    def __init__(self, color_hex, portrait, parent=None):
        super().__init__(parent)
        self.color_hex = color_hex
        self._portrait_name = portrait
        self._portrait = QImage()
        self.setFixedSize(22, 22)

    def set_color(self, color_hex):
        self.color_hex = color_hex
        self.update()

    def set_decor_mode(self, mode, avatar):
        if mode == "off":
            self._portrait = QImage()
        else:
            self._portrait = portrait_image(self._portrait_name) if avatar.isNull() else avatar
        size = 22 if self._portrait.isNull() else 30
        self.setFixedSize(size, size)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        if self._portrait.isNull():
            p.setRenderHint(QPainter.Antialiasing)
            self.draw_symbol(p)
        else:
            draw_portrait(p, self.rect(), self._portrait)


class GeminiDecoration:
    def __init__(self, surface, mode):
        self.surface = surface
        self.mode = mode
        self.collapsed = False
        self.level = 1.
        self.badge = None
        self.avatar = QImage()
        self.avatar_hidden = False
        self.animation = QVariantAnimation(surface)
        self.animation.valueChanged.connect(self.frame)

    def attach_badge(self, badge):
        self.badge = badge
        self._update_badge()

    def _update_badge(self):
        if self.badge is not None:
            self.badge.set_decor_mode("off" if self.avatar_hidden else self.mode, self.avatar)

    def frame(self, value):
        self.level = value
        w, h = self.surface.width(), self.surface.height()
        region = QRegion(QRect(w - 72, 0, 44, 15))
        region |= QRegion(QRect(12, h - 15, 44, 15))
        region |= QRegion(QRect(w - 142, h - 15, 121, 15))
        self.surface.update(region)

    def set_mode(self, mode, avatar=None, *, hide_avatar=None):
        self.animation.stop()
        self.mode = mode
        if avatar is not None:
            self.avatar = avatar
        if hide_avatar is not None:
            self.avatar_hidden = hide_avatar
        self._update_badge()
        self.frame(float(not self.collapsed))

    def animate(self, target, pulse=False):
        self.animation.stop()
        if self.mode != "dynamic" or not motion_enabled() or not self.surface.isVisible():
            self.frame(target)
            return
        self.animation.setDuration(260 if pulse else 200)
        self.animation.setStartValue(self.level)
        self.animation.setKeyValueAt(.45, 1.85 if pulse else self.level + .45 * (target - self.level))
        self.animation.setEndValue(target)
        self.animation.start()

    def pulse(self):
        if self.mode == "dynamic" and not self.collapsed:
            self.animate(1., True)

    def set_collapsed(self, collapsed):
        if self.collapsed != collapsed:
            self.collapsed = collapsed
            self.animate(float(not collapsed))

    def draw(self, p, rect, theme):
        if self.mode == "off" or self.level <= 0:
            return
        light = QColor(*theme["bg_top"]).lightness() > 150
        ink = QColor(IRIS if light else LILAC)
        blue = QColor("#518CC6" if light else CYAN)
        gold = QColor("#A56A30" if light else AMBER)
        visibility = min(1., self.level)
        sparkle = max(0., self.level - 1.)
        p.save()
        p.setOpacity(visibility * .90)
        x, y = rect.left() + 17, rect.bottom() - 3
        ears = QPainterPath(QPointF(x, y))
        for dx, dy in ((3, -8), (8, -4), (13, -4), (18, -8), (21, 0)):
            ears.lineTo(x + dx, y + dy)
        p.setPen(QPen(ink, 1.1, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        p.setBrush(Qt.NoBrush)
        p.drawPath(ears)
        p.setPen(Qt.NoPen)
        for dx, color in ((7, QColor(ROSE)), (14, gold)):
            p.setBrush(color)
            p.drawEllipse(QPointF(x + dx, y - 1.5), 1.25, 1.25)
        star(p, x + 18, y - 6, 2.4, blue)
        x, y = rect.right() - 54, rect.top() + 7
        star(p, x, y, 3.6 + sparkle * 2.4, ink)
        star(p, x + 10, y - 1, 1.9, blue)

        x, y = rect.right() - 26, rect.bottom() - 6
        ribbon = QPainterPath(QPointF(x - 110, y + 2))
        ribbon.cubicTo(x - 76, y + 5, x - 55, y - 8, x - 32, y)
        ribbon.cubicTo(x - 14, y + 6, x + 3, y - 3, x - 9, y - 4)
        color = QLinearGradient(x - 110, y, x, y)
        fade = QColor(ink)
        fade.setAlpha(0)
        color.setColorAt(0., fade)
        color.setColorAt(.42, ink)
        color.setColorAt(.82, blue)
        color.setColorAt(1., gold)
        p.setOpacity(visibility * (.63 + sparkle * .25))
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QBrush(color), 1.25, Qt.SolidLine, Qt.RoundCap))
        p.drawPath(ribbon)
        p.setOpacity(visibility * .90)
        star(p, x - 64, y - 3, 2.7 + sparkle * 1.6, ink)
        star(p, x - 44, y - 1, 4.1 + sparkle * 1.7, blue)
        star(p, x - 26, y + 2, 2.4, gold)
        p.restore()


class GeminiAvatar(QAbstractButton):
    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedSize(32, 32)
        self.setAccessibleName("桌面头像预览")
        self.setToolTip("桌面头像预览")
        self._portrait = portrait_image("smile")
        self.clicks = 0
        self.clicked.connect(self.greet)

    def set_custom_portrait(self, image):
        self._portrait = portrait_image("smile") if image.isNull() else image
        self.update()

    def greet(self):
        self.clicks += 1
        if self.clicks == 5:
            self.clicks = 0
            QToolTip.showText(self.mapToGlobal(self.rect().bottomLeft()), random.choice((
                "今天的星星，归到哪一栏？", "尾巴收好了，到你整理桌面啦。", "找到一颗琥珀色的小星星。")), self)

    def paintEvent(self, event):
        p = QPainter(self)
        portrait = self._portrait
        if not portrait.isNull():
            draw_portrait(p, self.rect(), portrait)
            return

        p.setRenderHint(QPainter.Antialiasing)
        head = QPainterPath(QPointF(4, 18))
        head.lineTo(5, 5)
        head.lineTo(12, 10)
        head.quadTo(16, 8, 20, 10)
        head.lineTo(27, 5)
        head.lineTo(28, 18)
        head.cubicTo(29, 32, 3, 32, 4, 18)
        p.fillPath(head, QColor("#393965"))
        p.setPen(QPen(QColor(LILAC), 1.3))
        p.drawPath(head)
        p.setPen(Qt.NoPen)
        for x, color in ((11, ROSE), (21, AMBER)):
            p.setBrush(QColor(color))
            p.drawEllipse(QPointF(x, 18), 1.8, 2.3)
        star(p, 24, 9, 3, QColor(STARLIGHT))
