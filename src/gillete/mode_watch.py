"""Knows whether the mouse is awake and in driver mode, and puts it back there after a sleep.

A sleep usually returns the mouse to its normal mode, in which its buttons send
whatever is stored on it. Presses are held back until driver mode is confirmed.
"""

import asyncio
import logging
import math
import time

from .mouse_snapshot import profile_slots
from .protocol import Command, ProtocolError, unanswered
from .session_errors import ModeReset, held_buttons_error


logger = logging.getLogger(__name__)

# Input after a pause this long is checked against the mouse's mode even if no
# link-down/link-up notice arrived. Receiver link notices handle actual sleeps
# and off/on cycles immediately, so active reading pauses under 5 minutes need
# no radio mode checks.
IDLE_GAP_SECONDS = 300
# An awake mouse answers that check in tens of milliseconds. Input waits this
# long for the answer, so the first press after a pause is still translated.
WAKE_PROBE_SECONDS = .3
# A mouse waking from sleep sends input at once, but its receiver can answer
# "timeout" for several seconds after that. Until the mode is confirmed, the
# pointer keeps moving and new presses are held back; the check backs off up to
# WAKE_RETRY_MAX_SECONDS for WAKE_GRACE_SECONDS before giving up.
WAKE_RETRY_SECONDS = .25
WAKE_RETRY_MAX_SECONDS = 2.0
WAKE_GRACE_SECONDS = 15
# Most sleeps end with the mouse back in normal mode. Driver mode is then taken
# again in place, once no button is down: a key held across the switch would
# never be released in the kernel. This is how often that is looked at.
WAKE_RELEASE_SECONDS = .03
# Receiver link-down notices cancel held controls and macros at once with no
# radio traffic. Only probe when a hold or macro stays active with no fresh
# mouse input for this long.
HELD_CHECK_SECONDS = 15


class ModeWatch:
    def __init__(self, session):
        self.session = session
        self.sleeping = False
        self.linked = True  # By the receiver's last notice; input can arrive before the next one.
        self.needs_check = False
        # Long ago, until the session routes input: a report from before the takeover was sent in normal mode.
        self.last_input_at = -math.inf
        # When driver mode was last resumed in place. Reports read before that
        # were sent in normal mode, where a side button can look like another.
        self.resumed_at = 0.0
        # Driver mode was resumed, but not yet what else a mouse can lose while it is off.
        self.unsettled = False
        # The mode check after an input gap, while it runs; see resync.
        self.check: asyncio.Task | None = None
        self.held_activity = asyncio.Event()

    @property
    def waking(self) -> bool:
        return self.check is not None and not self.check.done()

    @property
    def confirmed(self) -> bool:
        """False from a sleep, a link notice or a long pause until the mouse confirms driver mode."""
        return not (self.sleeping or self.needs_check or self.waking)

    def link_down(self) -> bool:
        """The receiver reported the mouse asleep; True if that is news."""
        news = not self.sleeping
        self.sleeping, self.needs_check, self.linked = True, True, False
        self.cancel()
        return news

    def link_up(self):
        if self.sleeping:
            logger.debug('%s: mouse radio link up', self.session.device.model)
        self.sleeping, self.needs_check, self.linked = False, True, True

    async def input_arrived(self, timestamp):
        """The mouse was used: check its mode first if it may have changed.

        An awake mouse answers within WAKE_PROBE_SECONDS, so its first press is
        still translated. A slower check goes on by itself.
        """
        if self.sleeping:
            logger.debug('%s: mouse awake', self.session.device.model)
            self.sleeping = False
        if self.check is None and (timestamp - self.last_input_at > IDLE_GAP_SECONDS or self.needs_check):
            self.needs_check = False
            check = self.start()
            await asyncio.wait((check,), timeout=WAKE_PROBE_SECONDS)
            self.finish()
        self.last_input_at = timestamp

    def start(self) -> asyncio.Task:
        self.check = check = asyncio.create_task(self.resync())

        def finished(task):
            if not task.cancelled() and task.exception() is not None:
                self.session.fail(task.exception())
        check.add_done_callback(finished)
        return check

    def cancel(self):
        if self.check is not None and not self.check.done():
            self.check.cancel()

    def finish(self):
        """Clear a check that is over, raising what it raised."""
        if self.check is not None and self.check.done():
            check, self.check = self.check, None
            if not check.cancelled():
                check.result()

    async def verify(self):
        session = self.session
        assert session.io is not None
        mode = await session.hardware_call(session.io.execute, Command(0, 0x84, bytes(2)))
        if mode == b'\0\0':
            raise ModeReset('Mouse returned to normal mode or restarted; reconnecting')
        if mode != b'\3\0':
            raise ProtocolError('Unexpected mouse mode; recovery requires attention')

    def resume(self):
        """Worker thread: repeat a cached reconnect's checks (serial, onboard slot), then set driver mode."""
        io, lease, snapshot = self.session.io, self.session.lease, self.session.snapshot
        assert lease is not None and io is not None and snapshot is not None
        serial, slots = io.device_serial(), profile_slots(io)
        if serial != snapshot.serial or slots != (snapshot.assigned, snapshot.active):
            raise ModeReset('Mouse restarted with another identity or onboard slot; reconnecting')
        try:
            lease.resume()
        finally:  # A lost reply can follow a mode change, too.
            self.resumed_at = time.monotonic()

    async def confirm(self, deadline):
        """Driver mode is on, or is on again. The grab and the virtual devices stay
        in place, so nothing the mouse sends in normal mode reaches the desktop."""
        session, started = self.session, time.monotonic()
        try:
            await self.verify()
        except ModeReset:
            if not session.resumable():
                raise
            if not await self.take_again(deadline):
                return
        if not self.unsettled:
            return
        # While it was off, the side plate may have been swapped without a notice.
        await session.read_side_plate()
        # In normal mode the mouse's own DPI buttons change its DPI.
        await session.restore_dpi()
        # It may have been switched off, not asleep.
        await session.restore_sensor()
        self.unsettled = False
        logger.info('%s: driver mode resumed after waking in %.0f ms', session.device.model,
                    (time.monotonic() - started) * 1000)

    async def take_again(self, deadline) -> bool:
        """Set driver mode once no button is down. False if the mouse fell asleep first."""
        session = self.session
        while held := await session.hardware_call(session.inputs.held_keys):
            if self.sleeping:
                return False
            if time.monotonic() >= deadline:
                raise held_buttons_error(held)
            await asyncio.sleep(WAKE_RELEASE_SECONDS)
        self.unsettled = True
        try:
            await session.hardware_call(self.resume)
        except ProtocolError as error:
            if unanswered(error) or isinstance(error, ModeReset):
                raise
            # Anything unexpected: the full setup reports a real problem the
            # way it always has, after this session restored what it owns.
            raise ModeReset(f'Driver mode could not be resumed in place ({error}); reconnecting') from error
        return True

    async def resync(self):
        """Confirm driver mode after a sleep or long gap, waiting out a waking mouse.

        Unreachable, busy, timeout and damaged replies are retried with progressive
        backoff for up to WAKE_GRACE_SECONDS. A mouse back in normal mode has
        driver mode resumed in place. Any other error ends the session.
        """
        deadline = time.monotonic() + WAKE_GRACE_SECONDS
        attempts = 0
        while not self.sleeping:
            attempts += 1
            try:
                await self.confirm(deadline)
            except Exception as error:
                if self.sleeping:
                    return
                if not unanswered(error) or time.monotonic() >= deadline:
                    raise
            else:
                if attempts > 1:
                    logger.info('%s: mouse answered again after waking (%d checks)', self.session.device.model, attempts)
                self.session.mode_confirmed()
                return
            await asyncio.sleep(min(WAKE_RETRY_MAX_SECONDS, WAKE_RETRY_SECONDS * 2 ** min(attempts - 1, 3)))

    async def watch_held(self, engine):
        """While a hold or macro is active but the mouse is silent, check that it is still there.

        Link-down notices already cancel held controls with no radio traffic.
        An idle session sleeps on held_activity with no periodic wakeups. One
        lost or damaged answer says little, so the mouse is asked a second time
        before the session ends and the button held right now with it.
        """
        while not self.session.stop_requested.is_set():
            if not engine.generating:
                self.held_activity.clear()
                await self.held_activity.wait()
                continue
            await asyncio.sleep(HELD_CHECK_SECONDS)
            if not self.silent(engine):
                continue
            try:
                await self.verify()
            except ProtocolError as error:
                if not unanswered(error):
                    raise
                await asyncio.sleep(WAKE_RETRY_SECONDS)
                if self.silent(engine):
                    await self.verify()

    def silent(self, engine) -> bool:
        """Whether something is held or plays while the mouse, though awake, sends nothing."""
        return (engine.generating and not self.sleeping and not self.waking
                and time.monotonic() - self.last_input_at >= HELD_CHECK_SECONDS)
