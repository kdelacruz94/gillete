import json

import pytest

from gillete import hardware
from gillete.model import Action, Layers, MODELS
from gillete.bindings import Location
from gillete.protocol import ProtocolError
from gillete import recovery
from mouse_helpers import saved_mouse as setup


def test_inspection_preview_save_and_restore_keep_originals(monkeypatch, tmp_path):
    mouse, device, profile = setup(monkeypatch)
    original = dict(mouse.values)
    snapshot = hardware.inspect(device)
    assert snapshot.assigned == (1,) and snapshot.active == 1
    assert snapshot.plan(profile).writable
    assert not mouse.writes
    journal = tmp_path / 'save.json'
    hardware.apply(device, snapshot, profile, journal)
    assert mouse.values[Location(1, 0x4b, 0)] == bytes.fromhex('02020073000000')
    recovery.restore(device, journal)
    assert mouse.values == original and set(mouse.flags.values()) == {1}


def test_stale_preview_and_wrong_mouse_prevent_all_writes(monkeypatch, tmp_path):
    mouse, device, profile = setup(monkeypatch)
    snapshot = hardware.inspect(device)
    mouse.values[Location(1, 0x40, 1)] = bytes(7)
    with pytest.raises(ProtocolError, match='changed after inspection'):
        hardware.apply(device, snapshot, profile, tmp_path / 'save.json')
    assert not mouse.writes and not (tmp_path / 'save.json').exists()
    mouse.serial = 'another-mouse'
    with pytest.raises(ProtocolError, match='differs from the preview'):
        hardware.apply(device, snapshot, profile, tmp_path / 'save.json')
    assert not mouse.writes


def test_software_actions_and_unassigned_banks_block_saving(monkeypatch, tmp_path):
    mouse, device, profile = setup(monkeypatch)
    snapshot = hardware.inspect(device)
    profile.common.normal['side_12'] = Action('turbo', keys=('KEY_1',), playback='toggle')
    with pytest.raises(ProtocolError, match='save is blocked'):
        hardware.apply(device, snapshot, profile, tmp_path / 'save.json')
    with pytest.raises(ProtocolError, match='Only assigned'):
        hardware.inspect(device, bank=2)
    assert not mouse.writes


def test_slot_backup_retains_unrecognized_functions_and_reply_flags(monkeypatch, tmp_path):
    mouse, device, _ = setup(monkeypatch)
    custom = bytes.fromhex('0d04004b008e00')
    where = Location(1, 0x34, 0)
    mouse.values[where] = custom
    snapshot = hardware.inspect(device)
    path = tmp_path / 'backup.json'
    hardware.backup(snapshot, path)
    assert not mouse.writes
    mouse.values[where] = bytes(7)
    recovery.restore(device, path)
    assert mouse.values[where] == custom and mouse.flags[0x34] == 1
    # A restore that was interrupted goes on with all of it: a backup has no "after".
    path.write_text(json.dumps({**json.loads(path.read_text()), 'status': 'restore-required'}))
    mouse.values[where] = bytes(7)
    assert recovery.restore(device, path)['changed_since'] == [] and mouse.values[where] == custom


@pytest.mark.parametrize('kind', [3, 4, 5, 15])
def test_assignment_only_backup_cannot_promise_to_restore_native_macro_data(monkeypatch, tmp_path, kind):
    mouse, device, _ = setup(monkeypatch)
    mouse.values[Location(1, 0x4B, 0)] = bytes((kind, 3 if kind == 3 else 2, 0, 7, 1 if kind == 3 else 0, 0, 0))
    snapshot = hardware.inspect(device)
    path = tmp_path / 'incomplete-backup.json'
    with pytest.raises(ProtocolError, match='Assignment-only backups'):
        hardware.backup(snapshot, path)
    assert not path.exists() and not mouse.writes


def test_standalone_alternative_saves_and_restores_without_replacing_linux_actions(monkeypatch, tmp_path):
    from copy import deepcopy
    from gillete.model import sequence
    mouse, device, profile = setup(monkeypatch)
    profile.common.normal['side_12'] = sequence(('KEY_LEFTCTRL', 'KEY_K'), ('KEY_M',))
    profile.standalone[MODELS[0]] = Layers(normal={'side_12': Action('keys', keys=('KEY_F24',))})
    opaque = Location(1, 0x34, 1)
    mouse.values[opaque] = bytes.fromhex('05020000000000')
    original, linux = dict(mouse.values), deepcopy(profile.json())
    snapshot = hardware.inspect(device)
    journal = tmp_path / 'standalone.json'
    hardware.apply(device, snapshot, profile, journal)
    assert mouse.values[Location(1, 0x4b, 0)] == mouse.values[Location(1, 0x4b, 1)] == bytes.fromhex('02020073000000')
    assert mouse.values[opaque] == original[opaque]
    assert profile.json() == linux and profile.resolve(MODELS[0], 'side_12').kind == 'macro'
    recovery.restore(device, journal)
    assert mouse.values == original and set(mouse.flags.values()) == {1}
