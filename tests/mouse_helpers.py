"""Stand-ins for a mouse on the level of its commands: registers that answer as the recorded mice did, and what was read from them."""

import json
from pathlib import Path
from types import SimpleNamespace

from gillete import hardware, wired_routes as routes
from gillete.bindings import Location
from gillete.compile_onboard import CONTROL_IDS, encode_action
from gillete.devices import Device, PRODUCTS
from gillete.lab.validation_plan import controls, RETIRED_V2_MACROS
from gillete.model import Action, Layers, MODELS, Profile
from gillete.mouse_snapshot import Snapshot
from gillete.protocol import Command, DeviceStatusError, DeviceUnavailable, ProtocolError
from gillete.settings import SPECS, Stages


class DpiMouse:
    """Independent, aliased or unresponsive storage; never opens real hardware."""
    def __init__(self, product=0xB4, *, alias=False):
        self.product, self.alias = product, alias
        self.serial, self.mode, self.firmware = 'dpi-test', bytes(2), b'\1\2'
        self.assigned, self.active = ((1,) if product == 0xB4 else (1, 3)), 1
        self.controls = tuple(CONTROL_IDS[PRODUCTS[product][0]].values())
        self.values = {'stages': bytes.fromhex('0101020104b004b0aabb0203200320ccdd') + bytes(21),
                       'dpi': bytes.fromhex('01070807080000'), 'polling': b'\1'}
        self.zero = b'\0' + self.values['dpi'][1:]
        self.writes, self.reads = [], []
        self.binding_change, self.reply_flag = False, 0
        self.fail_at, self.sleep_after_write, self.ignore_setters = set(), False, False
        self.awake = True

    def __enter__(self): return self
    def __exit__(self, *_): pass
    def device_serial(self):
        if not self.awake: raise DeviceUnavailable('Mouse unavailable')
        return self.serial
    def require_normal_mode(self):
        self.device_serial()
        if self.mode != bytes(2): raise ProtocolError('Normal mode required')

    def read_binding_record(self, bank, control, layer):
        function = bytes.fromhex('05020000000000')  # Opaque old macro references stay raw.
        if self.binding_change and bank == self.assigned[-1]:
            function = bytes.fromhex('0202001e000000')
        return bytes((bank, control, self.reply_flag)) + function

    def execute(self, command):
        self.device_serial()
        self.reads.append(command)
        pair, data = (command.category, command.operation), command.payload
        if pair == (0, 0x84): return self.mode
        if pair == (0, 0x81): return self.firmware
        if pair == (5, 0x80): return bytes((len(self.assigned),))
        if pair == (5, 0x81): return bytes((1 if self.product == 0xB4 else 5, *self.assigned))
        if pair == (5, 0x84): return bytes((self.active,))
        if pair == (2, 0x84): return bytes((len(self.controls), *self.controls))[:len(data)]
        if pair == (2, 0x8C): return self.read_binding_record(*data[:3])
        if pair == (4, 0x85):
            assert data in (bytes(7), b'\1' + bytes(6))
            return self.zero if data[0] == 0 else self.values['dpi']
        for name, (category, _, getter, payload) in SPECS.items():
            if pair == (category, getter):
                assert data == payload
                return self.values[name]
        raise AssertionError('Unexpected query')

    def _exchange(self, command):
        self.device_serial()
        self.writes.append(command)
        pair, raw = (command.category, command.operation), command.payload
        assert pair in {(4, 5), (4, 6), (0, 5)}, 'No mode, profile or binding setters allowed'
        if not self.ignore_setters:
            if pair == (4, 5):
                assert len(raw) == 7 and raw[0] in (0, 1)
                if raw[0] == 0: self.zero = raw
                else: self.values['dpi'] = raw
                if self.alias:
                    self.zero, self.values['dpi'] = b'\0' + raw[1:], b'\1' + raw[1:]
            elif pair == (4, 6):
                self.values['stages'] = raw
                stage = Stages.decode(raw, self.product)
                self.values['dpi'] = b'\1' + b''.join(v.to_bytes(2, 'big') for v in stage.values[stage.active - 1]) + bytes(2)
            else:
                self.values['polling'] = raw
        if self.sleep_after_write:
            self.awake = False
        if len(self.writes) in self.fail_at:
            raise DeviceUnavailable('ACK lost after applying setter')


class ModeDevice:
    product = 0xE8

    def __init__(self):
        self.current = b'\0\0'
        self.serial = 'test-mouse'
        self.fail_ack = False
        self.writes = []

    def device_serial(self): return self.serial
    def execute(self, command):
        assert (command.category, command.operation) == (0, 0x84)
        return self.current

    def _exchange(self, command):
        assert (command.category, command.operation) == (0, 4)
        self.current = command.payload
        self.writes.append(command.payload)
        if self.fail_ack:
            self.fail_ack = False
            raise TimeoutError('Lost acknowledgment')


def snapshot(model):
    records = {Location(1, c, l): bytes((1, c, 0)) + encode_action(Action('keys', keys=('KEY_1',)), model)
               for c in CONTROL_IDS[model].values() for l in (0, 1)}
    def put(control, shifted, function):
        where = Location(1, CONTROL_IDS[model][control], int(shifted))
        records[where] = bytes((1, where.control, 1)) + function
    for shifted in (False, True):
        put('left_click', shifted, encode_action(Action('keys', keys=('BTN_LEFT',)), model))
        put(controls(model)[0], shifted, encode_action(Action('hypershift', playback='held'), model))
        put('dpi_down', shifted, encode_action(Action('dpi', target='down'), model))
    if model == MODELS[0]:
        for control in RETIRED_V2_MACROS:
            put(control, True, bytes.fromhex('05020000000000'))
        for control, shifted, value in (('wheel_tilt_left', False, '0d04004b008e00'),
                                       ('wheel_tilt_right', False, '0d04004e008e00'),
                                       ('left_click', True, '0e0301008e0000'),
                                       ('side_7', True, '0d04001c008e00')):
            put(control, shifted, bytes.fromhex(value))
    else:
        put('profile_button', False, encode_action(Action('device', target='onboard_profile_cycle'), model))
    return Snapshot(0xB4 if model == MODELS[0] else 0xE8, model, 'private-test-identity', 1, (1,), 1,
                    set(CONTROL_IDS[model].values()), records, {'dpi': '01', 'stages': '02', 'polling': '01'})


class BindingMouse:
    product = 0xB4

    def __init__(self):
        self.values = {Location(1, control, layer): bytes.fromhex('0202001e000000')
                       for control in CONTROL_IDS[MODELS[0]].values() for layer in (0, 1)}
        self.flags = {control: 1 for control in CONTROL_IDS[MODELS[0]].values()}
        self.serial = 'test-mouse'
        self.writes = []

    def __enter__(self): return self
    def __exit__(self, *_): pass
    def require_normal_mode(self): pass
    def device_serial(self): return self.serial

    def execute(self, command):
        pair = command.category, command.operation
        if pair == (5, 0x80): return b'\x01'
        if pair == (5, 0x81): return b'\x01\x01'
        if pair == (2, 0x84): return bytes([21, *CONTROL_IDS[MODELS[0]].values()])
        if pair == (0, 0x85): return b'\x01'
        if pair == (0, 0x81): return b'\1\2'
        if pair == (7, 0x80): return b'\0\x80'
        if pair == (4, 0x85): return bytes.fromhex('01032003200000')
        if pair == (4, 0x86): return bytes.fromhex('01010101032003200000') + bytes(28)
        raise AssertionError('Unexpected device command')

    def read_binding_record(self, bank, control, layer):
        return bytes((bank, control, self.flags[control])) + self.read_binding(bank, control, layer)

    def read_binding(self, bank, control, layer):
        return self.values[Location(bank, control, layer)]

    def write_binding(self, bank, control, layer, function):
        self.values[Location(bank, control, layer)] = function
        self.flags[control] = layer
        self.writes.append((bank, control, layer, function))


def saved_mouse(monkeypatch):
    mouse = BindingMouse()
    monkeypatch.setattr(hardware, 'transport', lambda _: mouse)
    device = Device(MODELS[0], 'Test Naga', '2.4 GHz', mouse.product, '/test', '')
    profile = Profile('p', 'P', Layers(normal={'side_12': Action('keys', keys=('KEY_F24',))}))
    return mouse, device, profile


def write_journal(path, mtime=None, **fields):
    import os
    from gillete.durable import durable_json
    durable_json(path, {'version': 1, **fields})
    if mtime is not None:
        os.utime(path, ns=(mtime, mtime))
    return path


def interrupted_fixture(directory):
    """Every managed layout at each persisted state; returns (owned lease, expected scan)."""
    from gillete import journals
    expected = {}
    def add(name, listed, step=None, **fields):
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        write_journal(path, **fields)
        if listed:
            expected[str(path)] = (fields.get('kind') or 'button-bindings', fields['status'], step)
    for status, listed in (('prepared', True), ('driver-mode-active', True), ('normal-mode-restored', False)):
        add(f'mode-{status}.json', listed, journals.MODE_STEP, kind='driver-mode', status=status,
            product=0xE8, serial='unit', before='0000', owner='service')
    owned = directory / 'mode-owned.json'
    write_journal(owned, kind='driver-mode', status='driver-mode-active', product=0xE8, owner='service')
    recover = 'gillete recover --product e8'
    for status, listed in (('prepared', True), ('restore-required', True), ('recovery-required', True),
                           ('applied-readback-verified', False), ('rolled-back-readback-verified', False),
                           ('restored-readback-verified', False), ('slot-backup', False)):
        add(f'20261205T000000Z-{status}.json', listed, recover, status=status, product=0xE8, serial='unit', entries=[])
        for kind in ('device-settings', 'device-setting'):
            if status != 'slot-backup':
                add(f'{kind}-{status}.json', listed, recover, kind=kind, status=status, product=0xE8, serial='unit')
    for status, listed in (('armed', True), ('allocating-3', True), ('uploading-3-events-72', True),
                           ('saving-profile-bindings', True), ('deleting-owned-unreferenced-asset', True),
                           ('recovery-required', True), ('saved-readback-verified', False),
                           ('failed-restored', False), ('restored-readback-verified', False),
                           ('affected-bindings-restored', False)):
        add(f'native-{status}/profile.json', listed, journals.NATIVE_STEP, version=2,
            kind='native-macro-profile-transaction', status=status)
    for status, listed in (('armed', True), ('deleting-managed-macro', True), ('cleanup-incomplete', True),
                           ('cleanup-readback-verified', False)):
        add(f'native-cleanup-{status}/cleanup.json', listed, journals.CLEANUP_STEP,
            kind='native-managed-macro-cleanup', status=status)
    # Native children are covered by their parent, not listed on their own.
    add('native-armed/profile-bindings.json', False, status='restore-required', product=0xE8, entries=[])
    return owned, expected


# Physical V2 read: scalar1800 and selected stage1=1200 differ intentionally.
V2_STAGES = bytes.fromhex('0101050104b004b000000203e803e800000304b004b000000406400640000005070807080000')


class RegisterMouse:
    product = 0xB4
    serial = 'settings-test'
    mode = 0
    active = 1

    def __init__(self):
        self.values = {'stages': V2_STAGES, 'dpi': bytes.fromhex('01070807080000'), 'polling': b'\1'}
        self.writes = []
        self.fail_at = None

    def device_serial(self): return self.serial

    def execute(self, command):
        if (command.category, command.operation) == (0, 0x84): return bytes((self.mode, 0))
        if (command.category, command.operation) == (5, 0x84): return bytes((self.active,))
        for name, (category, _, getter, query) in SPECS.items():
            if (command.category, command.operation) == (category, getter):
                assert command.payload == query  # storage1, never profile2..5
                return self.values[name]
        raise AssertionError('Unexpected command')

    def _exchange(self, command):
        for name, (category, setter, _, _) in SPECS.items():
            if (command.category, command.operation) == (category, setter):
                self.writes.append(name)
                self.values[name] = command.payload
                if name == 'stages':
                    stage = Stages.decode(command.payload, self.product)
                    x, y = stage.values[stage.active - 1]
                    self.values['dpi'] = b'\1' + x.to_bytes(2, 'big') + y.to_bytes(2, 'big') + bytes(2)
                if len(self.writes) == self.fail_at:
                    raise TimeoutError('SET applied but ACK lost')
                return
        raise AssertionError('Unexpected setter, including button programming')


def settings_state(mouse):
    return SimpleNamespace(product=mouse.product, serial=mouse.serial, active=mouse.active,
                           settings={k: v.hex() for k, v in mouse.values.items()})


WIRED_FIXTURE = json.loads((Path(__file__).parent / 'fixtures/naga_v3_descriptors.json').read_text())


def fake_sysfs(tmp_path):
    sysfs = tmp_path / 'sys'
    usb = sysfs / 'devices/usb1/1-2'
    usb.mkdir(parents=True)
    (usb / 'idVendor').write_text('1532\n')
    (usb / 'idProduct').write_text('00e7\n')
    (usb / 'busnum').write_text('1\n')
    (usb / 'devnum').write_text('23\n')
    interfaces = []
    # USB listing order differs from bInterfaceNumber order on this product.
    for number in ('00', '02', '01', '03'):
        interface = usb / f'1-2:1.{int(number)}'
        hid = interface / f'0003:1532:00E7.000{number}'
        hid.mkdir(parents=True)
        (interface / 'bInterfaceNumber').write_text(number)
        (interface / 'driver').symlink_to(sysfs / 'bus/usb/drivers/usbhid')
        (hid / 'driver').symlink_to(sysfs / 'bus/hid/drivers/razermouse')
        (hid / 'report_descriptor').write_bytes(bytes.fromhex(WIRED_FIXTURE['products']['00e7'][number]))
        node = f'hidraw{int(number) + 10}'
        entry = sysfs / 'class/hidraw' / node
        entry.mkdir(parents=True)
        (entry / 'device').symlink_to(hid)
        interfaces.append({'kind': 'hidraw', 'number': number, 'path': f'/dev/{node}'})
    device = Device(MODELS[1], 'Naga V3 Pro', 'USB wired', 0xE7, str(usb), '', interfaces)
    return sysfs, device


class WiredMouse(routes.WiredQueryHID):
    def __init__(self, *, fail_first=None, mode=bytes(2), drift=False, preflight_error=False, verification_error=False):
        super().__init__('/dev/hidraw-test')
        self.fail_first, self.mode, self.drift = fail_first, mode, drift
        self.preflight_error, self.verification_error = preflight_error, verification_error
        self.commands, self.mode_queries = [], 0
        self.writes: list[Command] = []
        self.lose_ack = False  # The next setting arrives, its reply does not.
        known = set(CONTROL_IDS[MODELS[1]].values())
        self.controls = sorted(known | set(sorted(set(range(1, 256)) - known)[:8]))

    def __enter__(self): return self
    def __exit__(self, *_): pass

    def _exchange(self, command):
        self.commands.append(command)
        if self.fail_first and len(self.commands) == 1:
            raise self.fail_first
        pair, data = (command.category, command.operation), command.payload
        if pair == (0, 0x81): return bytes.fromhex('01010000')
        if pair == (0, 0x84):
            self.mode_queries += 1
            if self.verification_error and self.mode_queries == 3: raise DeviceUnavailable('Unplugged')
            return self.mode
        if pair == (0, 0x85): return b'\1'
        if pair == (7, 0x80): return bytes((0, 204))
        if pair == (0, 0x82): return b'wired-test' + bytes(12)
        if pair == (5, 0x80):
            if self.preflight_error: raise DeviceStatusError(3)
            return b'\1'
        if pair == (5, 0x81): return b'\5\1'
        if pair == (5, 0x84): return b'\1'
        if pair == (2, 0x84): return bytes((len(self.controls), *self.controls))[:len(data)]
        if pair == (2, 0x8C):
            function = bytes.fromhex('05020000000000')
            if self.drift and self.mode_queries == 3: function = bytes.fromhex('0202001e000000')
            return data[:2] + b'\1' + function
        if pair == (4, 0x85): return bytes.fromhex('01032003200000')
        if pair == (4, 0x86): return bytes.fromhex('01010101032003200000') + bytes(28)
        raise AssertionError('Unexpected read or any setter')
