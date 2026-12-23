"""Macros page: assign a macro, the saved library, and every button that plays one."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QGridLayout,
                               QHBoxLayout, QHeaderView, QLineEdit, QMessageBox,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from .gui_a_library import LibraryCard
from .gui_a_pages import page_layout, search_shortcuts
from .gui_a_parts import card, push, text
from .gui_a_style import scaled
from .hypershift import resolve_action
from .mapping_labels import macro_summary, macro_uses, set_override
from .mapping_view import MODEL_NAMES
from .model import CONTROL_NAMES, MODELS
from .photo_layout import groups
from .gui_widgets import ComboBox, plain, ScrollArea, Table


class MacrosPage(QWidget):
    """Reusable named macro library plus every button currently playing a macro."""
    editor_window: Any

    def __init__(self, window):
        super().__init__()
        self.editor_window = window
        self.uses = []
        inner = QWidget()
        layout = page_layout(inner, 'Macros')
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(ScrollArea(inner, 'Macros page'))
        setup, body = card('Assign a macro', 'Play a sequence of keys and pauses with one button. '
                           'This changes only the selected mouse and layer.')
        fields = QGridLayout()
        self.mouse, self.profile, self.layer, self.button = (ComboBox() for _ in range(4))
        for column, (caption, picker) in enumerate((('Mouse', self.mouse), ('Profile', self.profile),
                                                   ('Layer', self.layer), ('Button', self.button))):
            label = text(caption, muted=True, small=True)
            label.setBuddy(picker)
            picker.setAccessibleName(caption)
            picker.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            fields.addWidget(label, 0, column)
            fields.addWidget(picker, 1, column)
            fields.setColumnStretch(column, 2 if picker is self.layer else 3)
        for model in MODELS:
            self.mouse.addItem(MODEL_NAMES[model], model)
        self.layer.addItem('Standard', False)
        self.layer.addItem('HyperShift', True)
        self.assign = push('Edit sequence…', self.edit_sequence, primary=True)
        fields.addWidget(self.assign, 1, 4)
        body.addLayout(fields)
        self.current = text(muted=True, small=True, wrap=True)
        body.addWidget(self.current)
        layout.addWidget(setup)

        self.library = LibraryCard(self.editor_window)
        self.library.assigned.connect(self.assign_from_library)
        layout.addWidget(self.library)

        search_row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        search_shortcuts(self.search)
        self.search.setPlaceholderText('Filter by profile, mouse, button or sequence')
        self.search.setAccessibleName('Filter assigned macros')
        self.search.textChanged.connect(self.filter_macros)
        search_row.addWidget(self.search, 1)
        self.save_assigned_button = push('Save selected to library…', self.save_selected_to_library, small=True)
        search_row.addWidget(self.save_assigned_button)
        layout.addLayout(search_row)
        self.table = Table(0, 6)
        self.table.setAccessibleName('Assigned macros')
        self.table.setAlternatingRowColors(True)
        self.table.cellActivated.connect(lambda row, _column: self.editor_window.edit_macro(self.uses[row]))
        self.table.currentCellChanged.connect(lambda *_: self.update_buttons())
        self.table.setHorizontalHeaderLabels(['Profile', 'Mouse', 'Button', 'Layer', 'Macro', ''])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, scaled(145))
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(5, scaled(80))
        row_height = max(36, self.fontMetrics().height() + 12)
        self.table.verticalHeader().setDefaultSectionSize(row_height)
        self.table.setMinimumHeight(4 * row_height)  # The page scrolls before the list gets smaller than this.
        layout.addWidget(self.table, 1)
        self.empty = text(muted=True, wrap=True)
        layout.addWidget(self.empty, 1, Qt.AlignmentFlag.AlignTop)
        self.mouse.currentIndexChanged.connect(self.load_buttons)
        for picker in (self.button, self.layer, self.profile):
            picker.currentIndexChanged.connect(self.show_assignment)
        self.load_buttons()

    def start_from(self, tab):
        self.mouse.setCurrentIndex(self.mouse.findData(tab.model))
        self.profile.setCurrentIndex(self.profile.findData(tab.profile_id()))
        self.layer.setCurrentIndex(int(tab.customize.layer.manual_shifted))
        self.button.setCurrentIndex(0)

    def load_buttons(self):
        model = self.mouse.currentData()
        self.button.clear()
        self.profile.setCurrentIndex(self.profile.findData(self.editor_window.mice[model].profile_id()))
        self.button.addItem('Choose a button…', None)
        for _, controls in groups(model):
            for control in controls:
                self.button.addItem(CONTROL_NAMES[control], control)

    def show_assignment(self):
        control = self.button.currentData()
        profile = self.editor_window.config.profiles.get(self.profile.currentData())
        self.profile.setToolTip(plain(profile.name) if profile else '')
        if control is None or profile is None:
            self.assign.setEnabled(False)
            self.current.setText('Choose a button to see its current assignment before editing.')
            self.update_buttons()
            return
        self.assign.setEnabled(True)
        labels = self.editor_window.labels(profile, self.mouse.currentData())
        action = labels[control][int(self.layer.currentData())]
        self.current.setText(f'Current assignment · {action.value}')
        self.update_buttons()

    def edit_sequence(self):
        self.editor_window.edit_control(self.mouse.currentData(), self.button.currentData(), self.layer.currentData(),
                                 self.profile.currentData(), start_macro=True)

    def update_buttons(self):
        chosen = self.button.currentData() is not None and self.profile.currentData() in self.editor_window.config.profiles
        self.library.set_button_chosen(chosen)
        self.save_assigned_button.setEnabled(self.selected_use() is not None)

    def selected_use(self):
        """The macro assignment selected in the table, unless the filter hides it."""
        row = self.table.currentRow()
        return self.uses[row] if 0 <= row < len(self.uses) and not self.table.isRowHidden(row) else None

    def assign_from_library(self, entry):
        control = self.button.currentData()
        profile_id = self.profile.currentData()
        model = self.mouse.currentData()
        shifted = bool(self.layer.currentData())
        if control is None or profile_id not in self.editor_window.config.profiles:
            return
        profile = self.editor_window.config.profiles[profile_id]
        normal = resolve_action(profile, model, control, stored=self.editor_window.stored(model))
        if shifted and normal is not None and normal.kind == 'hypershift':
            QMessageBox.information(self, 'HyperShift button',
                                    'This button turns on HyperShift, so it does the same on both layers. '
                                    'Choose the Standard layer or another button.')
            return
        self.editor_window.change_profile(profile_id, lambda p: set_override(p, model, control, shifted, entry.action),
                                   f'{CONTROL_NAMES[control]} → {entry.name}', models=(model,),
                                   same=f'{CONTROL_NAMES[control]} already plays {entry.name}')

    def save_selected_to_library(self):
        use = self.selected_use()
        if use is not None:
            self.library.add(use.action, 'Save macro to library', f'{CONTROL_NAMES[use.control]} macro')

    def refresh(self):
        config = self.editor_window.config
        selected = self.profile.currentData() or self.editor_window.mice[self.mouse.currentData()].profile_id()
        self.profile.blockSignals(True)
        self.profile.clear()
        for profile in config.profiles.values():
            self.profile.addItem(profile.name, profile.id)
        self.profile.setCurrentIndex(max(0, self.profile.findData(selected)))
        self.profile.blockSignals(False)
        self.show_assignment()
        self.library.refresh()
        focused = next((self.uses[row] for row in range(self.table.rowCount())
                        if self.table.cellWidget(row, 5) is self.editor_window.focusWidget()), None)
        chosen = self.selected_use()
        self.uses = macro_uses(config)
        self.table.setRowCount(len(self.uses))
        for row, use in enumerate(self.uses):
            cells = (config.profiles[use.profile].name, use.where, CONTROL_NAMES[use.control],
                     'HyperShift' if use.shifted else 'Standard', macro_summary(use.action))
            if self.table.cellWidget(row, 5) is None:
                self.table.setCellWidget(row, 5, push('Edit', lambda at=row: self.editor_window.edit_macro(self.uses[at]), small=True))
            self.table.cellWidget(row, 5).setAccessibleName(f'Edit {cells[2]}, {cells[3]} layer, {cells[0]}, {cells[1]}')
            for column, value in enumerate(cells):
                item = QTableWidgetItem(value)
                item.setToolTip(plain(value))
                self.table.setItem(row, column, item)
        self.search.setVisible(bool(self.uses))
        self.save_assigned_button.setVisible(bool(self.uses))
        if not self.uses:
            self.search.clear()
        # The selection and the keyboard stay on the macro they were on, also when that is in another row now.
        if chosen is not None and (row := self.row_of(chosen)) != self.table.currentRow():
            self.table.setCurrentCell(row, max(0, self.table.currentColumn()))
        self.filter_macros()
        self.update_buttons()
        if focused is not None and self.uses:
            row = self.row_of(focused)
            (self.table if row < 0 else self.table.cellWidget(row, 5)).setFocus()

    def row_of(self, use):
        """The row that shows this assignment now, or -1: it was removed."""
        return next((row for row, shown in enumerate(self.uses) if shown.place == use.place), -1)

    def filter_macros(self):
        terms = self.search.text().casefold().split()
        visible = 0
        for row in range(len(self.uses)):
            values = ' '.join(
                item.text() for column in range(5)
                if (item := self.table.item(row, column)) is not None
            ).casefold()
            match = all(term in values for term in terms)
            self.table.setRowHidden(row, not match)
            visible += match
        self.empty.setText('No matching macros. Clear the filter to show all assignments.' if self.uses else
                           'No macros assigned yet. Saved macros from all profiles will appear here.')
        self.empty.setVisible(not visible)
        self.table.setVisible(bool(visible))
        self.update_buttons()
