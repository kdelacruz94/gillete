"""What the pages of the layout A window share."""

from __future__ import annotations


from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QVBoxLayout

from .gui_a_parts import text


def page_layout(widget, title):
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(24, 20, 24, 20)
    layout.setSpacing(12)
    layout.addWidget(text(title, title=True))
    return layout


def search_shortcuts(field):
    def focus():
        field.setFocus(Qt.FocusReason.ShortcutFocusReason)
        field.selectAll()

    find = QShortcut(QKeySequence.StandardKey.Find, field)
    find.activated.connect(focus)
    clear = QShortcut(QKeySequence('Esc'), field)
    clear.setContext(Qt.ShortcutContext.WidgetShortcut)
    clear.activated.connect(field.clear)
