"""Service-journal retention and the interrupted-journal list.

Journals stay where they are. Only files the service marks with
`"owner": "service"` are ever pruned; the editor's receipts and every file
written before the marker existed are kept. The scan is read-only.
"""

import fcntl
import json
import os
from pathlib import Path
import stat

SERVICE = 'service'
KEEP = 10  # Newest finished service journals kept per kind.
MAX_BYTES = 1024 * 1024  # Matches hardware.read_journal.
MAX_FILES = 4096

FINISHED = frozenset({'normal-mode-restored', 'applied-readback-verified', 'rolled-back-readback-verified',
                      'restored-readback-verified'})
SERVICE_KINDS = frozenset({'driver-mode', 'device-setting', 'device-settings', 'device-power', 'device-extras'})

MODE_STEP = 'Unplug and replug the receiver, or enable and disable the mouse'
NATIVE_STEP = ('Undo or recover it from the native save view: '
               'on the mouse page choose Restore from recovery journal and pick this receipt')
CLEANUP_STEP = 'Reopen Storage review for this mouse; no uncertain deletion is retried'


def _read(path):
    """A regular, bounded JSON object, or None. Never follows a link."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            return None
        with os.fdopen(descriptor, 'rb', closefd=False) as stream:
            raw = stream.read(MAX_BYTES + 1)
    except OSError:
        return None
    finally:
        os.close(descriptor)
    if len(raw) > MAX_BYTES:
        return None
    try:
        document = json.loads(raw)
    except (UnicodeError, ValueError):
        return None
    return document if isinstance(document, dict) else None


def _paths(directory, pattern):
    try:
        paths = sorted(Path(directory).glob(pattern))
    except OSError:
        return []
    return paths[:MAX_FILES]


def finished(path, document):
    """After a durable status write: prune that kind if a service journal finished."""
    if (document.get('owner') == SERVICE and document.get('kind') in SERVICE_KINDS
            and document.get('status') in FINISHED):
        try:
            prune(Path(path).parent, document['kind'], finished_now=Path(path))
        except OSError:
            pass  # Retention never affects the operation that just finished.


def prune(directory, kind, keep=KEEP, finished_now=None):
    """Delete finished service journals of one kind beyond the newest `keep`.

    `finished_now`, the journal that just finished, always counts as kept.
    """
    candidates = []
    for path in _paths(directory, '*.json'):
        if finished_now is not None and path.name == finished_now.name:
            keep -= 1
            continue
        document = _read(path)
        if (document is None or document.get('owner') != SERVICE or document.get('kind') != kind
                or document.get('status') not in FINISHED):
            continue
        try:
            candidates.append((path.lstat().st_mtime_ns, path.name, path))
        except OSError:
            continue
    candidates.sort(reverse=True)
    removed = []
    for _, _, path in candidates[max(0, keep):]:
        try:
            path.unlink()
            removed.append(path)
        except FileNotFoundError:
            pass
        _unlink_lock(path.with_suffix('.lock'))
    _prune_orphan_locks(directory)
    return removed


def _unlink_lock(lock_path: Path):
    """Unlink a finished/orphaned .lock file only if no process currently holds it."""
    try:
        fd = os.open(lock_path, os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW)
    except OSError:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return
    except OSError:
        return
    else:
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass
    finally:
        os.close(fd)


def _prune_orphan_locks(directory):
    """Remove leftover transaction .lock files whose matching .json journal is gone."""
    for lock_path in _paths(directory, '*.lock'):
        if not lock_path.with_suffix('.json').exists():
            _unlink_lock(lock_path)


def _entry(path, document, step):
    return {'path': str(path), 'kind': document.get('kind') or 'button-bindings',
            'status': document.get('status'), 'next_step': step}


def _recover_step(path, document):
    product = document.get('product')
    command = (f'gillete recover --product {product:x} {path}' if type(product) is int
               else f'gillete recover --product <id> {path}')
    return f'Restore it with: {command} (or Restore from recovery journal on the mouse page)'


def native_status(path, document):
    """Older Undo operations only marked the child before restoring bindings."""
    status = document.get('status')
    if status == 'saved-readback-verified':
        child = _read(path.with_name('profile-binding-recovery.json'))
        # Even a verified child leaves parent-level verification and cleanup.
        if (child and child.get('version') == 1 and isinstance(child.get('entries'), list)
                and child.get('status') in ('restore-required', 'restored-readback-verified')):
            return 'recovery-required'
    return status


def scan_interrupted(directory, owned_leases=()):
    """Non-terminal journals in the managed layouts, with each kind's next step.

    Top-level journals (mode leases, button-binding saves, device settings) and
    native save and cleanup receipts one folder down. A mode lease a live
    session holds (`owned_leases`, from the daemon's status) is not listed.
    """
    owned = {Path(p).name for p in owned_leases}  # mode-<uuid>.json names are unique.
    result = []
    for path in _paths(directory, '*.json'):
        document = _read(path)
        if document is None or document.get('version') != 1:
            continue
        kind, status = document.get('kind'), document.get('status')
        if kind == 'driver-mode':
            if status in ('prepared', 'driver-mode-active') and path.name not in owned:
                result.append(_entry(path, document, MODE_STEP))
        elif kind in (None, 'device-setting', 'device-settings', 'device-power', 'device-extras'):
            if kind is None and not isinstance(document.get('entries'), list):
                continue
            if status in ('prepared', 'restore-required', 'recovery-required'):
                result.append(_entry(path, document, _recover_step(path, document)))
    for path in _paths(directory, '*/profile.json'):
        document = _read(path)
        if not document or document.get('kind') != 'native-macro-profile-transaction':
            continue
        status = native_status(path, document)
        if isinstance(status, str) and (status in ('armed', 'saving-profile-bindings',
                                                  'deleting-owned-unreferenced-asset', 'recovery-required')
                                         or status.startswith(('allocating-', 'uploading-'))):
            result.append(_entry(path, dict(document, status=status), NATIVE_STEP))
    for path in _paths(directory, '*/cleanup.json'):
        document = _read(path)
        status = document and document.get('status')
        if (document and document.get('kind') == 'native-managed-macro-cleanup' and isinstance(status, str)
                and (status in ('armed', 'cleanup-incomplete') or status.startswith('deleting-'))):
            result.append(_entry(path, document, CLEANUP_STEP))
    return sorted(result, key=lambda entry: entry['path'])
