"""Journaled temporary driver-mode ownership; never changes stored bindings."""

from pathlib import Path

from .durable import durable_json, read_journal
from .journals import finished, read as read_safe_journal
from .protocol import Command, JournalUnfinished, ModeNotHeld, ProtocolError, unanswered


class ModeLease:
    def __init__(self, io, journal: Path, owner=None):
        # owner="service" marks a daemon session's lease, so it can be pruned once finished.
        self.io, self.path, self.owner = io, journal, owner
        self.document = None

    @property
    def owed(self) -> bool:
        """Driver mode was, or may have been, set and is not verifiably undone yet."""
        return self.document is not None and self.document.get('status') != 'normal-mode-restored'

    def mode(self):
        return self.io.execute(Command(0, 0x84, bytes(2)))

    def set_mode(self, value: bytes):
        if value not in (b'\0\0', b'\x03\0'):
            raise ProtocolError('Only normal and driver modes are supported')
        self.io._exchange(Command(0, 4, value))
        if self.mode() != value:
            raise ModeNotHeld('Device mode readback mismatch')

    def record(self, status):
        assert self.document is not None
        self.document['status'] = status
        durable_json(self.path, self.document)
        finished(self.path, self.document)

    def enter(self):
        if self.path.exists():
            raise ProtocolError('Mode journal already exists; recover it before starting another session')
        serial = self.io.device_serial()
        original = self.mode()
        if original != b'\0\0':
            raise ProtocolError('Mouse is already in another mode; no ownership was taken')
        document = {'version': 1, 'kind': 'driver-mode', 'product': self.io.product,
                    'serial': serial, 'before': original.hex(), 'status': 'prepared',
                    **({'owner': self.owner} if self.owner else {})}
        durable_json(self.path, document)
        self.document = document  # Only now is anything owed: without a journal the mode is not touched.
        try:
            self.set_mode(b'\x03\0')
            self.record('driver-mode-active')
        except BaseException as primary:
            # Even an acknowledgment timeout may follow a successful mode SET.
            try:
                self.restore()
            except Exception as rollback_error:
                # A permanent failure stays the reported one: a rollback the mouse did
                # not answer must not make it look like something a retry can solve.
                if (isinstance(primary, ProtocolError) and not unanswered(primary)
                        and not isinstance(primary, ModeNotHeld)):
                    raise ProtocolError(f'{primary}; mode rollback failed: {rollback_error}') from primary
                raise
            raise

    def resume(self):
        """Take driver mode again after this lease's own mouse slept or restarted.

        The journal already says driver mode is active, so an interruption at any
        point here is recovered exactly like one during the session itself. Only
        the mouse this lease was taken on, answering in normal mode, is changed.
        """
        if self.document is None or self.document.get('status') != 'driver-mode-active':
            raise ProtocolError('Driver mode is not owned by this session')
        if self.io.device_serial() != self.document.get('serial'):
            raise ProtocolError('Another mouse answered; driver mode was not resumed')
        current = self.mode()
        if current == b'\x03\0':
            return
        if current != b'\0\0':
            raise ProtocolError('Unexpected current mode; driver mode was not resumed')
        self.set_mode(b'\x03\0')

    def restore(self):
        document = self.document if self.document is not None else read_journal(self.path)
        if (document.get('kind') != 'driver-mode' or document.get('product') != self.io.product
                or document.get('serial') != self.io.device_serial() or document.get('before') != '0000'):
            raise ProtocolError('Mode recovery identity or original mode is invalid')
        self.document = document
        current = self.mode()
        if current not in (b'\0\0', b'\x03\0'):
            raise ProtocolError('Unexpected current mode; recovery journal retained')
        if current != b'\0\0':
            self.set_mode(b'\0\0')
        try:
            self.record('normal-mode-restored')
        except OSError as error:
            raise JournalUnfinished('The mouse is back in normal mode, but its recovery journal could not be '
                                    f'updated: {error}') from error

    def __enter__(self):
        self.enter()
        return self

    def __exit__(self, *_):
        self.restore()


UNFINISHED = ('prepared', 'driver-mode-active')


def recover_leases(state: Path, product, open_transport, skip=()):
    """Return a mouse to normal mode from leases an interrupted owner left behind.

    Only this app's leases for `product` at prepared or driver-mode-active are
    considered, and never one named in `skip` (leases live sessions hold). The
    serial must match before any mode write; ModeLease.restore reads the current
    mode first and writes normal mode only if the mouse is in driver mode. No
    binding journal is restored. Returns the lease names it opened the mouse for.
    """
    skip = {Path(p).name for p in skip}
    examined = []
    for path in sorted(Path(state).glob('mode-*.json')):
        if path.name in skip:
            continue
        document = read_safe_journal(path)
        if (document is None or document.get('kind') != 'driver-mode'
                or document.get('status') not in UNFINISHED
                or document.get('product') != product):
            continue
        with open_transport() as io:
            if io.device_serial() == document.get('serial'):
                ModeLease(io, path).restore()
        examined.append(path.name)
    return examined
