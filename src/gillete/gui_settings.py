"""Native settings editor and explicit before/after review; no device I/O."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox,
                              QFormLayout, QGroupBox, QHBoxLayout, QHeaderView,
                              QLabel, QTableWidgetItem,
                              QVBoxLayout)

from .gui_review import review_table, safe_default, review_page
from .mapping_view import MODEL_NAMES
from .settings import (DPI_MAX, POLLING, SettingsDraft, Stages, decode_dpi,
                       decode_polling, describe, plan)
from .gui_widgets import allow, ComboBox, may_discard, run_dialog, SpinBox, Table


class SettingsPreview(QDialog):
    def __init__(self, snapshot, proposed, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Save device settings — review changes')
        layout, footer = review_page(self, 'Setting changes', 850, 410)
        label = QLabel('These changes will be saved to the connected mouse.\n'
                       'A recovery journal retains the original settings. Button assignments are preserved.')
        label.setWordWrap(True)
        layout.addWidget(label)
        table = Table(len(proposed.changes), 3)
        review_table(table, 'Device setting changes')
        table.setHorizontalHeaderLabels(['Setting', 'Current', 'New'])
        table.setEditTriggers(Table.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        labels = {'dpi': 'Current DPI', 'stages': 'DPI stages', 'polling': 'Polling rate'}
        for row, (name, value) in enumerate(proposed.changes.items()):
            texts = (labels[name], describe(name, proposed.before[name], snapshot.product),
                     describe(name, value, snapshot.product))
            for column, text in enumerate(texts):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
                table.setItem(row, column, item)
        layout.addWidget(table)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        save = buttons.addButton('Save settings to mouse', QDialogButtonBox.ButtonRole.AcceptRole)
        safe_default(buttons, save)
        save.setEnabled(bool(proposed.changes))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        footer.addWidget(buttons)


class SettingsDialog(QDialog):
    def __init__(self, snapshot, parent=None, *, draft: SettingsDraft | None = None):
        """`draft` is what was entered earlier and could not be saved, to start from."""
        super().__init__(parent)
        self.snapshot = snapshot
        self.draft: SettingsDraft | None = None
        self.syncing = False
        self.setWindowTitle(f'{MODEL_NAMES.get(getattr(snapshot, "model", None), "Mouse")} DPI and polling rate')
        layout, footer = review_page(self, 'DPI and polling rate', 670, 700)
        caption = QLabel('Edit current DPI, stored stages and receiver polling rate.\n'
                         'Selecting a different stage also sets current DPI to that stage. '
                         'Existing current DPI is otherwise preserved until you edit it.')
        caption.setWordWrap(True)
        layout.addWidget(caption)
        self.errors = []
        dpi = stages = polling = None
        try:
            dpi = decode_dpi(bytes.fromhex(snapshot.settings['dpi']), snapshot.product)
            stages = Stages.decode(bytes.fromhex(snapshot.settings['stages']), snapshot.product)
        except (KeyError, ValueError, RuntimeError) as error:
            self.errors.append('DPI editing unavailable: ' + str(error))
        self.dpi_available = dpi is not None and stages is not None
        try:
            polling = decode_polling(bytes.fromhex(snapshot.settings['polling']), snapshot.product)
        except (KeyError, ValueError, RuntimeError) as error:
            self.errors.append('Polling editing unavailable: ' + str(error))
        self.polling_available = polling is not None

        self.link_axes = QCheckBox('Link X and Y DPI')
        self.link_axes.setChecked(
            dpi is not None and stages is not None and dpi[0] == dpi[1] and all(x == y for x, y in stages.values)
        )
        self.link_axes.setEnabled(self.dpi_available)
        layout.addWidget(self.link_axes)

        current = QGroupBox('Current DPI')
        current.setEnabled(self.dpi_available)
        row = QHBoxLayout(current)
        self.current = (self.dpi_box(dpi[0] if dpi else 800), self.dpi_box(dpi[1] if dpi else 800))
        for label, box in zip(('X', 'Y'), self.current):
            box.setAccessibleName(f'Current {label} DPI')
            caption = QLabel(label)
            caption.setBuddy(box)
            row.addWidget(caption)
            row.addWidget(box)
        layout.addWidget(current)

        stage_group = QGroupBox('Stored DPI stages')
        stage_group.setEnabled(self.dpi_available)
        stage_layout = QVBoxLayout(stage_group)
        form = QFormLayout()
        self.count = SpinBox()
        self.count.setRange(1, 5)
        self.count.setValue(len(stages.values) if stages else 1)
        self.active = SpinBox()
        self.active.setRange(1, self.count.value())
        self.active.setValue(stages.active if stages else 1)
        form.addRow('Number of stages', self.count)
        form.addRow('Selected stage', self.active)
        stage_layout.addLayout(form)
        self.table = Table(5, 2)
        self.table.setAccessibleName('DPI stages')
        self.table.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # Every cell is a box, and those have the focus.
        self.table.setHorizontalHeaderLabels(['X DPI', 'Y DPI'])
        self.table.setVerticalHeaderLabels([str(i) for i in range(1, 6)])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.rows = []
        for i in range(5):
            pair = stages.values[i] if stages and i < len(stages.values) else (dpi or (800, 800))
            boxes = tuple(self.dpi_box(v) for v in pair)
            self.rows.append(boxes)
            for column, box in enumerate(boxes):
                box.setAccessibleName(f'Stage {i + 1} {"XY"[column]} DPI')
                self.table.setCellWidget(i, column, box)
            self.table.setRowHidden(i, i >= self.count.value())
        stage_layout.addWidget(self.table)
        layout.addWidget(stage_group)

        poll_group = QGroupBox('Receiver polling rate')
        poll_group.setEnabled(self.polling_available)
        poll_layout = QFormLayout(poll_group)
        self.polling = ComboBox()
        for rate in POLLING:
            self.polling.addItem(f'{rate} Hz', rate)
        self.polling.setCurrentIndex(self.polling.findData(polling or 1000))
        poll_layout.addRow('Rate', self.polling)
        layout.addWidget(poll_group)

        self.status = QLabel()
        self.status.setWordWrap(True)
        footer.addWidget(self.status)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.review = buttons.addButton('Review changes…', QDialogButtonBox.ButtonRole.ActionRole)
        self.review.setProperty('primary', True)
        self.review.clicked.connect(self.review_changes)
        buttons.rejected.connect(self.reject)
        footer.addWidget(buttons)
        self.review.setDefault(True)  # Once it is in the dialog.
        self.link_axes.toggled.connect(self.link_toggled)
        self.count.valueChanged.connect(self.count_changed)
        self.active.valueChanged.connect(self.stage_selected)
        self.polling.currentIndexChanged.connect(self.changed)
        for column, box in enumerate(self.current):
            box.valueChanged.connect(lambda value, c=column: self.pair_changed(self.current, c, value))
        for i, pair in enumerate(self.rows):
            for column, box in enumerate(pair):
                box.valueChanged.connect(lambda value, r=i, c=column: self.pair_changed(self.rows[r], c, value, r))
        self.shown = self.collect()  # As the mouse has them.
        if draft is not None:
            self.put_back(draft)
        self.changed()

    def put_back(self, draft):
        if self.dpi_available and draft.dpi and draft.stages:
            self.link_axes.setChecked(all(x == y for x, y in (draft.dpi, *draft.stages)))
            self.count.setValue(len(draft.stages))
            for pair, values in zip(self.rows, draft.stages):
                for box, value in zip(pair, values):
                    box.setValue(value)
            self.active.setValue(draft.active)
            for box, value in zip(self.current, draft.dpi):  # Last: choosing a stage sets these, too.
                box.setValue(value)
        if self.polling_available and draft.polling:
            self.polling.setCurrentIndex(self.polling.findData(draft.polling))

    def link_toggled(self, checked):
        if checked and self.dpi_available:
            self.syncing = True  # A row that changes here must not become the current DPI.
            try:
                for pair in (self.current, *self.rows):
                    pair[1].setValue(pair[0].value())
            finally:
                self.syncing = False
        self.changed()

    def dpi_box(self, value):
        box = SpinBox()
        box.setRange(100, DPI_MAX[self.snapshot.product])
        box.setValue(value)
        box.setSingleStep(50)
        return box

    def pair_changed(self, pair, column, value, row=None):
        if self.syncing:
            return
        self.syncing = True
        try:
            if self.link_axes.isChecked():
                pair[1-column].setValue(value)
            if row is not None and row + 1 == self.active.value():
                for current, source in zip(self.current, pair):
                    current.setValue(source.value())
        finally:
            self.syncing = False
        self.changed()

    def count_changed(self):
        for i in range(5):
            self.table.setRowHidden(i, i >= self.count.value())
        self.active.setMaximum(self.count.value())
        self.changed()

    def stage_selected(self):
        self.syncing = True
        try:
            for current, source in zip(self.current, self.rows[self.active.value() - 1]):
                current.setValue(source.value())
        finally:
            self.syncing = False
        self.changed()

    def collect(self):
        return SettingsDraft(
            dpi=tuple(b.value() for b in self.current) if self.dpi_available else None,
            stages=tuple(tuple(b.value() for b in pair) for pair in self.rows[: self.count.value()]) if self.dpi_available else None,
            active=self.active.value() if self.dpi_available else None,
            polling=self.polling.currentData() if self.polling_available else None,
        )

    def changed(self):
        try:
            ready = bool(changes := plan(self.snapshot, self.collect()).changes)
            text = f'{len(changes)} settings changed.' if changes else 'No changes to save.'
        except (ValueError, RuntimeError) as error:
            ready, text = False, str(error)
        allow(self.review, self.status, '\n'.join([*self.errors, text]), ready)

    def reject(self):
        if self.collect() == self.shown or may_discard(self, 'Settings were changed'):
            super().reject()

    def review_changes(self):
        draft = self.collect()
        proposed = plan(self.snapshot, draft)
        if run_dialog(SettingsPreview(self.snapshot, proposed, self)):
            self.draft = draft
            self.accept()
