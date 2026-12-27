"""A V3 with macros in its memory: the stand-in, saves to it in every stage, and the macros they use."""

import json
from pathlib import Path
from types import SimpleNamespace

from evdev import ecodes

from gillete import (native_cleanup as cleanup, native_profile_review as review, native_profile_transaction as tx, native_state,
                     stored_native as native)
from gillete.bindings import Location
from gillete.compile_onboard import CONTROL_IDS, encode_action
from gillete.lab import native_macro_observer as observer, native_profile_probe as probe
from gillete.model import Action, Layers, MODELS, Profile, Step
from gillete.mouse_snapshot import Snapshot
from gillete.protocol import checksum, Command, DeviceUnavailable
from mouse_helpers import DpiMouse


def response(command, payload, status=2):
    frame = bytearray(command.encode())
    frame[0] = status
    frame[5] = len(payload)
    frame[8:8 + len(payload)] = payload
    frame[88] = checksum(frame)
    return bytes(frame)


def library(tmp_path, both=False):
    mouse = MacroMouse()
    mouse.firmware = b'\1\1'
    first = tmp_path / 'native-first/profile.json'
    mouse.journal = first
    tx.apply(mouse, tx.prepare(mouse, profile()), first)
    source = profile()
    controls = ('side_11', 'side_12') if both else ('side_12',)
    for control in controls:
        source.common.normal[control] = Action('macro', steps=(Step('down', 'KEY_A'),
                                                             Step('wait', milliseconds=80), Step('up', 'KEY_A')))
    second = tmp_path / 'native-second/profile.json'
    mouse.journal = second
    tx.apply(mouse, tx.prepare(mouse, source), second)
    mouse.journal = tmp_path / 'native-cleanup-test/cleanup.json'
    return mouse, cleanup.prepare(mouse, tmp_path)


def row(prepared, identifier):
    return next(r for r in prepared['rows'] if r['id'] == identifier)


def event(value, stamp, code=ecodes.KEY_F24, kind=ecodes.EV_KEY):
    return SimpleNamespace(type=kind, code=code, value=value, timestamp=lambda: stamp)


def observed_macro(monkeypatch, events):
    clock = [10.]
    source = SimpleNamespace(fd=123, read=lambda: events)
    watcher = observer.Observer(SimpleNamespace(interfaces=[]))
    watcher.sources = [source]
    monkeypatch.setattr(observer.time, 'monotonic', lambda: clock[0])
    def readable(*_):
        clock[0] += .2
        return [source], [], []
    monkeypatch.setattr(observer.select, 'select', readable)
    return watcher, clock


class MacroMouse(DpiMouse):
    def __init__(self):
        super().__init__(0xE8)
        self.assigned = (1,)
        self.controls += (0xFE,)  # Unknown controls must also be checked for references.
        self.functions, self.flags, self.macros = {}, {}, {}
        self.fail_write = None
        self.ignore = set()
        self.journal: Path | None = None
        self.catalog_extra = False

    def read_binding_record(self, bank, control, layer):
        self.device_serial()
        requested = bank
        bank = bank or self.active
        function = self.functions.get((bank, control, layer), bytes.fromhex('05020000000000'))
        return bytes((requested, control, self.flags.get((bank, control), 0))) + function

    def read_binding(self, bank, control, layer):
        return self.read_binding_record(bank, control, layer)[3:]

    def write_binding(self, bank, control, layer, function):
        command = Command(2, 12, bytes((bank, control, layer)) + function)
        self.writes.append(command)
        if len(self.writes) not in self.ignore:
            self.functions[bank, control, layer] = function
            self.flags[bank, control] = layer
        self.fail()

    def fail(self):
        if len(self.writes) == self.fail_write:
            raise DeviceUnavailable('SET applied but ACK lost')

    def execute(self, command):
        if command.category != 6:
            raw = super().execute(command)
            # A bank-zero response echoes requested bank zero, not active bank.
            return command.payload[:2] + raw[2:] if (command.category, command.operation) == (2, 0x8C) else raw
        self.device_serial()
        self.reads.append(command)
        op, data = command.operation, command.payload
        ids = sorted(self.macros) + ([30000] if self.catalog_extra else [])
        if op == 0x8E:
            return (128).to_bytes(2, 'big') + (307200).to_bytes(4, 'big') + (307200 - 512 * len(ids)).to_bytes(4, 'big') + bytes(4)
        if op == 0x80: return len(ids).to_bytes(2, 'big')
        if op == 0x8B:
            start = int.from_bytes(data[:2], 'big')
            return data[:2] + bytes(2) + b''.join(v.to_bytes(2, 'big') for v in ids[start:start + (len(data) - 4) // 2])
        entry = self.macros[int.from_bytes(data[:2], 'big')]
        if op == 0x88: return data[:2] + len(entry['data']).to_bytes(4, 'big')
        if op == 0x89:
            offset = int.from_bytes(data[2:6], 'big')
            return data[:7] + bytes(entry['data'][offset:offset + data[6]])
        if op == 0x8C:
            offset = int.from_bytes(data[2:4], 'big')
            return data[:4] + b'\0\xfa' + bytes(entry['metadata'][offset:offset + len(data) - 6])
        raise AssertionError('Unexpected macro read')

    def _exchange(self, command):
        assert command.category == 6
        if command.operation >= 0x80:
            # Getter-only adapters submit queries through the framed exchange.
            return self.execute(command)
        if self.journal:
            assert self.journal.exists() and json.loads(self.journal.read_text())['status'] != 'prepared-read-only'
        self.writes.append(command)
        op, data = command.operation, command.payload
        identifier = int.from_bytes(data[:2], 'big')
        if len(self.writes) not in self.ignore:
            if op == 8:
                assert identifier not in self.macros
                self.macros[identifier] = {'metadata': bytearray(250), 'data': bytearray(int.from_bytes(data[2:], 'big'))}
            elif op in (9, 12):
                offset = int.from_bytes(data[2:6] if op == 9 else data[2:4], 'big')
                payload = data[7:] if op == 9 else data[6:]
                self.macros[identifier]['data' if op == 9 else 'metadata'][offset:offset + len(payload)] = payload
            elif op == 3:
                # The macro must never be deleted while any bank references it.
                assert not native_state.references(native_state.snapshot(self), identifier)
                self.macros.pop(identifier)
            else: raise AssertionError('Unexpected macro setter')
        self.fail()
        return None


def first_save(tmp_path):
    mouse, prepared = transaction(tmp_path)
    first = tx.apply(mouse, prepared, mouse.journal)
    return mouse, first


def second_save(mouse, tmp_path, changed=False):
    source = profile()
    if changed:
        source.common.normal['side_12'] = Action('macro', steps=(Step('down', 'KEY_F22'),
                                                  Step('wait', milliseconds=80), Step('up', 'KEY_F22')))
    prepared = tx.prepare(mouse, source)
    path = tmp_path / 'second/profile.json'
    mouse.journal = path
    return prepared, path


def prepared_mouse():
    mouse = MacroMouse()
    for layer in (0, 1): mouse.functions[1, 0x39, layer] = bytes.fromhex('0c013900000000')
    return mouse, probe.tx.prepare(mouse, probe.test_profile())


def inputs():
    mouse, prepared = prepared_mouse()
    before = prepared['before']
    snapshot = Snapshot(0xE8, MODELS[1], before['serial'], 1, (1,), 1, set(before['controls']),
        {Location(e['bank'], e['control'], e['layer']): bytes.fromhex(e['raw']) for e in before['records'] if e['bank'] == 1},
        before['settings'], {'firmware': before['firmware']})
    device = SimpleNamespace(product_id=0xE8, model=MODELS[1])
    return mouse, prepared, snapshot, device


def fixture():
    mouse, prepared, _snapshot, device = inputs()
    mouse.firmware = b'\1\1'
    source = Profile.parse(prepared['profile'])
    for control in ('side_11', 'side_12'):
        source.common.shifted[control] = Action('macro', steps=(Step('down', 'KEY_A'),
                                         Step('wait', milliseconds=80), Step('up', 'KEY_A')))
    return mouse, review.tx.prepare(mouse, source), device


def profile():
    def macro(key):
        return Action('macro', steps=(Step('down', key), Step('wait', milliseconds=80), Step('up', key)))
    return Profile('native-game', 'Native game', Layers(normal={'side_11': macro('KEY_F23'),
        'side_12': macro('KEY_F24'), 'ring_finger': Action('hypershift', playback='held')}))


def transaction(tmp_path, mouse=None):
    mouse = mouse or MacroMouse()
    prepared = tx.prepare(mouse, profile())
    mouse.journal = tmp_path / 'profile.json'
    return mouse, prepared


BODY = bytes.fromhex('017311500273')


def stored_macro():
    mouse = MacroMouse()
    for control in CONTROL_IDS[MODELS[1]].values():
        for layer in (0, 1):
            mouse.functions[1, control, layer] = encode_action(Action('keys', keys=('KEY_1',)), MODELS[1])
    mouse.functions[1, 0x4B, 0] = mouse.functions[1, 0x4A, 1] = bytes.fromhex('03030007010000')
    mouse.macros[7] = {'data': bytearray(BODY), 'metadata': bytearray(250)}
    # The real adapter submits queries via the transport's framed exchange.
    # This simulated mouse ordinarily uses that method for setters only.
    mouse._exchange = mouse.execute
    records = {Location(1, c, l): mouse.read_binding_record(1, c, l)
               for c in CONTROL_IDS[MODELS[1]].values() for l in (0, 1)}
    snapshot = Snapshot(0xE8, MODELS[1], mouse.serial, 1, (1,), 1,
                        set(mouse.controls), records, {}, {'firmware': '0101'})
    return mouse, snapshot


# Exact keyboard event shapes used in the accepted combined native experiment:
# Ctrl down;20; K down;40; K up;20; Ctrl up;80; M down;40; M up.
CHORD = bytes.fromhex('01e01114010e1128020e111402e01150011011280210')
# F24 down;40; F24 up;150. The delay belongs to every iteration, including last.
COUNTED = bytes.fromhex('0173112802731196')
ONCE = bytes.fromhex('017311280273')


def combined():
    mouse, snapshot = stored_macro()
    mouse.macros.clear()
    for control, layer, identifier, count, body in (
            (0x4B,0,7,1,CHORD), (0x4B,1,8,3,COUNTED),
            (0x4A,0,9,1,ONCE), (0x4A,1,9,1,ONCE)):
        mouse.macros[identifier] = {'data':bytearray(body),'metadata':bytearray(250)}
        mouse.functions[1,control,layer] = bytes((3,3,0,identifier,count,0,0))
        snapshot.records[Location(1,control,layer)] = mouse.read_binding_record(1,control,layer)
    snapshot.native_macros = native.read(mouse,snapshot)
    return mouse,snapshot
