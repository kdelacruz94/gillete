"""Bounded inert fingerprints for existing dependencies and byte-exact reuse."""

from hashlib import sha256
import time

from .dpi_probe import ReadBudget
from . import macro_memory as memory
from .macro_reads import MAX_ID, MAX_IDS, MAX_MACRO_BYTES, catalog
from .native_macro_plan import MacroAsset
from .protocol import DeviceUnavailable, ProtocolError

MAX_REFERENCES = 1024  # Every binding of every bank on the largest inventory.


class LibraryReads(ReadBudget):
    def __init__(self, io, stopped=lambda: False):
        super().__init__(io, stopped)
        self.remaining, self.deadline = 8192, time.monotonic() + 240


def fingerprint(io, identifier, *, metadata=None):
    size = memory.data_size(io, identifier)
    raw_name = memory.read_name(io, identifier) if metadata is None else metadata
    data = memory.read_data(io, identifier, size)
    return {'id': identifier, 'metadata': raw_name.hex(), 'size': size, 'sha256': sha256(data).hexdigest()}


def validate(entries, catalog_ids):
    try:
        if not isinstance(entries, list) or len(entries) > MAX_IDS:
            raise ValueError('Invalid library snapshot size')
        seen = set()
        for entry in entries:
            if (set(entry) != {'id', 'metadata', 'size', 'sha256'} or type(entry['id']) is not int
                    or entry['id'] not in catalog_ids or entry['id'] in seen
                    or type(entry['size']) is not int or not 1 <= entry['size'] <= MAX_MACRO_BYTES
                    or len(bytes.fromhex(entry['metadata'])) != 250
                    or len(entry['sha256']) != 64 or len(bytes.fromhex(entry['sha256'])) != 32):
                raise ValueError('Invalid library fingerprint')
            seen.add(entry['id'])
    except (KeyError, ValueError, TypeError, AttributeError) as error:
        raise ProtocolError('Invalid native macro library snapshot') from error


def reusable(entries, templates):
    result = []
    for entry in entries:
        for asset in templates:
            if (entry['metadata'] == asset.metadata.hex() and entry['size'] == len(asset.data)
                    and entry['sha256'] == sha256(asset.data).hexdigest()):
                result.append(MacroAsset(entry['id'], asset.guid, asset.name, asset.data, asset.metadata,
                                         asset.items, asset.allocation_bytes, True))
                break
    return result


def capture(io, catalog_ids, templates, required_ids):
    reads = LibraryReads(io)
    expected_metadata = {a.metadata for a in templates}
    entries = []
    for identifier in sorted(catalog_ids):
        name = memory.read_name(reads, identifier)
        if identifier in required_ids or name in expected_metadata:
            entries.append(fingerprint(reads, identifier, metadata=name))
    return entries


def verify(io, entries, *, stopped=lambda: False):
    reads = LibraryReads(io, stopped)
    for entry in entries:
        if fingerprint(reads, entry['id']) != entry:
            raise ProtocolError(f'Existing native macro {entry["id"]} changed; no dependency overwrite is permitted')


def _getters(io):
    """The getter-only adapter on the caller's already-locked handle.

    A plain binding transport keeps its own allowlist; macro getters go
    through stored_native.Reads instead. Each use gets a fresh read budget.
    """
    from .stored_native import Reads
    return Reads(io)


def capture_references(io, identifiers):
    """Record what each macro a binding journal can restore looks like now.

    A present macro gets the same fingerprint the catalog checks use; an ID
    absent from the catalog is recorded as absent, so a later reuse is caught.
    """
    present = set(catalog(_getters(io))['ids'])
    return [fingerprint(_getters(io), identifier) if identifier in present else {'id': identifier, 'absent': True}
            for identifier in sorted(identifiers)]


def validate_references(entries):
    """Check binding-journal dependency records: fingerprints or absences."""
    try:
        if not isinstance(entries, list) or len(entries) > MAX_REFERENCES:
            raise ValueError('Invalid macro dependency list size')
        seen = set()
        for entry in entries:
            if type(entry['id']) is not int or not 1 <= entry['id'] <= MAX_ID or entry['id'] in seen:
                raise ValueError('Invalid macro dependency ID')
            if set(entry) == {'id', 'absent'}:
                if entry['absent'] is not True:
                    raise ValueError('Invalid macro absence record')
            else:
                validate([entry], {entry['id']})
            seen.add(entry['id'])
    except (KeyError, ValueError, TypeError, AttributeError) as error:
        raise ProtocolError('Invalid recovery metadata: macro dependencies') from error


def verify_references(io, identifiers, records):
    """Refuse unless every referenced macro is exactly as recorded."""
    def changed(identifier):
        return ProtocolError(f'Macro {identifier} changed since this journal was written')
    for identifier in sorted(identifiers):
        if identifier not in records:
            raise changed(identifier)
    present = set(catalog(_getters(io))['ids'])
    for identifier in sorted(identifiers):
        record = records[identifier]
        if record.get('absent'):
            if identifier in present:
                raise changed(identifier)
            continue
        if identifier not in present:
            raise changed(identifier)
        try:
            current = fingerprint(_getters(io), identifier)
        except DeviceUnavailable:
            raise
        except ProtocolError as error:
            raise changed(identifier) from error
        if current != record:
            raise changed(identifier)
