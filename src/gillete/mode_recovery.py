"""Returns mice to their normal input mode that a crash or a failed session left in driver mode."""

import asyncio
from dataclasses import dataclass, field
import logging
import math
import time

from .activity import ActivityWatch
from .device_session import recover_device_mode
from .durable import journal_directory, read_journal
from .protocol import unreachable_error
from .session_errors import describe


BACKOFF_SECONDS = 30
MAX_BACKOFF_SECONDS = 300
# While the service stops there is no later pass. systemd waits 20 s for all of it.
LAST_TRY_PAUSES = (0, 1, 1)


logger = logging.getLogger(__name__)


@dataclass
class Record:
    """Leftover recovery for one discovered device."""
    examined: set = field(default_factory=set)  # Lease names already checked.
    scanned: tuple | None = None                # The journal-directory state last scanned.
    error: str = ''
    failures: int = 0
    retry_at: float = 0
    wait_for_input: bool = False


class ModeRecovery:
    def __init__(self, supervisor, on_wake):
        self.supervisor = supervisor
        self.activity = ActivityWatch(on_wake=on_wake)
        # Keyed by Device.plugged, so a replug starts from scratch.
        self.records: dict[tuple, Record] = {}

    def error(self, model) -> str:
        return next((record.error for key, record in self.records.items() if key[0] == model and record.error), '')

    def due_in(self) -> float:
        """Seconds until the next timed try, or infinity: none is owed, or only once the mouse is used."""
        now = time.monotonic()
        return min((record.retry_at - now for (model, *_), record in self.records.items()
                    if record.retry_at and not record.wait_for_input and not self.left_to_session(model)),
                   default=math.inf)

    def left_to_session(self, model) -> bool:
        """Whether a session of the mouse runs, or starts as soon as the mouse is used. It recovers any
        leftover lease itself (DeviceSession.run)."""
        supervisor = self.supervisor
        return (model in supervisor.sessions
                or model in supervisor.requested and supervisor.retries[model].wake_at is not None)

    def of(self, model):
        return [(key, record) for key, record in self.records.items() if model is None or key[0] == model]

    def retry_now(self, model=None):
        for key, record in self.of(model):
            self.activity.disarm(key)
            record.wait_for_input, record.retry_at = False, 0

    def session_ready(self, model):
        """The mouse's own session recovered whatever was left."""
        for key, record in self.of(model):
            self.activity.disarm(key)
            record.wait_for_input, record.failures, record.retry_at = False, 0, 0
            self.clear_error(record, model)

    def clear_error(self, record, model):
        message, record.error = record.error, ''
        if message and self.supervisor.errors.get(model) == message:
            self.supervisor.errors.pop(model)

    def due(self, key, record, scan) -> bool:
        model, product, *_ = key
        if product is None or record.scanned == scan or self.left_to_session(model):
            return False
        if record.wait_for_input:
            if not self.activity.active(key):
                return False
            self.activity.disarm(key)
            record.wait_for_input, record.retry_at = False, 0
            return True
        return time.monotonic() >= record.retry_at

    def failed(self, key, record, device, error):
        record.error = 'Driver-mode recovery failed: ' + (str(error) or type(error).__name__)
        if unreachable_error(error) and self.activity.arm(key, device):
            record.wait_for_input, record.retry_at = True, 0
        else:
            record.failures += 1
            record.retry_at = time.monotonic() + min(MAX_BACKOFF_SECONDS, BACKOFF_SECONDS * 2 ** (record.failures - 1))
        self.supervisor.errors.setdefault(device.model, record.error)

    async def recover(self, devices):
        """Return mice with no live session to normal mode.

        Runs off the event loop through the transport a session would open, so
        the usual rediscovery, identity checks and hidraw lock apply. Leases a
        live session holds are skipped, and so is every mouse of a model that
        has a session (an enable in flight included). A device is rescanned only
        after the journal directory or the set of held leases changes; a failure
        is recorded for that device and retried after BACKOFF_SECONDS, then after
        twice as long each time, up to MAX_BACKOFF_SECONDS.
        """
        supervisor = self.supervisor
        if supervisor.shutdown.is_set() or supervisor.sleep.suspended or not supervisor.seat.active:
            return
        state, owned = journal_directory(), supervisor.leases()
        try:
            scan = (state.stat().st_mtime_ns, frozenset(owned))
        except OSError:
            scan = (None, frozenset(owned))  # No journal directory yet, so no lease to recover.
        keys = set()
        for device in devices:
            key = device.plugged
            keys.add(key)
            record = self.records.setdefault(key, Record())
            if not self.due(key, record, scan):
                continue
            try:
                examined = await asyncio.to_thread(recover_device_mode, device, state, owned | record.examined)
            except Exception as error:
                self.failed(key, record, device, error)
                continue
            record.examined.update(examined)  # Never reopen the mouse for another serial's lease.
            record.scanned, record.failures, record.retry_at, record.wait_for_input = scan, 0, 0, False
            self.activity.disarm(key)
            self.clear_error(record, device.model)
        for key in set(self.records) - keys:
            # A replugged mouse is checked again from scratch.
            self.activity.disarm(key)
            self.clear_error(self.records.pop(key), key[0])
            supervisor.snapshots.pop(key[0], None)
            supervisor.activity.disarm(key[0])
            supervisor.retry_now(key[0])

    async def hand_back(self, sessions, devices):
        """The service is stopping and its sessions have ended: a last look at every mouse, also one
        whose session ended earlier and could not release it."""
        for model, session in sessions.items():
            if session.error:
                logger.warning('%s: session ended with an error while the service stopped: %s', model, session.error)
        await asyncio.gather(*map(self.last_tries, devices))

    async def last_tries(self, device):
        """Return the mouse to normal mode if a lease is still owed. Without one it is not even opened."""
        state = journal_directory()
        examined = self.records.get(device.plugged, Record()).examined
        problem = ''
        for pause in LAST_TRY_PAUSES:
            await asyncio.sleep(pause)
            try:
                names = await asyncio.to_thread(recover_device_mode, device, state, examined)
                if any(read_journal(state / name)['status'] == 'normal-mode-restored' for name in names):
                    logger.info('%s: back in its normal mode', device.model)
                return
            except Exception as error:
                problem = describe(error)
        logger.warning('%s: may still be in driver mode (%s). The next start of the service sees to it.',
                       device.model, problem)

    def close(self):
        self.activity.close_all()
