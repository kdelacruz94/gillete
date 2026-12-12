"""Asset-aware profile saves; desktop callers gate unsupported playback modes.

Caller owns the exclusive HID transport. All new objects precede binding
writes. Restore never deletes existing catalog entries or unverified objects.
"""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from uuid import UUID

from . import dpi_probe as state
from . import macro_memory as memory
from . import native_macro_probe as probe
from .hardware import read_journal
from .macro_reads import MAX_ID, MAX_IDS, MAX_MACRO_BYTES, catalog
from .model import Profile
from .native_macro_plan import MacroAsset, MacroProfilePreview, _ids as macro_ids, preview_profile
from . import native_macro_library as library
from .onboard import Location, Programmer, durable_json as _durable_json, macro_references
from .protocol import ProtocolError


KIND = 'native-macro-profile-transaction'
MAX_JOURNAL_BYTES = 1024 * 1024  # Matches hardware.read_journal's bound.


class AssetMismatch(ProtocolError):
    pass


def durable_json(path, document):
    if len(json.dumps(document, indent=2).encode('utf-8')) + 1 > MAX_JOURNAL_BYTES:
        raise ProtocolError('Native profile recovery journal exceeds the readable size limit')
    _durable_json(path, document)


def require_recovery_space(document):
    worst = dict(document)
    worst.update(saved_state=document['before'], after=document['before'], catalog_after=document['catalog_before'])
    if len(json.dumps(worst, indent=2).encode('utf-8')) + 1 > MAX_JOURNAL_BYTES - 65536:
        raise ProtocolError('Native profile is too large for complete recovery data; reduce the profile before saving')


def referenced_ids(before):
    return sorted({identifier for entry in before['all_records']
                   if (raw := bytes.fromhex(entry['raw']))[3] in (3, 4, 5, 15)
                   and (identifier := int.from_bytes(raw[5:7], 'big')) <= 0x7FFF})


def originals(before):
    return {Location(e['bank'], e['control'], e['layer']): bytes.fromhex(e['raw']) for e in before['all_records']}


def plan(profile, before, inventory, existing=None):
    parameters = dict(catalog_ids=inventory['ids'], referenced_ids=referenced_ids(before),
                      available_bytes=inventory['available_bytes'], slot_capacity=inventory['slots'])
    baseline = {w: raw[3:] for w, raw in originals(before).items()}
    templates = preview_profile(profile, before['product'], 1, baseline, **parameters)
    if existing is None: return templates
    library.validate(existing, inventory['ids'])
    return preview_profile(profile, before['product'], 1, baseline,
                           **parameters, reusable=library.reusable(existing, templates.assets))


def dependencies(before, preview):
    old = originals(before)
    groups = {(w.bank, w.control) for w, target in preview.bindings.items() if old[w][3:] != target}
    return {int.from_bytes(raw[5:7], 'big') for w, raw in old.items()
            if (w.bank, w.control) in groups and raw[3] in (3, 4, 5, 15) and int.from_bytes(raw[5:7], 'big')}


def artifacts(preview):
    return {'bindings': [{**w.json(), 'function': value.hex()} for w, value in sorted(preview.bindings.items())],
            'assets': [{'identifier': a.identifier, 'data': a.data.hex(), 'metadata': a.metadata.hex()}
                       | ({'reused': True} if a.reused else {}) for a in preview.assets]}


def prepare(io, profile):
    before = probe.snapshot(state.ReadBudget(io))
    inventory = catalog(io)
    preview = plan(profile, before, inventory)
    existing = library.capture(io, inventory['ids'], preview.assets, dependencies(before, preview))
    preview = plan(profile, before, inventory, existing)
    required = dependencies(before, preview) | {a.identifier for a in preview.assets if a.reused}
    existing = [entry for entry in existing if entry['id'] in required]
    if preview.issues:
        raise ProtocolError('; '.join(preview.issues))
    document = {'version': 2, 'kind': KIND, 'status': 'prepared-read-only', 'before': before,
            'catalog_before': inventory, 'profile': profile.json(), 'artifacts': artifacts(preview),
            'library_before': existing,
            'validation_pending': preview.validation_pending, 'warnings': preview.warnings,
            'original_state_restored': False, 'transport_health': dict(getattr(io, 'reply_health', {}))}
    require_recovery_space(document)
    require_reversible(document, preview)
    return document


def _kind(document):
    if type(document['version']) is not int or document['version'] not in (1, 2) or document['kind'] != KIND:
        raise ValueError('Unknown profile transaction')
    if document['version'] == 2 and 'library_before' not in document:
        raise ValueError('Missing version-2 native library snapshot')
    if document['version'] == 1 and any(a.get('reused') for a in document['artifacts']['assets']):
        raise ValueError('Legacy native journal cannot claim reused assets')
    probe.validate_snapshot(document['before'])


def _complete_dependencies(document, preview):
    if 'library_before' in document:
        required = (dependencies(document['before'], preview) & set(document['catalog_before']['ids']))
        required |= {a.identifier for a in preview.assets if a.reused}
        if {e['id'] for e in document['library_before']} != required:
            raise ValueError('Incomplete existing macro dependencies')


def validate_strict(document):
    """Recompile the profile and require byte-equal artifacts.

    For save preview and apply, which need today's issues, warnings and
    required bytes. Recovery never depends on this; see validate_recovery.
    """
    try:
        _kind(document)
        preview = plan(Profile.parse(document['profile']), document['before'], document['catalog_before'],
                       document.get('library_before'))
        _complete_dependencies(document, preview)
        if preview.issues or artifacts(preview) != document['artifacts']:
            raise ValueError('Profile artifacts differ from their compiled source')
        return preview
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise ProtocolError('Invalid native profile transaction: ' + str(error)) from error


validate = validate_strict  # Save preview and experiments; recovery uses validate_recovery.


def allocation_bytes(size):
    # Matches native_macro.CompiledMacro.allocation_bytes: data plus a 256-byte header, in 256-byte pages.
    return ((size + 256 + 255) // 256) * 256


def _decoded_bindings(document):
    controls, bindings = set(document['before']['controls']), {}
    for entry in document['artifacts']['bindings']:
        if (set(entry) != {'bank', 'control', 'layer', 'function'}
                or any(type(entry[key]) is not int for key in ('bank', 'control', 'layer'))):
            raise ValueError('Malformed stored binding')
        where = Location(entry['bank'], entry['control'], entry['layer'])
        if where.bank != 1 or where.layer not in (0, 1) or where.control not in controls:
            raise ValueError('Stored binding is outside bank 1 or the control inventory')
        if where in bindings:
            raise ValueError('Duplicate stored binding location')
        function = bytes.fromhex(entry['function'])
        if len(function) != 7:
            raise ValueError('Malformed stored binding function')
        bindings[where] = function
    # recovery() indexes both layers of every changed control.
    if not bindings or any(Location(1, w.control, 1 - w.layer) not in bindings for w in bindings):
        raise ValueError('Stored bindings must come in complete companion pairs')
    return bindings


def _decoded_assets(document, catalog_ids, reserved):
    library_before = {entry['id']: entry for entry in document.get('library_before', [])}
    assets, seen = [], set()
    for entry in document['artifacts']['assets']:
        if set(entry) - {'reused'} != {'identifier', 'data', 'metadata'} or entry.get('reused', True) is not True:
            raise ValueError('Malformed stored macro asset')
        identifier, reused = entry['identifier'], 'reused' in entry
        if type(identifier) is not int or not 1 <= identifier <= MAX_ID or identifier in seen:
            raise ValueError('Invalid or duplicate stored macro ID')
        seen.add(identifier)
        data, raw = bytes.fromhex(entry['data']), bytes.fromhex(entry['metadata'])
        if not 1 <= len(data) <= MAX_MACRO_BYTES or len(raw) != memory.METADATA_SIZE:
            raise ValueError('Stored macro size is outside the storage limit')
        if reused:
            fingerprint = {'id': identifier, 'metadata': raw.hex(), 'size': len(data), 'sha256': sha256(data).hexdigest()}
            if identifier not in catalog_ids or library_before.get(identifier) != fingerprint:
                raise ValueError('A reused macro differs from its recorded library fingerprint')
        elif identifier in catalog_ids:
            raise ValueError('An uploaded macro ID was already in the catalog')
        elif identifier in reserved:
            raise ValueError('An uploaded macro ID was reserved by an existing reference')
        # Display fields come from the stored metadata (UUID, item count, name) and size.
        name = raw[20:120].split(b'\0', 1)[0].decode('utf-8', errors='replace') or f'Macro {identifier}'
        assets.append(MacroAsset(identifier, str(UUID(bytes_le=raw[:16])), name, data, raw,
                                 int.from_bytes(raw[16:20], 'little'), allocation_bytes(len(data)), reused))
    return tuple(assets)


def validate_recovery(document, path=None):
    """Decode a stored receipt for undo, restore, history and cleanup.

    Never recompiles the profile, so a receipt written by an earlier release
    stays recoverable after the compiler changes. The live identity,
    dependency and byte checks (verify_asset, library.verify) still apply.
    With `path`, an existing binding-recovery child must match the parent.
    """
    try:
        _kind(document)
        before, inventory = document['before'], document['catalog_before']
        if not isinstance(document['profile'], dict) or not isinstance(document['profile']['name'], str):
            raise ValueError('Missing profile name')
        catalog_ids = macro_ids(inventory['ids'])
        reserved = macro_ids(referenced_ids(before), references=True)
        available, slots = inventory['available_bytes'], inventory['slots']
        if (type(available) is not int or not 0 <= available <= 64 * 1024 * 1024
                or type(slots) is not int or not 1 <= slots <= 65535 or len(catalog_ids) > slots):
            raise ValueError('Invalid native macro storage inventory')
        if 'library_before' in document:
            library.validate(document['library_before'], inventory['ids'])
        preview = MacroProfilePreview(_decoded_bindings(document), _decoded_assets(document, catalog_ids, reserved),
                                      [], [], [])
        if len(catalog_ids) + len(preview.uploads) > min(slots, MAX_IDS) or preview.required_bytes > available:
            raise ValueError('Stored macros exceed the recorded native storage')
        _complete_dependencies(document, preview)
        if path is not None:
            child = Path(path).with_name('profile-binding-recovery.json')
            if child.exists():  # The parent is written first when a save is armed.
                stored = read_journal(child, nofollow=True)
                if any(stored.get(k) != v for k, v in recovery(document, preview).items()):
                    raise ValueError('Binding recovery differs from parent profile originals')
        return preview
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise ProtocolError('Invalid native profile transaction: ' + str(error)) from error


def recovery(document, preview):
    old = originals(document['before'])
    groups = {(w.bank, w.control) for w, target in preview.bindings.items() if old[w][3:] != target}
    return {'version': 1, 'product': 0xE8, 'serial': document['before']['serial'],
            'entries': [{**w.json(), 'before': old[w][3:].hex(), 'after': preview.bindings[w].hex(),
                         'reply_flag_before': old[w][2]}
                        for w in sorted(old) if (w.bank, w.control) in groups]}


def binding_dependencies(document):
    """The parent's proof for every macro its binding-recovery child restores.

    library_before already covers both layers of each changed control; IDs
    that were absent from catalog_before must still be absent. Children
    written by earlier releases carry no fingerprints of their own.
    """
    result = list(document.get('library_before', []))
    covered = {entry['id'] for entry in result} | set(document['catalog_before']['ids'])
    referenced = macro_references(raw[3:] for raw in originals(document['before']).values())
    return result + [{'id': identifier, 'absent': True} for identifier in sorted(referenced - covered)]


def require_reversible(document, preview):
    before = originals(document['before'])
    for entry in recovery(document, preview)['entries']:
        stored = Location(entry['bank'], entry['control'], entry['layer'])
        active = Location(0, entry['control'], entry['layer'])
        if before[stored][3:] != before[active][3:]:
            raise ProtocolError('Active and stored affected mappings differ; a reversible native save cannot be admitted')


def ensure_recovery(path, expected):
    if path.exists():
        stored = read_journal(path)
        if any(stored.get(k) != v for k, v in expected.items()):
            raise ProtocolError('Binding recovery differs from parent profile originals')
    else:
        durable_json(path, expected)


def verify_asset(io, asset):
    if (memory.data_size(io, asset.identifier) != len(asset.data)
            or memory.read_name(io, asset.identifier) != asset.metadata
            or memory.read_data(io, asset.identifier, len(asset.data)) != asset.data):
        raise AssetMismatch(f'Native macro {asset.identifier} ownership/data readback mismatch')


def restore(io, document, path):
    preview = validate_recovery(document, path)
    document['original_state_restored'] = False
    state.guard(io, document['before'])
    inventory = catalog(io)
    old_ids = set(document['catalog_before']['ids'])
    owned = {a.identifier for a in preview.uploads}
    if not old_ids <= set(inventory['ids']) or set(inventory['ids']) - old_ids - owned:
        raise ProtocolError('External macro catalog change; no bindings restored or objects deleted')
    library.verify(io, document.get('library_before', []))
    expected = recovery(document, preview)
    changed = False
    for entry in expected['entries']:
        current = io.read_binding_record(entry['bank'], entry['control'], entry['layer'])
        if current[3:].hex() not in (entry['before'], entry['after']):
            raise ProtocolError('An affected binding changed externally; refusing to overwrite it')
        changed |= current.hex() != (bytes((entry['bank'], entry['control'], entry['reply_flag_before']))
                                      + bytes.fromhex(entry['before'])).hex()
    recovery_path = path.with_name('profile-binding-recovery.json')
    if changed:
        ensure_recovery(recovery_path, expected)
        Programmer(io, recovery_path, document['before']['serial'],
                   set(document['before']['controls'])).restore(binding_dependencies(document))
    current = probe.snapshot(state.ReadBudget(io))
    if probe.normalized(current) != probe.normalized(document['before']):
        raise ProtocolError('Protected state changed; no native objects deleted')
    inventory = catalog(io)
    if not old_ids <= set(inventory['ids']) or set(inventory['ids']) - old_ids - owned:
        raise ProtocolError('External macro catalog change; no native objects deleted')
    failures = []
    library.verify(io, document.get('library_before', []))
    for asset in preview.uploads:
        if asset.identifier not in inventory['ids']:
            continue
        try:
            if asset.identifier in referenced_ids(current):
                raise ProtocolError('A binding still references a new macro')
            verify_asset(io, asset)
            document.update(status='deleting-owned-unreferenced-asset', deleting_id=asset.identifier)
            durable_json(path, document)
            state.guard(io, document['before'])
            io._exchange(memory.delete(asset.identifier))
        except (OSError, ValueError) as error:
            failures.append(str(error))
    document['catalog_after'] = catalog(io)
    if failures or set(document['catalog_after']['ids']) != old_ids:
        raise ProtocolError('Native profile recovery incomplete: ' + '; '.join(failures))
    document['after'] = probe.snapshot(state.ReadBudget(io))
    if probe.normalized(document['after']) != probe.normalized(document['before']):
        raise ProtocolError('Original profile state did not verify after cleanup')
    library.verify(io, document.get('library_before', []))
    document['original_state_restored'] = True


def apply(io, prepared, path, *, stopped=lambda: False):
    """Leave a verified saved profile in place, retaining explicit undo data.

    This entry point does not clear physical validation gates. The desktop
    applies native_profile_support; the acceptance runner is explicitly opt-in.
    """
    preview = validate_strict(prepared)
    require_recovery_space(prepared)
    require_reversible(prepared, preview)
    if (prepared.get('status') != 'prepared-read-only' or path.exists()
            or path.with_name('profile-bindings.json').exists()
            or path.with_name('profile-binding-recovery.json').exists()):
        raise ProtocolError('Fresh profile preparation/journal required')
    if probe.normalized(probe.snapshot(state.ReadBudget(io, stopped))) != probe.normalized(prepared['before']):
        raise ProtocolError('Mouse changed since profile preparation')
    if catalog(io) != prepared['catalog_before']:
        raise ProtocolError('Macro catalog changed since profile preparation')
    library.verify(io, prepared.get('library_before', []), stopped=stopped)
    document = deepcopy(prepared)
    document['status'] = 'armed'
    durable_json(path, document)
    ensure_recovery(path.with_name('profile-binding-recovery.json'), recovery(document, preview))
    try:
        def send(command, phase):
            if stopped(): raise InterruptedError('Native profile save cancelled')
            state.guard(io, document['before'])
            document['status'] = phase
            durable_json(path, document)
            io._exchange(command)
        for asset in preview.uploads:
            send(memory.allocate(asset.identifier, len(asset.data)), f'allocating-{asset.identifier}')
            for raw, size, builder, name in ((asset.metadata, memory.NAME_CHUNK, memory.name_chunk, 'metadata'),
                                             (asset.data, memory.CHUNK_SIZE, memory.memory_chunk, 'events')):
                for offset in range(0, len(raw), size):
                    send(builder(asset.identifier, offset, raw[offset:offset + size]),
                         f'uploading-{asset.identifier}-{name}-{offset}')
            verify_asset(io, asset)
        wanted = set(prepared['catalog_before']['ids']) | {a.identifier for a in preview.assets}
        if set(catalog(io)['ids']) != wanted:
            raise ProtocolError('Unexpected catalog after profile assets upload')
        if probe.normalized(probe.snapshot(state.ReadBudget(io, stopped))) != probe.normalized(prepared['before']):
            raise ProtocolError('Asset upload changed protected state')
        if stopped(): raise InterruptedError('Native profile save cancelled')
        document['status'] = 'saving-profile-bindings'
        durable_json(path, document)
        Programmer(io, path.with_name('profile-bindings.json'), prepared['before']['serial'],
                   set(prepared['before']['controls'])).apply(preview.bindings)
        for where, target in preview.bindings.items():
            if io.read_binding(where.bank, where.control, where.layer) != target:
                raise ProtocolError('Saved profile binding did not verify')
            if io.read_binding(0, where.control, where.layer) != target:
                raise ProtocolError('Active profile binding did not verify')
        for asset in preview.assets: verify_asset(io, asset)
        library.verify(io, prepared.get('library_before', []), stopped=stopped)
        after = probe.snapshot(state.ReadBudget(io))
        expected = deepcopy(prepared['before'])
        for field in ('records', 'all_records'):
            for entry in expected[field]:
                where = Location(1 if entry['bank'] == 0 else entry['bank'], entry['control'], entry['layer'])
                if where in preview.bindings:
                    entry['raw'] = entry['raw'][:6] + preview.bindings[where].hex()
        if probe.normalized(after) != probe.normalized(expected):
            raise ProtocolError('Profile save changed unrelated protected state')
        document.update(status='saved-readback-verified', saved_state=after,
                        transport_health=dict(getattr(io, 'reply_health', {})))
        durable_json(path, document)
        return document
    except BaseException as failure:
        document['failure'] = str(failure) or type(failure).__name__
        try:
            restore(io, document, path)
            document['status'] = 'failed-restored'
        except BaseException as recovery_error:
            document.update(status='recovery-required', recovery_error=str(recovery_error))
        document['transport_health'] = dict(getattr(io, 'reply_health', {}))
        try: durable_json(path, document)
        except (OSError, ProtocolError): pass  # Initial originals/recovery are already durable.
        raise


def undo(io, path, *, preserve_unrelated=False):
    """Recover/undo a saved or interrupted profile from its durable originals."""
    document = read_journal(path)
    validate_recovery(document, path)
    if type(preserve_unrelated) is not bool:
        raise ProtocolError('Undo scope must be an explicit boolean')
    # The binding child can finish before native asset cleanup. Keep the
    # parent discoverable throughout, including a process exit during either.
    document['status'] = 'recovery-required'
    durable_json(path, document)
    try:
        if preserve_unrelated:
            from .native_profile_undo import restore_affected
            restore_affected(io, document, path)
        else:
            restore(io, document, path)
        document['status'] = ('restored-readback-verified' if document['original_state_restored'] else
                              'affected-bindings-restored')
        document.pop('recovery_error', None)
        document['transport_health'] = dict(getattr(io, 'reply_health', {}))
        durable_json(path, document)
        return document
    except BaseException as error:
        document.update(status='recovery-required', recovery_error=str(error))
        document['transport_health'] = dict(getattr(io, 'reply_health', {}))
        try: durable_json(path, document)
        except (OSError, ProtocolError): pass
        raise
