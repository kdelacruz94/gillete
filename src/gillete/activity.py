"""Passive wake detection for a mouse that has no live session.

After a session fails or a leftover driver-mode lease hits a sleeping mouse,
the daemon watches that mouse's raw input nodes, read-only and without a grab.
Any genuine wake report (motion, a button, scroll, or the receiver announcing
its radio link is up) means the mouse is awake, so the daemon retries at once
instead of polling on a timer. Sleep and link-drop reports (all-zero release
frames and wireless disconnect notices) are drained without triggering a retry,
so nothing is ever sent to a sleeping mouse.

A watch fires once. The next failure arms it again, so a mouse in steady use
with a failing session costs one read per failure, not one per report.
"""

import asyncio
import os
import time

from .reports import is_wake_report


# The receiver's input interfaces, the ones a session reads (pointer, vendor
# buttons and link notices, side keys).
INPUT_NODES = ('00', '01', '02')


class ActivityWatch:
    def __init__(self, clock=time.monotonic, *, on_wake=None):
        self.clock = clock
        self.on_wake = on_wake
        self.watches = {}          # key -> list of (fd, interface_number)
        self.seen = {}             # key -> clock time of the first wake report since arming
        self.wake_on_release = {}  # key -> whether all-zero release frames wake (e.g. ButtonsHeld)

    def arm(self, key, device, *, wake_on_release=False):
        """Watch this mouse from now on; False when none of its nodes can be opened."""
        self.disarm(key)
        nodes = [(node['path'], node['number']) for node in getattr(device, 'interfaces', None) or ()
                 if node.get('kind') == 'hidraw' and node.get('number') in INPUT_NODES]
        if not nodes:
            return False
        loop = asyncio.get_running_loop()
        descriptors = []
        try:
            for path, interface in nodes:
                descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
                descriptors.append((descriptor, interface))
                loop.add_reader(descriptor, self.readable, key, descriptor, interface)
        except OSError:
            self._close(loop, descriptors)
            return False
        self.watches[key] = descriptors
        self.wake_on_release[key] = wake_on_release
        return True

    def readable(self, key, descriptor, interface):
        allow_release = self.wake_on_release.get(key, False)
        for _ in range(128):
            try:
                data = os.read(descriptor, 4096)
            except BlockingIOError:
                return
            except OSError:
                # The node went away (receiver unplugged): retrying finds out.
                self.seen.setdefault(key, self.clock())
                self.close(key)
                if self.on_wake is not None:
                    self.on_wake()
                return
            if is_wake_report(interface, data, allow_release=allow_release):
                self.seen.setdefault(key, self.clock())
                self.close(key)
                if self.on_wake is not None:
                    self.on_wake()
                return

    def watching(self, key):
        return key in self.watches

    def active(self, key):
        """The mouse sent a wake report since the watch was armed."""
        return key in self.seen

    def close(self, key):
        """Stop reading; a report already seen is kept until disarm."""
        descriptors = self.watches.pop(key, None)
        if descriptors:
            self._close(asyncio.get_running_loop(), descriptors)

    def disarm(self, key):
        self.close(key)
        self.seen.pop(key, None)
        self.wake_on_release.pop(key, None)

    def close_all(self):
        for key in list(self.watches):
            self.disarm(key)
        self.seen.clear()
        self.wake_on_release.clear()

    @staticmethod
    def _close(loop, descriptors):
        for descriptor, _interface in descriptors:
            loop.remove_reader(descriptor)
            try:
                os.close(descriptor)
            except OSError:
                pass
