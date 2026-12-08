import ctypes.wintypes as wintypes
import json
import os
from gemini_decor import GeminiDecoration, read_custom_avatar

from PySide6.QtCore import (
    QAbstractAnimation,
    QDeadlineTimer,
    QEasingCurve,
    QMimeData,
    QPoint,
    QPropertyAnimation,
    QRect,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QCursor,
    QDrag,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
    QRegion,
)
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLayout,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from win_utils import apply_tool_window_exstyle, extract_icon_pixmap


MIME_HAKIMI_ITEM = "application/x-hakimi-item"


def screen_for_rect(rect):
    """Prefer overlap, then distance to a screen's bounds across Qt's DPI gaps."""
    center = rect.center()

    def screen_rank(screen):
        bounds = screen.geometry()
        overlap = bounds.intersected(rect)
        dx = max(bounds.left() - center.x(), center.x() - bounds.right(), 0)
        dy = max(bounds.top() - center.y(), center.y() - bounds.bottom(), 0)
        return overlap.width() * overlap.height(), -(dx * dx + dy * dy)

    return max(QApplication.screens(), key=screen_rank, default=QApplication.primaryScreen())


def clamp_to_screen(rect, bounds):
    w = min(rect.width(), bounds.width())
    h = min(rect.height(), bounds.height())
    x = max(bounds.left(), min(rect.x(), bounds.right() - w + 1))
    y = max(bounds.top(), min(rect.y(), bounds.bottom() - h + 1))
    return QRect(x, y, w, h)


class FlowLayout(QLayout):
    """Responsive PySide6 flow layout that wraps tiles neatly across rows."""

    def __init__(self, parent=None, margin=0, h_spacing=8, v_spacing=8):
        super().__init__(parent)
        self.setContentsMargins(margin, margin, margin, margin)
        self._h_space = h_spacing
        self._v_space = v_spacing
        self._items = []

    def __del__(self):
        item = self.takeAt(0)
        while item:
            item = self.takeAt(0)

    def set_spacing(self, h_spacing, v_spacing):
        self._h_space = h_spacing
        self._v_space = v_spacing
        self.invalidate()

    def addItem(self, item):
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, index):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def clear_widgets(self):
        while self._items:
            item = self._items.pop(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        left, top, right, bottom = self.getContentsMargins()
        size += QSize(left + right, top + bottom)
        return size

    def _do_layout(self, rect, test_only):
        left, top, right, bottom = self.getContentsMargins()
        effective = rect.adjusted(left, top, -right, -bottom)
        x = effective.x()
        y = effective.y()
        line_height = 0

        for item in self._items:
            wid = item.widget()
            if wid is not None and wid.isHidden():
                continue
            item_size = item.sizeHint()
            next_x = x + item_size.width() + self._h_space
            if next_x - self._h_space > effective.right() + 1 and line_height > 0:
                x = effective.x()
                y = y + line_height + self._v_space
                next_x = x + item_size.width() + self._h_space
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), item_size))
            x = next_x
            line_height = max(line_height, item_size.height())

        return y + line_height - rect.y() + bottom


def _elide_two_lines(text, font, max_width):
    """Wrap text into at most 2 lines with space-aware breaking and ellipsis (Qt 5.9 safe)."""
    fm = QFontMetrics(font)
    if fm.horizontalAdvance(text) <= max_width:
        return text

    line1 = ""
    idx = 0
    for i, ch in enumerate(text):
        if fm.horizontalAdvance(line1 + ch) > max_width:
            idx = i
            break
        line1 += ch
    else:
        return text

    if idx == 0:
        idx = 1
        line1 = text[:1]

    space_idx = line1.rfind(" ")
    if space_idx >= max(2, len(line1) // 2):
        line1 = text[:space_idx].rstrip()
        rest = text[space_idx + 1:].lstrip()
    else:
        rest = text[idx:]

    line2 = fm.elidedText(rest, Qt.ElideRight, max_width)
    return line1 + "\n" + line2


def parse_hakimi_mime(mime_data):
    """Decode MIME_HAKIMI_ITEM payload into dict {path, bar, group}."""
    if not mime_data.hasFormat(MIME_HAKIMI_ITEM):
        return None
    raw = bytes(mime_data.data(MIME_HAKIMI_ITEM)).decode("utf-8", errors="ignore")
    try:
        payload = json.loads(raw)
        if isinstance(payload, dict) and payload.get("path"):
            return payload
    except Exception:
        if raw:
            return {"path": raw, "bar": "", "group": ""}
    return None


class ItemTileWidget(QWidget):
    """Sleek icon tile for an app, folder, or file with drag-reorder & cross-bar support."""

    clicked = Signal(object)
    double_clicked = Signal(object)
    context_requested = Signal(object, QPoint)
    reordered = Signal(str, str, str)  # src_path, dst_path, group_key

    def __init__(
        self,
        item,
        theme,
        click_mode="single",
        icon_size=42,
        bar_key="app_bar",
        group_key="",
        allow_drag=True,
        parent=None,
    ):
        super().__init__(parent)
        self.item = item
        self.theme = theme
        self.click_mode = click_mode
        self.icon_size = max(28, min(72, int(icon_size)))
        self.bar_key = bar_key
        self.group_key = group_key or item.category_id
        self.allow_drag = allow_drag

        self._hovered = False
        self._pressed = False
        self._hover_prog = 0.0
        self._hover_anim = None
        self._drop_insert_hover = False
        self._drag_start = None
        self._double_press = False
        self._double_click_window = QDeadlineTimer()

        has_badge = bool(item.badge)
        self._w = max(86, self.icon_size + 52) if not has_badge else max(94, self.icon_size + 60)
        self._h = (self.icon_size + 56) if not has_badge else (self.icon_size + 70)
        self.setFixedSize(self._w, self._h)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)
        self.setAcceptDrops(allow_drag)

        self._update_tooltip()
        self._pixmap = None
        self._pixmap_size = 0

    def _update_tooltip(self):
        item = self.item
        tip_lines = [item.name, "双击打开" if self.click_mode == "double" else "单击打开"]
        if item.badge:
            tip_lines.append(item.badge)
        if item.is_custom:
            tip_lines.append("外部添加（仅收纳引用，移除不删原文件）")
        if item.invalid:
            tip_lines.append("本机路径不可用，可右键选择「重新绑定路径...」。")
        if item.target_path and item.target_path != item.path:
            tip_lines.append(f"目标: {item.target_path}")
        elif item.path:
            tip_lines.append(item.path)
        self.setToolTip("\n".join(tip_lines))

    def set_theme(self, theme):
        self.theme = theme
        self.update()

    def set_click_mode(self, mode):
        self.click_mode = mode
        self._double_click_window.setRemainingTime(0)
        self._update_tooltip()

    def is_waiting_for_double_click(self):
        return self.isVisible() and not self._double_click_window.hasExpired()

    def _animate_hover(self, target_val):
        if self._hover_anim is not None:
            self._hover_anim.stop()
        anim = QVariantAnimation(self)
        anim.setDuration(110)
        anim.setStartValue(self._hover_prog)
        anim.setEndValue(target_val)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.valueChanged.connect(self._on_hover_val)
        anim.start()
        self._hover_anim = anim

    def _on_hover_val(self, val):
        self._hover_prog = float(val)
        self.update()

    def enterEvent(self, event):
        self._hovered = True
        self._animate_hover(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._animate_hover(0.0)
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._pressed = True
            self._double_press = False
            self._double_click_window.setRemainingTime(0)
            self._drag_start = event.position().toPoint()
            self.update()
            event.accept()
        elif event.button() == Qt.RightButton:
            event.accept()
            self.context_requested.emit(self.item, event.globalPosition().toPoint())
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if not self._pressed or not (event.buttons() & Qt.LeftButton):
            super().mouseMoveEvent(event)
            return
        event.accept()
        if (
            not self.allow_drag
            or self._drag_start is None
            or (event.position().toPoint() - self._drag_start).manhattanLength() < QApplication.startDragDistance()
        ):
            return

        drag = QDrag(self)
        mime = QMimeData()
        payload = json.dumps(
            {
                "path": self.item.reference,
                "bar": self.bar_key,
                "group": self.group_key,
            }
        )
        mime.setText(self.item.path)
        mime.setData(MIME_HAKIMI_ITEM, payload.encode("utf-8"))
        drag.setMimeData(mime)
        if self._pixmap and not self._pixmap.isNull():
            drag.setPixmap(self._pixmap.scaled(36, 36, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            drag.setHotSpot(QPoint(18, 18))
        self._pressed = False
        self._double_press = False
        self._drag_start = None
        self.update()
        drag.exec(Qt.MoveAction)

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton:
            super().mouseReleaseEvent(event)
            return
        event.accept()
        was_pressed, was_double = self._pressed, self._double_press
        self._pressed = False
        self._double_press = False
        self._drag_start = None
        self.update()

        pos = event.position()
        if not was_pressed or not (0 <= pos.x() < self.width() and 0 <= pos.y() < self.height()):
            return
        if self.click_mode == "single":
            self.clicked.emit(self.item)
        elif was_double:
            self.double_clicked.emit(self.item)
        else:
            self._double_click_window.setRemainingTime(QApplication.doubleClickInterval())

    def mouseDoubleClickEvent(self, event):
        if event.button() != Qt.LeftButton:
            super().mouseDoubleClickEvent(event)
            return
        if self.click_mode == "single":
            self.mousePressEvent(event)
        elif self.is_waiting_for_double_click():
            self.mousePressEvent(event)
            self._double_press = True
        else:
            event.accept()

    def dragEnterEvent(self, event):
        payload = parse_hakimi_mime(event.mimeData())
        if payload and payload.get("bar") == self.bar_key and payload.get("group") == self.group_key:
            if os.path.normcase(payload["path"]) != os.path.normcase(self.item.reference):
                self._drop_insert_hover = True
                self.update()
                event.acceptProposedAction()
                return
        super().dragEnterEvent(event)

    def dragLeaveEvent(self, event):
        self._drop_insert_hover = False
        self.update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self._drop_insert_hover = False
        self.update()
        payload = parse_hakimi_mime(event.mimeData())
        if payload and payload.get("bar") == self.bar_key and payload.get("group") == self.group_key:
            src_path = payload.get("path", "")
            if src_path and os.path.normcase(src_path) != os.path.normcase(self.item.reference):
                self.reordered.emit(src_path, self.item.reference, self.group_key)
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)

        rect = self.rect().adjusted(2, 2, -2, -2)
        if self._pressed:
            bg = QColor(*self.theme["tile_hover"])
            bg.setAlpha(min(255, bg.alpha() + 28))
            border = QColor(*self.theme["tile_hover_border"])
            p.setBrush(bg)
            p.setPen(QPen(border, 1.2))
            p.drawRoundedRect(rect, 11, 11)
        elif self._hover_prog > 0.01:
            bg = QColor(*self.theme["tile_hover"])
            bg.setAlpha(int(bg.alpha() * self._hover_prog))
            border = QColor(*self.theme["tile_hover_border"])
            border.setAlpha(int(border.alpha() * self._hover_prog))
            p.setBrush(bg)
            p.setPen(QPen(border, 1.0))
            p.drawRoundedRect(rect, 11, 11)

        # Left insertion line when drag-reordering
        if self._drop_insert_hover:
            accent_c = QColor(self.theme["accent_app"] if self.bar_key == "app_bar" else self.theme["accent_files"])
            p.setPen(QPen(accent_c, 2.6, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(rect.left() + 1, rect.top() + 8, rect.left() + 1, rect.bottom() - 8)

        draw_sz = self.icon_size if not self.item.badge else max(28, self.icon_size - 2)
        pixmap_size = max(1, round(draw_sz * self.devicePixelRatioF()))
        if pixmap_size != self._pixmap_size:
            if self.item.invalid:
                icon = self.style().standardIcon(QStyle.SP_MessageBoxWarning)
                self._pixmap = icon.pixmap(pixmap_size, pixmap_size)
            else:
                self._pixmap = extract_icon_pixmap(self.item.path, pixmap_size)
            self._pixmap_size = pixmap_size
        y_off = 10 - int(round(2.0 * self._hover_prog))
        ix = (self.width() - draw_sz) // 2
        if self._pixmap and not self._pixmap.isNull():
            p.drawPixmap(ix, y_off, draw_sz, draw_sz, self._pixmap)

        if self.item.is_pinned:
            pin_font = QFont("Microsoft YaHei UI", 8)
            p.setFont(pin_font)
            p.setPen(QColor("#FBBF24"))
            p.drawText(QRect(self.width() - 20, 4, 16, 16), Qt.AlignCenter, "★")

        title_font = QFont("Microsoft YaHei UI", 8)
        p.setFont(title_font)
        p.setPen(QColor(self.theme["text_primary"]))
        text_y = y_off + draw_sz + 5
        max_tw = self.width() - 10
        wrapped = _elide_two_lines(self.item.name, title_font, max_tw)
        p.drawText(
            QRect(5, text_y, max_tw, 36),
            int(Qt.AlignHCenter | Qt.AlignTop),
            wrapped,
        )

        if self.item.badge:
            badge_font = QFont("Microsoft YaHei UI", 7)
            p.setFont(badge_font)
            p.setPen(QColor(self.theme["text_secondary"]))
            fm_b = QFontMetrics(badge_font)
            badge_text = fm_b.elidedText(self.item.badge, Qt.ElideRight, max_tw - 4)
            badge_y = self.height() - 19
            p.drawText(
                QRect(4, badge_y, self.width() - 8, 15),
                int(Qt.AlignHCenter | Qt.AlignVCenter),
                badge_text,
            )


class CategoryCard(QFrame):
    """Translucent inner card grouping tiles for one category."""

    item_dropped = Signal(str, str)        # item_path, target_category_id
    urls_dropped = Signal(list, str)       # list[path], target_category_id
    collapse_toggled = Signal(str)         # category_id
    header_context = Signal(str, QPoint)   # category_id, global_pos

    def __init__(
        self,
        category_id,
        title,
        color_hex,
        count,
        theme,
        collapsed=False,
        accept_drops=True,
        spacing=6,
        parent=None,
        *,
        item_drop_source=None,
    ):
        super().__init__(parent)
        self.category_id = category_id
        self.title = title
        self.color_hex = color_hex
        self.theme = theme
        self._collapsed = collapsed
        self._drop_hover = False
        self._item_drop_source = item_drop_source
        self.setAcceptDrops(accept_drops)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        header = QWidget(self)
        header.setCursor(Qt.PointingHandCursor)
        hbox = QHBoxLayout(header)
        hbox.setContentsMargins(2, 0, 2, 0)
        hbox.setSpacing(8)

        self.dot = QLabel(header)
        self.dot.setFixedSize(9, 9)
        self.dot.setStyleSheet(f"background: {color_hex}; border-radius: 4px;")

        self.title_lbl = QLabel(title, header)
        self.title_lbl.setStyleSheet(
            f"font-size: 13px; font-weight: 600; color: {theme['text_primary']}; background: transparent;"
        )

        self.count_lbl = QLabel(f"{count}", header)
        self.count_lbl.setStyleSheet(
            f"font-size: 11px; color: {theme['text_secondary']}; "
            f"background: {theme['pill_bg']}; border-radius: 9px; padding: 1px 8px;"
        )

        self.chevron_btn = QPushButton("›" if collapsed else "⌄", header)
        self.chevron_btn.setFixedSize(26, 22)
        self.chevron_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; border: none; color: {theme['text_secondary']}; font-size: 16px; font-weight: 600; padding-bottom: 2px; }}"
            f"QPushButton:hover {{ color: {theme['text_primary']}; }}"
        )
        self.chevron_btn.clicked.connect(lambda: self.collapse_toggled.emit(self.category_id))

        hbox.addWidget(self.dot)
        hbox.addWidget(self.title_lbl)
        hbox.addWidget(self.count_lbl)
        hbox.addStretch(1)
        hbox.addWidget(self.chevron_btn)

        header.mousePressEvent = self._on_header_mouse_press
        root.addWidget(header)

        self.body = QWidget(self)
        self.body.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        self.flow = FlowLayout(self.body, margin=0, h_spacing=spacing, v_spacing=spacing)
        self.body.setVisible(not collapsed)
        root.addWidget(self.body)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self._collapsed and self.body.width() > 0:
            h = self.flow.heightForWidth(self.body.width())
            if h > 0:
                self.body.setMinimumHeight(h)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._collapsed and self.body.width() > 0:
            h = self.flow.heightForWidth(self.body.width())
            if h > 0:
                self.body.setMinimumHeight(h)

    def _on_header_mouse_press(self, event):
        if event.button() == Qt.LeftButton:
            event.accept()
            self.collapse_toggled.emit(self.category_id)
        elif event.button() == Qt.RightButton:
            event.accept()
            self.header_context.emit(self.category_id, event.globalPosition().toPoint())
        else:
            event.ignore()

    def add_tile(self, tile):
        self.flow.addWidget(tile)

    def dragEnterEvent(self, event):
        md = event.mimeData()
        if self._internal_drop_payload(md) or md.hasUrls():
            self._drop_hover = True
            self.update()
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragLeaveEvent(self, event):
        self._drop_hover = False
        self.update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self._drop_hover = False
        self.update()
        md = event.mimeData()
        payload = self._internal_drop_payload(md)
        if payload and payload.get("path"):
            self.item_dropped.emit(payload["path"], self.category_id)
            event.acceptProposedAction()
            return
        if md.hasUrls():
            paths = [u.toLocalFile() for u in md.urls() if u.isLocalFile() and os.path.exists(u.toLocalFile())]
            if paths:
                self.urls_dropped.emit(paths, self.category_id)
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    def _internal_drop_payload(self, mime):
        payload = parse_hakimi_mime(mime)
        if payload and (self._item_drop_source is None or payload.get("bar") == self._item_drop_source):
            return payload
        return None

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = self.rect().adjusted(0, 0, -1, -1)
        bg = QColor(*self.theme["card_bg"])
        if self._drop_hover:
            border = QColor(self.color_hex)
            pen_w = 1.6
        else:
            border = QColor(*self.theme["card_border"])
            pen_w = 1.0
        p.setBrush(bg)
        p.setPen(QPen(border, pen_w))
        p.drawRoundedRect(rect, 14, 14)


class GlassSurface(QFrame):
    """Win11 Fluent-inspired glass surface with optional starry sky and Hakimi decor."""

    def __init__(self, theme, accent_hex="#38BDF8", opacity=0.94, decor_mode="minimal", parent=None):
        super().__init__(parent)
        self.theme = theme
        self.accent_hex = accent_hex
        self.opacity_scale = max(0.45, min(1.0, float(opacity)))
        self._collapsed = False
        self._locked = False
        self.attached_edges = frozenset()
        self.decoration = GeminiDecoration(self, decor_mode)

    def set_theme(self, theme, accent_hex=None):
        self.theme = theme
        if accent_hex:
            self.accent_hex = accent_hex
        self.update()

    def set_opacity_scale(self, opacity):
        self.opacity_scale = max(0.45, min(1.0, float(opacity)))
        self.update()

    def set_collapsed(self, collapsed):
        self._collapsed = collapsed
        self.decoration.set_collapsed(collapsed)
        self.update()

    def set_locked(self, locked):
        self._locked = locked
        self.update()

    def _scaled_color(self, rgba_tuple):
        r, g, b, a = rgba_tuple
        return QColor(r, g, b, max(12, min(255, int(a * self.opacity_scale))))

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        left, top, right, bottom = (
            int(edge not in self.attached_edges) for edge in ("left", "top", "right", "bottom")
        )
        rect = self.rect().adjusted(left, top, -right, -bottom)
        radius = 16

        grad = QLinearGradient(0, rect.top(), 0, rect.bottom())
        grad.setColorAt(0.0, self._scaled_color(self.theme["bg_top"]))
        grad.setColorAt(1.0, self._scaled_color(self.theme["bg_bottom"]))

        path = QPainterPath()
        path.addRoundedRect(rect.x(), rect.y(), rect.width(), rect.height(), radius, radius)
        # Square off the corners that meet the work area edge.
        if self.attached_edges:
            width = min(radius, rect.width())
            height = min(radius, rect.height())
            sides = {
                "left": QRect(rect.left(), rect.top(), width, rect.height()),
                "top": QRect(rect.left(), rect.top(), rect.width(), height),
                "right": QRect(rect.right() - width + 1, rect.top(), width, rect.height()),
                "bottom": QRect(rect.left(), rect.bottom() - height + 1, rect.width(), height),
            }
            for edge in self.attached_edges:
                flat = QPainterPath()
                flat.addRect(sides[edge])
                path = path.united(flat)
        p.fillPath(path, grad)

        p.save()
        p.setClipPath(path)

        # Fluent Mica luminosity sheen
        mica = self.theme.get("mica_tint")
        if mica:
            mr, mg, mb, ma = mica
            rad = QRadialGradient(rect.left() + rect.width() * 0.22, rect.top() + 20, max(220, rect.width() * 0.65))
            c0 = QColor(mr, mg, mb, int(ma * self.opacity_scale))
            c1 = QColor(mr, mg, mb, 0)
            rad.setColorAt(0.0, c0)
            rad.setColorAt(1.0, c1)
            p.fillRect(rect, rad)

        # Subtle top specular accent glow strip
        accent = QColor(self.accent_hex)
        accent.setAlpha(52)
        glow = QLinearGradient(0, 0, rect.width(), 0)
        c_clear = QColor(self.accent_hex)
        c_clear.setAlpha(0)
        glow.setColorAt(0.0, c_clear)
        glow.setColorAt(0.22, accent)
        glow.setColorAt(0.78, accent)
        glow.setColorAt(1.0, c_clear)
        p.fillRect(rect.x(), rect.y(), rect.width(), 2, glow)

        self.decoration.draw(p, rect, self.theme)

        p.restore()

        border_grad = QLinearGradient(0, rect.top(), 0, rect.bottom())
        border_grad.setColorAt(0.0, QColor(*self.theme["border_highlight"]))
        border_grad.setColorAt(0.45, QColor(*self.theme["border"]))
        border_grad.setColorAt(1.0, QColor(*self.theme["border"]))
        p.setPen(QPen(border_grad, 1.1))
        p.drawPath(path)

        if not self._collapsed and not self._locked:
            grip_c = QColor(self.theme["text_muted"])
            grip_c.setAlpha(130)
            p.setPen(QPen(grip_c, 1.4, Qt.SolidLine, Qt.RoundCap))
            rx, ry = rect.right() - 8, rect.bottom() - 8
            p.drawLine(rx - 7, ry, rx, ry - 7)
            p.drawLine(rx - 3, ry, rx, ry - 3)


class BaseGlassBar(QWidget):
    """Frameless draggable, resizable, collapsible, edge-auto-hiding glass organizer bar."""

    geometry_committed = Signal(dict)
    visibility_changed = Signal()
    moved_delta = Signal(QPoint)
    external_urls_dropped = Signal(list)
    cross_bar_item_dropped = Signal(str)

    SHADOW_MARGIN = 10
    COLLAPSED_HEIGHT = 76
    COLLAPSED_WIDTH = 380
    EDGE_PEEK = 10

    def __init__(self, bar_key, config_manager, theme, accent_key="accent_app", parent=None):
        super().__init__(parent)
        self.bar_key = bar_key
        self.config_manager = config_manager
        self.theme = theme
        self.accent_key = accent_key
        self.companion_bar = None

        self._collapsed = False
        self._edge_hidden = False
        self._edge_side = "top"
        self._preferred_pos = QPoint(60, 60)
        self._expanded_pos = QPoint(60, 60)
        self._expanded_size = QSize(800, 620)
        self._dragging = False
        self._resizing = False
        self._drag_offset = QPoint()
        self._resize_start_pos = QPoint()
        self._resize_start_size = QSize()
        self._anim = None
        self._context_open = False
        self._allow_close = False
        self._requested_visible = False
        self._fullscreen_hidden = False
        self.fullscreen_allows_interaction = None

        self._auto_hide_timer = QTimer(self)
        self._auto_hide_timer.setSingleShot(True)
        self._auto_hide_timer.setInterval(450)
        self._auto_hide_timer.timeout.connect(self._perform_edge_hide)

        self._screen_timer = QTimer(self)
        self._screen_timer.setSingleShot(True)
        self._screen_timer.timeout.connect(self.ensure_on_screen)

        self._pending_item_update = None
        self._item_update_timer = QTimer(self)
        self._item_update_timer.setSingleShot(True)
        self._item_update_timer.setInterval(50)
        self._item_update_timer.timeout.connect(self._apply_pending_item_update)

        # The native handle created by _apply_window_flags needs an alpha buffer.
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._apply_window_flags()
        self.setMouseTracking(True)
        self.setAcceptDrops(True)

        outer = QVBoxLayout(self)
        outer.setSizeConstraint(QLayout.SetNoConstraint)
        outer.setContentsMargins(
            self.SHADOW_MARGIN, self.SHADOW_MARGIN, self.SHADOW_MARGIN, self.SHADOW_MARGIN
        )
        outer.setSpacing(0)

        opacity = self.config_manager.get("opacity", 0.94)
        decor_mode = self.config_manager.get("gemini_decor_mode", "minimal")
        self.surface = GlassSurface(
            theme, theme[accent_key], opacity=opacity, decor_mode=decor_mode, parent=self
        )
        shadow = QGraphicsDropShadowEffect(self.surface)
        shadow.setBlurRadius(22)
        shadow.setOffset(0, 5)
        shadow.setColor(QColor(0, 0, 0, theme["shadow_alpha"]))
        self.surface.setGraphicsEffect(shadow)
        self._shadow = shadow
        outer.addWidget(self.surface)

        self.surface_layout = QVBoxLayout(self.surface)
        self.surface_layout.setContentsMargins(16, 12, 16, 14)
        self.surface_layout.setSpacing(10)

    def _apply_window_flags(self):
        level = self.config_manager.get("window_level", "normal")
        flags = Qt.FramelessWindowHint | Qt.Tool
        if level == "top":
            flags |= Qt.WindowStaysOnTopHint
        elif level == "bottom":
            flags |= Qt.WindowStaysOnBottomHint
        was_visible = self.isVisible()
        self.setWindowFlags(flags)
        apply_tool_window_exstyle(int(self.winId()))
        if was_visible:
            self.show()

    def showEvent(self, event):
        super().showEvent(event)
        apply_tool_window_exstyle(int(self.winId()))
        try:
            self.windowHandle().screenChanged.connect(self._on_window_screen_changed, Qt.UniqueConnection)
        except TypeError:
            pass  # This window handle is already connected.
        self.visibility_changed.emit()
        self._schedule_edge_hide_if_needed()

    def hideEvent(self, event):
        self._auto_hide_timer.stop()
        self.visibility_changed.emit()
        super().hideEvent(event)

    def is_requested_visible(self):
        return self._requested_visible

    def _can_interact(self):
        return not self._fullscreen_hidden and (
            self.fullscreen_allows_interaction is None or self.fullscreen_allows_interaction()
        )

    def _show_without_activation(self):
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        try:
            super().show()
        finally:
            self.setAttribute(Qt.WA_ShowWithoutActivating, False)

    def show(self):
        self._requested_visible = True
        if self._can_interact():
            self._show_without_activation()
        else:
            self.visibility_changed.emit()

    def hide(self):
        self._requested_visible = False
        if self.isVisible():
            super().hide()
        else:
            self.visibility_changed.emit()

    def set_fullscreen_hidden(self, hidden):
        if self._fullscreen_hidden == hidden:
            return
        self._fullscreen_hidden = hidden
        if hidden:
            self._dragging = False
            self._resizing = False
            self.unsetCursor()
            super().hide()
        elif self._requested_visible:
            self.ensure_on_screen()
            self._show_without_activation()

    def nativeEvent(self, event_type, message):
        if bytes(event_type) == b"windows_generic_MSG" and self.fullscreen_allows_interaction is not None:
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == 0x0021 and not self._can_interact():  # WM_MOUSEACTIVATE
                return True, 4  # MA_NOACTIVATEANDEAT
        return super().nativeEvent(event_type, message)

    def _on_window_screen_changed(self, _screen):
        self._screen_timer.start(0)

    def closeEvent(self, event):
        if not self._allow_close:
            event.ignore()
            self.hide()
            return
        super().closeEvent(event)

    def force_close(self):
        self._allow_close = True
        self._requested_visible = False
        self._auto_hide_timer.stop()
        self._screen_timer.stop()
        self._item_update_timer.stop()
        self._pending_item_update = None
        if self._anim is not None:
            self._anim.stop()
        self.close()

    def _defer_item_update(self, update, *items):
        # Keep the same tile until a held click or a pending double-click finishes.
        if QApplication.mouseButtons() or any(
            tile.is_waiting_for_double_click() for tile in self.findChildren(ItemTileWidget)
        ):
            self._pending_item_update = (update, items)
            if not self._item_update_timer.isActive():
                self._item_update_timer.start()
            return True
        self._item_update_timer.stop()
        self._pending_item_update = None
        return False

    def _apply_pending_item_update(self):
        if self._pending_item_update is not None:
            update, items = self._pending_item_update
            update(*items)

    def _rebind_item(self, item):
        title = "重新绑定路径"
        if item.kind == "folder":
            path = QFileDialog.getExistingDirectory(self, title)
        else:
            path, _ = QFileDialog.getOpenFileName(self, title, "", "所有文件 (*.*)")
        if not path:
            return False
        try:
            if self.config_manager.bind_item(item.reference, path, item.kind, replace_invalid=item.invalid):
                self.refresh_requested.emit()
                return True
        except OSError as exc:
            QMessageBox.warning(self, title, f"无法保存路径绑定：\n{exc}")
            return False
        QMessageBox.warning(self, title, "所选路径不可用，或已绑定到另一个条目。")
        return False

    def apply_theme(self, theme):
        self.theme = theme
        self.surface.set_theme(theme, theme[self.accent_key])
        self.surface.set_opacity_scale(self.config_manager.get("opacity", 0.94))
        self.surface.set_locked(self.is_locked())
        self.surface.decoration.set_mode(
            self.config_manager.get("gemini_decor_mode", "minimal"),
            read_custom_avatar(self.config_manager.get("avatar_path", "")),
            hide_avatar=self.config_manager.get("avatar_hidden", False),
        )
        self._shadow.setColor(QColor(0, 0, 0, theme["shadow_alpha"]))

    def show_with_fade(self):
        if not self._can_interact():
            self.show()
            return
        self.setWindowOpacity(0.0)
        self.show()
        anim = QPropertyAnimation(self, b"windowOpacity")
        anim.setDuration(180)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.start()
        self._fade_anim = anim

    def is_pinned_visible(self):
        return bool(self.config_manager.get_bar_state(self.bar_key).get("pinned_visible", True))

    def is_auto_hide_enabled(self):
        return bool(self.config_manager.get_bar_state(self.bar_key).get("auto_hide", False))

    def is_locked(self):
        return bool(self.config_manager.get_bar_state(self.bar_key).get("locked", False))

    def set_pinned_visible(self, pinned):
        self.config_manager.update_bar_state(
            self.bar_key, {"pinned_visible": pinned, "auto_hide": (not pinned)}
        )
        if pinned and self._edge_hidden:
            self.wake_from_edge()
        elif not pinned:
            self._schedule_edge_hide_if_needed()

    def _resting_geometry(self):
        if self._anim is not None and self._anim.state() == QAbstractAnimation.Running:
            return self._anim.endValue()
        return self.geometry()

    def _layout_rect(self, pos):
        size = QSize(self.COLLAPSED_WIDTH, self.COLLAPSED_HEIGHT) if self._collapsed else self._expanded_size
        return QRect(pos, size)

    def _align_frame(self, target, bounds):
        edges = frozenset(edge for edge, matches in (
            ("left", target.left() == bounds.left()),
            ("top", target.top() == bounds.top()),
            ("right", target.right() == bounds.right()),
            ("bottom", target.bottom() == bounds.bottom()),
        ) if matches)
        if edges != self.surface.attached_edges:
            self.surface.attached_edges = edges
            self.layout().setContentsMargins(*(
                0 if edge in edges else self.SHADOW_MARGIN
                for edge in ("left", "top", "right", "bottom")
            ))
            self.surface.update()

    def ensure_on_screen(self, screen=None, *, user_placement=False):
        """Fit the window to the current topology while preserving its preferred position."""
        if self._dragging or self._resizing:
            return
        resting = self._resting_geometry()
        if self._edge_hidden:
            resting = QRect(self._expanded_pos, resting.size())
        position = resting.topLeft() if user_placement else self._preferred_pos
        if screen is None:
            screen = screen_for_rect(QRect(position, QSize(1, 1)))
        bounds = screen.availableGeometry()
        target = clamp_to_screen(self._layout_rect(position), bounds)
        if user_placement:
            self._preferred_pos = target.topLeft()
        self._expanded_pos = target.topLeft()
        if self._edge_hidden:
            self._place_edge_peek(target, bounds)
        else:
            self._align_frame(target, bounds)
            if target != resting:
                if self._anim is not None:
                    self._anim.stop()
                self.setGeometry(target)

    def restore_geometry_from_config(self):
        state = self.config_manager.get_bar_state(self.bar_key)
        x = int(state.get("x", 60))
        y = int(state.get("y", 60))
        w = max(400, int(state.get("width", 780)))
        h = max(320, int(state.get("height", 620)))

        self._auto_hide_timer.stop()
        if self._anim is not None:
            self._anim.stop()
        if self._edge_hidden:
            self.clearMask()
        self._expanded_size = QSize(w, h)
        self._collapsed = bool(state.get("collapsed", False))
        self._edge_hidden = False
        self.surface.set_collapsed(self._collapsed)
        self.surface.set_locked(self.is_locked())
        self._on_collapse_state_changed(self._collapsed)
        self._preferred_pos = QPoint(x, y)
        self.ensure_on_screen()
        self._schedule_edge_hide_if_needed()

    def layout_state(self):
        return {
            **self.config_manager.get_bar_state(self.bar_key),
            "x": self._preferred_pos.x(),
            "y": self._preferred_pos.y(),
            "width": self._expanded_size.width(),
            "height": self._expanded_size.height(),
            "collapsed": self._collapsed,
        }

    def save_geometry_to_config(self):
        self.config_manager.update_bar_state(self.bar_key, self.layout_state())
        self.geometry_committed.emit(self.config_manager.get_bar_state(self.bar_key))

    def toggle_collapsed(self):
        self.set_collapsed(not self._collapsed)

    def set_collapsed(self, collapsed):
        if self._edge_hidden:
            self.wake_from_edge()
        if self._collapsed == collapsed:
            return
        current = self._resting_geometry()
        self._collapsed = collapsed
        self.surface.set_collapsed(collapsed)
        self._on_collapse_state_changed(collapsed)
        bounds = screen_for_rect(current).availableGeometry()
        target = clamp_to_screen(self._layout_rect(current.topLeft()), bounds)
        self._expanded_pos = target.topLeft()
        self._align_frame(target, bounds)
        self._animate_geometry(target)
        self.save_geometry_to_config()

    def _animate_geometry(self, target):
        if self._anim is not None:
            self._anim.stop()
        self._anim = QPropertyAnimation(self, b"geometry")
        self._anim.setDuration(200)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._anim.setStartValue(self.geometry())
        self._anim.setEndValue(target)
        self._anim.start()

    def _on_collapse_state_changed(self, collapsed):
        pass

    def _place_edge_peek(self, resting, bounds):
        # Keep the native window on its screen. A mask on the inboard strip
        # also limits hit testing at edges shared with a neighboring monitor.
        target = QRect(resting)
        peek = self.EDGE_PEEK
        if self._edge_side == "left":
            target.moveLeft(bounds.left())
            strip = QRect(0, 0, min(peek, target.width()), target.height())
        elif self._edge_side == "right":
            target.moveRight(bounds.right())
            width = min(peek, target.width())
            strip = QRect(target.width() - width, 0, width, target.height())
        elif self._edge_side == "top":
            target.moveTop(bounds.top())
            strip = QRect(0, 0, target.width(), min(peek, target.height()))
        else:
            target.moveBottom(bounds.bottom())
            height = min(peek, target.height())
            strip = QRect(0, target.height() - height, target.width(), height)
        self._align_frame(target, bounds)
        self.setMask(QRegion(strip))
        if target != self.geometry():
            self.setGeometry(target)

    def _schedule_edge_hide_if_needed(self):
        if (
            self.is_auto_hide_enabled()
            and not self.is_pinned_visible()
            and not self._edge_hidden
            and not self._dragging
            and not self._resizing
            and not self._context_open
            and self.isVisible()
        ):
            self._auto_hide_timer.start()

    def _perform_edge_hide(self):
        if (
            not self.is_auto_hide_enabled()
            or self.is_pinned_visible()
            or self._edge_hidden
            or self._dragging
            or self._resizing
            or self._context_open
            or not self.isVisible()
            or self.geometry().contains(QCursor.pos())
        ):
            return
        current = self._resting_geometry()
        if self._anim is not None:
            self._anim.stop()
        bounds = screen_for_rect(current).availableGeometry()
        resting = clamp_to_screen(current, bounds)
        self._expanded_pos = resting.topLeft()
        distances = {
            "top": resting.top() - bounds.top(),
            "left": resting.left() - bounds.left(),
            "right": bounds.right() - resting.right(),
            "bottom": bounds.bottom() - resting.bottom(),
        }
        self._edge_side = min(distances, key=distances.get)
        self._edge_hidden = True
        self._place_edge_peek(resting, bounds)

    def wake_from_edge(self):
        self._auto_hide_timer.stop()
        if not self._edge_hidden:
            return
        bounds = screen_for_rect(QRect(self._expanded_pos, self.size())).availableGeometry()
        target = clamp_to_screen(self._layout_rect(self._expanded_pos), bounds)
        self._edge_hidden = False
        self._expanded_pos = target.topLeft()
        # Restore the hit targets at their final positions before exposing them.
        self.setGeometry(target)
        self._align_frame(target, bounds)
        self.clearMask()

    def enterEvent(self, event):
        if not self._can_interact():
            event.ignore()
            return
        self._auto_hide_timer.stop()
        self.surface.decoration.pulse()
        if self._edge_hidden:
            self.wake_from_edge()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._schedule_edge_hide_if_needed()
        super().leaveEvent(event)

    def dragEnterEvent(self, event):
        md = event.mimeData()
        payload = parse_hakimi_mime(md)
        if payload and payload.get("bar") != self.bar_key:
            event.acceptProposedAction()
            return
        if md.hasUrls():
            if any(u.isLocalFile() and os.path.exists(u.toLocalFile()) for u in md.urls()):
                event.acceptProposedAction()
                return
        super().dragEnterEvent(event)

    def dropEvent(self, event):
        md = event.mimeData()
        payload = parse_hakimi_mime(md)
        if payload and payload.get("bar") != self.bar_key and payload.get("path"):
            self.cross_bar_item_dropped.emit(payload["path"])
            event.acceptProposedAction()
            return
        if md.hasUrls():
            paths = [u.toLocalFile() for u in md.urls() if u.isLocalFile() and os.path.exists(u.toLocalFile())]
            if paths:
                self.external_urls_dropped.emit(paths)
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    def _in_resize_zone(self, pos):
        if self._collapsed or self.is_locked() or self._edge_hidden:
            return False
        s_rect = self.surface.geometry()
        return (
            pos.x() >= s_rect.right() - 18
            and pos.y() >= s_rect.bottom() - 18
            and pos.x() <= s_rect.right() + 4
            and pos.y() <= s_rect.bottom() + 4
        )

    def mousePressEvent(self, event):
        if self._edge_hidden:
            event.accept()
            self.wake_from_edge()
            return
        if event.button() == Qt.LeftButton and not self.is_locked():
            if self._anim is not None:
                self._anim.stop()
            if self._in_resize_zone(event.position().toPoint()):
                self._resizing = True
                self._resize_start_pos = event.globalPosition().toPoint()
                self._resize_start_size = self.size()
                event.accept()
                return
            self._dragging = True
            self._drag_offset = event.position().toPoint()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._resizing:
            delta = event.globalPosition().toPoint() - self._resize_start_pos
            new_w = max(420, self._resize_start_size.width() + delta.x())
            new_h = max(320, self._resize_start_size.height() + delta.y())
            bounds = screen_for_rect(QRect(self.pos(), QSize(1, 1))).availableGeometry()
            self.resize(min(new_w, bounds.right() - self.x() + 1),
                        min(new_h, bounds.bottom() - self.y() + 1))
            self._align_frame(self.geometry(), bounds)
            self._expanded_size = self.size()
            event.accept()
            return

        if self._dragging:
            pointer = QCursor.pos()
            bounds = screen_for_rect(QRect(pointer, QSize(1, 1))).availableGeometry()
            target_pos = self._snap_position(pointer - self._drag_offset, bounds)
            self._align_frame(QRect(target_pos, self.size()), bounds)
            self.move(target_pos)
            self._expanded_pos = target_pos
            event.accept()
            return

        if self._in_resize_zone(event.position().toPoint()):
            self.setCursor(Qt.SizeFDiagCursor)
        else:
            self.setCursor(Qt.ArrowCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and (self._resizing or self._dragging):
            screen = None
            if self._dragging:
                pointer = QCursor.pos()
                screen = screen_for_rect(QRect(pointer, QSize(1, 1)))
                position = pointer - self._drag_offset
                if position != self.pos():
                    self.move(self._snap_position(position, screen.availableGeometry()))
            self._resizing = False
            self._dragging = False
            self.ensure_on_screen(screen, user_placement=True)
            self.setCursor(Qt.ArrowCursor)
            self.save_geometry_to_config()
            self._schedule_edge_hide_if_needed()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _snap_position(self, pos, avail):
        snap = 14
        x, y = pos.x(), pos.y()
        w, h = self.width(), self.height()

        if abs(x - avail.left()) <= snap:
            x = avail.left()
        elif abs((x + w - 1) - avail.right()) <= snap:
            x = avail.right() - w + 1

        if abs(y - avail.top()) <= snap:
            y = avail.top()
        elif abs((y + h - 1) - avail.bottom()) <= snap:
            y = avail.bottom() - h + 1

        return QPoint(x, y)
