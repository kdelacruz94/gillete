"""Review profile copies and optional program-rule activation before saving."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QHeaderView,
                              QLabel, QTableWidgetItem, QVBoxLayout)

from .gui_diagnostics import DetailsTable
from .mapping_view import MODEL_NAMES
from .photo_layout import NAMES

ALLOW_ACTIONS = ('Enable the imported button actions (they can type keys, scroll, run macros, '
                 'launch programs and change mouse settings)')


class ImportPreview(QDialog):
    def __init__(self, plan, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Import profiles — review')
        self.resize(820, 540)
        self.plan = plan
        layout = QVBoxLayout(self)
        caption = QLabel(f'Import {len(plan.profiles)} profile(s) and {len(plan.rules)} program rule(s).\n'
                         'Existing profiles, defaults and manual selections are preserved. '
                         'Linked profile switches follow the imported copies.')
        caption.setWordWrap(True)
        layout.addWidget(caption)
        table = DetailsTable(2)
        table.setHorizontalHeaderLabels(['Exported profile', 'New local profile'])
        table.setEditTriggers(table.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.setRowCount(len(plan.profiles))
        for row, (original, imported, identifier) in enumerate(plan.profiles):
            table.setItem(row, 0, QTableWidgetItem(original))
            table.setItem(row, 1, QTableWidgetItem(imported + (' (opens in editor)' if identifier == plan.root else '')))
        layout.addWidget(table)
        self.add_actions(layout, plan.actions)
        self.rules = DetailsTable(4)
        self.rules.setHorizontalHeaderLabels(['Profile', 'Program match', 'Mouse / priority', 'Exported state'])
        self.rules.setEditTriggers(self.rules.EditTrigger.NoEditTriggers)
        self.rules.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.rules.setRowCount(len(plan.rules))
        for row, rule in enumerate(plan.rules):
            match = '\n'.join(f'{name}: {getattr(rule, name)}' for name in ('app_class', 'title', 'executable') if getattr(rule, name))
            for column, value in enumerate((plan.base.profiles[rule.profile].name, match,
                                             f'{MODEL_NAMES.get(rule.model, "Both mice")} / {rule.priority}',
                                             'Enabled' if rule.enabled else 'Disabled')):
                self.rules.setItem(row, column, QTableWidgetItem(value))
        self.rules.setVisible(bool(plan.rules))
        layout.addWidget(self.rules)
        self.activate = QCheckBox('Keep enabled program rules active')
        self.activate.setEnabled(any(rule.enabled for rule in plan.rules))
        layout.addWidget(self.activate)
        note = QLabel('By default, imported rules are saved disabled. Turn them on later in the On column '
                      'of the Profiles page (Program profiles in the classic window).\n'
                      'Keeping them active can switch profiles immediately if a matching program is focused. '
                      'Existing rules take precedence when priorities tie.')
        note.setWordWrap(True)
        layout.addWidget(note)
        if plan.existing_links:
            links = QLabel('Legacy profile-switch actions will use these existing local profiles: ' + ', '.join(plan.existing_links))
            links.setTextFormat(Qt.TextFormat.PlainText)
            links.setWordWrap(True)
            layout.addWidget(links)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton('Import locally', QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def add_actions(self, layout, actions):
        """List imported actions that emit input; one unticked box enables them all."""
        self.actions = DetailsTable(4)
        self.actions.setHorizontalHeaderLabels(['Profile', 'Layer', 'Button', 'Action'])
        self.actions.setEditTriggers(self.actions.EditTrigger.NoEditTriggers)
        self.actions.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.actions.setAccessibleName('Imported button actions')
        self.actions.setRowCount(len(actions))
        for row, entry in enumerate(actions):
            label = ('Check first: ' if entry.highlighted else '') + entry.label
            for column, value in enumerate((entry.profile, entry.layer, NAMES.get(entry.control, entry.control), label)):
                item = QTableWidgetItem(value)
                if entry.highlighted:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                    item.setToolTip('This action launches a program, runs a macro or sends a power or system key.')
                self.actions.setItem(row, column, item)
        self.allow_actions = QCheckBox(ALLOW_ACTIONS)
        self.allow_actions.setEnabled(not self.plan.activation_issue)
        self.actions_caption = QLabel()
        self.actions_caption.setTextFormat(Qt.TextFormat.PlainText)
        self.actions_caption.setWordWrap(True)
        self.allow_actions.toggled.connect(lambda _: self.update_actions_caption())
        self.update_actions_caption()
        for widget in (self.actions_caption, self.actions, self.allow_actions):
            widget.setVisible(bool(actions))
            layout.addWidget(widget)

    def update_actions_caption(self):
        count = self.actions.rowCount()
        noun = 'button action' + ('' if count == 1 else 's')
        if self.plan.activation_issue:
            self.actions_caption.setText(f'{count} imported {noun} will be saved disabled. '
                                         + self.plan.activation_issue)
            return
        self.actions_caption.setText(f'{count} imported {noun} will be imported as they are.'
                                     if self.allow_actions.isChecked() else
                                     f'{count} imported {noun} will be saved disabled. '
                                     'Tick the box below to keep them.')
