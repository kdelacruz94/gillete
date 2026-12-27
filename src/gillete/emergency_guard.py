"""Keeps the stop chord bound for as long as any mouse is taken over.

Input is admitted only while the chord is confirmed bound in the compositor.
"""

import asyncio
from collections.abc import Callable
from contextlib import suppress
import logging

from .emergency import BindCollision, EmergencyShortcut
from .session_errors import SessionInterrupted, describe
from .wakeups import woken


# While any mouse session exists, Hyprland's configreloaded event triggers an
# immediate check; this periodic check is the fallback safety sweep. A failed
# reinstall retries after 1, 2, 4 and 8 seconds, then here.
CHECK_SECONDS = 60
RETRY_SECONDS = 1
# After this many failures in a row (3 s, or 12 s if Hyprland does not answer)
# the mice are given back: a mouse whose clicks wait for the chord is no use.
GIVE_BACK_AFTER = 3
NOT_INSTALLED = 'Emergency shortcut is not installed: '


logger = logging.getLogger(__name__)


class EmergencyGuard:
    def __init__(self, focus, coordinator, supervisor, *, on_given_back: Callable[[str], None] | None = None):
        self.focus, self.coordinator, self.supervisor = focus, coordinator, supervisor
        self.on_given_back = on_given_back
        # None until a profile configuration, which holds the chord, is loaded.
        self.shortcut: EmergencyShortcut | None = None
        self.error = ''
        self.wake = asyncio.Event()
        self.interval: float = CHECK_SECONDS
        self.retry: float = RETRY_SECONDS
        # Shortcut ownership: enable's install, the admission and periodic
        # checks and shutdown's removal never interleave on the compositor.
        # A separate lock, so a session confirming its shortcut never waits
        # behind a disable that is waiting for that session.
        self.lock = asyncio.Lock()
        coordinator.emergency_ready = False
        coordinator.confirm_emergency = self.confirm

    def configure(self, chord):
        self.shortcut = EmergencyShortcut(self.focus, shortcut=chord)

    def configured(self) -> EmergencyShortcut:
        if self.shortcut is None:
            raise RuntimeError('No emergency shortcut is configured')
        return self.shortcut

    async def lost(self, error=None):
        """The stop chord is not confirmed bound: admit no input, release held output."""
        self.coordinator.emergency_ready = False
        if error is not None:
            if not self.error:  # One line for a run of failures.
                logger.warning('The emergency shortcut is not bound: %s', describe(error))
            self.error = describe(error)
        await self.supervisor.release_engines('Emergency shortcut missing; release failed: ')

    def doubt(self):
        """Hyprland is away, and the chord perhaps with it: admit no press until it was looked for."""
        if self.coordinator.emergency_ready:
            self.coordinator.emergency_ready = False
            self.wake.set()

    def confirmed(self):
        self.coordinator.emergency_ready = True
        if self.error:
            logger.info('The emergency shortcut is bound again')
        self.error = ''

    async def install(self):
        """Enable: install the chord (and its variants) under shortcut ownership."""
        async with self.lock:
            try:
                await self.configured().install()
            except Exception as error:
                await self.lost(error)
                self.wake.set()  # Every mouse is silent now; the watch retries soon.
                raise
            self.confirmed()

    async def check(self):
        """As `ensure`, for everyone but the watch, which takes over the retries after a failure."""
        try:
            await self.ensure()
        except Exception:
            self.wake.set()
            raise

    async def ensure(self):
        """Verify the base chord is bound; reinstall it, with install's collision checks, if not."""
        async with self.lock:
            try:
                shortcut = self.configured()
                if not await shortcut.verify():
                    # Fence running input before the compositor round trips.
                    await self.lost()
                    await shortcut.install()
            except Exception as error:
                await self.lost(error)
                raise
            self.confirmed()

    async def confirm(self):
        """Session admission: readers start only once the chord is confirmed bound."""
        try:
            await self.check()
        except BindCollision:
            raise  # Another program's bind holds the chord: permanent, not retried.
        except Exception as error:
            raise SessionInterrupted(NOT_INSTALLED + describe(error)) from error

    async def recheck(self):
        """Put the chord back if it is gone; a failure is shown and retried by admission and the watch."""
        if self.shortcut is None:
            return
        with suppress(Exception):  # Logged by `lost`.
            await self.check()

    def give_back(self, error, failures):
        """End the sessions whose presses wait for a chord that does not come.

        While another program's bind holds the chord they are not tried again.
        Otherwise they are, and each asks for the chord before it takes its mouse.
        """
        if isinstance(error, BindCollision):
            self.supervisor.give_back(error)
        elif failures >= GIVE_BACK_AFTER:
            reason = NOT_INSTALLED + describe(error)
            if self.supervisor.give_back(SessionInterrupted(reason)) and self.on_given_back is not None:
                self.on_given_back(reason)

    async def watch(self, shutdown: asyncio.Event):
        """Re-read the stop chord on Hyprland config reloads and on a fallback timer.

        A Hyprland config reload clears every bind but can leave the keymap,
        and so each session, healthy. A failed reinstall retries with backoff.
        """
        failures = 0
        while not shutdown.is_set():
            delay = self.interval if not failures else min(self.interval, self.retry * 2 ** (failures - 1))
            await woken(self.wake, delay, shutdown)
            if not self.supervisor.sessions or self.shortcut is None or shutdown.is_set():
                failures = 0
                continue
            try:
                await self.ensure()
            except Exception as error:
                failures += 1
                self.give_back(error, failures)
            else:
                failures = 0

    async def remove(self):
        if self.shortcut is None:
            return
        try:
            async with self.lock:
                await self.shortcut.remove()
        except (OSError, ValueError, RuntimeError):
            logger.warning('Emergency shortcut could not be removed at shutdown', exc_info=True)
