"""Passive wake detection for a requested mouse that has no session.

After a session fails, the daemon watches that mouse's raw input nodes,
read-only and without a grab. Any report (motion, a button, the receiver
announcing its radio link) means the mouse is awake, so the daemon retries
at once instead of waiting for a timer. Nothing is ever sent to the mouse,
which matters for battery life: a timed retry is a burst of radio exchanges,
and exchanges with an idle mouse can keep it from going to sleep.

A watch fires once. The next failure arms it again, so a mouse in steady use
with a failing session costs one read per failure, not one per report.
"""

import asyncio
import os
import time


# The receiver's input interfaces, the ones a session reads (pointer, vendor
# buttons and link notices, side keys).
INPUT_NODES = ('00', '01', '02')


class ActivityWatch:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.watches = {}  # model -> open hidraw descriptors
        self.seen = {}     # model -> clock time of the first report since arming

    def arm(self, model, device):
        """Watch this mouse from now on; False when none of its nodes can be opened."""
        self.disarm(model)
        paths = [node['path'] for node in getattr(device, 'interfaces', None) or ()
                 if node.get('kind') == 'hidraw' and node.get('number') in INPUT_NODES]
        if not paths:
            return False
        loop = asyncio.get_running_loop()
        descriptors = []
        try:
            for path in paths:
                descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
                descriptors.append(descriptor)
                loop.add_reader(descriptor, self.readable, model, descriptor)
        except OSError:
            self._close(loop, descriptors)
            return False
        self.watches[model] = descriptors
        return True

    def readable(self, model, descriptor):
        try:
            os.read(descriptor, 4096)
        except BlockingIOError:
            return
        except OSError:
            pass  # The node went away (receiver unplugged): retrying finds out.
        self.seen.setdefault(model, self.clock())
        self.close(model)

    def watching(self, model):
        return model in self.watches

    def active(self, model):
        """The mouse sent something since the watch was armed."""
        return model in self.seen

    def close(self, model):
        """Stop reading; a report already seen is kept until disarm."""
        descriptors = self.watches.pop(model, None)
        if descriptors:
            self._close(asyncio.get_running_loop(), descriptors)

    def disarm(self, model):
        self.close(model)
        self.seen.pop(model, None)

    def close_all(self):
        for model in list(self.watches):
            self.disarm(model)
        self.seen.clear()

    @staticmethod
    def _close(loop, descriptors):
        for descriptor in descriptors:
            loop.remove_reader(descriptor)
            try:
                os.close(descriptor)
            except OSError:
                pass
