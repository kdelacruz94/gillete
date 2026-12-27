"""User-facing shortcut notation; commas separate chords, + joins held keys."""

from .model import ConfigurationError, distinct_keys, is_double_click, key_code, url_target

ALIASES = {"ctrl": "KEY_LEFTCTRL", "control": "KEY_LEFTCTRL", "alt": "KEY_LEFTALT",
           "shift": "KEY_LEFTSHIFT", "super": "KEY_LEFTMETA", "meta": "KEY_LEFTMETA",
           "win": "KEY_LEFTMETA", "enter": "KEY_ENTER", "return": "KEY_ENTER",
           "esc": "KEY_ESC", "escape": "KEY_ESC", "space": "KEY_SPACE", "tab": "KEY_TAB",
           "backspace": "KEY_BACKSPACE", "delete": "KEY_DELETE", "insert": "KEY_INSERT",
           "home": "KEY_HOME", "end": "KEY_END", "pageup": "KEY_PAGEUP", "pagedown": "KEY_PAGEDOWN",
           "left": "KEY_LEFT", "right": "KEY_RIGHT", "up": "KEY_UP", "down": "KEY_DOWN",
           "comma": "KEY_COMMA", "period": "KEY_DOT", "minus": "KEY_MINUS", "equal": "KEY_EQUAL",
           "slash": "KEY_SLASH", "semicolon": "KEY_SEMICOLON", "apostrophe": "KEY_APOSTROPHE",
           "backslash": "KEY_BACKSLASH", "grave": "KEY_GRAVE",
           "leftbrace": "KEY_LEFTBRACE", "rightbrace": "KEY_RIGHTBRACE",
           "leftclick": "BTN_LEFT", "left click": "BTN_LEFT",
           "rightclick": "BTN_RIGHT", "right click": "BTN_RIGHT",
           "middleclick": "BTN_MIDDLE", "middle click": "BTN_MIDDLE",
           "back": "BTN_SIDE", "mouse4": "BTN_SIDE", "mouse 4": "BTN_SIDE",
           "forward": "BTN_EXTRA", "mouse5": "BTN_EXTRA", "mouse 5": "BTN_EXTRA",
           "volumeup": "KEY_VOLUMEUP", "volume up": "KEY_VOLUMEUP",
           "volumedown": "KEY_VOLUMEDOWN", "volume down": "KEY_VOLUMEDOWN", "vol-": "KEY_VOLUMEDOWN",
           "mute": "KEY_MUTE", "mutevolume": "KEY_MUTE", "mute volume": "KEY_MUTE",
           "micmute": "KEY_MICMUTE", "mic mute": "KEY_MICMUTE", "mutemic": "KEY_MICMUTE",
           "playpause": "KEY_PLAYPAUSE", "play/pause": "KEY_PLAYPAUSE", "play pause": "KEY_PLAYPAUSE",
           "nexttrack": "KEY_NEXTSONG", "next track": "KEY_NEXTSONG", "nextsong": "KEY_NEXTSONG",
           "prevtrack": "KEY_PREVIOUSSONG", "prev track": "KEY_PREVIOUSSONG",
           "previoustrack": "KEY_PREVIOUSSONG", "previous track": "KEY_PREVIOUSSONG",
           "previoussong": "KEY_PREVIOUSSONG",
           "mediastop": "KEY_STOPCD", "media stop": "KEY_STOPCD", "stopcd": "KEY_STOPCD",
           "brightnessup": "KEY_BRIGHTNESSUP", "brightness up": "KEY_BRIGHTNESSUP",
           "brightnessdown": "KEY_BRIGHTNESSDOWN", "brightness down": "KEY_BRIGHTNESSDOWN"}


def parse_key(text: str) -> str:
    token = text.strip()
    key = ALIASES.get(token.lower(), token.upper() if token.upper().startswith(("KEY_", "BTN_"))
                      else "KEY_" + token.upper())
    key_code(key)
    return key


def parse_chord(text: str) -> tuple[str, ...]:
    keys = tuple(parse_key(k) for k in text.split("+"))
    if not keys or not distinct_keys(keys):
        raise ConfigurationError("A chord needs distinct keys")
    return keys


def parse_sequence(text: str) -> tuple[tuple[str, ...], ...]:
    return tuple(parse_chord(chord) for chord in text.split(","))


def friendly_key(key: str) -> str:
    common = {"KEY_LEFTCTRL": "Ctrl", "KEY_LEFTALT": "Alt", "KEY_LEFTSHIFT": "Shift",
              "KEY_LEFTMETA": "Super", "BTN_LEFT": "LeftClick", "BTN_RIGHT": "RightClick",
              "BTN_MIDDLE": "MiddleClick", "BTN_SIDE": "Back", "BTN_EXTRA": "Forward",
              "KEY_VOLUMEUP": "VolumeUp", "KEY_VOLUMEDOWN": "VolumeDown", "KEY_MUTE": "Mute",
              "KEY_MICMUTE": "MicMute", "KEY_PLAYPAUSE": "PlayPause", "KEY_NEXTSONG": "NextTrack",
              "KEY_PREVIOUSSONG": "PrevTrack", "KEY_STOPCD": "MediaStop",
              "KEY_BRIGHTNESSUP": "BrightnessUp", "KEY_BRIGHTNESSDOWN": "BrightnessDown"}
    candidate = common.get(key, key.removeprefix("KEY_").removeprefix("BTN_").title())
    # Display aliases must preserve the exact Linux event code when edited.
    try:
        if key_code(parse_key(candidate)) == key_code(key):
            return candidate
    except ConfigurationError:
        pass
    return key


def macro_events(steps) -> list[str]:
    """What a macro does, in order and in words: chords such as Alt+H, scrolling and pointer movement."""
    events, held, chord = [], set(), []
    for step in steps:
        if step.kind == 'down':
            held.add(key_code(step.key))
            chord.append(friendly_key(step.key))
        elif step.kind == 'up':
            held.discard(key_code(step.key))
            if not held and chord:
                events.append('+'.join(chord))
                chord = []
        elif step.kind == 'relative':
            name = {'REL_WHEEL': 'scroll up' if step.value > 0 else 'scroll down',
                    'REL_HWHEEL': 'scroll right' if step.value > 0 else 'scroll left'}.get(step.axis, 'pointer movement')
            if held and name not in chord:
                chord.append(name)
            elif not held and events[-1:] != [name]:
                events.append(name)
    return events


PROFILE_TARGET_LABELS = {":next": "Next profile", ":prev": "Previous profile", ":automatic": "Automatic profiles"}
DPI_TARGET_LABELS = {"up": "DPI up", "down": "DPI down", "cycle_up": "DPI cycle up",
                     "cycle_down": "DPI cycle down", "on_the_fly": "On-the-fly DPI"}


def counted(number, thing):
    return f'{number} {thing}' if number == 1 else f'{number} {thing}s'


def describe(action, profiles=None) -> str:
    """An action in words. profiles, by identifier, gives the name of one it switches to."""
    if action.kind == 'device':
        return {'wheel_mode_cycle': 'Cycle wheel mode',
                'onboard_profile_cycle': 'Cycle onboard profile',
                'scroll_stage_up': 'Next HyperScroll preset',
                'scroll_stage_down': 'Previous HyperScroll preset'}[action.target]
    if action.kind == "scroll":
        direction = ("up" if action.value > 0 else "down") if action.axis == "REL_WHEEL" else ("right" if action.value > 0 else "left")
        if action.playback == "once":
            return f"Scroll {direction} · {abs(action.value)}"
        step = f" · {abs(action.value)}" if abs(action.value) != 1 else ""
        return f"Repeat scroll {direction}{step} · {action.playback} · {action.interval_ms} ms"
    if action.kind == "dpi":
        if action.target == "clutch":
            return f"DPI clutch · {action.value}%"
        return DPI_TARGET_LABELS.get(action.target, "DPI " + action.target)
    if action.kind in {"keys", "turbo"}:
        chord = "+".join(friendly_key(k) for k in action.keys)
        return chord if action.kind == "keys" else f"Turbo {chord} · {action.playback} · {action.interval_ms} ms"
    if action.kind == "macro":
        if is_double_click(action):
            return "Double click"
        playback = counted(action.count, 'time') if action.playback == 'count' else action.playback
        return f"Macro · {counted(len(action.steps), 'step')} · {playback}"
    if action.kind == "hypershift":
        return f"HyperShift · {action.playback}"
    if action.kind == "launch":
        if url := url_target(action):
            return "Open " + url
        return "Launch " + (action.desktop_id.removesuffix('.desktop') or action.argv[0])
    if action.kind == "profile":
        if action.target in PROFILE_TARGET_LABELS:
            return PROFILE_TARGET_LABELS[action.target]
        if profiles is None:
            return 'Switch profile'
        return 'Profile: ' + (profiles[action.target].name if action.target in profiles else '(missing)')
    return {"passthrough": "Stored mouse assignment", "disabled": "Disabled"}.get(action.kind, action.kind)
