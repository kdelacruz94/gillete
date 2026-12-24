import json

import pytest

from gillete import native_state
from gillete import native_profile_transaction as tx
from gillete.native_profile_undo import undo
from gillete.model import Profile
from gillete.protocol import DeviceUnavailable, ProtocolError
from macro_helpers import MacroMouse as Mouse, profile, transaction as setup


def test_multiple_asset_profile_save_leaves_verified_bindings_and_explicit_undo(tmp_path):
    mouse, prepared = setup(tmp_path)
    assert not mouse.writes and len(prepared['artifacts']['assets']) == 2
    result = tx.apply(mouse, prepared, mouse.journal)
    assert result['status'] == 'saved-readback-verified' and len(mouse.macros) == 2
    assert json.loads(mouse.journal.read_text()) == result
    first_binding = next(i for i, c in enumerate(mouse.writes) if c.category == 2)
    assert sum(c.operation == 9 for c in mouse.writes[:first_binding]) == 2
    tx.restore(mouse, result, mouse.journal)
    assert result['original_state_restored'] and not mouse.macros
    assert native_state.normalized(native_state.snapshot(mouse)) == native_state.normalized(prepared['before'])


@pytest.mark.parametrize('write', [1, 2, 7, 12, 13])
def test_lost_ack_never_repeats_upload_and_rollback_preserves_unknown_partial_objects(tmp_path, write):
    mouse, prepared = setup(tmp_path)
    mouse.fail_write = write
    with pytest.raises(DeviceUnavailable, match='ACK lost'): tx.apply(mouse, prepared, mouse.journal)
    result = json.loads(mouse.journal.read_text())
    assert result['status'] in ('failed-restored', 'recovery-required')
    allocations = [int.from_bytes(c.payload[:2], 'big') for c in mouse.writes if c.category == 6 and c.operation == 8]
    assert len(allocations) == len(set(allocations))
    assert native_state.normalized(native_state.snapshot(mouse)) == native_state.normalized(prepared['before'])
    if write in (1, 2, 7): assert result['status'] == 'recovery-required'
    else: assert result['original_state_restored'] and not mouse.macros


def test_existing_macro_data_and_sequence_references_are_preserved(tmp_path):
    mouse = Mouse()
    mouse.macros[1] = {'data': bytearray(b'original'), 'metadata': bytearray(250)}
    mouse.functions[5, 0xFE, 1] = bytes.fromhex('0f020002000000')
    mouse, prepared = setup(tmp_path, mouse)
    assert tx.referenced_ids(prepared['before']) == [0, 2]
    assert [a['identifier'] for a in prepared['artifacts']['assets']] == [3, 4]
    result = tx.apply(mouse, prepared, mouse.journal)
    tx.restore(mouse, result, mouse.journal)
    assert set(mouse.macros) == {1} and mouse.macros[1]['data'] == b'original'


def test_an_undo_during_which_a_macro_it_must_keep_changed_is_not_reported_as_complete(tmp_path):
    mouse = Mouse()
    mouse.macros[1] = {'data': bytearray(b'original'), 'metadata': bytearray(250)}
    mouse.functions[1, 0x4B, 0] = bytes.fromhex('03020001000000')  # The button that gets a new macro plays this one now.
    mouse, prepared = setup(tmp_path, mouse)
    result = tx.apply(mouse, prepared, mouse.journal)
    exchange = mouse._exchange

    def changed_meanwhile(command):
        reply = exchange(command)
        if (command.category, command.operation) == (6, 3) and set(mouse.macros) == {1}:  # The last new macro is gone.
            mouse.macros[1]['data'][:] = b'replaced'
        return reply
    mouse._exchange = changed_meanwhile
    with pytest.raises(ProtocolError, match='Existing native macro 1 changed'):
        tx.restore(mouse, result, mouse.journal)
    assert not json.loads(mouse.journal.read_text()).get('original_state_restored')


def test_stale_preparation_and_forged_artifacts_cannot_submit_setters(tmp_path):
    mouse, prepared = setup(tmp_path)
    prepared['artifacts']['assets'][0]['data'] = 'ffff'
    with pytest.raises(ProtocolError): tx.apply(mouse, prepared, mouse.journal)
    assert not mouse.writes
    prepared = tx.prepare(mouse, profile())
    mouse.zero = bytes.fromhex('00064006400000')
    with pytest.raises(ProtocolError, match='changed since'): tx.apply(mouse, prepared, mouse.journal)
    assert not mouse.writes


def test_external_binding_change_blocks_undo_and_never_deletes_shared_assets(tmp_path):
    mouse, prepared = setup(tmp_path)
    result = tx.apply(mouse, prepared, mouse.journal)
    mouse.functions[1, 0x4B, 0] = bytes.fromhex('02020004000000')
    with pytest.raises(ProtocolError, match='externally'): tx.restore(mouse, result, mouse.journal)
    assert len(mouse.macros) == 2


def test_cancel_after_assets_upload_restores_without_binding_any_macro(tmp_path):
    mouse, prepared = setup(tmp_path)
    def stopped(): return len(mouse.writes) >= 12
    with pytest.raises(InterruptedError): tx.apply(mouse, prepared, mouse.journal, stopped=stopped)
    assert not mouse.macros
    assert not any(c.category == 2 for c in mouse.writes)


@pytest.mark.parametrize('scoped', [True, False])
def test_undo_is_discoverable_before_the_first_binding_write_and_until_verified(tmp_path, monkeypatch, scoped):
    from gillete.journals import scan_interrupted
    mouse, prepared = setup(tmp_path / 'native-save')
    tx.apply(mouse, prepared, mouse.journal)
    assert not scan_interrupted(tmp_path)
    write = mouse.write_binding
    during = []

    def observe(*args):
        during.append(scan_interrupted(tmp_path))
        write(*args)
    monkeypatch.setattr(mouse, 'write_binding', observe)
    undo(mouse, mouse.journal, preserve_unrelated=scoped)
    assert during
    for results in during:
        assert [entry['path'] for entry in results] == [str(mouse.journal)]
    assert not scan_interrupted(tmp_path)


def test_undo_reloads_parent_and_is_repeatable_without_redeleting_assets(tmp_path):
    mouse, prepared = setup(tmp_path)
    tx.apply(mouse, prepared, mouse.journal)
    result = undo(mouse, mouse.journal)
    assert result['status'] == 'restored-readback-verified'
    writes = len(mouse.writes)
    assert undo(mouse, mouse.journal)['original_state_restored']
    assert len(mouse.writes) == writes


def test_disk_full_after_binding_restores_buttons_and_retains_unbound_assets(tmp_path, monkeypatch):
    import gillete.onboard as onboard
    mouse, prepared = setup(tmp_path)
    original = mouse.write_binding
    def full(*_): raise OSError('disk full')
    def write(*args):
        original(*args)
        monkeypatch.setattr(tx, 'durable_json', full)
        monkeypatch.setattr(onboard, 'durable_json', full)
    mouse.write_binding = write
    with pytest.raises(OSError, match='disk full'): tx.apply(mouse, prepared, mouse.journal)
    assert len(mouse.macros) == 2
    assert native_state.normalized(native_state.snapshot(mouse)) == native_state.normalized(prepared['before'])


def test_transport_counters_are_copied_into_durable_save_and_undo_receipts(tmp_path):
    mouse, prepared = setup(tmp_path)
    mouse.reply_health = {'malformed_reports': 1, 'exchanges_with_malformed_reports': 1}
    saved = tx.apply(mouse, prepared, mouse.journal)
    mouse.reply_health['malformed_reports'] = 2
    assert saved['transport_health']['malformed_reports'] == 1
    assert json.loads(mouse.journal.read_text())['transport_health']['malformed_reports'] == 1
    restored = undo(mouse, mouse.journal)
    assert restored['transport_health']['malformed_reports'] == 2


def test_oversized_receipt_cannot_replace_readable_originals_or_submit_setters(tmp_path):
    mouse, prepared = setup(tmp_path)
    prepared['oversized_context'] = 'x' * tx.MAX_JOURNAL_BYTES
    with pytest.raises(ProtocolError, match='too large'): tx.apply(mouse, prepared, mouse.journal)
    assert not mouse.writes and not mouse.journal.exists()
    tx.durable_json(mouse.journal, {'version': 1, 'originals': 'preserved'})
    original = mouse.journal.read_bytes()
    with pytest.raises(ProtocolError, match='readable size limit'): tx.durable_json(mouse.journal, prepared)
    assert mouse.journal.read_bytes() == original


# Recovery after a code upgrade (W-17).

def later_release(monkeypatch):
    """Simulate a later compiler: other macro names and other plain encodings."""
    from gillete import native_macro_plan
    real_metadata, real_encode = native_macro_plan.metadata, native_macro_plan.encode_action
    monkeypatch.setattr(native_macro_plan, 'metadata',
                        lambda compiled, guid, name: real_metadata(compiled, guid, 'Later ' + name))
    monkeypatch.setattr(native_macro_plan, 'encode_action',
                        lambda action, model: (raw := real_encode(action, model))[:6] + bytes((raw[6] ^ 1,)))


def earlier_receipt(tmp_path, name='native-earlier'):
    mouse = Mouse()
    mouse.firmware = b'\1\1'
    mouse, prepared = setup(tmp_path, mouse)
    mouse.journal = tmp_path / name / 'profile.json'
    return mouse, prepared, tx.apply(mouse, prepared, mouse.journal)


@pytest.mark.parametrize('scoped', [True, False])
def test_earlier_receipt_undoes_and_reviews_storage_after_a_compiler_change(tmp_path, monkeypatch, scoped):
    from gillete import native_cleanup as cleanup
    mouse, _, saved = earlier_receipt(tmp_path)
    later_release(monkeypatch)
    with pytest.raises(ProtocolError, match='differ from their compiled source'):
        tx.validate_strict(json.loads(mouse.journal.read_text()))
    reviewed = cleanup.prepare(mouse, tmp_path)
    assert {row['name'] for row in reviewed['rows']} == {'Native game macro 1', 'Native game macro 2'}
    result = undo(mouse, mouse.journal, preserve_unrelated=scoped)
    assert result['original_state_restored'] and not mouse.macros
    assert native_state.normalized(native_state.snapshot(mouse)) == native_state.normalized(saved['before'])


def test_storage_review_and_selection_of_an_earlier_receipt_show_names_and_sizes(tmp_path, monkeypatch):
    from gillete import native_cleanup as cleanup
    from macro_helpers import library, row
    mouse, _ = library(tmp_path)
    later_release(monkeypatch)
    prepared = cleanup.prepare(mouse, tmp_path)
    assert row(prepared, 2)['name'] == 'Native game macro 2' and row(prepared, 2)['asset']['estimated_bytes'] == 512
    selected = cleanup.proposal(prepared, [2], acknowledge_undo=True)['rows'][0]
    assert selected['name'] == 'Native game macro 2' and selected['asset']['estimated_bytes'] == 512
    assert cleanup.apply(mouse, prepared, [2], mouse.journal, tmp_path, acknowledge_undo=True)['deleted_ids'] == [2]


def _binding(document, layer):
    return next(b for b in document['artifacts']['bindings'] if b['layer'] == layer)


def _reference_unassigned_bank(document, identifier):
    entry = next(e for e in document['before']['all_records'] if (e['bank'], e['layer']) == (5, 1))
    entry['raw'] = entry['raw'][:6] + bytes((3, 3, 0, identifier, 1, 0, 0)).hex()


def _reused(document):
    return next(a for a in document['artifacts']['assets'] if a.get('reused'))


def _corrupt_child(document, path):
    child = path.with_name('profile-binding-recovery.json')
    stored = json.loads(child.read_text())
    stored['entries'][0]['before'] = '02020004000000'
    tx.durable_json(child, stored)


RULES = {
    'kind of another journal': (False, lambda d, p: d.update(kind='settings'), 'Unknown profile transaction'),
    'version of a later release': (False, lambda d, p: d.update(version=3), 'Unknown profile transaction'),
    'bank 2 binding': (False, lambda d, p: d['artifacts']['bindings'][0].update(bank=2), 'outside bank 1'),
    'duplicate location': (False, lambda d, p: d['artifacts']['bindings'].append(dict(d['artifacts']['bindings'][0])),
                           'Duplicate stored binding'),
    'missing companion layer': (False, lambda d, p: d['artifacts']['bindings'].remove(_binding(d, 1)), 'companion pairs'),
    'control outside the inventory': (False, lambda d, p: d['artifacts']['bindings'][0].update(control=0x99),
                                      'control inventory'),
    'wrong function length': (False, lambda d, p: d['artifacts']['bindings'][0].update(function='020200'),
                              'binding function'),
    'duplicate asset id': (False, lambda d, p: d['artifacts']['assets'].append(dict(d['artifacts']['assets'][0])),
                           'duplicate stored macro ID'),
    'upload id in catalog_before': (False, lambda d, p: d['catalog_before'].update(ids=[d['artifacts']['assets'][0]['identifier']]),
                                    'already in the catalog'),
    'upload id reserved by a reference': (False, lambda d, p: _reference_unassigned_bank(d, d['artifacts']['assets'][0]['identifier']),
                                          'reserved by an existing reference'),
    'reused fingerprint mismatch': (True, lambda d, p: next(e for e in d['library_before'] if e['id'] == _reused(d)['identifier'])
                                    .update(sha256='00' * 32), 'recorded library fingerprint'),
    'incomplete dependency set': (True, lambda d, p: d['library_before'].remove(next(e for e in d['library_before']
                                                                                     if e['id'] != _reused(d)['identifier'])),
                                  'Incomplete existing macro dependencies'),
    'mismatching child': (True, _corrupt_child, 'Binding recovery differs'),
}


@pytest.mark.parametrize('rule', RULES)
def test_recovery_decoder_rejects_a_receipt_crafted_to_break_each_rule(tmp_path, rule):
    from copy import deepcopy
    from macro_helpers import first_save, second_save
    reuse, mutate, message = RULES[rule]
    if reuse:
        mouse, _ = first_save(tmp_path)
        prepared, path = second_save(mouse, tmp_path, changed=True)
        document = tx.apply(mouse, prepared, path)
    else:
        mouse, prepared = setup(tmp_path)
        path, document = mouse.journal, tx.apply(mouse, prepared, mouse.journal)
    tx.validate_recovery(document, path)
    crafted = deepcopy(document)
    mutate(crafted, path)
    with pytest.raises(ProtocolError, match=message):
        tx.validate_recovery(crafted, path)


def test_parent_without_child_validates_and_an_undone_receipt_still_reviews(tmp_path):
    from copy import deepcopy
    from gillete import native_cleanup as cleanup, native_history
    mouse, prepared = setup(tmp_path / 'armed')
    armed = dict(deepcopy(prepared), status='armed')
    path = tmp_path / 'armed/native-armed/profile.json'
    tx.durable_json(path, armed)  # A save armed this parent; its child is not yet written.
    assert not path.with_name('profile-binding-recovery.json').exists()
    assert len(tx.validate_recovery(armed, path).uploads) == 2
    mouse, _, saved = earlier_receipt(tmp_path / 'saved')
    undo(mouse, mouse.journal)
    child = json.loads(mouse.journal.with_name('profile-binding-recovery.json').read_text())
    assert child['status'] == 'restored-readback-verified'
    receipts, owners = native_history.scan(tmp_path / 'saved', saved['before'])
    assert receipts['records'][0]['path'] == 'native-earlier/profile.json' and set(owners) == {1, 2}
    assert cleanup.prepare(mouse, tmp_path / 'saved')['history'] == receipts['stamp']


def test_gui_restore_preview_and_restore_review_accept_an_earlier_receipt_but_save_stays_strict(app, tmp_path, monkeypatch):
    import shiboken6
    from types import SimpleNamespace
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    from gillete import gui_hardware, native_profile_review as review
    from gillete.devices import Device
    from gillete.model import MODELS
    mouse, prepared, _ = earlier_receipt(tmp_path)
    later_release(monkeypatch)
    monkeypatch.setattr(gui_hardware, 'discover', list)
    panel = gui_hardware.HardwarePanel(lambda: Profile('default', 'Default'))
    try:
        panel.devices.clear()
        panel.devices.addItem('Test receiver', Device(MODELS[1], 'Test', '2.4 GHz', 0xE8, '/test', ''))
        monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *args: (str(mouse.journal), 'JSON'))
        questions = []
        monkeypatch.setattr(QMessageBox, 'question',
                            lambda *args: questions.append(args[2]) or QMessageBox.StandardButton.Cancel)
        panel.restore_mouse()
        assert questions and 'original button layers' in questions[0]
    finally:
        panel.close()
        shiboken6.delete(panel)
    monkeypatch.setattr(review, 'socket_path', lambda: tmp_path / 'not-running')
    monkeypatch.setattr(review, '_transport', lambda _: mouse)
    device = SimpleNamespace(product_id=0xE8, model=MODELS[1])
    with pytest.raises(ProtocolError, match='differ from their compiled source'):
        review.save_review(device, prepared, tmp_path / 'native-again/profile.json')
    assert review.restore_review(device, mouse.journal)['original_state_restored'] and not mouse.macros
    strict = []
    monkeypatch.setattr(review.tx, 'validate_strict', lambda document: strict.append(document) or SimpleNamespace(assets=()))
    monkeypatch.setattr(review.tx, 'prepare', lambda io, profile: prepared)
    from gillete.mouse_snapshot import Snapshot
    from gillete.bindings import Location
    before = prepared['before']
    snapshot = Snapshot(0xE8, MODELS[1], before['serial'], 1, (1,), 1, set(before['controls']),
                        {Location(e['bank'], e['control'], e['layer']): bytes.fromhex(e['raw'])
                         for e in before['records'] if e['bank'] == 1}, before['settings'], {'firmware': before['firmware']})
    with pytest.raises(ProtocolError, match='no native macro candidates'):
        review.prepare_review(device, snapshot, Profile.parse(prepared['profile']))
    assert strict == [prepared]


def test_apply_still_rejects_artifacts_that_differ_from_their_compiled_source(tmp_path):
    mouse, prepared = setup(tmp_path)
    binding = _binding(prepared, 0)
    binding['function'] = '02020004000000' if binding['function'] != '02020004000000' else '02020005000000'
    tx.validate_recovery(prepared)  # Structurally sound: only recompilation can tell.
    with pytest.raises(ProtocolError, match='differ from their compiled source'):
        tx.apply(mouse, prepared, mouse.journal)
    assert not mouse.writes and not mouse.journal.exists()
