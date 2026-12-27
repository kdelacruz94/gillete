"""Review recognized assignments and explicit unresolved choices before copying."""

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QHeaderView,
                              QLabel, QLineEdit, QTableWidgetItem, QTextEdit)

from .gui_review import review_page
from .gui_widgets import allow, ComboBox, may_discard, plain, report, Table
from .device_action_support import issues as device_issues, support as device_support
from .hypershift import availability
from .mapping_view import LAYER_NAMES, MODEL_NAMES
from .model import CONTROL_NAMES, Profile
from .shortcuts import describe


class MouseProfileReview(QDialog):
    def __init__(self, draft, identifier, name, parent=None, *, shares_hypershift=False):
        super().__init__(parent)
        self.shares_hypershift = shares_hypershift
        self.draft, self.identifier = draft, identifier
        self.profile = None
        # Saves the profile. A refusal raises ValueError and keeps the dialog open.
        self.commit: Callable[[Profile], object] | None = None
        self.setWindowTitle('Create Linux profile from mouse read')
        layout, footer = review_page(self, 'New profile', 900, 620)
        caption = QLabel(
            f'{MODEL_NAMES[draft.model]} — stored slot {draft.bank}, from the last read.\n'
            'Recognized actions become explicit overrides for this mouse. Other mice keep their stored assignments.\n'
            'This creates an inactive local profile. It does not write the mouse, choose a default, pin a profile or start remapping.'
        )
        caption.setWordWrap(True)
        caption.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(caption)
        self.name = QLineEdit(name)
        self.name.setMaxLength(256)
        self.name.setAccessibleName('New Linux profile name')
        layout.addWidget(self.name)
        self.table = Table(0, 4)
        self.table.fit_rows()
        self.table.keep_in_sight(4)
        self.table.setHorizontalHeaderLabels(['Control', 'Layer', 'From mouse', 'New Linux profile'])
        self.table.setEditTriggers(self.table.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setAccessibleName('Assignments from the current mouse read')
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().hide()
        self.table.setRowCount(len(draft.rows))
        self.choices = {}
        for row, where in enumerate(draft.rows):
            control, shifted = where
            action = draft.actions.get(where)
            for column, value in enumerate((CONTROL_NAMES[control], LAYER_NAMES[shifted],
                                             describe(action) if action is not None else 'Unresolved stored assignment')):
                self.table.setItem(row, column, QTableWidgetItem(value))
            choice = ComboBox()
            choice.setAccessibleName(f'{CONTROL_NAMES[control]} · {"HyperShift" if shifted else "Standard"}')
            choice.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            choice.addItem('Keep stored assignment (unresolved)' if action is None else 'Copy ' + describe(action), False)
            choice.addItem('Disable in this Linux profile', True)
            choice.currentIndexChanged.connect(self.refresh)
            self.choices[where] = choice
            self.table.setCellWidget(row, 3, choice)
            if action is not None:
                support = device_support(action, draft.model, draft.snapshot)
                if support is not None and support.available is not True:
                    choice.setToolTip(plain(support.text))
                    cell = self.table.item(row, 2)
                    if cell is not None:
                        cell.setToolTip(plain(support.text))
        layout.addWidget(self.table)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        footer.addWidget(self.note)
        self.readiness = QTextEdit()
        self.readiness.setReadOnly(True)
        self.readiness.setAccessibleName("Software control readiness")
        self.readiness.setMaximumHeight(76)
        layout.addWidget(self.readiness)
        limit = QLabel('Unresolved or unavailable actions can block activation. Disable them here or edit them later. '
                       'The originals stay on the mouse. This copies recognized assignments only. DPI, polling and '
                       'unrecognized native data stay out of the new profile.')
        limit.setWordWrap(True)
        layout.addWidget(limit)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.create_button = buttons.addButton('Create local profile', QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        footer.addWidget(buttons)
        self.name.textChanged.connect(self.refresh)
        self.refresh()
        self.shown = self.entered()

    def entered(self):
        return self.name.text(), [choice.currentData() for choice in self.choices.values()]

    def reject(self):
        if self.entered() == self.shown or may_discard(self, 'The name or the choices were changed'):
            super().reject()

    def selected_profile(self):
        return self.draft.profile(self.identifier, self.name.text().strip(),
            disabled={where for where, choice in self.choices.items() if choice.currentData()})

    def refresh(self, *_):
        try:
            for (control, shifted), choice in self.choices.items():
                if not shifted:
                    continue
                normal = self.draft.actions.get((control, False))
                follows_normal = (normal is not None and normal.kind == 'hypershift'
                                  and not self.choices[control, False].currentData())
                if follows_normal:
                    choice.blockSignals(True)
                    choice.setCurrentIndex(0)
                    choice.blockSignals(False)
                choice.setEnabled(not follows_normal)
                if follows_normal:
                    choice.setToolTip('The HyperShift trigger of the Standard layer stays available on both layers.')
            profile = self.selected_profile()
            remaining = sum(not self.choices[where].currentData() for where in self.draft.unknown)
            disabled = sum(bool(choice.currentData()) for choice in self.choices.values())
            layer = availability(profile, self.draft.model, shared=self.shares_hypershift)
            issues = device_issues(profile, self.draft.model, None, self.draft.snapshot)
            self.readiness.setPlainText('\n'.join((layer.message, *issues)))
            allow(self.create_button, self.note, f'{remaining} unresolved assignment(s) remain stored; '
                  f'{disabled} will be disabled only in this Linux profile.', True)
        except ValueError as error:
            allow(self.create_button, self.note, str(error), False)

    def accept(self):
        try:
            profile = self.selected_profile()
            if self.commit is not None:
                self.commit(profile)
        except ValueError as error:
            report(self.note, str(error), error=True)
            return
        self.profile = profile
        super().accept()
