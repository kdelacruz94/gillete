"""One explicitly enabled mouse: input ownership, mode lease and cleanup."""

import asyncio
from dataclasses import dataclass
import errno
import fcntl
import logging
import os
import struct
import subprocess
import threading
import time
from uuid import uuid4
import weakref

from evdev import InputDevice, ecodes

from . import battery
from .applications import launch_command, start_detached
from .device_controls import Controls
from .device_action_support import issues as device_action_issues
from .driver_mode import ModeLease, recover_leases
from .engine import Engine
from .hardware import inspect, profile_slots, transport
from .hid import TransportBusy, device_io
from .hypershift import availability
from .keyboard_map import KeyboardLost
from .macros import KeyLedger
from .model import MODELS
from .protocol import Command, DeviceStatusError, DeviceUnavailable, ProtocolError, UnexpectedInput
from .profile_activation import reachable_profiles
from .profiles import PreparedConfig
from .reports import SIDE_PLATES, decode, decode_wired, notification_kind, side_plate_notice
from .runtime import Router, UInputOutput
from .stored_actions import from_snapshot, unresolved


# Never log window titles, classes or launch argv.
logger = logging.getLogger(__name__)

# Input after a pause this long is checked against the mouse's mode even if no
# link-down/link-up notice arrived. Receiver link notices handle actual sleeps
# and off/on cycles immediately, so active reading pauses under 5 minutes need
# no radio mode checks.
IDLE_GAP_SECONDS = 300
# An awake mouse answers that check in tens of milliseconds. Input waits this
# long for the answer, so the first press after a pause is still translated.
WAKE_PROBE_SECONDS = .3
# A mouse waking from sleep sends input at once, but its receiver can answer
# "timeout" for several seconds after that. Until the mode is confirmed, the
# pointer keeps moving and new presses are held back; the check backs off up to
# WAKE_RETRY_MAX_SECONDS for WAKE_GRACE_SECONDS before giving up.
WAKE_RETRY_SECONDS = .25
WAKE_RETRY_MAX_SECONDS = 2.0
WAKE_GRACE_SECONDS = 15
# Receiver link-down notices cancel held controls and macros at once with no
# radio traffic. Only probe when a hold or macro stays active with no fresh
# mouse input for this long.
HELD_CHECK_SECONDS = 15
# Receivers whose stored-binding read can be reused when the same mouse
# reconnects (the wired V3 always reads afresh).
CACHED_PRODUCTS = (0xB4, 0xE8)
# Flash-safe per-profile polling rate hysteresis:
# - Stepping UP (e.g., 125 -> 1000 Hz entering a game) settles briefly to filter
#   transient focus flashes.
# - Stepping DOWN (e.g., 1000 -> 125 Hz leaving a game) waits longer so quick
#   alt-tabs never write to the mouse.
# - Minimum write spacing caps total writes even under rapid rule changes.
POLLING_STEP_UP_SECONDS = 1.5
POLLING_STEP_DOWN_SECONDS = 15.0
POLLING_MIN_WRITE_INTERVAL_SECONDS = 10.0


@dataclass(frozen=True)
class LinkEvent:
    """In-order link transition queued from interface-01 receiver notifications."""
    kind: str


class SessionInterrupted(ProtocolError):
    """A known normal-mode restart or lost desktop monitor needs a new session."""


def key_name(code):
    name = ecodes.KEY.get(code) or ecodes.BTN.get(code) or str(code)
    return name[0] if isinstance(name, (list, tuple)) else name


class ButtonsHeld(SessionInterrupted):
    """A button was down when the session started; grabbing it would strand the press."""


class ModeReset(SessionInterrupted):
    """The mouse answered in normal mode: it was switched off and on. It is awake, so reconnect at once."""


def held_buttons_error(held):
    # Lost input events can leave a key down in the kernel with nothing
    # pressed; only a fresh device node clears that.
    names = ', '.join(key_name(code) for code in sorted(held))
    return ButtonsHeld('Release all mouse buttons before enabling software remapping (held: ' + names
                       + '). If nothing is pressed, unplug and replug the mouse or its receiver.')


def unreachable_error(error):
    """The mouse did not answer: asleep, switched off, out of range or busy."""
    return isinstance(error, DeviceUnavailable) or isinstance(error, DeviceStatusError) and error.status in (1, 4)


def retryable_session_error(error):
    """Whether the failure that ended a session is retried. The whole policy:

    Retried after 5 s (the mouse stays requested):
      DeviceUnavailable               unplugged, asleep or out of range
      SessionInterrupted              mode lost, focus monitoring lost, the
                                      emergency stop not confirmed bound
      UnexpectedInput                 a report outside the expected protocol
      DeviceStatusError 1 or 4        the mouse was busy
      reason 'keymap'                 KeyboardLost, a TimeoutError, or a failed
                                      hyprctl call while preparing or watching
                                      the virtual keymap, with the desktop
                                      session active (see retry_reason). The
                                      4th within 2 minutes drops the mouse.
    Permanent (the mouse is dropped):
      identity mismatch               ProtocolError: another mouse answered
      unverified recovery             any cleanup step whose outcome is not
                                      verified (cleanup_error vetoes a retry)
      configuration error             ConfigurationError from the profiles
      any other error                 other ProtocolErrors, and keymap errors
                                      outside the keymap phases
    A seat-sensitive failure while the desktop session is inactive is paused,
    not dropped (the daemon's seat check).

    Classify the outer failure only. A recovery/identity error must not become
    retryable merely because a transport timeout appears in its cause chain.
    """
    return (isinstance(error, (DeviceUnavailable, SessionInterrupted, UnexpectedInput))
            or isinstance(error, DeviceStatusError) and error.status in (1, 4))


# KeyboardMap.hyprctl's own error prefix: a compositor call that failed.
KEYMAP_HYPRCTL = 'Virtual keyboard setup: '


def keymap_failure(error):
    """A keymap failure Hyprland causes by itself, as on a config reload."""
    return (isinstance(error, (KeyboardLost, TimeoutError))
            or type(error) is RuntimeError and str(error).startswith(KEYMAP_HYPRCTL))


def retry_reason(error, *, keymap_phase=False, seat_active=False):
    """'retry', 'keymap' (retried, counted by the daemon) or '' (permanent)."""
    if retryable_session_error(error):
        return 'retry'
    if keymap_phase and seat_active and keymap_failure(error):
        return 'keymap'
    return ''


def seat_sensitive_error(error):
    """A failure the desktop session going inactive can cause by itself.

    The compositor drops the virtual keyboard and the user loses access to the
    device nodes. Only the daemon can tell whether that happened, so this does
    not make the error retryable on its own.
    """
    return (isinstance(error, KeyboardLost)
            or isinstance(error, OSError) and error.errno in (errno.EACCES, errno.EPERM))


def recover_device_mode(device, state, skip=()):
    """Mode recovery for a mouse with no live session, over the transport a
    session would open (the wired V3 uses its journal-bound SessionHID)."""
    if getattr(device, 'product_id', None) == 0xE7:
        from .wired_backend import Backend
        opener = Backend(state).transport
    else:
        opener = transport
    return recover_leases(state, device.product_id, lambda: opener(device), skip)


class _UnboundOutput:
    """Placeholder until UInputOutput is created after preflight passes."""

    def key(self, code: int, value: int) -> None:
        raise RuntimeError('Virtual output is not ready')

    def relative(self, code: int, value: int) -> None:
        raise RuntimeError('Virtual output is not ready')


class DeviceSession:
    def __init__(self, device, coordinator, state, pin_profile, *, trace_controls=False, hardware=None,
                 seat_active=None):
        self.device, self.coordinator = device, coordinator
        if hardware is None and getattr(device, 'product_id', None) == 0xE7:
            from .wired_backend import Backend
            hardware = Backend(state)
        self.hardware = hardware
        self.state, self.pin_profile = state, pin_profile
        self.stop_requested = asyncio.Event()
        self.ready = False
        self.error = ''
        self.retryable = True
        self.retry_reason = ''
        self.seat_sensitive = False
        # The daemon's seat predicate. Without one, a keymap failure is never
        # attributed to Hyprland, so it is not retried.
        self.seat_active = seat_active
        # The error the keymap preparation or watch phase raised, if any.
        self.keymap_error = None
        self.quiet_retry_error = ''
        self.action_error = ''
        self.engine = None
        self.snapshot = None
        self.frames = asyncio.Queue(maxsize=4096)
        self.control_queue = asyncio.Queue(maxsize=32)
        self.io_lock = asyncio.Lock()
        self.battery = battery.Battery()
        self.battery_activity = asyncio.Event()
        self.held_activity = asyncio.Event()
        self.keymap_wake = None
        self.cached_inspection = False
        self.fds, self.evdev = {}, []
        self.output = self.io = self.lease = None
        self.failure = None
        self.launch_waiters = set()
        self.needs_mode_check = False
        self.sleeping = False
        self.side_plate = '12-button'
        self.last_input_at = 0.0
        # The PreparedConfig the full preflight (device checks and native
        # macro verification) ran against, and the last one the device check
        # accepted. Attachment and publication compare them by identity.
        self.preflight = None
        self.checked = None
        # The mode check after an input gap, while it runs; see resync_mode.
        self.resync = None
        self.controls = None
        self.retry_pace = 'backoff'
        # Set by the daemon: its per-model cache of the last full read
        # (model -> (USB path, Snapshot)), the DPI to put back when the
        # session starts, and where to report a DPI a mapped button set.
        self.snapshot_cache = None
        self.dpi_target = None
        self.dpi_changed = None
        self.polling_target = None
        self.sensitivity_target = None
        self.external_shifted = None
        self.on_hold_changed = None
        self.on_shift_toggled = None
        self.on_profile_notified = None
        self.on_battery_recorded = None
        self.current_polling = None
        self.last_polling_write_at = 0.0
        self.polling_changed = asyncio.Event()
        # Profile switches this session's buttons admitted; the daemon owns them.
        self.pins = set()
        from .control_trace import ControlTrace
        self.input_trace = ControlTrace() if trace_controls else None

    def inspect_mouse(self):
        """The mouse's stored bindings and settings, read in full only when needed.

        A reconnect of the same receiver mouse (same USB path and serial, same
        selected onboard slot) reuses the daemon's last read: a few queries
        instead of one per stored binding. Its bindings can only change through
        a mouse-memory operation, which needs this mouse disabled first; enable
        clears the cache, as do a replug and a suspend.
        """
        cache, model = self.snapshot_cache, self.device.model
        if (cache is not None and self.hardware is None
                and getattr(self.device, 'product_id', None) in CACHED_PRODUCTS):
            cached = cache.get(model)
            if cached is not None and cached[0] == getattr(self.device, 'usb_path', None):
                snapshot = cached[1]
                try:
                    with transport(self.device) as io:
                        io.require_normal_mode()
                        if (io.device_serial() == snapshot.serial and snapshot.bank == snapshot.active
                                and profile_slots(io) == (snapshot.assigned, snapshot.active)):
                            self.cached_inspection = True
                            return snapshot
                except Exception as error:
                    if unreachable_error(error):
                        raise  # Still asleep: keep the read for when it answers.
                    # Anything unexpected: read the mouse in full, which
                    # reports a real problem the way it always has.
                    logger.debug('%s: cached read not reused: %s', model, error)
            cache.pop(model, None)
        snapshot = (self.hardware.inspect if self.hardware else inspect)(self.device)
        # Only a fresh inspection can seed this session. The binding cache
        # above can outlive a battery change, even on the same USB route.
        raw = getattr(snapshot, 'metadata', {}).get('battery')
        if raw:
            try:
                pct = battery.percentage(bytes.fromhex(raw))
                self.battery.record(pct, time.monotonic())
                if self.on_battery_recorded is not None:
                    self.on_battery_recorded(pct)
            except ValueError:
                pass
        if cache is not None and self.hardware is None:
            cache[model] = (getattr(self.device, 'usb_path', None), snapshot)
        return snapshot

    def open_transport(self):
        return (self.hardware.transport if self.hardware else transport)(self.device)

    def current_input(self, generation):
        return (self.engine is not None and generation == self.engine.generation
                and self.coordinator.available and not self.coordinator.focus_pending
                and self.coordinator.emergency_ready and not self.stop_requested.is_set())

    def macro_failed(self, owner, error):
        """A macro or turbo job raised: show it in status and log it."""
        self.action_error = 'Macro failed: ' + (str(error) or type(error).__name__)
        logger.error('%s: macro on %s failed', self.device.model, owner.rsplit(':', 1)[-1],
                     exc_info=(type(error), error, error.__traceback__))

    def cleanup_error(self, label, error, *, allow_retry=False):
        had_error = bool(self.error)
        self.error = f'{self.error} {label}: {str(error) or type(error).__name__}'.strip()
        seat_active = self.seat_active is not None and self.seat_active()
        reason = retry_reason(error, keymap_phase=error is self.keymap_error, seat_active=seat_active) if allow_retry else ''
        if reason:
            if not self.retryable:
                self.retry_reason = ''
            elif reason == 'keymap' and not self.retry_reason:
                self.retry_reason = 'keymap'
        else:
            self.retryable = False
            self.retry_reason = ''
        if allow_retry and seat_sensitive_error(error):
            self.seat_sensitive = True if not had_error else self.seat_sensitive
        else:
            self.seat_sensitive = self.seat_sensitive and allow_retry and retryable_session_error(error)

    async def hardware_call(self, fn, *args, generation=None):
        async with self.io_lock:
            # A button command may have waited behind a mode/readback query.
            # Recheck after acquiring the hardware lock, before admitting a SET.
            if generation is not None and not self.current_input(generation):
                return
            # Cancellation must not leave a worker touching a closed HID fd.
            task = asyncio.create_task(asyncio.to_thread(fn, *args))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise

    def fail(self, error):
        self.stop_requested.set()
        if self.failure is not None and not self.failure.done():
            self.failure.set_result(error)

    def read_ready(self, fd, *, limit=128):
        if self.stop_requested.is_set():
            return False
        try:
            for _ in range(limit):
                with device_io():
                    raw = os.read(fd, 4096)
                if not raw:
                    raise DeviceUnavailable('Mouse input disconnected')
                decoder = self.hardware.decode if self.hardware else decode
                interface = self.fds[fd]
                if decoder in (decode, decode_wired):
                    frame = decoder(self.device.model, interface, raw, side_plate=self.side_plate)
                else:
                    frame = decoder(self.device.model, interface, raw)
                engine = self.engine
                if frame is not None:
                    assert engine is not None
                    self.frames.put_nowait((time.monotonic(), engine.generation, frame))
                else:
                    if self.device.model == MODELS[1]:
                        plate = side_plate_notice(interface, raw)
                        if plate is not None:
                            if self.side_plate != plate:
                                logger.info('%s: detected side plate %s', self.device.model, plate)
                            self.side_plate = plate
                    notice = notification_kind(interface, raw)
                    if notice == 'link_down':
                        was_sleeping = self.sleeping
                        self.sleeping = True
                        self.needs_mode_check = True
                        self.cancel_resync()
                        if not was_sleeping:
                            logger.info('%s: mouse asleep; session parked', self.device.model)
                        assert engine is not None
                        self.frames.put_nowait((time.monotonic(), engine.generation, LinkEvent('down')))
                    elif notice == 'link_up':
                        if self.sleeping:
                            logger.debug('%s: mouse radio link up', self.device.model)
                        self.sleeping = False
                        self.needs_mode_check = True
                    elif notice is None:
                        self.needs_mode_check = True
        except BlockingIOError:
            return True
        except asyncio.QueueFull:
            self.fail(ProtocolError('Mouse input queue overflowed; remapping stopped'))
        except Exception as error:
            self.fail(error)
        return False

    def capture_pending(self):
        """Fence reports already queued in hidraw at a cancellation boundary.

        Bounded reads avoid starving the desktop. If a buffer cannot be drained,
        restart this session rather than accepting uncertain presses after a stop.
        Ordinary reader callbacks may continue draining on the next loop tick.
        """
        if self.stop_requested.is_set():
            return
        for fd in self.fds:
            if not self.read_ready(fd):
                if not self.stop_requested.is_set():
                    self.fail(SessionInterrupted('Could not drain mouse input at the cancellation boundary'))
                break

    async def enqueue(self, kind, target):
        engine = self.engine
        if engine is None:
            return
        try:
            self.control_queue.put_nowait((engine.generation, kind, target))
        except asyncio.QueueFull:
            # A fast wheel mapped to DPI or a profile outpaces the USB settings
            # transactions. Skip the excess commands; the session stays up.
            self.action_error = 'Too many mouse commands at once; some were skipped'

    async def launch(self, action):
        label = action.desktop_id or action.argv[0]
        try:
            process = await asyncio.to_thread(lambda: start_detached(launch_command(action)))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            self.action_error = f'Cannot launch {label}: {error}'
            return
        self.action_error = ''
        loop = asyncio.get_running_loop()
        waiter = loop.create_future()
        owner_ref = weakref.ref(self)

        def finished(status):
            waiter.set_result(status)
            session = owner_ref()
            if status and session is not None:
                session.action_error = f'{label} exited with status {status}'

        def reap():
            status = process.wait()
            try:
                loop.call_soon_threadsafe(finished, status)
            except RuntimeError:
                pass  # The daemon's loop closed first; the program outlived it.

        # Reaped off the event loop: the program may run for as long as the
        # desktop session does, and the daemon never waits for it to end.
        threading.Thread(target=reap, name='launch reaper', daemon=True).start()
        self.launch_waiters.add(waiter)
        waiter.add_done_callback(self.launch_waiters.discard)

    def validate_profiles(self, config):
        """Device-dependent checks; a PreparedConfig is not validated again."""
        if self.engine is None:
            return
        profiles = reachable_profiles(config, self.device.model, self.engine.stored)
        issues = []
        for profile in profiles:
            missing = unresolved(profile, self.device.model, self.engine.stored)
            issues.extend(f"{profile.name}: {c} ({'HyperShift' if s else 'normal'})" for c, s in missing)
        if issues:
            raise ProtocolError('Stored firmware actions need explicit software mappings: ' + '; '.join(issues))
        for profile in profiles:
            issues.extend(f'{profile.name}: {issue}'
                          for issue in availability(profile, self.device.model, self.engine.stored).issues)
        if issues:
            raise ProtocolError('Button or HyperShift configuration needs attention: ' + '; '.join(issues))
        for profile in profiles:
            issues.extend(f'{profile.name}: {issue}' for issue in
                          device_action_issues(profile, self.device.model, self.engine.stored, self.snapshot))
        if issues:
            raise ProtocolError('Device-action configuration needs attention: ' + '; '.join(issues))
        if isinstance(config, PreparedConfig):
            self.checked = config

    async def verify_required_macros(self, prepared):
        from .stored_native import required_ids, verify as verify_native_macros
        assert self.engine is not None
        required = required_ids(self.snapshot, reachable_profiles(prepared, self.device.model, self.engine.stored))
        await self.hardware_call(verify_native_macros, self.io, self.snapshot, required)

    async def attach(self):
        """Attach under the publication lock, after a preflight against the current configuration."""
        async with self.coordinator.publication:
            prepared = self.coordinator.prepared
            if prepared is not self.preflight:
                # A reload or pin published a new configuration while this
                # session was setting up: check it before admitting input.
                self.validate_profiles(prepared)
                await self.verify_required_macros(prepared)
                self.preflight = prepared
            await self.coordinator.attach(self.device.identity, self.engine)

    def recover_previous_mode(self):
        recover_leases(self.state, self.device.product_id, self.open_transport)

    def open_inputs(self):
        for node in self.device.interfaces:
            if node['kind'] == 'input':
                with device_io():
                    source = InputDevice(node['path'])
                self.evdev.append(source)
                if source.info.vendor != 0x1532 or source.info.product != self.device.product_id:
                    raise ProtocolError('Input identity changed')
                with device_io():
                    held = source.active_keys()
                if held:
                    raise held_buttons_error(held)
                try:
                    with device_io():
                        source.grab()
                except OSError as error:
                    if error.errno == errno.EBUSY:
                        raise ProtocolError('Another application owns a mouse interface; suspend its remapping first') from error
                    raise
            elif node['kind'] == 'hidraw' and node['number'] in ('00', '01', '02'):
                with device_io():
                    fd = os.open(node['path'], os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
                self.fds[fd] = node['number']
                info = bytearray(8)
                with device_io():
                    fcntl.ioctl(fd, 0x80084803, info, True)
                if struct.unpack('IHH', info) != (3, 0x1532, self.device.product_id):
                    raise ProtocolError('Raw input identity changed')
        if len(self.fds) > 3 or len(set(self.fds.values())) != len(self.fds):
            raise ProtocolError('Mouse input interfaces are ambiguous')
        if set(self.fds.values()) != {'00', '01', '02'} or not self.evdev:
            raise DeviceUnavailable('Mouse input interfaces are incomplete; waiting for enumeration')

    def check_released(self):
        """Before any radio exchange: a held button fails the start at once.

        open_inputs checks again at the grab. Checking first keeps a retry that
        waits for a release from re-reading the mouse and reinstalling the
        virtual keyboard each time.
        """
        for node in getattr(self.device, 'interfaces', None) or ():
            if node['kind'] != 'input':
                continue
            with device_io():
                source = InputDevice(node['path'])
            try:
                with device_io():
                    held = source.active_keys()
            finally:
                source.close()
            if held:
                raise held_buttons_error(held)

    async def verify_mode(self):
        assert self.io is not None
        mode = await self.hardware_call(self.io.execute, Command(0, 0x84, bytes(2)))
        if mode == b'\0\0':
            raise ModeReset('Mouse returned to normal mode or restarted; reconnecting')
        if mode != b'\3\0':
            raise ProtocolError('Unexpected mouse mode; recovery requires attention')

    async def resync_mode(self):
        """Confirm driver mode after a sleep or long gap, waiting out a waking mouse.

        Unreachable, busy and timeout replies are retried with progressive
        backoff for up to WAKE_GRACE_SECONDS. Normal mode (the mouse was
        switched off and on) and any other error end the session as before.
        """
        deadline = time.monotonic() + WAKE_GRACE_SECONDS
        attempts = 0
        while True:
            if self.sleeping:
                return
            attempts += 1
            try:
                await self.verify_mode()
            except Exception as error:
                if self.sleeping:
                    return
                if not unreachable_error(error) or time.monotonic() >= deadline:
                    raise
            else:
                if attempts > 1:
                    logger.info('%s: mouse answered again after waking (%d checks)', self.device.model, attempts)
                if self.polling_target is not None:
                    self.polling_changed.set()
                if self.keymap_wake is not None:
                    self.keymap_wake.set()
                return
            retry_delay = min(WAKE_RETRY_MAX_SECONDS, WAKE_RETRY_SECONDS * 2 ** min(attempts - 1, 3))
            await asyncio.sleep(retry_delay)

    def start_resync(self):
        self.resync = task = asyncio.create_task(self.resync_mode())

        def finished(task):
            if not task.cancelled() and task.exception() is not None:
                self.fail(task.exception())
        task.add_done_callback(finished)

    def cancel_resync(self):
        if self.resync is not None and not self.resync.done():
            self.resync.cancel()

    @property
    def waking(self):
        return self.resync is not None and not self.resync.done()

    def finish_resync(self):
        if self.resync is not None and self.resync.done():
            resync, self.resync = self.resync, None
            if not resync.cancelled():
                resync.result()

    async def process_frames(self, router):
        previous = time.monotonic()
        self.last_input_at = previous
        while not self.stop_requested.is_set():
            timestamp, generation, item = await self.frames.get()
            if self.stop_requested.is_set():
                return
            if isinstance(item, LinkEvent):
                if item.kind == 'down':
                    self.sleeping = True
                    self.needs_mode_check = True
                    self.cancel_resync()
                    async with self.coordinator.lock:
                        if self.stop_requested.is_set():
                            return
                        engine = self.engine
                        if router.held or (engine is not None and (engine.pressed or engine.macros.jobs or engine.shift_latched)):
                            router.groups.clear()
                            if router.trace is not None:
                                router.trace.held = frozenset()
                            if engine is not None:
                                await engine.cancel(preserve_pointer=False)
                continue
            frame = item
            # A slow probe can finish while no reports arrive. Its result
            # belongs to the previous wake, even if this is the very next frame.
            self.finish_resync()
            if not frame.active:
                # All-zero release frames (including the receiver's link-drop
                # release) release held controls but never wake a sleeping
                # mouse or trigger mode/battery radio exchanges.
                had_held = bool(router.held)
                async with self.coordinator.lock:
                    if self.stop_requested.is_set():
                        return
                    if not self.coordinator.available:
                        raise SessionInterrupted('Hyprland focus monitoring is unavailable; reconnecting')
                    await router.feed(frame, activate=False)
                if had_held:
                    previous = timestamp
                    self.last_input_at = timestamp
                continue
            was_sleeping = self.sleeping
            if self.sleeping:
                logger.debug('%s: mouse awake', self.device.model)
                self.sleeping = False
            if self.resync is None and (timestamp - previous > IDLE_GAP_SECONDS or self.needs_mode_check):
                self.needs_mode_check = False
                self.start_resync()
                resync = self.resync
                if resync is not None:
                    await asyncio.wait((resync,), timeout=WAKE_PROBE_SECONDS)
                self.finish_resync()
            previous = timestamp
            self.last_input_at = timestamp
            async with self.coordinator.lock:
                if self.stop_requested.is_set():
                    return
                if not self.coordinator.available:
                    raise SessionInterrupted('Hyprland focus monitoring is unavailable; reconnecting')
                # Releases and pointer motion still pass; new presses wait for
                # focus details, for the emergency stop to be confirmed bound
                # and for a waking mouse to confirm its mode.
                engine = self.engine
                await router.feed(frame, activate=(self.resync is None
                                                   and not self.sleeping
                                                   and not self.coordinator.focus_pending
                                                   and self.coordinator.emergency_ready
                                                   and (engine is None or generation == engine.generation)))
            if self.resync is None and not self.sleeping:
                self.battery_activity.set()
                if was_sleeping and self.polling_target is not None:
                    self.polling_changed.set()

    async def process_controls(self, controls):
        while True:
            item = await self.control_queue.get()
            if item is None:
                return
            generation, kind, target = item
            if not self.current_input(generation):
                continue
            if kind == 'profile':
                admitted = await self.pin_profile(self.device.model, target)
                if isinstance(admitted, asyncio.Future):
                    self.pins.add(admitted)
                    admitted.add_done_callback(self.pins.discard)
            else:
                try:
                    result = await self.hardware_call(controls.dpi if kind == 'dpi' else controls.native, target,
                                                      generation=generation)
                except Exception as error:
                    if (retryable_session_error(error)
                            or str(error).startswith(('Setting recovery required', 'Settings recovery required',
                                                      'Power settings recovery required', 'Scroll/sensor recovery required'))):
                        raise
                    self.action_error = 'Mouse command failed: ' + (str(error) or type(error).__name__)
                    logger.warning('%s: %s(%s) failed: %s', self.device.model, kind, target, error)
                    continue
                if kind == 'dpi' and result is not None and self.dpi_changed is not None:
                    self.dpi_changed(tuple(result))

    async def watch_keymap(self):
        try:
            assert self.output is not None
            watch = self.output.keymap.watch
            if self.keymap_wake is not None:
                try:
                    await watch(wake=self.keymap_wake, sleeping=lambda: self.sleeping)
                    return
                except TypeError:
                    pass  # Custom test stub with zero-arg watch().
            await watch()
        except Exception as error:
            self.keymap_error = error
            raise

    async def watch_held_input(self):
        # Link-down notices cancel held controls and macros at once with no
        # radio traffic. Only run the 15 s check while a hold or macro is active;
        # idle sessions sleep on held_activity with zero periodic wakeups.
        engine = self.engine
        assert engine is not None
        while not self.stop_requested.is_set():
            if not (engine.pressed or engine.macros.jobs):
                self.held_activity.clear()
                await self.held_activity.wait()
                if self.stop_requested.is_set():
                    return
            await asyncio.sleep(HELD_CHECK_SECONDS)
            if (not self.sleeping and not self.waking
                    and (engine.pressed or engine.macros.jobs)
                    and time.monotonic() - self.last_input_at >= HELD_CHECK_SECONDS):
                await self.verify_mode()

    async def watch_battery(self):
        # A cached reconnect or a cable session has no fresh inspection
        # reading. The mouse just answered the mode check, so ask once now.
        # Thereafter a timer alone never sends a packet over the radio.
        # A fresh receiver inspection already tried, even if it failed.
        wired = self.device.product_id == 0xE7
        delay = 0 if wired or self.cached_inspection else battery.refresh_interval(self.battery.percent, wired=wired)
        miss_streak = 0
        while True:
            if delay:
                await asyncio.sleep(delay)
                if not wired:
                    self.battery_activity.clear()
                    await self.battery_activity.wait()
            if self.stop_requested.is_set():
                return
            if self.io_lock.locked() or self.waking or self.sleeping or not self.control_queue.empty():
                delay = 1
                continue
            percent = await self.hardware_call(battery.read_percent, self.io)
            self.battery.record(percent, time.monotonic())
            if percent is not None:
                miss_streak = 0
                if self.on_battery_recorded is not None:
                    self.on_battery_recorded(percent)
                delay = battery.refresh_interval(self.battery.percent, wired=wired)
            else:
                miss_streak += 1
                base = battery.refresh_interval(self.battery.percent, wired=wired)
                delay = min(base, 60 if miss_streak == 1 else 300 if miss_streak == 2 else base)

    async def restore_dpi(self, controls):
        """Put back the DPI Gillete last set (see the daemon's device preferences).

        While no session owns the mouse, its own DPI buttons change the DPI
        stored on it. A failed write that was rolled back is reported and the
        session carries on; an unreachable mouse or an unrecovered write ends it.
        """
        target = self.dpi_target() if self.dpi_target is not None else None
        if target is None:
            return
        try:
            if await self.hardware_call(controls.set_dpi, target):
                logger.info('%s: DPI set back to %d x %d', self.device.model, *target)
        except Exception as error:
            if retryable_session_error(error) or str(error).startswith('Setting recovery required') \
                    or str(error).startswith('Settings recovery required'):
                raise
            self.action_error = 'Could not put the saved DPI back: ' + (str(error) or type(error).__name__)
            logger.warning('%s: could not put the saved DPI back: %s', self.device.model, error)

    async def read_settings(self):
        """Live DPI, stage table and polling rate of a running session."""
        if not self.ready or self.controls is None:
            raise DeviceUnavailable('This mouse is not connected to Gillete right now')
        return await self.hardware_call(self.controls.read_settings)

    def notify_polling_change(self, profile_id=None):
        self.polling_changed.set()
        if self.ready and profile_id is not None and self.on_profile_notified is not None:
            self.on_profile_notified(profile_id)

    def seed_current_polling(self):
        raw = getattr(self.snapshot, 'settings', {}).get('polling')
        if not raw:
            return
        from .settings import decode_polling
        try:
            self.current_polling = decode_polling(bytes.fromhex(raw), self.device.product_id)
        except (ValueError, ProtocolError):
            self.current_polling = None

    async def watch_profile_polling(self, controls):
        """Apply opt-in per-profile polling rate with asymmetric anti-alt-tab debounce."""
        if self.device.product_id == 0xE7:
            return
        self.polling_changed.set()
        pending_target = None
        pending_deadline = 0.0
        while not self.stop_requested.is_set():
            if pending_target is None:
                await self.polling_changed.wait()
            if self.stop_requested.is_set():
                return
            self.polling_changed.clear()
            if self.polling_target is None or self.engine is None or not self.ready:
                pending_target = None
                continue
            if self.sleeping or self.waking:
                pending_target = None
                continue
            target = self.polling_target(self.engine.profile.id)
            if target is None or target == self.current_polling:
                pending_target = None
                continue
            now = time.monotonic()
            if target != pending_target:
                step_delay = (POLLING_STEP_DOWN_SECONDS
                              if self.current_polling is not None and target < self.current_polling
                              else POLLING_STEP_UP_SECONDS)
                since_last = (now - self.last_polling_write_at if self.last_polling_write_at
                              else POLLING_MIN_WRITE_INTERVAL_SECONDS)
                min_gap = max(0.0, POLLING_MIN_WRITE_INTERVAL_SECONDS - since_last)
                pending_target = target
                pending_deadline = now + max(step_delay, min_gap)
            remaining = pending_deadline - time.monotonic()
            if remaining > 0:
                wake = asyncio.create_task(self.polling_changed.wait())
                stop = asyncio.create_task(self.stop_requested.wait())
                try:
                    done, _ = await asyncio.wait((wake, stop), timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for waiter in (wake, stop):
                        if not waiter.done():
                            waiter.cancel()
                    await asyncio.gather(wake, stop, return_exceptions=True)
                if self.stop_requested.is_set():
                    return
                if done:
                    # Re-check whether the target changed; same target keeps its deadline.
                    continue
            pending_target = None
            if self.sleeping or self.waking or self.stop_requested.is_set() or self.engine is None:
                continue
            if self.polling_target(self.engine.profile.id) != target or target == self.current_polling:
                continue
            try:
                wrote = await self.hardware_call(controls.set_polling, target)
            except Exception as error:
                if retryable_session_error(error) or str(error).startswith(('Setting recovery required', 'Settings recovery required')):
                    raise
                self.action_error = 'Could not switch profile polling rate: ' + (str(error) or type(error).__name__)
                logger.warning('%s: could not switch profile polling rate: %s', self.device.model, error)
                continue
            self.current_polling = target
            if wrote:
                self.last_polling_write_at = time.monotonic()
                logger.info('%s: profile polling rate set to %d Hz', self.device.model, target)

    async def apply_settings(self, reviewed, draft):
        if not self.ready or self.controls is None:
            raise DeviceUnavailable('This mouse is not connected to Gillete right now')
        result = await self.hardware_call(self.controls.apply_settings, reviewed, draft)
        if draft.polling is not None:
            self.current_polling = draft.polling
            self.last_polling_write_at = time.monotonic()
        return result

    async def read_power(self):
        """Read-only hardware power and lighting state of an awake running session."""
        if not self.ready or self.io is None:
            raise DeviceUnavailable('This mouse is not connected to Gillete right now')
        from .power_reads import read_power
        result = await self.hardware_call(read_power, self.io)
        if isinstance(result.get('polling_hz'), int):
            self.current_polling = result['polling_hz']
        if isinstance(result.get('battery_percent'), int):
            self.battery.record(result['battery_percent'], time.monotonic())
            if self.on_battery_recorded is not None:
                self.on_battery_recorded(result['battery_percent'])
        return result

    async def apply_power(self, draft, *, polling=None):
        """Apply journaled hardware power/lighting and optional polling changes."""
        if not self.ready or self.controls is None:
            raise DeviceUnavailable('This mouse is not connected to Gillete right now')
        outcome = await self.hardware_call(self.controls.apply_power, draft)
        if polling is not None:
            wrote = await self.hardware_call(self.controls.set_polling, polling)
            self.current_polling = polling
            if wrote:
                self.last_polling_write_at = time.monotonic()
                if isinstance(outcome, dict) and outcome.get('status') == 'unchanged':
                    outcome = {'status': 'applied-readback-verified'}
        return outcome

    async def read_extras(self):
        """Read-only V3 HyperScroll Pro and V2/V3 optical sensor settings."""
        if not self.ready or self.io is None:
            raise DeviceUnavailable('This mouse is not connected to Gillete right now')
        from .hardware_extras import read_extras
        return await self.hardware_call(read_extras, self.io)

    async def apply_extras(self, draft):
        """Apply journaled V3 HyperScroll Pro or V2/V3 sensor calibration changes."""
        if not self.ready or self.controls is None:
            raise DeviceUnavailable('This mouse is not connected to Gillete right now')
        return await self.hardware_call(self.controls.apply_extras, draft)

    async def run(self):
        tasks = []
        primary_error = None
        loop = asyncio.get_running_loop()
        self.failure = loop.create_future()
        attached = False
        try:
            # Recovering a leftover lease first never leaves the mouse in
            # driver mode with no session while a button is held.
            await self.hardware_call(self.recover_previous_mode)
            await self.hardware_call(self.check_released)
            self.snapshot = await self.hardware_call(self.inspect_mouse)
            stored, _ = from_snapshot(self.snapshot)
            # Create the engine with a placeholder output until preflight passes.
            profile = self.coordinator.config.select(self.device.model, self.coordinator.window)
            self.engine = Engine(self.device.model, profile, KeyLedger(_UnboundOutput()), stored=stored,
                                 launch=self.launch,
                                 dpi=lambda target: self.enqueue('dpi', target),
                                 device_action=lambda target: self.enqueue('native', target),
                                 select_profile=lambda target: self.enqueue('profile', target),
                                 input_boundary=self.capture_pending,
                                 profile_sensitivity=self.sensitivity_target,
                                 external_shifted=self.external_shifted)
            self.engine.macros.on_error = self.macro_failed
            self.engine.on_hold_changed = self.on_hold_changed
            self.engine.on_profile_changed = self.notify_polling_change
            self.engine.on_shift_toggled = self.on_shift_toggled
            self.engine.on_held_activity = self.held_activity.set
            self.seed_current_polling()
            self.preflight = self.coordinator.prepared
            self.validate_profiles(self.preflight)
            if not self.coordinator.available:
                raise SessionInterrupted('Hyprland focus monitoring is unavailable')
            if self.stop_requested.is_set():
                return
            self.output = UInputOutput(f'{self.device.product_id:04x}', signature=self.coordinator.signature)
            self.engine.ledger.output = self.output
            try:
                await self.output.prepare_keyboard()
            except Exception as error:
                self.keymap_error = error
                raise
            if self.stop_requested.is_set():
                return
            self.io = await self.hardware_call(self.open_transport)
            await self.hardware_call(self.io.__enter__)
            if await self.hardware_call(self.io.device_serial) != self.snapshot.serial:
                raise ProtocolError('Mouse identity changed after inspection')
            await self.verify_required_macros(self.preflight)
            if self.stop_requested.is_set():
                return
            await self.hardware_call(self.open_inputs)
            self.lease = ModeLease(self.io, self.state / f'mode-{uuid4().hex}.json', owner='service')
            await self.hardware_call(self.lease.enter)
            if self.stop_requested.is_set():
                return
            controls = self.controls = Controls(self.io, self.snapshot, self.state)
            await self.restore_dpi(controls)
            if self.stop_requested.is_set():
                return
            router = Router(self.engine, trace=self.input_trace)
            await self.attach()
            attached = True
            # The real input-admission boundary: a Hyprland reload during the
            # setup above clears every bind, so the stop chord is confirmed
            # (and reinstalled if needed) before any press can be read.
            if self.coordinator.confirm_emergency is not None:
                await self.coordinator.confirm_emergency()
            if self.failure.done():
                raise self.failure.result()
            if self.stop_requested.is_set():
                return
            for fd in self.fds:
                loop.add_reader(fd, self.read_ready, fd)
            if self.device.product_id == 0xE8 and hasattr(self.io, '_exchange'):
                try:
                    plate_raw = await self.hardware_call(self.io._exchange, Command(0, 0xB9, bytes(1)))
                    if isinstance(plate_raw, bytes) and len(plate_raw) == 1 and plate_raw[0] in SIDE_PLATES:
                        self.side_plate = SIDE_PLATES[plate_raw[0]]
                except DeviceUnavailable:
                    raise
                except (OSError, ProtocolError):
                    pass
            self.ready = True
            tasks = [asyncio.create_task(self.process_frames(router)),
                     asyncio.create_task(self.process_controls(controls)),
                     asyncio.create_task(self.watch_held_input()),
                     asyncio.create_task(self.watch_battery()),
                     *([] if self.device.product_id == 0xE7
                       else [asyncio.create_task(self.watch_profile_polling(controls))]),
                     asyncio.create_task(self.watch_keymap()),
                     asyncio.create_task(self.stop_requested.wait())]
            done, _ = await asyncio.wait([*tasks, self.failure], return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                result = task.result()
                if isinstance(result, Exception):
                    raise result
        except Exception as error:
            primary_error = error
            self.error = str(error) or type(error).__name__
            self.retry_reason = retry_reason(
                error, keymap_phase=error is self.keymap_error,
                seat_active=self.seat_active is not None and self.seat_active())
            self.retryable = bool(self.retry_reason)
            self.seat_sensitive = seat_sensitive_error(error)
            # How soon the daemon may retry: at once for a mouse that was just
            # switched on, on release if a button was held, passively on wake
            # input for a sleeping/off mouse, otherwise after the usual backoff.
            self.retry_pace = ('now' if isinstance(error, ModeReset) else
                               'on-release' if isinstance(error, ButtonsHeld) else
                               'on-activity' if unreachable_error(error) and not isinstance(error, TransportBusy) else
                               'backoff')
            model = getattr(self.device, 'model', 'mouse')
            if self.retryable:
                # Expected while a wireless mouse is off or a mode is lost: one
                # line per distinct failure, not a traceback or flood every retry.
                log = logger.debug if self.quiet_retry_error == self.error else logger.warning
                log('%s: session ended, will retry: %s', model, self.error)
            else:
                logger.exception('%s: session failed', model)
        finally:
            self.ready = False
            if self.on_hold_changed:
                self.on_hold_changed()
            self.stop_requested.set()
            for fd in self.fds:
                loop.remove_reader(fd)
            for task in tasks:
                task.cancel()
            if self.resync is not None:
                self.resync.cancel()
                tasks.append(self.resync)
            # Release generated input before waiting for an admitted USB
            # operation to settle. A slow ioctl must not keep turbo running
            # after disconnect or Disable. Workers retain their resources
            # until they have exited; mode restoration comes afterward.
            try:
                if attached:
                    await self.coordinator.detach(self.device.identity)
                elif self.engine is not None:
                    await self.engine.disconnect()
            except Exception as error:
                self.cleanup_error('Input release failed', error)
            # An admitted setting transaction can fail during shutdown after
            # the initial disconnect. Do not lose its rollback/recovery error.
            for result in await asyncio.gather(*tasks, return_exceptions=True):
                if isinstance(result, Exception) and result is not primary_error:
                    self.cleanup_error('Session worker failed', result, allow_retry=True)
            if self.output is not None:
                try:
                    if self.engine is not None:
                        self.engine.ledger.release_all()
                except Exception as error:
                    self.cleanup_error('Output release failed', error)
                finally:
                    try:
                        self.output.close()
                    except Exception as error:
                        self.cleanup_error('Output close failed', error)
                    try:
                        await self.output.restore_keyboard()
                    except Exception as error:
                        self.cleanup_error('Keyboard map cleanup failed', error)
            if (self.lease is not None and self.lease.document is not None
                    and self.lease.document.get('status') != 'normal-mode-restored'):
                try:
                    await self.hardware_call(self.lease.restore)
                except Exception as error:
                    self.cleanup_error(f'Mode recovery retained at {self.lease.path}', error, allow_retry=True)
            if self.io is not None:
                try:
                    self.io.__exit__()
                except Exception as error:
                    self.cleanup_error('HID close failed', error)
            for fd in self.fds:
                try:
                    os.close(fd)
                except OSError as error:
                    self.cleanup_error('Input close failed', error)
            for source in self.evdev:
                try:
                    source.close()  # also releases any successful grabs
                except OSError as error:
                    self.cleanup_error('Input release failed', error)
            self.fds.clear()
            self.evdev.clear()
            # Never cancel an admitted profile switch: wait for it to settle
            # (bounded by the file-lock wait plus the save), after the mouse
            # itself has been restored.
            if self.pins:
                await asyncio.gather(*self.pins, return_exceptions=True)
