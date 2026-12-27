import json
from contextlib import nullcontext

import pytest

from gillete.device_controls import Controls
from gillete.protocol import ProtocolError
from gillete.settings import (SettingsDraft, SettingsTransaction, Stages,
                             encode_stages, plan)
from gillete import journaled_write, recovery
from mouse_helpers import RegisterMouse as Mouse, settings_state as snapshot, V2_STAGES
from session_helpers import idle_mouse


def test_unchanged_settings_preserve_scalar_stage_mismatch_and_do_not_write(tmp_path):
    mouse = Mouse()
    values = Stages.decode(V2_STAGES, mouse.product)
    proposed = plan(snapshot(mouse), SettingsDraft((1800, 1800), values.values, values.active, 1000))
    assert not proposed.changes
    result = SettingsTransaction(mouse, tmp_path / 'save.json', mouse.serial, 1).apply(proposed)
    assert result['status'] == 'unchanged' and not mouse.writes
    assert not (tmp_path / 'save.json').exists()


@pytest.mark.parametrize('stop_at', [1, 2, 3])
def test_interrupted_restore_stays_listed_until_retry_verifies_originals(tmp_path, stop_at):
    from gillete.journals import scan_interrupted
    mouse = Mouse()
    original = dict(mouse.values)
    path = tmp_path / 'settings-test.json'
    transaction = SettingsTransaction(mouse, path, mouse.serial, 1)
    saved = transaction.apply(plan(snapshot(mouse), SettingsDraft(dpi=(800, 900), active=2, polling=500)))
    assert not scan_interrupted(tmp_path)
    mouse.fail_at = len(mouse.writes) + stop_at
    with pytest.raises(TimeoutError):
        transaction.restore(saved)
    assert [entry['path'] for entry in scan_interrupted(tmp_path)] == [str(path)]
    transaction.restore(json.loads(path.read_text()))
    assert mouse.values == original
    assert not scan_interrupted(tmp_path)


DPI = {420: bytes.fromhex('0101a401a40000'), 1200: bytes.fromhex('0104b004b00000'), 1800: bytes.fromhex('01070807080000')}


@pytest.mark.parametrize('since, left', [
    ({}, []),
    ({'dpi': DPI[1200]}, []),  # Writing the table did that: its active stage has 1200 DPI.
    ({'dpi': DPI[420]}, ['dpi']),
    ({'stages': 3, 'dpi': DPI[1200]}, ['dpi', 'stages']),  # A DPI button sets both.
    ({'stages': 3}, ['dpi', 'stages']),  # The current DPI belongs to the table it was set with.
    ({'polling': b'\x08'}, ['polling'])])
def test_an_interrupted_change_is_undone_around_what_was_set_since(tmp_path, since, left):
    mouse = Mouse()
    original = dict(mouse.values)
    path = tmp_path / 'settings-test.json'
    transaction = SettingsTransaction(mouse, path, mouse.serial, 1)
    document = transaction.apply(plan(snapshot(mouse), SettingsDraft(dpi=(800, 900), active=2, polling=500)))
    document['status'] = 'restore-required'
    if 'stages' in since:
        table = Stages.decode(original['stages'], mouse.product)
        since = {**since, 'stages': encode_stages(original['stages'], table.values, since['stages'], mouse.product)}
    if since == {'dpi': DPI[1200]}:
        mouse.values['stages'] = original['stages']
    mouse.values.update(since)
    now = dict(mouse.values)
    result = transaction.restore(document)
    assert result['status'] == 'restored-readback-verified' and result['changed_since'] == left
    assert mouse.values == {**original, **{name: now[name] for name in left}}


def test_table_edit_preserves_opaque_bytes_and_independent_scalar(tmp_path):
    mouse = Mouse()
    raw = bytearray(V2_STAGES)
    raw[8:10] = b'\xaa\xbb'
    mouse.values['stages'] = bytes(raw)
    original = dict(mouse.values)
    proposed = plan(snapshot(mouse), SettingsDraft(stages=((1300, 1400),)))
    assert proposed.after['stages'][8:10] == b'\xaa\xbb'
    assert proposed.after['stages'][10:] == original['stages'][10:]
    path = tmp_path / 'save.json'
    transaction = SettingsTransaction(mouse, path, mouse.serial, 1)
    document = transaction.apply(proposed)
    assert mouse.values['dpi'] == original['dpi']
    assert mouse.writes == ['stages', 'dpi']
    transaction.restore(document)
    assert mouse.values == original


@pytest.mark.parametrize('lost_ack', [1, 2, 3])
def test_partial_bundle_and_uncertain_ack_restore_all_original_values(tmp_path, lost_ack):
    mouse = Mouse()
    original = dict(mouse.values)
    proposed = plan(snapshot(mouse), SettingsDraft(dpi=(800, 900), active=2, polling=500))
    mouse.fail_at = lost_ack
    path = tmp_path / 'save.json'
    with pytest.raises(TimeoutError, match='ACK lost'):
        SettingsTransaction(mouse, path, mouse.serial, 1).apply(proposed)
    assert mouse.values == original
    assert mouse.writes[-3:] == ['stages', 'dpi', 'polling']
    assert json.loads(path.read_text())['status'] == 'rolled-back-readback-verified'


def test_disk_failure_after_write_still_recovers_hardware(tmp_path, monkeypatch):
    mouse = Mouse()
    original = dict(mouse.values)
    proposed = plan(snapshot(mouse), SettingsDraft(dpi=(800, 800), polling=500))
    path = tmp_path / 'save.json'
    durable = journaled_write.durable_json
    def fail_updates(path, data):
        if path.exists(): raise OSError('Disk full')
        durable(path, data)
    monkeypatch.setattr(journaled_write, 'durable_json', fail_updates)
    with pytest.raises(OSError, match='Disk full'):
        SettingsTransaction(mouse, path, mouse.serial, 1).apply(proposed)
    assert mouse.values == original
    assert json.loads(path.read_text())['status'] == 'prepared'


@pytest.mark.parametrize('change', ['serial', 'mode', 'settings', 'profile'])
def test_stale_preview_prevents_every_write(tmp_path, change):
    mouse = Mouse()
    mouse.product = 0xE8
    proposed = plan(snapshot(mouse), SettingsDraft(dpi=(900, 900)))
    serial = mouse.serial
    if change == 'serial': mouse.serial = 'replacement'
    if change == 'mode': mouse.mode = 3
    if change == 'settings': mouse.values['polling'] = b'\2'; mouse.values['dpi'] = bytes.fromhex('01032003200000')
    if change == 'profile': mouse.active = 2
    with pytest.raises(ProtocolError):
        SettingsTransaction(mouse, tmp_path / 'save.json', serial, 1).apply(proposed)
    assert not mouse.writes and not (tmp_path / 'save.json').exists()


def test_recovery_rejects_unsupported_payload_before_writing(tmp_path):
    mouse = Mouse()
    path = tmp_path / 'save.json'
    transaction = SettingsTransaction(mouse, path, mouse.serial, 1)
    document = transaction.apply(plan(snapshot(mouse), SettingsDraft(polling=500)))
    count = len(mouse.writes)
    document['before']['polling'] = '00'
    with pytest.raises(ProtocolError): transaction.restore(document)
    assert len(mouse.writes) == count
    document['before'] = {'dpi': '02070807080000', 'stages': V2_STAGES.hex()}
    with pytest.raises(ProtocolError): transaction.restore(document)
    assert len(mouse.writes) == count


@pytest.mark.parametrize('base', [0, 1])
def test_stage_ordinals_are_independent_of_identifiers_and_profile_slot(tmp_path, base):
    mouse = Mouse()
    mouse.product, mouse.active, mouse.mode = 0xE8, 3, 3
    raw = bytearray(V2_STAGES)
    for i in range(5): raw[3 + 7*i] = base + i
    mouse.values['stages'] = bytes(raw)
    controls = Controls(mouse, snapshot(mouse), tmp_path)
    controls.dpi('up')
    assert mouse.values['stages'][1] == 2
    assert mouse.values['dpi'][1:5] == bytes.fromhex('03e803e8')
    assert mouse.values['stages'][3::7] == bytes(range(base, base + 5))


def test_limits_and_stage_growth_preserve_the_existing_format():
    mouse = Mouse()
    with pytest.raises(ProtocolError): plan(snapshot(mouse), SettingsDraft(dpi=(30001, 100)))
    with pytest.raises(ProtocolError): plan(snapshot(mouse), SettingsDraft(polling=8000))
    small = encode_stages(V2_STAGES, ((1200, 1200),), 1, mouse.product)
    larger = encode_stages(small, ((1200, 1200), (800, 900)), 2, mouse.product)
    assert Stages.decode(larger, mouse.product).identifiers == (1, 2)
    mouse.product = 0xE8
    assert plan(snapshot(mouse), SettingsDraft(dpi=(50000, 100))).changes


def test_hardware_entrypoint_and_journal_recovery_round_trip(tmp_path, monkeypatch):
    from gillete import hardware
    mouse = Mouse()
    original = dict(mouse.values)
    inspected = snapshot(mouse)
    inspected.bank, inspected.model = 1, 'naga_v2_hyperspeed'
    device = idle_mouse(inspected.model)
    monkeypatch.setattr(hardware, 'transport', lambda _: nullcontext(mouse))
    path = tmp_path / 'settings.json'
    result = hardware.apply_settings(device, inspected, SettingsDraft(dpi=(950, 1050), polling=500), path)
    assert result['status'] == 'applied-readback-verified'
    assert mouse.values['dpi'][1:5] == bytes.fromhex('03b6041a')
    assert recovery.restore(device, path)['status'] == 'restored-readback-verified'
    assert mouse.values == original


def test_failed_rollback_keeps_a_usable_original_journal(tmp_path):
    mouse = Mouse()
    original = dict(mouse.values)
    exchange = mouse._exchange
    def disconnect(command):
        exchange(command)
        raise OSError('Disconnected')
    mouse._exchange = disconnect
    path = tmp_path / 'settings.json'
    transaction = SettingsTransaction(mouse, path, mouse.serial, 1)
    with pytest.raises(ProtocolError, match='recovery required'):
        transaction.apply(plan(snapshot(mouse), SettingsDraft(active=2, dpi=(1000, 1000))))
    document = json.loads(path.read_text())
    assert document['before']['dpi'] == original['dpi'].hex()
    mouse._exchange = exchange
    transaction.restore(document)
    assert mouse.values == original


def test_dpi_button_at_boundary_uses_the_stage_even_if_scalar_was_customized(tmp_path):
    mouse = Mouse()
    mouse.mode = 3
    Controls(mouse, snapshot(mouse), tmp_path).dpi('down')
    assert mouse.values['stages'] == V2_STAGES
    assert mouse.values['dpi'][1:5] == bytes.fromhex('04b004b0')
    assert mouse.writes == ['dpi']


def test_physical_check_preparation_is_bounded_and_snapshot_roundtrips():
    from gillete.mouse_snapshot import Snapshot
    from gillete.bindings import Location
    from gillete.lab.settings_check import test_draft as make_test_draft, snapshot_document, load_snapshot
    mouse = Mouse()
    before = Snapshot(mouse.product, 'naga_v2_hyperspeed', mouse.serial, 1, (1,), 1, {0x40},
                      {Location(1, 0x40, 0): b'\1\x40\0' + bytes(7)}, snapshot(mouse).settings)
    assert load_snapshot(snapshot_document(before)) == before
    draft = make_test_draft(before)
    assert draft.dpi == (1900, 1900) and draft.active == 2 and draft.polling == 500
    assert draft.stages[0] == (1200, 1200) and draft.stages[1] == (1900, 1900)
    assert not mouse.writes
