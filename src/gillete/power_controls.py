"""Journaled, readback-verified hardware power and RGB controls for V2 and V3.

Mirrors SettingsTransaction in settings.py: locks a durable recovery journal,
verifies device identity and input mode before any write, skips fields already
at the requested value, writes through validated Class 0x07 / 0x0F setters,
verifies readback on every modified field, and rolls back on mismatch or error.
Wired V3 (0xE7) writes remain gated until separately validated.
"""

from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import math
import os
from pathlib import Path

from .onboard import durable_json
from .power_reads import (CHROMA_EFFECTS, DISCHARGE_CURVES, SMART_DIM_MODES,
                          decode_chroma_brightness, decode_chroma_effect,
                          decode_idle_sleep, decode_low_power_percent)
from .protocol import Command, ProtocolError


WIRELESS_PRODUCTS = (0xB4, 0xE8)
V3_RGB_REGIONS = (('rgb_scroll_wheel', 1), ('rgb_logo', 4), ('rgb_backlight', 5))
V3_EFFECT_REGIONS = (('chroma_effect_scroll_wheel', 1), ('chroma_effect_logo', 4), ('chroma_effect_backlight', 5))
SMART_DIM_BY_NAME = {name: code for code, name in SMART_DIM_MODES.items()}
SMART_DIM_CHOICES = ('off', 'quarter', 'half', 'disabled')
CURVE_BY_NAME = {name: code for code, name in DISCHARGE_CURVES.items()}
CURVE_CHOICES = ('alkaline', 'nimh', 'lithium')
EFFECT_BY_NAME = {name: code for code, name in CHROMA_EFFECTS.items()}
EFFECT_CHOICES = ('off', 'static', 'breathing', 'spectrum', 'reactive')

# (category, setter, getter, query_payload, allowed_products)
POWER_SPECS = {
    'idle_sleep_seconds': (7, 0x03, 0x83, bytes(2), WIRELESS_PRODUCTS),
    'low_power_percent': (7, 0x01, 0x81, bytes(1), WIRELESS_PRODUCTS),
    'battery_curve': (7, 0x14, 0x94, bytes(1), (0xB4,)),
    'led_max_battery_brightness': (7, 0x02, 0x82, bytes(1), (0xE8,)),
    'smart_illumination': (7, 0x13, 0x93, bytes((1, 0, 0)), (0xE8,)),
    'rgb_scroll_wheel': (15, 0x04, 0x84, bytes((1, 1, 0)), (0xE8,)),
    'rgb_logo': (15, 0x04, 0x84, bytes((1, 4, 0)), (0xE8,)),
    'rgb_backlight': (15, 0x04, 0x84, bytes((1, 5, 0)), (0xE8,)),
    'chroma_effect_scroll_wheel': (15, 0x02, 0x82, bytes((1, 1)) + bytes(78), (0xE8,)),
    'chroma_effect_logo': (15, 0x02, 0x82, bytes((1, 4)) + bytes(78), (0xE8,)),
    'chroma_effect_backlight': (15, 0x02, 0x82, bytes((1, 5)) + bytes(78), (0xE8,)),
}


def encode_idle_sleep(seconds: int) -> bytes:
    if type(seconds) is not int or not 60 <= seconds <= 900:
        raise ProtocolError('Idle sleep timeout must be an integer between 60 and 900 seconds (1 to 15 minutes)')
    return seconds.to_bytes(2, 'big')


def encode_low_power_percent(percent: int) -> bytes:
    if type(percent) is not int or not 5 <= percent <= 100:
        raise ProtocolError('Low-power threshold must be an integer between 5 and 100 percent')
    return bytes((math.ceil(percent * 255 / 100),))


def encode_brightness_byte(percent: int, label: str = 'Brightness') -> int:
    if type(percent) is not int or not 0 <= percent <= 100:
        raise ProtocolError(f'{label} must be an integer between 0 and 100 percent')
    # Exact inverse of decode_chroma_brightness ceil(raw * 100 / 255) for all 0..100.
    return percent * 255 // 100


def encode_smart_illumination(value: str, before: bytes | None = None) -> bytes:
    if not isinstance(value, str) or value not in SMART_DIM_CHOICES:
        raise ProtocolError('Smart illumination must be one of: off, quarter, half, disabled')
    profile = before[0] if before and len(before) == 3 else 1
    if value == 'disabled':
        mode = before[2] if before and len(before) == 3 and before[2] in SMART_DIM_MODES else 1
        return bytes((profile, 0, mode))
    return bytes((profile, 1, SMART_DIM_BY_NAME[value]))


def encode_battery_curve(value: str) -> bytes:
    if not isinstance(value, str) or value not in CURVE_CHOICES:
        raise ProtocolError('Battery chemistry curve must be one of: alkaline, nimh, lithium')
    return bytes((CURVE_BY_NAME[value],))


def parse_rgb_hex(color: str) -> tuple[int, int, int]:
    if not isinstance(color, str):
        raise ProtocolError('RGB color must be a #RRGGBB hex string')
    raw = color.strip().removeprefix('#')
    if len(raw) != 6:
        raise ProtocolError('RGB color must be a #RRGGBB hex string')
    try:
        return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
    except ValueError as error:
        raise ProtocolError('RGB color must be a #RRGGBB hex string') from error


def encode_chroma_effect(effect: str, color: str | None, *, region: int, profile: int = 1) -> bytes:
    if not isinstance(effect, str) or effect not in EFFECT_CHOICES:
        raise ProtocolError('Chroma effect must be one of: off, static, breathing, spectrum, reactive')
    effect_id = EFFECT_BY_NAME[effect]
    if effect in ('off', 'spectrum'):
        return bytes((profile, region, effect_id, 0, 0, 0))
    if effect == 'breathing' and not color:
        return bytes((profile, region, effect_id, 0, 0, 0))
    r, g, b = parse_rgb_hex(color or '#00ff00')
    rate = 2 if effect == 'reactive' else 0
    return bytes((profile, region, effect_id, 0, rate, 1, r, g, b))


def _effect_signature(raw: bytes) -> tuple:
    """Compare Chroma effects semantically without false mismatches on firmware-preserved rate/flags."""
    if len(raw) < 6:
        return (raw,)
    region, effect_id, num_colors = raw[1], raw[2], raw[5]
    if effect_id in (0, 3):  # off / spectrum carry no color payload
        return (region, effect_id)
    colors = raw[6:6 + num_colors * 3]
    return (region, effect_id, num_colors, colors)


def _fields_match(actual: dict[str, bytes], expected: dict[str, bytes]) -> bool:
    if set(actual) != set(expected):
        return False
    for name, exp in expected.items():
        got = actual[name]
        if name.startswith('chroma_effect_'):
            if _effect_signature(got) != _effect_signature(exp):
                return False
        elif got != exp:
            return False
    return True


def validate_field_bytes(name: str, raw: bytes, product: int):
    if name not in POWER_SPECS or product not in POWER_SPECS[name][4]:
        raise ProtocolError(f'Power setting {name} is not supported on this mouse')
    if name == 'idle_sleep_seconds':
        seconds = decode_idle_sleep(raw)
        if not 60 <= seconds <= 900:
            raise ProtocolError('Idle sleep bytes out of supported 60..900 s range')
    elif name == 'low_power_percent':
        decode_low_power_percent(raw)
    elif name == 'battery_curve':
        if len(raw) != 1 or raw[0] not in DISCHARGE_CURVES:
            raise ProtocolError('Unexpected battery-curve payload')
    elif name == 'led_max_battery_brightness':
        if len(raw) != 1:
            raise ProtocolError('Unexpected LED max battery brightness payload length')
    elif name == 'smart_illumination':
        if len(raw) != 3 or raw[1] not in (0, 1) or raw[2] not in SMART_DIM_MODES:
            raise ProtocolError('Unexpected smart-illumination payload')
    elif name in ('rgb_scroll_wheel', 'rgb_logo'):
        decode_chroma_brightness(raw)
    elif name in ('chroma_effect_scroll_wheel', 'chroma_effect_logo'):
        decode_chroma_effect(raw)


@dataclass(frozen=True)
class PowerDraft:
    idle_sleep_seconds: int | None = None
    low_power_percent: int | None = None
    battery_curve: str | None = None
    led_max_battery_brightness: int | None = None
    smart_illumination: str | None = None
    rgb_brightness: int | None = None
    chroma_effect: str | None = None
    chroma_color: str | None = None


def max_battery_preset(product: int) -> PowerDraft:
    """Recommended maximum-battery hardware settings for V2 (0xB4) or V3 (0xE8)."""
    if product == 0xB4:
        return PowerDraft(idle_sleep_seconds=60, low_power_percent=30)
    if product == 0xE8:
        return PowerDraft(idle_sleep_seconds=60, low_power_percent=30,
                          led_max_battery_brightness=0, smart_illumination='off', rgb_brightness=0)
    raise ProtocolError('Power presets are supported only on wireless V2 and V3 receivers')


def _target_bytes(draft: PowerDraft, product: int, before: dict[str, bytes]) -> dict[str, bytes]:
    after = dict(before)
    if draft.idle_sleep_seconds is not None:
        after['idle_sleep_seconds'] = encode_idle_sleep(draft.idle_sleep_seconds)
    if draft.low_power_percent is not None:
        after['low_power_percent'] = encode_low_power_percent(draft.low_power_percent)
    if draft.battery_curve is not None:
        if product != 0xB4:
            raise ProtocolError('Battery chemistry curve is supported only on the Naga V2 HyperSpeed')
        after['battery_curve'] = encode_battery_curve(draft.battery_curve)
    if draft.led_max_battery_brightness is not None:
        if product != 0xE8:
            raise ProtocolError('LED max battery brightness is supported only on the wireless V3 Pro')
        after['led_max_battery_brightness'] = bytes((encode_brightness_byte(
            draft.led_max_battery_brightness, 'LED max battery brightness'),))
    if draft.smart_illumination is not None:
        if product != 0xE8:
            raise ProtocolError('Smart illumination is supported only on the wireless V3 Pro')
        after['smart_illumination'] = encode_smart_illumination(
            draft.smart_illumination, before.get('smart_illumination'))
    if draft.rgb_brightness is not None:
        if product != 0xE8:
            raise ProtocolError('RGB brightness is supported only on the wireless V3 Pro')
        level = encode_brightness_byte(draft.rgb_brightness, 'RGB brightness')
        for field_name, region in V3_RGB_REGIONS:
            profile = before[field_name][0] if len(before.get(field_name, b'')) == 3 else 1
            after[field_name] = bytes((profile, region, level))
    if draft.chroma_effect is not None:
        if product != 0xE8:
            raise ProtocolError('Chroma RGB effects are supported only on the wireless V3 Pro')
        for field_name, region in V3_EFFECT_REGIONS:
            profile = before[field_name][0] if len(before.get(field_name, b'')) >= 6 else 1
            after[field_name] = encode_chroma_effect(draft.chroma_effect, draft.chroma_color,
                                                     region=region, profile=profile)
    return after


def requested_fields(draft: PowerDraft, product: int) -> list[str]:
    fields = []
    if draft.idle_sleep_seconds is not None:
        fields.append('idle_sleep_seconds')
    if draft.low_power_percent is not None:
        fields.append('low_power_percent')
    if draft.battery_curve is not None:
        if product != 0xB4:
            raise ProtocolError('Battery chemistry curve is supported only on the Naga V2 HyperSpeed')
        fields.append('battery_curve')
    if draft.led_max_battery_brightness is not None:
        if product != 0xE8:
            raise ProtocolError('LED max battery brightness is supported only on the wireless V3 Pro')
        fields.append('led_max_battery_brightness')
    if draft.smart_illumination is not None:
        if product != 0xE8:
            raise ProtocolError('Smart illumination is supported only on the wireless V3 Pro')
        fields.append('smart_illumination')
    if draft.rgb_brightness is not None:
        if product != 0xE8:
            raise ProtocolError('RGB brightness is supported only on the wireless V3 Pro')
        fields.extend(name for name, _region in V3_RGB_REGIONS)
    if draft.chroma_effect is not None:
        if product != 0xE8:
            raise ProtocolError('Chroma RGB effects are supported only on the wireless V3 Pro')
        fields.extend(name for name, _region in V3_EFFECT_REGIONS)
    return fields


class PowerTransaction:
    def __init__(self, io, journal: Path, serial: str, mode: int = 0, owner: str | None = None):
        self.io, self.path, self.serial = io, journal, serial
        self.mode, self.owner = mode, owner

    def guard(self):
        if self.io.product == 0xE7:
            raise ProtocolError('Wired power and lighting writes still need hardware validation')
        if self.io.product not in WIRELESS_PRODUCTS or not self.serial or self.io.device_serial() != self.serial:
            raise ProtocolError('Power settings identity differs from the current mouse')
        if self.mode not in (0, 3) or self.io.execute(Command(0, 0x84, bytes(2))) != bytes((self.mode, 0)):
            raise ProtocolError('Mouse input mode changed before power settings operation')

    def read(self, names) -> dict[str, bytes]:
        result = {}
        for name in POWER_SPECS:
            if name in names:
                category, _setter, getter, payload, _products = POWER_SPECS[name]
                raw = self.io._exchange(Command(category, getter, payload))
                if name.startswith('chroma_effect_') and len(raw) >= 6:
                    needed = 6 + raw[5] * 3
                    raw = raw[:needed] if needed <= len(raw) else raw
                result[name] = raw
        return result

    def write(self, values: dict[str, bytes], selected=None):
        for name, (category, setter, _getter, _payload, _products) in POWER_SPECS.items():
            if name in values and (selected is None or name in selected):
                self.io._exchange(Command(category, setter, values[name]))
        if not _fields_match(self.read(values), values):
            raise ProtocolError('Device power settings readback mismatch')

    @contextmanager
    def _lock(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.path.with_suffix('.lock'), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def record(self, document: dict, status: str):
        from .journals import finished
        document['status'] = status
        durable_json(self.path, document)
        finished(self.path, document)

    def apply(self, draft: PowerDraft) -> dict:
        if self.io.product == 0xE7:
            raise ProtocolError('Wired power and lighting writes still need hardware validation')
        if self.io.product not in WIRELESS_PRODUCTS:
            raise ProtocolError('Power settings are supported only on wireless V2 and V3 receivers')
        fields = requested_fields(draft, self.io.product)
        if not fields:
            return {'status': 'unchanged'}
        with self._lock():
            if self.path.exists():
                raise ProtocolError('Power settings journal already exists; use a new path')
            self.guard()
            before = self.read(fields)
            after = _target_bytes(draft, self.io.product, before)
            changed = {name for name in fields
                       if not _fields_match({name: before[name]}, {name: after[name]})}
            if not changed:
                return {'status': 'unchanged'}
            for name in changed:
                validate_field_bytes(name, after[name], self.io.product)
            # Keep only changed fields in the journal so rollback touches only modified registers.
            before_changed = {k: before[k] for k in fields if k in changed}
            after_changed = {k: after[k] for k in fields if k in changed}
            document = {
                'version': 1, 'kind': 'device-power', 'product': self.io.product,
                'serial': self.serial, 'status': 'prepared',
                'before': {k: v.hex() for k, v in before_changed.items()},
                'after': {k: v.hex() for k, v in after_changed.items()},
                **({'owner': self.owner} if self.owner else {}),
            }
            durable_json(self.path, document)
            try:
                self.write(after_changed, changed)
                self.record(document, 'applied-readback-verified')
            except BaseException as original:
                try:
                    self.guard()
                    self.write(before_changed)
                except BaseException as recovery:
                    try:
                        document['status'] = 'restore-required'
                        document['restore_failure'] = str(recovery)
                        durable_json(self.path, document)
                    except OSError:
                        pass
                    raise ProtocolError(f'Power settings recovery required: {self.path}') from recovery
                try:
                    self.record(document, 'rolled-back-readback-verified')
                except OSError:
                    pass
                raise original
            return document

    def restore(self, document: dict) -> dict:
        if (type(document.get('version')) is not int or document.get('version') != 1
                or document.get('kind') != 'device-power'
                or document.get('serial') != self.serial or document.get('product') != self.io.product):
            raise ProtocolError('Invalid power settings recovery identity')
        try:
            before = {k: bytes.fromhex(v) for k, v in document['before'].items()}
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise ProtocolError('Malformed power settings recovery values') from error
        if not before:
            raise ProtocolError('Power settings recovery journal contains no values')
        for name, raw in before.items():
            validate_field_bytes(name, raw, self.io.product)
        with self._lock():
            self.guard()
            self.record(document, 'restore-required')
            self.write(before)
            self.record(document, 'restored-readback-verified')
            return document
