"""The window rules being edited: their table, and settling a draft against rules saved elsewhere."""

from __future__ import annotations

from copy import deepcopy
from typing import cast

from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QHeaderView, QMessageBox, QTableWidgetItem)

from .gui_a_style import scaled
from .gui_widgets import ComboBox, Table
from .model import ConfigurationError, MODELS
from .photo_layout import SHORT_MODEL
from .profiles import MAX_PRIORITY, Rule

RELOADED = 'Profiles changed elsewhere and were reloaded; make the change again if you still want it.'
RULES_CHANGED = 'The saved rules changed. Replace them with your draft, or use the saved rules?'


class ChangedElsewhere(ConfigurationError):
    """An edit was not saved: what it changes was saved elsewhere since the user saw it."""
    def __init__(self):
        super().__init__(RELOADED)


class RulesTable(Table):
    """Every window rule as an editable row, and the rules this draft started from (`loaded`).

    `profiles` returns the profiles a rule can choose, by identifier. `show_only` narrows the table to
    one profile's rules; the others stay in the draft.
    """
    COLUMNS = ('Profile', 'App class', 'Window title', 'Program', 'Mouse', 'Priority', 'On')
    HINTS = ('Profile used on a match', 'Application ID, such as firefox', 'Use * for any text and ? for one character',
             'Executable path or pattern', 'Apply to both mice or just one',
             f'Higher values win, from {-MAX_PRIORITY} to {MAX_PRIORITY}', 'Enable this rule')

    changed = Signal()  # The draft may differ now.
    moved = Signal()    # A rule was given to another profile.

    def __init__(self, profiles):
        super().__init__(0, len(self.COLUMNS))
        self.profiles = profiles
        self.loaded: list[Rule] = []
        self.invalid_cell = None
        self.offered: list[tuple[str, str]] = []  # The profiles at the last refresh_profiles().
        self.setAccessibleName('Program rules')
        self.setHorizontalHeaderLabels(self.COLUMNS)
        for column, hint in enumerate(self.HINTS):
            cast(QTableWidgetItem, self.horizontalHeaderItem(column)).setToolTip(hint)
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for column, width in ((4, 112), (5, 88), (6, 46)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            self.setColumnWidth(column, scaled(width))
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(max(34, self.fontMetrics().height() + 12))
        self.setSelectionBehavior(Table.SelectionBehavior.SelectRows)
        self.itemChanged.connect(lambda _item: self.changed.emit())
        self.cellActivated.connect(self.open_cell)

    # ---- rows --------------------------------------------------------------------------------
    def add_rule(self, rule: Rule | None = None, profile=None):
        """Add a row for a rule, or an empty one for this profile. Returns its number."""
        row = self.rowCount()
        with QSignalBlocker(self):  # No change notices for a half-built row.
            self.insertRow(row)
            owner = ComboBox()
            owner.setAccessibleName('Rule profile')
            for item in self.profiles().values():
                owner.addItem(item.name, item.id)
            owner.setCurrentIndex(max(owner.findData(rule.profile if rule else profile), 0))
            self.setCellWidget(row, 0, owner)
            for column, field in ((1, 'app_class'), (2, 'title'), (3, 'executable')):
                self.setItem(row, column, QTableWidgetItem(getattr(rule, field) if rule else ''))
            mouse = ComboBox()
            mouse.setAccessibleName('Rule mouse')
            mouse.addItem('Both', '')
            for model in MODELS:
                mouse.addItem(SHORT_MODEL[model], model)
            mouse.setCurrentIndex(max(mouse.findData(rule.model if rule else ''), 0))
            self.setCellWidget(row, 4, mouse)
            self.setItem(row, 5, QTableWidgetItem(str(rule.priority if rule else 0)))
            enabled = QCheckBox()
            enabled.setAccessibleName('Use this window rule')
            enabled.setChecked(rule.enabled if rule else True)
            self.setCellWidget(row, 6, enabled)
        for signal in (owner.currentIndexChanged, mouse.currentIndexChanged, enabled.toggled):
            signal.connect(lambda *_: self.changed.emit())
        owner.activated.connect(lambda _: self.moved.emit())
        self.changed.emit()
        return row

    def add_rules(self, rules):
        """Add a row for each rule, with one change notice for all of them."""
        with QSignalBlocker(self):
            for rule in rules:
                self.add_rule(rule)
        self.changed.emit()

    def load(self, rules):
        """Show saved rules; they are what the draft is compared with from here on."""
        if rules == self.loaded and not self.dirty():
            return  # Shown already. Making a thousand rows takes a second or two.
        self.setRowCount(0)
        self.loaded = list(rules)
        self.add_rules(rules)

    def refresh_profiles(self):
        """Offer the profiles as they are now, keeping every unsaved edit."""
        profiles = self.profiles()
        offered = [(profile.id, profile.name) for profile in profiles.values()]
        if offered == self.offered:
            return
        self.offered = offered
        for row in range(self.rowCount()):
            choice = self.owner_box(row)
            identifier = choice.currentData()
            with QSignalBlocker(choice):
                choice.clear()
                for profile in profiles.values():
                    choice.addItem(profile.name, profile.id)
                if identifier not in profiles:
                    choice.addItem('Missing profile', identifier)
                choice.setCurrentIndex(choice.findData(identifier))

    def show_only(self, identifier):
        """Show one profile's rules, and any whose profile was deleted elsewhere so it can be reassigned."""
        missing = False
        for row in range(self.rowCount()):
            owner = self.owner(row)
            orphan = owner not in self.profiles()
            missing |= orphan
            self.setRowHidden(row, owner != identifier and not orphan)
        self.setColumnHidden(0, not missing)

    def fit(self):
        """Be as tall as the rows shown, up to five, and hidden without any."""
        rows = len(self.visible_rows())
        self.setVisible(rows > 0)
        self.setFixedHeight(self.horizontalHeader().height() + 6 + self.verticalHeader().defaultSectionSize() * min(max(rows, 1), 5))

    def visible_rows(self):
        return [row for row in range(self.rowCount()) if not self.isRowHidden(row)]

    # ---- the draft ---------------------------------------------------------------------------
    def owner_box(self, row) -> QComboBox:
        return cast(QComboBox, self.cellWidget(row, 0))

    def owner(self, row):
        """The identifier of the profile a row's rule chooses; the row itself may not be valid yet."""
        return self.owner_box(row).currentData()

    def text(self, row, column):
        item = self.item(row, column)
        return item.text() if item is not None else ''

    def rules(self) -> list[Rule]:
        """The table as rules. Raises ConfigurationError for the first row that is not one."""
        self.invalid_cell = None
        result = []
        for row in range(self.rowCount()):
            patterns = [self.text(row, column) for column in (1, 2, 3)]
            column = 5
            try:
                priority = self.priority(row)
                column = 1 + max(range(3), key=lambda index: len(patterns[index]))  # Empty, or too long.
                result.append(Rule(self.owner(row), *patterns, cast(QComboBox, self.cellWidget(row, 4)).currentData(), priority,
                                   cast(QCheckBox, self.cellWidget(row, 6)).isChecked()))
            except ValueError as error:
                self.invalid_cell = row, column
                number = [self.owner(other) for other in range(row + 1)].count(self.owner(row))
                raise ConfigurationError(f'{self.owner_box(row).currentText()} · Rule {number}: {error}') from error
        return result

    def priority(self, row) -> int:
        try:
            value = int(self.text(row, 5))
        except ValueError:
            value = None
        if value is None or not -MAX_PRIORITY <= value <= MAX_PRIORITY:
            raise ConfigurationError(f'Enter a whole number from {-MAX_PRIORITY} to {MAX_PRIORITY} for priority.')
        return value

    def draft(self) -> list[Rule] | None:
        """The table as rules, or None while a row is not valid."""
        try:
            return self.rules()
        except ValueError:
            return None

    def dirty(self):
        """Whether the draft differs from the saved rules; one that is not valid yet does."""
        return self.draft() != self.loaded


def settle_rules(parent, store, fresh, draft, loaded, saving=False):
    """Settle a window's rule draft once its profiles were reloaded from disk.

    draft is the rule table (None while a row is not valid) and loaded the rules it was loaded with.
    Returns (config, keep, saved): the configuration the window now uses, whether the table keeps
    the draft rather than showing config.rules, and whether the draft was saved over the saved rules.
    A draft that equals loaded is not an edit; one started from the rules still saved needs no
    choice. saving says the draft itself was being saved, so it is saved over the reloaded profiles.
    """
    if draft == loaded:
        return fresh, False, False
    if fresh.rules == loaded and not saving:
        return fresh, True, False
    if fresh.rules != loaded:
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle('Window rules changed')
        box.setText(RULES_CHANGED)
        replace = box.addButton('Replace', QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(box.addButton('Use saved', QMessageBox.ButtonRole.RejectRole))
        box.exec()
        fresh = parent.saved_profiles()  # Something else may have been saved while the question was open, such as a pin.
        if box.clickedButton() is not replace:
            return fresh, False, False
    if draft is None:
        return fresh, True, False  # Replace with a row still to fix: it stays for the next save.
    candidate = deepcopy(fresh)
    candidate.rules = draft
    try:
        store.save(candidate, expected_revision=fresh.revision, lock_timeout=2.0)
    except (ValueError, OSError) as error:
        QMessageBox.warning(parent, 'Cannot save rules', str(error))
        return fresh, True, False
    return candidate, True, True
