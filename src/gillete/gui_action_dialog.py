"""The dialog that edits one button's action, shared by both editors.

Each kind of action has a hint, the form rows it shows and a method that composes the action. A window
that saves the action sets `commit`: the dialog then closes once it is saved, so nothing composed is lost.
To add a kind: add it to KINDS, HINTS and ROWS, build its row, write its `compose_` method and add that
to COMPOSERS.
"""

from __future__ import annotations

from collections.abc import Callable
import shlex
from typing import cast

from PySide6.QtCore import Qt
from PySide6.QtGui import QStandardItemModel
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QPlainTextEdit, QVBoxLayout, QWidget,
)

from .applications import desktop_application
from .device_action_support import support as device_action_support
from .gui_launch import InstalledApplicationPicker
from .gui_macro_steps import MacroSteps
from .gui_presets import (CLUTCH_PRESETS, MEDIA_PRESETS, MOUSE_PRESETS, SHORTCUT_PRESETS, KeyCaptureButton,
                          initial_mouse_preset, initial_ui_kind, mouse_preset_action, mouse_preset_is_repeat,
                          text_to_macro)
from .gui_a_style import scaled
from .gui_widgets import announce, button, ComboBox, fit, may_discard, plain, Problem, run_dialog, spin
from .hypershift import PULSE_CONTROLS
from .model import CLUTCH_DEFAULT, MODELS, STANDALONE_KINDS, Action, ConfigurationError, open_url, url_target
from .shortcuts import friendly_key, parse_chord

# Kinds starting with "ui:" are easier ways to choose an ordinary action; they are never stored.
KINDS = (
    ("Keep stored mouse assignment", "passthrough"), ("Disabled", "disabled"), ("Keyboard key / chord", "keys"),
    ("Multimedia", "ui:media"), ("Mouse function", "ui:mouse"), ("Desktop shortcut", "ui:shortcut"),
    ("Type text snippet", "ui:text"), ("Scroll", "scroll"), ("Sensitivity / DPI", "dpi"),
    ("Macro sequence", "macro"), ("Turbo", "turbo"), ("HyperShift", "hypershift"),
    ("Switch profile", "profile"), ("Launch program / URL", "launch"), ("Native V3 control", "device"),
)
STANDALONE_UI_KINDS = {'ui:media', 'ui:mouse', 'ui:shortcut'}
HINTS = {
    'passthrough': 'Leave this layer to the mouse. Its stored assignment is preserved.',
    'disabled': 'Pressing this button on this layer will do nothing.',
    'keys': 'Type a chord or click Capture and press the keys. For a sequence, choose Macro sequence.',
    'ui:media': 'Send volume, microphone, playback or brightness controls. Works on scroll wheels in HyperShift.',
    'ui:mouse': 'Send standard mouse buttons, double click, or single/continuous scroll.',
    'ui:shortcut': 'Common desktop and browser keyboard shortcuts. Saved as a standard key chord.',
    'ui:text': 'Type a short ASCII text snippet via virtual keystrokes (US keyboard layout, supports Tab and Enter, '
               'never touches clipboard). Tab types a tab here: Ctrl+Tab goes to the next field, Shift+Tab to the one before.',
    'turbo': 'Repeat the chord at the chosen interval. Press duration must be shorter than the interval.',
    'hypershift': 'Activate the second layer while held, or toggle it with each press.',
    'profile': 'Switch to a saved profile, cycle through profiles, or return to automatic window rules.',
    'launch': 'Launch an installed application, an executable with arguments, or open a web URL. No shell is used.',
    'scroll': 'Use a positive or negative amount to choose direction. Choose While held or Toggle for continuous scrolling.',
    'dpi': 'Move or cycle between the DPI stages configured on the mouse.',
    'device': 'Use the built-in function on supported Naga V3 connections.',
}
# In the mouse's own memory these do less than the service can.
STANDALONE_HINTS = {
    'hypershift': 'Hold this button to activate the second layer.',
    'scroll': 'Emit one scroll step in mouse memory.',
}
DPI_HINTS = {
    'clutch': 'Temporarily scale pointer speed while held (pure software, zero flash wear or latency).',
    'on_the_fly': 'Hold this button and scroll wheel up or down to step DPI stages live.',
}
# The form rows each kind always shows. rows_for adds the ones that depend on another choice.
ROWS = {
    'keys': {'keys_row'}, 'turbo': {'keys_row', 'playback', 'interval', 'press'},
    'ui:media': {'media_action'}, 'ui:mouse': {'mouse_action'}, 'ui:shortcut': {'shortcut_action'},
    'ui:text': {'snippet_text', 'snippet_delay'}, 'scroll': {'scroll_axis', 'scroll_amount'},
    'dpi': {'dpi_direction'}, 'device': {'device_action'}, 'profile': {'target'}, 'launch': {'launch_type'},
    'macro': {'playback'}, 'hypershift': {'playback'},
}
LAUNCH_ROWS = {'command': 'command_row', 'desktop': 'desktop_row', 'url': 'url'}
CONDITIONAL_ROWS = {'count', 'interval', 'clutch_row', 'playback', 'support_note', *LAUNCH_ROWS.values()}
ALL_ROWS = CONDITIONAL_ROWS.union(*ROWS.values())


def choices(items, *, name='', selected=None):
    """A drop-down of (label, value) pairs; an unknown selection leaves the first one chosen."""
    box = ComboBox()
    for label, value in items:
        box.addItem(label, value)
    box.setCurrentIndex(max(0, next((i for i in range(box.count()) if box.itemData(i) == selected), 0)))
    if name:
        box.setAccessibleName(name)
    return box


def beside(*widgets):
    """One form field made of several widgets; the first takes the spare width."""
    holder = QWidget()
    row = QHBoxLayout(holder)
    row.setContentsMargins(0, 0, 0, 0)
    for index, widget in enumerate(widgets):
        row.addWidget(widget, 0 if index else 1)
    return holder, row


class SnippetText(QPlainTextEdit):
    """Text in which Tab is a character. Ctrl+Tab and Shift+Tab leave the field instead."""

    def keyPressEvent(self, event):
        control = event.modifiers() & Qt.KeyboardModifier.ControlModifier
        back = event.key() == Qt.Key.Key_Backtab
        if back or event.key() == Qt.Key.Key_Tab and control:
            self.setTabChangesFocus(True)
            self.focusNextPrevChild(not back)
            self.setTabChangesFocus(False)
        else:
            super().keyPressEvent(event)


class ActionDialog(QDialog):
    def __init__(self, action: Action, profiles, parent=None, *, standalone_model=None, control=None, model=None,
                 snapshot=None, macro_library=None):
        super().__init__(parent)
        self.action = action
        self.standalone_model, self.control = standalone_model, control
        self.action_model, self.snapshot = model, snapshot
        self.also_other: QCheckBox | None = None  # Added by the default window for a button both mice have.
        # commit(action) saves it. The dialog stays open when that raises ValueError or returns False.
        self.commit: Callable[[Action], object] | None = None
        self.setWindowTitle("Edit assignment")
        self.displayed_kind = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        self.form = QFormLayout()
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        layout.addLayout(self.form)
        self.build_kind(action)
        self.build_keys(action)
        self.build_presets(action)
        self.build_snippet()
        self.build_scroll(action)
        self.build_dpi(action)
        self.build_device(action)
        self.build_playback(action)
        self.build_profile(action, profiles)
        self.build_launch(action)
        self.macro = MacroSteps(action.steps, compose=self.compose_macro, library=macro_library, parent=self)
        self.macro.replaced.connect(lambda: self.kind.setCurrentIndex(self.kind.findData('macro')))
        self.macro.chosen.connect(self.use_playback)
        layout.addWidget(self.macro)
        self.build_footer(layout)
        self.macro.failed.connect(self.error.show_message)
        for box in (self.kind, self.launch_type, self.playback, self.device_action, self.dpi_direction, self.mouse_action):
            box.currentIndexChanged.connect(self.refresh)
        self.refresh()
        self.shown = self.texts()

    def texts(self):
        """What takes a while to type. A chord or a choice from a list is quickly made again."""
        return self.snippet_text.toPlainText(), self.argv.text(), self.url.text()

    # ---- Building the form ----

    def build_kind(self, action):
        self.kind = choices([(label, kind) for label, kind in KINDS if self.offers(kind, action)],
                            selected=initial_ui_kind(action, standalone_model=self.standalone_model))
        self.form.addRow("Action", self.kind)
        self.hint = QLabel()
        self.hint.setProperty('muted', True)
        self.hint.setWordWrap(True)
        self.form.addRow(self.hint)

    def offers(self, kind, action):
        if self.standalone_model:
            return (kind in STANDALONE_KINDS | STANDALONE_UI_KINDS
                    and (kind != 'device' or self.standalone_model == MODELS[1]))
        # A V2 has no such control, but an assignment that already uses one stays editable.
        return kind != 'device' or self.action_model != MODELS[0] or action.kind == 'device'

    def build_keys(self, action):
        self.keys = QLineEdit("+".join(friendly_key(k) for k in action.keys))
        self.keys.setAccessibleName('Key or chord')
        self.keys.setPlaceholderText("One chord, e.g. Ctrl+K, VolumeUp or LeftClick")
        self.capture_button = KeyCaptureButton()
        self.capture_button.captured.connect(self.keys.setText)
        self.keys_row, _ = beside(self.keys, self.capture_button)
        self.form.addRow("Key or chord", self.keys_row)

    def build_presets(self, action):
        standalone, chord = self.standalone_model, action.keys if action.kind == 'keys' else None
        self.media_action = choices([(label, key) for label, key, onboard in MEDIA_PRESETS if onboard or not standalone],
                                    name='Multimedia control', selected=chord[0] if chord and len(chord) == 1 else None)
        self.form.addRow("Multimedia control", self.media_action)
        self.mouse_action = choices([(label, preset) for label, preset, onboard, needs_hold in MOUSE_PRESETS
                                     if (onboard or not standalone) and not (needs_hold and self.control in PULSE_CONTROLS)],
                                    name='Mouse function', selected=initial_mouse_preset(action))
        self.form.addRow("Mouse function", self.mouse_action)
        self.shortcut_action = choices(SHORTCUT_PRESETS, name='Desktop shortcut', selected=chord)
        self.form.addRow("Desktop shortcut", self.shortcut_action)

    def build_snippet(self):
        self.snippet_text = SnippetText()
        self.snippet_text.setPlaceholderText('Text to type (US layout; tabs and newlines supported), e.g. hello@example.com')
        self.snippet_text.setAccessibleName('Text snippet to type')
        self.snippet_text.setFixedHeight(4 * self.snippet_text.fontMetrics().lineSpacing() + 12)
        self.snippet_delay = spin(12, 0, 500)
        self.snippet_delay.setSuffix(' ms')
        self.snippet_delay.setAccessibleName('Typing delay per keystroke')
        self.form.addRow("Text to type", self.snippet_text)
        self.form.addRow("Keystroke delay", self.snippet_delay)

    def build_scroll(self, action):
        self.scroll_axis = choices((("Vertical (+ up / − down)", "REL_WHEEL"), ("Horizontal (+ right / − left)", "REL_HWHEEL")),
                                   selected=action.axis)
        self.scroll_amount = spin(action.value if action.kind == 'scroll' else 1, -120, 120)
        self.form.addRow("Scroll direction", self.scroll_axis)
        self.form.addRow("Scroll amount", self.scroll_amount)

    def build_dpi(self, action):
        targets = [("Next stage", "up"), ("Previous stage", "down")]
        if not self.standalone_model:
            targets += [("Cycle stage up (wrap around)", "cycle_up"), ("Cycle stage down (wrap around)", "cycle_down")]
            if self.control not in PULSE_CONTROLS:
                targets += [("Sensitivity clutch (while held)", "clutch"),
                            ("On-the-fly sensitivity (hold + scroll)", "on_the_fly")]
        self.dpi_direction = choices(targets, selected=action.target if action.kind == 'dpi' else 'up')
        self.form.addRow("Sensitivity action", self.dpi_direction)
        clutch = action.kind == 'dpi' and action.target == 'clutch'
        self.clutch_percent = spin(action.value if clutch else CLUTCH_DEFAULT, 5, 200)
        self.clutch_percent.setSingleStep(5)
        self.clutch_percent.setSuffix('%')
        self.clutch_percent.setAccessibleName('Clutch sensitivity percentage')
        self.clutch_row, row = beside(self.clutch_percent)
        for percent in CLUTCH_PRESETS:
            preset = button(f'{percent}%', lambda _checked=False, p=percent: self.clutch_percent.setValue(p), row)
            preset.setProperty('small', True)
        self.form.addRow("Clutch sensitivity", self.clutch_row)

    def build_device(self, action):
        targets = [('Cycle wheel mode', 'wheel_mode_cycle'), ('Cycle onboard profile', 'onboard_profile_cycle')]
        # The V3's wheel has no presets to step through. Only an assignment from an older release still shows them.
        presets = [('Next HyperScroll preset', 'scroll_stage_up'), ('Previous HyperScroll preset', 'scroll_stage_down')]
        if not self.standalone_model and action.target in dict(presets).values():
            targets += presets
        self.device_action = choices(targets, selected=action.target)
        self.form.addRow('Native device action', self.device_action)
        self.support_note = QLabel()
        self.support_note.setWordWrap(True)
        self.support_note.setTextFormat(Qt.TextFormat.PlainText)
        self.form.addRow('Software use', self.support_note)

    def build_playback(self, action):
        # A wheel step is pressed and released at once, so it can never be held. A tilt can.
        pulse = self.control in PULSE_CONTROLS and not self.standalone_model
        self.playback = choices([(label, mode) for label, mode in (
            ("Once", "once"), ("Fixed count", "count"), ("While held", "held"), ("Toggle on/off", "toggle"))
            if mode != 'held' or not pulse], selected=action.playback)
        self.wished = action.playback, action.interval_ms  # Before the chosen kind of action limited them.
        self.limiting = False
        self.form.addRow("Playback", self.playback)
        self.count = spin(action.count, 1, 1000000)
        self.form.addRow("Repeat count", self.count)
        self.interval = spin(action.interval_ms, 0 if action.kind == 'macro' else 1)
        self.interval.setToolTip('Turbo and repeat scroll use the full interval between events. '
                                 'Macros add this gap between iterations, after their existing wait steps.')
        for changed in (self.playback.currentIndexChanged, self.interval.valueChanged):
            changed.connect(self.timing_changed)
        self.form.addRow("Turbo interval / extra macro gap (ms)", self.interval)
        self.press = spin(action.press_ms, 1, 60000)
        self.form.addRow("Turbo press duration (ms)", self.press)

    def build_profile(self, action, profiles):
        self.target = choices([*((profile.name, profile.id) for profile in profiles.values()),
                               ("Cycle next profile", ":next"), ("Cycle previous profile", ":prev"),
                               ("Return to Automatic (unpin)", ":automatic")], selected=action.target)
        self.target.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.form.addRow("Destination profile", self.target)

    def build_launch(self, action):
        url = url_target(action)
        self.launch_type = choices((('Executable or script', 'command'), ('Installed application', 'desktop'),
                                    ('Website / URL', 'url')),
                                   selected='desktop' if action.desktop_id else 'url' if url else 'command')
        self.form.addRow('Launch using', self.launch_type)
        self.argv = QLineEdit('' if url else shlex.join(action.argv))
        self.argv.setAccessibleName('Program and arguments')
        self.argv.setPlaceholderText('/usr/bin/editor "my file"')
        self.command_row, row = beside(self.argv)
        button('Browse…', self.choose_program, row)
        self.form.addRow("Program and arguments", self.command_row)
        self.url = QLineEdit(url)
        self.url.setPlaceholderText('https://example.com')
        self.url.setAccessibleName('Website URL')
        self.form.addRow('Website URL', self.url)
        self.desktop_id = action.desktop_id
        self.desktop_name = QLineEdit()
        self.desktop_name.setAccessibleName('Application')
        self.desktop_name.setReadOnly(True)
        self.desktop_name.setPlaceholderText('Choose an installed application')
        if action.desktop_id:
            try:
                self.desktop_name.setText(desktop_application(action.desktop_id).get_display_name())
            except (OSError, ValueError, RuntimeError):
                self.desktop_name.setText('Unavailable: ' + action.desktop_id)
            self.desktop_name.setToolTip(plain(action.desktop_id))
        self.desktop_row, row = beside(self.desktop_name)
        self.desktop_button = button('Choose application…', self.choose_desktop, row)
        self.form.addRow('Application', self.desktop_row)

    def build_footer(self, layout):
        self.error = Problem()
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        save = buttons.button(QDialogButtonBox.StandardButton.Save)
        save.setProperty('primary', True)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        save.setDefault(True)  # Once it is in the dialog: Enter in a field saves.

    # ---- Showing what the chosen kind needs ----

    def refresh(self):
        kind = self.kind.currentData()
        if kind not in {'keys', 'turbo'}:
            self.capture_button.cancel_capture()
        self.limit_timing(kind)
        hint = self.hint_for(kind)
        self.hint.setText(hint)
        self.hint.setVisible(bool(hint))
        interval_label = cast(QLabel, self.form.labelForField(self.interval))
        interval_label.setText('Repeat interval (ms)' if kind in ('turbo', 'scroll', 'ui:mouse') else 'Gap between repeats (ms)')
        support = self.support_for(kind)
        if support and support != self.support_note.text():
            announce(self.support_note, support)
        self.support_note.setText(support)
        shown = self.rows_for(kind) | ({'support_note'} if support else set())
        for name in ALL_ROWS:
            row = getattr(self, name)
            row.setEnabled(name in shown)
            self.form.setRowVisible(row, name in shown)
        self.macro.setVisible(kind == 'macro')
        if self.displayed_kind != kind:
            self.displayed_kind = kind
            self.error.clear()
            fit(self, *((scaled(710), scaled(610)) if kind == 'macro' else (scaled(570), 1)))
        else:
            fit(self)  # Another choice of the same kind can need more rows.

    def hint_for(self, kind):
        if kind == 'dpi':
            return DPI_HINTS.get(self.dpi_direction.currentData(), HINTS[kind])
        return (STANDALONE_HINTS.get(kind) if self.standalone_model else None) or HINTS.get(kind, '')

    def rows_for(self, kind):
        rows = set(ROWS.get(kind, ()))
        if kind == 'scroll' and not self.standalone_model:
            rows.add('playback')
        if (kind in {'macro', 'scroll'} and 'playback' in rows and self.playback.currentData() != 'once'
                or kind == 'ui:mouse' and mouse_preset_is_repeat(self.mouse_action.currentData() or '')):
            rows.add('interval')
        if kind == 'macro' and self.playback.currentData() == 'count':
            rows.add('count')
        if kind == 'dpi' and self.dpi_direction.currentData() == 'clutch':
            rows.add('clutch_row')
        if kind == 'launch':
            rows.add(LAUNCH_ROWS[self.launch_type.currentData()])
        return rows

    def timing_changed(self):
        if not self.limiting:
            self.wished = self.playback.currentData(), self.interval.value()

    def limit_timing(self, kind):
        """Offer only the playback modes and intervals this kind supports.

        Another kind may only be passed over on the way through the list, so what was chosen before
        is put back as soon as a kind supports it.
        """
        playback, interval = self.wished
        self.limiting = True
        try:
            self.interval.setMinimum(0 if kind == 'macro' else 1)
            self.interval.setValue(interval)
            self.limit_playback(kind, playback)
        finally:
            self.limiting = False

    def limit_playback(self, kind, wished):
        allowed = {'macro': {'once', 'count', 'held', 'toggle'}, 'turbo': {'held', 'toggle'},
                   'hypershift': {'held'} if self.standalone_model else {'held', 'toggle'},
                   'scroll': {'once'} if self.standalone_model else {'once', 'held', 'toggle'}}.get(kind)
        if allowed is None:
            return
        items = cast(QStandardItemModel, self.playback.model())
        offered = [self.playback.itemData(index) for index in range(self.playback.count())]
        for index, mode in enumerate(offered):
            items.item(index).setEnabled(mode in allowed)
        chosen = wished if wished in allowed and wished in offered else next(mode for mode in offered if mode in allowed)
        self.playback.setCurrentIndex(offered.index(chosen))

    def support_for(self, kind):
        """What the service needs from the mouse for this action; empty when there is nothing to say."""
        if not self.action_model or self.standalone_model or kind not in ('dpi', 'device'):
            return ''
        state = device_action_support(self.compose_dpi() if kind == 'dpi' else self.compose_device(),
                                      self.action_model, self.snapshot)
        return state.text if state else ''

    def use_playback(self, action: Action):
        index = self.playback.findData(action.playback)
        if index >= 0:
            self.playback.setCurrentIndex(index)
        self.count.setValue(action.count)
        self.interval.setValue(action.interval_ms)

    # ---- Choosing files and applications ----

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
            if run_dialog(dialog):
                app = dialog.selected()
                self.desktop_id = app.identifier
                self.desktop_name.setText(app.name)
                self.desktop_name.setToolTip(plain(app.identifier))
        except (OSError, ValueError, RuntimeError) as error:
            self.error.show_message(str(error))

    # ---- Composing the action, one method per kind ----

    def compose_keys(self):
        return Action('keys', keys=parse_chord(self.keys.text()))

    def compose_media(self):
        return Action('keys', keys=(self.media_action.currentData(),))

    def compose_mouse(self):
        return mouse_preset_action(self.mouse_action.currentData(), interval_ms=self.interval.value())

    def compose_shortcut(self):
        return Action('keys', keys=tuple(self.shortcut_action.currentData()))

    def compose_text(self):
        delay = self.snippet_delay.value()
        return text_to_macro(self.snippet_text.toPlainText(), key_ms=delay, gap_ms=delay)

    def compose_turbo(self):
        return Action('turbo', keys=parse_chord(self.keys.text()), playback=self.playback.currentData(),
                      count=self.count.value(), interval_ms=self.interval.value(), press_ms=self.press.value())

    def compose_macro(self):
        return Action('macro', steps=self.macro.read(), playback=self.playback.currentData(),
                      count=self.count.value(), interval_ms=self.interval.value())

    def compose_hypershift(self):
        return Action('hypershift', playback=self.playback.currentData())

    def compose_scroll(self):
        return Action('scroll', axis=self.scroll_axis.currentData(), value=self.scroll_amount.value(),
                      playback='once' if self.standalone_model else self.playback.currentData(),
                      interval_ms=self.interval.value())

    def compose_dpi(self):
        target = self.dpi_direction.currentData()
        return Action('dpi', target=target, value=self.clutch_percent.value() if target == 'clutch' else 1)

    def compose_device(self):
        return Action('device', target=self.device_action.currentData())

    def compose_profile(self):
        return Action('profile', target=self.target.currentData())

    def compose_launch(self):
        using = self.launch_type.currentData()
        if using == 'url':
            return open_url(self.url.text())
        if using == 'command':
            return Action('launch', argv=tuple(shlex.split(self.argv.text())))
        if not self.desktop_id:
            raise ConfigurationError('Choose an installed application')
        return Action('launch', desktop_id=self.desktop_id)

    def compose(self) -> Action:
        kind = self.kind.currentData()
        method = COMPOSERS.get(kind)
        return Action(kind) if method is None else method(self)

    def typed_chords_are_built(self):
        """Chords typed but not built yet would be lost: build them, or ask when steps exist already."""
        if self.kind.currentData() != 'macro' or not self.macro.typed.text().strip():
            return True
        if self.macro.count():
            self.macro.faulty = None  # The chords are what to correct, not the step that was wrong before.
            raise ConfigurationError('Choose Build steps to replace the table, or clear the typed chords to keep these steps.')
        return self.macro.build()

    def field_to_correct(self):
        """Where to change what compose() refused."""
        kind = self.kind.currentData()
        if kind == 'macro':
            return self.macro.field_to_correct()
        if kind == 'launch':
            return {'command': self.argv, 'url': self.url, 'desktop': self.desktop_button}[self.launch_type.currentData()]
        if kind == 'turbo':
            try:
                parse_chord(self.keys.text())
            except ValueError:
                return self.keys
            return self.press  # It has to be shorter than the interval.
        return {'keys': self.keys, 'ui:text': self.snippet_text, 'scroll': self.scroll_amount}.get(kind, self.kind)

    def save(self):
        try:
            if not self.typed_chords_are_built():
                return
            action = self.compose()
            if self.standalone_model and action.kind != 'passthrough':
                from .compile_onboard import encode_action
                encode_action(action, self.standalone_model)
                if action.kind == 'hypershift' and self.control in PULSE_CONTROLS:
                    raise ConfigurationError('Held HyperShift needs a button that can stay pressed')
        except ValueError as error:
            self.error.show_message(str(error), self.field_to_correct())
        else:
            self.finish(action)

    def reject(self):
        """Cancel, Escape and closing the window: a recording or a long text is not lost by a slip."""
        entered = any(text.strip() and text != shown for text, shown in zip(self.texts(), self.shown))
        lost = 'Macro steps were changed' if self.macro.unsaved() else 'Text was entered' if entered else ''
        if not lost or may_discard(self, lost):
            super().reject()

    def finish(self, action: Action):
        """Close with this action, once it is saved where the window saves it."""
        self.action = action
        try:
            if self.commit is not None and self.commit(action) is False:
                return
        except ValueError as error:
            self.error.show_message(str(error))
        else:
            self.accept()


# passthrough and disabled need nothing beyond their kind.
COMPOSERS = {
    'keys': ActionDialog.compose_keys, 'ui:media': ActionDialog.compose_media, 'ui:mouse': ActionDialog.compose_mouse,
    'ui:shortcut': ActionDialog.compose_shortcut, 'ui:text': ActionDialog.compose_text,
    'turbo': ActionDialog.compose_turbo, 'macro': ActionDialog.compose_macro,
    'hypershift': ActionDialog.compose_hypershift, 'scroll': ActionDialog.compose_scroll, 'dpi': ActionDialog.compose_dpi,
    'device': ActionDialog.compose_device, 'profile': ActionDialog.compose_profile, 'launch': ActionDialog.compose_launch,
}
