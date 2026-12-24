"""Raw reports in, translated presses out: decodes, queues and routes one mouse's input in order."""

import asyncio
from dataclasses import dataclass
import logging
import os
import time

from .hid import device_io
from .model import MODELS
from .protocol import DeviceUnavailable, ProtocolError
from .reports import Frame, notification_kind, side_plate_notice
from .session_errors import SessionInterrupted
from . import mode_watch


logger = logging.getLogger(__name__)

QUEUED_REPORTS = 4096


@dataclass(frozen=True)
class LinkEvent:
    """In-order link transition queued with the input frames.

    'down' comes from the receiver's sleep notice; 'untranslated' stands for a
    report sent before driver mode was confirmed that does not decode.
    """
    kind: str


class InputStream:
    def __init__(self, session, decode):
        self.session, self.decode = session, decode
        self.frames: asyncio.Queue = asyncio.Queue(maxsize=QUEUED_REPORTS)
        self.side_plate: str | None = None  # Until the mouse has said which one is fitted.

    # Reading, called by the event loop when a descriptor has reports.

    def read(self, fd, *, limit=128) -> bool:
        """Queue what the descriptor holds. True once it is drained, False if it may hold more."""
        session = self.session
        if session.stop_requested.is_set():
            return False
        try:
            for _ in range(limit):
                with device_io():
                    raw = os.read(fd, 4096)
                if not raw:
                    raise DeviceUnavailable('Mouse input disconnected')
                self.accept(session.inputs.fds[fd], raw)
        except BlockingIOError:
            return True
        except asyncio.QueueFull:
            session.fail(ProtocolError('Mouse input queue overflowed; remapping stopped'))
        except Exception as error:
            session.fail(error)
        return False

    def queue(self, item):
        # The engine's generation when the report was read: a stop or focus
        # change in between makes the press stale.
        self.frames.put_nowait((time.monotonic(), self.session.engine.generation, item))

    def accept(self, interface, raw):
        mode = self.session.mode
        try:
            frame = self.decode(self.session.device.model, interface, raw, side_plate=self.side_plate)
        except ProtocolError:
            if mode.confirmed and time.monotonic() - mode.last_input_at <= mode_watch.IDLE_GAP_SECONDS:
                raise
            # A mouse that just woke can still be in normal mode, where its
            # buttons send whatever is stored on it. The report is not
            # translated, but it is input: check the mode.
            mode.needs_check = True
            self.queue(LinkEvent('untranslated'))
            return
        if frame is not None:
            self.queue(frame)
        else:
            self.notice(interface, raw)

    def notice(self, interface, raw):
        """A report about the mouse itself, not about its buttons."""
        mode, model = self.session.mode, self.session.device.model
        if model == MODELS[1]:
            plate = side_plate_notice(interface, raw)
            if plate is not None and plate != self.side_plate:
                logger.info('%s: detected side plate %s', model, plate)
                self.side_plate = plate
        kind = notification_kind(interface, raw)
        if kind == 'link_down':
            if mode.link_down():
                logger.info('%s: mouse asleep; session parked', model)
            self.queue(LinkEvent('down'))
        elif kind == 'link_up':
            mode.link_up()

    def capture_pending(self):
        """Fence reports already queued in hidraw at a cancellation boundary.

        Bounded reads avoid starving the desktop. If a buffer cannot be drained,
        restart this session rather than accepting uncertain presses after a stop.
        Ordinary reader callbacks may continue draining on the next loop tick.
        """
        session = self.session
        if session.stop_requested.is_set():
            return
        for fd in session.inputs.fds:
            if not self.read(fd):
                if not session.stop_requested.is_set():
                    session.fail(SessionInterrupted('Could not drain mouse input at the cancellation boundary'))
                break

    # Routing, one report at a time in the order they were read.

    async def process(self, router):
        mode = self.session.mode
        mode.last_input_at = time.monotonic()
        while not self.session.stop_requested.is_set():
            timestamp, generation, item = await self.frames.get()
            if self.session.stop_requested.is_set():
                return
            if isinstance(item, LinkEvent) and item.kind == 'down':
                await self.release_all(router)
                continue
            # A slow probe can finish while no reports arrive. Its result
            # belongs to the previous wake, even if this is the very next frame.
            mode.finish()
            if isinstance(item, Frame) and not item.active:
                await self.release(router, item, timestamp)
                continue
            was_sleeping = mode.sleeping
            await mode.input_arrived(timestamp)
            if isinstance(item, Frame):
                await self.route(router, item, timestamp, generation)
                if mode.confirmed:
                    self.session.mouse_used(woke=was_sleeping)

    async def release_all(self, router):
        """The mouse went to sleep: nothing it held is held any longer."""
        if not self.session.mode.linked:  # It may be back since the notice was read.
            self.session.mode.link_down()
        async with self.session.coordinator.lock:
            engine = self.session.engine
            if self.session.stop_requested.is_set() or not (router.held or engine.generating or engine.shift_latched):
                return
            held = router.held
            router.release_all()
            await engine.cancel(preserve_pointer=False)
            engine.forget_held(held)

    async def release(self, router, frame, timestamp):
        """All-zero release frames (including the receiver's link-drop release)
        release held controls but never wake a sleeping mouse or trigger
        mode/battery radio exchanges."""
        had_held = bool(router.held)
        await self.feed(router, frame, admit=lambda: False)
        if had_held:
            self.session.mode.last_input_at = timestamp

    async def route(self, router, frame, timestamp, generation):
        """Releases and pointer motion always pass; new presses wait for focus
        details, for the emergency stop to be confirmed bound and for a waking
        mouse to confirm its mode. A press read before driver mode was resumed
        may name the wrong button, so it waits for its release too."""
        mode, coordinator = self.session.mode, self.session.coordinator
        await self.feed(router, frame, admit=lambda: (
            mode.confirmed and timestamp > mode.resumed_at
            and not coordinator.focus_pending and coordinator.emergency_ready
            and generation == self.session.engine.generation))

    async def feed(self, router, frame, *, admit):
        coordinator = self.session.coordinator
        async with coordinator.lock:
            if self.session.stop_requested.is_set():
                return
            if not coordinator.available:
                raise SessionInterrupted('Hyprland focus monitoring is unavailable; reconnecting')
            # Decided under the lock: the state may have changed while waiting for it.
            await router.feed(frame, activate=admit())
