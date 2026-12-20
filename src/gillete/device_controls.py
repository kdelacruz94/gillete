"""Serialized button-triggered DPI/native controls for an owned HID session.

These commands run only for explicit mapped button presses. Focus switching
does not call them or write settings. Durable recovery covers uncertain writes.
"""

from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from .onboard import durable_json
from .device_action_support import decode_wheel_mode
from .journals import SERVICE, finished
from .protocol import Command, DeviceUnavailable, ProtocolError
from .settings import (POLLING, SPECS, SettingsPlan, SettingsTransaction, Stages, decode_dpi, decode_polling,
                       encode_dpi, plan as plan_settings, query, validate_pair)


class Controls:
    def __init__(self, io, snapshot, state: Path):
        self.io, self.snapshot, self.state = io, snapshot, state

    def read(self, category, operation, payload):
        if (category, operation) == (0x15, 0x80):
            return self.io._exchange(Command(category, operation, payload))
        return self.io.execute(Command(category, operation, payload))

    def write_checked(self, category, setter, getter, before, after, query):
        if before == after:
            return
        path = self.state / f'setting-{uuid4().hex}.json'
        document = {'version': 1, 'kind': 'device-setting', 'product': self.io.product,
                    'serial': self.snapshot.serial, 'category': category, 'setter': setter,
                    'getter': getter, 'query': query.hex(), 'before': before.hex(), 'after': after.hex(),
                    'status': 'prepared', 'owner': SERVICE}
        durable_json(path, document)
        try:
            self.io._exchange(Command(category, setter, after))
            if self.read(category, getter, query) != after:
                raise ProtocolError('Device setting readback mismatch')
            document['status'] = 'applied-readback-verified'
            durable_json(path, document)
            finished(path, document)
        except BaseException:
            # Include an uncertain SET in recovery even if its ACK was lost.
            try:
                if self.io.device_serial() != self.snapshot.serial:
                    raise ProtocolError('Device identity changed before setting rollback')
                self.io._exchange(Command(category, setter, before))
                if self.read(category, getter, query) != before:
                    raise ProtocolError('Setting rollback readback mismatch')
            except BaseException as error:
                raise ProtocolError(f'Setting recovery required: {path}') from error
            try:
                document['status'] = 'rolled-back-readback-verified'
                durable_json(path, document)
                finished(path, document)
            except OSError:
                pass  # The prepared journal already holds every original byte.
            raise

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
        from .power_controls import PowerTransaction
        path = self.state / f'power-{uuid4().hex}.json'
        return PowerTransaction(self.io, path, self.snapshot.serial, mode=3, owner=SERVICE).apply(draft)

    def apply_extras(self, draft):
        """Apply journaled HyperScroll Pro and optical sensor changes in driver mode."""
        from .hardware_extras import ExtrasTransaction
        path = self.state / f'extras-{uuid4().hex}.json'
        return ExtrasTransaction(self.io, path, self.snapshot.serial, mode=3, owner=SERVICE).apply(draft)

    def require_writable(self):
        if self.io.product == 0xE7:
            raise ProtocolError('Wired DPI and polling writes still need hardware validation')

    def transaction(self, plan):
        path = self.state / f'settings-{uuid4().hex}.json'
        return SettingsTransaction(self.io, path, self.snapshot.serial, self.snapshot.active, mode=3,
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
            query_stage = bytes((1, 0))
            before = self.read(0x15, 0x80, query_stage)
            if len(before) != 2 or not 1 <= before[1] <= 6:
                raise ProtocolError('Unrecognized HyperScroll active stage response')
            count = getattr(self, '_scroll_stage_count', None)
            if count is None:
                try:
                    info = self.io._exchange(Command(0x15, 0x87, bytes((before[0],)) + bytes(8)))
                    count = info[2] if len(info) >= 4 and 1 <= info[2] <= 6 else 6
                except DeviceUnavailable:
                    raise
                except (OSError, ProtocolError):
                    count = 6
                self._scroll_stage_count = count
            limit = max(count, before[1])
            step = 1 if target == 'scroll_stage_up' else -1
            nxt = ((before[1] - 1 + step) % limit) + 1
            self.write_checked(0x15, 0x00, 0x80, before, bytes((before[0], nxt)), query_stage)
            return
        if target != 'wheel_mode_cycle':
            raise ProtocolError('Unsupported native control')
        self.require_writable()
        query = bytes((1, 0))
        before = self.read(2, 0xB0, query)
        mode = decode_wheel_mode(before)
        self.write_checked(2, 0x30, 0xB0, before, bytes((1, (mode + 1) % 3)), query)


def restore_setting(io, path, document):
    signature = (document.get('category'), document.get('setter'), document.get('getter'))
    if signature not in {(4, 6, 0x86), (2, 0x30, 0xB0), (0x15, 0x00, 0x80)}:
        raise ProtocolError('Unsupported device-setting recovery')
    if document.get('serial') != io.device_serial() or document.get('product') != io.product:
        raise ProtocolError('Setting journal belongs to another mouse')
    try:
        before, query = bytes.fromhex(document['before']), bytes.fromhex(document['query'])
    except (KeyError, TypeError, ValueError) as error:
        raise ProtocolError('Malformed device-setting recovery values') from error
    if signature[0] == 4:
        Stages.decode(before, io.product)
        if query != b'\1' + bytes(37):
            raise ProtocolError('Invalid DPI recovery table')
    elif signature[0] == 0x15:
        if io.product not in (0xE7, 0xE8) or query != b'\1\0' or len(before) != 2 or not 1 <= before[1] <= 6:
            raise ProtocolError('Invalid HyperScroll stage recovery')
    elif io.product not in (0xE7, 0xE8) or query != b'\1\0' or before not in (b'\1\0', b'\1\1', b'\1\2'):
        raise ProtocolError('Invalid wheel-mode recovery')
    category, setter, getter = signature
    document['status'] = 'restore-required'
    durable_json(path, document)
    io._exchange(Command(category, setter, before))
    readback = (io._exchange if (category, getter) == (0x15, 0x80) else io.execute)(Command(category, getter, query))
    if readback != before:
        raise ProtocolError('Setting restore readback mismatch')
    document['status'] = 'restored-readback-verified'
    durable_json(path, document)
    finished(path, document)
    return document
