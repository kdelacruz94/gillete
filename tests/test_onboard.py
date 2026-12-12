import json

import pytest

from gillete.onboard import Location, Programmer
from gillete.protocol import ProtocolError


class Mouse:
    product = 0xB4
    def __init__(self):
        self.values = {Location(1, b, l): bytes((2, 2, 0, b, 0, 0, 0)) for b in (0x40, 0x41) for l in (0, 1)}
        self.writes = []
        self.fail_after_write = None
        self.disconnected = False
        self.serial = "unique-test-mouse"

    def device_serial(self):
        if self.disconnected:
            raise OSError("Disconnected")
        return self.serial

    def require_normal_mode(self):
        pass

    def read_binding(self, bank, button, layer):
        if self.disconnected:
            raise OSError("Disconnected")
        return self.values[Location(bank, button, layer)]

    def write_binding(self, bank, button, layer, value):
        if self.disconnected:
            raise OSError("Disconnected")
        where = Location(bank, button, layer)
        self.values[where] = value
        self.writes.append((where, value))
        if len(self.writes) == self.fail_after_write:
            raise TimeoutError("SET reached device but acknowledgment was lost")


def make(tmp_path):
    mouse = Mouse()
    programmer = Programmer(mouse, tmp_path / "journal.json", mouse.serial, {0x40, 0x41})
    return mouse, programmer


def test_shifted_change_journals_normal_companion_and_restores_in_correct_order(tmp_path):
    mouse, p = make(tmp_path)
    original = dict(mouse.values)
    shifted = Location(1, 0x40, 1)
    result = p.apply({shifted: bytes.fromhex("02020004000000")})
    assert result["status"] == "applied-readback-verified"
    assert result["power_cycle_verified"] is False
    assert [w.layer for w, _ in mouse.writes] == [1, 0]
    assert p.path.stat().st_mode & 0o777 == 0o600
    mouse.writes.clear()
    p.restore()
    assert mouse.values == original
    assert [w.layer for w, _ in mouse.writes] == [1, 0]


def test_acknowledgment_timeout_rolls_back_even_the_uncertain_write(tmp_path):
    mouse, p = make(tmp_path)
    original = dict(mouse.values)
    mouse.fail_after_write = 1
    with pytest.raises(TimeoutError):
        p.apply({Location(1, 0x40, 1): bytes(7)})
    assert mouse.values == original
    assert json.loads(p.path.read_text())["status"] == "rolled-back-readback-verified"


def test_identity_and_existing_journal_prevent_writes(tmp_path):
    mouse, p = make(tmp_path)
    mouse.serial = "different-mouse"
    with pytest.raises(ProtocolError):
        p.apply({Location(1, 0x40, 0): bytes(7)})
    assert mouse.writes == []
    mouse.serial = p.serial
    p.apply({Location(1, 0x40, 0): bytes(7)})
    count = len(mouse.writes)
    with pytest.raises(ProtocolError):
        p.apply({Location(1, 0x41, 0): bytes(7)})
    assert len(mouse.writes) == count


def test_journal_is_durable_before_first_write(tmp_path):
    mouse, p = make(tmp_path)
    write = mouse.write_binding
    def checked(*args):
        saved = json.loads(p.path.read_text())
        assert saved["status"] == "prepared"
        assert saved["entries"][0]["before"] == mouse.values[Location(1, 0x40, 0)].hex()
        write(*args)
    mouse.write_binding = checked
    p.apply({Location(1, 0x40, 0): bytes(7)})


def test_disconnect_retains_recoverable_journal(tmp_path):
    mouse, p = make(tmp_path)
    original = dict(mouse.values)
    write = mouse.write_binding
    def disconnect(*args):
        write(*args)
        mouse.disconnected = True
    mouse.write_binding = disconnect
    with pytest.raises(ProtocolError, match="restore is required"):
        p.apply({Location(1, 0x40, 0): bytes(7)})
    assert json.loads(p.path.read_text())["status"] == "restore-required"
    mouse.disconnected = False
    mouse.write_binding = write
    p.restore()
    assert mouse.values == original


def test_unknown_button_rejected_without_usb_writes(tmp_path):
    mouse, p = make(tmp_path)
    with pytest.raises(ProtocolError):
        p.apply({Location(1, 0xFF, 0): bytes(7)})
    assert mouse.writes == [] and not p.path.exists()


def test_original_reply_flag_one_is_preserved_on_restore(tmp_path):
    mouse, p = make(tmp_path)
    flags = {0x40: 1, 0x41: 1}
    write = mouse.write_binding
    def write_with_flags(bank, control, layer, function):
        write(bank, control, layer, function)
        flags[control] = layer
    def record(bank, control, layer):
        return bytes((bank, control, flags[control])) + mouse.read_binding(bank, control, layer)
    mouse.write_binding = write_with_flags
    mouse.read_binding_record = record
    original = dict(mouse.values)
    p.apply({Location(1, 0x40, 0): bytes(7)})
    assert flags[0x40] == 0
    p.restore()
    assert mouse.values == original and flags == {0x40: 1, 0x41: 1}
    entries = json.loads(p.path.read_text())["entries"]
    assert {e["layer"] for e in entries} == {0, 1}


def test_journal_update_failure_still_rolls_back_hardware(tmp_path, monkeypatch):
    import gillete.onboard as onboard
    mouse, p = make(tmp_path)
    original = dict(mouse.values)
    real_write = onboard.durable_json
    writes = 0
    def disk_full_after_prepare(path, data):
        nonlocal writes
        writes += 1
        if writes > 1:
            raise OSError("Disk full")
        real_write(path, data)
    monkeypatch.setattr(onboard, "durable_json", disk_full_after_prepare)
    with pytest.raises(OSError, match="Disk full"):
        p.apply({Location(1, 0x40, 0): bytes(7)})
    assert mouse.values == original
    assert json.loads(p.path.read_text())["status"] == "prepared"


# Native macro references in plain V3 receiver journals (W-16).

MACRO_BODY = bytes.fromhex('017311500273')


def macro_world():
    from test_native_macro_probe import Mouse as MacroMouse
    world = MacroMouse()
    world.macros[7] = {'data': bytearray(MACRO_BODY), 'metadata': bytearray(b'stored macro'.ljust(250, b'\0'))}
    world.functions[1, 0x4B, 0] = bytes.fromhex('03030007010000')  # side_12 plays macro 7.
    return world


def binding_hid(world):
    """A real, never-opened BindingHID whose framed exchange reaches the fake world."""
    from gillete.hid import BindingHID
    hid = BindingHID('/dev/hidraw-test', 0xE8)
    def exchange(command):
        pair, payload = (command.category, command.operation), command.payload
        if pair == (0, 0x82):
            return world.serial.encode().ljust(22, b'\0')
        if pair == (2, 0x0C):
            world.write_binding(*payload[:3], payload[3:10])
            return payload
        return world.execute(command)
    hid._exchange = exchange
    return hid


def test_plain_save_and_restore_on_binding_hid_fingerprint_macros_through_the_getter_adapter(monkeypatch, tmp_path):
    from contextlib import nullcontext
    from gillete import hardware
    from gillete.compile_onboard import CONTROL_IDS
    from gillete.devices import Device
    from gillete.hid import READ_COMMANDS
    from gillete.macro_reads import request
    from gillete.model import Action, Layers, MODELS, Profile
    allowlist = frozenset(READ_COMMANDS)
    world = macro_world()
    hid = binding_hid(world)
    monkeypatch.setattr(hardware, 'transport', lambda _: nullcontext(hid))
    device = Device(MODELS[1], 'Test Naga', '2.4 GHz', 0xE8, '/test', '')
    records = {Location(1, c, l): hid.read_binding_record(1, c, l)
               for c in CONTROL_IDS[MODELS[1]].values() for l in (0, 1)}
    snapshot = hardware.Snapshot(0xE8, MODELS[1], world.serial, 1, (1,), 1, set(world.controls),
                                 records, {}, {'firmware': '0101'})
    original = dict(world.functions)
    profile = Profile('p', 'P', Layers(normal={'side_12': Action('keys', keys=('KEY_F24',))}))
    journal = tmp_path / 'save.json'
    hardware.apply(device, snapshot, profile, journal)
    saved = json.loads(journal.read_text())
    assert [entry['id'] for entry in saved['macro_dependencies']] == [7]
    assert saved['macro_dependencies'][0]['size'] == len(MACRO_BODY)
    assert world.functions[1, 0x4B, 0] != original[1, 0x4B, 0]
    # The ordinary transport still refuses macro getters; only the adapter sent them.
    assert READ_COMMANDS == allowlist
    with pytest.raises(ProtocolError, match='read-only'):
        hid.execute(request(0x88, (7).to_bytes(2, 'big') + bytes(4)))
    assert any(c.category == 6 and c.operation == 0x89 for c in world.reads)
    hardware.restore(device, journal)
    assert world.functions[1, 0x4B, 0] == original[1, 0x4B, 0]
    assert json.loads(journal.read_text())['status'] == 'restored-readback-verified'
    world.macros[7]['data'][-1] ^= 1
    writes = len(world.writes)
    with pytest.raises(ProtocolError, match='Macro 7 changed since this journal was written'):
        hardware.restore(device, journal)
    assert len(world.writes) == writes


def test_older_plain_journal_referencing_a_macro_without_fingerprints_is_refused(tmp_path):
    from gillete.onboard import durable_json
    world = macro_world()
    path = tmp_path / 'older.json'
    Programmer(world, path, world.serial, set(world.controls)).apply({Location(1, 0x4B, 0): bytes.fromhex('02020073000000')})
    document = json.loads(path.read_text())
    del document['macro_dependencies']  # As written before fingerprints existed.
    durable_json(path, document)
    writes = len(world.writes)
    with pytest.raises(ProtocolError, match='Macro 7 changed since this journal was written'):
        Programmer(world, path, world.serial, set(world.controls)).restore()
    assert len(world.writes) == writes
    assert json.loads(path.read_text())['status'] == 'applied-readback-verified'


def test_absent_macro_reference_must_still_be_absent_at_restore(tmp_path):
    world = macro_world()
    world.macros.clear()  # side_12 points at a macro ID the catalog does not hold.
    path = tmp_path / 'dangling.json'
    programmer = Programmer(world, path, world.serial, set(world.controls))
    programmer.apply({Location(1, 0x4B, 0): bytes.fromhex('02020073000000')})
    assert json.loads(path.read_text())['macro_dependencies'] == [{'id': 7, 'absent': True}]
    world.macros[7] = {'data': bytearray(b'later'), 'metadata': bytearray(250)}
    writes = len(world.writes)
    with pytest.raises(ProtocolError, match='Macro 7 changed'):
        programmer.restore()
    assert len(world.writes) == writes
    world.macros.clear()
    programmer.restore()
    assert world.functions[1, 0x4B, 0] == bytes.fromhex('03030007010000')


def test_macro_references_and_v2_journals_without_a_macro_catalog(tmp_path):
    from gillete.onboard import macro_references
    assert macro_references([bytes.fromhex('03030007010000'), bytes.fromhex('05020000000000'),
                             bytes.fromhex('03038000010000'), bytes.fromhex('0202001e000000')]) == {7}
    mouse, p = make(tmp_path)
    mouse.values[Location(1, 0x40, 0)] = bytes.fromhex('03030007010000')
    p.apply({Location(1, 0x40, 0): bytes(7)})  # The fake V2 has no macro getters at all.
    assert 'macro_dependencies' not in json.loads(p.path.read_text())
    p.restore()
    assert mouse.values[Location(1, 0x40, 0)] == bytes.fromhex('03030007010000')


# Service journal retention and the interrupted-journal list (W-19).

def write_journal(path, mtime=None, **fields):
    import os
    from gillete.onboard import durable_json
    durable_json(path, {'version': 1, **fields})
    if mtime is not None:
        os.utime(path, ns=(mtime, mtime))
    return path


def test_pruning_keeps_ten_finished_service_receipts_every_gui_receipt_and_the_owned_lease(tmp_path):
    from gillete import journals
    gui = [write_journal(tmp_path / f'settings-gui-{i}.json', 1_000 + i, kind='device-settings',
                         status='applied-readback-verified') for i in range(3)]
    service = [write_journal(tmp_path / f'settings-{i:02}.json', 10_000 + i, kind='device-settings',
                             status='applied-readback-verified', owner='service') for i in range(15)]
    lease = write_journal(tmp_path / 'mode-live.json', 1, kind='driver-mode', status='driver-mode-active',
                          owner='service')
    journals.finished(service[-1], json.loads(service[-1].read_text()))
    assert set(tmp_path.glob('*.json')) == set(gui) | set(service[5:]) | {lease}


def test_service_writers_mark_their_journals_before_the_first_write_and_gui_writers_do_not(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from gillete import hardware
    from gillete.device_controls import Controls
    from gillete.driver_mode import ModeLease
    from gillete.settings import SettingsDraft
    from test_driver_mode import ModeDevice
    from test_settings import Mouse as SettingsMouse, snapshot
    device = ModeDevice()
    exchange = device._exchange
    def first_set_after_marker(command):
        assert json.loads(path.read_text())['owner'] == 'service'
        exchange(command)
    device._exchange = first_set_after_marker
    for i in range(12):
        path = tmp_path / f'mode-{i:02}.json'
        with ModeLease(device, path, owner='service'):
            pass
    assert len(list(tmp_path.glob('mode-*.json'))) == 10
    device._exchange = exchange
    unmarked = tmp_path / 'gui' / 'mode-gui.json'
    with ModeLease(device, unmarked):
        pass
    assert 'owner' not in json.loads(unmarked.read_text())
    mouse = SettingsMouse()
    mouse.mode = 3
    Controls(mouse, snapshot(mouse), tmp_path).dpi('up')
    assert json.loads(next(tmp_path.glob('settings-*.json')).read_text())['owner'] == 'service'
    mouse.mode = 0
    inspected = snapshot(mouse)
    inspected.bank, inspected.model = 1, 'naga_v2_hyperspeed'
    monkeypatch.setattr(hardware, 'transport', lambda _: nullcontext(mouse))
    saved = tmp_path / 'gui' / 'settings.json'
    hardware.apply_settings(SimpleNamespace(model=inspected.model), inspected, SettingsDraft(polling=500), saved)
    assert 'owner' not in json.loads(saved.read_text())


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


@pytest.mark.parametrize('child_status', ['restore-required', 'restored-readback-verified'])
def test_legacy_native_undo_with_an_unfinished_parent_is_listed_once(tmp_path, child_status):
    from gillete.journals import scan_interrupted
    directory = tmp_path / 'native-older'
    directory.mkdir()
    path = directory / 'profile.json'
    write_journal(path, version=2, kind='native-macro-profile-transaction', status='saved-readback-verified')
    write_journal(directory / 'profile-binding-recovery.json', status=child_status, product=0xE8, entries=[])
    found = scan_interrupted(tmp_path)
    assert [(entry['path'], entry['status']) for entry in found] == [(str(path), 'recovery-required')]
    write_journal(path, version=2, kind='native-macro-profile-transaction', status='affected-bindings-restored')
    assert not scan_interrupted(tmp_path)


def test_interrupted_scan_lists_each_non_terminal_journal_with_its_kinds_next_step(tmp_path):
    from gillete.journals import scan_interrupted
    owned, expected = interrupted_fixture(tmp_path)
    found = scan_interrupted(tmp_path, {str(owned)})
    assert {e['path']: (e['kind'], e['status']) for e in found} == {p: v[:2] for p, v in expected.items()}
    for entry in found:
        assert expected[entry['path']][2] in entry['next_step']
    assert str(owned) in {e['path'] for e in scan_interrupted(tmp_path, set())}


def test_diagnostics_page_lists_interrupted_journals_without_the_service_owned_lease(tmp_path, monkeypatch):
    import shiboken6
    from PySide6.QtWidgets import QApplication
    from gillete import gui_diagnostics
    QApplication.instance() or QApplication([])
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path))
    owned, expected = interrupted_fixture(tmp_path / 'gillete/onboard')
    monkeypatch.setattr(gui_diagnostics, 'discover', lambda: [])
    panel = gui_diagnostics.DiagnosticsPanel()
    try:
        def listed():
            return {panel.journals.item(row, 0).text() for row in range(panel.journals.rowCount())}
        panel.refresh_devices()
        assert listed() == set(expected) | {str(owned)}
        panel.set_service_state({'owned_leases': [str(owned)]})
        assert listed() == set(expected)
    finally:
        shiboken6.delete(panel)


def drop(layer):
    def tamper(document):
        document['entries'] = [e for e in document['entries'] if e['layer'] != layer]
    return tamper


def reply_flag_without_its_shifted_companion(document):
    drop(1)(document)
    document['entries'][0]['reply_flag_before'] = 1


JOURNAL_GUARDS = {
    'another product': (lambda d: d.update(product=0xE8), 'another device or format'),
    'another serial': (lambda d: d.update(serial='another-test-mouse'), 'another device or format'),
    'another format': (lambda d: d.update(version=2), 'another device or format'),
    'oversized': (None, 'Oversized recovery journal'),
    'duplicate location': (lambda d: d['entries'].append(dict(d['entries'][0])), 'Duplicate recovery location'),
    'missing normal companion': (drop(0), 'missing a normal-layer companion'),
    'missing reply companion': (reply_flag_without_its_shifted_companion, 'missing a reply-metadata companion'),
}


@pytest.mark.parametrize('case', JOURNAL_GUARDS)
def test_restore_refuses_a_tampered_journal_before_any_write(tmp_path, case):
    mouse, p = make(tmp_path)
    p.apply({Location(1, 0x40, 1): bytes.fromhex("02020004000000")})
    changed = dict(mouse.values)
    mouse.writes.clear()
    tamper, message = JOURNAL_GUARDS[case]
    document = json.loads(p.path.read_text())
    assert {e['layer'] for e in document['entries']} == {0, 1}
    if tamper is None:
        # Whitespace keeps it valid JSON, so only the size check can refuse it.
        p.path.write_text(json.dumps(document) + ' ' * (1024 * 1024))
    else:
        tamper(document)
        p.path.write_text(json.dumps(document))
    written = p.path.read_bytes()
    with pytest.raises(ProtocolError, match=message):
        p.restore()
    assert mouse.writes == [] and mouse.values == changed
    assert p.path.read_bytes() == written  # Not even marked restore-required.
