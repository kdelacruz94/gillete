"""Layout A: mice as top-level tabs, a photo view to customize, and the other pages.

The default window since release 4; ``gillete gui --layout classic`` or
``GILLETE_LAYOUT=classic`` opens the classic editor instead. Edits on a mouse tab write that mouse's override
layer through the same revision-checked save as the classic window. The device
pages host the existing panels, so nothing is written to a mouse differently.
"""

from __future__ import annotations

from copy import deepcopy
from typing import cast

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QMessageBox,
                               QSizePolicy, QStackedWidget, QVBoxLayout, QWidget)

from . import gui_diagnostics
from .battery import view as battery_view
from .device_images import DeviceImages, downloads_enabled
from .gui_action_dialog import ActionDialog
from .gui_a_mouse import MouseTab, OTHER
from .gui_a_macros_page import MacrosPage
from .gui_a_profiles_page import ProfilesPage
from .gui_a_settings_page import SettingsPage
from .gui_a_parts import Choice, ElidedLabel, Toast, battery_icon, mouse_mark, push, text
from .gui_a_style import palette, sheet
from .gui_editor_window import EditorWindow, OpenEdit, REMOVED
from .gui_jobs import HardwareJob
from .gui_review import size_dialog
from .gui_widgets import first_in_tab_order, fit, plain, restyle, run_dialog, ScrollArea, tab_before
from .hypershift import resolve_action
from .macro_library import MacroLibrary, library_path
from .mapping_labels import action_text, copy_control as copy_layers, explicit, get_at, label, override, set_at, set_override
from .mapping_view import MODEL_NAMES, editing_action, view as mapping_view
from .model import CONTROL_NAMES, MODEL_CONTROLS, MODELS
from .photo_layout import SHORT_MODEL
from .profile_status import connection as connection_line, mouse_state, route
from .profiles import ProfileStore

TABS = ((MODELS[0], MODEL_NAMES[MODELS[0]]), (MODELS[1], MODEL_NAMES[MODELS[1]]),
        ('profiles', 'Profiles'), ('macros', 'Macros'), ('settings', 'Settings'))
DISCOVERY_MS = 10_000
LEVEL_WORDS = {'active': 'on', 'paused': 'waiting', 'off': 'off', 'error': 'error'}


class LayoutAWindow(EditorWindow):
    def __init__(self, store: ProfileStore, *, images: DeviceImages | None = None, download=True):
        super().__init__(store)
        self.macro_library = MacroLibrary(library_path(store.path))
        self.images = images if images is not None else DeviceImages()
        self.image_job = None
        self.discovery_job = None
        self.editor = None
        self.setWindowTitle('Gillete')
        self.resize(1280, 800)
        self.setPalette(palette())
        self.setStyleSheet(sheet())
        # Shared panels; each is moved into the page that shows it.
        self.make_panels(self.hardware_profile)
        self.hardware.snapshot_changed.connect(lambda _snapshot: self.refresh_mice())
        self.service.updated.connect(self.service_status)
        self.hypershift.changed.connect(self.hold_changed)
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        bar = QFrame()
        bar.setObjectName('topbar')
        bar.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)  # Never lower than its text needs.
        row = QHBoxLayout(bar)
        row.setContentsMargins(18, 7, 18, 7)
        row.addStrut(40)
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
            QTimer.singleShot(0, self, self.download_images)

    def mouse_changed(self, model, command, view):
        for card in self.mice[model].power_card, self.mice[model].extras_card:
            if card.apply_command == command:
                card.changed_elsewhere(view)

    # ---- navigation and shared panels --------------------------------------------------------
    def add_shortcut(self, keys, callback):
        shortcut = QShortcut(QKeySequence(keys), self)
        shortcut.activated.connect(callback)
        self.shortcuts.append(shortcut)

    def show_help(self):
        dialog = QDialog(self)
        dialog.setWindowTitle('Gillete help')
        size_dialog(dialog, 610, 670)
        outer = QVBoxLayout(dialog)
        content = QWidget()
        outer.addWidget(ScrollArea(content, 'Help'))
        layout = QVBoxLayout(content)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(12)
        layout.addWidget(text('Getting started', title=True))
        for heading, detail in (
                ('1   Choose a mouse', ('Customize works offline. Select a profile to edit it. Saved changes '
                                        'take effect when the background service uses that profile.')),
                ('2   Map a button', ('Choose Standard or HyperShift, then click a button. To use HyperShift, '
                                      'assign a Standard button to activate that layer. With software control on, hold it to preview '
                                      'HyperShift and release it to return to your chosen layer.')),
                ('3   Start remapping', ('Pause any other remapper. Start the service in Settings, then enable '
                                         'the mouse on Status. Program rules switch profiles unless you pin one.')),
                ('Mouse memory', ('Saving a Linux profile is separate from writing to the mouse. Review the '
                                  'onboard changes before saving them.'))):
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
        run_dialog(dialog)

    def show_tab(self, key):
        previous = self.current_mouse()
        self.tabs.select(key)
        keys = [k for k, _ in TABS]
        self.pages.setCurrentIndex(keys.index(key))
        if key in self.mice:
            self.place_panels(self.mice[key])
        elif key == 'profiles':
            self.profiles_page.refresh()
        elif key == 'macros':
            self.macros_page.library.refresh()  # A macro may have been saved to it from a button's editor.
            if previous:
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
        return mouse_state(self.service.last, model, self.discovered, self.service.trouble)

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
        for model, tab in self.mice.items():
            deleted = tab.load_profiles()
            tab.refresh()
            if deleted:
                self.say(f'“{deleted}” was deleted. The {MODEL_NAMES[model]} page shows “{tab.profile().name}” now.')
        self.profiles_page.refresh()
        self.macros_page.refresh()

    # ---- what the shared editing code needs --------------------------------------------------
    @property
    def profile_actions(self):
        return self.profiles_page

    def show_profiles(self):
        self.refresh()

    def profile_made(self, identifier, model):
        tab = self.mice[model]
        tab.user_picked = True
        self.refresh()
        tab.select_profile(identifier)

    # ---- editing -----------------------------------------------------------------------------
    def edit_control(self, model, control, shifted, identifier, anchor=None, *, start_macro=False):
        profile = self.config.profiles.get(identifier)
        if profile is None:  # Deleted elsewhere while the button's menu was open.
            self.say(REMOVED, error=True)
            return False
        stored, other = self.stored(model), OTHER[model]
        normal = resolve_action(profile, model, control, stored=stored)
        if shifted and normal is not None and normal.kind == 'hypershift':
            QMessageBox.information(self, 'HyperShift button',
                                    'This button turns on HyperShift, so it does the same on both layers. '
                                    'Change it in the Standard view.')
            return False
        layer = 'HyperShift' if shifted else 'Standard'
        dialog = ActionDialog(editing_action(profile, model, control, shifted, 'device'), self.config.profiles, self,
                              control=control, model=model, snapshot=self.hardware.snapshot, macro_library=self.macro_library)
        if start_macro and dialog.kind.currentData() != 'macro':
            dialog.kind.setCurrentIndex(dialog.kind.findData('macro'))
            dialog.playback.setCurrentIndex(dialog.playback.findData('once'))
        dialog.setWindowTitle(f'{CONTROL_NAMES[control]} · {layer} · {profile.name} · {SHORT_MODEL[model]}')
        edit, both = OpenEdit(self, identifier), control in MODEL_CONTROLS[other]
        note = QLabel(dialog)
        note.setTextFormat(Qt.TextFormat.PlainText)
        note.setWordWrap(True)

        def show_current(said=''):
            current = mapping_view(edit.profile, model, control, shifted, stored, profiles=self.config.profiles)
            note.setText(f'{MODEL_NAMES[model]} only. Now: {current.description}'
                         + (f' ({current.source})' if current.source else '') + '.' + ('\n' + said if said else ''))
        show_current()
        dialog_layout = cast(QVBoxLayout, dialog.layout())
        dialog_layout.insertWidget(0, note)

        def say_here(message, *, undo=None, error=False):
            # The short message is behind this dialog. It is there for its Undo once the dialog is closed.
            if error:
                dialog.error.show_message(message)
            else:
                dialog.error.clear()
                show_current(message)
                self.say(message, undo=undo)

        def copy_now():
            if self.copy_control(model, control, identifier, say=say_here):
                edit.profile = deepcopy(edit.profile)  # This copy is no change made elsewhere.
                copy_layers(edit.profile, model, other, control)
        if both:
            dialog.also_other = self.also_other_box(dialog, profile, other, control, shifted)
            dialog_layout.insertWidget(dialog_layout.count() - 1, dialog.also_other)
        buttons = cast(QDialogButtonBox, dialog.findChild(QDialogButtonBox))
        copy = buttons.addButton(
            f'Copy to {MODEL_NAMES[other]}', QDialogButtonBox.ButtonRole.ActionRole)
        copy.setToolTip('Copies what this button does now, on both layers, to the other mouse')
        copy.setEnabled(both)
        copy.clicked.connect(copy_now)
        if dialog.also_other is not None:
            tab_before(first_in_tab_order(buttons), [dialog.also_other])
        done = ''

        def left_to_mouse(target, action):  # That needs no override.
            return action.kind == 'passthrough' and not shifted and control not in target.common.normal

        def save(action):
            nonlocal done
            mice = (model, other) if dialog.also_other is not None and dialog.also_other.isChecked() else (model,)

            def assign(target):
                for m in mice:
                    set_override(target, m, control, shifted, None if left_to_mouse(target, action) else action)
            try:
                edit.save(assign, lambda target: [explicit(target, m, control, shifted) for m in mice], models=mice)
            except ValueError:
                show_current()
                raise
            done = 'left to the mouse' if left_to_mouse(edit.profile, action) else action_text(action, self.config.profiles)
            done += ' (both mice)' if len(mice) > 1 else ''
        dialog.commit = save
        place_beside(dialog, anchor, self)
        self.editor = dialog
        try:
            run_dialog(dialog)
        finally:
            self.editor = None
        if edit.saved:
            self.say(f'{CONTROL_NAMES[control]} → {done}', undo=self.undo)
        return edit.saved

    def also_other_box(self, dialog, profile, other, control, shifted):
        """The choice to save an assignment on the other mouse too, off where that mouse can't have it."""
        box = QCheckBox(f'Also apply to {MODEL_NAMES[other]}', dialog)
        normal = resolve_action(profile, other, control, stored=self.stored(other))
        triggers = shifted and normal is not None and normal.kind == 'hypershift'

        def sync(_index=0):
            if triggers:
                reason = f'{CONTROL_NAMES[control]} is the HyperShift trigger on {MODEL_NAMES[other]}.'
            elif other == MODELS[0] and dialog.kind.currentData() == 'device':
                reason = 'Native V3 controls are supported only on the Naga V3 Pro.'
            else:
                reason = ''
            if reason:
                box.setChecked(False)
            box.setEnabled(not reason)
            box.setToolTip(reason or f'Save this {"HyperShift" if shifted else "Standard"} assignment on both '
                           f'{MODEL_NAMES[OTHER[other]]} and {MODEL_NAMES[other]}')
        dialog.kind.currentIndexChanged.connect(sync)
        sync()
        return box

    def reset_override(self, model, control, shifted, identifier):
        profile = self.config.profiles.get(identifier)

        def read(target):
            return override(target, model, control, shifted)
        if profile is None or read(profile) is None:
            return False
        return self.change_profile(identifier, lambda p: set_override(p, model, control, shifted, None),
                                   f'{CONTROL_NAMES[control]} · Override removed', seen=(read, read(profile)), models=(model,))

    def copy_control(self, model, control, identifier, *, say=None):
        other = OTHER[model]
        return self.change_profile(identifier, lambda p: copy_layers(p, model, other, control),
                                   f'{CONTROL_NAMES[control]} copied to {MODEL_NAMES[other]} (both layers)',
                                   same=f'{CONTROL_NAMES[control]} is already the same on both mice', models=(other,), say=say)

    def edit_macro(self, use):
        profile = self.config.profiles[use.profile]
        model = use.model or MODELS[0]
        dialog = ActionDialog(use.action, self.config.profiles, self, model=model, control=use.control,
                              snapshot=self.hardware.snapshot, macro_library=self.macro_library)
        where = 'both mice' if use.model is None else MODEL_NAMES[use.model]
        dialog.setWindowTitle(f'{CONTROL_NAMES[use.control]} · {"HyperShift" if use.shifted else "Standard"} · '
                              f'{profile.name} · {where}')
        edit = OpenEdit(self, use.profile)
        dialog.commit = lambda action: edit.save(lambda p: set_at(p, use, action), lambda p: get_at(p, use),
                                                 models=(use.model,) if use.model else MODELS)
        run_dialog(dialog)
        self.macros_page.library.refresh()
        if edit.saved:
            self.say(f'{CONTROL_NAMES[use.control]} → {action_text(dialog.action, self.config.profiles)}', undo=self.undo)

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
        absent = 'Service unavailable' if self.service.trouble else 'Service not running'
        if state is None:
            self.service_label.setText(absent)
        else:
            self.service_label.setText('Service running · ' + ' · '.join(
                f'{SHORT_MODEL[m]} {LEVEL_WORDS[states[m].level]}' for m in MODELS))
        restyle(self.service_label, error=any(s.level == 'error' for s in states.values()),
                accent=all(s.level == 'active' for s in states.values()))
        self.service_label.setToolTip(plain('\n'.join(f'{MODEL_NAMES[m]}: {states[m].headline}' for m in MODELS)))
        if self.tray:
            lines = []
            for model in MODELS:
                profile = state['devices'][model].get('profile') if state else None
                name = (self.config.profiles[profile].name
                        if isinstance(profile, str) and profile in self.config.profiles else profile)
                level = battery_view(model, state['devices'][model] if state else None)
                summary = name if states[model].level == 'active' and name else states[model].headline
                lines.append(f'{SHORT_MODEL[model]}: {summary}' + (f' · {level.label}' if level.label else ''))
            self.tray.setToolTip('Gillete: ' + ('; '.join(lines) if state else absent.lower()))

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

    # ---- the window itself -------------------------------------------------------------------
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

    def in_sight(self, visible: bool):
        super().in_sight(visible)
        if not visible:
            self.discovery_timer.stop()
        elif not self.discovery_timer.isActive():
            self.discovery_timer.start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.brand.setVisible(self.width() >= 960)
        self.update_mouse_tabs()

    def unsaved(self):
        return super().unsaved() + [f'{topic} of the {MODEL_NAMES[model]}' for model, tab in self.mice.items() for topic in tab.unsaved()]

    def has_active_jobs(self) -> bool:
        """Whether a change is being made. A card that is only reading does not count: quitting waits for it."""
        jobs = [self.settings_page.job]
        for tab in self.mice.values():
            jobs += [owner.job for owner in (tab.dpi_card, tab.power_card, tab.power_card.tuning, tab.extras_card)]
        return super().has_active_jobs() or any(job is not None and job.changes for job in jobs)


def place_beside(dialog, anchor: QRect | None, window):
    """Open the editor next to the clicked label where the platform allows it."""
    if anchor is None:
        return
    fit(dialog)
    size = dialog.size()
    screen = (window.screen() or QApplication.primaryScreen()).availableGeometry()
    x = anchor.right() + 12
    if x + size.width() > screen.right():
        x = anchor.left() - size.width() - 12
    y = anchor.center().y() - 60
    x = max(screen.left(), min(x, screen.right() - size.width()))
    y = max(screen.top(), min(y, screen.bottom() - size.height()))
    dialog.move(x, y)
