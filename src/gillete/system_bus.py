"""A private system-bus connection served by its own GLib thread, for asyncio code.

Gio delivers binary, already framed D-Bus messages, where parsing the text of
`dbus-monitor` would let a newline inside a string forge a line. Subclasses set
up their subscriptions in `subscribe` and emit events; `events` yields them on
the asyncio loop and ends with a ClosedEvent.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
import logging
import threading
from typing import Any

logger = logging.getLogger(__name__)

DBUS_BUS_NAME = 'org.freedesktop.DBus'
DBUS_PATH = '/org/freedesktop/DBus'
DBUS_INTERFACE = 'org.freedesktop.DBus'
DBUS_PROPERTIES_INTERFACE = 'org.freedesktop.DBus.Properties'

LOGIN1_BUS_NAME = 'org.freedesktop.login1'
LOGIN1_PATH = '/org/freedesktop/login1'
LOGIN1_MANAGER_INTERFACE = 'org.freedesktop.login1.Manager'
LOGIN1_SESSION_INTERFACE = 'org.freedesktop.login1.Session'

CALL_TIMEOUT_MS = 2000


@dataclass(frozen=True)
class ClosedEvent:
    reason: str = ''


def gio() -> tuple[Any, Any]:
    """Gio and GLib, imported only by the threads that use them."""
    import gi
    gi.require_version('Gio', '2.0')
    gi.require_version('GLib', '2.0')
    from gi.repository import Gio, GLib  # ty: ignore[missing-module-member]
    return Gio, GLib


class SystemBusMonitor:
    description = 'System bus monitor'
    thread_name = 'gillete-system-bus'

    def __init__(self, *, bus_address: str | None = None) -> None:
        self.bus_address = bus_address
        self.unique_name: str | None = None
        self.connection: Any = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue[Any] | None = None
        self._thread: threading.Thread | None = None
        self._glib_context: Any = None
        self._glib_loop: Any = None
        self._cancellable: Any = None
        self._closed = False
        self._stop_lock = threading.Lock()

    def subscribe(self, connection: Any, cancellable: Any) -> None:
        """On the GLib thread, with its context current: install the subscriptions."""
        raise NotImplementedError

    def call(self, destination: str, path: str, interface: str, member: str,
             signature: str, arguments: tuple, reply: str, cancellable: Any = None) -> tuple:
        """One bounded method call, from any thread but the event loop's."""
        Gio, GLib = gio()
        connection = self.connection
        if connection is None:
            raise RuntimeError(f'{self.description} is not connected')
        answer = connection.call_sync(destination, path, interface, member, GLib.Variant(signature, arguments),
                                      GLib.VariantType(reply), Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS, cancellable)
        return answer.unpack()

    def _emit(self, event: Any) -> None:
        loop, queue = self._loop, self._queue
        if loop is None or queue is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(queue.put_nowait, event)
        except RuntimeError:
            pass  # The loop closed in between; nobody is listening.

    def _run_glib(self) -> None:
        reason = f'{self.description} disconnected'
        try:
            Gio, GLib = gio()
            context = GLib.MainContext.new()
            context.push_thread_default()
            try:
                reason = self._serve(Gio, GLib, context) or reason
            finally:
                context.pop_thread_default()
        except Exception as error:
            reason = f'{reason}: {error}'
        finally:
            self._emit(ClosedEvent(reason))

    def _serve(self, Gio: Any, GLib: Any, context: Any) -> str:
        glib_loop = GLib.MainLoop.new(context, False)
        cancellable = Gio.Cancellable.new()
        with self._stop_lock:
            self._glib_context, self._glib_loop, self._cancellable = context, glib_loop, cancellable
            if self._closed:
                return f'{self.description} closed'
        address = self.bus_address or Gio.dbus_address_get_for_bus_sync(Gio.BusType.SYSTEM, cancellable)
        if not address:
            raise RuntimeError('System D-Bus address is unavailable')
        flags = (Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                 | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION)
        connection = Gio.DBusConnection.new_for_address_sync(address, flags, None, cancellable)
        reason = ''

        def on_closed(_connection: Any, _remote_peer_vanished: bool, error: Any) -> None:
            nonlocal reason
            if error is not None:
                reason = f'{self.description} disconnected: {error}'
            glib_loop.quit()

        try:
            connection.set_exit_on_close(False)
            self.connection, self.unique_name = connection, connection.get_unique_name()
            connection.connect('closed', on_closed)
            self.subscribe(connection, cancellable)
            glib_loop.run()
        finally:
            self.connection = None
            if not connection.is_closed():
                try:
                    # The bus drops the match rules with the connection.
                    connection.close_sync(None)
                except GLib.Error:
                    logger.debug('%s: closing the connection failed', self.description, exc_info=True)
        return reason

    async def events(self) -> AsyncIterator[Any]:
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue()
        self._thread = threading.Thread(target=self._run_glib, name=self.thread_name, daemon=True)
        self._thread.start()
        while True:
            event = await self._queue.get()
            yield event
            if isinstance(event, ClosedEvent):
                return

    async def close(self) -> None:
        with self._stop_lock:
            self._closed = True
            cancellable, context, glib_loop = self._cancellable, self._glib_context, self._glib_loop
        if cancellable is not None:
            cancellable.cancel()
        if glib_loop is not None:
            _Gio, GLib = gio()
            # Quit from inside the loop, so a quit just before run() is not lost.
            context.invoke_full(GLib.PRIORITY_DEFAULT, lambda: (glib_loop.quit(), False)[1])
        if self._thread is not None and self._thread.is_alive():
            await asyncio.to_thread(self._thread.join, 3.0)
