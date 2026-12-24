"""Stand-ins for a mouse and its session, and steps for tests that drive a real session's workers by hand."""

import asyncio
import os
from types import SimpleNamespace
from typing import Any

import pytest

from gillete.model import MODELS
from gillete.system_bus import ClosedEvent


def idle_mouse(model=MODELS[0], **fields):
    """A connected mouse with no nodes behind it."""
    product = 0xB4 if model == MODELS[0] else 0xE8
    return SimpleNamespace(**{'model': model, 'product_id': product, 'identity': f'{model}-1', 'usb_path': '1-1',
                              'transport': '2.4 GHz', 'interfaces': [], 'missing': (),
                              'plugged': (model, product, '1-1', '1'), **fields})


class FakeSession:
    """What the service reads on a session, with the values a new session has.

    test_device_session compares it with a real one, so an attribute that is
    renamed or added there cannot stay unnoticed here.
    """
    ready = attached = sleeping = waking = seat_sensitive = cached_inspection = False
    retryable = True
    error = retry_reason = quiet_retry_error = action_error = ''
    retry_pace = 'backoff'
    side_plate: Any = None
    engine: Any = None
    lease: Any = None
    checked: Any = None
    preflight: Any = None
    input_trace: Any = None
    battery: Any = None

    def __init__(self, device=None, *_args, **state):
        self.device = idle_mouse() if device is None else device
        self.stop_requested = asyncio.Event()
        self.keymap_wake = asyncio.Event()
        vars(self).update(state)

    def fail(self, error):
        self.error = str(error)
        self.stop_requested.set()

    def needs_other_mouse(self):
        return None


class FakeSleepMonitor:
    """Hands the queued logind events to the service; `delays` are the sleep locks it took.

    `preparing` is what a logind that was restarted answers when it is asked whether a sleep is under way.
    """

    def __init__(self):
        self.queue: asyncio.Queue = asyncio.Queue()
        self.closed, self.delays = False, []
        self.preparing, self.asked = False, []

    def preparing_for_sleep(self, owner):
        self.asked.append(owner)
        return self.preparing

    async def events(self):
        while True:
            event = await self.queue.get()
            yield event
            if isinstance(event, ClosedEvent):
                return

    def delay_sleep(self):
        self.delays.append(os.open('/dev/null', os.O_RDONLY | os.O_CLOEXEC))
        return self.delays[-1]

    async def close(self):
        self.closed = True


class Drained(Exception):
    """The command worker asked for more and there was nothing left."""


async def handle_commands(session, controls=None, worker=None):
    """Let the command worker handle everything queued, then end it."""
    if controls is not None:
        session.controls = controls
    queue, get = session.control_queue, session.control_queue.get

    async def get_queued():
        if queue.empty():
            raise Drained
        return await get()
    queue.get = get_queued
    try:
        with pytest.raises(Drained):
            await asyncio.wait_for(worker or session.process_controls(), 15)
    finally:
        del queue.get
