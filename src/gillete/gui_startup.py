"""Startup preferences do not activate or disable any current mouse session."""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QMessageBox, QPushButton, QVBoxLayout, QWidget

from .gui_a_parts import text
from .gui_rules import ChangedElsewhere
from .gui_widgets import ComboBox, report
from .mapping_view import MODEL_NAMES
from .model import MODELS
from .startup import AutostartEntry
from .stop_shortcut import KEYS, MODIFIERS, StopShortcut


class StartupPanel(QWidget):
    saved = Signal()

    def __init__(self, store, parent=None, entry=None, commit=None):
        """commit is EditorWindow.commit of the window that has the profiles file open."""
        super().__init__(parent)
        self.store, self.commit = store, commit or self.commit_alone
        self.entry = entry or AutostartEntry(store.path)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        intro = QLabel('Start the tray and service at sign-in. Requires Hyprland and an XDG autostart manager such as UWSM.')
        intro.setWordWrap(True)
        layout.addWidget(intro)
        self.desktop = QCheckBox('Start with desktop')
        layout.addWidget(self.desktop)
        self.desktop_status = QLabel()
        self.desktop_status.setWordWrap(True)
        layout.addWidget(self.desktop_status)
        self.load_desktop()
        self.desktop.toggled.connect(self.set_desktop)
        layout.addSpacing(6)
        layout.addWidget(text('On service start', heading=True))
        label = QLabel('Enable software control for these mice next time. Test each mouse first and pause its other remapper.')
        label.setWordWrap(True)
        layout.addWidget(label)
        config = self.store.read()
        self.saved_mice = set(config.startup_models)
        self.saved_chord = config.emergency_shortcut
        # What a draft was started from. A save elsewhere moves the two above, not these.
        self.seen_mice, self.seen_chord = self.saved_mice, self.saved_chord
        self.mice = {}
        for model, name in MODEL_NAMES.items():
            box = QCheckBox(name)
            box.setChecked(model in config.startup_models)
            layout.addWidget(box)
            self.mice[model] = box
        save = QPushButton('Save startup mouse choices')
        save.clicked.connect(self.save_mice)
        layout.addWidget(save)
        self.result = QLabel()
        self.result.setWordWrap(True)
        layout.addWidget(self.result)
        layout.addSpacing(6)
        layout.addWidget(text('Emergency stop', heading=True))
        emergency = QLabel('Stops macros and releases generated keys. Restart the service to apply changes. '
                           'A shortcut already in use can prevent mouse activation.')
        emergency.setWordWrap(True)
        layout.addWidget(emergency)
        current = StopShortcut.parse(config.emergency_shortcut)
        choices = QHBoxLayout()
        self.stop_mods = {}
        for modifier in MODIFIERS:
            box = QCheckBox(modifier)
            box.setChecked(modifier in current.modifiers)
            choices.addWidget(box)
            self.stop_mods[modifier] = box
        self.stop_key = ComboBox()
        self.stop_key.setAccessibleName('Emergency stop key')
        self.stop_key.addItems(KEYS)
        self.stop_key.setCurrentText(current.key)
        choices.addWidget(self.stop_key)
        layout.addLayout(choices)
        self.save_stop_button = QPushButton('Save emergency shortcut')
        self.save_stop_button.clicked.connect(self.save_stop)
        layout.addWidget(self.save_stop_button)
        self.stop_result = QLabel()
        self.stop_result.setWordWrap(True)
        layout.addWidget(self.stop_result)
        layout.addStretch()
        for box in self.mice.values():
            box.toggled.connect(self.mice_changed)
        for box in self.stop_mods.values():
            box.toggled.connect(self.shortcut_changed)
        self.stop_key.currentTextChanged.connect(self.shortcut_changed)

    def chosen_mice(self):
        return {model for model, box in self.mice.items() if box.isChecked()}

    def mice_dirty(self):
        return self.chosen_mice() != self.saved_mice

    def mice_changed(self):
        self.result.setText('Unsaved mouse choices' if self.mice_dirty() else '')

    def shortcut_changed(self):
        self.stop_result.setText('Unsaved shortcut' if self.chord() != self.saved_chord else '')

    def unsaved(self):
        """The sections with changes that are not saved."""
        return [name for name, changed in (('startup mouse choices', self.mice_dirty()),
                                           ('emergency shortcut', self.chord() != self.saved_chord)) if changed]

    def load_desktop(self):
        self.desktop.blockSignals(True)
        try:
            enabled = self.entry.enabled()
            self.desktop.setChecked(enabled)
            self.desktop.setEnabled(True)
            self.desktop_status.setText('Enabled for the next desktop login.' if enabled else 'Desktop startup is off.')
        except (OSError, ValueError) as error:
            self.desktop.setEnabled(False)
            self.desktop_status.setText(str(error))
        finally:
            self.desktop.blockSignals(False)

    def set_desktop(self, enabled):
        try:
            self.entry.set_enabled(enabled)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, 'Cannot change desktop startup', str(error))
        self.load_desktop()
        report(self.desktop_status, self.desktop_status.text())

    def reload(self, config):
        """Show what is saved now, but keep a draft.

        Saving either section or pinning a profile reloads the entire file, so
        the other section's draft stays. When the draft's own section was saved
        elsewhere, the draft stays too, and its next Save is refused once.
        """
        mice_changed = self.saved_mice != set(config.startup_models)
        shortcut_changed = self.saved_chord != config.emergency_shortcut
        if not self.mice_dirty():
            for model, box in self.mice.items():
                box.setChecked(model in config.startup_models)
        if self.chord() == self.saved_chord:
            current = StopShortcut.parse(config.emergency_shortcut)
            for modifier, box in self.stop_mods.items():
                box.setChecked(modifier in current.modifiers)
            self.stop_key.setCurrentText(current.key)
        self.saved_mice = set(config.startup_models)
        self.saved_chord = config.emergency_shortcut
        if not self.mice_dirty():
            self.seen_mice = self.saved_mice
        if self.chord() == self.saved_chord:
            self.seen_chord = self.saved_chord
        if mice_changed:
            self.mice_changed()
        if shortcut_changed:
            self.shortcut_changed()

    def chord(self):
        return '+'.join((*[mod for mod, box in self.stop_mods.items() if box.isChecked()],
                         self.stop_key.currentText()))

    def commit_alone(self, change, *, seen):
        config = self.store.read()
        if seen[0](config) != seen[1]:
            self.reload(config)
            raise ChangedElsewhere
        change(config)
        self.store.save(config, expected_revision=config.revision, lock_timeout=2.0)

    def save_mice(self):
        chosen = [m for m in MODELS if self.mice[m].isChecked()]

        def change(config):
            config.startup_models = chosen
        try:
            self.commit(change, seen=(lambda config: set(config.startup_models), self.seen_mice))
            self.saved_mice = self.seen_mice = set(chosen)
            report(self.result, 'Saved. Applies at the next service start; current software control is unchanged.')
            self.saved.emit()
        except (OSError, ValueError) as error:
            if isinstance(error, ChangedElsewhere):
                self.seen_mice = self.saved_mice  # Said below, so saving once more replaces it.
            report(self.result, 'Not saved: ' + str(error), error=True)

    def save_stop(self):
        try:
            chord = StopShortcut.parse(self.chord()).label

            def change(config):
                config.emergency_shortcut = chord
            self.commit(change, seen=(lambda config: config.emergency_shortcut, self.seen_chord))
            self.saved_chord = self.seen_chord = chord
            report(self.stop_result, 'Saved ' + chord
                   + '. Stop and restart the background service to apply; no desktop binding changed now.')
            self.saved.emit()
        except (OSError, ValueError) as error:
            if isinstance(error, ChangedElsewhere):
                self.seen_chord = self.saved_chord
            report(self.stop_result, 'Not saved: ' + str(error), error=True)
