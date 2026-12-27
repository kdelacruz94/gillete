"""Compile supported actions to stored bindings; never silently omit software actions."""

from dataclasses import dataclass

from .model import Action, MODEL_CONTROLS, MODELS, Profile
from .hypershift import PULSE_CONTROLS, shifted_controls
from .bindings import Location
from .protocol import ProtocolError, V2_CONTROLS


V3_CONTROLS = {**V2_CONTROLS, "ring_finger": 0x39, "top_front": 0x6A,
               "top_rear": 0x80, "profile_button": 0x0E}
CONTROL_IDS = {MODELS[0]: V2_CONTROLS, MODELS[1]: V3_CONTROLS}
# V3 physical correspondence is documented by OpenSnek's pinned 2026-10-17
# capture; local normal/shifted side-12 programming is verified separately.
MODIFIERS = dict(zip(("KEY_LEFTCTRL", "KEY_LEFTSHIFT", "KEY_LEFTALT", "KEY_LEFTMETA",
                      "KEY_RIGHTCTRL", "KEY_RIGHTSHIFT", "KEY_RIGHTALT", "KEY_RIGHTMETA"), range(8)))
def consecutive(first, *names):
    """HID usages that follow each other in the usage table."""
    return {f"KEY_{name}": first + offset for offset, name in enumerate(names)}


USAGES = {
    **consecutive(0x04, *"ABCDEFGHIJKLMNOPQRSTUVWXYZ"),
    **consecutive(0x1E, *"1234567890"),
    **consecutive(0x28, "ENTER", "ESC", "BACKSPACE", "TAB", "SPACE", "MINUS", "EQUAL",
                  "LEFTBRACE", "RIGHTBRACE", "BACKSLASH"),
    **consecutive(0x33, "SEMICOLON", "APOSTROPHE", "GRAVE", "COMMA", "DOT", "SLASH", "CAPSLOCK"),
    **consecutive(0x3A, *(f"F{i}" for i in range(1, 13))),
    **consecutive(0x46, "SYSRQ", "SCROLLLOCK", "PAUSE", "INSERT", "HOME", "PAGEUP", "DELETE", "END", "PAGEDOWN",
                  "RIGHT", "LEFT", "DOWN", "UP", "NUMLOCK", "KPSLASH", "KPASTERISK", "KPMINUS", "KPPLUS", "KPENTER"),
    **consecutive(0x59, *(f"KP{i}" for i in range(1, 10)), "KP0", "KPDOT", "102ND", "COMPOSE"),
    **consecutive(0x68, *(f"F{i}" for i in range(13, 25))),
    **{key: 0xE0 + bit for key, bit in MODIFIERS.items()},
}
MEDIA = {"KEY_VOLUMEUP": 0xE9, "KEY_VOLUMEDOWN": 0xEA, "KEY_MUTE": 0xE2,
         "KEY_PLAYPAUSE": 0xCD, "KEY_NEXTSONG": 0xB5, "KEY_PREVIOUSSONG": 0xB6,
         "KEY_STOPCD": 0xB7}
MOUSE = {"BTN_LEFT": 1, "BTN_RIGHT": 2, "BTN_MIDDLE": 3, "BTN_SIDE": 4, "BTN_EXTRA": 5}


class SoftwareOnly(ValueError):
    pass


# Stored functions with one exact byte pattern each.
KNOWN_FUNCTIONS = {bytes.fromhex(raw): label for raw, label in (
    ("00000000000000", "Disabled"), ("00010000000000", "Disabled"),
    ("0c010100000000", "HyperShift (hold)"), ("0c013900000000", "HyperShift (hold)"),
    ("06010100000000", "DPI up"), ("06010200000000", "DPI down"),
    ("06010600000000", "DPI cycle up"), ("06010700000000", "DPI cycle down"),
    ("07010400000000", "Cycle onboard profile"), ("12010100000000", "Cycle wheel mode"),
)}
MOUSE_LABELS = {1: "Left click", 2: "Right click", 3: "Wheel click", 4: "Back", 5: "Forward",
                9: "Scroll up", 10: "Scroll down"}


def named(table: dict[str, int], code: int) -> str | None:
    return next((key for key, value in table.items() if value == code), None)


def chord(mask: int, usage: int) -> list[str]:
    """The keys a stored modifier mask and HID usage stand for; empty for an unknown usage."""
    key = named(USAGES, usage)
    return [*(name for name, bit in MODIFIERS.items() if mask & (1 << bit)), key] if key else []


def describe_function(function: bytes) -> str:
    """Conservative display decoding; unrecognized bytes remain preserved."""
    if len(function) != 7:
        return "Unrecognized device action"
    if function in KNOWN_FUNCTIONS:
        return KNOWN_FUNCTIONS[function]
    kind, size, *values = function
    return describe_input(kind, size, *values) or describe_stored(kind, size, *values) or "Device-defined action"


def describe_input(kind, size, a, b, c, d, e) -> str | None:
    """One key, chord, click, scroll or media press."""
    from .shortcuts import friendly_key
    if kind == 2 and size in (1, 2) and not (c or d or e) and (keys := chord(a, b)):
        return "+".join(friendly_key(k) for k in dict.fromkeys(keys))
    if kind == 1 and size == 1 and not (b or c or d or e):
        return MOUSE_LABELS.get(a, "Device mouse action")
    if kind == 0x0E and size in (1, 3) and a in (0x68, 0x69) and (b, c, d, e) == (0, 0x14, 0, 0):
        return "Scroll left" if a == 0x68 else "Scroll right"
    if kind == 0x0A and size == 2 and not (a or c or d or e) and (key := named(MEDIA, b)):
        return friendly_key(key)
    return None


def describe_stored(kind, size, a, b, c, d, e) -> str | None:
    """Name a stored turbo or macro family only.

    Timing and referenced macro content remain unresolved; stored_actions deliberately cannot
    execute them yet. See docs/remaining-protocol-research.md for capture/source boundaries.
    """
    from .shortcuts import friendly_key
    if kind == 0x0D and size == 4 and not e and (keys := chord(a, b)):
        return (f"Stored turbo {'+'.join(friendly_key(k) for k in keys)} · "
                f'raw parameter 0x{c:02x}{d:02x} (timing unverified)')
    if kind == 0x0E and size == 3 and not (d or e) and (key := named(MOUSE, a)):
        return f'Stored turbo {friendly_key(key)} · raw parameter 0x{b:02x}{c:02x} (timing unverified)'
    if kind == 3 and size == 3 and not (d or e):
        playback = 'once' if c == 1 else f'raw repeat count {c}'
        return f'Stored macro reference 0x{a:02x}{b:02x} · {playback} (content not loaded)'
    if size != 2 or c or d or e:
        return None
    if kind == 5:
        return f'Stored toggle-macro reference 0x{a:02x}{b:02x} (content unresolved)'
    if kind in (4, 15):
        family = 'held' if kind == 4 else 'sequence'
        return f'Stored {family}-macro reference 0x{a:02x}{b:02x} (content not loaded)'
    return None


def stored(kind: int, *values: int) -> bytes:
    """A stored function: its kind, how many value bytes it uses, then the padded values."""
    return bytes((kind, len(values), *values)).ljust(7, b'\0')


def encode_device(action: Action, model: str) -> bytes:
    if model != MODELS[1]:
        raise SoftwareOnly('This native device action is supported only on the V3')
    if action.target not in {'wheel_mode_cycle', 'onboard_profile_cycle'}:
        raise SoftwareOnly('HyperScroll preset cycling requires the Linux service')
    return stored(0x12, 1) if action.target == 'wheel_mode_cycle' else stored(7, 4)


def encode_hypershift(action: Action, model: str) -> bytes:
    if action.playback != "held":
        raise service_only(action)
    return stored(0x0C, 1 if model == MODELS[0] else 0x39)


def encode_dpi(action: Action, model: str) -> bytes:
    if action.target not in {"up", "down"}:
        raise SoftwareOnly("DPI cycling and sensitivity clutch require the Linux service")
    return stored(6, 1 if action.target == "up" else 2)


def encode_scroll(action: Action, model: str) -> bytes:
    if action.playback != "once":
        raise SoftwareOnly("Repeat scrolling requires the Linux service")
    if abs(action.value) != 1:
        raise SoftwareOnly("Multi-step scroll amounts require the service")
    if action.axis == "REL_WHEEL":
        return stored(1, 9 if action.value > 0 else 10)
    # Sideways: each mouse stores its own size byte for the same values.
    return bytes((0x0E, 3 if model == MODELS[0] else 1, 0x69 if action.value > 0 else 0x68, 0, 0x14, 0, 0))


def encode_keys(action: Action, model: str) -> bytes:
    if len(action.keys) == 1:
        key = action.keys[0]
        if key in MOUSE:
            return stored(1, MOUSE[key])
        if key in MEDIA:
            return stored(0x0A, 0, MEDIA[key])
        if key in MODIFIERS:
            return stored(2, 0, USAGES[key])
    regular = [key for key in action.keys if key not in MODIFIERS]
    if len(regular) != 1 or regular[0] not in USAGES:
        raise SoftwareOnly("Onboard keyboard chords need one supported key plus modifiers")
    return stored(2, sum(1 << MODIFIERS[k] for k in action.keys if k in MODIFIERS), USAGES[regular[0]])


def service_only(action: Action) -> SoftwareOnly:
    return SoftwareOnly(f"{action.kind} requires the Linux service or an explicit standalone replacement")


# The kinds a mouse can keep in its own memory. Every other kind needs the service.
ENCODERS = {
    'device': encode_device, 'disabled': lambda action, model: bytes(7), 'hypershift': encode_hypershift,
    'dpi': encode_dpi, 'scroll': encode_scroll, 'keys': encode_keys,
}


def encode_action(action: Action, model: str) -> bytes:
    encoder = ENCODERS.get(action.kind)
    if encoder is None:
        raise service_only(action)
    return encoder(action, model)


@dataclass
class OnboardPlan:
    model: str
    bank: int
    targets: dict[Location, bytes]
    issues: list[str]

    @property
    def writable(self):
        return bool(self.targets) and not self.issues


def compile_profile(profile: Profile, model: str, bank: int,
                    baseline: dict[Location, bytes], *, encoder=None) -> OnboardPlan:
    # Experimental asset planning can resolve macro references without changing
    # the production encoder or admitting upload-less Save to Mouse operations.
    encode = encoder or encode_action
    if model not in MODELS or bank not in ((1,) if model == MODELS[0] else (1, 2, 3, 4, 5)):
        raise ProtocolError("Unknown model or stored bank")
    alternatives = profile.standalone.get(model)
    profile = profile.for_onboard(model)
    identifiers = CONTROL_IDS[model]
    required = {Location(bank, identifier, layer) for identifier in identifiers.values() for layer in (0, 1)}
    if not required <= baseline.keys() or any(len(baseline[k]) != 7 for k in required):
        raise ProtocolError("A complete normal/shifted snapshot of this bank is required")
    normal, issues = {}, []
    for control in MODEL_CONTROLS[model]:
        where = Location(bank, identifiers[control], 0)
        action = profile.resolve(model, control)
        if action.kind == "passthrough":
            normal[where] = baseline[where]
        else:
            try:
                normal[where] = encode(action, model)
                if control in PULSE_CONTROLS and action.kind == 'hypershift':
                    issues.append(f'{control}: held HyperShift needs a button that can be held; '
                                  'scroll-toggle HyperShift requires the Linux service')
            except SoftwareOnly as error:
                issues.append(f"{control} (normal): {error}")
    shifted = {}
    shift_function = encode_action(Action('hypershift', playback='held'), model)
    has_shift = any(normal.get(Location(bank, identifiers[c], 0)) == shift_function
                    for c in MODEL_CONTROLS[model] if c not in PULSE_CONTROLS)
    for control in MODEL_CONTROLS[model]:
        normal_where = Location(bank, identifiers[control], 0)
        shifted_where = Location(bank, identifiers[control], 1)
        if normal_where not in normal:
            continue
        action = profile.resolve(model, control, shifted=True)
        if normal[normal_where] == shift_function:
            choice = alternatives.shifted.get(control) if alternatives else None
            if choice is not None and not (choice.kind == 'hypershift' and choice.playback == 'held'):
                if not (choice.kind == 'passthrough' and profile.resolve(model, control).kind == 'passthrough'):
                    issues.append(f'{control} (HyperShift): this button turns on HyperShift on the Standard layer; '
                                  'change its Standard assignment or remove the HyperShift standalone alternative')
            shifted[shifted_where] = (baseline[shifted_where]
                                     if profile.resolve(model, control).kind == 'passthrough'
                                     else normal[normal_where])
        elif action.kind == "passthrough":
            # "Keep stored" preserves the user's existing Synapse assignment
            # on this layer. Explicit normal actions already inherit through
            # Profile.resolve when their shifted mapping is unassigned.
            shifted[shifted_where] = baseline[shifted_where]
        else:
            try:
                shifted[shifted_where] = encode(action, model)
            except SoftwareOnly as error:
                issues.append(f"{control} (HyperShift): {error}")
    if not has_shift and shifted_controls(profile, model):
        issues.append("Shifted mappings have no HyperShift trigger on this mouse")
    if normal.get(Location(bank, identifiers["left_click"], 0), b"\0")[0] == 0x0C and model == MODELS[0]:
        issues.append("V2 left-click as a firmware HyperShift trigger has not been validated")
    return OnboardPlan(model, bank, {**normal, **shifted}, issues)
