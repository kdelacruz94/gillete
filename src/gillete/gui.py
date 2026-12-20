"""Native editor; service startup is opt-in and mouse-memory writes are explicit."""

from __future__ import annotations

from copy import deepcopy
import asyncio
from pathlib import Path
import shlex
import sys
from typing import cast
from uuid import uuid4

from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QIcon, QKeySequence, QShortcut, QStandardItemModel
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMainWindow, QMenu,
    QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QSpinBox, QTabWidget,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .gui_a_parts import mouse_mark
from .gui_a_style import SHEET, palette
from .gui_review import review_table
from .gui_diagnostics import DiagnosticsPanel
from .device_action_support import support as device_action_support
from .gui_profile_transfer import ImportPreview
from .gui_profile_from_mouse import MouseProfileReview
from .profile_from_mouse import MouseProfileDraft
from .profile_transfer import duplicate as duplicate_profile, export_document, plan_import, read_bundle, write_export
from .examples import example_profiles
from .gui_recording import RecordingDialog
from .gui_hardware import HardwareJob, HardwarePanel
from .gui_service import HyperShiftMonitor, ServicePanel
from .gui_controls import ControlSelector
from .gui_applications import ApplicationPicker
from .gui_rule_preview import RulePreviewDialog
from .gui_startup import StartupPanel
from .gui_tray import TrayMenu
from .gui_launch import InstalledApplicationPicker
from .gui_presets import (CLUTCH_PRESETS, MACRO_INSERT_ITEMS, MEDIA_PRESETS, MOUSE_PRESETS, SHORTCUT_PRESETS,
                          KeyCaptureButton, initial_mouse_preset, initial_ui_kind,
                          mouse_preset_action, mouse_preset_is_repeat, text_to_macro)
from .gui_standalone import StandaloneDialog
from .applications import desktop_application
from .focus import query_windows
from .hypershift import PULSE_CONTROLS, availability, resolve_action
from .model import (CLUTCH_DEFAULT, Action, ConfigurationError, Layers, MODEL_CONTROLS, MODELS,
                    Profile, STANDALONE_KINDS, Step, open_url, sequence, url_target)
from .mapping_view import (MODEL_NAMES, editing_action, explicit_action, rows as mapping_rows,
                           scoped_profile, view as mapping_view)
from .profiles import ConflictError, ProfileStore, Rule
from .recorder import replace_delays
from .shortcuts import describe, friendly_key, parse_chord, parse_key, parse_sequence
from .stored_actions import from_snapshot


def button(text, callback, layout):
    result = QPushButton(text)
    result.clicked.connect(callback)
    layout.addWidget(result)
    return result


def spin(value, low=1, high=3600000):
    widget = QSpinBox()
    widget.setRange(low, high)
    widget.setValue(value)
    return widget


def overridden(view):
    """True when a mapping's effective value comes from the mouse's own override."""
    return 'This mouse’s override' in view.source


class ActionDialog(QDialog):
    also_other: QCheckBox | None

    def __init__(self, action: Action, profiles, parent=None, *, standalone_model=None, control=None, model=None, snapshot=None, macro_library=None):
        super().__init__(parent)
        self.action = action
        self.standalone_model, self.control = standalone_model, control
        self.action_model, self.snapshot = model, snapshot
        self.macro_library = macro_library
        self.setWindowTitle("Edit assignment")
        self.displayed_kind = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.form = form
        layout.addLayout(form)
        self.kind = QComboBox()
        for label, kind in [("Keep stored mouse assignment", "passthrough"), ("Disabled", "disabled"),
                            ("Keyboard key / chord", "keys"), ("Multimedia", "ui:media"),
                            ("Mouse function", "ui:mouse"), ("Desktop shortcut", "ui:shortcut"),
                            ("Type text snippet", "ui:text"), ("Scroll", "scroll"),
                            ("Sensitivity / DPI", "dpi"), ("Macro sequence", "macro"),
                            ("Turbo", "turbo"), ("HyperShift", "hypershift"),
                            ("Switch profile", "profile"), ("Launch program / URL", "launch"),
                            ("Native V3 control", "device")]:
            if standalone_model:
                if kind not in STANDALONE_KINDS and kind not in ('ui:media', 'ui:mouse', 'ui:shortcut'):
                    continue
                if kind == 'device' and standalone_model != MODELS[1]:
                    continue
            elif kind == 'device' and model == MODELS[0] and action.kind != 'device':
                continue
            self.kind.addItem(label, kind)
        initial_kind = initial_ui_kind(action, standalone_model=standalone_model)
        self.kind.setCurrentIndex(max(0, self.kind.findData(initial_kind)))
        form.addRow("Action", self.kind)
        self.hint = QLabel()
        self.hint.setProperty('muted', True)
        self.hint.setWordWrap(True)
        form.addRow(self.hint)
        self.keys = QLineEdit("+".join(friendly_key(k) for k in action.keys))
        self.keys.setPlaceholderText("One chord, e.g. Ctrl+K, VolumeUp or LeftClick")
        self.keys_row = QWidget()
        keys_layout = QHBoxLayout(self.keys_row)
        keys_layout.setContentsMargins(0, 0, 0, 0)
        keys_layout.addWidget(self.keys, 1)
        self.capture_button = KeyCaptureButton(self.keys_row)
        self.capture_button.captured.connect(self.keys.setText)
        keys_layout.addWidget(self.capture_button)
        form.addRow("Key or chord", self.keys_row)
        self.media_action = QComboBox()
        self.media_action.setAccessibleName('Multimedia control')
        for label, key_name, onboard_ok in MEDIA_PRESETS:
            if standalone_model and not onboard_ok:
                continue
            self.media_action.addItem(label, key_name)
        if action.kind == 'keys' and len(action.keys) == 1:
            idx = self.media_action.findData(action.keys[0])
            if idx >= 0:
                self.media_action.setCurrentIndex(idx)
        form.addRow("Multimedia control", self.media_action)
        self.mouse_action = QComboBox()
        self.mouse_action.setAccessibleName('Mouse function')
        for label, preset_id, onboard_ok, needs_hold in MOUSE_PRESETS:
            if standalone_model and not onboard_ok:
                continue
            if needs_hold and control in PULSE_CONTROLS:
                continue
            self.mouse_action.addItem(label, preset_id)
        mouse_idx = self.mouse_action.findData(initial_mouse_preset(action))
        if mouse_idx >= 0:
            self.mouse_action.setCurrentIndex(mouse_idx)
        form.addRow("Mouse function", self.mouse_action)
        self.shortcut_action = QComboBox()
        self.shortcut_action.setAccessibleName('Desktop shortcut')
        for label, chord in SHORTCUT_PRESETS:
            self.shortcut_action.addItem(label, chord)
        if action.kind == 'keys':
            for i in range(self.shortcut_action.count()):
                if self.shortcut_action.itemData(i) == action.keys:
                    self.shortcut_action.setCurrentIndex(i)
                    break
        form.addRow("Desktop shortcut", self.shortcut_action)
        self.snippet_text = QPlainTextEdit()
        self.snippet_text.setPlaceholderText('Text to type (US layout; tabs and newlines supported), e.g. hello@example.com')
        self.snippet_text.setAccessibleName('Text snippet to type')
        self.snippet_text.setTabChangesFocus(False)
        self.snippet_text.setFixedHeight(72)
        self.snippet_delay = spin(12, 0, 500)
        self.snippet_delay.setSuffix(' ms')
        self.snippet_delay.setAccessibleName('Typing delay per keystroke')
        form.addRow("Text to type", self.snippet_text)
        form.addRow("Keystroke delay", self.snippet_delay)
        self.scroll_axis = QComboBox()
        self.scroll_axis.addItem("Vertical (+ up / − down)", "REL_WHEEL")
        self.scroll_axis.addItem("Horizontal (+ right / − left)", "REL_HWHEEL")
        self.scroll_axis.setCurrentIndex(self.scroll_axis.findData(action.axis))
        self.scroll_amount = spin(action.value if action.kind == 'scroll' else 1, -120, 120)
        form.addRow("Scroll direction", self.scroll_axis)
        form.addRow("Scroll amount", self.scroll_amount)
        self.dpi_direction = QComboBox()
        self.dpi_direction.addItem("Next stage", "up")
        self.dpi_direction.addItem("Previous stage", "down")
        if not standalone_model:
            self.dpi_direction.addItem("Cycle stage up (wrap around)", "cycle_up")
            self.dpi_direction.addItem("Cycle stage down (wrap around)", "cycle_down")
            if control not in PULSE_CONTROLS:
                self.dpi_direction.addItem("Sensitivity clutch (while held)", "clutch")
                self.dpi_direction.addItem("On-the-fly sensitivity (hold + scroll)", "on_the_fly")
        dpi_idx = self.dpi_direction.findData(action.target) if action.kind == 'dpi' else 0
        self.dpi_direction.setCurrentIndex(max(0, dpi_idx))
        form.addRow("Sensitivity action", self.dpi_direction)
        self.clutch_percent = spin(action.value if action.kind == 'dpi' and action.target == 'clutch' else CLUTCH_DEFAULT,
                                   5, 200)
        self.clutch_percent.setSingleStep(5)
        self.clutch_percent.setSuffix('%')
        self.clutch_percent.setAccessibleName('Clutch sensitivity percentage')
        self.clutch_row = QWidget()
        clutch_layout = QHBoxLayout(self.clutch_row)
        clutch_layout.setContentsMargins(0, 0, 0, 0)
        clutch_layout.addWidget(self.clutch_percent)
        for pct in CLUTCH_PRESETS:
            preset_btn = button(f'{pct}%', lambda _checked=False, p=pct: self.clutch_percent.setValue(p), clutch_layout)
            preset_btn.setProperty('small', True)
            preset_btn.setAutoDefault(False)
        clutch_layout.addStretch(1)
        form.addRow("Clutch sensitivity", self.clutch_row)
        self.device_action = QComboBox()
        self.device_action.addItem('Cycle wheel mode', 'wheel_mode_cycle')
        self.device_action.addItem('Cycle onboard profile', 'onboard_profile_cycle')
        if not standalone_model:
            self.device_action.addItem('Next HyperScroll preset', 'scroll_stage_up')
            self.device_action.addItem('Previous HyperScroll preset', 'scroll_stage_down')
        self.device_action.setCurrentIndex(max(0, self.device_action.findData(action.target)))
        form.addRow('Native device action', self.device_action)
        self.support_note = QLabel()
        self.support_note.setWordWrap(True)
        self.support_note.setTextFormat(Qt.TextFormat.PlainText)
        form.addRow('Software use', self.support_note)
        self.playback = QComboBox()
        for label, mode in [("Once", "once"), ("Fixed count", "count"),
                            ("While held", "held"), ("Toggle on/off", "toggle")]:
            if mode == 'held' and control in PULSE_CONTROLS and not standalone_model:
                continue
            self.playback.addItem(label, mode)
        self.playback.setCurrentIndex(max(0, self.playback.findData(action.playback)))
        form.addRow("Playback", self.playback)
        self.count = spin(action.count, 1, 1000000)
        self.interval = spin(action.interval_ms, 0 if action.kind == 'macro' else 1)
        self.press = spin(action.press_ms, 1, 60000)
        form.addRow("Repeat count", self.count)
        self.interval.setToolTip('Turbo and repeat scroll use the full interval between events. '
                                 'Macros add this gap between iterations, after their existing wait steps.')
        form.addRow("Turbo interval / extra macro gap (ms)", self.interval)
        form.addRow("Turbo press duration (ms)", self.press)
        self.target = QComboBox()
        self.target.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        for profile in profiles.values():
            self.target.addItem(profile.name, profile.id)
        for label, special in (("Cycle next profile", ":next"),
                               ("Cycle previous profile", ":prev"),
                               ("Return to Automatic (unpin)", ":automatic")):
            self.target.addItem(label, special)
        index = self.target.findData(action.target)
        if index >= 0:
            self.target.setCurrentIndex(index)
        form.addRow("Destination profile", self.target)
        existing_url = url_target(action)
        self.launch_type = QComboBox()
        self.launch_type.addItem('Executable or script', 'command')
        self.launch_type.addItem('Installed application', 'desktop')
        self.launch_type.addItem('Website / URL', 'url')
        self.launch_type.setCurrentIndex(1 if action.desktop_id else 2 if existing_url else 0)
        form.addRow('Launch using', self.launch_type)
        self.argv = QLineEdit('' if existing_url else shlex.join(action.argv))
        self.argv.setPlaceholderText('/usr/bin/editor "my file"')
        self.command_row = QWidget()
        command_layout = QHBoxLayout(self.command_row)
        command_layout.setContentsMargins(0, 0, 0, 0)
        command_layout.addWidget(self.argv, 1)
        button('Browse…', self.choose_program, command_layout)
        form.addRow("Program and arguments", self.command_row)
        self.url = QLineEdit(existing_url)
        self.url.setPlaceholderText('https://example.com')
        self.url.setAccessibleName('Website URL')
        form.addRow('Website URL', self.url)
        self.desktop_id = action.desktop_id
        self.desktop_name = QLineEdit()
        self.desktop_name.setReadOnly(True)
        self.desktop_name.setPlaceholderText('Choose an installed application')
        if action.desktop_id:
            try:
                self.desktop_name.setText(desktop_application(action.desktop_id).get_display_name())
            except (OSError, ValueError, RuntimeError):
                self.desktop_name.setText('Unavailable: ' + action.desktop_id)
            self.desktop_name.setToolTip(action.desktop_id)
        self.desktop_row = QWidget()
        desktop_layout = QHBoxLayout(self.desktop_row)
        desktop_layout.setContentsMargins(0, 0, 0, 0)
        desktop_layout.addWidget(self.desktop_name, 1)
        button('Choose application…', self.choose_desktop, desktop_layout)
        form.addRow('Application', self.desktop_row)
        self.sequence_text = QLineEdit()
        self.sequence_text.setAccessibleName('Chords to build into steps')
        self.sequence_text.setPlaceholderText("Alt+H, O, A   or   Ctrl+B, Alt+S")
        self.macro_caption = QLabel("Separate chords with commas. Build steps replaces the table.")
        self.macro_caption.setWordWrap(True)
        layout.addWidget(self.macro_caption)
        row = QHBoxLayout()
        self.macro_build = row
        row.addWidget(self.sequence_text)
        self.build_button = button("Build steps", self.build, row)
        self.build_button.setEnabled(False)
        self.sequence_text.textChanged.connect(lambda value: self.build_button.setEnabled(bool(value.strip())))
        button("Record…", self.record, row)
        layout.addLayout(row)
        self.sequence_timing = QHBoxLayout()
        self.sequence_hold = spin(40, 1, 60000)
        self.sequence_gap = spin(100, 0, 3_600_000)
        for label, widget in (('Key hold (ms)', self.sequence_hold), ('Between chords (ms)', self.sequence_gap)):
            widget.setAccessibleName(label)
            self.sequence_timing.addWidget(QLabel(label))
            self.sequence_timing.addWidget(widget)
        layout.addLayout(self.sequence_timing)
        self.steps = QTableWidget(0, 3)
        self.steps.setAccessibleName('Macro steps')
        self.steps.setAlternatingRowColors(True)
        self.steps.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.steps.setHorizontalHeaderLabels(["Operation", "Key / axis", "Delay (ms) / amount"])
        self.steps.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.steps)
        self.load_steps(action.steps)
        tools = QHBoxLayout()
        self.macro_tools = tools
        button("Add step", lambda: self.add_step(Step("wait", milliseconds=100)), tools)
        self.insert_button = QPushButton('Insert…')
        self.insert_button.setAutoDefault(False)
        insert_menu = QMenu(self.insert_button)
        for item_label, item_steps in MACRO_INSERT_ITEMS:
            insert_menu.addAction(item_label, lambda _checked=False, st=item_steps: self.insert_macro_steps(st))
        self.insert_button.setMenu(insert_menu)
        tools.addWidget(self.insert_button)
        button("Remove step", self.remove_step, tools)
        button("Move up", lambda: self.move_step(-1), tools)
        button("Move down", lambda: self.move_step(1), tools)
        button('Replace delays…', self.retime, tools)
        self.library_button = None
        if self.macro_library is not None:
            self.library_button = QPushButton('Library…')
            self.library_button.setAutoDefault(False)
            self.library_menu = QMenu(self.library_button)
            self.library_menu.aboutToShow.connect(self.populate_library_menu)
            self.library_button.setMenu(self.library_menu)
            tools.addWidget(self.library_button)
        layout.addLayout(tools)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setProperty('error', True)
        self.error.setAccessibleName('Assignment error')
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        save = buttons.button(QDialogButtonBox.StandardButton.Save)
        save.setProperty('primary', True)
        save.setDefault(True)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.kind.currentIndexChanged.connect(self.refresh)
        self.launch_type.currentIndexChanged.connect(self.refresh)
        self.playback.currentIndexChanged.connect(self.refresh)
        self.device_action.currentIndexChanged.connect(self.refresh)
        self.dpi_direction.currentIndexChanged.connect(self.refresh)
        self.mouse_action.currentIndexChanged.connect(self.refresh)
        self.refresh()

    def refresh(self):
        kind = self.kind.currentData()
        if kind not in {'keys', 'turbo'}:
            self.capture_button.cancel_capture()
        is_clutch = kind == 'dpi' and self.dpi_direction.currentData() == 'clutch'
        is_otf = kind == 'dpi' and self.dpi_direction.currentData() == 'on_the_fly'
        mouse_repeat = kind == 'ui:mouse' and mouse_preset_is_repeat(self.mouse_action.currentData() or '')
        scroll_playback = kind == 'scroll' and not self.standalone_model
        self.hint.setText({
            'passthrough': 'Leave this layer to the mouse. Its stored assignment is preserved.',
            'disabled': 'Pressing this button on this layer will do nothing.',
            'keys': 'Type a chord or click Capture and press the keys. For a sequence, choose Macro sequence.',
            'ui:media': 'Send volume, microphone, playback or brightness controls. Works on scroll wheels in HyperShift.',
            'ui:mouse': 'Send standard mouse buttons, double click, or single/continuous scroll.',
            'ui:shortcut': 'Common desktop and browser keyboard shortcuts. Saved as a standard key chord.',
            'ui:text': 'Type a short ASCII text snippet via virtual keystrokes (US keyboard layout, supports Tab and Enter, never touches clipboard).',
            'turbo': 'Repeat the chord at the chosen interval. Press duration must be shorter than the interval.',
            'hypershift': ('Hold this button to activate the second layer.' if self.standalone_model else
                           'Activate the second layer while held, or toggle it with each press.'),
            'profile': 'Switch to a saved profile, cycle through profiles, or return to automatic window rules.',
            'launch': 'Launch an installed application, an executable with arguments, or open a web URL. No shell is used.',
            'scroll': ('Emit one scroll step in mouse memory.' if self.standalone_model else
                       'Use a positive or negative amount to choose direction. Choose While held or Toggle for continuous scrolling.'),
            'dpi': ('Temporarily scale pointer speed while held (pure software, zero flash wear or latency).' if is_clutch else
                    'Hold this button and scroll wheel up or down to step DPI stages live.' if is_otf else
                    'Move or cycle between the DPI stages configured on the mouse.'),
            'device': 'Use the built-in function on supported Naga V3 connections.',
        }.get(kind, ''))
        self.hint.setVisible(bool(self.hint.text()))
        interval_label = self.form.labelForField(self.interval)
        if isinstance(interval_label, QLabel):
            interval_label.setText(
                'Repeat interval (ms)' if kind in ('turbo', 'scroll', 'ui:mouse') else 'Gap between repeats (ms)')
        playback_model = cast(QStandardItemModel, self.playback.model())
        once_item = playback_model.item(self.playback.findData('once'))
        count_item = playback_model.item(self.playback.findData('count'))
        if once_item is not None:
            once_item.setEnabled(kind in ('macro', 'scroll'))
        if count_item is not None:
            count_item.setEnabled(kind == 'macro')
        if self.standalone_model:
            toggle_item = playback_model.item(self.playback.findData('toggle'))
            if toggle_item is not None:
                toggle_item.setEnabled(kind not in ('hypershift', 'scroll'))
            if kind == 'hypershift' and self.playback.currentData() != 'held':
                self.playback.setCurrentIndex(self.playback.findData('held'))
            elif kind == 'scroll' and self.playback.currentData() != 'once':
                self.playback.setCurrentIndex(self.playback.findData('once'))
        elif kind == 'scroll' and self.playback.currentData() == 'count':
            self.playback.setCurrentIndex(self.playback.findData('once'))
        state = None
        if self.action_model and not self.standalone_model and kind in ('dpi', 'device'):
            target = self.dpi_direction.currentData() if kind == 'dpi' else self.device_action.currentData()
            preview_action = Action(kind, target=target,
                                    value=self.clutch_percent.value() if kind == 'dpi' and target == 'clutch' else 1)
            state = device_action_support(preview_action, self.action_model, self.snapshot)
        self.support_note.setText(state.text if state else '')
        self.form.setRowVisible(self.support_note, state is not None)
        self.keys.setEnabled(kind in {"keys", "turbo"})
        self.capture_button.setEnabled(kind in {"keys", "turbo"})
        self.media_action.setEnabled(kind == 'ui:media')
        self.mouse_action.setEnabled(kind == 'ui:mouse')
        self.shortcut_action.setEnabled(kind == 'ui:shortcut')
        self.snippet_text.setEnabled(kind == 'ui:text')
        self.snippet_delay.setEnabled(kind == 'ui:text')
        self.target.setEnabled(kind == "profile")
        self.argv.setEnabled(kind == "launch")
        self.url.setEnabled(kind == "launch")
        self.form.setRowVisible(self.launch_type, kind == 'launch')
        self.form.setRowVisible(self.command_row, kind == 'launch' and self.launch_type.currentData() == 'command')
        self.form.setRowVisible(self.desktop_row, kind == 'launch' and self.launch_type.currentData() == 'desktop')
        self.form.setRowVisible(self.url, kind == 'launch' and self.launch_type.currentData() == 'url')
        self.scroll_axis.setEnabled(kind == "scroll")
        self.scroll_amount.setEnabled(kind == "scroll")
        self.dpi_direction.setEnabled(kind == "dpi")
        self.clutch_percent.setEnabled(is_clutch)
        self.device_action.setEnabled(kind == 'device')
        self.steps.setEnabled(kind == "macro")
        self.steps.setVisible(kind == 'macro')
        self.macro_caption.setVisible(kind == 'macro')
        for row in (self.macro_build, self.sequence_timing, self.macro_tools):
            for index in range(row.count()):
                item = row.itemAt(index)
                widget = item.widget() if item is not None else None
                if widget is not None:
                    widget.setVisible(kind == 'macro')
        self.playback.setEnabled(kind in {"macro", "turbo", "hypershift"} or scroll_playback)
        self.count.setEnabled(kind == "macro")
        show_interval = (kind == 'turbo'
                         or kind == 'macro' and self.playback.currentData() != 'once'
                         or scroll_playback and self.playback.currentData() != 'once'
                         or mouse_repeat)
        self.interval.setEnabled(show_interval)
        self.interval.setMinimum(0 if kind == 'macro' else 1)
        self.press.setEnabled(kind == "turbo")
        if kind in {"turbo", "hypershift"} and self.playback.currentData() not in {"held", "toggle"}:
            default = 'toggle' if self.control in PULSE_CONTROLS and not self.standalone_model else 'held'
            self.playback.setCurrentIndex(self.playback.findData(default))
        for widget, visible in (
                (self.keys_row, kind in {'keys', 'turbo'}),
                (self.media_action, kind == 'ui:media'),
                (self.mouse_action, kind == 'ui:mouse'),
                (self.shortcut_action, kind == 'ui:shortcut'),
                (self.snippet_text, kind == 'ui:text'),
                (self.snippet_delay, kind == 'ui:text'),
                (self.target, kind == 'profile'),
                (self.scroll_axis, kind == 'scroll'), (self.scroll_amount, kind == 'scroll'),
                (self.dpi_direction, kind == 'dpi'), (self.clutch_row, is_clutch),
                (self.device_action, kind == 'device'),
                (self.playback, kind in {'macro', 'turbo', 'hypershift'} or scroll_playback),
                (self.count, kind == 'macro' and self.playback.currentData() == 'count'),
                (self.interval, show_interval),
                (self.press, kind == 'turbo')):
            self.form.setRowVisible(widget, visible)
        if self.displayed_kind != kind:
            self.displayed_kind = kind
            self.error.clear()
            dialog_layout = self.layout()
            if dialog_layout is not None:
                dialog_layout.activate()
            self.resize(710 if kind == 'macro' else 570, 610 if kind == 'macro' else self.sizeHint().height())

    def choose_program(self):
        filename, _ = QFileDialog.getOpenFileName(self, 'Choose an executable or script')
        if filename:
            try:
                arguments = shlex.split(self.argv.text())[1:]
            except ValueError:
                arguments = []
            self.argv.setText(shlex.join([filename, *arguments]))

    def choose_desktop(self):
        try:
            dialog = InstalledApplicationPicker(self, selected=self.desktop_id)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                app = dialog.selected()
                self.desktop_id = app.identifier
                self.desktop_name.setText(app.name)
                self.desktop_name.setToolTip(app.identifier)
        except (OSError, ValueError, RuntimeError) as error:
            self.error.setText(str(error))

    def add_step(self, step, *, row: int | None = None):
        target = self.steps.rowCount() if row is None else max(0, min(row, self.steps.rowCount()))
        self.steps.insertRow(target)
        kind = QComboBox()
        kind.setAccessibleName(f'Step {target + 1} operation')
        kind.addItems(["down", "up", "wait", "relative"])
        kind.setCurrentText(step.kind)
        self.steps.setCellWidget(target, 0, kind)
        text = friendly_key(step.key) if step.key else step.axis
        self.steps.setItem(target, 1, QTableWidgetItem(text))
        self.steps.setItem(target, 2, QTableWidgetItem(str(step.milliseconds if step.kind == "wait" else step.value)))
        return target

    def load_steps(self, steps):
        self.steps.setRowCount(0)
        for step in steps:
            self.add_step(step)

    def read_steps(self):
        result = []
        for row in range(self.steps.rowCount()):
            kind = cast(QComboBox, self.steps.cellWidget(row, 0)).currentText()
            key_item = self.steps.item(row, 1)
            val_item = self.steps.item(row, 2)
            text = key_item.text().strip() if key_item is not None else ''
            value = val_item.text().strip() if val_item is not None else ''
            if kind in {"down", "up"}:
                result.append(Step(kind, key=parse_key(text)))
            elif kind == "wait":
                result.append(Step(kind, milliseconds=int(value)))
            else:
                result.append(Step(kind, axis=text, value=int(value)))
        return tuple(result)

    def build(self):
        try:
            action = sequence(*parse_sequence(self.sequence_text.text()),
                              press_ms=self.sequence_hold.value(), gap_ms=self.sequence_gap.value())
            self.load_steps(action.steps)
            self.kind.setCurrentIndex(self.kind.findData("macro"))
            self.sequence_text.clear()
            self.error.clear()
            return True
        except ValueError as error:
            self.error.setText(str(error))
            self.sequence_text.setFocus()
            return False

    def retime(self):
        value, accepted = QInputDialog.getInt(self, 'Replace macro delays',
                                             'Set every existing delay to (ms):', 100, 0, 3_600_000)
        if not accepted:
            return
        try:
            steps = self.read_steps()
            if not any(step.kind == 'wait' for step in steps):
                self.error.setText('This macro has no delay steps. Use Add step to insert one.')
                return
            self.load_steps(replace_delays(steps, value))
            self.error.clear()
        except ValueError as error:
            self.error.setText(str(error))

    def record(self):
        dialog = RecordingDialog(self)
        if dialog.exec() and dialog.action:
            self.sequence_text.clear()
            self.load_steps(dialog.action.steps)
            self.kind.setCurrentIndex(self.kind.findData("macro"))

    def remove_step(self):
        if self.steps.currentRow() >= 0:
            self.steps.removeRow(self.steps.currentRow())

    def insert_macro_steps(self, steps):
        current = self.steps.currentRow()
        pos = (current + 1) if current >= 0 else self.steps.rowCount()
        for offset, step in enumerate(steps):
            self.add_step(step, row=pos + offset)
        if steps:
            self.steps.selectRow(pos + len(steps) - 1)
        self.error.clear()

    def populate_library_menu(self):
        self.library_menu.clear()
        if self.macro_library is None:
            return
        try:
            entries = self.macro_library.read()
        except (OSError, ValueError) as error:
            self.library_menu.addAction(f'Library error: {error}').setEnabled(False)
            return
        if entries:
            load_menu = self.library_menu.addMenu('Load saved macro')
            for entry in entries.values():
                load_menu.addAction(entry.name, lambda _checked=False, a=entry.action: self.apply_library_macro(a))
        else:
            empty = self.library_menu.addAction('No saved library macros yet')
            empty.setEnabled(False)
        self.library_menu.addSeparator()
        self.library_menu.addAction('Save current steps to library…', self.save_to_library)

    def apply_library_macro(self, action: Action):
        self.sequence_text.clear()
        self.load_steps(action.steps)
        idx = self.playback.findData(action.playback)
        if idx >= 0:
            self.playback.setCurrentIndex(idx)
        self.count.setValue(action.count)
        self.interval.setValue(action.interval_ms)
        self.error.clear()

    def save_to_library(self):
        if self.macro_library is None:
            return
        try:
            steps = self.read_steps()
            macro = Action('macro', steps=steps, playback=self.playback.currentData(),
                           count=self.count.value(), interval_ms=self.interval.value())
        except ValueError as error:
            self.error.setText(str(error))
            return
        name, accepted = QInputDialog.getText(self, 'Save macro to library', 'Macro name:')
        if not accepted or not name.strip():
            return
        try:
            self.macro_library.add(name.strip(), macro)
            self.error.clear()
        except (OSError, ValueError) as error:
            self.error.setText(str(error))

    def move_step(self, direction):
        row = self.steps.currentRow()
        target = row + direction
        if row < 0 or not 0 <= target < self.steps.rowCount():
            return
        try:
            steps = list(self.read_steps())
            steps[row], steps[target] = steps[target], steps[row]
            self.load_steps(steps)
            self.steps.selectRow(target)
        except ValueError as error:
            self.error.setText(str(error))

    def save(self):
        kind = self.kind.currentData()
        try:
            if kind == 'ui:media':
                self.action = Action('keys', keys=(self.media_action.currentData(),))
            elif kind == 'ui:mouse':
                self.action = mouse_preset_action(self.mouse_action.currentData(), interval_ms=self.interval.value())
            elif kind == 'ui:shortcut':
                self.action = Action('keys', keys=tuple(self.shortcut_action.currentData()))
            elif kind == 'ui:text':
                delay = self.snippet_delay.value()
                self.action = text_to_macro(self.snippet_text.toPlainText(), key_ms=delay, gap_ms=delay)
            elif kind == 'launch' and self.launch_type.currentData() == 'url':
                self.action = open_url(self.url.text())
            else:
                if kind == 'macro' and self.sequence_text.text().strip():
                    if self.steps.rowCount():
                        self.sequence_text.setFocus()
                        raise ConfigurationError('Choose Build steps to replace the table, or clear the typed chords to keep these steps.')
                    if not self.build():
                        return
                desktop = kind == 'launch' and self.launch_type.currentData() == 'desktop'
                if desktop and not self.desktop_id:
                    raise ConfigurationError('Choose an installed application')
                dpi_target = self.dpi_direction.currentData() if kind == "dpi" else ""
                playback = (self.playback.currentData()
                            if (kind in {"macro", "turbo", "hypershift"} or kind == "scroll" and not self.standalone_model)
                            else "once")
                value = (self.clutch_percent.value() if kind == "dpi" and dpi_target == "clutch"
                         else self.scroll_amount.value() if kind == "scroll" else 1)
                self.action = Action(kind, keys=parse_chord(self.keys.text()) if kind in {"keys", "turbo"} else (),
                                     steps=self.read_steps() if kind == "macro" else (),
                                     playback=playback,
                                     count=self.count.value(), interval_ms=self.interval.value(), press_ms=self.press.value(),
                                     target=self.target.currentData() if kind == "profile" else dpi_target if kind == "dpi" else self.device_action.currentData() if kind == 'device' else "",
                                     argv=tuple(shlex.split(self.argv.text())) if kind == "launch" and not desktop else (),
                                     desktop_id=self.desktop_id if desktop else '',
                                     axis=self.scroll_axis.currentData(), value=value)
            if self.standalone_model and self.action.kind != 'passthrough':
                from .compile_onboard import encode_action
                encode_action(self.action, self.standalone_model)
                if self.action.kind == 'hypershift' and self.control in PULSE_CONTROLS:
                    raise ConfigurationError('Held HyperShift needs a button that can stay pressed')
            self.accept()
        except ValueError as error:
            self.error.setText(str(error))


RELOADED = 'Profiles changed elsewhere and were reloaded; make the change again if you still want it.'
RULES_CHANGED = 'The saved rules changed. Replace them with your draft, or use the saved rules?'


def settle_rules(parent, store, fresh, draft, loaded, saving=False):
    """Settle a window's rule draft once its profiles were reloaded from disk.

    draft is the rule table (None while a row is not valid) and loaded the rules it was loaded with.
    Returns (config, keep, saved): the configuration the window now uses, whether the table keeps
    the draft rather than showing config.rules, and whether the draft was saved over the saved rules.
    A draft that equals loaded is not an edit; one started from the rules still saved needs no
    choice. saving says the draft itself was being saved, so it is saved over the reloaded profiles.
    """
    if draft == loaded:
        return fresh, False, False
    if fresh.rules == loaded and not saving:
        return fresh, True, False
    if fresh.rules != loaded:
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle('Window rules changed')
        box.setText(RULES_CHANGED)
        replace = box.addButton('Replace', QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(box.addButton('Use saved', QMessageBox.ButtonRole.RejectRole))
        box.exec()
        if box.clickedButton() is not replace:
            return fresh, False, False
    if draft is None:
        return fresh, True, False  # Replace with a row still to fix: it stays for the next save.
    candidate = deepcopy(fresh)
    candidate.rules = draft
    try:
        store.save(candidate, expected_revision=fresh.revision)
    except (ValueError, OSError) as error:
        QMessageBox.warning(parent, 'Cannot save rules', str(error))
        return fresh, True, False
    return candidate, True, True


class MainWindow(TrayMenu, QMainWindow):
    def __init__(self, store: ProfileStore):
        super().__init__()
        self.store, self.config = store, store.read()
        self.saved_config = deepcopy(self.config)
        self.loaded_rules = list(self.config.rules)  # The rules the table was last loaded with or saved.
        self.application_job = None
        self.setWindowTitle('Gillete · Classic editor')
        self.setPalette(palette())
        self.setStyleSheet(SHEET)
        self.setWindowIcon(QIcon(mouse_mark()))
        self.resize(1120, 780)
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        self.status = QLabel("Profile editor • Local profiles and mouse memory are saved separately")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.status)
        selectors = QHBoxLayout()
        self.model = QComboBox()
        self.model.setAccessibleName('Mouse to edit')
        self.model.addItem("Naga V2 HyperSpeed", MODELS[0])
        self.model.addItem("Naga V3 Pro · 12-button plate", MODELS[1])
        selectors.addWidget(self.model)
        self.profile = QComboBox()
        self.profile.setAccessibleName('Profile to edit')
        self.profile.setMinimumContentsLength(12)
        self.profile.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        selectors.addWidget(self.profile, 1)
        self.scope = QComboBox()
        self.scope.setAccessibleName('Mapping scope')
        self.scope.addItem("Shared mappings", "common")
        self.scope.addItem("This mouse's overrides", "device")
        selectors.addWidget(self.scope)
        layout.addLayout(selectors)
        toolbar = QHBoxLayout()
        for text, callback in [("New", self.new_profile), ("Duplicate", self.duplicate), ("Rename", self.rename),
                               ("Delete", self.delete), ("Import", self.import_profile), ("Export", self.export_profile),
                               ("Shortcut examples…", self.add_examples)]:
            button(text, callback, toolbar).setProperty("small", True)
        layout.addLayout(toolbar)
        button('Standalone mappings…', self.edit_standalone, toolbar).setProperty('small', True)
        selection = QHBoxLayout()
        button("Pin selected profile", self.pin, selection)
        button("Automatic", self.automatic, selection)
        button("Set as default", self.set_default, selection)
        self.mode_label = QLabel()
        self.mode_label.setWordWrap(True)
        self.mode_label.setTextFormat(Qt.TextFormat.PlainText)
        self.mode_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        selection.addWidget(self.mode_label, 1)
        layout.addLayout(selection)
        self.tabs = tabs = QTabWidget()
        layout.addWidget(tabs, 1)
        self.mapping = QTableWidget(0, 3)
        self.mapping_rows = []
        self.mapping.setHorizontalHeaderLabels(["Physical control", "Normal", "HyperShift"])
        self.mapping.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.mapping.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        review_table(self.mapping, 'Button assignments')
        self.mapping.cellActivated.connect(self.edit_mapping)
        self.mapping.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.mapping.customContextMenuRequested.connect(self.mapping_menu)
        mapping_page = QWidget()
        mapping_page_layout = QVBoxLayout(mapping_page)
        self.mapping_scope = QLabel()
        self.mapping_scope.setWordWrap(True)
        self.mapping_scope.setTextFormat(Qt.TextFormat.PlainText)
        mapping_page_layout.addWidget(self.mapping_scope)
        self.other_mouse = QPushButton('Show V3-only assignments on the Naga V3 Pro')
        self.other_mouse.clicked.connect(lambda: self.model.setCurrentIndex(self.model.findData(MODELS[1])))
        mapping_page_layout.addWidget(self.other_mouse)
        self.shift_status = QLabel()
        self.shift_status.setWordWrap(True)
        self.shift_status.setTextFormat(Qt.TextFormat.PlainText)
        mapping_page_layout.addWidget(self.shift_status)
        mapping_layout = QHBoxLayout()
        mapping_page_layout.addLayout(mapping_layout, 1)
        self.control_selector = ControlSelector(self)
        self.control_selector.edit_requested.connect(self.edit_selected_control)
        self.mapping.currentCellChanged.connect(self.mapping_selected)
        self.control_scroll = QScrollArea()
        self.control_scroll.setWidgetResizable(True)
        self.control_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.control_scroll.setMinimumWidth(306)
        self.control_scroll.setMaximumWidth(380)
        self.control_scroll.setWidget(self.control_selector)
        self.control_selector.reveal_requested.connect(self.control_scroll.ensureWidgetVisible)
        mapping_layout.addWidget(self.control_scroll)
        mapping_layout.addWidget(self.mapping, 1)
        tabs.addTab(mapping_page, "Buttons & macros")
        rules_page = QWidget()
        rules_layout = QVBoxLayout(rules_page)
        guidance = QLabel("Use * for any text or ? for one character. The highest priority enabled rule wins.")
        guidance.setWordWrap(True)
        rules_layout.addWidget(guidance)
        self.rules = QTableWidget(0, 7)
        self.rules.setAccessibleName('Program rules')
        self.rules.verticalHeader().hide()
        self.rules.setHorizontalHeaderLabels(["Profile", "App class", "Window title", "Executable", "Mouse", "Priority", "On"])
        save_keys = QShortcut(QKeySequence.StandardKey.Save, rules_page)
        save_keys.activated.connect(self.save_rules)
        self.rules.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.rules.horizontalHeader().setSectionResizeMode(6, QHeaderView.ResizeMode.ResizeToContents)
        rules_layout.addWidget(self.rules)
        rule_tools = QHBoxLayout()
        button("Add rule", self.add_rule, rule_tools)
        self.application_button = button('Running program…', self.choose_application, rule_tools)
        button("Remove rule", lambda: self.rules.removeRow(self.rules.currentRow()) if self.rules.currentRow() >= 0 else None, rule_tools)
        button("Save rules", self.save_rules, rule_tools)
        button('Preview rules…', self.preview_rules, rule_tools)
        rules_layout.addLayout(rule_tools)
        tabs.addTab(rules_page, "Program profiles")
        self.diagnostics = DiagnosticsPanel(self)
        tabs.addTab(self.diagnostics, "Devices & diagnostics")
        self.hardware = HardwarePanel(self.current, self)
        self.hardware.snapshot_changed.connect(lambda _snapshot: self.refresh())
        self.hardware.create_profile_requested.connect(self.create_profile_from_mouse)
        tabs.addTab(self.hardware, "Mouse memory & settings")
        self.service = ServicePanel(self.store, self)
        self.hypershift = HyperShiftMonitor(self)
        self.hypershift.changed.connect(self.hold_changed)
        self.before_hold = None
        self.service.updated.connect(self.service_status)
        self.service.command_finished.connect(self.service_command_finished)
        tabs.addTab(self.service, 'Software control')
        self.startup = StartupPanel(self.store, self)
        self.startup.saved.connect(lambda: self.service_command_finished('pin', None))
        startup_scroll = QScrollArea()
        startup_scroll.setWidgetResizable(True)
        startup_scroll.setWidget(self.startup)
        tabs.addTab(startup_scroll, 'Startup')
        self.profile.currentIndexChanged.connect(self.refresh)
        self.model.currentIndexChanged.connect(self.refresh)
        self.scope.currentIndexChanged.connect(self.refresh)
        self.load_profiles()
        self.load_rules()
        self.refresh_devices()
        self.install_tray()

    def service_command_finished(self, command, _data):
        if command == 'pin':
            self.reload_from_disk()
            self.startup.reload()

    def service_status(self, state):
        self.diagnostics.set_service_state(state, self.service.last_error)
        active = [model.replace('_', ' ') for model in MODELS if state and state['devices'][model]['active']]
        text = ('Software control: ' + ', '.join(active)) if active else 'Software control is inactive' if state else 'Background service is not reachable'
        self.status.setText(text + ' • Local profiles and mouse memory are saved separately')
        if self.tray:
            details = [f"{m.replace('_', ' ')}: {d['profile']} ({d['mode']})" for m, d in state['devices'].items() if d['active']] if state else []
            self.tray.setToolTip('Gillete — ' + ('; '.join(details) if details else text))

    def current(self):
        return self.config.profiles[self.profile.currentData()]

    def edit_standalone(self, model=None, profile_id=None):
        # The review can target a different mouse from the toolbar selection.
        model = model or self.model.currentData()
        profile = self.config.profiles.get(profile_id or self.profile.currentData())
        if profile is None:
            return False
        dialog = StandaloneDialog(profile, model, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        if dialog.layers.normal or dialog.layers.shifted:
            profile.standalone[model] = dialog.layers
        else:
            profile.standalone.pop(model, None)
        saved = self.save_config()
        self.refresh()
        return saved

    def closeEvent(self, event):
        if self.hardware.busy:
            event.ignore()
            QMessageBox.information(self, "Mouse operation in progress", "Wait for the current mouse operation to finish before closing.")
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
        if self.rule_draft() == self.loaded_rules:
            return True
        buttons = QMessageBox.StandardButton
        answer = QMessageBox.question(self, 'Save rule changes?', 'The window rules have changes that are not saved.',
                                      buttons.Save | buttons.Discard | buttons.Cancel, buttons.Save)
        if answer == buttons.Save:
            self.tabs.setCurrentIndex(1)
            return self.save_rules()
        return answer == buttons.Discard

    def save_config(self, *, rules=False):
        """Save the profiles; False when nothing was saved. rules marks a save of the rule table."""
        try:
            self.store.save(self.config, expected_revision=self.config.revision, lock_timeout=2.0)
        except ConflictError:
            return self.reload_from_disk(warn=not rules, saving_rules=rules) and rules
        except (ValueError, OSError) as error:
            self.config = deepcopy(self.saved_config)
            self.load_profiles()
            QMessageBox.warning(self, "Cannot save", str(error))
            return False
        self.saved_config = deepcopy(self.config)
        self.loaded_rules = list(self.config.rules)
        self.status.setText("Saved locally • Mouse memory unchanged")
        return True

    def reload_from_disk(self, *, warn=False, saving_rules=False):
        """Use the profiles as saved elsewhere and settle the rule draft; True when the draft was saved."""
        try:
            fresh = self.store.read()
        except (ValueError, OSError) as error:
            self.config = deepcopy(self.saved_config)
            self.load_profiles()
            QMessageBox.warning(self, 'Cannot reload profiles', str(error))
            return False
        self.config, keep, saved = settle_rules(self, self.store, fresh, self.rule_draft(), self.loaded_rules,
                                                saving_rules)
        self.saved_config = deepcopy(self.config)
        self.loaded_rules = list(self.config.rules)
        if not keep:
            self.load_rules()
        self.load_profiles()
        if warn:
            QMessageBox.warning(self, 'Profiles changed elsewhere', RELOADED)
        return saved

    def load_profiles(self, selected=None):
        self.service.profile_names = {p.id: p.name for p in self.config.profiles.values()}
        selected = selected or self.profile.currentData()
        self.profile.blockSignals(True)
        self.profile.clear()
        for profile in self.config.profiles.values():
            self.profile.addItem(profile.name, profile.id)
        index = self.profile.findData(selected)
        self.profile.setCurrentIndex(max(index, 0))
        self.profile.blockSignals(False)
        self.refresh_rule_profiles()
        self.refresh()

    def refresh_rule_profiles(self):
        # Preserve unsaved rule edits while names and available profiles change.
        for row in range(self.rules.rowCount()):
            choice = cast(QComboBox, self.rules.cellWidget(row, 0))
            identifier = choice.currentData()
            choice.clear()
            for profile in self.config.profiles.values():
                choice.addItem(profile.name, profile.id)
            if identifier not in self.config.profiles:
                choice.addItem("Missing profile — choose another", identifier)
            choice.setCurrentIndex(choice.findData(identifier))

    def refresh(self):
        if not self.profile.currentData():
            return
        self.end_preview()
        model = self.model.currentData()
        profile = self.current()
        snapshot = self.hardware.snapshot
        stored_models = {snapshot.model: from_snapshot(snapshot)[0]} if snapshot and snapshot.bank == snapshot.active else {}
        stored = stored_models.get(model)
        self.shift_status.setText(availability(profile, model, stored).message)
        self.control_selector.refresh(model, profile, stored, snapshot)
        row = self.mapping.currentRow()
        selected_column = max(1, self.mapping.currentColumn())
        selected = self.mapping_rows[row][1] if 0 <= row < len(self.mapping_rows) else 'side_1'
        self.mapping.blockSignals(True)
        self.mapping_rows = mapping_rows(profile, model)
        self.mapping.setRowCount(len(self.mapping_rows))
        for row, (row_model, control) in enumerate(self.mapping_rows):
            foreign = row_model != model
            name = control.replace('_', ' ').title() + (' · V3 only' if foreign else '')
            self.mapping.setItem(row, 0, QTableWidgetItem(name))
            row_stored = stored_models.get(row_model)
            for column, shifted in ((1, False), (2, True)):
                assignment = mapping_view(profile, row_model, control, shifted, row_stored, snapshot)
                text = assignment.text
                if foreign:
                    alternatives = profile.standalone.get(row_model, Layers())
                    alternative = (alternatives.shifted if shifted else alternatives.normal).get(control)
                    if alternative is not None:
                        text += '\nStandalone: ' + describe(alternative)
                item = QTableWidgetItem(text)
                item.setToolTip(assignment.text + ('\nAvailable on the Naga V3 Pro only. Double-click to view that mouse.'
                                if foreign else '\nDouble-click to edit the selected scope. Right-click to remove an explicit assignment.'))
                self.mapping.setItem(row, column, item)
            if foreign:
                for column in range(3):
                    cell = self.mapping.item(row, column)
                    if cell is not None:
                        font = cell.font()
                        font.setItalic(True)
                        cell.setFont(font)
        selected_row = next((i for i, (_, control) in enumerate(self.mapping_rows) if control == selected), 0)
        self.mapping.setCurrentCell(selected_row, selected_column)
        self.mapping.blockSignals(False)
        self.mapping.resizeRowsToContents()
        self.mapping_selected(selected_row, selected_column, -1, -1)
        if model in self.hypershift.held:
            self.hold_changed(model, True)
        shared = self.scope.currentData() == 'common'
        self.mapping_scope.setText('Editing shared mappings. Each cell shows the effective action and its source. '
                                  'A mouse-specific override takes priority over a shared edit.' if shared else
                                  f'Editing {MODEL_NAMES[model]} overrides. Shared mappings apply where no override is assigned.')
        self.other_mouse.setVisible(any(m != model for m, _ in self.mapping_rows))
        pinned = self.config.pinned.get(model)
        self.mode_label.setText("Pinned: " + self.config.profiles[pinned].name if pinned else "Automatic (saved preference)")

    def hold_changed(self, model, held):
        if model != self.model.currentData():
            return
        if not held:
            self.end_preview()
        elif self.before_hold is None:
            self.before_hold = self.mapping.currentColumn(), self.control_selector.layer.currentIndex()
            header = self.mapping.horizontalHeaderItem(2)
            if header is not None:
                header.setText('HyperShift · held')
            self.preview_column(2, 1)

    def end_preview(self):
        if self.before_hold is not None:
            header = self.mapping.horizontalHeaderItem(2)
            if header is not None:
                header.setText('HyperShift')
            self.preview_column(*self.before_hold)
            self.before_hold = None

    def preview_column(self, column, layer):
        # No selection callbacks, scrolling the control panel or opening an editor.
        with QSignalBlocker(self.mapping):
            self.mapping.setCurrentCell(self.mapping.currentRow(), column)
        self.control_selector.layer.setCurrentIndex(layer)

    def edit_selected_control(self, control, shifted):
        row = MODEL_CONTROLS[self.model.currentData()].index(control)
        column = 2 if shifted else 1
        self.mapping.setCurrentCell(row, column)
        target_item = self.mapping.item(row, column)
        if target_item is not None:
            self.mapping.scrollToItem(target_item)
        self.edit_mapping(row, column)

    def mapping_selected(self, row, column, _old_row, _old_column):
        if 0 <= row < len(self.mapping_rows):
            model, control = self.mapping_rows[row]
            if model != self.model.currentData():
                self.control_selector.show_unavailable(control.replace('_', ' ').title() + ' is available on the Naga V3 Pro only.')
                return
            self.control_selector.select(control)
            if column in (1, 2):
                self.control_selector.layer.setCurrentIndex(column - 1)

    def edit_mapping(self, row, column):
        if column not in (1, 2) or not 0 <= row < len(self.mapping_rows):
            return
        model = self.model.currentData()
        row_model, control = self.mapping_rows[row]
        if row_model != model:
            self.model.setCurrentIndex(self.model.findData(row_model))
            return
        profile = self.current()
        scope = self.scope.currentData()
        snapshot = self.hardware.snapshot
        stored = from_snapshot(snapshot)[0] if snapshot and snapshot.model == model and snapshot.bank == snapshot.active else None
        normal = resolve_action(scoped_profile(profile, scope), model, control, stored=stored)
        if column == 2 and normal is not None and normal.kind == 'hypershift':
            QMessageBox.information(self, 'HyperShift activation button',
                                    'This button activates HyperShift and stays available on both layers. '
                                    'Edit its Normal assignment to change the trigger.')
            return
        action = editing_action(profile, model, control, column == 2, scope)
        dialog = ActionDialog(action, self.config.profiles, self, model=model, control=control, snapshot=snapshot)
        name = 'Shared mapping' if scope == 'common' else MODEL_NAMES[model] + ' override'
        dialog.setWindowTitle(name + ' — ' + control.replace('_', ' ').title() + (' · HyperShift' if column == 2 else ' · Normal'))
        current = mapping_view(profile, model, control, column == 2, stored)
        hidden = scope == 'common' and overridden(current)
        explanation = f'{name}. Currently on {MODEL_NAMES[model]}: {current.description} ({current.source}).'
        if hidden:
            explanation += '\nThis mouse’s override takes priority over this shared value.'
        note = QLabel(explanation, dialog)
        note.setTextFormat(Qt.TextFormat.PlainText)
        note.setWordWrap(True)
        dialog_layout = dialog.layout()
        if isinstance(dialog_layout, QVBoxLayout):
            dialog_layout.insertWidget(0, note)
        if not dialog.exec():
            return
        # Behind a HyperShift trigger an override would not reach this mouse
        # either, so a shared edit there is deliberately for the other mice.
        if hidden and 'trigger stays active' not in current.source:
            # A shared save here would change nothing on this mouse and could
            # silently change every mouse without an override (2026-11-28).
            reached = [other for other in MODELS if other != model and control in MODEL_CONTROLS[other]
                       and not overridden(mapping_view(profile, other, control, column == 2, None))]
            scope = self.choose_hidden_shared_scope(model, control, column == 2, reached)
            if scope is None:
                return
        self.change_mapping(control, column == 2, dialog.action, scope=scope)

    def choose_hidden_shared_scope(self, model, control, shifted, reached):
        """Ask where a shared edit hidden by this mouse's override should go."""
        layer = 'HyperShift' if shifted else 'Normal'
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle('This mouse’s override wins')
        box.setText(f'The {MODEL_NAMES[model]} has its own override for '
                    f'{control.replace("_", " ").title()} ({layer}), so a shared change won’t reach it.')
        box.setInformativeText(
            'Saved as shared, it would apply to: ' + ', '.join(MODEL_NAMES[m] for m in reached) + '.'
            if reached else 'Saved as shared, it would apply to no other mouse right now.')
        device = box.addButton('Save to this mouse’s override', QMessageBox.ButtonRole.AcceptRole)
        shared = box.addButton('Save as shared anyway', QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(device)
        box.exec()
        return {device: 'device', shared: 'common'}.get(box.clickedButton())

    def change_mapping(self, control, shifted, action, scope=None):
        model, profile = self.model.currentData(), self.current()
        if control not in MODEL_CONTROLS[model]:
            raise ValueError('Select the mouse that has this physical control before editing it')
        scope = scope or self.scope.currentData()
        if action is None and explicit_action(profile, model, control, shifted, scope) is None:
            return
        layers = profile.common if scope == 'common' else profile.overrides.setdefault(model, Layers())
        target = layers.shifted if shifted else layers.normal
        if action is None:
            target.pop(control)
        else:
            target[control] = action
        if scope == 'device' and not layers.normal and not layers.shifted:
            profile.overrides.pop(model, None)
        self.save_config()  # On failure this restores the complete saved configuration.
        self.refresh()

    def mapping_menu(self, position):
        index = self.mapping.indexAt(position)
        if not index.isValid() or index.column() == 0:
            return
        model = self.model.currentData()
        row_model, control = self.mapping_rows[index.row()]
        if row_model != model:
            menu = QMenu(self)
            show = menu.addAction('Show this assignment on the Naga V3 Pro')
            if menu.exec(self.mapping.viewport().mapToGlobal(position)) == show:
                self.model.setCurrentIndex(self.model.findData(row_model))
            return
        profile = self.current()
        layer = profile.common if self.scope.currentData() == "common" else profile.overrides.get(model)
        if layer is None:
            return
        target = layer.shifted if index.column() == 2 else layer.normal
        if control not in target:
            return
        menu = QMenu(self)
        reset = menu.addAction('Remove shared assignment' if self.scope.currentData() == 'common' else 'Remove this mouse’s override')
        if menu.exec(self.mapping.viewport().mapToGlobal(position)) == reset:
            self.change_mapping(control, index.column() == 2, None)

    def new_profile(self):
        name, ok = QInputDialog.getText(self, "New profile", "Name")
        if ok and name.strip():
            p = Profile(uuid4().hex, name.strip())
            self.config.profiles[p.id] = p
            self.save_config()
            self.load_profiles(p.id)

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
            if review.exec() != QDialog.DialogCode.Accepted:
                return
            before.profiles[identifier] = review.profile
            self.config = before
            if not self.save_config():
                return
            self.model.setCurrentIndex(self.model.findData(draft.model))
            self.scope.setCurrentIndex(self.scope.findData('device'))
            self.load_profiles(identifier)
            self.tabs.setCurrentIndex(0)
            self.status.setText('Created a local profile from the mouse read. It has not been selected for remapping; defaults, pins and program rules are unchanged.')
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, 'Cannot create profile from mouse', str(error))

    def duplicate(self):
        try:
            config, identifier, rules = duplicate_profile(self.config, self.current().id)
            self.config = config
            if not self.save_config():
                return
            self.load_profiles(identifier)
            for rule in rules:
                self.add_rule(rule)
            self.status.setText(f'Profile copied locally; {len(rules)} program rules added disabled.')
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, 'Cannot duplicate profile', str(error))

    def rename(self):
        name, ok = QInputDialog.getText(self, "Rename profile", "Name", text=self.current().name)
        if ok and name.strip():
            self.current().name = name.strip()
            self.save_config()
            self.load_profiles()

    def delete(self):
        identifier = self.current().id
        if any(cast(QComboBox, self.rules.cellWidget(row, 0)).currentData() == identifier for row in range(self.rules.rowCount())):
            QMessageBox.information(self, 'Profile is in use',
                                    'Remove this profile’s window rules and save the rules before deleting it.')
            return
        buttons = QMessageBox.StandardButton
        if QMessageBox.question(self, 'Delete profile', f'Delete {self.current().name}?',
                                buttons.Yes | buttons.No, buttons.No) != buttons.Yes:
            return
        if identifier not in self.config.profiles:
            return
        p = self.config.profiles.pop(identifier)
        try:
            self.config.validate()
        except ValueError as error:
            self.config.profiles[identifier] = p
            QMessageBox.information(self, "Profile is in use", str(error))
            return
        self.save_config()  # A failed save already put back the saved or reloaded profiles.
        self.load_profiles()

    def pin(self):
        self.select_pin(self.model.currentData(), self.current().id)

    def automatic(self):
        self.select_pin(self.model.currentData(), None)

    def set_default(self):
        self.config.defaults[self.model.currentData()] = self.current().id
        self.save_config()

    def add_examples(self):
        for p in example_profiles():
            if p.id not in self.config.profiles:
                self.config.profiles[p.id] = p
        self.save_config()
        self.load_profiles()

    def export_profile(self):
        name, _ = QFileDialog.getSaveFileName(self, "Export profile and linked profiles", self.current().name + ".json", "JSON (*.json)")
        if name:
            try:
                document = export_document(self.config, self.current().id)
                write_export(Path(name), document)
                self.status.setText(f'Exported {len(document["profiles"])} profiles and {len(document["rules"])} saved program rules.')
            except (ValueError, OSError) as error:
                QMessageBox.warning(self, "Export failed", str(error))

    def import_profile(self):
        name, _ = QFileDialog.getOpenFileName(self, "Import profile", "", "JSON (*.json)")
        if not name:
            return
        try:
            plan = plan_import(self.config, read_bundle(Path(name)))
            preview = ImportPreview(plan, self)
            if preview.exec() != QDialog.DialogCode.Accepted:
                return
            config = plan.configuration(activate_rules=preview.activate.isChecked(),
                                        allow_actions=preview.allow_actions.isChecked())
            imported_rules = config.rules[len(self.config.rules):]
            self.config = config
            if not self.save_config():
                return
            self.load_profiles(plan.root)
            for rule in imported_rules:
                self.add_rule(rule)
            self.status.setText(f'Imported {len(plan.profiles)} profiles and {len(imported_rules)} program rules '
                                f'({sum(rule.enabled for rule in imported_rules)} enabled).')
        except (ValueError, TypeError, KeyError, OSError, AttributeError) as error:
            QMessageBox.warning(self, "Import failed", str(error))

    def add_rule(self, rule=None):
        # QPushButton.clicked passes a boolean.
        rule = rule if isinstance(rule, Rule) else None
        row = self.rules.rowCount()
        self.rules.insertRow(row)
        choice = QComboBox()
        choice.setAccessibleName('Rule profile')
        for profile in self.config.profiles.values():
            choice.addItem(profile.name, profile.id)
        choice.setCurrentIndex(max(choice.findData(rule.profile if rule else self.current().id), 0))
        self.rules.setCellWidget(row, 0, choice)
        for column, field in ((1, "app_class"), (2, "title"), (3, "executable")):
            self.rules.setItem(row, column, QTableWidgetItem(getattr(rule, field) if rule else ""))
        model = QComboBox()
        model.setAccessibleName('Rule mouse')
        model.addItem("Both", "")
        for name in MODELS:
            model.addItem(MODEL_NAMES[name], name)
        model.setCurrentIndex(max(model.findData(rule.model if rule else ""), 0))
        self.rules.setCellWidget(row, 4, model)
        self.rules.setItem(row, 5, QTableWidgetItem(str(rule.priority if rule else 0)))
        enabled = QCheckBox()
        enabled.setAccessibleName('Enable program rule')
        enabled.setChecked(rule.enabled if rule else True)
        self.rules.setCellWidget(row, 6, enabled)

    def choose_application(self):
        self.load_applications(self.applications_loaded,
            lambda error: QMessageBox.warning(self, 'Cannot list applications', error))

    def load_applications(self, succeeded, failed):
        if self.application_job is not None:
            return False
        self.application_button.setEnabled(False)
        self.application_job = HardwareJob(lambda: asyncio.run(query_windows()), self)
        self.application_job.succeeded.connect(succeeded)
        self.application_job.failed.connect(failed)
        self.application_job.finished.connect(self.applications_finished)
        self.application_job.start()
        return True

    def preview_rules(self):
        try:
            config = deepcopy(self.config)
            config.rules = self.edited_rules()
            config.validate()
        except ValueError as error:
            QMessageBox.warning(self, 'Invalid rule', str(error))
            return
        dialog = RulePreviewDialog(config, self)
        def load_windows():
            if not self.load_applications(dialog.set_windows, dialog.windows_failed):
                dialog.windows_failed('Another application list is still loading; retry shortly')
        dialog.load_windows_requested.connect(load_windows)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def applications_loaded(self, windows):
        dialog = ApplicationPicker(windows, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.add_rule(dialog.rule(self.current().id))
            self.status.setText('Program rule added. Select Save rules to apply it.')

    def applications_finished(self):
        if self.application_job is not None:
            self.application_job.deleteLater()
            self.application_job = None
        self.application_button.setEnabled(True)

    def load_rules(self):
        self.rules.setRowCount(0)
        for rule in self.config.rules:
            self.add_rule(rule)

    def edited_rules(self):
        rules = []

        def cell(row: int, col: int) -> str:
            item = self.rules.item(row, col)
            return item.text() if item is not None else ''

        for r in range(self.rules.rowCount()):
            try:
                rules.append(Rule(
                    cast(QComboBox, self.rules.cellWidget(r, 0)).currentData(),
                    cell(r, 1), cell(r, 2), cell(r, 3),
                    cast(QComboBox, self.rules.cellWidget(r, 4)).currentData(),
                    int(cell(r, 5)), cast(QCheckBox, self.rules.cellWidget(r, 6)).isChecked()))
            except ValueError as error:
                raise ConfigurationError(f'Rule {r + 1}: {error}') from error
        return rules

    def rule_draft(self):
        """The rule table as rules, or None while a row is not valid."""
        try:
            return self.edited_rules()
        except ValueError:
            return None

    def save_rules(self):
        try:
            draft = self.edited_rules()
        except ValueError as error:
            QMessageBox.warning(self, "Invalid rule", str(error))
            return
        self.config.rules = draft
        return self.save_config(rules=True)  # A failed save puts back the saved or reloaded rules.

    def refresh_devices(self):
        self.diagnostics.refresh_devices()


def window_class(layout=None):
    """Layout A by default, or the classic editor with --layout classic or GILLETE_LAYOUT=classic."""
    import os
    choice = (layout or os.environ.get('GILLETE_LAYOUT', '')).strip().lower()
    if choice == 'classic':
        return MainWindow
    if choice in ('', 'a'):
        from .gui_a import LayoutAWindow
        return LayoutAWindow
    raise ValueError(f'Unknown window layout: {choice} (use a or classic)')


def start(store=None, *, background=False, start_service=False, layout=None):
    from .gui_instance import EditorInstance
    window_type = window_class(layout)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("Gillete")
    if isinstance(app, QApplication):
        app.setDesktopFileName('org.gillete.Gillete')
    store = store or ProfileStore()
    instance = EditorInstance(store.path, app)
    window = None
    try:
        if not instance.claim(show=not background, start_service=start_service):
            return 0
        window = window_type(store)
        def requested(data):
            if data['show']:
                window.open_from_tray()
            if data['start_service']:
                window.service.start_service()
        instance.received.connect(requested)
        if not background or window.tray is None:
            window.show()
        elif hasattr(window, 'set_background_throttling'):
            window.set_background_throttling(False)
        else:
            window.service.set_window_visible(False)
        if start_service:
            QTimer.singleShot(0, window.service.start_service)
        return app.exec()
    except (OSError, ValueError, RuntimeError) as error:
        import os
        if os.environ.get('QT_QPA_PLATFORM') != 'offscreen':
            QMessageBox.critical(None, 'Gillete could not start', str(error))
        raise
    finally:
        # Release single-instance ownership before waiting on non-hardware
        # background threads so relaunching does not stall behind a download.
        instance.close()
        # Dispose of the top-level widget before QApplication's shutdown walk.
        # Signal callbacks can otherwise keep its Python wrapper alive while
        # Qt is destroying its children (observed with Python 3.14/PySide 6.12).
        import shiboken6
        if window is not None:
            if getattr(window, 'discovery_timer', None) is not None:
                window.discovery_timer.stop()
            if getattr(window, 'images', None) is not None and hasattr(window.images, 'cancel'):
                window.images.cancel.set()
            window.service.shutdown_ui()
            # The event loop has stopped. Join every worker that deleting the
            # window would destroy, including jobs owned by either DPI card.
            for job in window.findChildren(HardwareJob):
                job.wait()
            shiboken6.delete(window)
        shiboken6.delete(instance)
