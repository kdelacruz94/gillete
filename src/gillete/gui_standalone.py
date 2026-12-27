"""Explicit per-mouse alternatives for use without the Linux service."""

from collections.abc import Callable
from copy import deepcopy

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel,
                              QMessageBox, QPushButton, QTableWidgetItem)

from .gui_review import review_table, review_page, wrapping_caption
from .compile_onboard import SoftwareOnly, encode_action
from .hypershift import PULSE_CONTROLS
from .mapping_view import LAYER_NAMES, MODEL_NAMES
from .model import Action, CONTROL_NAMES, Layers, MODEL_CONTROLS, STANDALONE_KINDS
from .shortcuts import describe
from .gui_widgets import announce, may_discard, Problem, run_dialog, Table


class StandaloneDialog(QDialog):
    def __init__(self, profile, model, parent=None):
        super().__init__(parent)
        self.profile, self.model = deepcopy(profile), model
        self.commit: Callable[[], object] | None = None  # Saves the choices. The dialog stays open while it raises ValueError.
        self.layers = self.profile.standalone.setdefault(model, Layers())
        self.shown = deepcopy(self.layers)  # As saved.
        self.rows = [(control, shifted) for control in MODEL_CONTROLS[model] for shifted in (False, True)]
        self.setWindowTitle('Standalone mappings — ' + MODEL_NAMES[model])
        layout, footer = review_page(self, 'Standalone mappings', 1000, 650)
        explanation = QLabel(f'{profile.name} · Choose what works without the Linux service. These choices save locally. '
                             'Use Preview Save to Mouse to review and write them.\n'
                             'HyperShift inherits Standard unless assigned. Keep stored leaves that layer unchanged.')
        explanation.setTextFormat(Qt.TextFormat.PlainText)
        wrapping_caption(explanation)
        layout.addWidget(explanation)
        self.table = Table(len(self.rows), 5)
        review_table(self.table, 'Standalone choices')
        self.table.setHorizontalHeaderLabels(['Control', 'Layer', 'Linux service action', 'Standalone action', 'Choice'])
        self.table.setEditTriggers(Table.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(Table.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(Table.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.cellActivated.connect(lambda *_: self.edit())
        layout.addWidget(self.table)
        actions = QHBoxLayout()
        for label, callback in (('Edit alternative…', self.edit), ('Keep stored', lambda: self.choose(Action())),
                                ('Follow profile', lambda: self.choose(None))):
            button = QPushButton(label)
            button.clicked.connect(callback)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        footer.addWidget(self.status)
        self.error = Problem()
        footer.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton('Save choices locally', QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        footer.addWidget(buttons)
        self.refresh()
        self.table.selectRow(0)

    def apply_to(self, profile):
        """Give a profile the choices made here."""
        if self.layers.normal or self.layers.shifted:
            profile.standalone[self.model] = deepcopy(self.layers)
        else:
            profile.standalone.pop(self.model, None)

    def reject(self):
        if self.layers == self.shown or may_discard(self, 'Standalone choices were changed'):
            super().reject()

    def save(self):
        try:
            if self.commit is not None:
                self.commit()
        except ValueError as error:
            self.error.show_message(str(error))
        else:
            self.accept()

    def refresh(self):
        effective = self.profile.for_onboard(self.model)
        blocked = 0
        for row, (control, shifted) in enumerate(self.rows):
            software = self.profile.resolve(self.model, control, shifted)
            action = effective.resolve(self.model, control, shifted)
            target = self.layers.shifted if shifted else self.layers.normal
            description = describe(action)
            try:
                if action.kind != 'passthrough':
                    encode_action(action, self.model)
                    if action.kind == 'hypershift' and control in PULSE_CONTROLS:
                        raise SoftwareOnly('Held HyperShift needs a button that can stay pressed')
            except SoftwareOnly:
                description += ' — needs an alternative'
                blocked += 1
            choice = describe(target[control]) if control in target else 'Follow profile / inherit normal'
            for column, text in enumerate((CONTROL_NAMES[control], LAYER_NAMES[shifted],
                                          describe(software), description, choice)):
                self.table.setItem(row, column, QTableWidgetItem(text))
        self.status.setText(f'{blocked} layer assignments still require a supported standalone alternative.' if blocked else
                            'Choices use supported action types. The mouse preview checks saved triggers and device constraints.')

    def selected(self):
        row = self.table.currentRow()
        return self.rows[row] if 0 <= row < len(self.rows) else None

    def trigger_locked(self, control, shifted):
        if shifted and self.profile.for_onboard(self.model).resolve(self.model, control).kind == 'hypershift':
            QMessageBox.information(self, 'HyperShift activation button',
                                    'Edit the Standard standalone assignment to change this trigger. '
                                    'It stays available on both layers.')
            return True
        return False

    def choose(self, action):
        selected = self.selected()
        if selected is None:
            return
        control, shifted = selected
        if action is not None and self.trigger_locked(control, shifted):
            return
        target = self.layers.shifted if shifted else self.layers.normal
        if action is None:
            target.pop(control, None)
        else:
            target[control] = action
        self.refresh()
        choice = self.table.item(self.table.currentRow(), 4)
        if choice is not None:
            announce(self.status, f'{CONTROL_NAMES[control]}, {LAYER_NAMES[shifted]}: {choice.text()}. {self.status.text()}')

    def edit(self):
        selected = self.selected()
        if selected is None:
            return
        control, shifted = selected
        if self.trigger_locked(control, shifted):
            return
        from .gui_action_dialog import ActionDialog
        action = self.profile.for_onboard(self.model).resolve(self.model, control, shifted)
        if (action.kind not in STANDALONE_KINDS
                or action.kind == 'hypershift' and action.playback != 'held'
                or action.kind == 'scroll' and action.playback != 'once'
                or action.kind == 'dpi' and action.target not in {'up', 'down'}):
            action = Action()
        dialog = ActionDialog(action, {}, self, standalone_model=self.model, control=control)
        dialog.setWindowTitle('Standalone alternative — ' + CONTROL_NAMES[control])
        if run_dialog(dialog):
            self.choose(dialog.action)
