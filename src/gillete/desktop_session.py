"""What logind says about the desktop: suspend and resume, and whether its session is active.

Both watches only turn events into two calls each. What those calls do to the
mice is the service's business.
"""

import asyncio
from collections.abc import Awaitable, Callable
import logging
import os
import threading
import time
from typing import Any

from .sleep_watcher import (GioSleepMonitor, NameOwnerChangedEvent, PrepareForSleepEvent, ReadyEvent,
                            SleepMonitorFactory, SleepSignalGuard)
from .system_bus import (DBUS_PROPERTIES_INTERFACE, LOGIN1_BUS_NAME, LOGIN1_MANAGER_INTERFACE, LOGIN1_PATH,
                         LOGIN1_SESSION_INTERFACE, ClosedEvent, SystemBusMonitor, gio)


# How long after the session came back a failure is still blamed on its absence:
# the device permissions can return a moment after logind reports it active.
SEAT_GRACE_SECONDS = 15
SEAT_RETRY_SECONDS = 5

logger = logging.getLogger(__name__)


class SleepWatch:
    """Suspend and resume. Input is only ever taken over while this watch is ready."""

    def __init__(self, on_suspend: Callable[[], Awaitable], on_resume: Callable[[], None],
                 on_lost: Callable[[], None]):
        self.on_suspend, self.on_resume, self.on_lost = on_suspend, on_resume, on_lost
        self.factory: SleepMonitorFactory = GioSleepMonitor
        self.guard = SleepSignalGuard()
        self.suspended = False
        self.ready = False
        self.monitor: Any = None
        self.delay: int | None = None  # Open while logind would wait for us before a suspend.
        self.asked: object = None  # The request for it that still counts.
        self.delay_lock = threading.Lock()

    async def suspend(self):
        self.suspended = True
        try:
            await self.on_suspend()
        finally:
            self.allow_sleep()

    async def resume(self):
        self.suspended = False
        self.on_resume()
        await self.delay_sleep()

    async def delay_sleep(self):
        """Ask logind to wait, so a suspend never overtakes giving the mice back."""
        self.allow_sleep()
        asked = self.asked = object()

        def ask():
            # On the worker thread: the service may stop while logind answers, and nobody waits for it any more.
            descriptor = self.monitor.delay_sleep()
            with self.delay_lock:
                if self.asked is asked:
                    self.delay = descriptor
                    return
            os.close(descriptor)
        try:
            await asyncio.to_thread(ask)
        except Exception as error:  # GLib errors share no useful base class.
            logger.warning('A suspend will not wait for the mice to be released: %s', error)

    def allow_sleep(self):
        with self.delay_lock:
            self.asked, delay, self.delay = None, self.delay, None
        if delay is not None:
            os.close(delay)

    async def follow_restarted_logind(self):
        """It does not announce the end of a sleep that began before it was restarted, so it has to be asked."""
        sleeping = await asyncio.to_thread(self.monitor.preparing_for_sleep, self.guard.owner)
        self.guard.suspended = sleeping
        if sleeping and not self.suspended:
            await self.suspend()
        elif self.suspended and not sleeping:
            await self.resume()
        elif not sleeping:
            await self.delay_sleep()  # The lock ended with the logind that gave it.

    async def handle(self, event):
        guard = self.guard
        if isinstance(event, ReadyEvent):
            guard.set_owner(event.owner)
            self.ready = guard.owner is not None
            if self.ready and event.suspended and not self.suspended:
                guard.suspended = True
                await self.suspend()
            elif self.ready:
                await self.delay_sleep()
        elif isinstance(event, NameOwnerChangedEvent):
            if guard.handle_name_owner_changed(sender=event.sender, path=event.path, interface=event.interface,
                                               member=event.member, params=event.params):
                self.ready = guard.owner is not None
                if self.ready:
                    await self.follow_restarted_logind()
        elif isinstance(event, PrepareForSleepEvent):
            if not self.ready:
                guard.rejected += 1
                return
            transition = guard.handle_prepare_for_sleep(
                sender=event.sender, path=event.path, interface=event.interface, member=event.member,
                params=event.params, destination=event.destination)
            if transition is True:
                await self.suspend()
            elif transition is False:
                await self.resume()

    async def run(self):
        """Follow suspend and resume. Losing the monitor ends the service."""
        monitor = self.monitor = self.factory()
        named = {field: value for field in ('bus_name', 'object_path', 'interface', 'member')
                 if (value := getattr(monitor, field, None)) is not None}
        self.guard = SleepSignalGuard(**named)
        reason = 'Suspend monitor disconnected'
        try:
            async for event in monitor.events():
                if isinstance(event, ClosedEvent):
                    reason = event.reason or reason
                    break
                await self.handle(event)
            raise RuntimeError(reason)
        finally:
            self.ready = False
            self.on_lost()
            self.allow_sleep()
            await monitor.close()


class SeatReady:
    """The subscription is in place: the state can be read without missing a change."""


class SeatChanged:
    """A property of the session changed; which one, and how, is read separately."""


class GioSeatMonitor(SystemBusMonitor):
    """The logind session this service's desktop runs in.

    Signals are only a hint to read `Active` again, so a forged one changes nothing.
    """
    description = 'Desktop session monitor'
    thread_name = 'gillete-seat-watcher'
    path = ''

    def find_session(self, cancellable: Any) -> str:
        session = os.environ.get('XDG_SESSION_ID', '')
        if not session:
            # "auto" is the caller's session, or else the user's display session.
            session = self.call(LOGIN1_BUS_NAME, '/org/freedesktop/login1/session/auto', DBUS_PROPERTIES_INTERFACE,
                                'Get', '(ss)', (LOGIN1_SESSION_INTERFACE, 'Id'), '(v)', cancellable)[0]
        path = self.call(LOGIN1_BUS_NAME, LOGIN1_PATH, LOGIN1_MANAGER_INTERFACE, 'GetSession', '(s)', (str(session),),
                         '(o)', cancellable)[0]
        if not path.startswith('/org/freedesktop/login1/session/'):
            raise RuntimeError('Unexpected desktop session path')
        return path

    def subscribe(self, connection: Any, cancellable: Any) -> None:
        Gio, _GLib = gio()
        self.path = self.find_session(cancellable)
        connection.signal_subscribe(LOGIN1_BUS_NAME, DBUS_PROPERTIES_INTERFACE, 'PropertiesChanged', self.path,
                                    LOGIN1_SESSION_INTERFACE, Gio.DBusSignalFlags.NONE,
                                    lambda *_signal: self._emit(SeatChanged()))
        self._emit(SeatReady())

    def read_active(self) -> bool:
        active = self.call(LOGIN1_BUS_NAME, self.path, DBUS_PROPERTIES_INTERFACE, 'Get', '(ss)',
                           (LOGIN1_SESSION_INTERFACE, 'Active'), '(v)')[0]
        if not isinstance(active, bool):
            raise RuntimeError('Unexpected desktop session state')
        return active

    async def active(self) -> bool:
        return await asyncio.to_thread(self.read_active)


class SeatWatch:
    """Whether the desktop session is the active one on its seat.

    It can go inactive without a suspend (a console switch, another login).
    The compositor then drops every input device, including the virtual
    keyboard, and the user loses access to the mouse nodes until it is back.
    """

    def __init__(self, on_inactive: Callable[[], Awaitable], on_active: Callable[[], None]):
        self.on_inactive, self.on_active = on_inactive, on_active
        self.factory: Callable[[], Any] = GioSeatMonitor
        self.monitor: Any = None
        self.active = True
        self.ready = False
        self.changed_at: float | None = None
        # A failed session asks too: of two answers under way, the older one may arrive last.
        self.asking = asyncio.Lock()

    async def refresh(self):
        async with self.asking:
            if self.monitor is None:
                return
            active = await self.monitor.active()
            if active == self.active:
                return
            self.active, self.changed_at = active, time.monotonic()
        if active:
            self.on_active()
        else:
            await self.on_inactive()

    async def interrupted(self) -> bool:
        """True when a failure may have come from the session going inactive."""
        if not self.ready:
            return False
        try:
            await self.refresh()
        except Exception:
            logger.warning('The desktop session state could not be read', exc_info=True)
            return False
        return (not self.active or self.changed_at is not None
                and time.monotonic() - self.changed_at < SEAT_GRACE_SECONDS)

    async def follow(self):
        monitor = self.factory()
        reason = 'Desktop session monitor disconnected'
        try:
            async for event in monitor.events():
                if isinstance(event, ClosedEvent):
                    reason = event.reason or reason
                    break
                self.monitor = monitor
                await self.refresh()
                self.ready = True
        except Exception as error:
            reason = str(error) or type(error).__name__
        finally:
            self.ready, self.monitor = False, None
            if not self.active:
                self.active, self.changed_at = True, time.monotonic()
                self.on_active()
            await monitor.close()
        return reason

    async def run(self):
        """Follow the session for as long as the service runs.

        Losing this monitor never ends the service: mice then behave as if the
        session were always active (a lost seat needs a manual Enable).
        """
        reported = ''
        while True:
            reason = await self.follow()
            if reason != reported:
                reported = reason
                logger.warning('Desktop session changes are not followed right now: %s', reason)
            await asyncio.sleep(SEAT_RETRY_SECONDS)
