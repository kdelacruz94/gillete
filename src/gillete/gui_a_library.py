"""The saved macro library on the Macros page: name a macro once, then assign it anywhere."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QListWidget, QListWidgetItem, QMessageBox, QWidget

from .gui_a_parts import card, push, text
from .gui_action_dialog import ActionDialog
from .gui_widgets import ask_name, plain, run_dialog
from .macro_library import MAX_NAME_LEN
from .mapping_labels import macro_summary
from .model import Action, ConfigurationError


class LibraryCard(QWidget):
    """Lists the library and edits it. The page decides what "assign" applies to."""

    editor_window: Any
    assigned = Signal(object)  # The library entry to put on the button chosen on the page.

    def __init__(self, window):
        super().__init__()
        self.editor_window = window
        self.entries = {}
        self.has_button = False
        self.frame, body = card('Saved macro library',
                                'Reusable named macros. Edit once or assign any saved macro to the button chosen above.')
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self.frame)
        self.list = QListWidget()
        self.list.setAccessibleName('Saved macro library')
        self.list.setMaximumHeight(130)
        self.list.itemDoubleClicked.connect(lambda _item: self.edit())
        self.list.currentItemChanged.connect(lambda *_: self.update_buttons())
        body.addWidget(self.list)
        self.problem = text(wrap=True)
        self.problem.setProperty('warning', True)
        body.addWidget(self.problem)
        tools = QHBoxLayout()
        tools.setSpacing(8)
        self.new_button = push('+ New macro…', self.new, small=True)
        self.edit_button = push('Edit…', self.edit, small=True)
        self.rename_button = push('Rename', self.rename, small=True)
        self.duplicate_button = push('Duplicate', self.duplicate, small=True)
        self.delete_button = push('Delete', self.delete, small=True)
        self.assign_button = push('Assign to chosen button', self.assign, primary=True, small=True)
        for button in (self.new_button, self.edit_button, self.rename_button, self.duplicate_button, self.delete_button):
            tools.addWidget(button)
        tools.addStretch(1)
        tools.addWidget(self.assign_button)
        body.addLayout(tools)
        self.refresh()

    # ---- What is shown ----

    def selected(self):
        item = self.list.currentItem()
        return self.entries.get(item.data(Qt.ItemDataRole.UserRole)) if item is not None else None

    def refresh(self, select: str | None = None):
        current = self.selected()
        select = select or (current.id if current else None)
        try:
            self.entries = self.editor_window.macro_library.read()
        except (OSError, ValueError) as error:
            # Never show an unreadable library as an empty one: its macros are still in the file.
            self.entries = {}
            self.problem.setText(f'Saved macros cannot be shown. {error}')
        else:
            self.problem.setText('')
        self.problem.setVisible(bool(self.problem.text()))
        self.list.blockSignals(True)
        self.list.clear()
        for entry in self.entries.values():
            summary = macro_summary(entry.action)
            item = QListWidgetItem(f'{entry.name}   ·   {summary}')
            item.setData(Qt.ItemDataRole.UserRole, entry.id)
            item.setToolTip(plain(f'{entry.name}\n{summary}'))
            self.list.addItem(item)
            if entry.id == select:
                self.list.setCurrentItem(item)
        self.list.blockSignals(False)
        self.update_buttons()

    def set_button_chosen(self, chosen: bool):
        self.has_button = chosen
        self.update_buttons()

    def update_buttons(self):
        selected = self.selected() is not None
        for button in (self.edit_button, self.rename_button, self.duplicate_button, self.delete_button):
            button.setEnabled(selected)
        self.assign_button.setEnabled(selected and self.has_button)

    # ---- Changing the library ----

    def change(self, problem, operation):
        """Run one change to the file. Returns its result, or None after showing why it failed."""
        try:
            result = operation(self.editor_window.macro_library)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, problem, str(error))
            return None
        self.refresh(getattr(result, 'id', None))
        return result

    def ask_name(self, title, current='', save=None):
        return ask_name(self, title, 'Macro name:', MAX_NAME_LEN, current, save)

    def edit_macro(self, action, title, save):
        """Edit a macro and keep it with save(library, action). Returns the saved entry, or None."""
        entry = None

        def commit(edited):
            nonlocal entry
            if edited.kind != 'macro':
                raise ConfigurationError('The library keeps macros. Choose Macro sequence (or Type text snippet).')
            try:
                entry = save(self.editor_window.macro_library, edited)
            except OSError as error:
                raise ConfigurationError(str(error)) from error
        dialog = ActionDialog(action, self.editor_window.config.profiles, self)
        dialog.setWindowTitle(title)
        dialog.commit = commit
        if action.kind != 'macro':
            dialog.kind.setCurrentIndex(dialog.kind.findData('macro'))
            dialog.playback.setCurrentIndex(dialog.playback.findData('once'))
        run_dialog(dialog)
        if entry is not None:
            self.refresh(entry.id)
        return entry

    def add(self, action, title, suggestion=''):
        """Save an action from elsewhere, such as a macro already on a button."""
        def save(name):
            entry = self.change('Cannot save macro', lambda library: library.add(name, action))
            if entry is not None:
                self.editor_window.say(f'Saved “{entry.name}” to macro library')
            return entry
        self.ask_name(title, suggestion, save)

    def new(self):
        name = self.ask_name('New library macro')
        if name and (entry := self.edit_macro(Action(), f'New library macro · {name}',
                                              lambda library, action: library.add(name, action))):
            self.editor_window.say(f'Saved macro “{entry.name}” to library')

    def edit(self):
        entry = self.selected()
        if entry and self.edit_macro(entry.action, f'Edit library macro · {entry.name}',
                                     lambda library, action: library.update(entry.id, action=action)):
            self.editor_window.say(f'Updated library macro “{entry.name}”')

    def rename(self):
        entry = self.selected()

        def save(name):
            if self.change('Cannot rename macro', lambda library: library.update(entry.id, name=name)):
                self.editor_window.say(f'Renamed library macro to “{name}”')
                return True
            self.refresh(entry.id)
            return entry.id not in self.entries  # Deleted elsewhere: there is nothing left to rename.
        if entry is not None:
            self.ask_name('Rename library macro', entry.name, save)

    def duplicate(self):
        entry = self.selected()
        if entry and (copy := self.change('Cannot duplicate macro', lambda library: library.duplicate(entry.id))):
            self.editor_window.say(f'Duplicated macro as “{copy.name}”')

    def delete(self):
        entry, buttons = self.selected(), QMessageBox.StandardButton
        if entry and QMessageBox.question(self, 'Delete library macro', plain(f'Delete “{entry.name}” from the library?'),
                                          buttons.Yes | buttons.No, buttons.No) == buttons.Yes:
            if self.change('Cannot delete macro', lambda library: library.delete(entry.id)) is not None:
                self.editor_window.say(f'Deleted library macro “{entry.name}”')

    def assign(self):
        entry = self.selected()
        if entry is not None:
            self.assigned.emit(entry)
