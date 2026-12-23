"""Small building blocks for the layout A window: labels, links, cards, tab strips, toast."""

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                               QVBoxLayout, QWidget)
import shiboken6

from .gui_a_style import ACCENT, BG, ERROR, MUTED, palette, sheet
from .gui_widgets import announce, restyle


def mouse_mark():
    """Draw a small native-resolution mouse mark for the app and tray."""
    image = QPixmap(64, 64)
    image.fill(Qt.GlobalColor.transparent)
    with QPainter(image) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(ACCENT))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(QRectF(11, 2, 42, 60), 21, 21)
        painter.setPen(QPen(QColor(BG), 5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(32, 13), QPointF(32, 23))
        painter.drawLine(QPointF(11, 32), QPointF(53, 32))
    return image


def battery_icon(level):
    """Keep the state legible at tab size. The adjacent text carries the exact percentage."""
    image = QPixmap(48, 48)
    image.fill(Qt.GlobalColor.transparent)
    ink = QColor(MUTED if level.stale or level.percent is None else ERROR if level.low else ACCENT)
    with QPainter(image) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(ink, 3))
        painter.drawRoundedRect(QRectF(2, 12, 38, 24), 4, 4)
        painter.fillRect(QRectF(43, 19, 4, 10), ink)
        if level.percent:
            painter.fillRect(QRectF(6, 16, max(2, 30 * level.percent / 100), 16), ink)
        elif level.percent is None:
            painter.drawLine(QPointF(13, 24), QPointF(29, 24))
    return QIcon(image)


class ElidedLabel(QLabel):
    """Keep the full plain text for assistive tools and elide it only while drawing."""
    def __init__(self):
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setProperty('muted', True)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            area = self.contentsRect()
            value = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, area.width())
            painter.setPen(self.palette().windowText().color())
            painter.drawText(area, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, value)


def text(value='', *, muted=False, small=False, heading=False, title=False, wrap=False, rich=False):
    label = QLabel(value)
    label.setTextFormat(Qt.TextFormat.RichText if rich else Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    for name, flag in (('muted', muted), ('small', small), ('heading', heading), ('title', title)):
        if flag:
            label.setProperty(name, True)
    return label


def labelled(layout, caption, widget, accessible_name, **style):
    """A caption followed by its control; screen readers announce both names."""
    label = text(caption, **style)
    label.setBuddy(widget)
    widget.setAccessibleName(accessible_name)
    layout.addWidget(label)
    layout.addWidget(widget)
    return label


def push(value, callback=None, *, small=False, primary=False, link=False):
    button = QPushButton(value)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    for name, flag in (('small', small), ('primary', primary), ('link', link)):
        if flag:
            button.setProperty(name, True)
    if link:
        button.setFlat(True)
    if callback is not None:
        button.clicked.connect(lambda _checked=False: callback())
    return button


class CardFrame(QFrame):
    title: QLabel | None = None


def card(title=None, subtitle=None):
    frame = CardFrame()
    frame.setObjectName('card')
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(16, 14, 16, 14)
    layout.setSpacing(8)
    if title:
        frame.title = text(title, heading=True)
        layout.addWidget(frame.title)
    if subtitle:
        layout.addWidget(text(subtitle, muted=True, small=True, wrap=True))
    return frame, layout


def check_window_layout(window, title, status):
    """Keep readiness, the requested input and the observation log visually distinct."""
    window.setPalette(palette())
    window.setStyleSheet(sheet())
    window.setWindowIcon(QIcon(mouse_mark()))
    layout = QVBoxLayout(window)
    layout.setContentsMargins(22, 18, 22, 18)
    layout.setSpacing(14)
    layout.addWidget(text(title, title=True))
    status.setWordWrap(True)
    status.setTextFormat(Qt.TextFormat.PlainText)
    status.setProperty('heading', True)
    status.setAccessibleName('Test status')
    layout.addWidget(status)
    return layout


def host():
    """An empty slot that a shared panel is moved into when its page is shown."""
    widget = QWidget()
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(0, 0, 0, 0)
    return widget


class Choice(QWidget):
    """Mutually exclusive buttons: top tabs, sub-tabs or a segmented switch."""
    changed = Signal(str)

    def __init__(self, items, *, kind='tab', parent=None, spacing=2):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(spacing if kind == 'tab' else 4)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons = {}
        for key, label in items:
            button = QPushButton(label)
            button.setCheckable(True)
            button.setProperty(kind, True)
            if key == 'hs':
                button.setProperty('hs', True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _checked=False, k=key: self.select(k, emit=True))
            self.group.addButton(button)
            layout.addWidget(button)
            self.buttons[key] = button
        self.current = items[0][0]
        self.buttons[self.current].setChecked(True)

    def select(self, key, *, emit=False):
        self.buttons[key].setChecked(True)
        changed = key != self.current
        self.current = key
        if emit and changed:
            self.changed.emit(key)


class LayerChoice(Choice):
    """Keep the user's layer choice independent of a momentary preview."""
    def __init__(self):
        super().__init__([('std', 'Standard'), ('hs', 'HyperShift')], kind='seg')
        self.manual_shifted = False
        self.held = False
        self.buttons['hs'].setToolTip('Hold the HyperShift button on this mouse to preview this layer.')

    @property
    def shifted(self):
        return self.held or self.manual_shifted

    def choose(self, shifted):
        # Opening a button from the profile map during a hold is temporary too.
        if not self.held:
            self.manual_shifted = shifted
        self.select('hs' if self.shifted else 'std')

    def set_held(self, held):
        self.held = held
        self.select('hs' if self.shifted else 'std')
        self.buttons['std'].setToolTip('Release HyperShift to change layers.' if held else '')

    def hold_hint(self):
        return 'HyperShift held' if self.manual_shifted else 'HyperShift held · Release to return to Standard'


class Toast(QFrame):
    """A short message near the bottom of the window, optionally with Undo.

    It goes after a few seconds, but not from under the pointer or the keyboard focus. An error stays
    until it is dismissed or the next message takes its place. Screen readers are told about each.
    When it goes while Undo or Dismiss has the keyboard focus, the focus returns to where it was before.
    """

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName('toast')
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 8, 14, 8)
        layout.setSpacing(8)
        self.message = text(wrap=True)
        layout.addWidget(self.message)
        self.dot = text('·', muted=True)
        layout.addWidget(self.dot)
        self.undo = push('Undo', self.run_undo, link=True)
        layout.addWidget(self.undo)
        self.dismiss = push('Dismiss', self.close_up, link=True)
        layout.addWidget(self.dismiss)
        self.callback = None
        self.came_from: QWidget | None = None
        if isinstance(application := QApplication.instance(), QApplication):
            application.focusChanged.connect(self.focus_changed)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.time_out)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.hide()

    def show_message(self, message, *, undo=None, error=False, timeout=8000):
        self.message.setText(message)
        self.callback = undo
        if (self.undo.hasFocus() and undo is None) or (self.dismiss.hasFocus() and not error):
            self.give_focus_back()
        self.dot.setVisible(undo is not None or error)
        self.undo.setVisible(undo is not None)
        self.dismiss.setVisible(error)
        restyle(self, error=error)
        self.adjustSize()
        self.place()
        self.show()
        self.raise_()
        if error:
            self.timer.stop()
        else:
            self.timer.start(timeout)
        announce(self, message, urgent=error)

    def focus_changed(self, old, new):
        if new is not None and self.isAncestorOf(new) and old is not None and not self.isAncestorOf(old):
            self.came_from = old

    def give_focus_back(self):
        before, self.came_from = self.came_from, None
        if before is not None and shiboken6.isValid(before) and before.isVisible() and before.isEnabled():
            before.setFocus(Qt.FocusReason.OtherFocusReason)

    def close_up(self):
        if self.undo.hasFocus() or self.dismiss.hasFocus():
            self.give_focus_back()
        self.hide()

    def time_out(self):
        focus = QApplication.focusWidget()
        if self.underMouse() or (focus is not None and self.isAncestorOf(focus)):
            self.timer.start()  # Someone is reading it or about to choose Undo.
        else:
            self.hide()

    def place(self):
        parent = self.parentWidget()
        if parent is None:
            return
        max_w = max(200, parent.width() - 32)
        self.setMaximumWidth(max_w)
        self.message.setMaximumWidth(max(120, max_w - 80))
        self.adjustSize()
        self.move(max(8, (parent.width() - self.width()) // 2), parent.height() - self.height() - 22)

    def run_undo(self):
        callback, self.callback = self.callback, None
        self.close_up()
        if callback is not None:
            callback()
