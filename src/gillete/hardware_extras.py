"""Journaled, readback-verified V3 HyperScroll Pro and V2/V3 sensor calibration controls.

Uses first-party Razer Synapse 4 protocol commands (Class 0x02, 0x0B and 0x15):
- V3 Scroll Wheel & HyperScroll Pro:
  - wheel mode (02:B0/30: tactile, free_spin, precision_tactile; Synapse calls the last one MicroTactile)
  - the wheel modes in use (15:8B/0B), which the button behind the wheel steps through
  - Smart-Reel auto-switch (02:97/17) and Smart-Reel sensitivity (02:A3/23)
  - scroll virtual acceleration (02:96/16) and acceleration level (02:A2/22)
  - haptic scroll active stage (15:80/00), stage list (15:87), browsing mode (15:88/08)
- V2 & V3 Optical Sensor Calibration (smartPixartCalibrationEngine):
  - Smart Tracking state (0B:83/03)
  - Lift-off & asymmetric cut-off setting (0B:8B/0B: symmetric low/medium/high; on the V2 also
    asymmetric landing/lift-off pairs 1-2, 1-3, 2-3)
  - separate lift-off and landing distances (mode 4 of 0B:8B/0B, with the steps in 0B:85/05)

Measured on 2026-12-26: the separate distances need Smart Tracking on both mice, and switching the mouse off and on
turns that off, so the service sets both again (see sensor_to_restore).
- The V3 rejects the asymmetric pairs, and turning Smart Tracking off sets its lift-off distance to high, whatever
  it was. A wheel mode that is not in use is acknowledged and not set, and taking the current one out of use makes
  the wheel go to another by itself.
- The V2 acknowledges turning Smart Tracking off and leaves it on. Only switching the mouse off and on turns it off.
  It keeps the separate distances over that.

Wired V3 (0xE7) writes remain gated pending separate physical retention validation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .journaled_write import DraftWrite
from .protocol import Command, DeviceStatusError, ProtocolError, unanswered

WIRELESS_PRODUCTS = (0xB4, 0xE8)
ALL_PRODUCTS = (0xB4, 0xE7, 0xE8)
V2_PRODUCT = 0xB4
V3_PRODUCTS = (0xE7, 0xE8)

WHEEL_MODES = {0: 'tactile', 1: 'free_spin', 2: 'precision_tactile'}
# Up to release 23 precision_tactile was called smart_reel, which is a setting of its own (02:17). An editor
# or a script from then may still send that name.
WHEEL_MODE_ALIASES = {'smart_reel': 'precision_tactile'}
WHEEL_MODE_BY_NAME = {v: k for k, v in WHEEL_MODES.items()}
ALL_WHEEL_MODES = 0b111  # In 15:8B / 0B, bit n stands for wheel mode n.

# The levels Smart-Reel and scroll acceleration can be set to. The V3 answers a 5 with "Command rejected".
SCROLL_LEVELS = range(5)

SCROLL_STAGES = {
    1: 'standard',
    2: 'distinct',
    3: 'ultra_fine',
    4: 'adaptive',
    5: 'smooth_scroll',
    6: 'custom',
}
SCROLL_STAGE_BY_NAME = {v: k for k, v in SCROLL_STAGES.items()}
SCROLL_STAGE_TYPES = {
    0x81: 'standard',
    0x82: 'distinct',
    0x83: 'ultra_fine',
    0x84: 'adaptive',
    0x85: 'smooth_scroll',
    0x86: 'custom',
}

# Synapse 4 smartPixartCalibrationEngine liftMode / liftHeight encoding (0B:8B / 0B:0B):
# - liftMode 1 (symmetric Smart Tracking): height 0=low (1mm), 1=medium (2mm), 2=high (3mm)
# - liftMode 2 (asymmetric Smart Tracking): height 0=1-2, 1=1-3, 2=2-3 (landing/lift-off); not on the V3
# - liftMode 4 (separate distances): height 0, and lift-off and landing in steps in 0B:85 / 0B:05; only on the V3
SEPARATE_MODE = 4
LIFT_SETTINGS = {
    (1, 0): 'low',
    (1, 1): 'medium',
    (1, 2): 'high',
    (2, 0): 'asymmetric_1_2',
    (2, 1): 'asymmetric_1_3',
    (2, 2): 'asymmetric_2_3',
    (SEPARATE_MODE, 0): 'separate',
}
LIFT_SETTING_BY_NAME = {name: pair for pair, name in LIFT_SETTINGS.items()}

# PixArt optical proximity sensor addressing verified from Synapse 4 middleware.
PROXIMITY_CLASS = 0
PROXIMITY_SENSOR = 4
FORCED_LIFT = bytes((PROXIMITY_CLASS, PROXIMITY_SENSOR, 1, 2))  # What the V3 has after turning Smart Tracking off.

# The steps Synapse offers for the separate distances, and what it starts with. Landing is always the lower one.
LIFT_STEPS, LANDING_STEPS = range(2, 27), range(1, 26)
DEFAULT_LIFT, DEFAULT_LANDING = 13, 12
STEPS_QUERY = Command(0x0B, 0x85, bytes((PROXIMITY_CLASS, PROXIMITY_SENSOR)) + bytes(8))
TRACKING_ON = bytes((PROXIMITY_CLASS, PROXIMITY_SENSOR, 1))
TRACKING_STAYS = ('Smart Tracking is still on: the V2 turns it off only when you switch the mouse off and on. '
                  'After that Gillete leaves it off.')

# (category, setter, getter, query_payload, allowed_write_products)
EXTRAS_SPECS = {
    'wheel_button_modes': (0x15, 0x0B, 0x8B, bytes((1, 0)), (0xE8,)),
    'wheel_mode': (2, 0x30, 0xB0, bytes((1, 0)), (0xE8,)),
    'smart_reel_auto': (2, 0x17, 0x97, bytes((1,)) + bytes(79), (0xE8,)),
    'smart_reel_level': (2, 0x23, 0xA3, bytes((1, 0)), (0xE8,)),
    'scroll_stage': (0x15, 0x00, 0x80, bytes((1, 0)), (0xE8,)),
    'scroll_acceleration': (2, 0x16, 0x96, bytes((1, 0)), (0xE8,)),
    'scroll_accel_level': (2, 0x22, 0xA2, bytes((1, 0)), (0xE8,)),
    'scroll_browsing_mode': (0x15, 0x08, 0x88, bytes(1), (0xE8,)),
    'smart_tracking': (0x0B, 0x03, 0x83, bytes((PROXIMITY_CLASS, PROXIMITY_SENSOR, 0)), WIRELESS_PRODUCTS),
    'lift_off_distance': (0x0B, 0x0B, 0x8B, bytes((PROXIMITY_CLASS, PROXIMITY_SENSOR, 0, 0)), WIRELESS_PRODUCTS),
}

EXTRAS_GETTERS = frozenset({
    (2, 0x96),
    (2, 0x97),
    (2, 0xA2),
    (2, 0xA3),
    (2, 0xB0),
    (0x0B, 0x83),
    (0x0B, 0x85),
    (0x0B, 0x8B),
    (0x15, 0x80),
    (0x15, 0x87),
    (0x15, 0x88),
    (0x15, 0x8B),
})


def _try_query(io, command: Command):
    if command.transaction != 0x1F or (command.category, command.operation) not in EXTRAS_GETTERS:
        raise ProtocolError('Unallowlisted hardware-extras getter')
    try:
        return io._exchange(command), None
    except (OSError, ProtocolError) as error:
        if unanswered(error):
            raise  # That says nothing about whether the mouse has it.
        return None, f'status {error.status}' if isinstance(error, DeviceStatusError) else str(error)


def decode_wheel_mode_name(raw: bytes) -> str:
    if len(raw) != 2 or raw[0] != 1 or raw[1] not in WHEEL_MODES:
        raise ProtocolError('Unrecognized wheel-mode response')
    return WHEEL_MODES[raw[1]]


def decode_wheel_button_modes(raw: bytes) -> str:
    if len(raw) != 2 or raw[0] != 1 or not 0 < raw[1] <= ALL_WHEEL_MODES:
        raise ProtocolError('Unrecognized wheel modes response')
    return ','.join(name for mode, name in WHEEL_MODES.items() if raw[1] >> mode & 1)


def wheel_modes_in_use(io) -> int:
    """The bits of 15:8B. A mouse that does not say uses all of them."""
    category, _setter, getter, payload = EXTRAS_SPECS['wheel_button_modes'][:4]
    raw, _ = _try_query(io, Command(category, getter, payload))
    return raw[1] if raw is not None and len(raw) == 2 and 0 < raw[1] <= ALL_WHEEL_MODES else ALL_WHEEL_MODES


def next_wheel_mode(mode: int, in_use: int) -> int:
    """The mode after this one that is in use: the same one when it is the only one."""
    return next(after for step in (1, 2, 3) if in_use >> (after := (mode + step) % 3) & 1)


def decode_smart_reel_auto(raw: bytes) -> bool:
    if len(raw) < 2 or raw[1] not in (0, 1):
        raise ProtocolError('Unrecognized Smart-Reel auto-switch response')
    return bool(raw[1])


def decode_scroll_level(raw: bytes) -> int:
    if len(raw) != 2 or not 0 <= raw[1] <= 10:
        raise ProtocolError('Unrecognized scroll level response')
    return raw[1]


def decode_scroll_stage(raw: bytes) -> dict:
    if len(raw) != 2 or not 1 <= raw[0] <= 5:
        raise ProtocolError('Unrecognized HyperScroll active stage response')
    if raw[1] == 0:
        raise ProtocolError('No haptic scroll stages configured on this wheel')
    if raw[1] not in SCROLL_STAGES:
        raise ProtocolError('Unrecognized HyperScroll active stage response')
    return {'profile': raw[0], 'stage': raw[1], 'name': SCROLL_STAGES[raw[1]]}


def decode_scroll_stage_info(raw: bytes) -> dict:
    if len(raw) < 4 or not 1 <= raw[0] <= 5:
        raise ProtocolError('Unrecognized HyperScroll stage list response')
    count = raw[2]
    if count == 0:
        raise ProtocolError('No haptic scroll stages configured on this wheel')
    if not 1 <= count <= 6:
        raise ProtocolError('Unrecognized HyperScroll stage list response')
    types = [SCROLL_STAGE_TYPES.get(b, f'unknown(0x{b:02x})') for b in raw[3:3 + count] if b]
    return {'profile': raw[0], 'active_stage': raw[1], 'count': count, 'stages': types}


def decode_scroll_acceleration(raw: bytes) -> bool:
    if len(raw) != 2 or raw[1] not in (0, 1):
        raise ProtocolError('Unrecognized scroll-acceleration response')
    return bool(raw[1])


def decode_scroll_browsing(raw: bytes) -> bool:
    if len(raw) != 1 or raw[0] not in (0, 1):
        raise ProtocolError('Unrecognized scroll browsing-mode response')
    return bool(raw[0])


def decode_smart_tracking(raw: bytes) -> bool:
    if len(raw) != 3 or raw[2] not in (0, 1):
        raise ProtocolError('Unrecognized optical sensor tracking-state response')
    return bool(raw[2])


def with_steps(raw: bytes, steps: bytes, product: int) -> bytes:
    """The lift-off setting as Gillete keeps it: the separate distances behind the mode.

    The setter takes the two steps alone. The V3's reply has the height of the single distance in front of them, and
    has them also while it uses that one. The V2's has the mode and the height there, and zeros for the steps while
    it does not use them.
    """
    start = 4 if product == V2_PRODUCT else 3
    return raw + steps[start:start + 2] if len(steps) == 10 else raw


def usable_steps(raw: bytes) -> bool:
    """Whether somebody can have chosen these separate distances. A mouse that was not told any has 1 and 1."""
    return len(raw) != 6 or raw[5] < raw[4]


def decode_lift_off(raw: bytes) -> dict:
    if len(raw) not in (4, 6):
        raise ProtocolError('Unrecognized optical sensor lift-off response')
    lift_mode, lift_height = raw[2], raw[3]
    distance = LIFT_SETTINGS.get((lift_mode, lift_height), f'custom({lift_mode}:{lift_height})')
    steps = {'lift': raw[4] + 1, 'landing': raw[5] + 1} if len(raw) == 6 and lift_mode == SEPARATE_MODE else {}
    return {'mode': lift_mode, 'height': lift_height, 'asymmetric': lift_mode in (2, SEPARATE_MODE), 'distance': distance, **steps}


def tracking_is_on(io) -> bool:
    category, _setter, getter, payload = EXTRAS_SPECS['smart_tracking'][:4]
    return decode_smart_tracking(io._exchange(Command(category, getter, payload)))


def read_extras(io) -> dict:
    """Read V3 HyperScroll Pro and V2/V3 optical sensor settings without modifying anything."""
    product = getattr(io, 'product', None)
    if product not in ALL_PRODUCTS:
        raise ProtocolError('Unsupported mouse product for scroll/sensor inspection')
    report: dict[str, Any] = {'product': product, 'writable': product in WIRELESS_PRODUCTS, 'raw': {}, 'unsupported': {}}

    def record(name: str, command: Command, decoder):
        raw, err = _try_query(io, command)
        if err is not None:
            report['unsupported'][name] = err
            return None
        report['raw'][name] = raw.hex()
        try:
            value = decoder(raw)
        except ProtocolError as error:
            report['unsupported'][name] = str(error)
            return None
        report[name] = value
        return value

    if product in V3_PRODUCTS:
        record('wheel_mode', Command(2, 0xB0, bytes((1, 0))), decode_wheel_mode_name)
        record('wheel_button_modes', Command(0x15, 0x8B, bytes((1, 0))), decode_wheel_button_modes)
        record('smart_reel_auto', Command(2, 0x97, bytes((1,)) + bytes(79)), decode_smart_reel_auto)
        record('smart_reel_level', Command(2, 0xA3, bytes((1, 0))), decode_scroll_level)
        record('scroll_stage', Command(0x15, 0x80, bytes((1, 0))), decode_scroll_stage)
        record('scroll_stage_info', Command(0x15, 0x87, bytes((1,)) + bytes(8)), decode_scroll_stage_info)
        record('scroll_acceleration', Command(2, 0x96, bytes((1, 0))), decode_scroll_acceleration)
        record('scroll_accel_level', Command(2, 0xA2, bytes((1, 0))), decode_scroll_level)
        record('scroll_browsing_mode', Command(0x15, 0x88, bytes(1)), decode_scroll_browsing)
        if 'scroll_stage' in report['unsupported'] and report.pop('scroll_browsing_mode', None) is not None:
            # A wheel without presets acknowledges the browsing mode and stays without it.
            report['unsupported']['scroll_browsing_mode'] = report['unsupported']['scroll_stage']

    record('smart_tracking', Command(0x0B, 0x83, bytes((PROXIMITY_CLASS, PROXIMITY_SENSOR, 0))), decode_smart_tracking)
    lift = record('lift_off_distance', Command(0x0B, 0x8B, bytes((PROXIMITY_CLASS, PROXIMITY_SENSOR, 0, 0))), decode_lift_off)
    if lift is not None and lift['mode'] == SEPARATE_MODE:
        steps, error = _try_query(io, STEPS_QUERY)
        if error is None:
            raw = with_steps(bytes.fromhex(report['raw']['lift_off_distance']), steps, product)
            report['raw']['lift_off_distance'], report['lift_off_distance'] = raw.hex(), decode_lift_off(raw)
    return report


@dataclass(frozen=True)
class ExtrasDraft:
    wheel_mode: str | None = None
    wheel_button_modes: str | None = None  # Names with commas between them.
    smart_reel_auto: bool | None = None
    smart_reel_level: int | None = None
    scroll_stage: str | None = None
    scroll_acceleration: bool | None = None
    scroll_accel_level: int | None = None
    scroll_browsing_mode: bool | None = None
    smart_tracking: bool | None = None
    lift_off_distance: str | None = None
    lift_off_steps: int | None = None  # These two are parts of the lift-off distance 'separate'.
    landing_steps: int | None = None

    @property
    def steps(self):
        return self.lift_off_steps is not None or self.landing_steps is not None


def sensor_to_restore(draft: ExtrasDraft, view: dict, saved: dict) -> dict:
    """The settings to make again after the mouse was switched off and on, given a change that was just made.

    Smart Tracking that is on because of another program is not among them until somebody chooses it here.
    """
    lift = view.get('lift_off_distance') or {}
    separate = lift.get('distance') == 'separate'
    if draft.smart_tracking is False or not view.get('smart_tracking') or not (draft.smart_tracking or separate or saved):
        return {}
    return {'smart_tracking': True, **({'lift_off_distance': 'separate', 'lift_off_steps': lift['lift'],
                                        'landing_steps': lift['landing']} if separate and 'lift' in lift else {})}


def requested_fields(draft: ExtrasDraft, product: int) -> list[str]:
    names = {name for name in EXTRAS_SPECS if getattr(draft, name) is not None}
    for name in names:
        if product not in EXTRAS_SPECS[name][4]:
            raise ProtocolError(f'{name.replace("_", " ").capitalize()} is supported only on the wireless V3 Pro')
    if 'wheel_button_modes' in names:
        names.add('wheel_mode')  # It changes by itself when it is not in use any more.
    if product in V3_PRODUCTS and str(draft.lift_off_distance).startswith('asymmetric'):
        raise ProtocolError('The V3 has no asymmetric lift-off pairs. Choose separate distances instead')
    if draft.steps:
        names.add('lift_off_distance')
    if names & {'smart_tracking', 'lift_off_distance'}:
        names |= {'smart_tracking', 'lift_off_distance'}  # Each has a say in the other.
    return [name for name in EXTRAS_SPECS if name in names]


def encode_wheel_button_modes(value) -> bytes:
    modes = set(value.split(',')) if isinstance(value, str) else set()
    if not modes or not modes <= WHEEL_MODE_BY_NAME.keys():
        raise ProtocolError('Wheel button modes must be one or more of: tactile, free_spin, precision_tactile, '
                            'with commas between them')
    return bytes((1, sum(1 << WHEEL_MODE_BY_NAME[mode] for mode in modes)))


def encode_field(name: str, value, before: bytes | None = None) -> bytes:
    if name == 'wheel_mode':
        mode = WHEEL_MODE_ALIASES.get(value, value) if isinstance(value, str) else None
        if mode not in WHEEL_MODE_BY_NAME:
            raise ProtocolError('Wheel mode must be one of: tactile, free_spin, precision_tactile')
        return bytes((1, WHEEL_MODE_BY_NAME[mode]))
    if name == 'wheel_button_modes':
        return encode_wheel_button_modes(value)
    if name == 'smart_reel_auto':
        if type(value) is not bool:
            raise ProtocolError('Smart-Reel auto-switch must be true or false')
        prefix = before[0] if before and len(before) >= 2 else 1
        return bytes((prefix, 1 if value else 0))
    if name in ('smart_reel_level', 'scroll_accel_level'):
        if type(value) is not int or value not in SCROLL_LEVELS:
            raise ProtocolError(f'{name.replace("_", " ").capitalize()} must be an integer between '
                                f'{SCROLL_LEVELS[0]} and {SCROLL_LEVELS[-1]}')
        prefix = before[0] if before and len(before) == 2 else 1
        return bytes((prefix, value))
    if name == 'scroll_stage':
        if not isinstance(value, str) or value not in SCROLL_STAGE_BY_NAME:
            raise ProtocolError('Scroll stage must be one of: standard, distinct, ultra_fine, adaptive, smooth_scroll, custom')
        profile = before[0] if before and len(before) == 2 and 1 <= before[0] <= 5 else 1
        return bytes((profile, SCROLL_STAGE_BY_NAME[value]))
    if name == 'scroll_acceleration':
        if type(value) is not bool:
            raise ProtocolError('Scroll acceleration must be true or false')
        prefix = before[0] if before and len(before) == 2 else 1
        return bytes((prefix, 1 if value else 0))
    if name == 'scroll_browsing_mode':
        if type(value) is not bool:
            raise ProtocolError('Scroll browsing mode must be true or false')
        return bytes((1 if value else 0,))
    if name == 'smart_tracking':
        if type(value) is not bool:
            raise ProtocolError('Smart tracking must be true or false')
        c = before[0] if before and len(before) == 3 else PROXIMITY_CLASS
        s = before[1] if before and len(before) == 3 else PROXIMITY_SENSOR
        return bytes((c, s, 1 if value else 0))
    if name == 'lift_off_distance':
        if not isinstance(value, str) or value not in LIFT_SETTING_BY_NAME:
            raise ProtocolError(f'Lift-off distance must be one of: {", ".join(LIFT_SETTING_BY_NAME)}')
        c = before[0] if before and len(before) >= 4 else PROXIMITY_CLASS
        s = before[1] if before and len(before) >= 4 else PROXIMITY_SENSOR
        return bytes((c, s, *LIFT_SETTING_BY_NAME[value]))
    raise ProtocolError(f'Unknown hardware-extras field: {name}')


def encode_lift_off(draft: ExtrasDraft, before: bytes) -> bytes:
    """The whole lift-off setting, with the separate distances behind the mode when the draft uses them."""
    distance = draft.lift_off_distance or ('separate' if draft.steps else None)
    if distance is None:
        return before
    raw = encode_field('lift_off_distance', distance, before)
    if distance != 'separate':
        if draft.steps:
            raise ProtocolError('Lift-off and landing steps belong to separate distances, not to one lift-off distance')
        return raw + before[4:]
    now = decode_lift_off(before) if usable_steps(before) else {}
    lift = now.get('lift', DEFAULT_LIFT) if draft.lift_off_steps is None else draft.lift_off_steps
    landing = now.get('landing', DEFAULT_LANDING) if draft.landing_steps is None else draft.landing_steps
    for what, step, steps in (('Lift-off', lift, LIFT_STEPS), ('Landing', landing, LANDING_STEPS)):
        if type(step) is not int or step not in steps:
            raise ProtocolError(f'{what} steps must be an integer between {steps[0]} and {steps[-1]}')
    if landing >= lift:
        raise ProtocolError(f'The landing distance ({landing}) must be lower than the lift-off distance ({lift})')
    return raw + bytes((lift - 1, landing - 1))


def validate_field_bytes(name: str, raw: bytes, product: int):
    if name not in EXTRAS_SPECS or product not in EXTRAS_SPECS[name][4]:
        raise ProtocolError(f'Setting {name} is not supported on this mouse')
    decoders = {
        'wheel_button_modes': decode_wheel_button_modes,
        'wheel_mode': decode_wheel_mode_name,
        'smart_reel_auto': decode_smart_reel_auto,
        'smart_reel_level': decode_scroll_level,
        'scroll_stage': decode_scroll_stage,
        'scroll_acceleration': decode_scroll_acceleration,
        'scroll_accel_level': decode_scroll_level,
        'scroll_browsing_mode': decode_scroll_browsing,
        'smart_tracking': decode_smart_tracking,
        'lift_off_distance': decode_lift_off,
    }
    decoders[name](raw)


class ExtrasTransaction(DraftWrite):
    kind, label, subject, specs = 'device-extras', 'Scroll/sensor', 'scroll and sensor', EXTRAS_SPECS

    def get(self, name):
        raw = super().get(name)
        if name == 'lift_off_distance':
            steps, _ = _try_query(self.io, STEPS_QUERY)
            return raw if steps is None else with_steps(raw, steps, self.io.product)
        return raw[:2] if name == 'smart_reel_auto' else raw

    def send(self, name, value):
        separate = name == 'lift_off_distance' and value[2] == SEPARATE_MODE
        if separate:  # As Synapse does. The steps are rejected without it, and the mouse may have been switched off since.
            super().send('smart_tracking', TRACKING_ON)
        super().send(name, value[:4] if name == 'lift_off_distance' else value)
        if separate and value[4:]:
            self.io._exchange(Command(0x0B, 0x05, value[:2] + value[4:]))  # Rejected in any other mode.

    def wire(self, name, value):
        # This one setter takes a full-length payload; the value is its first two bytes.
        return value.ljust(80, b'\0') if name == 'smart_reel_auto' else value

    def matches(self, actual, expected):
        def same(name, now, raw):
            if name == 'smart_tracking' and self.io.product == V2_PRODUCT and not raw[2]:
                return True  # The V2 cannot do that now: no change, no undo and no restore waits for it.
            # The steps count only in their mode, and a journal of an older release has the mode without them.
            used = min(len(raw), 6 if raw[2] == SEPARATE_MODE else 4) if name == 'lift_off_distance' else None
            return now[:used] == raw[:used]
        return set(actual) == set(expected) and all(same(name, actual[name], raw) for name, raw in expected.items())

    def validate(self, values):
        for name, raw in values.items():
            validate_field_bytes(name, raw, self.io.product)

    def requested(self, draft):
        return requested_fields(draft, self.io.product)

    def encode(self, draft, before):
        after = {name: raw if (value := getattr(draft, name)) is None else encode_field(name, value, raw)
                 for name, raw in before.items()}
        if 'wheel_mode' in before:
            in_use = after['wheel_button_modes'][1] if 'wheel_button_modes' in after else wheel_modes_in_use(self.io)
            mode = after['wheel_mode'][1]
            if not in_use >> mode & 1:
                if draft.wheel_mode is not None:
                    raise ProtocolError(f'The wheel button skips {WHEEL_MODES[mode].replace("_", " ")}, and the V3 does not '
                                        'switch to a mode that it skips. Add it to the modes of the wheel button first')
                after['wheel_mode'] = bytes((1, next_wheel_mode(mode, in_use)))
        if 'scroll_browsing_mode' in before:
            decode_scroll_stage(super().get('scroll_stage'))  # Refused here on a wheel without presets.
        if 'lift_off_distance' in before:
            after['lift_off_distance'] = lift = encode_lift_off(draft, before['lift_off_distance'])
            if lift[2] == SEPARATE_MODE:
                if draft.smart_tracking is False:
                    raise ProtocolError('Separate lift-off and landing distances need Smart Tracking. '
                                        'Choose low, medium or high to turn it off')
                after['smart_tracking'] = encode_field('smart_tracking', True, before['smart_tracking'])
        return after

    def together(self, names):
        if 'smart_tracking' in names and self.io.product in V3_PRODUCTS:
            names = names | {'lift_off_distance'}
        return names | {'wheel_mode'} if 'wheel_button_modes' in names else names

    def forced_lift(self, current):
        """Whether the lift-off distance can be the one the V3 goes to when Smart Tracking is turned off.

        The change or its restore did that. When it was cut off next, nobody chose this distance.
        """
        return ('smart_tracking' in current and current.get('lift_off_distance', b'')[:4] == FORCED_LIFT
                and self.io.product in V3_PRODUCTS)

    def changed_since(self, before, after, current):
        newer = super().changed_since(before, after, current)
        if 'lift_off_distance' in newer:
            now, then = current['lift_off_distance'], before['lift_off_distance']
            separate = now[2] == SEPARATE_MODE
            if (self.forced_lift(current) or separate and not usable_steps(now)
                    or separate and then[2] != SEPARATE_MODE and now[4:] == then[4:]):
                newer.discard('lift_off_distance')  # The change was cut off between the mode and its new steps.
            elif separate and 'smart_tracking' in before:
                newer.add('smart_tracking')  # Separate distances cannot be kept without it.
        if 'wheel_button_modes' in newer:
            newer.add('wheel_mode')  # The original may be one that is not in use now.
        elif 'wheel_button_modes' in before:
            newer.discard('wheel_mode')  # The wheel may have gone there by itself.
        return newer

    def overwritten(self, names, current, before):
        """The lift-off distance, if turning Smart Tracking off again may have replaced it."""
        return names & {'lift_off_distance'} if self.forced_lift(current) else set()
