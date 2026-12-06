"""Read-only desktop preparation and explicit native profile save/undo."""

from . import hardware
from . import native_profile_transaction as tx
from .model import MODELS
from .memory_access import require_idle
from .native_macro_probe import MacroHID
from .onboard import Location
from .protocol import ProtocolError
from .service import socket_path
from .settings import SPECS


def _transport(device):
    selected = hardware.transport(device)
    return MacroHID(selected.path, selected.product)


def eligible(snapshot):
    return (snapshot is not None and snapshot.product == 0xE8 and snapshot.model == MODELS[1]
            and snapshot.bank == snapshot.active == 1 and tuple(snapshot.assigned) == (1,))


def prepare_review(device, snapshot, profile):
    if not eligible(snapshot) or device.product_id != snapshot.product or device.model != snapshot.model:
        raise ProtocolError('Native macro review currently requires the V3 receiver with only active slot 1 assigned')
    require_idle(device.model, path=socket_path())
    # Rediscover this exact physical transport; never use a cached hidraw path.
    with _transport(device) as io:
        document = tx.prepare(io, profile)
    before = document['before']
    if (before['serial'] != snapshot.serial or before['firmware'] != snapshot.metadata.get('firmware')
            or before['controls'] != sorted(snapshot.controls)
            or before['settings'] != {name: snapshot.settings.get(name) for name in SPECS}
            or any(bytes.fromhex(entry['raw']) != snapshot.records.get(Location(entry['bank'], entry['control'], entry['layer']))
                   for entry in before['records'] if entry['bank'] == snapshot.bank)):
        raise ProtocolError('Mouse state changed since inspection; read the mouse again before native macro review')
    preview = tx.validate_strict(document)
    if not preview.assets:
        raise ProtocolError('This profile has no native macro candidates; use the ordinary Save to Mouse preview')
    return document


def save_review(device, prepared, path):
    from .native_profile_support import save_issues
    issues = save_issues(prepared)
    if issues:
        raise ProtocolError('Native macro save blocked: ' + '; '.join(issues))
    if device.product_id != prepared['before']['product'] or device.model != MODELS[1]:
        raise ProtocolError('Selected device differs from the native macro preview')
    require_idle(device.model, path=socket_path())
    with _transport(device) as io:
        try:
            return tx.apply(io, prepared, path)
        except (OSError, ValueError) as error:
            if path.exists():
                raise ProtocolError(f'Native save failed: {error}. Recovery journal: {path}') from error
            raise


def restore_review(device, path):
    document = hardware.read_journal(path)
    tx.validate_recovery(document, path)
    if device.product_id != document['before']['product'] or device.model != MODELS[1]:
        raise ProtocolError('Selected device differs from the native macro recovery identity')
    require_idle(device.model, path=socket_path())
    # Recovery remains available even if a later release tightens save gates.
    with _transport(device) as io:
        try: return tx.undo(io, path, preserve_unrelated=True)
        except (OSError, ValueError) as error:
            raise ProtocolError(f'Native undo failed: {error}. Recovery journal: {path}') from error


def prepare_library(device, snapshot):
    from . import native_cleanup
    if not eligible(snapshot) or device.product_id != snapshot.product or device.model != snapshot.model:
        raise ProtocolError('Managed macro storage requires the V3 receiver and only active slot1')
    require_idle(device.model, path=socket_path())
    with _transport(device) as io:
        result = native_cleanup.prepare(io, hardware.journal_directory())
    before = result['before']
    if (before['serial'] != snapshot.serial or before['firmware'] != snapshot.metadata.get('firmware')
            or before['controls'] != sorted(snapshot.controls)
            or before['settings'] != {name: snapshot.settings.get(name) for name in SPECS}
            or any(bytes.fromhex(entry['raw']) != snapshot.records.get(Location(entry['bank'], entry['control'], entry['layer']))
                   for entry in before['records'] if entry['bank'] == snapshot.bank)):
        raise ProtocolError('Mouse state changed since inspection; read it again before storage review')
    return result


def cleanup_review(device, prepared, selected, path, *, acknowledge_undo=False,
                   stopped=lambda: False, progress=lambda message: None):
    from . import native_cleanup
    if device.product_id != 0xE8 or device.model != MODELS[1]:
        raise ProtocolError('Selected device differs from managed storage review')
    require_idle(device.model, path=socket_path())
    with _transport(device) as io:
        try:
            return native_cleanup.apply(io, prepared, selected, path, hardware.journal_directory(),
                acknowledge_undo=acknowledge_undo, stopped=stopped, progress=progress)
        except (OSError, ValueError, InterruptedError) as error:
            receipt = f'Receipt: {path}' if path.exists() else 'No deletion receipt was created.'
            raise ProtocolError(f'Cleanup stopped: {error}. Review storage again; no uncertain deletion is retried. {receipt}') from error
