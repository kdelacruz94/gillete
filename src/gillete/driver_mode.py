"""Journaled temporary driver-mode ownership; never changes stored bindings."""

from pathlib import Path

from .hardware import read_journal
from .journals import finished
from .onboard import durable_json
from .protocol import Command, DeviceUnavailable, ProtocolError


class ModeLease:
    def __init__(self, io, journal: Path, owner=None):
        # owner="service" marks a daemon session's lease, so it can be pruned once finished.
        self.io, self.path, self.owner = io, journal, owner
        self.document = None

    def mode(self):
        return self.io.execute(Command(0, 0x84, bytes(2)))

    def set_mode(self, value: bytes):
        if value not in (b'\0\0', b'\x03\0'):
            raise ProtocolError('Only normal and driver modes are supported')
        self.io._exchange(Command(0, 4, value))
        if self.mode() != value:
            raise ProtocolError('Device mode readback mismatch')

    def record(self, status):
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
        self.document = {'version': 1, 'kind': 'driver-mode', 'product': self.io.product,
                         'serial': serial, 'before': original.hex(), 'status': 'prepared',
                         **({'owner': self.owner} if self.owner else {})}
        durable_json(self.path, self.document)
        try:
            self.set_mode(b'\x03\0')
            self.record('driver-mode-active')
        except BaseException as primary:
            # Even an acknowledgment timeout may follow a successful mode SET.
            try:
                self.restore()
            except Exception as rollback_error:
                if isinstance(primary, ProtocolError) and not isinstance(primary, DeviceUnavailable):
                    raise ProtocolError(f'{primary}; mode rollback failed: {rollback_error}') from primary
                raise
            raise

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
        self.record('normal-mode-restored')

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
        try:
            document = read_journal(path)
        except FileNotFoundError:
            continue  # Pruned since the glob; pruning only removes finished leases.
        if (document.get('kind') != 'driver-mode' or document.get('status') not in UNFINISHED
                or document.get('product') != product):
            continue
        with open_transport() as io:
            if io.device_serial() == document.get('serial'):
                ModeLease(io, path).restore()
        examined.append(path.name)
    return examined
