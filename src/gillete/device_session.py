"""One explicitly enabled mouse: input ownership, mode lease and cleanup."""

import asyncio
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

from .applications import launch_command, start_detached
from .device_controls import Controls
from .device_action_support import issues as device_action_issues
from .driver_mode import ModeLease, recover_leases
from .engine import Engine
from .hardware import inspect, transport
from .hid import device_io
from .hypershift import availability
from .keyboard_map import KeyboardLost
from .macros import KeyLedger
from .protocol import Command, DeviceStatusError, DeviceUnavailable, ProtocolError, UnexpectedInput
from .profile_activation import reachable_profiles
from .profiles import PreparedConfig
from .reports import decode
from .runtime import Router, UInputOutput
from .stored_actions import from_snapshot, unresolved


# Never log window titles, classes or launch argv.
logger = logging.getLogger(__name__)


class SessionInterrupted(ProtocolError):
    """A known normal-mode restart or lost desktop monitor needs a new session."""


def key_name(code):
    name = ecodes.KEY.get(code) or ecodes.BTN.get(code) or str(code)
    return name[0] if isinstance(name, (list, tuple)) else name


class ButtonsHeld(SessionInterrupted):
    """A button was down when the session started; grabbing it would strand the press."""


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
        self.fds, self.evdev = {}, []
        self.output = self.io = self.lease = None
        self.failure = None
        self.launch_waiters = set()
        self.needs_mode_check = False
        # The PreparedConfig the full preflight (device checks and native
        # macro verification) ran against, and the last one the device check
        # accepted. Attachment and publication compare them by identity.
        self.preflight = None
        self.checked = None
        # Profile switches this session's buttons admitted; the daemon owns them.
        self.pins = set()
        from .control_trace import ControlTrace
        self.input_trace = ControlTrace() if trace_controls else None

    def inspect_mouse(self):
        return (self.hardware.inspect if self.hardware else inspect)(self.device)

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
                frame = decoder(self.device.model, self.fds[fd], raw)
                if frame is not None:
                    self.frames.put_nowait((time.monotonic(), self.engine.generation, frame))
                else:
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
        try:
            self.control_queue.put_nowait((self.engine.generation, kind, target))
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
            raise ProtocolError('HyperShift configuration needs attention: ' + '; '.join(issues))
        for profile in profiles:
            issues.extend(f'{profile.name}: {issue}' for issue in
                          device_action_issues(profile, self.device.model, self.engine.stored, self.snapshot))
        if issues:
            raise ProtocolError('Device-action configuration needs attention: ' + '; '.join(issues))
        if isinstance(config, PreparedConfig):
            self.checked = config

    async def verify_required_macros(self, prepared):
        from .stored_native import required_ids, verify as verify_native_macros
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
                    # Lost input events can leave a key down in the kernel with
                    # nothing pressed; only a fresh device node clears that.
                    names = ', '.join(key_name(code) for code in sorted(held))
                    raise ButtonsHeld('Release all mouse buttons before enabling software remapping (held: ' + names
                                      + '). If nothing is pressed, unplug and replug the mouse or its receiver.')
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

    async def verify_mode(self):
        mode = await self.hardware_call(self.io.execute, Command(0, 0x84, bytes(2)))
        if mode == b'\0\0':
            raise SessionInterrupted('Mouse returned to normal mode or restarted; reconnecting')
        if mode != b'\3\0':
            raise ProtocolError('Unexpected mouse mode; recovery requires attention')

    async def process_frames(self, router):
        previous = time.monotonic()
        while not self.stop_requested.is_set():
            timestamp, generation, frame = await self.frames.get()
            if self.stop_requested.is_set():
                return
            if timestamp - previous > 2 or self.needs_mode_check:
                await self.verify_mode()
                self.needs_mode_check = False
            previous = timestamp
            async with self.coordinator.lock:
                if self.stop_requested.is_set():
                    return
                if not self.coordinator.available:
                    raise SessionInterrupted('Hyprland focus monitoring is unavailable; reconnecting')
                # Releases still pass; new presses wait for focus details and
                # for the emergency stop to be confirmed bound.
                await router.feed(frame, activate=(not self.coordinator.focus_pending
                                                   and self.coordinator.emergency_ready
                                                   and generation == self.engine.generation))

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
                await self.hardware_call(controls.dpi if kind == 'dpi' else controls.native, target, generation=generation)

    async def watch_keymap(self):
        try:
            await self.output.keymap.watch()
        except Exception as error:
            self.keymap_error = error
            raise

    async def watch_held_input(self):
        # Receiver USB nodes can remain present while a wireless mouse is off.
        # Check reachability while actions/holds are active, not continuously
        # while idle. A wake after an input gap is checked before translation.
        while True:
            await asyncio.sleep(.3)
            if self.engine.pressed or self.engine.macros.jobs:
                await self.verify_mode()

    async def run(self):
        tasks = []
        primary_error = None
        loop = asyncio.get_running_loop()
        self.failure = loop.create_future()
        attached = False
        try:
            await self.hardware_call(self.recover_previous_mode)
            self.snapshot = await self.hardware_call(self.inspect_mouse)
            stored, _ = from_snapshot(self.snapshot)
            # Create the engine with a fake-free output only after preflight.
            profile = self.coordinator.config.select(self.device.model, self.coordinator.window)
            self.engine = Engine(self.device.model, profile, KeyLedger(None), stored=stored,
                                 launch=self.launch,
                                 dpi=lambda target: self.enqueue('dpi', target),
                                 device_action=lambda target: self.enqueue('native', target),
                                 select_profile=lambda target: self.enqueue('profile', target),
                                 input_boundary=self.capture_pending)
            self.engine.macros.on_error = self.macro_failed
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
            controls = Controls(self.io, self.snapshot, self.state)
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
            self.ready = True
            tasks = [asyncio.create_task(self.process_frames(router)),
                     asyncio.create_task(self.process_controls(controls)),
                     asyncio.create_task(self.watch_held_input()),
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
            self.stop_requested.set()
            for fd in self.fds:
                loop.remove_reader(fd)
            for task in tasks:
                task.cancel()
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
