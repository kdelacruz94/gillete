"""The macro part of the action dialog: type or record chords, then edit them step by step."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QStyledItemDelegate,
    QTableWidgetItem, QVBoxLayout, QWidget,
)

from .gui_presets import MACRO_INSERT_ITEMS
from .gui_recording import RecordingDialog
from .gui_widgets import ask_name, button, ComboBox, empty_menu, literal, report, run_dialog, spin, Table
from .macro_library import MAX_NAME_LEN
from .model import RELATIVE_AXES, Action, ConfigurationError, Step, sequence
from .recorder import replace_delays
from .shortcuts import friendly_key, parse_key, parse_sequence

OPERATIONS = 'down', 'up', 'wait', 'relative'


class OperationDelegate(QStyledItemDelegate):
    """The Operation column. A cell gets its list when it is opened: one for each step of a long macro
    would hold the window for seconds."""

    def __init__(self, table, column):
        super().__init__(table)
        self.table = table
        table.setItemDelegateForColumn(column, self)
        self.closeEditor.connect(self.closed)  # After the table has closed it.

    def closed(self, *_editor):
        """The open list had the keyboard focus, so Qt does not know to give it back to the table."""
        table = self.table
        focused = table.window().focusWidget()
        if focused is None or table.isAncestorOf(focused):
            table.setFocus(Qt.FocusReason.OtherFocusReason)

    def displayText(self, value, _locale):
        return f'{value}  ▾'

    def createEditor(self, parent, _option, index):
        box = ComboBox(parent)
        box.setAccessibleName(f'Step {index.row() + 1} operation')
        box.addItems(OPERATIONS)
        box.activated.connect(lambda _choice: self.choose(box))
        QTimer.singleShot(0, box, box.showPopup)  # Not when the box is gone by then.
        return box

    def choose(self, box):
        self.commitData.emit(box)
        self.closeEditor.emit(box)


class MacroSteps(QWidget):
    """`compose` turns the steps into a whole macro action, with the dialog's playback settings."""

    replaced = Signal()       # The table now holds newly typed or recorded steps.
    chosen = Signal(object)   # A library macro was loaded: its playback settings apply too.
    failed = Signal(str)      # Something to show under the table; empty when it is resolved.

    def __init__(self, steps, *, compose, library: Any = None, parent=None):
        super().__init__(parent)
        self.compose, self.library = compose, library
        self.faulty: tuple[int, int] | None = None  # The cell read() refused.
        self.kept: list[tuple[str, ...]] = []  # The table when it last held steps that can be had again.
        self.saved: list[tuple[str, ...]] = []  # The table when it last held steps that are saved somewhere.
        self.built: list[tuple[str, ...]] = []  # The table as Build steps left it.
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        caption = QLabel("Separate chords with commas. Building steps, a recording and a saved macro replace the table.")
        caption.setWordWrap(True)
        layout.addWidget(caption)
        layout.addLayout(self.typing_row())
        layout.addLayout(self.timing_row())
        self.table = Table(0, 3)
        self.table.setAccessibleName('Macro steps')
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(Table.SelectionBehavior.SelectRows)
        self.table.setHorizontalHeaderLabels(["Operation", "Key / axis", "Delay (ms) / amount"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        OperationDelegate(self.table, 0)
        self.table.cellActivated.connect(self.table.open_cell)
        self.table.cellClicked.connect(lambda row, column: self.table.open_cell(row, column) if column == 0 else None)
        layout.addWidget(self.table)
        layout.addLayout(self.tools_row())
        self.note = QLabel()
        self.note.hide()
        layout.addWidget(self.note)
        self.failed.connect(lambda _message: self.note.hide())  # The next thing that is done here.
        self.load(steps)
        self.kept = self.saved = self.rows()

    # ---- Layout ----

    def typing_row(self):
        row = QHBoxLayout()
        self.typed = QLineEdit()
        self.typed.setAccessibleName('Chords to build into steps')
        self.typed.setPlaceholderText("Alt+H, O, A   or   Ctrl+B, Alt+S")
        row.addWidget(self.typed)
        self.build_button = button("Build steps", self.build, row)
        self.build_button.setEnabled(False)
        self.typed.textChanged.connect(lambda value: self.build_button.setEnabled(bool(value.strip())))
        button("Record…", self.record, row)
        return row

    def timing_row(self):
        row = QHBoxLayout()
        self.hold, self.gap = spin(40, 1, 60000), spin(100, 0, 3_600_000)
        for caption, widget in (('Key hold (ms)', self.hold), ('Between chords (ms)', self.gap)):
            label = QLabel(caption)
            label.setBuddy(widget)
            widget.setAccessibleName(caption)
            row.addWidget(label)
            row.addWidget(widget)
        return row

    def tools_row(self):
        row = QHBoxLayout()
        button("Add step", lambda: self.add(Step("wait", milliseconds=100)), row)
        insert = QMenu(self)
        for label, steps in MACRO_INSERT_ITEMS:
            insert.addAction(label, lambda _checked=False, chosen=steps: self.insert(chosen))
        row.addWidget(self.menu_button('Insert…', insert))
        button("Remove step", self.remove, row)
        button("Move up", lambda: self.move_step(-1), row)
        button("Move down", lambda: self.move_step(1), row)
        button('Replace delays…', self.retime, row)
        if self.library is not None:
            self.library_menu = QMenu(self)
            self.library_menu.aboutToShow.connect(self.fill_library_menu)
            row.addWidget(self.menu_button('Library…', self.library_menu))
        return row

    @staticmethod
    def menu_button(caption, menu):
        opener = QPushButton(caption)
        opener.setMenu(menu)
        return opener

    # ---- The table ----

    def count(self):
        return self.table.rowCount()

    def add(self, step, *, row: int | None = None):
        target = self.count() if row is None else max(0, min(row, self.count()))
        self.table.insertRow(target)
        self.show_step(target, step)

    def show_step(self, row, step):
        amount = step.milliseconds if step.kind == "wait" else step.value
        for column, value in enumerate((step.kind, friendly_key(step.key) if step.key else step.axis, str(amount))):
            self.table.setItem(row, column, QTableWidgetItem(value))

    def load(self, steps):
        self.table.setRowCount(0)
        self.table.setRowCount(len(steps))
        for row, step in enumerate(steps):
            self.show_step(row, step)

    def cell(self, row, column):
        item = self.table.item(row, column)
        return item.text().strip() if item is not None else ''

    def rows(self):
        """The text of every cell, also of one that is still being edited."""
        self.table.take_typing()
        return [tuple(self.cell(row, column) for column in range(3)) for row in range(self.count())]

    def unsaved(self):
        """Whether closing now would lose steps, or chords that were typed."""
        return bool(self.typed.text().strip()) or bool(self.count()) and self.rows() != self.saved

    def may_replace(self, what, *, building=False):
        """Ask before something is lost that was typed, recorded or edited here and is saved nowhere.
        Building again asks nothing: it takes the typed chords, and steps it built can be typed once more."""
        rows = self.rows()
        again = rows == self.kept or building and rows == self.built
        lost = [] if again or not rows else ['the steps in the table, which have changes that are not saved']
        if not building and self.typed.text().strip():
            lost.append('the chords you typed, which are not built into steps yet')
        if not lost:
            return True
        return QMessageBox.question(
            self, 'Replace the steps?', f'{what} replaces {", and ".join(lost)}.',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Yes

    def read(self) -> tuple[Step, ...]:
        """The steps as shown. Raises ValueError for a key or number that means nothing."""
        self.table.take_typing()
        steps = []
        self.faulty = None
        for row in range(self.count()):
            kind, name, amount = (self.cell(row, column) for column in range(3))
            try:
                if kind in {"down", "up"}:
                    steps.append(Step(kind, key=parse_key(name)))
                elif kind == "wait":
                    steps.append(Step(kind, milliseconds=self.whole(amount)))
                else:
                    Step(kind, axis=name)  # The axis first, so the right cell is named.
                    steps.append(Step(kind, axis=name, value=self.whole(amount)))
            except ValueError as error:
                about_name = kind in {"down", "up"} or kind == "relative" and name not in RELATIVE_AXES
                self.faulty = row, 1 if about_name else 2
                raise ConfigurationError(f'Step {row + 1}: {error}') from error
        return tuple(steps)

    @staticmethod
    def whole(amount):
        try:
            return int(amount)
        except ValueError as error:
            raise ConfigurationError('Enter a whole number in the last column') from error

    def field_to_correct(self):
        """The cell the last read() refused, or else where chords are typed."""
        if self.faulty is None or self.faulty[0] >= self.count():
            return self.typed
        self.table.setCurrentCell(*self.faulty)
        return self.table

    def remove(self):
        row = self.table.currentRow()
        if row >= 0:
            self.table.removeRow(row)

    def insert(self, steps):
        """Add ready-made steps after the selected one."""
        current = self.table.currentRow()
        start = current + 1 if current >= 0 else self.count()
        for offset, step in enumerate(steps):
            self.add(step, row=start + offset)
        if steps:
            self.table.selectRow(start + len(steps) - 1)
        self.failed.emit('')

    def move_step(self, direction):
        row = self.table.currentRow()
        target = row + direction
        if row < 0 or not 0 <= target < self.count():
            return
        for column in range(3):
            mine, theirs = self.table.takeItem(row, column), self.table.takeItem(target, column)
            self.table.setItem(row, column, theirs)
            self.table.setItem(target, column, mine)
        self.table.selectRow(target)

    def retime(self):
        value, accepted = QInputDialog.getInt(self, 'Replace macro delays',
                                             'Set every existing delay to (ms):', 100, 0, 3_600_000)
        if not accepted:
            return
        try:
            steps = self.read()
            if not any(step.kind == 'wait' for step in steps):
                raise ValueError('This macro has no delay steps. Use Add step to insert one.')
            for row, step in enumerate(replace_delays(steps, value)):
                if step.kind == 'wait':
                    self.table.setItem(row, 2, QTableWidgetItem(str(step.milliseconds)))
        except ValueError as error:
            self.failed.emit(str(error))
        else:
            self.failed.emit('')

    # ---- New steps from chords or a recording ----

    def build(self):
        try:
            action = sequence(*parse_sequence(self.typed.text()), press_ms=self.hold.value(), gap_ms=self.gap.value())
        except ValueError as error:
            self.failed.emit(str(error))
            self.typed.setFocus()
            return False
        if not self.may_replace('Build steps', building=True):
            return False
        self.replace(action.steps)
        self.built = self.rows()
        self.failed.emit('')
        return True

    def record(self):
        if not self.may_replace('A recording'):
            return
        dialog = RecordingDialog(self)
        if run_dialog(dialog) and dialog.action:
            self.replace(dialog.action.steps)

    def replace(self, steps):
        self.typed.clear()
        self.load(steps)
        self.replaced.emit()

    # ---- The shared library ----

    def fill_library_menu(self):
        empty_menu(self.library_menu)
        try:
            entries = self.library.read()
        except (OSError, ValueError) as error:
            self.library_menu.addAction(literal(f'Library error: {error}')).setEnabled(False)
            return
        if entries:
            saved = self.library_menu.addMenu('Load saved macro')
            for entry in entries.values():
                saved.addAction(literal(entry.name), lambda _checked=False, action=entry.action: self.use(action))
        else:
            self.library_menu.addAction('No saved library macros yet').setEnabled(False)
        self.library_menu.addSeparator()
        self.library_menu.addAction('Save current steps to library…', self.save_to_library)

    def use(self, action: Action):
        if not self.may_replace('A saved macro'):
            return
        self.typed.clear()
        self.load(action.steps)
        self.kept = self.saved = self.rows()
        self.chosen.emit(action)
        self.failed.emit('')

    def save_to_library(self):
        title = 'Save macro to library'
        try:
            macro = self.compose()
        except ValueError as error:
            self.failed.emit(str(error))
            return

        def save(name):
            try:
                entry = self.library.add(name, macro)
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, title, str(error))
                return False
            self.kept = self.saved = self.rows()
            self.failed.emit('')
            self.note.show()
            report(self.note, f'Saved “{entry.name}” to the macro library.')
            return True
        ask_name(self, title, 'Macro name:', MAX_NAME_LEN, save=save)
