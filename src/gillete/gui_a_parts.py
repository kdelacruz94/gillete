"""Small building blocks for the layout A window: labels, links, cards, tab strips, toast."""

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QButtonGroup, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                               QVBoxLayout, QWidget)


def restyle(widget, **properties):
    for name, value in properties.items():
        widget.setProperty(name, value)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def text(value='', *, muted=False, small=False, heading=False, title=False, wrap=False, rich=False):
    label = QLabel(value)
    label.setTextFormat(Qt.TextFormat.RichText if rich else Qt.TextFormat.PlainText)
    label.setWordWrap(wrap)
    for name, flag in (('muted', muted), ('small', small), ('heading', heading), ('title', title)):
        if flag:
            label.setProperty(name, True)
    return label


def push(value, callback=None, *, small=False, primary=False, link=False):
    button = QPushButton(value)
    for name, flag in (('small', small), ('primary', primary), ('link', link)):
        if flag:
            button.setProperty(name, True)
    if link:
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setFlat(True)
    if callback is not None:
        button.clicked.connect(lambda _checked=False: callback())
    return button


def card(title=None, subtitle=None):
    frame = QFrame()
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
        layout.setSpacing(spacing if kind == 'tab' else 0)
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


class Toast(QFrame):
    """A short message near the bottom of the window, optionally with Undo."""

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
        self.undo = push('Undo', link=True)
        layout.addWidget(self.undo)
        self.callback = None
        self.undo.clicked.connect(self.run_undo)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.hide)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.hide()

    def show_message(self, message, undo=None, timeout=8000):
        self.message.setText(message)
        self.callback = undo
        self.dot.setVisible(undo is not None)
        self.undo.setVisible(undo is not None)
        self.adjustSize()
        self.place()
        self.show()
        self.raise_()
        self.timer.start(timeout)

    def place(self):
        parent = self.parentWidget()
        max_w = max(200, parent.width() - 32)
        self.setMaximumWidth(max_w)
        self.message.setMaximumWidth(max(120, max_w - 80))
        self.adjustSize()
        self.move(max(8, (parent.width() - self.width()) // 2), parent.height() - self.height() - 22)

    def run_undo(self):
        callback, self.callback = self.callback, None
        self.hide()
        if callback is not None:
            callback()
