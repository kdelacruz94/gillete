"""Native asynchronous onboard preview/recovery; no implicit hardware writes."""

from copy import deepcopy
from datetime import datetime, UTC
from pathlib import Path
from uuid import uuid4
from threading import Event

from PySide6.QtCore import Signal, Qt
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                              QGridLayout, QHBoxLayout, QHeaderView, QLabel, QMessageBox,
                              QPushButton, QTableWidgetItem,
                              QTextEdit, QVBoxLayout, QWidget, QProgressDialog)

from .gui_review import change_filter, review_table, safe_default, review_page, wrapping_caption
from . import hardware, native_profile_transaction, recovery
from .battery import percentage
from .compile_onboard import CONTROL_IDS, describe_function
from .device_action_support import decode_wheel_mode
from .devices import discover
from .gui_settings import SettingsDialog
from .settings import SettingsDraft
from .mapping_view import LAYER_NAMES, MODEL_NAMES
from .model import CONTROL_NAMES, MODEL_CONTROLS, Layers
from .journals import CHANGED_SINCE, INTERRUPTED, new_journal, RESTORE_BUTTON, STORAGE_BUTTON
from .gui_jobs import HardwareJob
from .gui_persistence import PersistenceDialog
from .bindings import Location
from .settings import SPECS, describe
from .shortcuts import describe as describe_action
from .profile_transfer import refuse_own_file
from .durable import journal_directory, read_journal
from .gui_widgets import announce, ComboBox, FocusReturn, plain, report, run_dialog, Table


class SavePreview(QDialog):
    def __init__(self, snapshot, profile, parent):
        super().__init__(parent)
        self.setWindowTitle("Save to Mouse — review changes")
        layout, footer = review_page(self, 'Changes to the mouse', 1100, 650)
        self.plan = plan = snapshot.plan(profile)
        self.changes = changes = {w: value for w, value in plan.targets.items() if snapshot.baseline[w] != value}
        heading = QLabel(f"{profile.name} → {MODEL_NAMES[snapshot.model]} · Slot {snapshot.bank}\n"
                         f"{len(changes)} changed assignments. Save to Mouse writes persistent memory. "
                         "A recovery journal keeps the originals. Your Linux profile stays unchanged.")
        heading.setTextFormat(Qt.TextFormat.PlainText)
        unchanged = []
        wrapping_caption(heading)
        layout.addWidget(heading)
        rows = [(control, shifted) for control in MODEL_CONTROLS[snapshot.model] for shifted in (False, True)]
        self.table = table = Table(len(rows), 5)
        review_table(table, 'Onboard assignment changes')
        table.setHorizontalHeaderLabels(["Control", "Layer", "Linux service action", "Current mouse", "Save to mouse"])
        table.setEditTriggers(Table.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        alternatives = profile.standalone.get(snapshot.model, Layers())
        for row, (control, shifted) in enumerate(rows):
            where = Location(snapshot.bank, CONTROL_IDS[snapshot.model][control], int(shifted))
            value = plan.targets.get(where)
            saved = describe_function(value) if value is not None else 'Blocked — see issues below'
            if value == snapshot.baseline[where]:
                unchanged.append(row)
                saved += ' (unchanged)'
            for column, text in enumerate((CONTROL_NAMES[control], LAYER_NAMES[shifted],
                                          describe_action(profile.resolve(snapshot.model, control, shifted)),
                                          describe_function(snapshot.baseline[where]), saved)):
                table.setItem(row, column, QTableWidgetItem(text))
            cell3 = table.item(row, 3)
            if cell3 is not None:
                cell3.setToolTip(snapshot.baseline[where].hex(" "))
            choices = alternatives.shifted if shifted else alternatives.normal
            explanation = ('Explicit standalone choice: ' + describe_action(choices[control]) if control in choices
                           else 'Follows the profile; unassigned HyperShift actions inherit Standard standalone actions.')
            cell4 = table.item(row, 4)
            if cell4 is not None:
                cell4.setToolTip(plain(explanation + ('\n' + value.hex(' ') if value is not None else '')))
        self.change_filter = change_filter(layout, table, unchanged)
        has_standalone = plan.issues and parent is not None and hasattr(parent.window(), 'edit_standalone')
        if plan.issues:
            issues = QTextEdit()
            issues.setReadOnly(True)
            issues.setAccessibleName('Blocked assignments')
            hint = ("Save blocked. Choose supported alternatives with Standalone mappings, or correct these assignments.\n\n"
                    if has_standalone else
                    "Save blocked. Choose supported alternatives with Standalone mappings, or correct these assignments.\n"
                    "Open Mouse memory and choose Edit standalone mappings, then preview again.\n\n")
            issues.setPlainText(hint + "\n".join(plan.issues))
            layout.addWidget(issues)
        elif not changes:
            layout.addWidget(QLabel("No stored assignments would change."))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.standalone_button = None
        if has_standalone:
            self.standalone_button = buttons.addButton("Standalone mappings…", QDialogButtonBox.ButtonRole.ActionRole)
            self.standalone_button.clicked.connect(lambda: self._open_standalone(parent, snapshot.model, profile.id))
        self.save_button = save = buttons.addButton("Save to Mouse", QDialogButtonBox.ButtonRole.AcceptRole)
        save.setEnabled(plan.writable and bool(changes))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        footer.addWidget(buttons)
        safe_default(buttons, save)

    def _open_standalone(self, parent, model, profile_id):
        if parent.window().edit_standalone(model, profile_id):
            self.reject()


class HardwarePanel(QWidget):
    snapshot_changed = Signal(object)
    create_profile_requested = Signal(object)
    finished_elsewhere = Signal(str, bool)  # How a job ended for a mouse this panel no longer shows, and if it failed.

    def __init__(self, current_profile, parent=None, *, store=None):
        super().__init__(parent)
        self.current_profile, self.store = current_profile, store
        self.snapshot = None
        self.job = None
        self.job_model, self.job_writes, self.job_failed, self.job_message = '', False, False, ''
        self.focus = FocusReturn(self)
        self.unsaved_settings: dict[str, SettingsDraft] = {}  # DPI and polling that could not be saved, per mouse.
        self.results: dict[str, str] = {}  # How the last write or failure on each mouse ended.
        self.bound_model = None  # The mouse a hosting page shows; None acts on any device.
        self.verification = None
        self.native_save_pending = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.details = QWidget()
        outer.addWidget(self.details)
        layout = QVBoxLayout(self.details)
        layout.setContentsMargins(0, 0, 0, 0)
        description = self.description = QLabel("Read the mouse to inspect a slot. Only a confirmed save writes your assignments.")
        description.setWordWrap(True)
        layout.addWidget(description)
        controls = QHBoxLayout()
        self.devices = ComboBox()
        self.devices.setAccessibleName('Device connection')
        self.devices.setMinimumContentsLength(10)
        self.devices.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        controls.addWidget(self.devices, 1)
        self.slots = ComboBox()
        self.slots.setAccessibleName('Onboard slot')
        self.slots.addItem("Active onboard slot", None)
        controls.addWidget(self.slots)
        for label, callback in (("Refresh devices", self.refresh_devices), ("Read mouse", self.read_mouse)):
            button = QPushButton(label)
            button.clicked.connect(callback)
            if label == 'Read mouse':
                button.setProperty('primary', True)
            controls.addWidget(button)
        layout.addLayout(controls)
        self.info = QTextEdit()
        self.info.setReadOnly(True)
        self.info.setAccessibleName('Last mouse read')
        self.info.setPlaceholderText('Choose Read mouse to see the current slot, settings and saved assignments.')
        self.info.setMinimumHeight(90)
        layout.addWidget(self.info)
        actions = QGridLayout()
        self.preview = QPushButton("Preview Save to Mouse…")
        self.preview.setEnabled(False)
        self.preview.clicked.connect(self.save_mouse)
        actions.addWidget(self.preview, 0, 0)
        self.backup_button = QPushButton('Back up inspected slot…')
        self.backup_button.setEnabled(False)
        self.backup_button.clicked.connect(self.backup_slot)
        actions.addWidget(self.backup_button, 0, 1)
        self.settings_button = QPushButton('Edit DPI and polling…')
        self.settings_button.setEnabled(False)
        self.settings_button.clicked.connect(self.edit_settings)
        actions.addWidget(self.settings_button, 0, 2)
        self.restore_button = restore = QPushButton(RESTORE_BUTTON)
        restore.clicked.connect(self.restore_mouse)
        actions.addWidget(restore, 1, 1)
        layout.addLayout(actions)
        self.create_profile_button = QPushButton('Create Linux profile…')
        self.create_profile_button.setEnabled(False)
        self.create_profile_button.clicked.connect(
            lambda: self.create_profile_requested.emit(self.snapshot) if self.snapshot is not None else None
        )
        actions.addWidget(self.create_profile_button, 1, 0)
        self.verify_button = QPushButton('Verify after restart…')
        self.verify_button.clicked.connect(self.verify_persistence)
        actions.addWidget(self.verify_button, 1, 2)
        self.native_review_button = QPushButton('Review native macro profile…')
        self.native_review_button.setEnabled(False)
        self.native_review_button.clicked.connect(self.review_native)
        actions.addWidget(self.native_review_button, 2, 0)
        self.native_library_button = QPushButton(STORAGE_BUTTON)
        self.native_library_button.setEnabled(False)
        self.native_library_button.clicked.connect(self.review_library)
        actions.addWidget(self.native_library_button, 2, 1)
        self.performance_view = False
        self.set_performance_view(False)
        self.status = QLabel("No mouse configuration has been read in this window.")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse |
                                            Qt.TextInteractionFlag.TextSelectableByKeyboard)
        outer.addWidget(self.status)
        self.devices.currentIndexChanged.connect(self.invalidate)
        self.slots.currentIndexChanged.connect(self.invalidate)
        self.refresh_devices()

    def set_performance_view(self, performance):
        """Use one device read in both views, with only the relevant actions exposed."""
        self.performance_view = performance
        for widget in (self.description, self.preview, self.backup_button, self.create_profile_button,
                       self.verify_button, self.restore_button):
            widget.setVisible(not performance)
        self.native_review_button.setVisible(not performance and self.native_review_button.isEnabledTo(self))
        self.native_library_button.setVisible(not performance and self.native_library_button.isEnabledTo(self))

    @property
    def busy(self):
        return self.job is not None or self.verification is not None or self.native_save_pending

    def invalidate(self):
        self.snapshot = None
        self.preview.setEnabled(False)
        self.backup_button.setEnabled(False)
        self.create_profile_button.setEnabled(False)
        self.settings_button.setEnabled(False)
        self.native_review_button.setEnabled(False)
        self.native_library_button.setEnabled(False)
        device = self.devices.currentData()
        self.verify_button.setEnabled(device is not None and device.product_id in (0xB4, 0xE8))
        self.verify_button.setToolTip('Read-only verification for the two validated receiver routes; wired support is pending.')
        self.set_performance_view(self.performance_view)
        self.snapshot_changed.emit(None)

    def apply_devices(self, devices):
        if self.busy:
            return
        previous = self.devices.currentData()
        prev_key = (previous.model, previous.product_id, previous.usb_path) if previous is not None else None
        new_keys = [(d.model, d.product_id, d.usb_path) for d in devices]
        current_keys = [(d.model, d.product_id, d.usb_path)
                        for i in range(self.devices.count())
                        if (d := self.devices.itemData(i)) is not None]
        if new_keys == current_keys:
            return
        self.devices.blockSignals(True)
        self.devices.clear()
        for device in devices:
            self.devices.addItem(f"{device.name} — {device.transport}", device)
        if prev_key in new_keys:
            self.devices.setCurrentIndex(new_keys.index(prev_key))
        else:
            self.invalidate()
            self.slots.clear()
            self.slots.addItem("Active onboard slot", None)
            self.info.clear()
        self.devices.blockSignals(False)
        self.reconcile()

    def refresh_devices(self):
        self.invalidate()
        self.devices.clear()
        self.slots.clear()
        self.slots.addItem("Active onboard slot", None)
        self.info.clear()
        try:
            devices = discover()
        except OSError as error:
            self.reconcile()
            report(self.status, f'Cannot list devices. Check the connection and refresh. {error}', error=True)
            return
        for device in devices:
            self.devices.addItem(f"{device.name} — {device.transport}", device)
        if not self.busy:
            self.reconcile()

    def bind(self, model):
        """Act only on this mouse model; applied now, or when the running job finishes."""
        self.bound_model = model
        if self.busy:
            return
        if any(getattr(self.devices.itemData(i), 'model', None) == model for i in range(self.devices.count())):
            self.reconcile()
        else:
            self.refresh_devices()  # It may have been connected since the last listing.

    def reconcile(self):
        """Keep the panel on the bound mouse: its device, and no other mouse's read."""
        model = self.bound_model
        if model is None:
            self.details.show()
            self.setEnabled(True)
            return
        name = MODEL_NAMES[model]
        prompt = self.results.get(model, f'Read the {name} first.')
        if self.snapshot is not None and self.snapshot.model != model:
            self.invalidate()
            self.slots.clear()
            self.slots.addItem("Active onboard slot", None)
            self.info.clear()
            self.status.setText(prompt)
        current = self.devices.currentData()
        if current is None or current.model != model:
            index = next((i for i in range(self.devices.count())
                          if getattr(self.devices.itemData(i), 'model', None) == model), -1)
            if index < 0:
                self.invalidate()
                self.slots.clear()
                self.slots.addItem("Active onboard slot", None)
                self.info.clear()
                self.details.hide()
                self.setEnabled(False)
                self.status.setText('\n'.join(filter(None, (
                    self.results.get(model), f'Connect the {name} to read or change its settings.'))))
                return
            self.devices.setCurrentIndex(index)
            self.slots.clear()
            self.slots.addItem("Active onboard slot", None)
            self.info.clear()
            self.status.setText(prompt)
        if self.details.isHidden():
            self.status.setText(prompt)
        self.details.show()
        self.setEnabled(True)

    def admits(self, device, snapshot=None):
        """A read or write may start only on the bound mouse, with that mouse's read."""
        model = self.bound_model
        if model is None or (device is not None and device.model == model
                             and (snapshot is None or snapshot.model == model)):
            return True
        report(self.status, f'This page is for the {MODEL_NAMES[model]}. Choose it and read it before changing anything.', error=True)
        return False

    def run_job(self, device, message, operation, success, *, progress=False, writes=False):
        """Work on one mouse off the GUI thread. writes says that it changes the mouse's memory.

        The device is the one the user reviewed; the list may have changed since.
        """
        if self.busy:
            return
        self.job_model, self.job_writes, self.job_failed, self.job_message = device.model, writes, False, message
        self.results.pop(self.job_model, None)
        self.status.setText(message)
        with self.focus.leaving():
            self.setEnabled(False)
        job = HardwareJob(operation, self)
        if progress:
            job.operation = lambda: operation(job.progress.emit)
        self.job = job
        job.progress.connect(self.status.setText)
        job.succeeded.connect(success)
        job.failed.connect(self.failed)
        job.finished.connect(self.finished)
        job.start()

    def finished(self):
        if self.job is not None:
            self.job.deleteLater()
            self.job = None
        self.setEnabled(True)
        outcome, visible = self.status.text(), self.isVisible() and self.bound_model in (None, self.job_model)
        if self.job_writes or self.job_failed:
            # The panel may show the other mouse by now. How a write ended must not be lost with it.
            self.results[self.job_model] = outcome
            if not visible:
                self.finished_elsewhere.emit(f'{MODEL_NAMES[self.job_model]}: {outcome}', self.job_failed)
        if visible and outcome != self.job_message:
            announce(self.status, outcome, urgent=self.job_failed)
        self.reconcile()
        self.focus.back()

    def failed(self, error):
        self.job_failed = True
        self.invalidate()
        kept = ' What you entered is kept: read the mouse and open its settings again.' if self.job_model in self.unsaved_settings else ''
        self.status.setText("Operation failed: " + error + kept)
        if "Permission denied" in error:
            self.info.setPlainText("HID access is required. Install the scoped Gillete udev rule; then refresh.\n"
                                   "Run the desktop app as your normal user.")

    def read_mouse(self):
        device, bank = self.devices.currentData(), self.slots.currentData()
        if device is not None and self.admits(device):
            self.invalidate()
            self.run_job(device, "Reading mouse… Keep it awake. No assignments are being changed.",
                         lambda: hardware.inspect(device, bank), self.loaded)

    def loaded(self, snapshot):
        if self.bound_model is not None and snapshot.model != self.bound_model:
            return
        self.slots.blockSignals(True)
        self.slots.clear()
        for bank in snapshot.assigned:
            self.slots.addItem(f"Slot {bank}" + (" (active)" if bank == snapshot.active else ""), bank)
        self.slots.setCurrentIndex(self.slots.findData(snapshot.bank))
        self.slots.blockSignals(False)
        self.snapshot = snapshot
        writable = snapshot.product in (0xB4, 0xE8)
        self.preview.setEnabled(writable)
        self.preview.setToolTip('Review assignments to save.' if writable else
                               'Wired onboard writes still need validation. Create a Linux profile for software mappings.')
        self.backup_button.setEnabled(True)
        self.create_profile_button.setEnabled(True)
        self.settings_button.setEnabled(writable and snapshot.bank == snapshot.active)
        self.settings_button.setToolTip('Read the active slot to edit DPI and polling.' if snapshot.bank != snapshot.active else
                                       'Edit saved device settings.' if writable else
                                       'Wired DPI and polling reads are supported; setting writes remain unverified.')
        from .native_profile_review import eligible
        self.native_review_button.setEnabled(eligible(snapshot))
        self.native_library_button.setEnabled(eligible(snapshot) and snapshot.metadata.get('firmware') == '0101')
        lines = [f"Read {len(snapshot.records)} normal/HyperShift assignments from slot {snapshot.bank}.",
                 f"Assigned onboard slots: {', '.join(map(str, snapshot.assigned))}",
                 "Device identity verified; serial omitted from this display."]
        for name, raw in snapshot.metadata.items():
            if name.endswith('_error'):
                lines.append(f'{name.removesuffix("_error").replace("_", " ").title()}: unavailable ({raw})')
                continue
            value = bytes.fromhex(raw)
            if name == 'battery' and len(value) == 2:
                lines.append(f'Battery: {percentage(value)}% (reported at this read)')
            elif name == 'firmware' and len(value) == 2:
                lines.append(f'Firmware: {value[0]}.{value[1]}')
            elif name == 'wheel_mode':
                try:
                    decode_wheel_mode(value)
                    lines.append('Wheel-mode control: read successfully; hardware-write validation is pending.')
                except ValueError as error:
                    lines.append('Wheel-mode control: unavailable (' + str(error) + ')')
            else:
                lines.append(f'{name.title()}: unrecognized response')
        settings = snapshot.settings
        lines.append('Device settings (current active profile):')
        for name in SPECS:
            if name in settings:
                try:
                    lines.append(f'{name.title()}: {describe(name, bytes.fromhex(settings[name]), snapshot.product)}')
                except (ValueError, RuntimeError) as error:
                    lines.append(f'{name.title()}: {error}')
        lines.extend(f"{k.removesuffix('_error')}: {v}" for k, v in settings.items() if k.endswith('_error'))
        lines.append('\nCurrent stored assignments:')
        if snapshot.native_macros:
            lines.append(f'{len(snapshot.native_macros)} keyboard native macro bodies read and verified '
                         'for Keep stored playback through the Linux service.')
        for control, identifier in CONTROL_IDS[snapshot.model].items():
            from .bindings import Location
            normal = snapshot.baseline[Location(snapshot.bank, identifier, 0)]
            shifted = snapshot.baseline[Location(snapshot.bank, identifier, 1)]
            lines.append(f"{CONTROL_NAMES[control]}: {describe_function(normal)} | HyperShift: {describe_function(shifted)}")
        self.info.setPlainText("\n".join(lines))
        self.status.setText("Read complete. Preparing a preview does not write to the mouse.")
        self.set_performance_view(self.performance_view)
        self.snapshot_changed.emit(snapshot)

    def backup_slot(self):
        snapshot = self.snapshot  # As inspected: the mouse may be unplugged while the dialog is open.
        if snapshot is None:
            return
        name, _ = QFileDialog.getSaveFileName(self, 'Back up inspected onboard slot',
                                              f'{snapshot.model}-slot-{snapshot.bank}.json', 'JSON (*.json)')
        if name:
            try:
                if self.store is not None:
                    refuse_own_file(Path(name), self.store.path)
                hardware.backup(snapshot, Path(name))
                report(self.status, 'Slot backup saved, including unrecognized Synapse assignments.')
            except (OSError, ValueError) as error:
                self.status.setText('Backup failed: ' + str(error))
                QMessageBox.warning(self, 'Backup failed', str(error))

    def save_mouse(self):
        if self.snapshot is None:
            return
        device, snapshot, profile = self.devices.currentData(), self.snapshot, deepcopy(self.current_profile())
        if not self.admits(device, snapshot):
            return
        if not run_dialog(SavePreview(snapshot, profile, self)):
            return
        path = journal_directory() / (datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ-") + uuid4().hex + ".json")
        self.run_job(device, f"Saving to mouse… Recovery journal: {path}",
                     lambda: hardware.apply(device, snapshot, profile, path),
                     lambda result: self.saved(result, path), writes=True)

    def review_native(self):
        if self.snapshot is None or self.busy:
            return
        from .native_profile_review import prepare_review
        device, snapshot, profile = self.devices.currentData(), self.snapshot, deepcopy(self.current_profile())
        if not self.admits(device, snapshot):
            return
        self.run_job(device, 'Reading native macro catalog and profile dependencies… No settings are being changed.',
                     lambda: prepare_review(device, snapshot, profile),
                     lambda prepared: self.native_reviewed(device, prepared))

    def native_reviewed(self, device, prepared):
        from .gui_native_profile import NativeProfileReview
        from .native_profile_review import save_review
        # The read worker must finish before starting the separate write job.
        dialog = NativeProfileReview(prepared, self, allow_save=True)
        if not run_dialog(dialog):
            report(self.status, 'Native macro preview closed. No settings were changed.')
            return
        from PySide6.QtCore import QTimer
        path = journal_directory() / ('native-' + uuid4().hex) / 'profile.json'
        self.native_save_pending = True
        timer = QTimer(self)
        timer.setSingleShot(True)
        def save():
            if self.job is not None or self.verification is not None:
                timer.start(10)
                return
            self.native_save_pending = False
            timer.deleteLater()
            self.run_job(device, f'Saving native macro profile… Recovery journal: {path}',
                         lambda: save_review(device, prepared, path), lambda result: self.saved(result, path), writes=True)
        timer.timeout.connect(save)
        timer.start(0)

    def saved(self, result, path):
        self.invalidate()
        self.status.setText(f"Stored assignments verified by readback. Recovery journal: {path}\n"
                            "This save has not been power-cycle tested. Read the mouse again before another save.")

    def review_library(self):
        if self.snapshot is None or self.busy: return
        from .native_profile_review import prepare_library
        device, snapshot = self.devices.currentData(), self.snapshot
        if not self.admits(device, snapshot):
            return
        self.run_job(device, 'Reading native macro ownership, references and recovery history… No settings are being changed.',
            lambda: prepare_library(device, snapshot), lambda prepared: self.library_reviewed(device, prepared))

    def library_reviewed(self, device, prepared):
        from .gui_native_library import NativeLibraryReview
        from .native_profile_review import cleanup_review
        from PySide6.QtCore import QTimer
        dialog = NativeLibraryReview(prepared, self)
        if not run_dialog(dialog):
            report(self.status, 'Storage review closed. Nothing was deleted.')
            return
        selected, acknowledge = dialog.selected(), dialog.acknowledge.isChecked()
        path = journal_directory() / ('native-cleanup-' + uuid4().hex) / 'cleanup.json'
        stopped = Event()
        self.native_save_pending = True
        timer = QTimer(self)
        timer.setSingleShot(True)
        def start():
            if self.job is not None or self.verification is not None:
                timer.start(10)
                return
            self.native_save_pending = False
            timer.deleteLater()
            progress = QProgressDialog('Preparing managed cleanup…', 'Stop after current check', 0, 0, self.window())
            progress.setWindowTitle('Delete selected unused native macros')
            progress.setWindowModality(Qt.WindowModality.WindowModal)
            progress.setMinimumDuration(0)
            progress.canceled.connect(stopped.set)
            self.run_job(device, f'Deleting only selected unused macros… Receipt: {path}',
                lambda report: cleanup_review(device, prepared, selected, path, acknowledge_undo=acknowledge,
                                               stopped=stopped.is_set, progress=report),
                lambda result: self.library_cleaned(result, path), progress=True, writes=True)
            if self.job is not None:
                self.job.progress.connect(progress.setLabelText)
                self.job.finished.connect(progress.close)
                self.job.finished.connect(progress.deleteLater)
            progress.show()
        timer.timeout.connect(start)
        timer.start(0)

    def library_cleaned(self, result, path):
        self.invalidate()
        inventory = result['catalog_after']
        self.status.setText(f'{len(result["deleted_ids"])} unused managed macros deleted; mappings/settings verified unchanged. '
            f'{inventory["available_bytes"]} bytes free, {inventory["recyclable_bytes"]} reclaimable. Receipt: {path}')

    def verify_persistence(self):
        device = self.devices.currentData()
        if device is None or self.busy or not self.admits(device):
            return
        filename, _ = QFileDialog.getOpenFileName(self, 'Choose a completed binding save journal',
                                                  str(journal_directory()), 'JSON (*.json)')
        if not filename:
            return
        directory = journal_directory() / f'persistence-{uuid4().hex}'
        self.verification = PersistenceDialog(device, Path(filename), directory, self)
        try:
            self.verification.exec()
            outcome = self.verification.verification
            self.invalidate()
            result = 'not started' if outcome.phase == 'new' else outcome.phase.replace('-', ' ')
            report(self.status, 'Binding verification: ' + result + (f' • Receipt: {outcome.path}' if outcome.owned else ''))
        finally:
            self.verification.deleteLater()
            self.verification = None

    def edit_settings(self):
        if self.snapshot is None:
            return
        device, snapshot = self.devices.currentData(), self.snapshot
        if not self.admits(device, snapshot):
            return
        dialog = SettingsDialog(snapshot, self, draft=self.unsaved_settings.pop(snapshot.model, None))
        if not run_dialog(dialog) or dialog.draft is None:
            return
        self.unsaved_settings[snapshot.model] = draft = dialog.draft  # Until the mouse has them.
        path = new_journal(journal_directory(), 'device-settings')
        self.run_job(device, f'Saving device settings… Recovery journal: {path}',
                     lambda: hardware.apply_settings(device, snapshot, draft, path),
                     lambda result: self.settings_saved(result, path), writes=True)

    def unsaved(self):
        """What was entered for a mouse and could not be saved: in words that follow "the"."""
        return [f'direct DPI and polling settings of the {MODEL_NAMES[model]}' for model in self.unsaved_settings]

    def settings_saved(self, result, path):
        self.unsaved_settings.pop(self.job_model, None)
        self.invalidate()
        self.status.setText(f'Device settings verified by readback. Recovery journal: {path}\n'
                            'Read the mouse again before further edits. This save has not been power-cycle tested.')

    def restore_mouse(self):
        device = self.devices.currentData()
        if device is None or not self.admits(device):
            return
        filename, _ = QFileDialog.getOpenFileName(self, "Choose mouse recovery journal",
                                                  str(journal_directory()), "JSON (*.json)")
        if not filename:
            return
        path = Path(filename)
        try:
            document = read_journal(path)
            if device.product_id == 0xE7 and document.get('kind') != 'driver-mode':
                raise ValueError('Wired onboard recovery writes remain unverified. Only input-mode recovery is available.')
            if document.get('kind') == 'driver-mode':
                summary = 'Restore the normal input mode from this interrupted service session?'
            elif document.get('kind') in ('device-setting', 'device-settings'):
                summary = 'Restore the original device settings from this journal?'
            elif document.get('kind') == 'device-power':
                summary = 'Restore the original hardware power and lighting settings from this journal?'
            elif document.get('kind') == 'device-extras':
                summary = 'Restore the original HyperScroll and optical sensor settings from this journal?'
            elif document.get('kind') == 'native-macro-profile-transaction':
                preview = native_profile_transaction.validate_recovery(document, path)
                plan = native_profile_transaction.recovery(document, preview)
                summary = (f'Restore {len(plan["entries"])} original button layers '
                           'and remove only verified, unreferenced macros created by this save?\n'
                           'Later unrelated settings/mappings are preserved. Shared or modified macros are retained.')
            else:
                entries = document.get("entries")
                if not isinstance(entries, list):
                    raise ValueError("Journal has no assignment list")
                summary = f"Restore {len(entries)} journaled assignments on {device.name}?"
        except (OSError, ValueError) as error:
            self.status.setText('Could not open recovery journal: ' + str(error))
            QMessageBox.warning(self, 'Cannot restore journal', str(error))
            return
        interrupted = document.get('status') in INTERRUPTED and document.get('kind') != 'native-macro-profile-transaction'
        overwrites = ('What was changed again after that interrupted write is left as it is.' if interrupted else
                      'This overwrites their current values.')
        answer = QMessageBox.question(self, "Restore original mouse assignments",
                                      f'{summary}\n{overwrites} Device identity will be checked before writing.\nJournal: {path}',
                                      QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                      QMessageBox.StandardButton.Cancel)
        if answer == QMessageBox.StandardButton.Yes:
            self.run_job(device, "Restoring the journal's original assignments…",
                         lambda: recovery.restore(device, path),
                         lambda result: self.restored(path, result), writes=True)

    def restored(self, path, result=None):
        self.invalidate()
        if result and result.get('restoration_scope') == 'affected-bindings':
            count = len(result.get('retained_macros', []))
            self.status.setText(f'Original affected mappings restored; unrelated current state preserved. '
                                f'{count} shared or unmatched macros retained. Journal: {path}')
        elif result and result.get('kind') == 'driver-mode':
            self.status.setText(f'Normal input mode verified. Read the mouse again before editing. Journal: {path}')
        else:
            newer = result.get('changed_since') if result else None
            left = (f' Left as they are, because they were changed after that write: {", ".join(newer)}. '
                    'Restoring this journal once more puts these back, too.') if newer else ''
            done = 'Nothing was restored.' if result and result.get('status') == CHANGED_SINCE else 'Original values restored and verified.'
            self.status.setText(f'{done}{left} Journal: {path}')
