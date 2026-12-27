"""Applies a profile's own polling rate, without wearing the mouse's flash.

The rate is stored on the mouse, so every change is a flash write:
- Stepping UP (e.g., 125 -> 1000 Hz entering a game) settles briefly to filter
  transient focus flashes.
- Stepping DOWN (e.g., 1000 -> 125 Hz leaving a game) waits longer so quick
  alt-tabs never write to the mouse.
- Minimum write spacing caps total writes even under rapid rule changes.
"""

import asyncio
from collections import Counter
import logging
import time

from .journaled_write import by_itself
from .protocol import ProtocolError
from .session_errors import describe, ends_session
from .settings import decode_polling


STEP_UP_SECONDS = 1.5
STEP_DOWN_SECONDS = 15.0
MIN_WRITE_INTERVAL_SECONDS = 10.0
# A write that failed is tried again, this many times in all, until a profile asks for another rate.
ATTEMPTS = 3
FAILED = 'Could not switch profile polling rate: '


logger = logging.getLogger(__name__)


class ProfilePolling:
    def __init__(self, session):
        self.session = session
        self.current: int | None = None
        self.changed = asyncio.Event()
        self.failures: Counter[int] = Counter()  # In a row, by rate.

    def seed(self, snapshot):
        """The rate a fresh inspection read. Without one it is unknown, and set_polling reads it first."""
        if snapshot is None:
            self.current = None
            return
        try:
            self.current = decode_polling(bytes.fromhex(snapshot.settings['polling']), self.session.device.product_id)
        except (KeyError, ValueError, ProtocolError):
            self.current = None

    def written(self, hz, *, wrote=True):
        self.current = hz
        if wrote:
            self.session.polling_writes[self.session.device.model] = time.monotonic()

    def wanted(self) -> int | None:
        """The rate the active profile asks for, if it is not the current one and can be set now."""
        session = self.session
        if session.polling_target is None or not session.ready or not session.mode.confirmed:
            return None
        target = session.polling_target(session.engine.profile.id)
        return None if target == self.current else target

    def settle_seconds(self, target, now) -> float:
        """How long the choice must hold before it is worth a write."""
        down = self.current is not None and target < self.current
        settle = STEP_DOWN_SECONDS if down else STEP_UP_SECONDS
        last_write = self.session.polling_writes.get(self.session.device.model)
        return settle if last_write is None else max(settle, last_write + MIN_WRITE_INTERVAL_SECONDS - now)

    async def settled(self) -> int | None:
        """Wait for a rate that is wanted and stays wanted; None if the wish goes away."""
        target = self.wanted()
        if target is None:
            return None
        deadline = time.monotonic() + self.settle_seconds(target, time.monotonic())
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                await asyncio.wait_for(self.changed.wait(), remaining)
            except TimeoutError:
                break
            self.changed.clear()
            # The same target keeps its deadline; a different one starts over.
            if self.wanted() != target:
                self.changed.set()
                return None
        return target if self.wanted() == target else None

    async def watch(self, controls):
        """Runs until the session cancels it. The first pass covers the profile active at the start."""
        self.changed.set()
        while True:
            await self.changed.wait()
            self.changed.clear()
            target = await self.settled()
            if target is not None:
                await self.apply(controls, target)

    async def apply(self, controls, target):
        session = self.session
        try:
            wrote = await session.hardware_call(by_itself, controls.set_polling, target)
        except BaseException as error:
            # Failed or cancelled, it may have been written and put back, which wears the flash as well.
            session.polling_writes[session.device.model] = time.monotonic()
            if not isinstance(error, Exception) or ends_session(error):
                raise
            session.action_error = FAILED + describe(error)
            logger.warning('%s: could not switch profile polling rate: %s', session.device.model, error)
            self.failures[target] += 1
            if self.failures[target] < ATTEMPTS:
                self.changed.set()
            return
        self.written(target, wrote=wrote)
        self.failures.clear()
        if session.action_error.startswith(FAILED):
            session.action_error = ''
        if wrote:
            logger.info('%s: profile polling rate set to %d Hz', session.device.model, target)
