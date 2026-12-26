"""Hardware power and RGB controls for the V2 and V3 receivers.

Setters are validated Class 0x07 / 0x0F commands; journaling, readback and
rollback come from journaled_write. Fields already at the requested value are
not written. Wired V3 (0xE7) writes remain gated until separately validated.
"""

from dataclasses import dataclass
import math

from .journaled_write import DraftWrite
from .power_reads import (CHROMA_EFFECTS, DISCHARGE_CURVES, SMART_DIM_MODES,
                          decode_chroma_brightness, decode_chroma_effect,
                          decode_idle_sleep, decode_low_power_percent)
from .protocol import ProtocolError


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


def validate_field_bytes(name: str, raw: bytes, product: int):
    """Whether these are bytes of this register. A value outside the range Gillete offers is fine:
    another program may have set it, and undoing a change has to put it back."""
    if name not in POWER_SPECS or product not in POWER_SPECS[name][4]:
        raise ProtocolError(f'Power setting {name} is not supported on this mouse')
    if name == 'idle_sleep_seconds':
        decode_idle_sleep(raw)
    elif name == 'low_power_percent':
        decode_low_power_percent(raw)
    elif name == 'battery_curve':
        if len(raw) != 1 or raw[0] not in DISCHARGE_CURVES:
            raise ProtocolError('Unexpected battery-curve payload')
    elif name == 'led_max_battery_brightness':
        if len(raw) != 1:
            raise ProtocolError('Unexpected LED max battery brightness payload length')
    elif name == 'smart_illumination':
        if len(raw) != 3 or raw[1] not in (0, 1):
            raise ProtocolError('Unexpected smart-illumination payload')
    elif name.startswith('rgb_'):
        decode_chroma_brightness(raw)
    elif name.startswith('chroma_effect_'):
        decode_chroma_effect(raw)
    else:
        raise ProtocolError(f'Power setting {name} has no check here, so it cannot be restored')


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


# Each draft field, the registers it sets, and what to say about a mouse without them.
DRAFT_FIELDS = {
    'idle_sleep_seconds': (('idle_sleep_seconds',), ''),
    'low_power_percent': (('low_power_percent',), ''),
    'battery_curve': (('battery_curve',), 'Battery chemistry curve is supported only on the Naga V2 HyperSpeed'),
    'led_max_battery_brightness': (('led_max_battery_brightness',),
                                   'LED max battery brightness is supported only on the wireless V3 Pro'),
    'smart_illumination': (('smart_illumination',), 'Smart illumination is supported only on the wireless V3 Pro'),
    'rgb_brightness': (tuple(name for name, _ in V3_RGB_REGIONS),
                       'RGB brightness is supported only on the wireless V3 Pro'),
    'chroma_effect': (tuple(name for name, _ in V3_EFFECT_REGIONS),
                      'Chroma RGB effects are supported only on the wireless V3 Pro'),
}


def requested_fields(draft: PowerDraft, product: int) -> list[str]:
    names = []
    for field_name, (registers, unsupported) in DRAFT_FIELDS.items():
        if getattr(draft, field_name) is None:
            continue
        if product not in POWER_SPECS[registers[0]][4]:
            raise ProtocolError(unsupported or f'{field_name} is not supported on this mouse')
        names.extend(registers)
    return names


def _target_bytes(draft: PowerDraft, before: dict[str, bytes]) -> dict[str, bytes]:
    """The new bytes of every register the draft sets; `before` holds exactly those registers."""
    after = dict(before)
    if draft.idle_sleep_seconds is not None:
        after['idle_sleep_seconds'] = encode_idle_sleep(draft.idle_sleep_seconds)
    if draft.low_power_percent is not None:
        after['low_power_percent'] = encode_low_power_percent(draft.low_power_percent)
    if draft.battery_curve is not None:
        after['battery_curve'] = encode_battery_curve(draft.battery_curve)
    if draft.led_max_battery_brightness is not None:
        after['led_max_battery_brightness'] = bytes((encode_brightness_byte(
            draft.led_max_battery_brightness, 'LED max battery brightness'),))
    if draft.smart_illumination is not None:
        after['smart_illumination'] = encode_smart_illumination(draft.smart_illumination, before['smart_illumination'])
    if draft.rgb_brightness is not None:
        level = encode_brightness_byte(draft.rgb_brightness, 'RGB brightness')
        for name, region in V3_RGB_REGIONS:
            profile = before[name][0] if len(before[name]) == 3 else 1
            after[name] = bytes((profile, region, level))
    if draft.chroma_effect is not None:
        for name, region in V3_EFFECT_REGIONS:
            after[name] = encode_chroma_effect(draft.chroma_effect, draft.chroma_color, region=region)
    return after


class PowerTransaction(DraftWrite):
    kind, label, subject, specs = 'device-power', 'Power settings', 'power and lighting', POWER_SPECS

    def get(self, name):
        raw = super().get(name)
        if name.startswith('chroma_effect_') and len(raw) >= 6:
            raw = raw[:6 + raw[5] * 3]  # The reply is padded after the colors.
        return raw

    def wire(self, name, value):
        # The V3 answers a read of the stored effect with profile 0 in front. Written like that, the effect
        # shows until the mouse restarts but is not stored. Journals of older releases hold it like that, too.
        return b'\1' + value[1:] if name.startswith('chroma_effect_') else value

    def matches(self, actual, expected):
        return set(actual) == set(expected) and all(
            _effect_signature(actual[name]) == _effect_signature(raw) if name.startswith('chroma_effect_')
            else actual[name] == raw for name, raw in expected.items())

    def validate(self, values):
        for name, raw in values.items():
            validate_field_bytes(name, raw, self.io.product)

    def requested(self, draft):
        return requested_fields(draft, self.io.product)

    def encode(self, draft, before):
        return _target_bytes(draft, before)
