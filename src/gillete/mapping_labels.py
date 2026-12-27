"""Short label text for the photo view, and the per-mouse edits behind it.

Everything here works on the real model through ``mapping_view`` and
``hypershift``; nothing is specific to Qt.
"""

from __future__ import annotations

from dataclasses import dataclass

from .hypershift import availability
from .mapping_view import LAYER_NAMES, MODEL_NAMES, view as mapping_view
from .model import Action, CONTROL_NAMES, Layers, MODEL_CONTROLS, MODELS
from .photo_layout import SHORT_MODEL
from .shortcuts import counted, describe, macro_events

LEFT_TO_MOUSE = 'Mouse setting'
_POLISH = {'LeftClick': 'Left click', 'RightClick': 'Right click', 'MiddleClick': 'Middle click',
           'Pageup': 'Page up', 'Pagedown': 'Page down',
           'VolumeUp': 'Volume up', 'VolumeDown': 'Volume down', 'MicMute': 'Mic mute',
           'PlayPause': 'Play / pause', 'NextTrack': 'Next track', 'PrevTrack': 'Prev track',
           'MediaStop': 'Media stop', 'BrightnessUp': 'Brightness up', 'BrightnessDown': 'Brightness down'}


def action_text(action: Action | None, profiles=None) -> str:
    """The action in a few words; profile targets are shown by name."""
    if action is None:
        return 'Not decoded'
    if action.kind == 'hypershift':
        return 'HyperShift (' + ('hold' if action.playback == 'held' else 'toggle') + ')'
    if action.kind == 'keys':
        return '+'.join(_POLISH.get(part, part) for part in describe(action).split('+'))
    if action.kind == 'passthrough':
        return LEFT_TO_MOUSE
    return describe(action, profiles)


def from_mouse(assignment) -> bool:
    """True when the mouse's own memory decides (a passthrough action)."""
    return assignment.source.startswith('Mouse memory')


def view_text(assignment, profiles=None) -> str:
    if not from_mouse(assignment):
        return action_text(assignment.action, profiles)
    description = assignment.description
    if description.startswith('Stored: '):
        return action_text(assignment.action, profiles)
    return {'Stored HyperShift trigger (hold)': 'HyperShift (hold)',
            'Stored action not decoded': 'Not decoded'}.get(description, LEFT_TO_MOUSE)


@dataclass(frozen=True)
class Label:
    control: str
    name: str
    value: str
    from_mouse: bool
    alt: str            # the other layer's action, only when it differs
    alt_tag: str        # 'HS' or 'Std'
    same_as_standard: bool
    tooltip: str


def label(profile, model, control, shifted=False, stored=None, snapshot=None, profiles=None) -> Label:
    current = mapping_view(profile, model, control, shifted, stored, snapshot, profiles)
    other = mapping_view(profile, model, control, not shifted, stored, snapshot, profiles)
    value, alt = view_text(current, profiles), view_text(other, profiles)
    tooltip = '\n'.join((f'{CONTROL_NAMES[control]} · {LAYER_NAMES[shifted]}: {current.text}',
                         f'{LAYER_NAMES[not shifted]}: {other.text}'))
    return Label(control, CONTROL_NAMES[control], value, from_mouse(current), '' if alt == value else alt,
                 'Std' if shifted else 'HS', shifted and f'inherited from {LAYER_NAMES[False]}' in current.source, tooltip)


def hypershift_line(profile, model, stored=None, *, shared=False) -> str:
    """'Showing what buttons do while … is held', with the V3's lock reminder."""
    state = availability(profile, model, stored)
    if state.triggers:
        held, toggles = (' or '.join(CONTROL_NAMES[t.control] for t in state.triggers if (t.playback == 'held') is hold)
                         for hold in (True, False))
        when = ' or '.join(filter(None, (held and f'while {held} is held', toggles and f'after {toggles} turned HyperShift on')))
        lock = model == MODELS[1] and any(t.control == 'ring_finger' for t in state.triggers)
    elif state.unknown:
        when, lock = 'while the HyperShift button set on the mouse is held', model == MODELS[1]
    elif shared:
        return 'Showing what buttons do while HyperShift is active on the other mouse'
    else:
        return 'No button is set to HyperShift on this mouse, so this layer can’t be reached'
    return f'Showing what buttons do {when}' + (' (unlock it first)' if lock else '')


# ---- edits; each writes one mouse's override layer -------------------------------------------

def set_override(profile, model, control, shifted, action):
    """Assign (or with None remove) this mouse's own override for one layer."""
    if control not in MODEL_CONTROLS[model]:
        raise ValueError(f'The {MODEL_NAMES[model]} has no {CONTROL_NAMES[control]}')
    layers = profile.overrides.setdefault(model, Layers())
    target = layers.shifted if shifted else layers.normal
    if action is None:
        target.pop(control, None)
    else:
        target[control] = action
    if not layers.normal and not layers.shifted:
        profile.overrides.pop(model, None)


def override(profile, model, control, shifted):
    """This mouse's own assignment on one layer, or None when it has none."""
    layers = profile.overrides.get(model, Layers())
    return (layers.shifted if shifted else layers.normal).get(control)


def explicit(profile, model, control, shifted):
    """The layer's own assignment (override, else shared), or None when it inherits."""
    own = override(profile, model, control, shifted)
    return own if own is not None else (profile.common.shifted if shifted else profile.common.normal).get(control)


def copy_control(profile, source, target, control):
    """Make the other mouse do what this one does with a control, on both layers."""
    if control not in MODEL_CONTROLS[target]:
        raise ValueError(f'The {MODEL_NAMES[target]} has no {CONTROL_NAMES[control]}')
    for shifted in (False, True):
        set_override(profile, target, control, shifted, None)
        wanted = explicit(profile, source, control, shifted)
        if wanted is not None:
            set_override(profile, target, control, shifted, wanted)
        elif profile.resolve(target, control, shifted) != profile.resolve(source, control, shifted):
            set_override(profile, target, control, shifted, profile.resolve(source, control, shifted))


# ---- macros ----------------------------------------------------------------------------------

@dataclass(frozen=True)
class MacroUse:
    profile: str
    model: str | None   # None: shared by both mice
    control: str
    shifted: bool
    action: Action
    reaches: tuple = ()  # the mice it applies to (a shared macro can be hidden by an override)

    @property
    def place(self):
        return self.profile, self.model, self.control, self.shifted

    @property
    def where(self):
        if self.model:
            return SHORT_MODEL[self.model]
        if len(self.reaches) == len(MODELS):
            return 'Both mice'
        return SHORT_MODEL[self.reaches[0]] + ' only' if self.reaches else 'No mouse (overridden)'


def macro_summary(action: Action) -> str:
    """'13 steps · once · Alt+H, O, A' from what it does."""
    events = macro_events(action.steps)
    keys = ', '.join(events[:6]) + (', …' if len(events) > 6 else '')
    playback = (counted(action.count, 'time') if action.playback == 'count' else
                'while held' if action.playback == 'held' else action.playback)
    return ' · '.join(part for part in (counted(len(action.steps), 'step'), playback, keys) if part)


def macro_uses(config) -> list[MacroUse]:
    """Every macro assignment in every profile, where it is stored."""
    result = []
    for profile in config.profiles.values():
        places = [(None, profile.common), *((m, profile.overrides[m]) for m in MODELS if m in profile.overrides)]
        for model, layers in places:
            controls = MODEL_CONTROLS[model or MODELS[1]]
            for shifted in (False, True):
                bindings = layers.shifted if shifted else layers.normal
                for control in controls:
                    if control in bindings and bindings[control].kind == 'macro':
                        reaches = (model,) if model else tuple(
                            m for m in MODELS if control in MODEL_CONTROLS[m]
                            and explicit(profile, m, control, shifted) is bindings[control])
                        result.append(MacroUse(profile.id, model, control, shifted, bindings[control], reaches))
    return result


def get_at(profile, use: MacroUse):
    """What is assigned now where a macro was found, or None."""
    layers = profile.common if use.model is None else profile.overrides.get(use.model, Layers())
    return (layers.shifted if use.shifted else layers.normal).get(use.control)


def set_at(profile, use: MacroUse, action):
    """Write back to where the macro is stored (shared or one mouse's override)."""
    if use.model is not None:
        set_override(profile, use.model, use.control, use.shifted, action)
        return
    target = profile.common.shifted if use.shifted else profile.common.normal
    if action is None:
        target.pop(use.control, None)
    else:
        target[use.control] = action
