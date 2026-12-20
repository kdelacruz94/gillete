"""Event-driven Linux kernel hotplug watcher for USB, hidraw and input devices.

Uses pure stdlib AF_NETLINK (NETLINK_KOBJECT_UEVENT) with zero external
dependencies. If netlink is unavailable or denied by a sandbox, start()
returns False cleanly and the daemon falls back to timed discovery.
"""

import asyncio
import socket


NETLINK_KOBJECT_UEVENT = 15
SUBSYSTEMS = (b'SUBSYSTEM=usb', b'SUBSYSTEM=hidraw', b'SUBSYSTEM=input')


def relevant_uevent(packet: bytes) -> bool:
    """True when a kernel uevent touches USB, hidraw or input enumeration."""
    if not packet:
        return False
    fields = packet.split(b'\0')
    return any(field in SUBSYSTEMS for field in fields)


class HotplugWatch:
    def __init__(self, on_change):
        self.on_change = on_change
        self.sock = None
        self.loop = None

    @property
    def active(self) -> bool:
        return self.sock is not None

    def start(self) -> bool:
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
        triggered = False
        for _ in range(128):
            try:
                data = self.sock.recv(8192)
            except BlockingIOError:
                break
            except OSError:
                self.close()
                return
            if relevant_uevent(data):
                triggered = True
        if triggered:
            self.on_change()

    def close(self):
        if self.sock is None:
            return
        sock, loop = self.sock, self.loop
        self.sock = self.loop = None
        if loop is not None:
            try:
                loop.remove_reader(sock.fileno())
            except (OSError, ValueError):
                pass
        try:
            sock.close()
        except OSError:
            pass
