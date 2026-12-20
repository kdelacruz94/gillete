"""Bounded read-only hardware power and lighting inspector for V2 and V3.

Uses verified Class 0x00, 0x07 and 0x0F getters (operation >= 0x80 only).
Keeps candidate power/lighting getters isolated from the ordinary transport
allowlist and never submits any setter command.
"""

from typing import Any

from .battery import BATTERY_QUERY, percentage
from .protocol import Command, DeviceStatusError, DeviceUnavailable, ProtocolError
from .settings import decode_polling

CHARGING_STATES = {
    0: 'not_charging',
    1: 'charging',
    2: 'charging_failed',
    3: 'foreign_object',
    4: 'fast_charging',
    5: 'full',
    6: 'charge_limit',
}
DISCHARGE_CURVES = {0: 'alkaline', 1: 'nimh', 2: 'lithium'}
SMART_DIM_MODES = {0: 'half', 1: 'quarter', 2: 'off'}
REGION_NAMES = {0: 'all', 1: 'scroll_wheel', 4: 'logo', 5: 'backlight', 10: 'side_panel', 15: 'dock'}
CHROMA_EFFECTS = {0: 'off', 1: 'static', 2: 'breathing', 3: 'spectrum', 5: 'reactive'}

POWER_GETTERS = frozenset({
    (0, 0x85),
    (7, 0x80),
    (7, 0x81),
    (7, 0x82),
    (7, 0x83),
    (7, 0x84),
    (7, 0x8B),
    (7, 0x93),
    (7, 0x94),
    (7, 0x95),
    (15, 0x80),
    (15, 0x82),
    (15, 0x84),
})


def validate_getter(command: Command):
    """Allow only bounded, read-only power/lighting getters."""
    if (command.transaction != 0x1F or command.operation < 0x80
            or (command.category, command.operation) not in POWER_GETTERS):
        raise ProtocolError('Power inspector permits only allowlisted read-only power and lighting getters')


def _query(io, command: Command) -> bytes:
    validate_getter(command)
    # Run through _exchange only for allowlisted getters; ordinary execute()
    # keeps its narrower READ_COMMANDS allowlist untouched.
    if (command.category, command.operation) in {(0, 0x85), (7, 0x80)}:
        return io.execute(command)
    return io._exchange(command)


def _try_query(io, command: Command):
    try:
        return _query(io, command), None
    except DeviceUnavailable:
        raise
    except DeviceStatusError as error:
        if error.status in (1, 4):
            raise
        return None, f'status {error.status}'
    except (OSError, ProtocolError) as error:
        return None, str(error)


def decode_idle_sleep(raw: bytes) -> int:
    if len(raw) != 2:
        raise ProtocolError('Unexpected idle-sleep response size')
    return int.from_bytes(raw, 'big')


def decode_low_power_percent(raw: bytes) -> int:
    if len(raw) != 1:
        raise ProtocolError('Unexpected low-power threshold response size')
    return int(raw[0] * 100 // 255)


def decode_charging(raw: bytes) -> str:
    if len(raw) != 2:
        raise ProtocolError('Unexpected charging-status response size')
    return CHARGING_STATES.get(raw[1], f'unknown({raw[1]})')


def decode_time_to_dim(raw: bytes) -> dict:
    if len(raw) != 5:
        raise ProtocolError('Unexpected time-to-dim response size')
    return {
        'profile': raw[0],
        'enabled': bool(raw[1]),
        'seconds': int.from_bytes(raw[2:4], 'big'),
        'dim_brightness': raw[4],
    }


def decode_smart_illumination(raw: bytes) -> dict:
    if len(raw) != 3:
        raise ProtocolError('Unexpected smart-illumination response size')
    return {
        'profile': raw[0],
        'enabled': bool(raw[1]),
        'mode': SMART_DIM_MODES.get(raw[2], f'unknown({raw[2]})'),
    }


def decode_chroma_regions(raw: bytes) -> list[dict]:
    regions = []
    for offset in range(0, len(raw) - 4, 5):
        region_id = raw[offset]
        if region_id == 0 and raw[offset:offset + 5] == bytes(5):
            break
        regions.append({
            'id': region_id,
            'name': REGION_NAMES.get(region_id, f'region_{region_id}'),
            'x': raw[offset + 3],
            'y': raw[offset + 4],
        })
    return regions


def decode_chroma_brightness(raw: bytes) -> dict:
    if len(raw) != 3:
        raise ProtocolError('Unexpected chroma-brightness response size')
    raw_level = raw[2]
    percent = (raw_level * 100 + 254) // 255 if raw_level else 0
    return {'profile': raw[0], 'region': raw[1], 'raw': raw_level, 'percent': min(100, percent)}


def decode_chroma_effect(raw: bytes) -> dict:
    if len(raw) < 6:
        raise ProtocolError('Unexpected chroma-effect response size')
    effect_id, flags, rate, num_colors = raw[2], raw[3], raw[4], raw[5]
    colors = []
    for idx in range(min(num_colors, (len(raw) - 6) // 3)):
        off = 6 + idx * 3
        colors.append(f'#{raw[off]:02x}{raw[off + 1]:02x}{raw[off + 2]:02x}')
    return {
        'profile': raw[0],
        'region': raw[1],
        'effect_id': effect_id,
        'effect': CHROMA_EFFECTS.get(effect_id, f'unknown({effect_id})'),
        'flags': flags,
        'rate': rate,
        'colors': colors,
    }


def recommendations(report: dict) -> list[str]:
    """Actionable hardware battery-saving tips derived from live power readings."""
    tips = []
    polling = report.get('polling_hz')
    if isinstance(polling, int) and polling >= 1000:
        tips.append(f'Polling rate is {polling} Hz; lowering desktop polling to 125 Hz or 500 Hz reduces active 2.4 GHz radio draw.')
    sleep_s = report.get('idle_sleep_seconds')
    if isinstance(sleep_s, int) and sleep_s > 60:
        tips.append(f'Hardware idle sleep timer is {sleep_s} s ({sleep_s / 60:.1f} min); 60 s cuts idle-awake draw by {sleep_s / 60:.1f}x.')
    low_pct = report.get('low_power_percent')
    if isinstance(low_pct, int) and low_pct <= 10:
        tips.append(f'Hardware low-power threshold is {low_pct}%; raising it engages Razer low-power mode earlier.')
    regions = report.get('chroma_brightness') or {}
    bright = [f"{name}={info['percent']}%" for name, info in regions.items()
              if isinstance(info, dict) and (info.get('percent') or 0) > 0]
    if bright:
        tips.append('RGB lighting is active (' + ', '.join(bright) + '); lowering or disabling RGB greatly extends V3 Pro battery life.')
    return tips


def read_power(io) -> dict:
    """Read hardware power and lighting settings from an awake mouse transport."""
    product = getattr(io, 'product', None)
    if product not in (0xB4, 0xE7, 0xE8):
        raise ProtocolError('Unsupported mouse product for power inspection')
    report: dict[str, Any] = {'product': product, 'raw': {}, 'unsupported': {}}

    def record(name, command, decoder):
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

    record('polling_hz', Command(0, 0x85, bytes(1)), lambda raw: decode_polling(raw, product))
    record('battery_percent', BATTERY_QUERY, percentage)
    record('idle_sleep_seconds', Command(7, 0x83, bytes(2)), decode_idle_sleep)
    record('low_power_percent', Command(7, 0x81, bytes(1)), decode_low_power_percent)
    record('charging_status', Command(7, 0x84, bytes(2)), decode_charging)
    record('low_power_active', Command(7, 0x95, bytes(1)), lambda raw: bool(raw[0]) if len(raw) == 1 else None)
    if product == 0xB4:
        record('battery_curve', Command(7, 0x94, bytes(1)),
               lambda raw: DISCHARGE_CURVES.get(raw[0], f'unknown({raw[0]})') if len(raw) == 1 else None)
    if product in (0xE7, 0xE8):
        record('led_max_battery_brightness', Command(7, 0x82, bytes(1)),
               lambda raw: {'raw': raw[0], 'percent': (raw[0] * 100 + 254) // 255 if raw[0] else 0}
               if len(raw) == 1 else None)
        record('time_to_dim', Command(7, 0x8B, bytes(5)), decode_time_to_dim)
        record('smart_illumination', Command(7, 0x93, bytes((1, 0, 0))), decode_smart_illumination)
        regions = record('chroma_regions', Command(15, 0x80, bytes(80)), decode_chroma_regions)
        brightness = {}
        region_ids = [r['id'] for r in regions] if regions else [1, 4, 10]
        for region_id in region_ids[:8]:
            name = REGION_NAMES.get(region_id, f'region_{region_id}')
            raw, err = _try_query(io, Command(15, 0x84, bytes((1, region_id, 0))))
            if err is not None:
                # Fall back to storage selector 0 (RAM/active) if profile 1 rejected.
                raw, err = _try_query(io, Command(15, 0x84, bytes((0, region_id, 0))))
            if err is None:
                report['raw'][f'chroma_brightness_{name}'] = raw.hex()
                try:
                    brightness[name] = decode_chroma_brightness(raw)
                except ProtocolError:
                    pass
        if brightness:
            report['chroma_brightness'] = brightness
        effects = {}
        for region_id in region_ids[:8]:
            name = REGION_NAMES.get(region_id, f'region_{region_id}')
            raw, err = _try_query(io, Command(15, 0x82, bytes((1, region_id)) + bytes(78)))
            if err is not None:
                report['unsupported'][f'chroma_effect_{name}'] = err
                continue
            report['raw'][f'chroma_effect_{name}'] = raw.hex()
            try:
                effects[name] = decode_chroma_effect(raw)
            except ProtocolError as error:
                report['unsupported'][f'chroma_effect_{name}'] = str(error)
        if effects:
            report['chroma_effects'] = effects
    report['recommendations'] = recommendations(report)
    return report
