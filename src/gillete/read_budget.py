"""A bounded, cancellable view of a transport for long read sequences."""

import time

from .protocol import Command, ProtocolError


class ReadBudget:
    """Check cancellation and bounded query work between kernel operations."""
    def __init__(self, io, stopped=lambda: False):
        self.io, self.product, self.stopped = io, io.product, stopped
        self.remaining, self.deadline = 2048, time.monotonic() + 120

    def checkpoint(self):
        if self.stopped():
            raise InterruptedError('Cancelled while reading the mouse')
        if self.remaining <= 0 or time.monotonic() >= self.deadline:
            raise ProtocolError('Reading the mouse took too many requests or too long')

    def execute(self, command):
        self.checkpoint()
        self.remaining -= 1
        return self.io.execute(command)

    def device_serial(self):
        self.checkpoint()
        self.remaining -= 1
        return self.io.device_serial()

    def require_normal_mode(self):
        if self.execute(Command(0, 0x84, bytes(2))) != bytes(2):
            raise ProtocolError('The mouse must be in its normal mode; it was not changed')

    def read_binding_record(self, bank, control, layer):
        return self.execute(Command(2, 0x8C, bytes((bank, control, layer)) + bytes(7)))
