"""Service-journal retention and the interrupted-journal list.

Journals stay where they are. Only files the service marks with
`"owner": "service"` are ever pruned; the editor's receipts and every file
written before the marker existed are kept. The scan is read-only.
"""

import fcntl
import os
from pathlib import Path
import time
from uuid import uuid4

from .durable import read_journal
from .protocol import ProtocolError

SERVICE = 'service'
KEEP = 10  # Newest finished service journals kept per kind.
ORPHAN_SECONDS = 60  # A lock file is made just before its journal is.
MAX_FILES = 4096

SUPERSEDED = 'left-to-the-next-session'  # See journaled_write.by_itself.
CHANGED_SINCE = 'changed-since-nothing-restored'  # Every value was set to something else after the write.
INTERRUPTED = frozenset({'prepared', 'restore-required', 'recovery-required'})  # Something is still to be restored.
FINISHED = frozenset({'normal-mode-restored', 'applied-readback-verified', 'rolled-back-readback-verified',
                      'restored-readback-verified', SUPERSEDED, CHANGED_SINCE})
# What the file names of the journals start with that the service writes, by kind.
SERVICE_NAMES = {'driver-mode': 'mode', 'device-setting': 'setting', 'device-settings': 'settings',
                 'device-power': 'power', 'device-extras': 'extras'}

MODE_STEP = 'Unplug and replug the receiver, or enable and disable the mouse'
# The buttons on the Mouse memory page that the next steps below send the user to.
RESTORE_BUTTON = 'Restore from journal…'
STORAGE_BUTTON = 'Manage native macro storage…'
NATIVE_STEP = f'In the editor, read the mouse on its Mouse memory page, choose {RESTORE_BUTTON} and pick this receipt'
CLEANUP_STEP = (f'In the editor, read the mouse on its Mouse memory page and choose {STORAGE_BUTTON}; '
                'no uncertain deletion is retried')


def new_journal(directory: Path, kind: str) -> Path:
    """The path of a new journal of one of SERVICE_NAMES' kinds."""
    return directory / f'{SERVICE_NAMES[kind]}-{uuid4().hex}.json'


def read(path):
    """A journal, or None when it cannot be read as one. Never follows a link."""
    try:
        return read_journal(path, nofollow=True)
    except (OSError, ProtocolError):
        return None


def _paths(directory, pattern):
    try:
        paths = sorted(Path(directory).glob(pattern))
    except OSError:
        return []
    return paths[:MAX_FILES]


def finished(path, document):
    """After a durable status write: prune that kind if a service journal finished."""
    if (document.get('owner') == SERVICE and document.get('kind') in SERVICE_NAMES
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
    for path in _paths(directory, SERVICE_NAMES[kind] + '-*.json'):
        if finished_now is not None and path.name == finished_now.name:
            keep -= 1
            continue
        document = read(path)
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
    """Remove leftover transaction .lock files whose matching .json journal is gone.

    A new one may belong to an operation on the other mouse that has yet to take it or to write its journal.
    """
    for lock_path in _paths(directory, '*.lock'):
        try:
            age = time.time() - lock_path.lstat().st_mtime
        except OSError:
            continue
        if age > ORPHAN_SECONDS and not lock_path.with_suffix('.json').exists():
            _unlink_lock(lock_path)


def _entry(path, document, step):
    return {'path': str(path), 'kind': document.get('kind') or 'button-bindings',
            'status': document.get('status'), 'next_step': step}


def _recover_step(path, document):
    product = document.get('product')
    command = (f'gillete recover --product {product:x} {path}' if type(product) is int
               else f'gillete recover --product <id> {path}')
    return f'Restore it with: {command} (or {RESTORE_BUTTON} on the Mouse memory page)'


def native_status(path, document):
    """Older Undo operations only marked the child before restoring bindings."""
    status = document.get('status')
    if status == 'saved-readback-verified':
        child = read(path.with_name('profile-binding-recovery.json'))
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
        document = read(path)
        if document is None or document.get('version') != 1:
            continue
        kind, status = document.get('kind'), document.get('status')
        if kind == 'driver-mode':
            if status in ('prepared', 'driver-mode-active') and path.name not in owned:
                result.append(_entry(path, document, MODE_STEP))
        elif kind in (None, 'device-setting', 'device-settings', 'device-power', 'device-extras'):
            if kind is None and not isinstance(document.get('entries'), list):
                continue
            if status in INTERRUPTED:
                result.append(_entry(path, document, _recover_step(path, document)))
    for path in _paths(directory, '*/profile.json'):
        document = read(path)
        if not document or document.get('kind') != 'native-macro-profile-transaction':
            continue
        status = native_status(path, document)
        if isinstance(status, str) and (status in ('armed', 'saving-profile-bindings',
                                                  'deleting-owned-unreferenced-asset', 'recovery-required')
                                         or status.startswith(('allocating-', 'uploading-'))):
            result.append(_entry(path, dict(document, status=status), NATIVE_STEP))
    for path in _paths(directory, '*/cleanup.json'):
        document = read(path)
        status = document and document.get('status')
        if (document and document.get('kind') == 'native-managed-macro-cleanup' and isinstance(status, str)
                and (status in ('armed', 'cleanup-incomplete') or status.startswith('deleting-'))):
            result.append(_entry(path, document, CLEANUP_STEP))
    return sorted(result, key=lambda entry: entry['path'])
