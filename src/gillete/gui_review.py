"""Shared presentation for review dialogs. Filtering never changes a write plan."""

from PySide6.QtWidgets import QCheckBox, QDialogButtonBox, QHeaderView, QSizePolicy


def size_dialog(dialog, width, height):
    """Keep the preferred size within the current work area, allowing for decorations."""
    area = dialog.screen().availableGeometry()
    dialog.resize(min(width, area.width() - 32), min(height, area.height() - 56))


def wrapping_caption(label):
    # Long unbroken profile names must wrap instead of widening a review.
    label.setWordWrap(True)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)


def review_table(table, name):
    table.setAccessibleName(name)
    table.setWordWrap(True)
    table.setAlternatingRowColors(True)
    table.verticalHeader().hide()
    table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    table.setSelectionBehavior(table.SelectionBehavior.SelectRows)


def change_filter(layout, table, unchanged):
    toggle = QCheckBox('Show only changes and blocked assignments')
    toggle.setEnabled(0 < len(unchanged) < table.rowCount())

    def filter_rows(checked):
        for row in unchanged:
            table.setRowHidden(row, checked)
        table.scrollToTop()

    toggle.toggled.connect(filter_rows)
    toggle.setChecked(toggle.isEnabled())
    layout.addWidget(toggle)
    layout.addWidget(table, 2)
    return toggle


def safe_default(buttons, action):
    """Enter in a review must never implicitly write to a device."""
    action.setAutoDefault(False)
    action.setDefault(False)
    standard = QDialogButtonBox.StandardButton
    cancel = buttons.button(standard.Cancel) or buttons.button(standard.Close)
    cancel.setDefault(True)
