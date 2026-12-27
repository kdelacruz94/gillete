"""Serialized button-triggered DPI/native controls for an owned HID session.

These commands run only for explicit mapped button presses. Focus switching
does not call them or write settings. Durable recovery covers uncertain writes.
"""

from pathlib import Path
from types import SimpleNamespace

from .device_action_support import decode_wheel_mode
from .hardware_extras import ExtrasDraft, ExtrasTransaction, next_wheel_mode, tracking_is_on, wheel_modes_in_use
from .journaled_write import DRIVER_MODE, NORMAL_MODE, JournaledWrite
from .journals import new_journal, SERVICE
from .power_controls import PowerTransaction
from .protocol import Command, ProtocolError, unanswered
from .settings import (POLLING, SPECS, SettingsPlan, SettingsTransaction, Stages, decode_dpi, decode_polling,
                       encode_dpi, plan as plan_settings, query, validate_pair)


# Registers written one at a time by a button: (category, setter, getter, query).
BUTTON_REGISTERS = {
    'dpi_stages': (4, 0x06, 0x86, b'\1' + bytes(37)),  # Only in journals from early releases.
    'wheel_mode': (2, 0x30, 0xB0, b'\1\0'),
    'scroll_stage': (0x15, 0x00, 0x80, b'\1\0'),
}


def read_register(io, name: str) -> bytes:
    category, _setter, getter, payload = BUTTON_REGISTERS[name]
    command = Command(category, getter, payload)
    return io._exchange(command) if name == 'scroll_stage' else io.execute(command)


class ButtonSetting(JournaledWrite):
    """One register, journaled with its raw command so recovery needs nothing else."""
    kind, label, subject, specs = 'device-setting', 'Setting', 'button-driven', BUTTON_REGISTERS

    def __init__(self, io, journal, serial, register, mode=NORMAL_MODE, owner=None):
        super().__init__(io, journal, serial, mode, owner)
        self.register = register

    @classmethod
    def recorded(cls, io, journal, serial, document):
        """The transaction that wrote a device-setting journal."""
        signature = (document.get('category'), document.get('setter'), document.get('getter'), document.get('query'))
        for name, (category, setter, getter, payload) in BUTTON_REGISTERS.items():
            if signature == (category, setter, getter, payload.hex()):
                return cls(io, journal, serial, name)
        raise ProtocolError('Unsupported device-setting recovery')

    def get(self, name):
        return read_register(self.io, name)

    def validate(self, values):
        value = values[self.register]
        if self.register == 'dpi_stages':
            Stages.decode(value, self.io.product)
        elif self.io.product != 0xE8:
            raise ProtocolError('Wheel controls are supported only on the V3')
        elif self.register == 'wheel_mode':
            decode_wheel_mode(value)
        elif len(value) != 2 or not 1 <= value[1] <= 6:
            raise ProtocolError('Invalid HyperScroll stage')

    def body(self, before, after):
        category, setter, getter, payload = BUTTON_REGISTERS[self.register]
        return {'category': category, 'setter': setter, 'getter': getter, 'query': payload.hex(),
                'before': before[self.register].hex(), 'after': after[self.register].hex()}

    def journaled(self, document, which):
        return {self.register: bytes.fromhex(document[which])}


class Controls:
    def __init__(self, io, snapshot, state: Path):
        self.io, self.snapshot, self.state = io, snapshot, state

    def write_setting(self, register, before, after):
        """Change one register for a button press, journaled like every other write."""
        if before == after:
            return
        path = new_journal(self.state, 'device-setting')
        change = ButtonSetting(self.io, path, self.snapshot.serial, register, mode=DRIVER_MODE, owner=SERVICE)
        with change.operation():
            change.commit({register: before}, {register: after})

    def dpi(self, direction):
        """Step or cycle the DPI stage; returns the (x, y) DPI the mouse is now set to."""
        self.require_writable()
        if direction not in ('up', 'down', 'cycle_up', 'cycle_down'):
            raise ProtocolError('Unknown DPI direction')
        before = {name: self.io.execute(query(name)) for name in ('stages', 'dpi')}
        stages = Stages.decode(before['stages'], self.io.product)
        count = len(stages.values)
        if direction == 'cycle_up':
            target = (stages.active % count) + 1
        elif direction == 'cycle_down':
            target = ((stages.active - 2) % count) + 1
        else:
            target = min(count, max(1, stages.active + (1 if direction == 'up' else -1)))
        after = {'stages': b'\1' + bytes((target,)) + before['stages'][2:],
                 'dpi': encode_dpi(before['dpi'], stages.values[target - 1], self.io.product)}
        self.transaction(SettingsPlan(before, after))
        return stages.values[target - 1]

    def set_dpi(self, pair):
        """Put the mouse at this (x, y) DPI; returns whether anything was written.

        A stage with exactly this value becomes the selected stage, so the
        mouse's own DPI buttons step from it. Otherwise only the current DPI
        changes and the stage table is left as it is. Nothing is written when
        the mouse is already at this DPI.
        """
        product = self.io.product
        self.require_writable()
        target = validate_pair(pair, product)
        before = {name: self.io.execute(query(name)) for name in ('stages', 'dpi')}
        stages = Stages.decode(before['stages'], product)
        if decode_dpi(before['dpi'], product) == target:
            return False
        match = next((i for i, value in enumerate(stages.values, 1) if value == target), None)
        after = {'stages': (before['stages'] if match is None or match == stages.active
                            else b'\1' + bytes((match,)) + before['stages'][2:]),
                 'dpi': encode_dpi(before['dpi'], target, product)}
        self.transaction(SettingsPlan(before, after))
        return True

    def set_polling(self, hz: int) -> bool:
        """Set receiver polling rate (125, 500 or 1000 Hz) via journaled transaction; False if unchanged."""
        product = self.io.product
        self.require_writable()
        if type(hz) is not int or hz not in POLLING:
            raise ProtocolError('Supported receiver polling rates are 125, 500 and 1000 Hz')
        before = self.io.execute(query('polling'))
        if decode_polling(before, product) == hz:
            return False
        self.transaction(SettingsPlan({'polling': before}, {'polling': bytes((POLLING[hz],))}))
        return True

    def apply_power(self, draft):
        """Apply journaled hardware power/lighting changes in driver mode."""
        path = new_journal(self.state, 'device-power')
        return PowerTransaction(self.io, path, self.snapshot.serial, mode=DRIVER_MODE, owner=SERVICE).apply(draft)

    def apply_extras(self, draft):
        """Apply journaled HyperScroll Pro and optical sensor changes in driver mode."""
        path = new_journal(self.state, 'device-extras')
        return ExtrasTransaction(self.io, path, self.snapshot.serial, mode=DRIVER_MODE, owner=SERVICE).apply(draft)

    def restore_sensor(self, settings) -> bool:
        """Make the sensor settings again after the mouse was switched off, which turns Smart Tracking off.

        While that is on, the mouse was not switched off and has what was chosen last.
        """
        if tracking_is_on(self.io):
            return False
        self.apply_extras(ExtrasDraft(**settings))
        return True

    def require_writable(self):
        if self.io.product == 0xE7:
            raise ProtocolError('Wired DPI and polling writes still need hardware validation')

    def transaction(self, plan):
        path = new_journal(self.state, 'device-settings')
        return SettingsTransaction(self.io, path, self.snapshot.serial, self.snapshot.active, mode=DRIVER_MODE,
                                   owner=SERVICE).apply(plan)

    def read_settings(self):
        """The live DPI, stage table and polling rate, as the hex a Snapshot stores."""
        return {name: self.io.execute(query(name)).hex() for name in SPECS}

    def apply_settings(self, reviewed, draft):
        """Apply a reviewed SettingsDraft in driver mode.

        `reviewed` is the read the change was prepared from. The transaction
        re-reads the mouse first and refuses if it no longer matches.
        """
        self.require_writable()
        if set(reviewed) - set(SPECS):
            raise ProtocolError('Unknown device setting')
        if draft.dpi is not None and draft.stages is None and draft.active is None and draft.polling is None:
            # Just a DPI: the same as a DPI the service puts back, including
            # selecting the stage that holds it.
            return self.set_dpi(draft.dpi)
        prepared = SimpleNamespace(product=self.io.product, settings=dict(reviewed))
        return self.transaction(plan_settings(prepared, draft))

    def native(self, target):
        if self.io.product not in (0xE7, 0xE8):
            raise ProtocolError('Native device controls are supported only on the V3')
        if target == 'onboard_profile_cycle':
            if self.snapshot.assigned == (self.snapshot.bank,):
                return
            # Switching hardware banks also replaces the stored fallback map.
            # Keep this unavailable until that full transition is implemented.
            raise ProtocolError('Multiple onboard-bank cycling is not integrated with the service yet')
        if target in ('scroll_stage_up', 'scroll_stage_down'):
            self.require_writable()
            before = read_register(self.io, 'scroll_stage')
            if len(before) != 2 or not 1 <= before[1] <= 6:
                raise ProtocolError('Unrecognized HyperScroll active stage response')
            count = getattr(self, '_scroll_stage_count', None)
            if count is None:
                try:
                    info = self.io._exchange(Command(0x15, 0x87, bytes((before[0],)) + bytes(8)))
                    count = info[2] if len(info) >= 4 and 1 <= info[2] <= 6 else 6
                except ProtocolError as error:
                    if unanswered(error):
                        raise  # It says nothing about the wheel. The next press asks again.
                    count = 6
                self._scroll_stage_count = count
            limit = max(count, before[1])
            step = 1 if target == 'scroll_stage_up' else -1
            nxt = ((before[1] - 1 + step) % limit) + 1
            self.write_setting('scroll_stage', before, bytes((before[0], nxt)))
            return
        if target != 'wheel_mode_cycle':
            raise ProtocolError('Unsupported native control')
        self.require_writable()
        before = read_register(self.io, 'wheel_mode')
        mode = decode_wheel_mode(before)
        self.write_setting('wheel_mode', before, bytes((1, next_wheel_mode(mode, wheel_modes_in_use(self.io)))))
