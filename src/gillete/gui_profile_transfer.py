"""Review profile copies and optional program-rule activation before saving."""

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QHeaderView,
                              QLabel, QTableWidgetItem)

from .gui_review import review_page
from .gui_widgets import Table
from .mapping_view import MODEL_NAMES
from .model import CONTROL_NAMES
from .profile_transfer import shortened, visible

ALLOW_ACTIONS = 'Enable imported button actions'


class ImportPreview(QDialog):
    actions: Any

    def __init__(self, plan, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Import profiles — review')
        self.plan = plan
        layout, footer = review_page(self, 'What will be imported', 900, 690)
        profiles = 'profile' if len(plan.profiles) == 1 else 'profiles'
        rules = 'rule' if len(plan.rules) == 1 else 'rules'
        caption = QLabel(f'Import {len(plan.profiles)} {profiles} and {len(plan.rules)} program {rules}.\n'
                         'Existing profiles, defaults and manual selections are preserved. '
                         'Linked profile switches follow the imported copies.')
        caption.setWordWrap(True)
        layout.addWidget(caption)
        table = Table(0, 2)
        table.fit_rows()
        table.keep_in_sight(3)
        table.setAccessibleName('New local profiles')
        table.setHorizontalHeaderLabels(['Exported profile', 'New local profile'])
        table.setEditTriggers(table.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.setRowCount(len(plan.profiles))
        for row, (original, imported, identifier) in enumerate(plan.profiles):
            table.setItem(row, 0, QTableWidgetItem(visible(original)))
            table.setItem(row, 1, QTableWidgetItem(visible(imported) + (' (opens in editor)' if identifier == plan.root else '')))
        table.verticalHeader().hide()
        layout.addWidget(table, 1)
        self.add_actions(layout, plan.actions)
        self.rules = Table(0, 4)
        self.rules.fit_rows()
        self.rules.keep_in_sight(3)
        self.rules.setAccessibleName('Imported program rules')
        self.rules.setHorizontalHeaderLabels(['Profile', 'Program match', 'Mouse / priority', 'Exported state'])
        self.rules.setEditTriggers(self.rules.EditTrigger.NoEditTriggers)
        self.rules.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.rules.setRowCount(len(plan.rules))
        for row, rule in enumerate(plan.rules):
            match = '\n'.join(f'{name}: {shortened(visible(text))}' for name in ('app_class', 'title', 'executable')
                              if (text := getattr(rule, name)))
            for column, value in enumerate((visible(plan.base.profiles[rule.profile].name), match,
                                             f'{MODEL_NAMES.get(rule.model, "Both mice")} / {rule.priority}',
                                             'Enabled' if rule.enabled else 'Disabled')):
                self.rules.setItem(row, column, QTableWidgetItem(value))
        self.rules.setVisible(bool(plan.rules))
        self.rules.verticalHeader().hide()
        layout.addWidget(self.rules, 1)
        self.activate = QCheckBox('Keep enabled program rules active')
        self.activate.setEnabled(any(rule.enabled for rule in plan.rules))
        layout.addWidget(self.activate)
        note = QLabel('By default, imported rules are saved disabled. Turn them on later in the On column '
                      'of the Profiles page (Program profiles in the classic window).\n'
                      'Keeping them active can switch profiles immediately if a matching program is focused. '
                      'Existing rules take precedence when priorities tie.')
        note.setWordWrap(True)
        note.setVisible(bool(plan.rules))
        self.activate.setVisible(bool(plan.rules))
        layout.addWidget(note)
        if plan.existing_links:
            links = QLabel('Legacy profile-switch actions will use these existing local profiles: '
                           + ', '.join(map(visible, plan.existing_links)))
            links.setTextFormat(Qt.TextFormat.PlainText)
            links.setWordWrap(True)
            layout.addWidget(links)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton('Import locally', QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        footer.addWidget(buttons)

    def add_actions(self, layout, actions):
        """List imported actions that emit input; one unticked box enables them all."""
        self.actions_table = Table(0, 4)
        self.actions_table.fit_rows()
        self.actions_table.keep_in_sight(4)
        self.actions_table.setHorizontalHeaderLabels(['Profile', 'Layer', 'Button', 'Action'])
        self.actions_table.setEditTriggers(self.actions_table.EditTrigger.NoEditTriggers)
        # The room is for the action; the names need no more than their longest word.
        self.actions_table.horizontalHeader().setDefaultSectionSize(self.fontMetrics().horizontalAdvance('HyperShift') * 3 // 2)
        self.actions_table.horizontalHeader().setStretchLastSection(True)
        self.actions_table.setAccessibleName('Imported button actions')
        self.actions_table.verticalHeader().hide()
        self.actions_table.setRowCount(len(actions))
        for row, entry in enumerate(actions):
            label = ('Check first: ' if entry.highlighted else '') + entry.label
            for column, value in enumerate((visible(entry.profile), entry.layer, CONTROL_NAMES.get(entry.control, entry.control), label)):
                item = QTableWidgetItem(value)
                item.setTextAlignment(Qt.AlignmentFlag.AlignTop)  # Beside the start of a long command.
                if entry.highlighted:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                    item.setToolTip('This action launches a program, runs a macro or sends a power or system key.')
                self.actions_table.setItem(row, column, item)
        risk = QLabel('Enabled actions can type, scroll, run macros, launch programs and change mouse settings.')
        risk.setWordWrap(True)
        self.allow_actions = QCheckBox(ALLOW_ACTIONS)
        self.allow_actions.setEnabled(not self.plan.activation_issue)
        self.actions_caption = QLabel()
        self.actions_caption.setTextFormat(Qt.TextFormat.PlainText)
        self.actions_caption.setWordWrap(True)
        self.allow_actions.toggled.connect(lambda _: self.update_actions_caption())
        self.update_actions_caption()
        for widget in (self.actions_caption, self.actions_table, risk, self.allow_actions):
            widget.setVisible(bool(actions))
            layout.addWidget(widget, 3 if widget is self.actions_table else 0)

    def update_actions_caption(self):
        count = self.actions_table.rowCount()
        noun = 'button action' + ('' if count == 1 else 's')
        if self.plan.activation_issue:
            self.actions_caption.setText(f'{count} imported {noun} will be saved disabled. '
                                         + self.plan.activation_issue)
            return
        self.actions_caption.setText(f'{count} imported {noun} will be imported as they are.'
                                     if self.allow_actions.isChecked() else
                                     f'{count} imported {noun} will be saved disabled. '
                                     'Tick the box below to keep them.')
