"""Versioned, validated configuration shared by the GUI and service."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from evdev import ecodes


class ConfigurationError(ValueError):
    pass


# The profiles.json schema version this build writes. Files with a lower
# version stay readable; bump it whenever a stored field is added, renamed or
# removed (tests/test_profiles.py snapshots the allowed field names).
SCHEMA_VERSION = 1
MODELS = ("naga_v2_hyperspeed", "naga_v3_pro")
COMMON_CONTROLS = (
    "left_click", "right_click", "wheel_click", "wheel_up", "wheel_down",
    "wheel_tilt_left", "wheel_tilt_right", "dpi_up", "dpi_down",
    *(f"side_{i}" for i in range(1, 13)),
)
MODEL_CONTROLS = {
    MODELS[0]: COMMON_CONTROLS,
    MODELS[1]: (*COMMON_CONTROLS, "ring_finger", "top_front", "top_rear", "profile_button"),
}
# This is a logical inventory, not a claim that every wire ID is verified.
CONTROLS = frozenset(c for controls in MODEL_CONTROLS.values() for c in controls)
# What a button is called wherever people read it. The profile files and the wire tables keep the keys.
CONTROL_NAMES = {
    'left_click': 'Left click', 'right_click': 'Right click', 'wheel_click': 'Wheel click',
    'wheel_up': 'Wheel up', 'wheel_down': 'Wheel down', 'wheel_tilt_left': 'Tilt left',
    'wheel_tilt_right': 'Tilt right', 'dpi_up': 'DPI up', 'dpi_down': 'DPI down',
    'ring_finger': 'Ring finger', 'top_front': 'Scroll mode', 'top_rear': 'AI Prompt',
    'profile_button': 'Profile button', **{f'side_{i}': f'Side {i}' for i in range(1, 13)},
}
ACTION_KINDS = frozenset({"passthrough", "disabled", "keys", "macro", "turbo",
                          "hypershift", "profile", "launch", "scroll", "dpi", "device"})
STANDALONE_KINDS = frozenset({'passthrough', 'disabled', 'keys', 'hypershift', 'scroll', 'dpi', 'device'})
DPI_TARGETS = frozenset({"up", "down", "cycle_up", "cycle_down", "clutch", "on_the_fly"})
DEVICE_TARGETS = frozenset({"wheel_mode_cycle", "onboard_profile_cycle", "scroll_stage_up", "scroll_stage_down"})
PROFILE_TARGETS = frozenset({":next", ":prev", ":automatic"})
CLUTCH_DEFAULT = 50
# Fields that only some kinds use. Parsing resets them to their defaults for
# every other kind, before any recursive parsing, so stray values in older or
# imported files are dropped instead of persisted or walked.
ACTION_FIELD_KINDS = {
    "keys": frozenset({"keys", "turbo"}),
    "playback": frozenset({"macro", "turbo", "hypershift", "scroll"}),
    "count": frozenset({"macro", "turbo"}),
    "interval_ms": frozenset({"macro", "turbo", "scroll"}),
    "press_ms": frozenset({"turbo"}),
    "target": frozenset({"profile", "dpi", "device"}),
    "argv": frozenset({"launch"}),
    "desktop_id": frozenset({"launch"}),
    "axis": frozenset({"scroll"}),
    "value": frozenset({"scroll", "dpi"}),
    "steps": frozenset({"macro"}),
}
STEP_FIELD_KINDS = {
    "key": frozenset({"down", "up"}),
    "milliseconds": frozenset({"wait"}),
    "axis": frozenset({"relative"}),
    "value": frozenset({"relative"}),
}


def drop_unused(fields: dict, users: dict[str, frozenset[str]]) -> dict:
    """Remove fields the object's kind does not use, so they take their defaults."""
    kind = fields.get("kind")
    if not isinstance(kind, str):
        return fields
    return {name: value for name, value in fields.items() if name not in users or kind in users[name]}


def integer(value: Any, name: str, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ConfigurationError(f"{name} must be an integer in {minimum}..{maximum}")
    return value


def key_code(name: str) -> int:
    if not isinstance(name, str) or not name.startswith(("KEY_", "BTN_")):
        raise ConfigurationError(f"Invalid Linux key name: {name!r}")
    value = ecodes.ecodes.get(name)
    if not isinstance(value, int) or name in {"KEY_RESERVED", "KEY_MAX", "KEY_CNT", "BTN_MISC"}:
        raise ConfigurationError(f"Unknown/invalid Linux key: {name}")
    return value


def distinct_keys(keys: tuple[str, ...]) -> bool:
    """Playback sends numeric events. Linux can give one event several names."""
    return len({key_code(key) for key in keys}) == len(keys)


def object_fields(data: Any, allowed: set[str] | frozenset[str], context: str) -> dict:
    if not isinstance(data, dict) or set(data) - allowed:
        raise ConfigurationError(f"Invalid {context} fields")
    return data


RELATIVE_AXES = frozenset({"REL_X", "REL_Y", "REL_WHEEL", "REL_HWHEEL"})


@dataclass(frozen=True)
class Step:
    FIELDS = frozenset({"kind", "key", "milliseconds", "axis", "value"})
    kind: str
    key: str = ""
    milliseconds: int = 0
    axis: str = ""
    value: int = 0

    def __post_init__(self):
        if self.kind not in {"down", "up", "wait", "relative"}:
            raise ConfigurationError("Unknown macro step kind")
        if self.kind in {"down", "up"}:
            key_code(self.key)
        elif self.kind == "wait":
            integer(self.milliseconds, "Delay", 0, 3_600_000)
        else:
            if self.axis not in RELATIVE_AXES:
                raise ConfigurationError("Unsupported relative axis")
            integer(self.value, "Relative value", -32767, 32767)

    @classmethod
    def parse(cls, data: Any) -> Step:
        fields = drop_unused(object_fields(data, cls.FIELDS, "step"), STEP_FIELD_KINDS)
        try:
            return cls(**fields)
        except TypeError as e:
            raise ConfigurationError("Malformed macro step") from e


@dataclass(frozen=True)
class Action:
    kind: str = "passthrough"
    keys: tuple[str, ...] = ()
    steps: tuple[Step, ...] = ()
    playback: str = "once"
    count: int = 1
    interval_ms: int = 100
    press_ms: int = 30
    target: str = ""
    argv: tuple[str, ...] = ()
    axis: str = "REL_WHEEL"
    value: int = 1
    desktop_id: str = ""

    def __deepcopy__(self, _memo):
        return self  # Nothing in it can change, and every copy of the profiles would make thousands.

    def __post_init__(self):
        if self.kind not in ACTION_KINDS:
            raise ConfigurationError(f"Unknown action: {self.kind}")
        if not isinstance(self.desktop_id, str) or self.desktop_id and self.kind != 'launch':
            raise ConfigurationError('Desktop application IDs belong only to launch actions')
        if self.playback not in {"once", "count", "held", "toggle"}:
            raise ConfigurationError("Unknown playback mode")
        integer(self.count, "Repeat count", 1, 1_000_000)
        integer(self.interval_ms, "Interval", 0 if self.kind == 'macro' else 1, 3_600_000)
        integer(self.press_ms, "Press duration", 1, 60_000)
        if len(self.keys) > 32 or not distinct_keys(self.keys):
            raise ConfigurationError("Keys must be distinct (maximum 32)")
        check = KIND_CHECKS.get(self.kind)
        if check is not None:
            check(self)

    @classmethod
    def parse(cls, data: Any) -> Action:
        fields = dict(object_fields(data, set(cls.__dataclass_fields__), "action"))
        kind = fields.get("kind", "passthrough")
        if isinstance(kind, str) and kind in ACTION_KINDS:
            fields = drop_unused({"kind": kind, **fields}, ACTION_FIELD_KINDS)
            if kind == "dpi" and fields.get("target") != "clutch":
                fields.pop("value", None)
        for name in ("keys", "steps", "argv"):
            values = fields.get(name, [])
            if not isinstance(values, list):
                raise ConfigurationError(f"{name} must be an array")
            fields[name] = tuple(Step.parse(x) for x in values) if name == "steps" else tuple(values)
        try:
            return cls(**fields)
        except TypeError as e:
            raise ConfigurationError("Malformed action") from e

    def json(self) -> dict:
        data = asdict(self)
        data["keys"] = list(self.keys)
        data["argv"] = list(self.argv)
        data["steps"] = [asdict(s) for s in self.steps]
        return data


def check_keys(action: Action):
    if not action.keys:
        raise ConfigurationError("A key/chord is required")


def check_turbo(action: Action):
    check_keys(action)
    if action.press_ms >= action.interval_ms:
        raise ConfigurationError("Turbo interval must exceed its press duration")
    if action.playback not in {"held", "toggle"}:
        raise ConfigurationError("Turbo playback must be held or toggle")


def check_hypershift(action: Action):
    if action.playback not in {"held", "toggle"}:
        raise ConfigurationError("HyperShift must be held or toggle")


def check_macro(action: Action):
    if not 1 <= len(action.steps) <= 10000:
        raise ConfigurationError("Macros require 1..10000 steps")
    held: set[int] = set()
    for step in action.steps:
        if step.kind == "down":
            code = key_code(step.key)
            if code in held:
                raise ConfigurationError(f"Duplicate key-down: {step.key}")
            held.add(code)
        elif step.kind == "up":
            code = key_code(step.key)
            if code not in held:
                raise ConfigurationError(f"Unmatched key-up: {step.key}")
            held.remove(code)
    if held:
        raise ConfigurationError("A macro must release all of its keys")


def check_profile(action: Action):
    if not isinstance(action.target, str) or not action.target:
        raise ConfigurationError("Choose a destination profile")


def check_dpi(action: Action):
    if action.target not in DPI_TARGETS:
        raise ConfigurationError("Choose a valid DPI action")
    if action.target == "clutch":
        integer(action.value, "Sensitivity clutch (%)", 5, 200)


def check_device(action: Action):
    if action.target not in DEVICE_TARGETS:
        raise ConfigurationError("Unknown native device action")


def check_scroll(action: Action):
    if action.axis not in {"REL_WHEEL", "REL_HWHEEL"}:
        raise ConfigurationError("Choose vertical or horizontal scrolling")
    integer(action.value, "Scroll amount", -120, 120)
    if not action.value:
        raise ConfigurationError("Scroll amount must be nonzero")
    if action.playback not in {"once", "held", "toggle"}:
        raise ConfigurationError("Scroll playback must be once, held or toggle")


def check_launch(action: Action):
    if action.desktop_id:
        if (action.argv or not action.desktop_id.endswith('.desktop') or len(action.desktop_id) > 1024
                or any(c in action.desktop_id for c in '/\\\0\r\n')):
            raise ConfigurationError("Choose an installed application or an executable, not both")
    elif not action.argv or len(action.argv) > 128 or any(
        not isinstance(a, str) or "\0" in a or len(a) > 16384 for a in action.argv
    ) or not action.argv[0]:
        raise ConfigurationError("Launch needs an executable and valid arguments")


# What each kind needs beyond the checks every action gets. passthrough and disabled need nothing.
KIND_CHECKS: dict[str, Callable[[Action], None]] = {
    "keys": check_keys, "turbo": check_turbo, "hypershift": check_hypershift, "macro": check_macro,
    "profile": check_profile, "dpi": check_dpi, "device": check_device, "scroll": check_scroll,
    "launch": check_launch,
}


def bindings(data: Any) -> dict[str, Action]:
    if not isinstance(data, dict) or set(data) - CONTROLS:
        raise ConfigurationError("Unknown physical control")
    return {control: Action.parse(action) for control, action in data.items()}


@dataclass
class Layers:
    FIELDS = frozenset({"normal", "shifted"})
    normal: dict[str, Action] = field(default_factory=dict)
    shifted: dict[str, Action] = field(default_factory=dict)

    @classmethod
    def parse(cls, data: Any) -> Layers:
        fields = object_fields(data, cls.FIELDS, "layers")
        return cls(bindings(fields.get("normal", {})), bindings(fields.get("shifted", {})))

    def json(self) -> dict:
        return {name: {k: v.json() for k, v in getattr(self, name).items()}
                for name in ("normal", "shifted")}


MAX_PROFILE_NAME = 256
PASSTHROUGH, UNASSIGNED = Action(), Layers()  # Shared: a profile is resolved for every button on every check.


@dataclass
class Profile:
    FIELDS = frozenset({"id", "name", "common", "overrides", "standalone"})
    id: str
    name: str
    common: Layers = field(default_factory=Layers)
    overrides: dict[str, Layers] = field(default_factory=dict)
    standalone: dict[str, Layers] = field(default_factory=dict)

    def __post_init__(self):
        if not isinstance(self.id, str) or not self.id or len(self.id) > 128:
            raise ConfigurationError("Invalid profile ID")
        if self.id.startswith(":"):
            raise ConfigurationError("A profile ID cannot start with a colon: that marks :automatic, :next and :prev")
        if not isinstance(self.name, str) or not self.name.strip() or len(self.name) > MAX_PROFILE_NAME:
            raise ConfigurationError("Invalid profile name")
        for choices in (self.overrides, self.standalone):
            if set(choices) - set(MODELS):
                raise ConfigurationError("Unknown model override")
            for model, layers in choices.items():
                if (set(layers.normal) | set(layers.shifted)) - set(MODEL_CONTROLS[model]):
                    raise ConfigurationError(f"Control absent on {model}")
        for layers in self.standalone.values():
            for action in (*layers.normal.values(), *layers.shifted.values()):
                if (action.kind not in STANDALONE_KINDS
                        or action.kind == 'hypershift' and action.playback != 'held'
                        or action.kind == 'scroll' and action.playback != 'once'
                        or action.kind == 'dpi' and action.target not in {'up', 'down'}
                        or action.kind == 'device' and action.target not in {'wheel_mode_cycle', 'onboard_profile_cycle'}):
                    raise ConfigurationError('This standalone alternative requires the Linux service')

    def resolve(self, model: str, control: str, shifted: bool = False) -> Action:
        if model not in MODELS or control not in MODEL_CONTROLS[model]:
            raise ConfigurationError(f"Control {control} absent on {model}")
        override = self.overrides.get(model, UNASSIGNED)
        normal = override.normal.get(control) or self.common.normal.get(control, PASSTHROUGH)
        if shifted and normal.kind != "hypershift":
            return override.shifted.get(control, self.common.shifted.get(control, normal))
        return normal

    @classmethod
    def parse(cls, data: Any) -> Profile:
        fields = object_fields(data, cls.FIELDS, "profile")
        overrides = fields.get("overrides", {})
        standalone = fields.get('standalone', {})
        if not isinstance(overrides, dict) or not isinstance(standalone, dict):
            raise ConfigurationError("Overrides must be an object")
        return cls(fields.get("id", ""), fields.get("name", ""),
                   Layers.parse(fields.get("common", {})),
                   {model: Layers.parse(value) for model, value in overrides.items()},
                   {model: Layers.parse(value) for model, value in standalone.items()})

    def for_onboard(self, model: str) -> Profile:
        """Overlay alternatives for mouse memory; resolve() keeps Linux actions."""
        if model not in MODELS:
            raise ConfigurationError('Unknown mouse model')
        overrides = {m: Layers(dict(layer.normal), dict(layer.shifted)) for m, layer in self.overrides.items()}
        target = overrides.setdefault(model, Layers())
        alternative = self.standalone.get(model, Layers())
        target.normal.update(alternative.normal)
        target.shifted.update(alternative.shifted)
        return Profile(self.id, self.name, Layers(dict(self.common.normal), dict(self.common.shifted)), overrides)

    def json(self) -> dict:
        return {"id": self.id, "name": self.name, "common": self.common.json(),
                "overrides": {k: v.json() for k, v in self.overrides.items()},
                "standalone": {k: v.json() for k, v in self.standalone.items()}}


def sequence(*chords: tuple[str, ...], press_ms: int = 40, gap_ms: int = 100) -> Action:
    """Each chord is pressed, released in reverse order, then separated by a gap."""
    steps: list[Step] = []
    for i, chord in enumerate(chords):
        if i:
            steps.append(Step("wait", milliseconds=gap_ms))
        steps.extend(Step("down", key=k) for k in chord)
        steps.append(Step("wait", milliseconds=press_ms))
        steps.extend(Step("up", key=k) for k in reversed(chord))
    return Action("macro", steps=tuple(steps))


DOUBLE_CLICK_STEPS = (
    Step("down", key="BTN_LEFT"),
    Step("wait", milliseconds=25),
    Step("up", key="BTN_LEFT"),
    Step("wait", milliseconds=40),
    Step("down", key="BTN_LEFT"),
    Step("wait", milliseconds=25),
    Step("up", key="BTN_LEFT"),
)


def double_click() -> Action:
    """Canonical software double-click action, stored as a standard once-only macro."""
    return Action("macro", steps=DOUBLE_CLICK_STEPS, playback="once")


def is_double_click(action: Action) -> bool:
    return action.kind == "macro" and action.playback == "once" and action.steps == DOUBLE_CLICK_STEPS


def validate_url(url: str) -> str:
    text = url.strip() if isinstance(url, str) else ""
    if (not text or len(text) > 4096
            or any(c.isspace() or ord(c) < 32 or 0x7F <= ord(c) <= 0x9F for c in text)
            or not text.startswith(("http://", "https://"))):
        raise ConfigurationError("Enter a valid http:// or https:// URL")
    rest = text.split("://", 1)[1]
    if not rest or rest.startswith("/"):
        raise ConfigurationError("Enter a valid http:// or https:// URL")
    return text


def open_url(url: str) -> Action:
    """Launch an http/https URL through xdg-open without invoking a shell."""
    return Action("launch", argv=("/usr/bin/xdg-open", validate_url(url)))


def url_target(action: Action) -> str:
    if (action.kind == "launch" and not action.desktop_id and len(action.argv) == 2
            and action.argv[0] in ("xdg-open", "/usr/bin/xdg-open")
            and action.argv[1].startswith(("http://", "https://"))):
        return action.argv[1]
    return ""
