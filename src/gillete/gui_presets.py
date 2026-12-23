"""Categorized presets and live keyboard-chord capture for ActionDialog."""

from __future__ import annotations

from evdev import ecodes
from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import QPushButton

from .gui_widgets import announce
from .model import Action, ConfigurationError, Step, double_click, is_double_click
from .shortcuts import friendly_key

# (Label, evdev key name, onboard-memory compatible)
MEDIA_PRESETS: tuple[tuple[str, str, bool], ...] = (
    ('Volume up', 'KEY_VOLUMEUP', True),
    ('Volume down', 'KEY_VOLUMEDOWN', True),
    ('Mute volume', 'KEY_MUTE', True),
    ('Mute microphone', 'KEY_MICMUTE', False),
    ('Play / pause', 'KEY_PLAYPAUSE', True),
    ('Next track', 'KEY_NEXTSONG', True),
    ('Previous track', 'KEY_PREVIOUSSONG', True),
    ('Stop media', 'KEY_STOPCD', True),
    ('Brightness up', 'KEY_BRIGHTNESSUP', False),
    ('Brightness down', 'KEY_BRIGHTNESSDOWN', False),
)
MEDIA_KEYS = frozenset(key for _, key, _ in MEDIA_PRESETS)

# (Label, preset ID, onboard-memory compatible, requires holdable button)
MOUSE_PRESETS: tuple[tuple[str, str, bool, bool], ...] = (
    ('Left click', 'btn:BTN_LEFT', True, False),
    ('Right click', 'btn:BTN_RIGHT', True, False),
    ('Middle click', 'btn:BTN_MIDDLE', True, False),
    ('Back (Mouse 4)', 'btn:BTN_SIDE', True, False),
    ('Forward (Mouse 5)', 'btn:BTN_EXTRA', True, False),
    ('Double click', 'double_click', False, False),
    ('Scroll up (1 step)', 'scroll:REL_WHEEL:1:once', True, False),
    ('Scroll down (1 step)', 'scroll:REL_WHEEL:-1:once', True, False),
    ('Scroll left (1 step)', 'scroll:REL_HWHEEL:-1:once', True, False),
    ('Scroll right (1 step)', 'scroll:REL_HWHEEL:1:once', True, False),
    ('Repeat scroll up (while held)', 'scroll:REL_WHEEL:1:held', False, True),
    ('Repeat scroll down (while held)', 'scroll:REL_WHEEL:-1:held', False, True),
    ('Repeat scroll left (while held)', 'scroll:REL_HWHEEL:-1:held', False, True),
    ('Repeat scroll right (while held)', 'scroll:REL_HWHEEL:1:held', False, True),
)
MOUSE_BUTTON_KEYS = frozenset({'BTN_LEFT', 'BTN_RIGHT', 'BTN_MIDDLE', 'BTN_SIDE', 'BTN_EXTRA'})

# (Label, evdev chord tuple) — every preset is a single key plus modifiers,
# so all of them also compile cleanly to mouse memory.
SHORTCUT_PRESETS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ('Copy (Ctrl+C)', ('KEY_LEFTCTRL', 'KEY_C')),
    ('Cut (Ctrl+X)', ('KEY_LEFTCTRL', 'KEY_X')),
    ('Paste (Ctrl+V)', ('KEY_LEFTCTRL', 'KEY_V')),
    ('Undo (Ctrl+Z)', ('KEY_LEFTCTRL', 'KEY_Z')),
    ('Redo (Ctrl+Shift+Z)', ('KEY_LEFTCTRL', 'KEY_LEFTSHIFT', 'KEY_Z')),
    ('Select all (Ctrl+A)', ('KEY_LEFTCTRL', 'KEY_A')),
    ('Find (Ctrl+F)', ('KEY_LEFTCTRL', 'KEY_F')),
    ('Save (Ctrl+S)', ('KEY_LEFTCTRL', 'KEY_S')),
    ('Refresh (F5)', ('KEY_F5',)),
    ('New tab (Ctrl+T)', ('KEY_LEFTCTRL', 'KEY_T')),
    ('Close tab (Ctrl+W)', ('KEY_LEFTCTRL', 'KEY_W')),
    ('Reopen closed tab (Ctrl+Shift+T)', ('KEY_LEFTCTRL', 'KEY_LEFTSHIFT', 'KEY_T')),
    ('Next tab (Ctrl+Tab)', ('KEY_LEFTCTRL', 'KEY_TAB')),
    ('Previous tab (Ctrl+Shift+Tab)', ('KEY_LEFTCTRL', 'KEY_LEFTSHIFT', 'KEY_TAB')),
    ('Navigate back (Alt+Left)', ('KEY_LEFTALT', 'KEY_LEFT')),
    ('Navigate forward (Alt+Right)', ('KEY_LEFTALT', 'KEY_RIGHT')),
    ('Switch window (Alt+Tab)', ('KEY_LEFTALT', 'KEY_TAB')),
    ('Close window (Alt+F4)', ('KEY_LEFTALT', 'KEY_F4')),
    ('Zoom in (Ctrl+=)', ('KEY_LEFTCTRL', 'KEY_EQUAL')),
    ('Zoom out (Ctrl+-)', ('KEY_LEFTCTRL', 'KEY_MINUS')),
    ('Reset zoom (Ctrl+0)', ('KEY_LEFTCTRL', 'KEY_0')),
    ('Screenshot (Print Screen)', ('KEY_SYSRQ',)),
)

CLUTCH_PRESETS = (25, 40, 50, 75)

# Quick-insert items for the ActionDialog macro step editor.
MACRO_INSERT_ITEMS: tuple[tuple[str, tuple[Step, ...]], ...] = (
    ('Left click', (Step('down', key='BTN_LEFT'), Step('wait', milliseconds=25), Step('up', key='BTN_LEFT'))),
    ('Right click', (Step('down', key='BTN_RIGHT'), Step('wait', milliseconds=25), Step('up', key='BTN_RIGHT'))),
    ('Middle click', (Step('down', key='BTN_MIDDLE'), Step('wait', milliseconds=25), Step('up', key='BTN_MIDDLE'))),
    ('Back (Mouse 4)', (Step('down', key='BTN_SIDE'), Step('wait', milliseconds=25), Step('up', key='BTN_SIDE'))),
    ('Forward (Mouse 5)', (Step('down', key='BTN_EXTRA'), Step('wait', milliseconds=25), Step('up', key='BTN_EXTRA'))),
    ('Scroll up (1 step)', (Step('relative', axis='REL_WHEEL', value=1),)),
    ('Scroll down (1 step)', (Step('relative', axis='REL_WHEEL', value=-1),)),
    ('Volume up', (Step('down', key='KEY_VOLUMEUP'), Step('wait', milliseconds=20), Step('up', key='KEY_VOLUMEUP'))),
    ('Volume down', (Step('down', key='KEY_VOLUMEDOWN'), Step('wait', milliseconds=20), Step('up', key='KEY_VOLUMEDOWN'))),
    ('Mute volume', (Step('down', key='KEY_MUTE'), Step('wait', milliseconds=20), Step('up', key='KEY_MUTE'))),
    ('Play / pause', (Step('down', key='KEY_PLAYPAUSE'), Step('wait', milliseconds=20), Step('up', key='KEY_PLAYPAUSE'))),
    ('Delay (100 ms)', (Step('wait', milliseconds=100),)),
)

# US-layout ASCII character -> (evdev key, needs_shift) for Type text snippet macros.
_TEXT_CHAR_MAP: dict[str, tuple[str, bool]] = {
    **{chr(97 + i): (f'KEY_{chr(65 + i)}', False) for i in range(26)},
    **{chr(65 + i): (f'KEY_{chr(65 + i)}', True) for i in range(26)},
    **{d: (f'KEY_{d}', False) for d in '0123456789'},
    '!': ('KEY_1', True), '@': ('KEY_2', True), '#': ('KEY_3', True), '$': ('KEY_4', True),
    '%': ('KEY_5', True), '^': ('KEY_6', True), '&': ('KEY_7', True), '*': ('KEY_8', True),
    '(': ('KEY_9', True), ')': ('KEY_0', True),
    ' ': ('KEY_SPACE', False), '\t': ('KEY_TAB', False), '\n': ('KEY_ENTER', False),
    '-': ('KEY_MINUS', False), '_': ('KEY_MINUS', True),
    '=': ('KEY_EQUAL', False), '+': ('KEY_EQUAL', True),
    '[': ('KEY_LEFTBRACE', False), '{': ('KEY_LEFTBRACE', True),
    ']': ('KEY_RIGHTBRACE', False), '}': ('KEY_RIGHTBRACE', True),
    '\\': ('KEY_BACKSLASH', False), '|': ('KEY_BACKSLASH', True),
    ';': ('KEY_SEMICOLON', False), ':': ('KEY_SEMICOLON', True),
    "'": ('KEY_APOSTROPHE', False), '"': ('KEY_APOSTROPHE', True),
    '`': ('KEY_GRAVE', False), '~': ('KEY_GRAVE', True),
    ',': ('KEY_COMMA', False), '<': ('KEY_COMMA', True),
    '.': ('KEY_DOT', False), '>': ('KEY_DOT', True),
    '/': ('KEY_SLASH', False), '?': ('KEY_SLASH', True),
}


def text_to_macro(text: str, *, key_ms: int = 12, gap_ms: int = 12) -> Action:
    """Convert an ASCII text snippet into a balanced, cancellable key-press macro."""
    if not isinstance(text, str) or not text:
        raise ConfigurationError('Enter text to type')
    normalized = text.replace('\r\n', '\n').replace('\r', '\n')
    steps: list[Step] = []
    for index, ch in enumerate(normalized):
        entry = _TEXT_CHAR_MAP.get(ch)
        if entry is None:
            raise ConfigurationError(f'Unsupported character in text snippet: {ch!r} (ASCII printable, tab and newline are supported)')
        key, shifted = entry
        if index and gap_ms:
            steps.append(Step('wait', milliseconds=gap_ms))
        if shifted:
            steps.append(Step('down', key='KEY_LEFTSHIFT'))
        steps.append(Step('down', key=key))
        if key_ms:
            steps.append(Step('wait', milliseconds=key_ms))
        steps.append(Step('up', key=key))
        if shifted:
            steps.append(Step('up', key='KEY_LEFTSHIFT'))
    if len(steps) > 10000:
        raise ConfigurationError('Text snippet is too long for a single macro (maximum 10,000 steps)')
    return Action('macro', steps=tuple(steps), playback='once')


def mouse_preset_is_repeat(preset_id: str) -> bool:
    return preset_id.startswith('scroll:') and preset_id.endswith(':held')


def mouse_preset_action(preset_id: str, *, interval_ms: int = 50) -> Action:
    if preset_id.startswith('btn:'):
        return Action('keys', keys=(preset_id.removeprefix('btn:'),))
    if preset_id == 'double_click':
        return double_click()
    if preset_id.startswith('scroll:'):
        _, axis, value, playback = preset_id.split(':')
        return Action('scroll', axis=axis, value=int(value), playback=playback, interval_ms=interval_ms)
    raise ValueError(f'Unknown mouse preset: {preset_id}')


def initial_ui_kind(action: Action, *, standalone_model=None) -> str:
    """Choose the friendliest ActionDialog category for an existing Action."""
    if action.kind == 'keys' and len(action.keys) == 1:
        key = action.keys[0]
        if key in MEDIA_KEYS:
            if not standalone_model or any(k == key and ok for _, k, ok in MEDIA_PRESETS):
                return 'ui:media'
        if key in MOUSE_BUTTON_KEYS:
            return 'ui:mouse'
    if is_double_click(action) and not standalone_model:
        return 'ui:mouse'
    return action.kind


def initial_mouse_preset(action: Action) -> str:
    if action.kind == 'keys' and len(action.keys) == 1 and action.keys[0] in MOUSE_BUTTON_KEYS:
        return 'btn:' + action.keys[0]
    if is_double_click(action):
        return 'double_click'
    return 'btn:BTN_LEFT'


_QT_MODIFIER_KEYS = {
    Qt.Key.Key_Control: 'KEY_LEFTCTRL',
    Qt.Key.Key_Shift: 'KEY_LEFTSHIFT',
    Qt.Key.Key_Alt: 'KEY_LEFTALT',
    Qt.Key.Key_Meta: 'KEY_LEFTMETA',
    Qt.Key.Key_Super_L: 'KEY_LEFTMETA',
    Qt.Key.Key_Super_R: 'KEY_RIGHTMETA',
    Qt.Key.Key_AltGr: 'KEY_RIGHTALT',
}

_QT_KEY_MAP = {
    **{getattr(Qt.Key, f'Key_{chr(65 + i)}'): f'KEY_{chr(65 + i)}' for i in range(26)},
    **{getattr(Qt.Key, f'Key_{d}'): f'KEY_{d}' for d in '0123456789'},
    **{getattr(Qt.Key, f'Key_F{i}'): f'KEY_F{i}' for i in range(1, 25)},
    Qt.Key.Key_Exclam: 'KEY_1', Qt.Key.Key_At: 'KEY_2', Qt.Key.Key_NumberSign: 'KEY_3',
    Qt.Key.Key_Dollar: 'KEY_4', Qt.Key.Key_Percent: 'KEY_5', Qt.Key.Key_AsciiCircum: 'KEY_6',
    Qt.Key.Key_Ampersand: 'KEY_7', Qt.Key.Key_Asterisk: 'KEY_8',
    Qt.Key.Key_ParenLeft: 'KEY_9', Qt.Key.Key_ParenRight: 'KEY_0',
    Qt.Key.Key_Return: 'KEY_ENTER', Qt.Key.Key_Enter: 'KEY_KPENTER',
    Qt.Key.Key_Escape: 'KEY_ESC', Qt.Key.Key_Backspace: 'KEY_BACKSPACE',
    Qt.Key.Key_Tab: 'KEY_TAB', Qt.Key.Key_Backtab: 'KEY_TAB', Qt.Key.Key_Space: 'KEY_SPACE',
    Qt.Key.Key_Insert: 'KEY_INSERT', Qt.Key.Key_Delete: 'KEY_DELETE',
    Qt.Key.Key_Home: 'KEY_HOME', Qt.Key.Key_End: 'KEY_END',
    Qt.Key.Key_PageUp: 'KEY_PAGEUP', Qt.Key.Key_PageDown: 'KEY_PAGEDOWN',
    Qt.Key.Key_Left: 'KEY_LEFT', Qt.Key.Key_Right: 'KEY_RIGHT',
    Qt.Key.Key_Up: 'KEY_UP', Qt.Key.Key_Down: 'KEY_DOWN',
    Qt.Key.Key_Minus: 'KEY_MINUS', Qt.Key.Key_Underscore: 'KEY_MINUS',
    Qt.Key.Key_Equal: 'KEY_EQUAL', Qt.Key.Key_Plus: 'KEY_EQUAL',
    Qt.Key.Key_BracketLeft: 'KEY_LEFTBRACE', Qt.Key.Key_BraceLeft: 'KEY_LEFTBRACE',
    Qt.Key.Key_BracketRight: 'KEY_RIGHTBRACE', Qt.Key.Key_BraceRight: 'KEY_RIGHTBRACE',
    Qt.Key.Key_Backslash: 'KEY_BACKSLASH', Qt.Key.Key_Bar: 'KEY_BACKSLASH',
    Qt.Key.Key_Semicolon: 'KEY_SEMICOLON', Qt.Key.Key_Colon: 'KEY_SEMICOLON',
    Qt.Key.Key_Apostrophe: 'KEY_APOSTROPHE', Qt.Key.Key_QuoteDbl: 'KEY_APOSTROPHE',
    Qt.Key.Key_QuoteLeft: 'KEY_GRAVE', Qt.Key.Key_AsciiTilde: 'KEY_GRAVE',
    Qt.Key.Key_Comma: 'KEY_COMMA', Qt.Key.Key_Less: 'KEY_COMMA',
    Qt.Key.Key_Period: 'KEY_DOT', Qt.Key.Key_Greater: 'KEY_DOT',
    Qt.Key.Key_Slash: 'KEY_SLASH', Qt.Key.Key_Question: 'KEY_SLASH',
    Qt.Key.Key_CapsLock: 'KEY_CAPSLOCK', Qt.Key.Key_NumLock: 'KEY_NUMLOCK',
    Qt.Key.Key_ScrollLock: 'KEY_SCROLLLOCK', Qt.Key.Key_Pause: 'KEY_PAUSE',
    Qt.Key.Key_Print: 'KEY_SYSRQ', Qt.Key.Key_SysReq: 'KEY_SYSRQ', Qt.Key.Key_Menu: 'KEY_COMPOSE',
    Qt.Key.Key_VolumeUp: 'KEY_VOLUMEUP', Qt.Key.Key_VolumeDown: 'KEY_VOLUMEDOWN',
    Qt.Key.Key_VolumeMute: 'KEY_MUTE', Qt.Key.Key_MicMute: 'KEY_MICMUTE',
    Qt.Key.Key_MediaTogglePlayPause: 'KEY_PLAYPAUSE', Qt.Key.Key_MediaPlay: 'KEY_PLAYPAUSE',
    Qt.Key.Key_MediaPause: 'KEY_PLAYPAUSE', Qt.Key.Key_MediaNext: 'KEY_NEXTSONG',
    Qt.Key.Key_MediaPrevious: 'KEY_PREVIOUSSONG', Qt.Key.Key_MediaStop: 'KEY_STOPCD',
    Qt.Key.Key_MonBrightnessUp: 'KEY_BRIGHTNESSUP', Qt.Key.Key_MonBrightnessDown: 'KEY_BRIGHTNESSDOWN',
}

_QT_KEYPAD_MAP = {
    **{getattr(Qt.Key, f'Key_{d}'): f'KEY_KP{d}' for d in '0123456789'},
    Qt.Key.Key_Plus: 'KEY_KPPLUS',
    Qt.Key.Key_Minus: 'KEY_KPMINUS',
    Qt.Key.Key_Asterisk: 'KEY_KPASTERISK',
    Qt.Key.Key_Slash: 'KEY_KPSLASH',
    Qt.Key.Key_Period: 'KEY_KPDOT',
    Qt.Key.Key_Comma: 'KEY_KPCOMMA',
    Qt.Key.Key_Equal: 'KEY_KPEQUAL',
    Qt.Key.Key_Enter: 'KEY_KPENTER',
    Qt.Key.Key_Return: 'KEY_KPENTER',
}

# The keys that a keyboard layout gives another symbol, by the number Wayland and X11 send for their place.
_PLACES = {ecodes.ecodes[name] + 8: name
           for name in (*(key for key, _shifted in _TEXT_CHAR_MAP.values()), 'KEY_102ND', 'KEY_RO', 'KEY_YEN')}

_MODIFIER_FLAGS = (
    (Qt.KeyboardModifier.ControlModifier, 'KEY_LEFTCTRL'),
    (Qt.KeyboardModifier.AltModifier, 'KEY_LEFTALT'),
    (Qt.KeyboardModifier.ShiftModifier, 'KEY_LEFTSHIFT'),
    (Qt.KeyboardModifier.MetaModifier, 'KEY_LEFTMETA'),
)


def qt_event_to_chord(event) -> tuple[str, ...] | None:
    """Convert a QKeyEvent into a canonical tuple of Linux evdev key names, or None.

    A letter, digit or sign is named by its place on the keyboard: that is what is sent when the action
    plays, and the desktop's layout makes the same symbol of it again.
    """
    key = event.key()
    if key in _QT_MODIFIER_KEYS:
        return None
    mods = event.modifiers()
    if mods & Qt.KeyboardModifier.KeypadModifier and key in _QT_KEYPAD_MAP:
        mapped = _QT_KEYPAD_MAP[key]
    else:
        mapped = _PLACES.get(event.nativeScanCode()) or _QT_KEY_MAP.get(key)
    if mapped is None:
        return None
    chord = [name for flag, name in _MODIFIER_FLAGS if mods & flag]
    if mapped not in chord:
        chord.append(mapped)
    return tuple(chord)


class KeyCaptureButton(QPushButton):
    """Toggle button that captures the next pressed key or modifier chord without a global grab."""

    captured = Signal(str)

    def __init__(self, parent=None):
        super().__init__('Capture…', parent)
        self.setCheckable(True)
        self.setAccessibleName('Capture keyboard shortcut')
        self.setToolTip('Click, then press any key or chord. Press Escape to cancel. '
                        'Keys are named by their place on a US keyboard.')
        self._pending_modifier: str | None = None
        self.toggled.connect(self._on_toggled)

    def _on_toggled(self, active: bool):
        self._pending_modifier = None
        self.setText('Press a key…' if active else 'Capture…')
        if active:
            self.setFocus(Qt.FocusReason.OtherFocusReason)

    def finish(self, chord):
        self.setChecked(False)
        self.captured.emit(chord)
        announce(self, f'Captured {chord}')  # It appears in another field.

    def cancel_capture(self):
        if self.isChecked():
            self.setChecked(False)

    def focusNextPrevChild(self, next_child):
        if self.isChecked():
            return False
        return super().focusNextPrevChild(next_child)

    def event(self, event):
        if self.isChecked():
            if event.type() == QEvent.Type.ShortcutOverride:
                event.accept()
                return True
            if event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
                self.keyPressEvent(event)
                return True
        return super().event(event)

    def keyPressEvent(self, event):
        if event.isAutoRepeat():
            event.accept()  # Of a captured Enter, too: it must not press this button again.
            return
        if not self.isChecked():
            super().keyPressEvent(event)
            return
        event.accept()
        key = event.key()
        if key == Qt.Key.Key_Escape and not event.modifiers():
            self.cancel_capture()
            return
        if key in _QT_MODIFIER_KEYS:
            self._pending_modifier = _QT_MODIFIER_KEYS[key]
            return
        self._pending_modifier = None
        chord = qt_event_to_chord(event)
        if chord:
            self.finish('+'.join(friendly_key(k) for k in chord))

    def keyReleaseEvent(self, event):
        if not self.isChecked():
            super().keyReleaseEvent(event)
            return
        event.accept()
        if event.isAutoRepeat():
            return
        if self._pending_modifier and event.key() in _QT_MODIFIER_KEYS:
            key_name = self._pending_modifier
            self._pending_modifier = None
            self.finish(friendly_key(key_name))

    def focusOutEvent(self, event):
        self.cancel_capture()
        super().focusOutEvent(event)
