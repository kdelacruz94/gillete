"""Journaled, readback-verified V3 HyperScroll Pro and V2/V3 sensor calibration controls.

Uses first-party Razer Synapse 4 protocol commands (Class 0x02, 0x0B and 0x15):
- V3 Scroll Wheel & HyperScroll Pro:
  - wheel mode (02:B0/30: tactile, free_spin, precision_tactile; Synapse calls the last one MicroTactile)
  - Smart-Reel auto-switch (02:97/17) and Smart-Reel speed threshold (02:A3/23)
  - scroll virtual acceleration (02:96/16) and acceleration level (02:A2/22)
  - haptic scroll active stage (15:80/00), stage list (15:87), browsing mode (15:88/08)
- V2 & V3 Optical Sensor Calibration (smartPixartCalibrationEngine):
  - Smart Tracking state (0B:83/03)
  - Lift-off & asymmetric cut-off setting (0B:8B/0B: symmetric low/medium/high and
    asymmetric landing/lift-off pairs 1-2, 1-3, 2-3)

Wired V3 (0xE7) writes remain gated pending separate physical retention validation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .journaled_write import DraftWrite
from .protocol import Command, DeviceStatusError, ProtocolError, unanswered

WIRELESS_PRODUCTS = (0xB4, 0xE8)
ALL_PRODUCTS = (0xB4, 0xE7, 0xE8)
V3_PRODUCTS = (0xE7, 0xE8)

WHEEL_MODES = {0: 'tactile', 1: 'free_spin', 2: 'precision_tactile'}
# Up to release 23 precision_tactile was called smart_reel, which is a setting of its own (02:17). An editor
# or a script from then may still send that name.
WHEEL_MODE_ALIASES = {'smart_reel': 'precision_tactile'}
WHEEL_MODE_BY_NAME = {v: k for k, v in WHEEL_MODES.items()}

# The levels the mouse can be set to. The V3 answers a Smart-Reel level of 5 with "Command rejected".
SCROLL_LEVELS = {'smart_reel_level': range(5), 'scroll_accel_level': range(1, 6)}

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
# - liftMode 2 (asymmetric Smart Tracking): height 0=1-2, 1=1-3, 2=2-3 (landing/lift-off)
LIFT_SETTINGS = {
    (1, 0): 'low',
    (1, 1): 'medium',
    (1, 2): 'high',
    (2, 0): 'asymmetric_1_2',
    (2, 1): 'asymmetric_1_3',
    (2, 2): 'asymmetric_2_3',
}
LIFT_SETTING_BY_NAME = {name: pair for pair, name in LIFT_SETTINGS.items()}

# PixArt optical proximity sensor addressing verified from Synapse 4 middleware.
PROXIMITY_CLASS = 0
PROXIMITY_SENSOR = 4

# (category, setter, getter, query_payload, allowed_write_products)
EXTRAS_SPECS = {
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
    (0x0B, 0x8B),
    (0x15, 0x80),
    (0x15, 0x87),
    (0x15, 0x88),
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


def decode_lift_off(raw: bytes) -> dict:
    if len(raw) != 4:
        raise ProtocolError('Unrecognized optical sensor lift-off response')
    lift_mode, lift_height = raw[2], raw[3]
    distance = LIFT_SETTINGS.get((lift_mode, lift_height), f'custom({lift_mode}:{lift_height})')
    return {'mode': lift_mode, 'height': lift_height, 'asymmetric': lift_mode == 2, 'distance': distance}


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
        record('smart_reel_auto', Command(2, 0x97, bytes((1,)) + bytes(79)), decode_smart_reel_auto)
        record('smart_reel_level', Command(2, 0xA3, bytes((1, 0))), decode_scroll_level)
        record('scroll_stage', Command(0x15, 0x80, bytes((1, 0))), decode_scroll_stage)
        record('scroll_stage_info', Command(0x15, 0x87, bytes((1,)) + bytes(8)), decode_scroll_stage_info)
        record('scroll_acceleration', Command(2, 0x96, bytes((1, 0))), decode_scroll_acceleration)
        record('scroll_accel_level', Command(2, 0xA2, bytes((1, 0))), decode_scroll_level)
        record('scroll_browsing_mode', Command(0x15, 0x88, bytes(1)), decode_scroll_browsing)

    record('smart_tracking', Command(0x0B, 0x83, bytes((PROXIMITY_CLASS, PROXIMITY_SENSOR, 0))), decode_smart_tracking)
    record('lift_off_distance', Command(0x0B, 0x8B, bytes((PROXIMITY_CLASS, PROXIMITY_SENSOR, 0, 0))), decode_lift_off)
    return report


@dataclass(frozen=True)
class ExtrasDraft:
    wheel_mode: str | None = None
    smart_reel_auto: bool | None = None
    smart_reel_level: int | None = None
    scroll_stage: str | None = None
    scroll_acceleration: bool | None = None
    scroll_accel_level: int | None = None
    scroll_browsing_mode: bool | None = None
    smart_tracking: bool | None = None
    lift_off_distance: str | None = None


def requested_fields(draft: ExtrasDraft, product: int) -> list[str]:
    names = [name for name in EXTRAS_SPECS if getattr(draft, name) is not None]
    for name in names:
        if product not in EXTRAS_SPECS[name][4]:
            raise ProtocolError(f'{name.replace("_", " ").capitalize()} is supported only on the wireless V3 Pro')
    return names


def encode_field(name: str, value, before: bytes | None = None) -> bytes:
    if name == 'wheel_mode':
        mode = WHEEL_MODE_ALIASES.get(value, value) if isinstance(value, str) else None
        if mode not in WHEEL_MODE_BY_NAME:
            raise ProtocolError('Wheel mode must be one of: tactile, free_spin, precision_tactile')
        return bytes((1, WHEEL_MODE_BY_NAME[mode]))
    if name == 'smart_reel_auto':
        if type(value) is not bool:
            raise ProtocolError('Smart-Reel auto-switch must be true or false')
        prefix = before[0] if before and len(before) >= 2 else 1
        return bytes((prefix, 1 if value else 0))
    if name in SCROLL_LEVELS:
        levels = SCROLL_LEVELS[name]
        if type(value) is not int or value not in levels:
            raise ProtocolError(f'{name.replace("_", " ").capitalize()} must be an integer between {levels[0]} and {levels[-1]}')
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
            raise ProtocolError('Lift-off distance must be one of: low, medium, high, asymmetric_1_2, asymmetric_1_3, asymmetric_2_3')
        c = before[0] if before and len(before) == 4 else PROXIMITY_CLASS
        s = before[1] if before and len(before) == 4 else PROXIMITY_SENSOR
        lift_mode, lift_height = LIFT_SETTING_BY_NAME[value]
        return bytes((c, s, lift_mode, lift_height))
    raise ProtocolError(f'Unknown hardware-extras field: {name}')


def validate_field_bytes(name: str, raw: bytes, product: int):
    if name not in EXTRAS_SPECS or product not in EXTRAS_SPECS[name][4]:
        raise ProtocolError(f'Setting {name} is not supported on this mouse')
    decoders = {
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
        return raw[:2] if name == 'smart_reel_auto' else raw

    def wire(self, name, value):
        # This one setter takes a full-length payload; the value is its first two bytes.
        return value.ljust(80, b'\0') if name == 'smart_reel_auto' else value

    def validate(self, values):
        for name, raw in values.items():
            validate_field_bytes(name, raw, self.io.product)

    def requested(self, draft):
        return requested_fields(draft, self.io.product)

    def encode(self, draft, before):
        return {name: encode_field(name, getattr(draft, name), raw) for name, raw in before.items()}
