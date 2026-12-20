"""Native diagnostics using sysfs/permission metadata and existing service status."""

import os

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QHeaderView, QLabel,
                              QPushButton, QTableWidget, QTableWidgetItem,
                              QTabWidget, QVBoxLayout, QWidget)

from .devices import discover
from .mapping_view import MODEL_NAMES
from .diagnostics import device_key, feature_validation, findings, label


class DetailsTable(QTableWidget):
    def __init__(self, columns):
        super().__init__(0, columns)
        self.fit = QTimer(self)
        self.fit.setSingleShot(True)
        self.fit.timeout.connect(self.resizeRowsToContents)
        self.horizontalHeader().sectionResized.connect(lambda *_: self.fit.start(0))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit.start(0)

    def showEvent(self, event):
        super().showEvent(event)
        # Hidden tabs were populated before their final viewport width existed.
        self.fit.start(0)


class DiagnosticsPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.devices = []
        self.bound_model = None
        self.discovery_error = ''
        self.service, self.service_error = None, ''
        self.uinput_access = None
        self.last_report = None
        self.owned_leases = None
        layout = QVBoxLayout(self)
        description = QLabel('Connection checks read device listings and permissions. They do not wake the mouse, '
                             'read its settings, grab input or activate remapping.')
        description.setWordWrap(True)
        layout.addWidget(description)
        row = QHBoxLayout()
        self.selector = QComboBox()
        self.selector.setAccessibleName('Connection to inspect')
        self.selector.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        row.addWidget(self.selector, 1)
        self.refresh_button = QPushButton('Refresh connection checks')
        self.refresh_button.clicked.connect(self.refresh_devices)
        row.addWidget(self.refresh_button)
        layout.addLayout(row)
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        tabs = QTabWidget()
        self.checks = self.table(('Check', 'Status', 'Details'))
        tabs.addTab(self.checks, 'Connection and service')
        self.nodes = self.table(('Interface / node', 'Read / write', 'Driver'))
        tabs.addTab(self.nodes, 'Device permissions')
        validation = QWidget()
        validation_layout = QVBoxLayout(validation)
        note = QLabel('These results describe development testing for this transport. '
                      'They do not verify the connected unit or its current bindings.')
        note.setWordWrap(True)
        validation_layout.addWidget(note)
        self.capabilities = self.table(('Feature', 'Validation', 'Evidence / remaining work'))
        validation_layout.addWidget(self.capabilities)
        tabs.addTab(validation, 'Feature validation')
        self.journals = self.table(('Interrupted journal', 'State', 'Next step'))
        tabs.addTab(self.journals, 'Interrupted journals')
        layout.addWidget(tabs, 1)
        self.selector.currentIndexChanged.connect(self.render)

    def table(self, headings):
        table = DetailsTable(len(headings))
        table.setAccessibleName(headings[0])
        table.setHorizontalHeaderLabels(headings)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.setWordWrap(True)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.verticalHeader().hide()
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        table.horizontalHeader().setSectionResizeMode(len(headings) - 1, QHeaderView.ResizeMode.Stretch)
        return table

    def apply_devices(self, devices, uinput_access=None, *, error=None):
        self.devices = list(devices)
        if uinput_access is not None:
            self.uinput_access = uinput_access
        elif self.uinput_access is None:
            self.uinput_access = os.access('/dev/uinput', os.W_OK)
        self.discovery_error = error or ''
        self.bind(self.bound_model)

    def bind(self, model):
        """Limit the picker to this tab, preserving all devices for conflict checks."""
        self.bound_model = model
        previous = self.selector.currentData()
        previous = device_key(previous) if previous is not None else None
        choices = [d for d in self.devices if model is None or d.model == model]
        self.selector.blockSignals(True)
        self.selector.clear()
        for device in choices:
            self.selector.addItem(label(device), device)
        index = next((i for i, device in enumerate(choices) if device_key(device) == previous), 0)
        self.selector.setCurrentIndex(index if choices else -1)
        self.selector.setEnabled(bool(choices))
        self.selector.blockSignals(False)
        self.render()

    def refresh_devices(self):
        try:
            devices = discover()
            uinput_access = os.access('/dev/uinput', os.W_OK)
        except OSError as error:
            # Never retain a formerly accessible/active device after a failed refresh.
            self.apply_devices([], error=str(error))
            return
        self.render_journals()
        self.apply_devices(devices, uinput_access)

    def set_service_state(self, state, error=''):
        self.service, self.service_error = state, error
        owned = frozenset((state or {}).get('owned_leases', ()))
        if owned != self.owned_leases:
            self.render_journals()  # Also rescanned on each connection refresh.
        self.render()

    def render_journals(self):
        """Interrupted recovery journals; read-only, never opens a device."""
        from .hardware import journal_directory
        from .journals import scan_interrupted
        self.owned_leases = frozenset((self.service or {}).get('owned_leases', ()))
        entries = scan_interrupted(journal_directory(), self.owned_leases)
        self.fill(self.journals, [(entry['path'], f"{entry['kind']} · {entry['status']}", entry['next_step'])
                                  for entry in entries]
                  or [('No interrupted recovery journals', '', '')])

    def fill(self, table, rows):
        table.setRowCount(len(rows))
        for row, cells in enumerate(rows):
            for column, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                table.setItem(row, column, item)
        table.resizeRowsToContents()

    def render(self):  # ty: ignore[incompatible-method-override]
        device = self.selector.currentData()
        if device is None:
            self.last_report = None
            for table in (self.checks, self.nodes, self.capabilities):
                table.setRowCount(0)
            self.summary.setText('Connection discovery failed: ' + self.discovery_error if self.discovery_error else
                                 f"No supported {MODEL_NAMES.get(self.bound_model, 'Naga')} transport is listed. "
                                 "Connect a receiver or cable, then refresh.")
            return
        checks = findings(device, self.devices, uinput_access=self.uinput_access,
                          service=self.service, service_error=self.service_error)
        capabilities = feature_validation(device.product_id)
        def access(value):
            return 'yes' if value is True else 'no' if value is False else 'unknown'
        nodes = [(f"{n['number']} · {n['path']}",
                  f"{access(n.get('readable'))} / {access(n.get('writable'))}", n.get('driver') or 'Unknown / unbound')
                 for n in device.interfaces]
        report = device_key(device), checks, capabilities, nodes
        if report == self.last_report:
            return
        self.last_report = report
        self.summary.setText(f'{device.name} · {device.transport} · 1532:{device.product_id:04x}\n'
                             'Permissions reflect the last connection refresh; service status updates while the editor is open.')
        self.fill(self.checks, [(r.name, r.status, r.detail) for r in checks])
        self.fill(self.capabilities, [(r.name, r.status, r.detail) for r in capabilities])
        self.fill(self.nodes, nodes)
