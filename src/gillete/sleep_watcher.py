"""Authenticated logind PrepareForSleep watcher over binary D-Bus (GLib/Gio).

Replaces text-mode ``dbus-monitor`` parsing for suspend/resume tracking. Using
``Gio.DBusConnection`` avoids subprocess text framing (where unescaped newlines
in D-Bus strings could forge lines) and binds signal acceptance to the actual
unique bus name owning ``org.freedesktop.login1``, updated only from
``org.freedesktop.DBus.NameOwnerChanged`` messages emitted by the bus daemon.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
import logging
import threading
from typing import Any

logger = logging.getLogger(__name__)

DBUS_BUS_NAME = 'org.freedesktop.DBus'
DBUS_PATH = '/org/freedesktop/DBus'
DBUS_INTERFACE = 'org.freedesktop.DBus'
DBUS_PROPERTIES_INTERFACE = 'org.freedesktop.DBus.Properties'
NAME_OWNER_CHANGED = 'NameOwnerChanged'

LOGIN1_BUS_NAME = 'org.freedesktop.login1'
LOGIN1_PATH = '/org/freedesktop/login1'
LOGIN1_MANAGER_INTERFACE = 'org.freedesktop.login1.Manager'
PREPARE_FOR_SLEEP = 'PrepareForSleep'
PREPARING_FOR_SLEEP = 'PreparingForSleep'


@dataclass(frozen=True)
class ReadyEvent:
    owner: str | None
    suspended: bool = False


@dataclass(frozen=True)
class NameOwnerChangedEvent:
    sender: str | None
    path: str | None
    interface: str | None
    member: str | None
    params: tuple[object, ...]


@dataclass(frozen=True)
class PrepareForSleepEvent:
    sender: str | None
    path: str | None
    interface: str | None
    member: str | None
    params: tuple[object, ...]
    destination: str | None = None


@dataclass(frozen=True)
class ClosedEvent:
    reason: str = 'Suspend monitor disconnected'


SleepMonitorEvent = ReadyEvent | NameOwnerChangedEvent | PrepareForSleepEvent | ClosedEvent


class SleepSignalGuard:
    """Validate origin, payload and state transitions for PrepareForSleep signals."""

    def __init__(
        self,
        *,
        bus_name: str = LOGIN1_BUS_NAME,
        object_path: str = LOGIN1_PATH,
        interface: str = LOGIN1_MANAGER_INTERFACE,
        member: str = PREPARE_FOR_SLEEP,
        owner: str | None = None,
        suspended: bool = False,
    ) -> None:
        self.bus_name = bus_name
        self.object_path = object_path
        self.interface = interface
        self.member = member
        self.owner: str | None = None
        self.suspended = bool(suspended)
        self.rejected = 0
        if owner is not None:
            self.set_owner(owner)

    @staticmethod
    def is_unique_name(name: object) -> bool:
        return (
            isinstance(name, str)
            and len(name) >= 2
            and name.startswith(':')
            and not any(ch.isspace() for ch in name)
        )

    def set_owner(self, owner: str | None) -> bool:
        if owner is None or owner == '':
            self.owner = None
            return True
        if self.is_unique_name(owner):
            self.owner = owner
            return True
        self.rejected += 1
        logger.warning('Rejected non-unique %s owner %r', self.bus_name, owner)
        return False

    def handle_name_owner_changed(
        self,
        *,
        sender: str | None,
        path: str | None,
        interface: str | None,
        member: str | None,
        params: tuple[object, ...],
    ) -> bool:
        if (
            sender != DBUS_BUS_NAME
            or path != DBUS_PATH
            or interface != DBUS_INTERFACE
            or member != NAME_OWNER_CHANGED
        ):
            self.rejected += 1
            logger.warning(
                'Rejected spoofed NameOwnerChanged header: sender=%r path=%r interface=%r member=%r',
                sender, path, interface, member,
            )
            return False
        if len(params) != 3 or not all(isinstance(item, str) for item in params):
            self.rejected += 1
            logger.warning('Rejected malformed NameOwnerChanged payload: %r', params)
            return False
        name, _old_owner, new_owner = params
        if name != self.bus_name:
            return False
        assert isinstance(new_owner, str)
        if new_owner == '':
            self.owner = None
            return True
        if self.is_unique_name(new_owner):
            self.owner = new_owner
            return True
        self.rejected += 1
        logger.warning('Rejected invalid NameOwnerChanged owner %r for %s', new_owner, self.bus_name)
        return False

    def handle_prepare_for_sleep(
        self,
        *,
        sender: str | None,
        path: str | None,
        interface: str | None,
        member: str | None,
        params: tuple[object, ...],
        destination: str | None = None,
    ) -> bool | None:
        if destination is not None:
            self.rejected += 1
            logger.warning(
                'Rejected unicast PrepareForSleep signal: sender=%r destination=%r',
                sender, destination,
            )
            return None
        if (
            path != self.object_path
            or interface != self.interface
            or member != self.member
        ):
            self.rejected += 1
            logger.warning(
                'Rejected PrepareForSleep signal with unexpected header: path=%r interface=%r member=%r',
                path, interface, member,
            )
            return None
        if self.owner is None or not self.is_unique_name(sender) or sender != self.owner:
            self.rejected += 1
            logger.warning(
                'Rejected PrepareForSleep signal from unverified sender %r (expected %r)',
                sender, self.owner,
            )
            return None
        if len(params) != 1 or type(params[0]) is not bool:
            self.rejected += 1
            logger.warning('Rejected malformed PrepareForSleep payload: %r', params)
            return None
        going_to_sleep = params[0]
        if going_to_sleep == self.suspended:
            self.rejected += 1
            logger.debug(
                'Ignored redundant PrepareForSleep(%s) while suspended=%s',
                going_to_sleep, self.suspended,
            )
            return None
        self.suspended = going_to_sleep
        return going_to_sleep


class GioSleepMonitor:
    """Async event stream for logind PrepareForSleep backed by a private Gio.DBusConnection."""

    def __init__(
        self,
        *,
        bus_address: str | None = None,
        bus_name: str = LOGIN1_BUS_NAME,
        object_path: str = LOGIN1_PATH,
        interface: str = LOGIN1_MANAGER_INTERFACE,
        member: str = PREPARE_FOR_SLEEP,
    ) -> None:
        self.bus_address = bus_address
        self.bus_name = bus_name
        self.object_path = object_path
        self.interface = interface
        self.member = member
        self.unique_name: str | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue[SleepMonitorEvent] | None = None
        self._thread: threading.Thread | None = None
        self._glib_context: Any = None
        self._glib_loop: Any = None
        self._cancellable: Any = None
        self._closed = False
        self._stop_lock = threading.Lock()

    def _emit(self, event: SleepMonitorEvent) -> None:
        loop = self._loop
        queue = self._queue
        if loop is None or queue is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(queue.put_nowait, event)
        except RuntimeError:
            pass

    def _run_glib(self) -> None:
        import gi
        gi.require_version('Gio', '2.0')
        gi.require_version('GLib', '2.0')
        from gi.repository import Gio, GLib  # ty: ignore[missing-module-member]

        context = GLib.MainContext.new()
        context.push_thread_default()
        glib_loop = GLib.MainLoop.new(context, False)
        cancellable = Gio.Cancellable.new()
        with self._stop_lock:
            self._glib_context = context
            self._glib_loop = glib_loop
            self._cancellable = cancellable
            if self._closed:
                context.pop_thread_default()
                self._emit(ClosedEvent('Suspend monitor closed'))
                return

        conn: Any = None
        filter_id: int | None = None
        close_reason = 'Suspend monitor disconnected'
        try:
            address = self.bus_address or Gio.dbus_address_get_for_bus_sync(Gio.BusType.SYSTEM, cancellable)
            if not address:
                raise RuntimeError('System D-Bus address is unavailable')
            flags = (
                Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
                | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION
            )
            conn = Gio.DBusConnection.new_for_address_sync(address, flags, None, cancellable)
            conn.set_exit_on_close(False)
            self.unique_name = conn.get_unique_name()

            def on_closed(_connection: Any, _remote_peer_vanished: bool, error: Any) -> None:
                nonlocal close_reason
                if error is not None:
                    close_reason = f'Suspend monitor disconnected: {error}'
                glib_loop.quit()

            conn.connect('closed', on_closed)

            # The high-level signal callback drops the destination, and unpack()
            # erases nested variant types. Inspect the original messages in wire
            # order on this private connection, before passing them to the guard.
            startup = threading.Lock()
            ready = changed = False

            def inspect_message(_conn: Any, msg: Any, incoming: bool, _data: Any) -> Any:
                nonlocal changed
                if not incoming or msg.get_message_type() != Gio.DBusMessageType.SIGNAL:
                    return msg
                if msg.get_destination() is not None:
                    return None
                sender = msg.get_sender()
                header = msg.get_path(), msg.get_interface(), msg.get_member()
                event: NameOwnerChangedEvent | PrepareForSleepEvent
                if (sender == DBUS_BUS_NAME and header == (DBUS_PATH, DBUS_INTERFACE, NAME_OWNER_CHANGED)
                        and msg.get_signature() == 'sss'):
                    params = msg.get_body().unpack()
                    if params[0] != self.bus_name:
                        return None
                    event = NameOwnerChangedEvent(sender, *header, params)
                elif header == (self.object_path, self.interface, self.member) and msg.get_signature() == 'b':
                    event = PrepareForSleepEvent(sender, *header, msg.get_body().unpack())
                else:
                    return None
                with startup:
                    if ready:
                        self._emit(event)
                    else:
                        changed = True
                return None

            filter_id = conn.add_filter(inspect_message, None)
            # Wait for both match rules to be installed before taking a snapshot.
            # The bus removes them automatically when this connection closes.
            for rule in (
                f"type='signal',sender='{DBUS_BUS_NAME}',interface='{DBUS_INTERFACE}',"
                f"member='{NAME_OWNER_CHANGED}',path='{DBUS_PATH}',arg0='{self.bus_name}'",
                f"type='signal',sender='{self.bus_name}',interface='{self.interface}',"
                f"member='{self.member}',path='{self.object_path}'",
            ):
                conn.call_sync(DBUS_BUS_NAME, DBUS_PATH, DBUS_INTERFACE, 'AddMatch',
                               GLib.Variant('(s)', (rule,)), GLib.VariantType('()'),
                               Gio.DBusCallFlags.NONE, 2000, cancellable)

            # Never publish a snapshot crossed by a transition, even if the
            # name moved away and back to the same unique owner during Get.
            while True:
                with startup:
                    changed = False
                try:
                    reply = conn.call_sync(
                        DBUS_BUS_NAME, DBUS_PATH, DBUS_INTERFACE, 'GetNameOwner',
                        GLib.Variant('(s)', (self.bus_name,)), GLib.VariantType('(s)'),
                        Gio.DBusCallFlags.NONE, 2000, cancellable,
                    )
                    owner = reply.unpack()[0]
                except GLib.Error as error:
                    if Gio.DBusError.get_remote_error(error) != 'org.freedesktop.DBus.Error.NameHasNoOwner':
                        raise
                    owner = None

                initial_suspended = False
                if owner is not None:
                    try:
                        prop = conn.call_sync(
                            owner, self.object_path, DBUS_PROPERTIES_INTERFACE, 'Get',
                            GLib.Variant('(ss)', (self.interface, PREPARING_FOR_SLEEP)),
                            GLib.VariantType('(v)'), Gio.DBusCallFlags.NONE, 2000, cancellable,
                        )
                        initial_suspended = prop.unpack()[0] is True
                    except GLib.Error:
                        # Minimal implementations may omit the property.
                        pass
                with startup:
                    if not changed:
                        self._emit(ReadyEvent(owner=owner, suspended=initial_suspended))
                        ready = True
                        break
            glib_loop.run()
        except Exception as error:
            close_reason = f'Suspend monitor disconnected: {error}'
        finally:
            if conn is not None:
                if filter_id is not None:
                    conn.remove_filter(filter_id)
                try:
                    if not conn.is_closed():
                        conn.close_sync(None)
                except Exception:
                    pass
            context.pop_thread_default()
            self._emit(ClosedEvent(close_reason))

    async def events(self) -> AsyncIterator[SleepMonitorEvent]:
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue()
        self._thread = threading.Thread(target=self._run_glib, name='gillete-sleep-watcher', daemon=True)
        self._thread.start()
        while True:
            event = await self._queue.get()
            yield event
            if isinstance(event, ClosedEvent):
                return

    async def close(self) -> None:
        with self._stop_lock:
            self._closed = True
            cancellable = self._cancellable
            context = self._glib_context
            glib_loop = self._glib_loop
        if cancellable is not None:
            try:
                cancellable.cancel()
            except Exception:
                pass
        if context is not None and glib_loop is not None:
            try:
                from gi.repository import GLib  # ty: ignore[missing-module-member]

                def _quit() -> bool:
                    glib_loop.quit()
                    return False

                context.invoke_full(GLib.PRIORITY_DEFAULT, _quit)
            except Exception:
                try:
                    glib_loop.quit()
                except Exception:
                    pass
        thread = self._thread
        if thread is not None and thread.is_alive():
            await asyncio.to_thread(thread.join, 3.0)


SleepMonitorFactory = Callable[[], Any]
