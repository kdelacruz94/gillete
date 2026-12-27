"""Runs one session per enabled mouse and decides when a failed one is tried again.

The rest of the service asks this module which mice are enabled, which are
running, and to stop or release them. A session itself never restarts.
"""

import asyncio
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import logging
import time

from .activity import ActivityWatch
from .devices import discover
from .hotplug import Arrivals, HotplugWatch
from .macros import key_label
from .mode_recovery import ModeRecovery
from .protocol import ProtocolError
from .session_errors import SessionInterrupted, describe
from .wakeups import woken


RETRY_BASE_SECONDS = 5
RETRY_MAX_SECONDS = 30
# A failed session's mouse is watched for real wake input (see activity.py).
# Watched, a mouse that is asleep, off or had a button held is retried on its
# first wake report, this soon after the failure (growing to
# WAKE_RETRY_MAX_SECONDS while wake attempts keep failing), and other failures
# after the usual backoff once it has been used. A sleeping/unreachable mouse
# skips short timed retries altogether and uses this 24-hour fallback so
# Gillete never sends periodic radio probes to an idle mouse.
WAKE_RETRY_SECONDS = 1
WAKE_RETRY_MAX_SECONDS = 5
IDLE_RETRY_MAX_SECONDS = 86400
# How often the supervisor runs a fallback discovery sweep when steady-state
# (all requested mice have live ready sessions, no startup/recovery timer is
# pending, and Linux netlink hotplug is active) versus while transitioning.
SUPERVISE_ACTIVE_SECONDS = 0.5
SUPERVISE_IDLE_SECONDS = 60.0
# A virtual keymap Hyprland dropped with the desktop session active is
# retried; this many such retries within the window drop the mouse. Only
# failures in a row count: a session that kept its keymap this long was
# repaired, however often Hyprland is reloaded.
KEYMAP_RETRY_LIMIT = 4
KEYMAP_RETRY_SECONDS = 120
KEYMAP_HELD_SECONDS = 2
ONE_TRANSPORT = 'Connect exactly one transport for this mouse'


logger = logging.getLogger(__name__)


@dataclass
class Retry:
    """One mouse's reconnect state, from a failure until it is ready again."""
    count: int = 0
    at: float = 0
    # The last error logged at info level; a repeat is only a debug line.
    logged: str = ''
    # The earliest time a report from the mouse may start a session.
    wake_at: float | None = None
    # When the current outage began, to log how long reconnecting took.
    down_since: float | None = None
    # Consecutive failures of sessions that input from the mouse started; only
    # these lengthen the wait for the next one (a long sleep does not).
    woken: bool = False
    woken_failures: int = 0
    keymap_failures: list[float] = field(default_factory=list)
    # When the running session, or the one that just ended, was seen to be ready.
    ready_at: float | None = None


class Supervisor:
    def __init__(self, coordinator, sleep, seat, *, create_session: Callable, restore_shortcut: Callable[[], Awaitable],
                 start_saved: Callable[[], Awaitable], starting: Callable[[], bool],
                 on_dropped: Callable[[str, str], None] | None = None):
        self.coordinator, self.sleep, self.seat = coordinator, sleep, seat
        self.create_session = create_session
        self.restore_shortcut = restore_shortcut
        self.start_saved, self.starting = start_saved, starting
        self.on_dropped = on_dropped
        self.requested: set[str] = set()
        self.sessions: dict = {}
        self.tasks: dict[str, asyncio.Task] = {}
        self.errors: dict[str, str] = {}
        self.retries: defaultdict[str, Retry] = defaultdict(Retry)
        # The last full read of each mouse, reused when the same mouse
        # reconnects (DeviceSession.inspect_mouse).
        self.snapshots: dict = {}
        # When each mouse's polling rate was last written, so that a reconnect does not forget it.
        self.polling_writes: dict[str, float] = {}
        self.devices: list = []  # What the last discovery found.
        # Requested mice that it did not find, or found twice.
        self.absent: set[str] = set()
        # Held while a finished session is collected or a mouse is enabled:
        # deciding what a failure means waits for logind and Hyprland.
        self.books = asyncio.Lock()
        self.judging = ''  # The mouse whose session has ended while that decision is still being made.
        self.wake = asyncio.Event()
        self.shutdown = asyncio.Event()
        self.activity = ActivityWatch(on_wake=self.wake.set)
        self.hotplug = HotplugWatch(self.wake.set)
        self.arrivals = Arrivals()
        self.opening: set[str] = set()  # Mice whose device nodes udev has not opened to us yet.
        self.modes = ModeRecovery(self, on_wake=self.wake.set)
        self.clock = time.monotonic

    # What the rest of the service asks.

    def finished(self, model) -> bool:
        return model in self.tasks and self.tasks[model].done()

    def running(self, model):
        """The mouse's session, unless it has ended and only waits to be collected."""
        return None if self.finished(model) else self.sessions.get(model)

    def leases(self) -> set[str]:
        """Journal paths of the driver-mode leases sessions hold."""
        return {str(session.lease.path) for session in self.sessions.values() if session.lease}

    async def request(self, model):
        """Enable: start afresh, forgetting earlier failures."""
        async with self.books:
            if self.finished(model):
                await self.collect(model, self.tasks[model])
            self.requested.add(model)
            self.errors.pop(model, None)
            # An explicit enable reads the mouse in full: its memory may have been
            # changed while it was disabled.
            self.snapshots.pop(model, None)
            self.forget_outage(model)
        self.wake.set()

    def withdraw(self, model):
        """Disable: no further session. A running one is asked to stop."""
        if model in self.requested and model not in self.sessions and model != self.judging:
            self.errors.pop(model, None)  # It only said what the mouse was waiting for.
        self.requested.discard(model)
        self.forget_outage(model)
        self.wake.set()
        if model in self.sessions:
            self.sessions[model].stop_requested.set()

    def stop_all(self):
        """Ask every session to stop and restore its mouse; requests are kept."""
        for session in self.sessions.values():
            session.stop_requested.set()

    def give_back(self, error) -> bool:
        """End every session that has taken its mouse over, with this error. False if there was none."""
        taken = [session for session in self.sessions.values() if session.ready and not session.stop_requested.is_set()]
        for session in taken:
            session.fail(error)
        return bool(taken)

    async def settled(self, seconds):
        """Wait for stopped sessions to finish restoring their mice, but not forever."""
        tasks = {task for model, task in self.tasks.items() if self.sessions[model].stop_requested.is_set()}
        if tasks:
            _done, late = await asyncio.wait(tasks, timeout=seconds)
            if late:
                logger.warning('%d of %d mice were not released within %s s', len(late), len(tasks), seconds)

    async def stop_session(self, session, identity, reason, error):
        """Stop one mouse fail-closed with the error, and detach its engine."""
        if session is not None:
            session.fail(error if isinstance(error, SessionInterrupted) else ProtocolError(reason + describe(error)))
        if identity in self.coordinator.engines:
            try:
                await self.coordinator.detach(identity)
            except Exception:
                # The session's teardown closes its virtual device.
                logger.warning('An engine could not be detached after a failure', exc_info=True)

    async def stop_identity(self, identity, reason, error):
        session = next((s for s in self.sessions.values()
                        if s.device.identity == identity), None)
        await self.stop_session(session, identity, reason, error)

    async def release_engines(self, label):
        """Cancel every engine's output; a session that cannot release is stopped.

        Returns the (model, reason) failures.
        """
        failures = []
        async with self.coordinator.lock:
            for identity, engine in list(self.coordinator.engines.items()):
                model = getattr(engine, 'model', identity)
                try:
                    await engine.cancel(preserve_pointer=False)
                except Exception as error:
                    failures.append((model, describe(error)))
                    continue
                # Never report success while the ledger still holds a key.
                ledger = engine.ledger
                if ledger is not None and (held := sorted({code for codes in ledger.owners.values() for code in codes})):
                    failures.append((model, 'Still holding ' + ', '.join(map(key_label, held))))
        for model, reason in failures:
            # Closing the session's virtual device makes the kernel release
            # whatever this engine could not.
            session = self.sessions.get(model)
            if session is not None:
                session.action_error = label + reason
                session.stop_requested.set()
        return failures

    # Retry policy.

    def forget_outage(self, model):
        """Enabled, disabled or dropped: a clean slate, except that keymap failures still count."""
        self.retries[model] = Retry(keymap_failures=self.retries[model].keymap_failures)
        self.activity.disarm(model)

    def retry_now(self, model=None):
        """The desktop or the mouse came back: try again without waiting out the backoff."""
        for item in tuple(self.retries) if model is None else (model,):
            retry = self.retries[item]
            retry.count, retry.at, retry.logged, retry.wake_at = 0, 0, '', None
        self.modes.retry_now(model)
        self.wake.set()

    def keymap_retry_exhausted(self, model):
        """Record a keymap retry; True on the limit-th within the window."""
        now, retry = self.clock(), self.retries[model]
        repaired = retry.ready_at is not None and now - retry.ready_at >= KEYMAP_HELD_SECONDS
        earlier = [] if repaired else [at for at in retry.keymap_failures if now - at < KEYMAP_RETRY_SECONDS]
        retry.keymap_failures = [*earlier, now]
        return len(retry.keymap_failures) >= KEYMAP_RETRY_LIMIT

    def schedule_retry(self, model, session):
        """Decide when, and on what, a retryable failure is tried again."""
        retry, now = self.retries[model], time.monotonic()
        retry.count += 1
        if retry.down_since is None:
            retry.down_since = now
        retry.woken_failures = retry.woken_failures + 1 if retry.woken else 0
        backoff = RETRY_BASE_SECONDS * 2 ** (retry.count - 1)
        delay = min(RETRY_MAX_SECONDS, backoff)
        pace = getattr(session, 'retry_pace', 'backoff')
        device = session.device
        if pace == 'now' and retry.count == 1:
            delay, retry.wake_at = 0, None
        elif device is not None and self.activity.arm(model, device, wake_on_release=(pace == 'on-release')):
            # Watched: a genuine wake report from the mouse starts the retry.
            retry.wake_at = now + (delay if pace == 'backoff' else
                                   min(WAKE_RETRY_MAX_SECONDS, WAKE_RETRY_SECONDS * 2 ** max(0, retry.woken_failures - 3)))
            # A sleeping/unreachable mouse waits passively rather than
            # burning battery on 5s..300s periodic RF wake probes.
            delay = IDLE_RETRY_MAX_SECONDS if pace == 'on-activity' else min(IDLE_RETRY_MAX_SECONDS, backoff)
        else:
            retry.wake_at = None
        retry.at = now + delay
        log = logger.debug if retry.logged == self.errors[model] else logger.info
        retry.logged = self.errors[model]
        log('%s: session will retry %s: %s', model,
            f'in {delay} s' if retry.wake_at is None else 'when the mouse is used again', retry.logged)

    # Running sessions.

    async def collect(self, model, task):
        """Take a finished session off the books and settle what happens next. The caller holds `books`."""
        session = self.sessions.pop(model)
        self.tasks.pop(model)
        try:
            task.result()
        except asyncio.CancelledError:
            session.error, session.retryable = 'Mouse session was cancelled', False
        except Exception as error:
            # An exception escaping run() has no verified cleanup outcome.
            session.error, session.retryable = describe(error), False
            logger.error('%s: session escaped its cleanup', model, exc_info=error)
        if not session.error:
            self.forget_outage(model)
            logger.info('%s: session stopped', model)
            return
        self.errors[model], self.judging = session.error, model
        try:
            outcome = await self.classify(model, session)
        finally:
            self.judging = ''
        if outcome == 'dropped':
            self.forget_outage(model)
            logger.warning('%s: session dropped: %s', model, self.errors[model])
            if self.on_dropped is not None:
                self.on_dropped(model, self.errors[model])
        elif model not in self.requested:  # Disabled, before or while the failure was judged.
            self.forget_outage(model)
            logger.info('%s: session stopped with an error: %s', model, self.errors[model])
            if session.retryable:  # Nothing is left to retry, or to see to.
                self.errors.pop(model)
        elif outcome == 'paused':
            retry = self.retries[model]
            retry.count, retry.logged, retry.at = 0, '', time.monotonic() + RETRY_BASE_SECONDS
            logger.info('%s: session paused: %s', model, self.errors[model])
        else:
            self.schedule_retry(model, session)

    def drop(self, model) -> str:
        """Give up on the mouse, unless the user already disabled it."""
        if model not in self.requested:
            return 'retry'
        self.requested.discard(model)
        return 'dropped'

    async def classify(self, model, session) -> str:
        """'dropped' if the failure is permanent, 'paused' if only the desktop session is away, or 'retry'."""
        if session.retryable and session.retry_reason == 'keymap':
            if self.keymap_retry_exhausted(model):
                self.errors[model] += f' (repeated {KEYMAP_RETRY_LIMIT} times in {KEYMAP_RETRY_SECONDS // 60} minutes)'
                return self.drop(model)
            # A Hyprland reload also clears the binds: put the stop chord
            # back now (the rebuilt session confirms it again before
            # reading input).
            await self.restore_shortcut()
        elif not session.retryable:
            if session.seat_sensitive and await self.seat.interrupted():
                self.errors[model] = 'Paused while the desktop session was inactive: ' + session.error
                return 'paused'
            if session.seat_sensitive and self.arrivals.recent(model):
                return 'retry'  # A node that came up after the others is not open to us yet.
            return self.drop(model)
        return 'retry'

    def mark_ready(self, model):
        self.errors.pop(model, None)
        retry = self.retries[model]
        retry.count, retry.logged, retry.wake_at, retry.woken_failures = 0, '', None, 0
        if retry.ready_at is None:
            retry.ready_at = self.clock()
        self.modes.session_ready(model)
        if retry.down_since is not None:
            logger.info('%s: session ready again after %.1f s', model, time.monotonic() - retry.down_since)
            retry.down_since = None

    def due(self, model) -> bool:
        """Whether the mouse may be tried now: its time came, or it was used."""
        retry, now = self.retries[model], time.monotonic()
        if now >= retry.at:
            retry.woken = False
            return True
        if retry.wake_at is None or now < retry.wake_at or not self.activity.active(model):
            return False
        retry.woken = True
        logger.debug('%s: the mouse sent input; retrying now', model)
        return True

    def can_start(self) -> bool:
        return (not self.sleep.suspended and self.seat.active and self.sleep.ready
                and self.coordinator.available and not self.coordinator.focus_pending)

    def start(self, model, device):
        session = self.create_session(model, device)
        self.activity.disarm(model)
        retry = self.retries[model]
        retry.ready_at = None
        session.quiet_retry_error = retry.logged
        session.snapshot_cache = self.snapshots
        session.polling_writes = self.polling_writes
        self.sessions[model] = session
        task = asyncio.create_task(session.run())
        task.add_done_callback(lambda _t: self.wake.set())
        self.tasks[model] = task
        (logger.debug if retry.logged else logger.info)('%s: session starting', model)

    async def step(self):
        """One pass: collect finished sessions, recover leftovers, start what is due."""
        await self.start_saved()
        for model in list(self.tasks):
            async with self.books:
                if model not in self.tasks:
                    continue  # An Enable collected it while this waited.
                if self.sessions[model].ready:
                    self.mark_ready(model)
                if self.finished(model):
                    await self.collect(model, self.tasks[model])
        self.devices = devices = await asyncio.to_thread(discover)
        self.arrivals.update(devices)
        self.opening = {device.model for device in devices if self.arrivals.opening(device)}
        await self.modes.recover([device for device in devices if device.model not in self.opening])
        if not self.coordinator.available:
            self.stop_all()
        if self.coordinator.prepared is None:
            return  # No configuration loaded: no session can start.
        found = Counter(device.model for device in devices)
        self.absent = {model for model in self.requested if found[model] != 1}
        for model in list(self.requested):
            if model in self.sessions:
                if found[model] > 1 and self.sessions[model].ready and self.sessions[model].sleeping:
                    # It did not fall asleep: it uses its cable now, and nothing remaps it there.
                    self.sessions[model].fail(SessionInterrupted(ONE_TRANSPORT))
                continue
            if not self.seat.active:
                self.errors.setdefault(model, 'Waiting for the desktop session to become active')
            elif not self.coordinator.available:
                self.errors.setdefault(model, 'Waiting for Hyprland')
            if model in self.opening:
                self.errors.setdefault(model, 'Waiting for access to the mouse')
                continue
            if not self.can_start() or not self.due(model):
                continue
            matches = [device for device in devices if device.model == model]
            if len(matches) == 1:
                self.start(model, matches[0])
            else:
                self.errors[model] = ONE_TRANSPORT if matches else 'Mouse not connected'

    def idle(self) -> bool:
        """True when steady-state: all requested mice are ready or parked passively,
        nothing is starting, and no short timed retry is active."""
        if self.sleep.suspended or not self.seat.active:
            return True
        if not self.hotplug.active or self.starting() or not self.coordinator.available:
            return False
        now = time.monotonic()
        for model in self.requested:
            if model in self.sessions:
                # One that became ready during this pass is only marked ready by the next.
                if not self.sessions[model].ready or self.retries[model].ready_at is None or self.finished(model):
                    return False
                continue
            if model in self.absent:
                continue  # Plugging it in, or one of the two out, is a hotplug notice.
            # A mouse waiting passively on ActivityWatch needs no 0.5 s poll;
            # ActivityWatch sets the wake event immediately on real input.
            retry = self.retries[model]
            if retry.wake_at is None or not self.activity.watching(model) or now >= retry.at:
                return False
        return not self.opening

    def pause(self) -> float:
        """How long until the next pass, unless something wakes the supervisor first."""
        if not self.idle():
            return SUPERVISE_ACTIVE_SECONDS
        if self.sleep.suspended or not self.seat.active:
            return SUPERVISE_IDLE_SECONDS  # Nothing is recovered until then.
        return min(SUPERVISE_IDLE_SECONDS, max(SUPERVISE_ACTIVE_SECONDS, self.modes.due_in()))

    async def run(self):
        while not self.shutdown.is_set():
            self.hotplug.start()  # Again after a failure; until it works, idle() keeps the short interval.
            await self.step()
            await woken(self.wake, self.pause(), self.shutdown)

    def check_keymaps(self):
        """Hyprland reloaded or changed a layout: every session looks at its own virtual keyboard."""
        for session in self.sessions.values():
            session.keymap_wake.set()

    def close(self):
        """Stop watching; sessions are asked to stop, not waited for."""
        self.stop_all()
        self.activity.close_all()
        self.modes.close()
        self.hotplug.close()
