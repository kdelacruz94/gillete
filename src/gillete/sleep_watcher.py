"""Authenticated logind PrepareForSleep watcher over binary D-Bus (GLib/Gio).

Replaces text-mode ``dbus-monitor`` parsing for suspend/resume tracking. Using
``Gio.DBusConnection`` avoids subprocess text framing (where unescaped newlines
in D-Bus strings could forge lines) and binds signal acceptance to the actual
unique bus name owning ``org.freedesktop.login1``, updated only from
``org.freedesktop.DBus.NameOwnerChanged`` messages emitted by the bus daemon.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
import threading
from typing import Any

from .system_bus import (CALL_TIMEOUT_MS, DBUS_BUS_NAME, DBUS_INTERFACE, DBUS_PATH, DBUS_PROPERTIES_INTERFACE, LOGIN1_BUS_NAME,
                         LOGIN1_MANAGER_INTERFACE, LOGIN1_PATH, SystemBusMonitor, gio)

logger = logging.getLogger(__name__)

NAME_OWNER_CHANGED = 'NameOwnerChanged'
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


class GioSleepMonitor(SystemBusMonitor):
    """Async event stream for logind PrepareForSleep, over a private connection."""
    description = 'Suspend monitor'
    thread_name = 'gillete-sleep-watcher'

    def __init__(
        self,
        *,
        bus_address: str | None = None,
        bus_name: str = LOGIN1_BUS_NAME,
        object_path: str = LOGIN1_PATH,
        interface: str = LOGIN1_MANAGER_INTERFACE,
        member: str = PREPARE_FOR_SLEEP,
    ) -> None:
        super().__init__(bus_address=bus_address)
        self.bus_name = bus_name
        self.object_path = object_path
        self.interface = interface
        self.member = member

    def decode(self, message: Any) -> NameOwnerChangedEvent | PrepareForSleepEvent | None:
        """A broadcast signal this monitor understands, else None."""
        sender = message.get_sender()
        header = message.get_path(), message.get_interface(), message.get_member()
        if (sender == DBUS_BUS_NAME and header == (DBUS_PATH, DBUS_INTERFACE, NAME_OWNER_CHANGED)
                and message.get_signature() == 'sss'):
            params = message.get_body().unpack()
            return NameOwnerChangedEvent(sender, *header, params) if params[0] == self.bus_name else None
        if header == (self.object_path, self.interface, self.member) and message.get_signature() == 'b':
            return PrepareForSleepEvent(sender, *header, message.get_body().unpack())
        return None

    def subscribe(self, connection: Any, cancellable: Any) -> None:
        Gio, _GLib = gio()
        # The high-level signal callback drops the destination, and unpack()
        # erases nested variant types. Inspect the original messages in wire
        # order on this private connection, before passing them to the guard.
        startup = threading.Lock()
        ready = changed = False

        def inspect_message(_connection: Any, message: Any, incoming: bool, _data: Any) -> Any:
            nonlocal changed
            if not incoming or message.get_message_type() != Gio.DBusMessageType.SIGNAL:
                return message
            event = self.decode(message) if message.get_destination() is None else None
            if event is not None:
                with startup:
                    if ready:
                        self._emit(event)
                    else:
                        changed = True
            return None

        connection.add_filter(inspect_message, None)
        # Wait for both match rules to be installed before taking a snapshot.
        for rule in (
            (f"type='signal',sender='{DBUS_BUS_NAME}',interface='{DBUS_INTERFACE}',"
             f"member='{NAME_OWNER_CHANGED}',path='{DBUS_PATH}',arg0='{self.bus_name}'"),
            (f"type='signal',sender='{self.bus_name}',interface='{self.interface}',"
             f"member='{self.member}',path='{self.object_path}'"),
        ):
            self.call(DBUS_BUS_NAME, DBUS_PATH, DBUS_INTERFACE, 'AddMatch', '(s)', (rule,), '()', cancellable)
        # Never publish a snapshot crossed by a transition, even if the name
        # moved away and back to the same unique owner during Get.
        while True:
            with startup:
                changed = False
            owner = self.current_owner(cancellable)
            suspended = owner is not None and self.preparing_for_sleep(owner, cancellable)
            with startup:
                if not changed:
                    self._emit(ReadyEvent(owner=owner, suspended=suspended))
                    ready = True
                    return

    def delay_sleep(self) -> int:
        """Make logind wait for us before it suspends; closing the returned descriptor lets it go on.

        A "delay" lock can never block a suspend: logind goes ahead by itself
        after InhibitDelayMaxSec (5 seconds unless configured otherwise).
        """
        Gio, GLib = gio()
        connection = self.connection
        if connection is None:
            raise RuntimeError(f'{self.description} is not connected')
        reason = GLib.Variant('(ssss)', ('sleep', 'Gillete', 'Return the mice to normal mode', 'delay'))
        answer, descriptors = connection.call_with_unix_fd_list_sync(
            self.bus_name, self.object_path, self.interface, 'Inhibit', reason, GLib.VariantType('(h)'),
            Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS, None, None)
        return descriptors.get(answer.unpack()[0])

    def current_owner(self, cancellable: Any) -> str | None:
        Gio, GLib = gio()
        try:
            return self.call(DBUS_BUS_NAME, DBUS_PATH, DBUS_INTERFACE, 'GetNameOwner', '(s)', (self.bus_name,), '(s)',
                             cancellable)[0]
        except GLib.Error as error:
            if Gio.DBusError.get_remote_error(error) != 'org.freedesktop.DBus.Error.NameHasNoOwner':
                raise
            return None

    def preparing_for_sleep(self, owner: str, cancellable: Any = None) -> bool:
        _Gio, GLib = gio()
        try:
            return self.call(owner, self.object_path, DBUS_PROPERTIES_INTERFACE, 'Get', '(ss)',
                             (self.interface, PREPARING_FOR_SLEEP), '(v)', cancellable)[0] is True
        except GLib.Error:
            return False  # Minimal implementations may omit the property.


SleepMonitorFactory = Callable[[], Any]
