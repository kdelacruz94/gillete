"""Layout A: mice as top-level tabs, a photo view to customize, and the other pages.

The default window since release 4; ``gillete gui --layout classic`` or
``GILLETE_LAYOUT=classic`` opens the classic editor instead. Edits on a mouse tab write that mouse's override
layer through the same revision-checked save as the classic window. The device
pages host the existing panels, so nothing is written to a mouse differently.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QMainWindow,
                               QMessageBox, QStackedWidget, QVBoxLayout, QWidget)

from . import gui_diagnostics
from .battery import view as battery_view
from .device_action_support import issues as device_action_issues
from .device_images import DeviceImages, downloads_enabled
from .gui import RELOADED, ActionDialog, settle_rules
from .gui_a_mouse import MouseTab, OTHER
from .gui_a_pages import MacrosPage, ProfilesPage, SettingsPage, scrolled
from .gui_a_parts import Choice, ElidedLabel, Toast, battery_icon, mouse_mark, push, restyle, text
from .gui_a_style import SHEET, palette
from .gui_diagnostics import DiagnosticsPanel
from .gui_hardware import HardwareJob, HardwarePanel
from .gui_profile_from_mouse import MouseProfileReview
from .gui_service import HyperShiftMonitor, ServicePanel
from .gui_startup import StartupPanel
from .gui_tray import TrayMenu
from .focus import query_windows
from .hypershift import availability, resolve_action
from .macro_library import MacroLibrary, library_path
from .mapping_labels import action_text, copy_control as copy_layers, explicit, label, set_at, set_override
from .mapping_view import MODEL_NAMES, editing_action, view as mapping_view
from .model import MODEL_CONTROLS, MODELS
from .photo_layout import NAMES, SHORT_MODEL
from .profile_from_mouse import MouseProfileDraft
from .profile_status import connection as connection_line, mouse_state, route
from .profiles import ConflictError, ProfileStore
from .stored_actions import from_snapshot

TABS = ((MODELS[0], MODEL_NAMES[MODELS[0]]), (MODELS[1], MODEL_NAMES[MODELS[1]]),
        ('profiles', 'Profiles'), ('macros', 'Macros'), ('settings', 'Settings'))
DISCOVERY_MS = 10_000
LEVEL_WORDS = {'active': 'on', 'paused': 'waiting', 'off': 'off', 'error': 'error'}
COMMAND_NAMES = {'enable': 'Taking over the mouse', 'disable': 'Handing back the mouse', 'pin': 'Choosing the profile',
                 'stop-actions': 'Stop all', 'shutdown': 'Stopping the service', 'ensure-service': 'Starting the service'}


class LayoutAWindow(TrayMenu, QMainWindow):
    def __init__(self, store: ProfileStore, *, images: DeviceImages | None = None, download=True):
        super().__init__()
        self.store, self.config = store, store.read()
        self.saved_config = deepcopy(self.config)
        self.macro_library = MacroLibrary(library_path(store.path))
        self.images = images if images is not None else DeviceImages()
        self.application_job = None
        self.image_job = None
        self.discovery_job = None
        self.undo_state = None
        self.editor = None
        self.setWindowTitle('Gillete')
        self.resize(1280, 800)
        self.setPalette(palette())
        self.setStyleSheet(SHEET)
        # Shared panels; each is moved into the page that shows it.
        self.diagnostics = DiagnosticsPanel()
        self.hardware = HardwarePanel(self.hardware_profile)
        self.hardware.snapshot_changed.connect(lambda _snapshot: self.refresh_mice())
        self.hardware.create_profile_requested.connect(self.create_profile_from_mouse)
        self.service = ServicePanel(self.store)
        self.service.updated.connect(self.service_status)
        self.service.command_finished.connect(self.service_command_finished)
        self.service.command_failed.connect(self.service_command_failed)
        self.startup = StartupPanel(self.store)
        self.startup.saved.connect(lambda: self.service_command_finished('pin', None))
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        bar = QFrame()
        bar.setObjectName('topbar')
        bar.setMinimumHeight(54)
        row = QHBoxLayout(bar)
        row.setContentsMargins(18, 7, 18, 7)
        mark = mouse_mark()
        self.setWindowIcon(QIcon(mark))
        logo = QLabel()
        logo.setPixmap(mark.scaled(24, 24, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        row.addWidget(logo)
        brand = text('Gillete', title=True)
        row.addWidget(brand)
        row.addSpacing(12)
        self.brand = brand
        brand.hide()
        # Start compact so the layout can negotiate small initial window sizes.
        self.tabs = Choice([(key, SHORT_MODEL.get(key, title)) for key, title in TABS])
        self.tabs.ensurePolished()
        self.tabs.setMinimumWidth(self.tabs.minimumSizeHint().width())
        self.tabs.changed.connect(self.show_tab)
        row.addWidget(self.tabs)
        self.service_label = ElidedLabel()
        self.service_label.setProperty('small', True)
        self.service_label.setMinimumWidth(88)
        row.addWidget(self.service_label, 1)
        self.stop_button = push('Stop all', self.stop_all, small=True)
        self.stop_button.setToolTip('Stops every running macro and repeat, and releases held keys')
        self.stop_button.setProperty('danger', True)
        row.addWidget(self.stop_button)
        self.help_button = push('?', self.show_help, small=True)
        self.help_button.setAccessibleName('Help and shortcuts')
        self.help_button.setToolTip('Help and shortcuts  ·  F1')
        row.addWidget(self.help_button)
        layout.addWidget(bar)
        self.pages = QStackedWidget()
        layout.addWidget(self.pages, 1)
        self.mice = {model: MouseTab(self, model) for model in MODELS}
        for model in MODELS:
            self.pages.addWidget(self.mice[model])
        self.profiles_page = ProfilesPage(self)
        self.hypershift = HyperShiftMonitor(self)
        self.hypershift.changed.connect(self.hold_changed)
        self.macros_page = MacrosPage(self)
        self.settings_page = SettingsPage(self)
        for page in (self.profiles_page, self.macros_page, self.settings_page):
            self.pages.addWidget(page)
        self.toast = Toast(root)
        self.shortcuts = []
        for index, (key, title) in enumerate(TABS, 1):
            shortcut = f'Ctrl+{index}'
            self.tabs.buttons[key].setToolTip(f'{title}  ·  {shortcut}')
            self.add_shortcut(shortcut, lambda k=key: self.show_tab(k))
        self.add_shortcut('F1', self.show_help)
        self.install_tray()
        self.diagnostics.refresh_devices()
        self.discovered = list(self.diagnostics.devices)
        self.diagnostics.refresh_button.clicked.connect(
            lambda: self.devices_found(self.diagnostics.devices, self.diagnostics.discovery_error))
        # Mice without a session are found again every 10 s while the window is
        # shown, so plugging, unplugging and cable/receiver changes show up.
        self.discovery_timer = QTimer(self)
        self.discovery_timer.setInterval(DISCOVERY_MS)
        self.discovery_timer.timeout.connect(self.rediscover)
        self.discovery_timer.start()
        self.profiles_page.rules.load(self.config.rules)
        for tab in self.mice.values():
            tab.load_profiles()
        self.refresh()
        self.service_status(None)
        self.show_tab(MODELS[0])
        if download and downloads_enabled() and self.images.missing():
            QTimer.singleShot(0, self.download_images)

    # ---- navigation and shared panels --------------------------------------------------------
    def add_shortcut(self, keys, callback):
        shortcut = QShortcut(QKeySequence(keys), self)
        shortcut.activated.connect(callback)
        self.shortcuts.append(shortcut)

    def show_help(self):
        dialog = QDialog(self)
        dialog.setWindowTitle('Gillete help')
        dialog.resize(610, min(670, dialog.screen().availableGeometry().height() - 56))
        outer = QVBoxLayout(dialog)
        content = QWidget()
        outer.addWidget(scrolled(content))
        layout = QVBoxLayout(content)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(12)
        layout.addWidget(text('Getting started', title=True))
        for heading, detail in (
                ('1   Choose a mouse', 'Customize works offline. Select a profile to edit it. Saved changes '
                 'take effect when the background service uses that profile.'),
                ('2   Map a button', 'Choose Standard or HyperShift, then click a button. To use HyperShift, '
                 'assign a Standard button to activate that layer. With software control on, hold it to preview '
                 'HyperShift and release it to return to your chosen layer.'),
                ('3   Start remapping', 'Pause any other remapper. Start the service in Settings, then enable '
                 'the mouse on Status. Program rules switch profiles unless you pin one.'),
                ('Mouse memory', 'Saving a Linux profile is separate from writing to the mouse. Review the '
                 'onboard changes before saving them.')):
            layout.addWidget(text(heading, heading=True))
            layout.addWidget(text(detail, muted=True, wrap=True))
        layout.addWidget(text('Keyboard shortcuts', heading=True))
        layout.addWidget(text('Ctrl+1 to 5    Open a mouse, Profiles, Macros or Settings\n'
                              'Ctrl+F    Search buttons, profiles or macros on the current page\n'
                              'Alt+L    Focus the button list on a mouse tab\n'
                              'Enter    Edit a button     ·     Shift+F10    Open its menu\n'
                              'Ctrl+S    Save program rules on Profiles', muted=True, wrap=True))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        outer.addWidget(buttons)
        dialog.exec()
        dialog.deleteLater()

    def show_tab(self, key):
        previous = self.current_mouse()
        self.tabs.select(key)
        keys = [k for k, _ in TABS]
        self.pages.setCurrentIndex(keys.index(key))
        if key in self.mice:
            self.place_panels(self.mice[key])
        elif key == 'profiles':
            self.profiles_page.refresh()
        elif key == 'macros' and previous:
            self.macros_page.start_from(previous)

    def current_mouse(self):
        widget = self.pages.currentWidget()
        return widget if isinstance(widget, MouseTab) else None

    def place_panels(self, tab):
        """Move the hardware and diagnostics panels into the shown mouse tab."""
        sub = tab.subtabs.current
        target = {'perf': tab.perf_host, 'mem': tab.memory_host}.get(sub)
        if target is not None and self.hardware.parentWidget() is not target:
            target.layout().addWidget(self.hardware)
        if sub in ('perf', 'mem'):
            # Bound even while a job runs: the binding applies when it finishes.
            self.hardware.set_performance_view(sub == 'perf')
            self.hardware.bind(tab.model)
        if sub == 'status':
            if self.diagnostics.parentWidget() is not tab.checks_host:
                tab.checks_host.layout().addWidget(self.diagnostics)
            self.diagnostics.bind(tab.model)

    def hardware_profile(self):
        """The profile a mouse-memory write uses: the one picked on that mouse's tab."""
        device = self.hardware.devices.currentData()
        tab = self.mice[device.model] if device is not None else self.current_mouse() or self.mice[MODELS[0]]
        return tab.profile()

    def connection(self, model):
        return connection_line(self.service.last, model, self.discovered)

    def mouse_state(self, model):
        return mouse_state(self.service.last, model, self.discovered)

    def rediscover(self):
        """Run discover() off the GUI thread while any mouse has no session route; one at a time."""
        if self.discovery_job is not None or all(route(self.service.last, model) for model in MODELS):
            return
        self.discovery_job = HardwareJob(lambda: gui_diagnostics.discover(), self)
        self.discovery_job.succeeded.connect(self.devices_found)
        self.discovery_job.failed.connect(lambda error: self.devices_found([], error))
        self.discovery_job.finished.connect(self.discovery_finished)
        self.discovery_job.start()

    def discovery_finished(self):
        if self.discovery_job is not None:
            self.discovery_job.deleteLater()
            self.discovery_job = None

    def devices_found(self, devices, error=None):
        self.discovered = list(devices)
        self.diagnostics.apply_devices(self.discovered, error=error)
        if not self.hardware.busy:
            self.hardware.apply_devices(self.discovered)
        for tab in self.mice.values():
            tab.refresh_status()
        self.show_states(self.service.last)

    # ---- model views -------------------------------------------------------------------------
    def stored(self, model):
        snapshot = self.hardware.snapshot
        if snapshot and snapshot.model == model and snapshot.bank == snapshot.active:
            return from_snapshot(snapshot)[0]
        return None

    def labels(self, profile, model):
        stored, snapshot = self.stored(model), self.hardware.snapshot
        return {control: (label(profile, model, control, False, stored, snapshot, self.config.profiles),
                          label(profile, model, control, True, stored, snapshot, self.config.profiles))
                for control in MODEL_CONTROLS[model]}

    def in_use(self):
        status = self.service.last
        if not status:
            return {}
        return {model: state['profile'] for model, state in status['devices'].items() if state.get('active')}

    def refresh_mice(self):
        for tab in self.mice.values():
            tab.refresh()

    def refresh(self):
        self.service.profile_names = {p.id: p.name for p in self.config.profiles.values()}
        for tab in self.mice.values():
            tab.load_profiles()
            tab.refresh()
        self.profiles_page.refresh()
        self.macros_page.refresh()

    # ---- saving, undo ------------------------------------------------------------------------
    def save_config(self, *, replay=None, rules=False):
        """Save the profiles; False when nothing was saved.

        When they changed elsewhere, replay(fresh) may make the edit again on the saved profiles;
        otherwise they are reloaded. rules marks a save of the rule table, which settles its own draft.
        """
        try:
            self.store.save(self.config, expected_revision=self.config.revision, lock_timeout=2.0)
        except ConflictError:
            if replay is not None and self.replay_saved(replay):
                return True
            return self.reload_from_disk(warn=not rules, saving_rules=rules) and rules
        except (ValueError, OSError) as error:
            self.config = deepcopy(self.saved_config)
            self.refresh()
            QMessageBox.warning(self, 'Cannot save', str(error))
            return False
        self.saved_config = deepcopy(self.config)
        self.profiles_page.loaded_rules = list(self.config.rules)
        return True

    def replay_saved(self, replay):
        """Make an edit again on the profiles as saved elsewhere, and save them; False if it can't."""
        try:
            fresh = self.store.read()
            if not replay(fresh):
                return False
            self.store.save(fresh, expected_revision=fresh.revision, lock_timeout=2.0)
        except (ValueError, OSError):
            return False
        self.adopt(fresh)
        return True

    def reload_from_disk(self, *, warn=False, saving_rules=False):
        """Use the profiles as saved elsewhere and settle the rule draft; True when the draft was saved."""
        try:
            fresh = self.store.read()
        except (ValueError, OSError) as error:
            self.config = deepcopy(self.saved_config)
            self.refresh()
            QMessageBox.warning(self, 'Cannot reload profiles', str(error))
            return False
        saved = self.adopt(fresh, saving_rules)
        self.refresh()
        if warn:
            QMessageBox.warning(self, 'Profiles changed elsewhere', RELOADED)
        return saved

    def adopt(self, fresh, saving_rules=False):
        """Take profiles read from disk; Undo goes when its profile changed there."""
        if self.undo_state is not None:
            identifier = self.undo_state[0]
            if fresh.profiles.get(identifier) != self.config.profiles.get(identifier):
                self.undo_state = None
        page = self.profiles_page
        self.config, keep, saved = settle_rules(self, self.store, fresh, page.draft_rules(), page.loaded_rules,
                                                saving_rules)
        self.saved_config = deepcopy(self.config)
        page.loaded_rules = list(self.config.rules)
        if not keep:
            page.rules.load(self.config.rules)
        if hasattr(self, 'startup'):
            self.startup.reload()
        return saved

    def edit_standalone(self, model, profile_id):
        from .gui_standalone import StandaloneDialog
        profile = self.config.profiles.get(profile_id)
        if profile is None:
            return False
        dialog = StandaloneDialog(profile, model, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        def apply_standalone(target):
            if dialog.layers.normal or dialog.layers.shifted:
                target.standalone[model] = dialog.layers
            else:
                target.standalone.pop(model, None)
        return self.change_profile(profile_id, apply_standalone, 'Saved standalone mappings')

    def change_profile(self, identifier, change, message, baseline=None, models=()):
        """Apply one edit to a profile, save it, and offer Undo.

        baseline is (model, layer, control, value before the edit) for an edit of one binding. If the
        profiles changed elsewhere but that binding did not, the edit is made again on the saved ones.
        An edit that would give one of the mice it touches (models) a new HyperShift problem is refused
        here, so the service never has to reject it.
        """
        if identifier not in self.config.profiles:
            # A reload while the button editor was open removed this profile.
            self.toast.show_message('That profile was removed outside the editor; the change was not saved.')
            return False
        before = deepcopy(self.config.profiles[identifier])
        known = {model: set(availability(before, model).issues) for model in models}
        snaps = {m: (self.hardware.snapshot if getattr(self.hardware.snapshot, 'model', None) == m else None) for m in models}
        known_dev = {m: set(device_action_issues(before, m, self.stored(m), snaps[m])) for m in models}
        try:
            change(self.config.profiles[identifier])
        except ValueError as error:
            self.config.profiles[identifier] = before
            self.toast.show_message(str(error))
            return False
        if self.config.profiles[identifier] == before:
            return False
        for model in models:
            added = [issue for issue in availability(self.config.profiles[identifier], model).issues
                     if issue not in known[model]]
            added.extend(issue for issue in device_action_issues(
                self.config.profiles[identifier], model, self.stored(model), snaps[model])
                         if issue not in known_dev[model])
            if added:
                self.config.profiles[identifier] = before
                self.toast.show_message(' '.join(added))
                return False
        replayed = {}

        def replay(fresh):
            profile = fresh.profiles.get(identifier)
            if baseline is None or profile is None:
                return False
            model, layer, control, value = baseline
            if explicit(profile, model, control, layer == 'shifted') != value:
                return False
            original = deepcopy(profile)
            change(profile)
            # Made again on the saved profiles, it must not add a HyperShift problem there either.
            if any(issue not in availability(original, m).issues for m in models for issue in availability(profile, m).issues):
                return False
            replayed['before'] = original
            return True
        if not self.save_config(replay=replay):
            return False
        self.undo_state = identifier, replayed.get('before', before)
        self.refresh()
        self.toast.show_message(message, undo=self.undo)
        return True

    def undo(self):
        if self.undo_state is None:
            return
        identifier, before = self.undo_state
        self.undo_state = None
        for tab in self.mice.values():
            tab.undo_button.hide()
        profile = self.config.profiles.get(identifier)
        if profile is None:
            return
        # Only assignment edits offer this Undo. A later rename can have
        # been saved while the button was still visible.
        profile.common = before.common
        profile.overrides = before.overrides
        profile.standalone = before.standalone
        # A failed save already put back the saved or reloaded profiles.
        if self.save_config():
            self.refresh()
            self.toast.show_message('Undone')

    # ---- editing -----------------------------------------------------------------------------
    def edit_control(self, model, control, shifted, identifier, anchor=None, *, start_macro=False):
        profile = self.config.profiles[identifier]
        snapshot, stored = self.hardware.snapshot, self.stored(model)
        normal = resolve_action(profile, model, control, stored=stored)
        if shifted and normal is not None and normal.kind == 'hypershift':
            QMessageBox.information(self, 'HyperShift button',
                                    'This button turns on HyperShift, so it does the same on both layers. '
                                    'Change it in the Standard view.')
            return
        layer = 'HyperShift' if shifted else 'Standard'
        dialog = ActionDialog(editing_action(profile, model, control, shifted, 'device'), self.config.profiles, self,
                              control=control, model=model, snapshot=snapshot, macro_library=self.macro_library)
        if start_macro and dialog.kind.currentData() != 'macro':
            dialog.kind.setCurrentIndex(dialog.kind.findData('macro'))
            dialog.playback.setCurrentIndex(dialog.playback.findData('once'))
        dialog.setWindowTitle(f'{NAMES[control]} · {layer} · {profile.name} · {SHORT_MODEL[model]}')
        current = mapping_view(profile, model, control, shifted, stored)
        note = QLabel(f'{MODEL_NAMES[model]} only. Now: {current.description}'
                      + (f' ({current.source})' if current.source else '') + '.', dialog)
        note.setTextFormat(Qt.TextFormat.PlainText)
        note.setWordWrap(True)
        dialog_layout = dialog.layout()
        if isinstance(dialog_layout, QVBoxLayout):
            dialog_layout.insertWidget(0, note)
        other = OTHER[model]
        also_other = None
        if control in MODEL_CONTROLS[other]:
            also_other = QCheckBox(f'Also apply to {MODEL_NAMES[other]}', dialog)
            also_other.setAccessibleName(f'Also apply to {MODEL_NAMES[other]}')
            also_other.setToolTip(f'Save this {layer} assignment on both {MODEL_NAMES[model]} and {MODEL_NAMES[other]}')
            other_normal = resolve_action(profile, other, control, stored=self.stored(other))
            blocked_by_hs = bool(shifted and other_normal is not None and other_normal.kind == 'hypershift')
            def sync_also_other(_idx=0):
                if blocked_by_hs:
                    also_other.setChecked(False)
                    also_other.setEnabled(False)
                    also_other.setToolTip(f'{NAMES[control]} is the HyperShift trigger on {MODEL_NAMES[other]}.')
                elif other == MODELS[0] and dialog.kind.currentData() == 'device':
                    also_other.setChecked(False)
                    also_other.setEnabled(False)
                    also_other.setToolTip('Native V3 controls are supported only on the Naga V3 Pro.')
                else:
                    also_other.setEnabled(True)
                    also_other.setToolTip(f'Save this {layer} assignment on both {MODEL_NAMES[model]} and {MODEL_NAMES[other]}')
            dialog.kind.currentIndexChanged.connect(sync_also_other)
            sync_also_other()
            dialog.also_other = also_other
            if isinstance(dialog_layout, QVBoxLayout):
                dialog_layout.insertWidget(dialog_layout.count() - 1, also_other)
        buttons = dialog.findChild(QDialogButtonBox)
        if buttons is not None:
            copy = buttons.addButton(f'Copy to {MODEL_NAMES[other]}',
                                     QDialogButtonBox.ButtonRole.ActionRole)
            copy.setToolTip('Copies what this button does now, on both layers, to the other mouse')
            copy.setEnabled(control in MODEL_CONTROLS[other])
            copy.clicked.connect(lambda: self.copy_control(model, control, identifier))
        place_beside(dialog, anchor, self)
        self.editor = dialog
        try:
            if not dialog.exec():
                return
        finally:
            self.editor = None
        action = dialog.action
        if action.kind == 'passthrough' and not shifted and control not in profile.common.normal:
            action = None  # Leaving it to the mouse needs no override.
        text_now = action_text(action, self.config.profiles) if action else 'left to the mouse'
        if also_other is not None and also_other.isChecked():
            def apply_both(target_profile):
                set_override(target_profile, model, control, shifted, action)
                other_action = action
                if other_action is not None and other_action.kind == 'passthrough' and not shifted and control not in target_profile.common.normal:
                    other_action = None
                set_override(target_profile, other, control, shifted, other_action)
            return self.change_profile(identifier, apply_both,
                                       f'{NAMES[control]} → {text_now} (both mice)', models=(model, other))
        value = deepcopy(explicit(profile, model, control, shifted))  # What this mouse's layer had before.
        baseline = model, 'shifted' if shifted else 'normal', control, value
        return self.change_profile(identifier, lambda p: set_override(p, model, control, shifted, action),
                                   f'{NAMES[control]} → {text_now}', baseline, models=(model,))

    def reset_override(self, model, control, shifted, identifier):
        profile = self.config.profiles.get(identifier)
        if profile is None:
            return False
        previous = explicit(profile, model, control, shifted)
        if previous is None:
            return False
        baseline = model, 'shifted' if shifted else 'normal', control, previous
        return self.change_profile(identifier, lambda p: set_override(p, model, control, shifted, None),
                                   f'{NAMES[control]} · Override removed', baseline, models=(model,))

    def copy_control(self, model, control, identifier):
        other = OTHER[model]
        return self.change_profile(identifier, lambda p: copy_layers(p, model, other, control),
                                   f'{NAMES[control]} copied to {MODEL_NAMES[other]} (both layers)', models=(other,))

    def edit_macro(self, use):
        profile = self.config.profiles[use.profile]
        model = use.model or MODELS[0]
        dialog = ActionDialog(use.action, self.config.profiles, self, model=model, control=use.control,
                              macro_library=self.macro_library)
        where = 'both mice' if use.model is None else MODEL_NAMES[use.model]
        dialog.setWindowTitle(f'{NAMES[use.control]} · {"HyperShift" if use.shifted else "Standard"} · '
                              f'{profile.name} · {where}')
        if dialog.exec():
            self.change_profile(use.profile, lambda p: set_at(p, use, dialog.action),
                                f'{NAMES[use.control]} → {action_text(dialog.action, self.config.profiles)}',
                                models=(use.model,) if use.model else MODELS)

    def jump_to(self, model, control, shifted, identifier):
        tab = self.mice[model]
        self.show_tab(model)
        tab.user_picked = True
        tab.select_profile(identifier)
        tab.show_control(control, shifted)
        tab.edit(control, shifted, tab.customize.stage)

    # ---- service -----------------------------------------------------------------------------
    def hold_changed(self, model, held):
        page = self.mice[model].customize
        page.layer.set_held(held)
        page.refresh_layer()
        if self.profiles_page.map_model == model:
            self.profiles_page.refresh_map()

    def stop_all(self):
        # Its own request, so it never waits behind another; the toast follows the reply.
        self.service.stop_actions()

    def service_status(self, state):
        self.diagnostics.set_service_state(state, self.service.last_error)
        self.stop_button.setEnabled(state is not None)
        for tab in self.mice.values():
            tab.refresh_status()
        # Only the in-use markers change; rebuilding the page every second
        # would reset its scroll position, open lists and focus.
        self.profiles_page.update_in_use()
        self.settings_page.sync_state(state)
        self.show_states(state)

    def show_states(self, state):
        """The top bar and the tray tooltip, from each mouse's state."""
        self.update_mouse_tabs()
        states = {model: self.mouse_state(model) for model in MODELS}
        if state is None:
            self.service_label.setText('Service unavailable' if self.service.last_error else 'Service not running')
        else:
            self.service_label.setText('Service running · ' + ' · '.join(
                f'{SHORT_MODEL[m]} {LEVEL_WORDS[states[m].level]}' for m in MODELS))
        restyle(self.service_label, error=any(s.level == 'error' for s in states.values()),
                accent=all(s.level == 'active' for s in states.values()))
        self.service_label.setToolTip('\n'.join(f'{MODEL_NAMES[m]}: {states[m].headline}' for m in MODELS))
        if self.tray:
            lines = []
            for model in MODELS:
                profile = state['devices'][model].get('profile') if state else None
                name = (self.config.profiles[profile].name
                        if isinstance(profile, str) and profile in self.config.profiles else profile)
                level = battery_view(model, state['devices'][model] if state else None)
                summary = name if states[model].level == 'active' and name else states[model].headline
                lines.append(f'{SHORT_MODEL[model]}: {summary}' + (f' · {level.label}' if level.label else ''))
            self.tray.setToolTip('Gillete: ' + ('; '.join(lines) if state else 'service not running'))

    def service_command_failed(self, command, error):
        what = COMMAND_NAMES.get(command, command or 'Request')
        self.toast.show_message(f'{what} failed: {error}')

    def service_command_finished(self, command, _data):
        if command == 'stop-actions':
            self.toast.show_message('Stopped every running action')
        if command == 'pin':
            self.reload_from_disk()

    # ---- pictures ----------------------------------------------------------------------------
    def download_images(self):
        if self.image_job is not None:
            return
        self.images.error = ''
        self.images.cancel.clear()
        self.image_job = HardwareJob(self.images.fetch_missing, self)
        self.image_job.succeeded.connect(lambda _paths: self.images_ready(''))
        self.image_job.failed.connect(self.images_ready)
        self.image_job.finished.connect(self.image_job_finished)
        self.image_job.start()
        self.refresh_mice()

    def images_ready(self, error):
        self.images.error = error
        self.images.clear_cache()

    def image_job_finished(self):
        if self.image_job is not None:
            self.image_job.deleteLater()
            self.image_job = None
        self.refresh_mice()
        self.profiles_page.refresh_map()

    # ---- the classic window's helpers --------------------------------------------------------
    def load_applications(self, succeeded, failed):
        if self.application_job is not None:
            return False
        self.profiles_page.application_button.setEnabled(False)
        self.application_job = HardwareJob(lambda: asyncio.run(query_windows()), self)
        self.application_job.succeeded.connect(succeeded)
        self.application_job.failed.connect(failed)
        self.application_job.finished.connect(self.applications_finished)
        self.application_job.start()
        return True

    def applications_finished(self):
        if self.application_job is not None:
            self.application_job.deleteLater()
            self.application_job = None
        self.profiles_page.application_button.setEnabled(True)

    def create_profile_from_mouse(self, snapshot):
        if snapshot is None or self.hardware.busy:
            return
        try:
            from .profile_transfer import available_name, fresh_id
            before = deepcopy(self.config)
            draft = MouseProfileDraft(snapshot)
            identifier = fresh_id(set(before.profiles))
            name = available_name(f'{MODEL_NAMES[draft.model]} slot {draft.bank}', ' copy',
                                  {profile.name for profile in before.profiles.values()})
            review = MouseProfileReview(draft, identifier, name, self)
            if review.exec() != QDialog.DialogCode.Accepted or review.profile is None:
                return
            before.profiles[identifier] = review.profile
            self.config = before
            if not self.save_config():
                return
            tab = self.mice[draft.model]
            tab.user_picked = True
            self.refresh()
            tab.select_profile(identifier)
            self.toast.show_message('Made a profile from the mouse. It isn’t used until you pick it.')
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, 'Cannot create profile from mouse', str(error))

    def update_mouse_tabs(self):
        compact = self.width() < 1240 or self.fontMetrics().height() > 21
        state = self.service.last
        for index, model in enumerate(MODELS, 1):
            level = battery_view(model, state['devices'][model] if state else None)
            button = self.tabs.buttons[model]
            name = SHORT_MODEL[model] if compact else MODEL_NAMES[model]
            if self.width() < 1090:
                name = f'V{index + 1}'
            button.setText(f'{name}  {level.label or "–"}')
            button.setToolTip(f'{MODEL_NAMES[model]}  ·  Ctrl+{index}\n{level.detail}')
            button.setAccessibleDescription(level.detail)
            key = (level.percent, level.stale)
            if button.property('battery_key') != key:
                button.setProperty('battery_key', key)
                button.setIcon(battery_icon(level))

    def set_background_throttling(self, active: bool):
        """Run full polling while visible; throttle service polling and pause discovery in the tray."""
        self.service.set_window_visible(active)
        if active:
            if not self.discovery_timer.isActive():
                self.discovery_timer.start()
        elif self.discovery_timer.isActive():
            self.discovery_timer.stop()

    def _sync_visibility_timers(self):
        self.set_background_throttling(self.isVisible() and not self.isMinimized())

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_visibility_timers()

    def hideEvent(self, event):
        super().hideEvent(event)
        self._sync_visibility_timers()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == event.Type.WindowStateChange:
            self._sync_visibility_timers()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.brand.setVisible(self.width() >= 960)
        self.update_mouse_tabs()
        if self.toast.isVisible():
            self.toast.place()

    def has_active_jobs(self) -> bool:
        if self.hardware.busy or getattr(self.settings_page, 'job', None) is not None:
            return True
        for tab in self.mice.values():
            if any(getattr(card, attr, None) is not None
                   for card, attr in ((tab.power_card, 'job'), (tab.power_card, 'tuning_job'),
                                      (tab.extras_card, 'job'))):
                return True
        return False

    def closeEvent(self, event):
        if self.has_active_jobs():
            event.ignore()
            QMessageBox.information(self, 'Mouse operation in progress',
                                    'Wait for the current mouse operation to finish before closing.')
        elif self.tray is not None and self.tray.isVisible():
            self.hide()
            event.ignore()
        elif not self.confirm_quit():
            event.ignore()
        else:
            super().closeEvent(event)
            app = QApplication.instance()
            if app is not None:
                app.quit()

    def confirm_quit(self):
        return self.confirm_rules() and self.startup.confirm_quit()

    def confirm_rules(self):
        """Ask about unsaved window rules; False keeps the window open."""
        page = self.profiles_page
        if not page.rules_dirty():
            return True
        buttons = QMessageBox.StandardButton
        answer = QMessageBox.question(self, 'Save rule changes?',
                                      'The window rules have changes that are not saved.',
                                      buttons.Save | buttons.Discard | buttons.Cancel, buttons.Save)
        if answer == buttons.Save:
            return page.save_rules()
        return answer == buttons.Discard


def place_beside(dialog, anchor: QRect | None, window):
    """Open the editor next to the clicked label where the platform allows it."""
    if anchor is None:
        return
    dialog.resize(max(560, dialog.minimumSizeHint().width()), dialog.sizeHint().height())
    size = dialog.size()
    screen = (window.screen() or QApplication.primaryScreen()).availableGeometry()
    x = anchor.right() + 12
    if x + size.width() > screen.right():
        x = anchor.left() - size.width() - 12
    y = anchor.center().y() - 60
    x = max(screen.left(), min(x, screen.right() - size.width()))
    y = max(screen.top(), min(y, screen.bottom() - size.height()))
    dialog.move(x, y)
