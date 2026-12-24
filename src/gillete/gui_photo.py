"""Photo view of a mouse: hotspots, leader lines and labels, with hover linking."""

from __future__ import annotations

from dataclasses import dataclass
import math

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QFont, QFontMetricsF, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QToolTip, QWidget

from .gui_a_style import ACCENT, ALT, FROM_MOUSE, HYPERSHIFT, MUTED, SURFACE2, TEXT, color, scaled
from .gui_widgets import plain
from .model import MODELS
from .photo_layout import NAMES, Options, layout, short_name


@dataclass(frozen=True)
class Look:
    """How one button's hotspot, line and label are drawn right now."""
    lit: bool            # hovered: hotspot, line and label all in the accent colour
    selected: bool       # its editor is open
    line_color: str
    line_alpha: float
    line_width: float
    label_background: str | None   # 'hover', 'selected' or None


class PhotoStage(QWidget):
    picked = Signal(str)
    context_requested = Signal(str, QPoint)
    hovered = Signal(str)

    def __init__(self, parent=None, *, small=False):
        super().__init__(parent)
        self.small = small
        self.setMouseTracking(True)
        self.model = self.view = None
        self.image = None
        self.labels = {}
        self.stage = None
        self.shifted = False
        self.selected = None
        self.hover = None
        if not small:
            self.setAccessibleName('Mouse picture')
            self.setAccessibleDescription('Mouse picture; press Alt+L for the button list')

    def set_content(self, model, view, image, labels, options: Options, *, shifted=False, selected=None):
        if view != self.view and self.hover is not None:
            self.set_hover(None)
        self.model, self.view, self.image, self.labels = model, view, image, labels
        self.shifted, self.selected = shifted, selected
        self.stage = layout(model, view, options)
        self.items = {item.control: item for item in self.stage.items}
        self.setFixedSize(self.stage.width, self.stage.height)
        self.update()

    # ---- state -------------------------------------------------------------------------------
    def look(self, control) -> Look:
        lit = control == self.hover and control is not None
        selected = control == self.selected
        alpha = 1 if lit or selected else 0.22 if self.hover else 0.72
        return Look(lit, selected, ACCENT if lit or selected else '#8b8f96', alpha, 2 if lit else 1,
                    'hover' if lit else 'selected' if selected else None)

    def set_hover(self, control):
        if control is not None and (control not in self.items or self.items[control].fixed):
            control = None
        if control != self.hover:
            self.hover = control
            self.hovered.emit(control or '')
            self.setCursor(Qt.CursorShape.PointingHandCursor if control else Qt.CursorShape.ArrowCursor)
            self.update()

    def item_at(self, point):
        stage = self.stage
        if stage is None:
            return None
        x, y = point.x(), point.y()
        for item in stage.items:
            if item.rect and QRectF(*item.rect).contains(x, y):
                return item.control
        for item in stage.items:
            if QRectF(*item.hot).adjusted(-3, -3, 3, 3).contains(x, y):
                return item.control
        for item in stage.items:
            if item.line and distance(item.line, x, y) <= 4:
                return item.control
        return None

    # ---- events ------------------------------------------------------------------------------
    def mouseMoveEvent(self, event):
        self.set_hover(self.item_at(event.position()))

    def leaveEvent(self, event):
        self.set_hover(None)
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        control = self.item_at(event.position())
        if control is None or self.items[control].fixed:
            super().mousePressEvent(event)
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self.picked.emit(control)
        elif event.button() == Qt.MouseButton.RightButton:
            self.context_requested.emit(control, event.globalPosition().toPoint())

    def event(self, event):
        if event.type() == event.Type.ToolTip and self.stage is not None:
            control = self.item_at(event.position() if hasattr(event, 'position') else QPointF(event.pos()))
            if control is not None:
                text = ('Scroll mode: handled by the mouse, not remappable' if self.items[control].fixed
                        else self.labels[control].tooltip if control in self.labels else NAMES[control])
                QToolTip.showText(event.globalPos(), plain(text), self)
            else:
                QToolTip.hideText()
            return True
        return super().event(event)

    # ---- painting ----------------------------------------------------------------------------
    def font_px(self, size, *, italic=False, weight=None):
        font = QFont(self.font())
        font.setPixelSize(scaled(size))
        font.setItalic(italic)
        if weight is not None:
            font.setWeight(weight)
        return font

    def paint_mouse(self, painter):
        """Clip the two opaque side photographs to the device outline in crop coordinates."""
        stage, image = self.stage, self.image
        if stage is None or image is None:
            return
        rect = QRectF(*stage.image)
        if self.view != 'side' or image.hasAlphaChannel():
            painter.drawImage(rect, image)
            return
        shape = QPainterPath()
        if self.model == MODELS[0] and image.size().toTuple() == (665, 265):
            shape.moveTo(20, 162)
            shape.lineTo(118, 103)
            shape.cubicTo(133, 78, 153, 67, 187, 71)
            shape.cubicTo(368, -19, 548, 16, 645, 164)
            shape.quadTo(636, 204, 596, 246)
            shape.lineTo(72, 246)
            shape.quadTo(38, 204, 20, 162)
        elif self.model == MODELS[1] and image.size().toTuple() == (710, 275):
            shape.moveTo(16, 167)
            shape.quadTo(29, 145, 48, 136)
            shape.lineTo(124, 102)
            shape.quadTo(152, 55, 207, 64)
            shape.cubicTo(385, -22, 577, -7, 690, 166)
            shape.quadTo(677, 215, 638, 256)
            shape.lineTo(95, 256)
            shape.lineTo(29, 180)
            shape.lineTo(40, 159)
        else:
            painter.drawImage(rect, image)
            return
        shape.closeSubpath()
        painter.save()
        painter.translate(rect.topLeft())
        painter.scale(rect.width() / image.width(), rect.height() / image.height())
        painter.setClipPath(shape)
        painter.drawImage(0, 0, image)
        painter.restore()

    def paintEvent(self, _event):
        if self.stage is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if self.image is not None:
            self.paint_mouse(painter)
        for item in self.stage.items:
            if not item.line:
                continue
            look = self.look(item.control)
            pen = QPen(color(look.line_color, look.line_alpha), look.line_width)
            painter.setPen(pen)
            x1, y1, x2, y2 = item.line
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color(ACCENT if look.lit else '#8b8f96'))
            painter.drawEllipse(QPointF(x2, y2), 1.5, 1.5)
        for item in self.stage.items:
            self.paint_hot(painter, item, self.look(item.control))
        for item in self.stage.items:
            if item.rect:
                self.paint_label(painter, item, self.look(item.control))
        painter.end()

    def paint_hot(self, painter, item, look):
        rect = QRectF(*item.hot)
        if item.fixed:
            pen = QPen(color('#777777'), 2, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.setBrush(color('#000000', 0.4))
            painter.drawEllipse(rect)
            return
        if self.stage is not None and self.stage.key_shape:
            width = 3 if look.selected else 2.5 if look.lit else 1.5
            painter.setPen(QPen(color(ACCENT) if look.lit or look.selected else color('#c8ccd2', 0.67), width))
            painter.setBrush(color(ACCENT, 0.13) if look.lit or look.selected else Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(rect, 5, 5)
        else:
            painter.setPen(QPen(color(ACCENT) if look.lit or look.selected else color('#d8dbe0'), 2))
            painter.setBrush(color(ACCENT, 0.33) if look.lit or look.selected else color('#000000', 0.4))
            painter.drawEllipse(rect)

    def paint_label(self, painter, item, look):
        rect = QRectF(*item.rect)
        if look.label_background:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color(SURFACE2) if look.lit else color(ACCENT, 0.2))
            painter.drawRoundedRect(rect, 3, 3)
        size = 12 if self.small else 14
        name_font = self.font_px(size)
        if item.fixed:
            parts = [('Scroll mode', name_font, MUTED), ('mouse only', self.font_px(size, italic=True), FROM_MOUSE)]
        else:
            label = self.labels.get(item.control)
            name = short_name(item.control) if self.small or item.control.startswith('side_') else NAMES[item.control]
            parts = [(name, name_font, TEXT if look.lit else MUTED)]
            if label is not None:
                value = ('= ' if self.small and label.same_as_standard else '') + label.value
                parts.append((value, self.font_px(size, italic=label.from_mouse),
                              FROM_MOUSE if label.from_mouse else TEXT))
                if label.alt and not self.small:
                    parts.append(((label.alt_tag, label.alt), self.font_px(12), None))
        self.draw_parts(painter, rect, item.side, parts, gap=4 if self.small else 6)

    def draw_parts(self, painter, rect, side, parts, gap):
        """Lay the name, value and other-layer text in a row, eliding from the end."""
        inner = rect.adjusted(4, 0, -4, 0)
        widths = [self.part_width(part) for part in parts]
        total = sum(widths) + gap * (len(parts) - 1)
        available = inner.width()
        if total > available:
            # Shrink the other layer first, then the value; the name always shows.
            for index in range(len(parts) - 1, 0, -1):
                excess = sum(widths) + gap * (len(widths) - 1) - available
                if excess <= 0:
                    break
                floor = 28 if index == len(parts) - 1 and index > 1 else 40
                widths[index] = max(floor, widths[index] - excess)
            while len(widths) > 2 and sum(widths) + gap * (len(widths) - 1) > available:
                widths.pop()
            total = min(available, sum(widths) + gap * (len(widths) - 1))
        x = (inner.left() if side == 'R' else inner.right() - total if side == 'L'
             else inner.left() + (inner.width() - total) / 2)
        baseline = rect.top() + rect.height() / 2
        for part, width in zip(parts, widths):
            self.draw_part(painter, part, x, baseline, width)
            x += width + gap

    def part_width(self, part):
        text, font, _ = part
        if isinstance(text, tuple):
            tag, value = text
            return (QFontMetricsF(self.font_px(10, weight=QFont.Weight.Medium)).horizontalAdvance(tag) + 4
                    + QFontMetricsF(font).horizontalAdvance(value))
        return QFontMetricsF(font).horizontalAdvance(text)

    def draw_part(self, painter, part, x, middle, width):
        text, font, ink = part
        if isinstance(text, tuple):
            tag, value = text
            tint = color(HYPERSHIFT) if tag == 'HS' else color(ALT)
            tag_font = self.font_px(10, weight=QFont.Weight.Medium)
            tag_width = QFontMetricsF(tag_font).horizontalAdvance(tag) + 4
            self.draw_text(painter, tag, tag_font, tint, x, middle, tag_width)
            self.draw_text(painter, value, font, tint, x + tag_width, middle, max(0, width - tag_width))
            return
        self.draw_text(painter, text, font, color(ink), x, middle, width)

    @staticmethod
    def draw_text(painter, text, font, ink, x, middle, width):
        metrics = QFontMetricsF(font)
        shown = metrics.elidedText(text, Qt.TextElideMode.ElideRight, width + 0.5)
        painter.setFont(font)
        painter.setPen(ink)
        painter.drawText(QPointF(x, middle + (metrics.ascent() - metrics.descent()) / 2), shown)


def distance(line, x, y):
    x1, y1, x2, y2 = line
    dx, dy = x2 - x1, y2 - y1
    length = dx * dx + dy * dy
    t = 0 if not length else max(0, min(1, ((x - x1) * dx + (y - y1) * dy) / length))
    return math.hypot(x - (x1 + t * dx), y - (y1 + t * dy))
