"""Startup preferences do not activate or disable any current mouse session."""

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QLabel, QMessageBox, QPushButton, QVBoxLayout, QWidget

from .gui_a_parts import text
from .model import MODELS
from .startup import AutostartEntry
from .stop_shortcut import KEYS, MODIFIERS, StopShortcut


class StartupPanel(QWidget):
    saved = Signal()

    def __init__(self, store, parent=None, entry=None):
        super().__init__(parent)
        self.store = store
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
        self.mice = {}
        for model, name in zip(MODELS, ('Naga V2 HyperSpeed', 'Naga V3 Pro')):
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
        self.stop_key = QComboBox()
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

    def mice_dirty(self):
        return {m for m, box in self.mice.items() if box.isChecked()} != self.saved_mice

    def mice_changed(self):
        self.result.setText('Unsaved mouse choices' if self.mice_dirty() else '')

    def shortcut_changed(self):
        self.stop_result.setText('Unsaved shortcut' if self.chord() != self.saved_chord else '')

    def confirm_quit(self):
        sections = []
        if self.mice_dirty():
            sections.append('startup mouse choices')
        if self.chord() != self.saved_chord:
            sections.append('emergency shortcut')
        if not sections:
            return True
        buttons = QMessageBox.StandardButton
        reply = QMessageBox.question(self.window(), 'Unsaved settings',
                                     'Quit and discard changes to the ' + ' and '.join(sections) + '?',
                                     buttons.Discard | buttons.Cancel, buttons.Cancel)
        return reply == buttons.Discard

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

    def reload(self):
        try:
            config = self.store.read()
        except (OSError, ValueError):
            return
        # Saving either section or pinning a profile reloads the entire file.
        # Preserve a draft in the other section across that unrelated save.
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
        if mice_changed:
            self.mice_changed()
        if shortcut_changed:
            self.shortcut_changed()

    def chord(self):
        return '+'.join((*[mod for mod, box in self.stop_mods.items() if box.isChecked()],
                         self.stop_key.currentText()))

    def save_mice(self):
        try:
            config = self.store.read()
            config.startup_models = [m for m in MODELS if self.mice[m].isChecked()]
            self.store.save(config, expected_revision=config.revision, lock_timeout=2.0)
            self.saved_mice = set(config.startup_models)
            self.result.setText('Saved. Applies at the next service start; current software control is unchanged.')
            self.saved.emit()
        except (OSError, ValueError) as error:
            self.result.setText('Not saved: ' + str(error))

    def save_stop(self):
        try:
            chord = self.chord()
            config = self.store.read()
            config.emergency_shortcut = StopShortcut.parse(chord).label
            self.store.save(config, expected_revision=config.revision, lock_timeout=2.0)
            self.saved_chord = config.emergency_shortcut
            self.stop_result.setText('Saved ' + config.emergency_shortcut + '. Stop and restart the background service to apply; no desktop binding changed now.')
            self.saved.emit()
        except (OSError, ValueError) as error:
            self.stop_result.setText('Not saved: ' + str(error))
