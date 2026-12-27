"""Durable private files: atomic JSON, bounded journal reads and per-journal locks.

The lowest layer of every journaled operation. Nothing here talks to a mouse.
"""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import stat
import tempfile
import time

from .protocol import ProtocolError


MAX_JOURNAL_BYTES = 1024 * 1024


def journal_directory() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local/state")) / "gillete/onboard"


def runtime_directory() -> Path:
    """Private files that last as long as the login. Unlike /tmp, nothing cleans it meanwhile."""
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")


def encoded(document: dict) -> bytes:
    """The exact bytes durable_json writes, for a caller that must keep a file under a limit."""
    return (json.dumps(document, indent=2) + "\n").encode()


def durable_json(path: Path, document: dict):
    write_atomic(path, encoded(document))


def write_atomic(path: Path, data: bytes):
    """Replace a file in one step: after a crash it holds the old bytes or the new ones, never a mix.

    A link (as dotfile managers make) stays one: the file it points to is replaced.
    """
    if path.is_symlink():
        path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(prefix=".gillete-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(name, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(name).unlink(missing_ok=True)


def read_journal(path: Path, *, nofollow: bool = False) -> dict:
    """A journal of a known version. Its status, if it has one, is text."""
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | (os.O_NOFOLLOW if nofollow else 0)
    descriptor = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ProtocolError("Recovery journal must be a regular file")
        with os.fdopen(descriptor, "rb", closefd=False) as file:
            raw = file.read(MAX_JOURNAL_BYTES + 1)
    finally:
        os.close(descriptor)
    if len(raw) > MAX_JOURNAL_BYTES:
        raise ProtocolError("Oversized recovery journal")
    try:
        document = json.loads(raw)
    except (UnicodeError, ValueError, RecursionError) as error:
        raise ProtocolError(f"Malformed recovery journal: {error}") from error
    version = document.get('version') if isinstance(document, dict) else None
    if (not isinstance(document, dict) or type(version) is not int
            or version != 1 and not (version == 2 and document.get('kind') == 'native-macro-profile-transaction')
            or not isinstance(document.get('status', ''), str)):
        raise ProtocolError("Unsupported recovery journal")
    return document


@contextmanager
def file_lock(path: Path, *, timeout: float = 0, busy: str = ''):
    """Hold a lock file, waiting up to `timeout` seconds for the program that has it.

    Then raises TimeoutError(busy) for a person to read, or BlockingIOError without a message.
    """
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, 'w') as lock:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    if busy:
                        raise TimeoutError(busy) from None
                    raise
            time.sleep(.05)
        yield


def journal_lock(path: Path):
    """Hold the lock file beside a journal. Raises BlockingIOError when another operation has it."""
    return file_lock(path.with_suffix('.lock'))
