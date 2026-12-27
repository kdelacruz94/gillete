"""Event-driven Linux kernel hotplug watcher for USB, hidraw and input devices.

Uses pure stdlib AF_NETLINK (NETLINK_KOBJECT_UEVENT) with zero external
dependencies. If netlink is unavailable or denied by a sandbox, start()
returns False cleanly and the daemon falls back to timed discovery.
"""

import asyncio
import contextlib
import errno
import logging
import socket
import time


logger = logging.getLogger(__name__)

NETLINK_KOBJECT_UEVENT = 15
SUBSYSTEMS = (b'SUBSYSTEM=usb', b'SUBSYSTEM=hidraw', b'SUBSYSTEM=input')
# The kernel tells of a new device node before udev has given the desktop user access
# to it. For this long after a mouse was plugged in, denied access is put down to that.
ACCESS_GRACE_SECONDS = 15


def relevant_uevent(packet: bytes) -> bool:
    """True when a kernel uevent touches USB, hidraw or input enumeration."""
    if not packet:
        return False
    fields = packet.split(b'\0')
    return any(field in SUBSYSTEMS for field in fields)


class Arrivals:
    """Since when each connected mouse has been there, as far as this service has seen."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.since: dict[tuple, float] = {}

    def update(self, devices):
        now = self.clock()
        self.since = {device.plugged: self.since.get(device.plugged, now) for device in devices}

    def recent(self, model) -> bool:
        return any(key[0] == model and self.clock() - at < ACCESS_GRACE_SECONDS for key, at in self.since.items())

    def opening(self, device) -> bool:
        """Just plugged in, and not all of its nodes are there or can be used yet."""
        return self.recent(device.model) and (bool(device.missing) or any(
            node.get('readable') is False or node.get('kind') == 'hidraw' and node.get('writable') is False
            for node in device.interfaces))


class HotplugWatch:
    def __init__(self, on_change):
        self.on_change = on_change
        self.sock = None
        self.loop = None
        self.reported = False

    @property
    def active(self) -> bool:
        return self.sock is not None

    def start(self) -> bool:
        """Listen, unless it already does. Called on every supervisor pass."""
        if self.sock is not None:
            return True
        if not hasattr(socket, 'AF_NETLINK'):
            return False
        sock = None
        try:
            sock = socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC, NETLINK_KOBJECT_UEVENT)
            sock.setblocking(False)
            sock.bind((0, 1))
            loop = asyncio.get_running_loop()
            loop.add_reader(sock.fileno(), self._readable)
        except OSError:
            if sock is not None:
                sock.close()
            return False
        self.sock, self.loop = sock, loop
        return True

    def _readable(self):
        if self.sock is None:
            return
        changed = False
        for _ in range(128):
            try:
                changed |= relevant_uevent(self.sock.recv(8192))
            except BlockingIOError:
                break
            except OSError as error:
                # Whatever was missed may have been a mouse: look again in either case.
                changed = True
                if error.errno != errno.ENOBUFS:
                    # Once: a socket that keeps failing is opened again on every supervisor pass.
                    (logger.debug if self.reported else logger.warning)(
                        'Device change notices stopped: %s; opening them again', error)
                    self.reported = True
                    self.close()
                    break
                # More events than the socket holds (a dock, a hub). The kernel dropped
                # some and the socket still works.
        if changed:
            self.on_change()

    def close(self):
        if self.sock is None:
            return
        sock, loop = self.sock, self.loop
        self.sock = self.loop = None
        with contextlib.suppress(OSError, ValueError):
            if loop is not None:
                loop.remove_reader(sock.fileno())
        sock.close()
