"""Enables the mice saved as "start with the service", once the desktop is ready."""

import asyncio
from collections.abc import Awaitable, Callable
import logging
import time

from .emergency import BindCollision
from .session_errors import describe


# A startup enable whose shortcut install timed out or failed (not a bind
# collision) is attempted this many times, 2 then 4 seconds apart.
ATTEMPTS = 3
RETRY_SECONDS = 2


RETRYING = '; retrying'


logger = logging.getLogger(__name__)


class DesktopNotReady(ValueError):
    """Enable refused because focus, suspend or session monitoring is not settled."""


class StartupChoices:
    def __init__(self, enable: Callable[[str, Callable[[], bool]], Awaitable], ready: Callable[[], bool], lock: asyncio.Lock,
                 errors: dict[str, str], on_dropped: Callable[[str, str], None] | None = None):
        self.enable, self.ready, self.lock, self.errors = enable, ready, lock, errors
        self.on_dropped = on_dropped
        self.pending: set[str] = set()
        self.trying = ''  # The mouse that is being enabled, until a Stop.
        self.attempts: dict[str, int] = {}
        self.retry_at: dict[str, float] = {}
        self.clock = time.monotonic

    def waiting(self) -> bool:
        return bool(self.pending)

    def forget(self):
        """The user chose Stop: nothing is started any more, also not the mouse that is being tried now."""
        for model in self.pending:
            if model in self.errors:
                self.errors[model] = self.errors[model].removesuffix(RETRYING)
        self.pending.clear()
        self.trying = ''

    def withdraw(self, model):
        """The user chose Disable: this mouse is not started, and why it was not started yet is no news."""
        if model in self.pending:
            self.pending.discard(model)
            self.errors.pop(model, None)

    async def apply(self):
        if not self.pending or not self.ready():
            return
        for model in list(self.pending):
            if self.clock() < self.retry_at.get(model, 0):
                continue
            async with self.lock:
                # A user's Disable / Stop action may have arrived while waiting.
                if model not in self.pending or not self.ready():
                    continue
                self.trying = model
                try:
                    await self.enable(model, lambda model=model: self.trying == model)
                    self.attempts.pop(model, None)
                except DesktopNotReady:
                    # Focus or suspend state moved while the shortcut was being
                    # installed (common in the first seconds after login). That
                    # is the same wait as before the attempt, not a failure:
                    # keep the choice and try again once the monitors settle.
                    if self.trying == model:
                        self.pending.add(model)
                    return
                except (OSError, ValueError, RuntimeError) as error:
                    self.failed(model, error)

    def failed(self, model, error):
        attempts = self.attempts.pop(model, 0) + 1
        self.errors[model] = 'Startup: ' + describe(error)
        # The compositor may still be starting just after login.
        temporary = isinstance(error, (TimeoutError, RuntimeError)) and not isinstance(error, BindCollision)
        if not temporary or attempts >= ATTEMPTS or self.trying != model:
            logger.error('%s: startup enable failed', model, exc_info=error)
            if self.trying == model and self.on_dropped is not None:
                self.on_dropped(model, self.errors[model])
            return
        self.attempts[model] = attempts
        self.retry_at[model] = self.clock() + RETRY_SECONDS * 2 ** (attempts - 1)
        self.pending.add(model)
        self.errors[model] += RETRYING
        logger.warning('%s: startup enable failed, retrying', model, exc_info=error)
