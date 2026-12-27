"""Shared presentation for review dialogs. Filtering never changes a write plan."""

from PySide6.QtWidgets import QCheckBox, QDialogButtonBox, QSizePolicy, QVBoxLayout, QWidget

from .gui_a_style import scaled
from .gui_widgets import ScrollArea


def size_dialog(dialog, width, height):
    """The preferred size at the usual font, larger with a larger one, but within the work area and its decorations."""
    area = dialog.screen().availableGeometry()
    dialog.resize(min(scaled(width), area.width() - 32), min(scaled(height), area.height() - 56))


def review_page(dialog, name, width, height):
    """Two layouts: what there is to review, which scrolls when the screen is too small for it, and
    below that what always stays in sight, such as the buttons."""
    size_dialog(dialog, width, height)
    footer = QVBoxLayout(dialog)
    content = QWidget()
    footer.addWidget(ScrollArea(content, name), 1)
    page = QVBoxLayout(content)
    page.setContentsMargins(0, 0, 0, 0)
    return page, footer


def wrapping_caption(label):
    # Long unbroken profile names must wrap instead of widening a review.
    label.setWordWrap(True)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)


def review_table(table, name):
    table.setAccessibleName(name)
    table.keep_in_sight(4)
    table.setWordWrap(True)
    table.setAlternatingRowColors(True)
    table.verticalHeader().hide()
    table.fit_rows()
    table.setSelectionBehavior(table.SelectionBehavior.SelectRows)


def change_filter(layout, table, unchanged):
    toggle = QCheckBox('Show only changes and blocked assignments')
    toggle.setEnabled(0 < len(unchanged) < table.rowCount())

    def filter_rows(checked):
        for row in unchanged:
            table.setRowHidden(row, checked)
        table.measure_rows()  # A hidden row keeps the height it had.
        table.scrollToTop()

    toggle.toggled.connect(filter_rows)
    toggle.setChecked(toggle.isEnabled())
    layout.addWidget(toggle)
    layout.addWidget(table, 2)
    return toggle


def safe_default(buttons, action):
    """Enter in a review must never implicitly write to a device. Call it once the buttons are in the dialog."""
    action.setAutoDefault(False)
    action.setDefault(False)
    standard = QDialogButtonBox.StandardButton
    cancel = buttons.button(standard.Cancel) or buttons.button(standard.Close)
    cancel.setDefault(True)
