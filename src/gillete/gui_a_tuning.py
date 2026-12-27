"""Per-profile polling rate and pointer speed, in the power card. Works with or without the service."""

import asyncio

from PySide6.QtWidgets import QVBoxLayout

from .device_prefs import DevicePreferences, preference_path
from .gui_a_parts import labelled, push, text
from .gui_a_settings_card import SettingSpin, combo, row
from .gui_jobs import HardwareJob
from .gui_widgets import FocusReturn, report
from .profile_selection import change_preferences

POLLING_CHOICES = (('Leave as it is', None), ('125 Hz (max battery)', 125),
                   ('500 Hz (balanced)', 500), ('1000 Hz (gaming)', 1000))


class ProfileTuning:
    def __init__(self, tab, frame):
        self.tab, self.model, self.frame = tab, tab.model, frame
        self.job = None
        self.focus = FocusReturn(frame)
        self._prefs_token = None
        self._prefs: DevicePreferences | None = None
        self.shown: tuple[int | None, int] = (None, 100)  # What was saved when the boxes were filled.
        self.profile: str | None = None  # The profile they were filled for.
        self.drafts: dict = {}  # For other profiles: the unsaved choices, and what was saved then.
        self.layout = QVBoxLayout()
        self.layout.setSpacing(12)
        self.layout.addWidget(text('Per-profile polling and sensitivity', heading=True))
        self.layout.addWidget(text('Tune receiver polling rate and instant software pointer speed per profile. '
                                   'Polling writes are debounced to protect flash; sensitivity applies instantly '
                                   'with zero flash writes. A profile without a polling rate leaves the mouse at the '
                                   'last one, so give the profile you come back to a rate as well.',
                                   muted=True, small=True, wrap=True))
        controls = row(8)
        self.profile_picker = combo(())
        self.profile_picker.currentIndexChanged.connect(self.load)
        labelled(controls, 'Profile', self.profile_picker, 'Profile to tune')
        self.polling = combo(POLLING_CHOICES)
        labelled(controls, 'Polling', self.polling, 'Per-profile polling rate')
        self.sensitivity = SettingSpin(25, 300, step=5)
        self.sensitivity.setValue(100)
        self.sensitivity.setSuffix('%')
        labelled(controls, 'Speed (%)', self.sensitivity, 'Per-profile pointer sensitivity percentage')
        self.save_button = push('Save profile tuning', self.save, small=True)
        controls.addWidget(self.save_button)
        controls.addStretch(1)
        self.layout.addLayout(controls)
        self.message = text(wrap=True)  # Its own: the card may be reading the mouse meanwhile.
        self.message.setProperty('warning', True)
        self.layout.addWidget(self.message)
        self.summary = text(muted=True, small=True, wrap=True)
        self.layout.addWidget(self.summary)
        self.sync_profiles()

    def preferences(self) -> DevicePreferences:
        """The saved choices, read again only when the file changed: this runs on every status update."""
        path = preference_path(self.tab.editor_window.store.path)
        try:
            found = path.stat()
            token = (found.st_ino, found.st_mtime_ns, found.st_size)
        except OSError:
            token = 'missing'
        if self._prefs is None or self._prefs_token != token:
            prefs = DevicePreferences(path)
            prefs.load()
            self._prefs, self._prefs_token = prefs, token
        return self._prefs

    def saved_choices(self) -> tuple[int | None, int]:
        """The polling rate and pointer speed saved for the profile shown."""
        pid, prefs = self.profile, self.preferences()
        return (prefs.polling_target(self.model, pid), prefs.sensitivity_target(self.model, pid)) if pid else (None, 100)

    def choices(self):
        return self.polling.currentData(), self.sensitivity.value()

    def unsaved(self):
        return bool(self.drafts) or self.choices() != self.shown

    def sync_profiles(self):
        wanted = [(pid, profile.name) for pid, profile in self.tab.editor_window.config.profiles.items()]
        picker = self.profile_picker
        if [(picker.itemData(i), picker.itemText(i)) for i in range(picker.count())] == wanted:
            self.update_summary()
            return
        selected = picker.currentData() or self.tab.profile_id()
        picker.blockSignals(True)
        picker.clear()
        for pid, name in wanted:
            picker.addItem(name, pid)
        picker.setCurrentIndex(max(0, picker.findData(selected)))
        picker.blockSignals(False)
        self.load()

    def load(self):
        """Show the picked profile. Unsaved choices for the one before are kept until it is picked again."""
        if self.choices() != self.shown:
            self.drafts[self.profile] = self.choices(), self.shown
        self.drafts = {pid: draft for pid, draft in self.drafts.items() if pid in self.tab.editor_window.config.profiles}
        self.profile = self.profile_picker.currentData()
        saved = self.saved_choices()
        self.show_choices(*self.drafts.pop(self.profile, (saved, saved)))
        self.update_summary()

    def show_choices(self, chosen, saved):
        self.shown = saved
        self.polling.setCurrentIndex(max(0, self.polling.findData(chosen[0])))
        self.sensitivity.setValue(chosen[1])

    def follow_changes(self):
        """Show what was saved elsewhere, except in a box the user has already changed."""
        saved = self.saved_choices()
        if saved != self.shown:
            self.show_choices([mine if mine != before else now for mine, before, now
                               in zip(self.choices(), self.shown, saved, strict=True)], saved)

    def update_summary(self):
        self.follow_changes()
        profiles, prefs = self.tab.editor_window.config.profiles, self.preferences()
        polling, speed = prefs.profile_polling(self.model), prefs.profile_sensitivity(self.model)
        parts = []
        for pid in sorted(set(polling) | set(speed)):
            values = [f'{polling[pid]} Hz'] if pid in polling else []
            values += [f'{speed[pid]}% speed'] if pid in speed else []
            parts.append(f"{profiles[pid].name if pid in profiles else '(deleted)'}: {', '.join(values)}")
        self.summary.setText('Active overrides: ' + ' · '.join(parts) if parts
                             else 'No per-profile polling or speed overrides set yet.')

    def save(self):
        pid = self.profile
        if not pid or self.job is not None:
            return
        self.follow_changes()
        rate, speed = self.choices()
        store, model, requests = self.tab.editor_window.store, self.model, []
        # Only what was changed here: the other one may be changed elsewhere right now.
        if rate != self.shown[0]:
            requests.append(('polling-profile', model, {'profile': pid, 'polling': rate}))
        if speed != self.shown[1]:
            requests.append(('sensitivity-profile', model, {'profile': pid, 'sensitivity': None if speed == 100 else speed}))
        if not requests:
            report(self.message, 'Nothing to save: these are the saved choices.')
            return

        def change(prefs):
            for command, _model, settings in requests:
                if command == 'polling-profile':
                    prefs.set_profile_polling(model, pid, settings['polling'])
                else:
                    prefs.set_profile_sensitivity(model, pid, settings['sensitivity'])
        self.job = HardwareJob(lambda: asyncio.run(change_preferences(store, requests, change)), self.frame)
        self.job.succeeded.connect(self.saved)
        self.job.failed.connect(lambda error: report(self.message, f'Could not save profile tuning: {error}', error=True))
        self.job.finished.connect(self.finished)
        with self.focus.leaving():
            for widget in (self.profile_picker, self.save_button):
                widget.setEnabled(False)
        self.message.setText('Saving profile tuning…')
        self.job.start()

    def saved(self, answer):
        self._prefs_token = None
        report(self.message, 'Saved. Takes effect when the service starts.' if answer is None else
               answer.get('warning') or 'Saved and active in the running service.')
        self.update_summary()

    def finished(self):
        if self.job is not None:
            self.job.deleteLater()
            self.job = None
        for widget in (self.profile_picker, self.save_button):
            widget.setEnabled(True)
        self.focus.back()
