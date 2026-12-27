"""Physical controls from verified B4/E8 receiver and E7 wired driver reports.

Both receiver control inventories were captured locally on the 12-button sides.
E7 wired controls were separately captured on 2026-11-11. Its decoder enforces
the wired report layout; normal wired activation and saves remain gated.
"""

from dataclasses import dataclass
import struct

from .model import MODELS
from .protocol import ProtocolError, UnexpectedInput
from .raw_keyboard import keyboard_usages


@dataclass(frozen=True)
class Frame:
    source: str
    controls: frozenset[str] = frozenset()
    motion: tuple[tuple[str, int], ...] = ()
    pulses: tuple[tuple[str, int], ...] = ()

    @property
    def active(self) -> bool:
        """True when this frame carries real user input (a held control, motion or scroll)."""
        return bool(self.controls or self.motion or self.pulses)


# Interface-01 receiver notifications (16-byte reports):
# - ID 2 all-zero: receiver releasing any consumer key on RF link drop
# - ID 5, event 0x09 (WIRELESS_CHANGE_EVENT) or 0x35 (WIRELESS_CHANGE_EVENT_V2):
#   state 0x02 = DISCONNECT_EVENT (link down / sleep), state 0x03 = CONNECT_EVENT (link up / wake)
# - Other ID 5/8/9 reports: device-state notices (such as side-plate changes)
WIRELESS_EVENTS = (0x09, 0x35)
LINK_DOWN_STATE = 0x02
LINK_UP_STATE = 0x03
SIDE_PLATE_EVENT = 0x0E
SIDE_PLATES = {0: 'none', 1: '2-button', 2: '7-button', 3: '12-button', 4: '6-button'}


def side_plate_notice(interface: str, raw: bytes) -> str | None:
    """Decode an interface-01 V3 swappable side-plate change notice (05 0E <status>)."""
    if interface == '01' and len(raw) == 16 and raw[0] == 5 and raw[1] == SIDE_PLATE_EVENT and raw[2] in SIDE_PLATES:
        return SIDE_PLATES[raw[2]]
    return None


def notification_kind(interface: str, raw: bytes) -> str | None:
    """Classify a non-press interface-01 receiver notice: 'link_down', 'link_up', 'other' or None."""
    if interface != '01' or len(raw) != 16:
        return None
    if raw[0] == 2 and not any(raw[1:]):
        return 'link_down'
    if raw[0] == 5 and raw[1] in WIRELESS_EVENTS:
        if raw[2] == LINK_DOWN_STATE:
            return 'link_down'
        if raw[2] == LINK_UP_STATE:
            return 'link_up'
    if raw[0] in (5, 8, 9):
        return 'other'
    return None


def is_wake_report(interface: str, raw: bytes, *, allow_release: bool = False) -> bool:
    """Whether a raw hidraw input report indicates the mouse woke up or was used.

    Sleep and link-drop transitions emit all-zero pointer/keyboard release
    frames, a zero Consumer Control report (ID 2) and a wireless disconnect
    notice (05 09 02 ..). Ignoring those keeps passive wake watches from
    re-probing a mouse that just went to sleep.
    """
    if not raw:
        return True
    if interface in ('00', '02'):
        return True if allow_release else any(raw)
    if interface == '01':
        notice = notification_kind('01', raw)
        if notice == 'link_up':
            return True
        if notice in ('link_down', 'other'):
            return False
        if raw[0] in (1, 4) and not any(raw[1:]):
            return allow_release
        return True
    return True


SIDE_USAGES = dict(zip((*range(0x1E, 0x28), 0x2D, 0x2E), (f'side_{i}' for i in range(1, 13))))
VENDOR = {0x20: 'dpi_up', 0x21: 'dpi_down', 0x22: 'wheel_tilt_left', 0x23: 'wheel_tilt_right',
          0x59: 'ring_finger', 0x54: 'top_front', 0xD2: 'top_rear', 0x50: 'profile_button'}
TRANSLATED = {0x68: 'dpi_up', 0x69: 'dpi_down', 0x6A: 'wheel_tilt_left', 0x6B: 'wheel_tilt_right',
              0x6C: 'ring_finger', 0x54: 'top_front', 0x6D: 'top_rear', 0x50: 'profile_button'}
BUTTONS = {1: 'left_click', 2: 'right_click', 4: 'wheel_click',
           0x20: 'wheel_tilt_left', 0x40: 'wheel_tilt_right'}
TWO_BUTTON_EXTRA = {0x08: 'side_1', 0x10: 'side_2'}
V3_ONLY = {'ring_finger', 'top_front', 'top_rear', 'profile_button'}


def decode_wired(model, interface, raw, *, side_plate: str | None = None):
    if (model != MODELS[1] or interface not in ('00', '01', '02')
            or len(raw) != (16 if interface == '01' else 8)
            or interface == '01' and raw[0] not in range(1, 6)):
        raise UnexpectedInput('Input does not match the captured V3 wired report layout')
    return decode(model, interface, raw, side_plate=side_plate)


def keyboard_frame(source, usages, mapping, model):
    """None when the report does not say which buttons are down: they stay as they are."""
    return None if usages is None else Frame(source, mapped(usages, mapping, model))


def mapped(usages, mapping, model):
    if set(usages) - mapping.keys():
        raise UnexpectedInput('Unrecognized button report in driver mode')
    controls = frozenset(mapping[u] for u in usages)
    if model == MODELS[0] and controls & V3_ONLY:
        raise ProtocolError('V3-only control appeared on the V2')
    return controls


def decode(model: str, interface: str, raw: bytes, *, side_plate: str | None = None) -> Frame | None:
    if model not in MODELS or not raw:
        raise ProtocolError('Unknown mouse or empty HID input')
    if interface == '00':
        if len(raw) != 8:
            raise UnexpectedInput('Unknown pointer report length')
        buttons, reserved, pan, wheel, x, y = struct.unpack('<BBbbhh', raw)
        button_map = {**BUTTONS, **TWO_BUTTON_EXTRA} if (model == MODELS[1] and side_plate == '2-button') else BUTTONS
        if reserved or buttons & ~sum(button_map):
            raise UnexpectedInput('Unsupported button plate or pointer report bits')
        held = frozenset(control for bit, control in button_map.items() if buttons & bit)
        motion = tuple((axis, value) for axis, value in (('REL_X', x), ('REL_Y', y)) if value)
        pulses = []
        if wheel:
            pulses.append(('wheel_up' if wheel > 0 else 'wheel_down', abs(wheel)))
        if pan:
            # A tilt may have both a state bit and a repeated scroll value.
            # Route the physical held control only once in that case.
            control = 'wheel_tilt_right' if pan > 0 else 'wheel_tilt_left'
            if control not in held:
                pulses.append((control, abs(pan)))
        return Frame('00:pointer', held, motion, tuple(pulses))
    if interface == '02':
        return keyboard_frame('02:keyboard', keyboard_usages(raw, numbered=False), SIDE_USAGES, model)
    if interface == '01':
        if raw[0] == 4:
            if len(raw) != 16:
                raise UnexpectedInput('Unknown vendor-button report length')
            return Frame('01:vendor', mapped(set(raw[1:]) - {0}, VENDOR, model))
        if raw[0] == 1:
            return keyboard_frame('01:keyboard', keyboard_usages(raw, numbered=True), TRANSLATED, model)
        # Reports 5/8/9 carry device-state notifications, and a zero Consumer
        # Control report (ID 2) releases consumer keys on RF link drop.
        if notification_kind('01', raw) is not None:
            return None
        raise UnexpectedInput('Unexpected composite HID report in driver mode')
    raise ProtocolError('Unknown input interface')
