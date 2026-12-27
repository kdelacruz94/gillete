"""Explicit desktop undo preserving unrelated current assignments/settings."""

from . import mouse_state, native_state
from . import native_profile_transaction as tx
from .durable import read_journal
from .bindings import Location, macro_references
from .onboard import Programmer
from .protocol import ProtocolError
from .read_budget import ReadBudget


def needed_macros(document, preview, current_ids):
    """The original macros that the affected buttons used; each must still be on the mouse."""
    old = tx.originals(document['before'])
    groups = {(w.bank, w.control) for w, target in preview.bindings.items() if old[w][3:] != target}
    needed = (macro_references(old[w][3:] for w in old if (w.bank, w.control) in groups)
              & set(document['catalog_before']['ids']))
    if not needed <= current_ids:
        raise ProtocolError('An original macro dependency is missing; no mappings were restored')
    return [entry for entry in document.get('library_before', []) if entry['id'] in needed]


def restoration_targets(expected, current):
    """The original value of each affected mapping, and whether any differs now.

    Refuses a mapping that holds neither the saved nor the original value: someone changed it since.
    """
    targets, changed = {}, False
    for entry in expected['entries']:
        where = Location(entry['bank'], entry['control'], entry['layer'])
        known = (entry['before'], entry['after'])
        if current[where][3:].hex() not in known:
            raise ProtocolError('An affected mapping changed externally; refusing to overwrite it')
        if current[Location(0, where.control, where.layer)][3:].hex() not in known:
            raise ProtocolError('An affected active mapping changed externally; refusing to overwrite it')
        targets[where] = bytes.fromhex(entry['before'])
        original = bytes((where.bank, where.control, entry['reply_flag_before'])) + targets[where]
        changed |= current[where] != original
    return targets, changed


def delete_owned(io, document, path, uploads, present, referenced):
    """Delete this save's own macros. One that is used elsewhere, or no longer ours, stays and is reported."""
    retained = []
    for asset in uploads:
        if asset.identifier not in present: continue
        reason = None
        if asset.identifier in referenced:
            reason = 'Referenced by another current assignment'
        else:
            try: tx.verify_asset(io, asset)
            except tx.AssetMismatch: reason = 'Object content does not match this receipt; left untouched'
        if reason:
            retained.append({'id': asset.identifier, 'reason': reason})
            continue
        document.update(status='deleting-owned-unreferenced-asset', deleting_id=asset.identifier,
                        retained_macros=retained)
        tx.durable_json(path, document)
        mouse_state.guard(io, document['before'])
        io._exchange(tx.memory.delete(asset.identifier))
    return retained


def restore_affected(io, document, path):
    preview = tx.validate_recovery(document, path)
    document.pop('whole_snapshot_verification_note', None)
    document.update(original_state_restored=False, affected_assignments_restored=False,
                    unrelated_state_preserved=False, restoration_scope='affected-bindings', retained_macros=[])
    mouse_state.guard(io, document['before'])
    starting = native_state.snapshot(ReadBudget(io))
    if starting['controls'] != document['before']['controls']:
        raise ProtocolError('Mouse control inventory changed; no mappings were restored')
    inventory = tx.catalog(io)
    if any(inventory[k] != document['catalog_before'][k] for k in ('slots', 'maximum_bytes')):
        raise ProtocolError('Native macro storage geometry changed; no mappings were restored')
    current_ids = set(inventory['ids'])
    dependencies = needed_macros(document, preview, current_ids)
    tx.library.verify(io, dependencies)
    expected = tx.recovery(document, preview)
    targets, changed = restoration_targets(expected, tx.originals(starting))
    projected = tx.with_targets(starting, targets)
    if changed:
        recovery_path = path.with_name('profile-binding-recovery.json')
        tx.ensure_recovery(recovery_path, expected)
        Programmer(io, recovery_path, document['before']['serial'],
                   set(document['before']['controls'])).restore(tx.binding_dependencies(document))
    restored = native_state.snapshot(ReadBudget(io))
    if native_state.normalized(restored) != native_state.normalized(projected):
        raise ProtocolError('Affected mappings or unrelated current state changed during undo')
    document['affected_assignments_restored'] = True
    tx.library.verify(io, dependencies)
    retained = delete_owned(io, document, path, preview.uploads, current_ids, set(tx.referenced_ids(restored)))
    after_catalog = tx.catalog(io)
    wanted = (current_ids - {a.identifier for a in preview.uploads}) | {e['id'] for e in retained}
    if set(after_catalog['ids']) != wanted:
        raise ProtocolError('Catalog changed during scoped undo; verification required')
    after = native_state.snapshot(ReadBudget(io))
    if native_state.normalized(after) != native_state.normalized(projected):
        raise ProtocolError('Scoped undo did not preserve unrelated current state')
    tx.library.verify(io, dependencies)
    document.update(after=after, catalog_after=after_catalog, retained_macros=retained,
                    unrelated_state_preserved=True)
    note_full_restoration(io, document)


def note_full_restoration(io, document):
    """When the scoped undo happens to leave the mouse exactly as it was, say so."""
    if (native_state.normalized(document['after']) != native_state.normalized(document['before'])
            or set(document['catalog_after']['ids']) != set(document['catalog_before']['ids'])):
        return
    try:
        tx.library.verify(io, document.get('library_before', []))
        document['original_state_restored'] = True
    except (OSError, ValueError) as error:
        document['whole_snapshot_verification_note'] = str(error)


def undo(io, path, *, preserve_unrelated=False):
    """Recover/undo a saved or interrupted profile from its durable originals."""
    document = read_journal(path)
    tx.validate_recovery(document, path)
    if type(preserve_unrelated) is not bool:
        raise ProtocolError('Undo scope must be an explicit boolean')
    # The binding child can finish before native asset cleanup. Keep the
    # parent discoverable throughout, including a process exit during either.
    document['status'] = 'recovery-required'
    tx.durable_json(path, document)
    try:
        if preserve_unrelated:
            restore_affected(io, document, path)
        else:
            tx.restore(io, document, path)
        document['status'] = ('restored-readback-verified' if document['original_state_restored'] else
                              'affected-bindings-restored')
        document.pop('recovery_error', None)
        document['transport_health'] = dict(getattr(io, 'reply_health', {}))
        tx.durable_json(path, document)
        return document
    except BaseException as error:
        document.update(status='recovery-required', recovery_error=str(error))
        document['transport_health'] = dict(getattr(io, 'reply_health', {}))
        try: tx.durable_json(path, document)
        except (OSError, ProtocolError): pass
        raise
