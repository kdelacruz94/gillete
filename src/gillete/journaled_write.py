"""One way to change registers on a mouse so every original byte stays recoverable.

DPI and polling, power and lighting, scroll and sensor, and the single-register
button commands all go through JournaledWrite. Subclasses describe registers;
the order of operations exists only here:

1. Lock the journal and refuse one that already exists.
2. Guard: the same mouse, in the input mode the caller expects.
3. Read the originals and journal them on disk before the first setter.
4. Write, then read the whole group back.
5. On any failure guard again and write the originals back. If that fails too,
   RecoveryRequired names the journal, which still holds every original byte.

A setter whose acknowledgement was lost may still have been applied, so it is
never resent and always included in the rollback. The wheel mode is the one
register that is sent again after it was acknowledged: see SETTLE_SECONDS.

The restore of an interrupted change comes later, perhaps after the user has chosen
another value: a register that holds neither its original nor what the change wrote
keeps its value. The journal gets that value too, before the restore writes anything, because
the restore can be cut off as well. Restoring any other journal is an undo somebody chose, and complete.
"""

from collections.abc import Iterable, Mapping
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, sleep
from typing import Any

from .durable import durable_json, journal_lock, read_journal
from .journals import CHANGED_SINCE, INTERRUPTED, SUPERSEDED, finished
from .protocol import Command, ProtocolError, RecoveryRequired, WriteInterrupted, unanswered


NORMAL_MODE, DRIVER_MODE = 0, 3

# From precision tactile to tactile the V3 reports free spin for its first 40 to 80 ms. And for up to 0.2 s
# after a change of the wheel mode it acknowledges the next one without doing it.
# A wheel mode that is not there yet is read again for this long, and sent again at this interval, before it
# counts as a mismatch.
SETTLE_SECONDS, RESEND_SECONDS = .5, .15


class ModeChanged(ProtocolError):
    """The mouse is not in the input mode this change was meant for: it restarted."""


def by_itself(write, *args):
    """Run a change that nobody reviewed: a saved DPI put back, a profile's polling rate, a button's DPI step.

    When the mouse goes away in the middle, it has the value from before or the one it should have. Either
    is one it may have, and the next session reads which: it makes a change of its own again, and a button
    is pressed again. So the mouse is not given up and nothing is left to restore. An answer with any other
    value still needs a person.
    """
    try:
        return write(*args)
    except RecoveryRequired as error:
        if not unanswered(error.__cause__) and not isinstance(error.__cause__, ModeChanged):
            raise
        if error.journal is not None:
            try:
                document = read_journal(error.journal)
                document['status'] = SUPERSEDED
                durable_json(error.journal, document)
                finished(error.journal, document)
            except (OSError, ValueError):
                pass  # It stays in the list of interrupted changes, which does no harm.
        raise WriteInterrupted(f'The mouse went away while it was being changed: {error.__cause__}') from error


class JournaledWrite:
    kind: str     # The journal's kind; recovery.restore dispatches on it.
    label: str    # Starts this family's messages: "<label> recovery required: <path>".
    subject: str  # What stays read-only on the cable.
    products: tuple[int, ...] = (0xB4, 0xE8)
    # name -> (category, setter, getter, query payload, ...) in write order.
    specs: Mapping[str, tuple[Any, ...]] = {}

    def __init__(self, io, journal: Path, serial: str, mode: int = NORMAL_MODE, owner: str | None = None):
        # owner="service" marks a daemon receipt, so it can be pruned once finished.
        self.io, self.path, self.serial = io, journal, serial
        self.mode, self.owner = mode, owner

    # What a subclass may refine.

    def validate(self, values: dict[str, bytes]):
        raise NotImplementedError

    def get(self, name: str) -> bytes:
        category, _setter, getter, payload = self.specs[name][:4]
        return self.io._exchange(Command(category, getter, payload))

    def wire(self, name: str, value: bytes) -> bytes:
        return value

    def send(self, name: str, value: bytes):
        category, setter = self.specs[name][:2]
        self.io._exchange(Command(category, setter, self.wire(name, value)))

    def matches(self, actual: dict[str, bytes], expected: dict[str, bytes]) -> bool:
        return actual == expected

    def body(self, before: dict[str, bytes], after: dict[str, bytes]) -> dict:
        return {'before': {name: raw.hex() for name, raw in before.items()},
                'after': {name: raw.hex() for name, raw in after.items()}}

    def journaled(self, document: dict, which: str) -> dict[str, bytes]:
        """The values `body` recorded: 'before' or 'after'."""
        return {name: bytes.fromhex(raw) for name, raw in document[which].items()}

    def together(self, names: set[str]) -> set[str]:
        """The registers to write when these change."""
        return names

    def matches_target(self, document: dict) -> bool:
        """Extra identity a journal must share with this transaction."""
        return True

    # The shared procedure.

    def refuse_unsupported(self):
        if self.io.product == 0xE7:
            raise ProtocolError(f'Wired {self.subject} writes still need hardware validation')
        if self.io.product not in self.products:
            raise ProtocolError(f'{self.label} writes are supported only on the wireless V2 and V3 receivers')

    def guard(self):
        self.refuse_unsupported()
        if not self.serial or self.io.device_serial() != self.serial:
            raise ProtocolError(f'{self.label} identity differs from the connected mouse')
        if (self.mode not in (NORMAL_MODE, DRIVER_MODE)
                or self.io.execute(Command(0, 0x84, bytes(2))) != bytes((self.mode, 0))):
            raise ModeChanged(f'Mouse input mode changed before the {self.label.lower()} operation')

    @contextmanager
    def operation(self):
        """The lock, a fresh journal path and a guarded mouse, for one change."""
        with journal_lock(self.path):
            if self.path.exists():
                raise ProtocolError(f'{self.label} journal already exists; use a new path')
            self.guard()
            yield

    def read(self, names: Iterable[str]) -> dict[str, bytes]:
        wanted = set(names)
        return {name: self.get(name) for name in self.specs if name in wanted}

    def write(self, values: dict[str, bytes], selected=None):
        sent = [name for name in self.specs if name in values and (selected is None or name in selected)]
        for name in sent:
            self.send(name, values[name])
        # Check the entire group after the last write, not only the ACK or each
        # immediate response. A later command may alter an earlier one.
        began = monotonic()
        deadline, resend = began + (SETTLE_SECONDS if 'wheel_mode' in sent else 0), began + RESEND_SECONDS
        while not self.matches(self.read(values), values):
            now = monotonic()
            if now >= deadline:
                raise ProtocolError(f'{self.label} readback mismatch')
            if now >= resend:
                self.send('wheel_mode', values['wheel_mode'])
                resend = now + RESEND_SECONDS
            sleep(.02)

    def record(self, document: dict, status: str):
        document['status'] = status
        durable_json(self.path, document)
        finished(self.path, document)

    def commit(self, before: dict[str, bytes], after: dict[str, bytes], selected=None) -> dict:
        """Steps 3 to 5, inside operation(), for originals the caller just read."""
        document = {'version': 1, 'kind': self.kind, 'product': self.io.product, 'serial': self.serial,
                    'status': 'prepared', **self.body(before, after),
                    **({'owner': self.owner} if self.owner else {})}
        durable_json(self.path, document)
        try:
            self.write(after, selected)
            self.record(document, 'applied-readback-verified')
        except BaseException:
            self.roll_back(document, before)
            raise
        return document

    def roll_back(self, document: dict, before: dict[str, bytes]):
        try:
            self.guard()
            self.write(before)
        except BaseException as error:
            try:
                document.update(status='restore-required', restore_failure=str(error))
                durable_json(self.path, document)
            except OSError:
                pass  # The prepared journal already holds every original byte.
            raise RecoveryRequired(f'{self.label} recovery required: {self.path}', self.path) from error
        try:
            self.record(document, 'rolled-back-readback-verified')
        except OSError:
            pass  # As above; the mouse itself is back to its originals.

    def restore(self, document: dict) -> dict:
        """Write the originals of a journal of this kind back. `changed_since` in it names what kept a newer value."""
        if (type(document.get('version')) is not int or document.get('version') != 1
                or document.get('kind') != self.kind or document.get('serial') != self.serial
                or document.get('product') != self.io.product or not self.matches_target(document)):
            raise ProtocolError(f'Invalid {self.label.lower()} recovery identity')
        try:
            before = self.journaled(document, 'before')
            after = self.journaled(document, 'after') if 'after' in document else {}
            # From a restore that was cut off. Journals of older releases have none.
            recorded = {name: bytes.fromhex(raw) for name, raw in document.get('kept', {}).items() if name in before}
        except (KeyError, TypeError, ValueError, AttributeError) as error:
            raise ProtocolError(f'Malformed {self.label.lower()} recovery values') from error
        if not before:
            raise ProtocolError(f'{self.label} recovery journal contains no values')
        self.validate(before)
        with journal_lock(self.path):
            self.guard()
            current = self.read(before)
            kept = {}
            if document.get('status') in INTERRUPTED:
                kept = {name: current[name] for name in self.changed_since(before, after, current)}
                lost = {name: recorded[name] for name in self.overwritten(recorded.keys() - kept.keys(), current, before)}
                if lost:
                    self.validate({**before, **lost})
                    kept |= lost
            document['changed_since'] = sorted(kept)
            document['kept'] = {name: raw.hex() for name, raw in kept.items()}
            self.record(document, 'restore-required')
            if kept.keys() < before.keys():
                self.write({**before, **kept}, self.together(before.keys() - kept.keys()))
            self.record(document, 'restored-readback-verified' if kept.keys() < before.keys() else CHANGED_SINCE)
        return document

    def changed_since(self, before, after, current) -> set[str]:
        """The registers with a value that the journaled change did not find or leave there."""
        return {name for name in after if name in before and not any(
            self.matches({name: current[name]}, {name: known[name]}) for known in (before, after))}

    def overwritten(self, names, current, before) -> set[str]:
        """Those of `names` that a restore may have replaced by writing `before` to another register."""
        return set()


class DraftWrite(JournaledWrite):
    """A change given as a draft: only the fields it sets, encoded against what the mouse holds."""

    def requested(self, draft) -> list[str]:
        raise NotImplementedError

    def encode(self, draft, before: dict[str, bytes]) -> dict[str, bytes]:
        raise NotImplementedError

    def apply(self, draft) -> dict:
        self.refuse_unsupported()
        names = self.requested(draft)
        if not names:
            return {'status': 'unchanged'}
        with self.operation():
            before = self.read(names)
            after = self.encode(draft, before)
            # Only changed registers are journaled, so a rollback touches nothing else.
            changed = self.together({name for name in names
                                     if not self.matches({name: before[name]}, {name: after[name]})})
            if not changed:
                return {'status': 'unchanged'}
            before, after = ({name: values[name] for name in names if name in changed} for values in (before, after))
            # An original that restore() would refuse to write back is never overwritten.
            self.validate(before)
            self.validate(after)
            return self.commit(before, after)
