"""One explicitly enabled mouse: takes over its input, runs until stopped, and puts everything back.

The parts it runs: mouse_inputs (the kernel nodes), input_stream (reports in
order), mode_watch (awake and in driver mode), profile_polling, battery and
device_controls (writes). session_errors says what each failure means.
"""

import asyncio
import errno
import inspect as introspection
import logging
import time
from typing import Any
import weakref

from . import battery
from .applications import Launcher
from .control_trace import ControlTrace
from .device_action_support import issues as device_action_issues
from .device_controls import Controls
from .driver_mode import ModeLease, recover_leases
from .engine import Engine
from .hardware import inspect, transport
from .hardware_extras import read_extras
from .hypershift import availability
from .input_stream import InputStream
from .journaled_write import by_itself
from .journals import new_journal, SERVICE
from .macros import KeyLedger
from .mode_watch import ModeWatch
from .mouse_inputs import MouseInputs
from .mouse_snapshot import profile_slots
from .power_reads import read_power
from .profile_activation import reachable_profiles
from .profile_polling import ProfilePolling
from .profiles import PreparedConfig
from .protocol import Command, DeviceUnavailable, ProtocolError, RecoveryRequired, unanswered, unreachable_error
from .reports import SIDE_PLATES, decode
from .runtime import Router, UInputOutput
from .session_errors import SessionInterrupted, SessionOutcome, already_saved, describe, ends_session
from .stored_actions import from_snapshot, unresolved
from .stored_native import required_ids, verify as verify_native_macros
from .wired_backend import Backend


# Never log window titles, classes or launch argv.
logger = logging.getLogger(__name__)

# Receivers whose stored-binding read can be reused when the same mouse
# reconnects (the wired V3 always reads afresh).
CACHED_PRODUCTS = (0xB4, 0xE8)

SKIPPED = 'Too many mouse commands at once; some were skipped'


def recover_device_mode(device, state, skip=()):
    """Mode recovery for a mouse with no live session, over the transport a
    session would open (the wired V3 uses its journal-bound SessionHID)."""
    opener = Backend(state).transport if device.product_id == 0xE7 else transport
    return recover_leases(state, device.product_id, lambda: opener(device), skip)


class StopRequested(Exception):
    """The session was asked to stop while it was still being set up."""


class _UnboundOutput:
    """Placeholder until UInputOutput is created after preflight passes."""

    def key(self, code: int, value: int) -> None:
        raise RuntimeError('Virtual output is not ready')

    def relative(self, code: int, value: int) -> None:
        raise RuntimeError('Virtual output is not ready')


class DeviceSession(SessionOutcome):
    def __init__(self, device, coordinator, state, pin_profile, *, trace_controls=False, hardware=None,
                 seat_active=None):
        super().__init__(seat_active)
        self.device, self.coordinator = device, coordinator
        if hardware is None and device.product_id == 0xE7:
            hardware = Backend(state)
        self.hardware = hardware
        self.state, self.pin_profile = state, pin_profile
        self.stop_requested = asyncio.Event()
        self.failure: Any = None
        self.ready = False
        self.attached = False
        self.quiet_retry_error = ''
        self.action_error = ''
        self.launch_error = ''
        # Filled in by the setup steps, in this order; None until then.
        self.snapshot: Any = None
        self.engine: Any = None
        self.output: Any = None
        self.io: Any = None
        self.lease: Any = None
        self.controls: Any = None
        self.inputs = MouseInputs(device)
        self.mode = ModeWatch(self)
        self.stream = InputStream(self, hardware.decode if hardware else decode)
        self.polling = ProfilePolling(self)
        self.launcher = Launcher(weakly(self.launch_reported))
        self.input_trace = ControlTrace() if trace_controls else None
        self.control_queue = asyncio.Queue(maxsize=32)
        self.io_lock = asyncio.Lock()
        self.late_errors: list[BaseException] = []
        self.battery = battery.Battery()
        self.battery_activity = asyncio.Event()
        self.cached_inspection = False
        # The PreparedConfig the full preflight (device checks and native
        # macro verification) ran against, and the last one the device check
        # accepted. Attachment and publication compare them by identity.
        self.preflight = None
        self.checked = None
        # Profile switches this session's buttons admitted; the daemon owns them.
        self.pins = set()
        # Set by the daemon: its per-model cache of the last full read
        # (model -> (USB path, Snapshot)), its keymap event, what to apply to
        # this mouse, and where to report what happens on it.
        self.snapshot_cache: Any = None
        self.polling_writes: dict[str, float] = {}
        self.verified_macros: set[int] = set()
        self.keymap_wake = asyncio.Event()  # Its own: a notice both mice shared would be taken by one.
        self.dpi_target: Any = None
        self.sensor_target: Any = None
        self.polling_target: Any = None
        self.sensitivity_target: Any = None
        self.external_shifted: Any = None
        self.shares_hypershift: Any = None  # Whether another mouse can switch this one's layer.
        self.dpi_changed: Any = None
        self.on_battery_recorded: Any = None
        self.on_hold_changed: Any = None
        self.on_shift_toggled: Any = None

    # State the rest of the service reads.

    @property
    def sleeping(self) -> bool:
        return self.mode.sleeping

    @property
    def waking(self) -> bool:
        return self.mode.waking

    @property
    def side_plate(self) -> str | None:
        return self.stream.side_plate

    @property
    def busy(self) -> bool:
        """Now is not the time for an optional query."""
        return self.io_lock.locked() or self.waking or self.sleeping or not self.control_queue.empty()

    # Setup, in order. Every step may be the last: a stop is honored between them.

    def go_on(self):
        if self.stop_requested.is_set():
            raise StopRequested

    def cached_read(self):
        """The daemon's last full read, if this is still the mouse it describes.

        A reconnect of the same receiver mouse (same USB path and serial, same
        selected onboard slot) needs a few queries instead of one per stored
        binding. Its bindings can only change through a mouse-memory operation,
        which memory_access refuses until this mouse is disabled; enable clears the cache, as do a
        replug and a suspend.
        """
        path, snapshot = self.snapshot_cache.get(self.device.model, (None, None))
        if snapshot is None or path != self.device.usb_path:
            return None
        try:
            with transport(self.device) as io:
                io.require_normal_mode()
                if (io.device_serial() == snapshot.serial and snapshot.bank == snapshot.active
                        and profile_slots(io) == (snapshot.assigned, snapshot.active)):
                    return snapshot
        except Exception as error:
            if unreachable_error(error):
                raise  # Still asleep: keep the read for when it answers.
            # Anything unexpected: read the mouse in full, which reports a real
            # problem the way it always has.
            logger.debug('%s: cached read not reused: %s', self.device.model, error)
        return None

    def inspect_mouse(self):
        """The mouse's stored bindings and settings, read in full only when needed."""
        cache, model = self.snapshot_cache, self.device.model
        cacheable = cache is not None and self.hardware is None
        if cacheable and self.device.product_id in CACHED_PRODUCTS:
            snapshot = self.cached_read()
            if snapshot is not None:
                self.cached_inspection = True
                return snapshot
            cache.pop(model, None)
        snapshot = (self.hardware.inspect if self.hardware else inspect)(self.device)
        # A stop may mean a suspend, after which another system may have changed the mouse.
        if cacheable and not snapshot.unread and not self.stop_requested.is_set():
            cache[model] = (self.device.usb_path, snapshot)
        return snapshot

    def open_transport(self):
        return (self.hardware.transport if self.hardware else transport)(self.device)

    async def read_mouse(self):
        # Recovering a leftover lease first never leaves the mouse in
        # driver mode with no session while a button is held.
        await self.hardware_call(recover_leases, self.state, self.device.product_id, self.open_transport)
        await self.hardware_call(self.inputs.check_released)
        self.snapshot = await self.hardware_call(self.inspect_mouse)
        # A cached read is as old as the last full one; the charge and the rate may have changed since.
        self.polling.seed(None if self.cached_inspection else self.snapshot)
        if not self.cached_inspection and (raw := self.snapshot.metadata.get('battery')):
            try:
                self.record_battery(battery.percentage(bytes.fromhex(raw)))
            except ValueError:
                logger.debug('%s: the inspection held no usable battery reading', self.device.model)

    def build_engine(self):
        stored, _ = from_snapshot(self.snapshot)
        profile = self.coordinator.config.select(self.device.model, self.coordinator.window)
        # The engine has a placeholder output until preflight passes.
        self.engine = engine = Engine(
            self.device.model, profile, KeyLedger(_UnboundOutput()), stored=stored, launch=self.launcher.request,
            dpi=lambda target: self.enqueue('dpi', target),
            device_action=lambda target: self.enqueue('native', target),
            select_profile=lambda target: self.enqueue('profile', target),
            input_boundary=self.stream.capture_pending,
            profile_sensitivity=self.sensitivity_target, external_shifted=self.external_shifted)
        engine.macros.on_error = self.macro_failed
        engine.on_hold_changed = self.on_hold_changed
        engine.on_profile_changed = self.notify_polling_change
        engine.on_shift_toggled = self.on_shift_toggled
        engine.on_held_activity = self.mode.held_activity.set
        self.preflight = self.coordinator.prepared
        self.validate_profiles(self.preflight)
        if not self.coordinator.available:
            raise SessionInterrupted('Hyprland focus monitoring is unavailable')

    def open_output(self):  # Worker thread. Kept at once, so that clean_up closes it even after a cancel.
        self.output = UInputOutput(f'{self.device.product_id:04x}', signature=self.coordinator.signature)

    async def prepare_output(self):
        # evdev sleeps while udev sets up the new node, which would freeze the other mouse here.
        await self.hardware_call(self.open_output)
        self.engine.ledger.output = self.output
        try:
            await self.output.prepare_keyboard()
        except Exception as error:
            self.keymap_error = error
            raise

    async def take_over(self):
        """From here on the mouse is in driver mode and its own input is grabbed."""
        self.io = await self.hardware_call(self.open_transport)
        await self.hardware_call(self.io.__enter__)
        if await self.hardware_call(self.io.device_serial) != self.snapshot.serial:
            raise ProtocolError('Mouse identity changed after inspection')
        await self.verify_required_macros(self.preflight)
        self.go_on()
        await self.hardware_call(self.inputs.open)
        self.lease = ModeLease(self.io, new_journal(self.state, 'driver-mode'), owner=SERVICE)
        try:
            await self.hardware_call(self.lease.enter)
        except OSError as error:
            if error.errno in (errno.ENOSPC, errno.EDQUOT) and not self.lease.owed:
                raise SessionInterrupted('The disk is full. Without room for its recovery journal, '
                                         'the mouse is not taken over') from error
            raise
        self.go_on()
        self.controls = Controls(self.io, self.snapshot, self.state)
        await self.restore_dpi()
        await self.restore_sensor()

    async def confirm_stop(self):
        if self.coordinator.confirm_emergency is not None:
            await self.coordinator.confirm_emergency()

    async def admit_input(self):
        await self.attach()
        # The real input-admission boundary: a Hyprland reload during the
        # setup above clears every bind, so the stop chord is confirmed
        # (and reinstalled if needed) before any press can be read.
        await self.confirm_stop()
        if self.failure.done():
            raise self.failure.result()
        self.go_on()
        for fd in self.inputs.fds:
            asyncio.get_running_loop().add_reader(fd, self.stream.read, fd)
        await self.read_side_plate()
        self.ready = True

    async def read_side_plate(self):
        """The V3's fitted plate; later changes arrive as notices."""
        if self.device.product_id != 0xE8:
            return
        try:
            raw = await self.hardware_call(self.io._exchange, Command(0, 0xB9, bytes(1)))
        except (OSError, ProtocolError) as error:
            if unanswered(error):
                raise  # Not "no plate reading here": it is asked again with the next check or session.
            logger.debug('%s: side plate not read: %s', self.device.model, error)
            return
        if len(raw) == 1 and raw[0] in SIDE_PLATES:
            self.stream.side_plate = SIDE_PLATES[raw[0]]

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
            self.attached = True

    def validate_profiles(self, config):
        """Device-dependent checks; a PreparedConfig is not validated again."""
        if self.engine is None:
            return
        model, stored = self.device.model, self.engine.stored
        profiles = reachable_profiles(config, model, stored)
        shared = self.shares_hypershift is not None and self.shares_hypershift()

        def missing(profile):
            return [f"{control} ({'HyperShift' if shifted else 'Standard'})"
                    for control, shifted in unresolved(profile, model, stored)]
        for problem, check in (
                ('Stored firmware actions need explicit software mappings: ', missing),
                ('Button or HyperShift configuration needs attention: ',
                 lambda profile: availability(profile, model, stored, shared=shared).issues),
                ('Device-action configuration needs attention: ',
                 lambda profile: device_action_issues(profile, model, stored, self.snapshot))):
            issues = [f'{profile.name}: {issue}' for profile in profiles for issue in check(profile)]
            if issues and self.snapshot is not None and self.snapshot.unread:
                # What looks missing may be there: the next session reads it again.
                raise SessionInterrupted(f'Something the profiles need could not be read from the mouse: {self.snapshot.unread}')
            if issues:
                raise ProtocolError(problem + '; '.join(issues))
        if isinstance(config, PreparedConfig):
            self.checked = config

    def needs_other_mouse(self):
        """A profile in use whose HyperShift layer only a trigger on another mouse switches, or None."""
        if self.engine is None:
            return None
        model, stored = self.device.model, self.engine.stored
        return next((profile for profile in reachable_profiles(self.coordinator.prepared, model, stored)
                     if availability(profile, model, stored).issues), None)

    async def verify_required_macros(self, prepared):
        """The stored macros these profiles play, unless checked before. A mouse gives them only in normal mode."""
        required = required_ids(self.snapshot, reachable_profiles(prepared, self.device.model, self.engine.stored))
        required -= self.verified_macros
        if required and self.lease is not None:
            raise SessionInterrupted('The profiles changed while the mouse was being taken over; reconnecting')
        await self.hardware_call(verify_native_macros, self.io, self.snapshot, required)
        self.verified_macros |= required

    # Running.

    async def hardware_call(self, fn, *args, generation=None):
        """Run one blocking operation on the mouse in a worker thread; only one runs at a time.

        A cancellation waits for the operation, however often it is repeated: a
        worker left behind could still write to a mouse that was already given
        back. It then always ends in CancelledError, so a loop that reports a
        failed command and carries on cannot miss that it has to stop.
        """
        async with self.io_lock:
            # A button command may have waited behind a mode/readback query.
            # Recheck after acquiring the hardware lock, before admitting a SET.
            if generation is not None and not self.current_input(generation):
                return None
            worker = asyncio.create_task(asyncio.to_thread(fn, *args))
            cancelled = None
            while not worker.done():
                try:
                    await asyncio.wait((worker,))
                except asyncio.CancelledError as error:
                    cancelled = error
            if cancelled is not None:
                self.unclaimed(worker.exception())
                raise cancelled
            return worker.result()

    def unclaimed(self, error):
        """What an operation raised after its caller was cancelled, so nobody else reports it."""
        if error is None:
            return
        if self.stop_requested.is_set() and ends_session(error):
            self.late_errors.append(error)  # For clean_up.
        elif isinstance(error, RecoveryRequired):
            self.fail(error)
        else:  # A refused command, say. It takes nothing away from the next session.
            logger.info('%s: a cancelled operation failed: %s', self.device.model, describe(error))

    def fail(self, error):
        """End the session. The first failure is reported; a later one counts only if a journal is still owed."""
        if self.stop_requested.is_set() and isinstance(error, RecoveryRequired):
            self.late_errors.append(error)  # For clean_up.
        self.stop_requested.set()
        if self.failure is not None and not self.failure.done():
            self.failure.set_result(error)

    def current_input(self, generation):
        return (self.engine is not None and generation == self.engine.generation
                and self.coordinator.available and not self.coordinator.focus_pending
                and self.coordinator.emergency_ready and not self.stop_requested.is_set())

    def macro_failed(self, owner, error):
        """A macro or turbo job raised: show it in status and log it."""
        self.action_error = 'Macro failed: ' + describe(error)
        logger.error('%s: macro on %s failed', self.device.model, owner.rsplit(':', 1)[-1],
                     exc_info=(type(error), error, error.__traceback__))

    def launch_reported(self, problem):
        """A program that started ('') clears what an earlier one reported, and nothing else."""
        if problem or self.action_error == self.launch_error:
            self.action_error = self.launch_error = problem

    def record_battery(self, percent):
        self.battery.record(percent, time.monotonic())
        if percent is not None and self.on_battery_recorded is not None:
            self.on_battery_recorded(percent)

    def mouse_used(self, *, woke):
        """Translated input arrived from an awake mouse in driver mode."""
        self.battery_activity.set()
        if woke:
            self.polling.changed.set()

    def mode_confirmed(self):
        """The mouse answered in driver mode after a sleep or a long pause."""
        self.polling.changed.set()
        self.keymap_wake.set()

    def resumable(self):
        """Whether driver mode may be taken again without a new session.

        Only for the receiver mice whose stored-binding read a reconnect would
        reuse as well; anything else gets the full setup.
        """
        return (self.hardware is None and self.lease is not None and not self.stop_requested.is_set()
                and self.device.product_id in CACHED_PRODUCTS)

    def notify_polling_change(self, _profile_id=None):
        """The active profile, or the rate chosen for it, changed."""
        self.polling.changed.set()

    async def enqueue(self, kind, target):
        """A mapped button asks for something slow: done in order, off the input path."""
        try:
            self.control_queue.put_nowait((self.engine.generation, kind, target))
        except asyncio.QueueFull:
            # A fast wheel mapped to DPI or a profile outpaces the USB settings
            # transactions. Skip the excess commands; the session stays up.
            self.action_error = SKIPPED

    async def process_controls(self):
        while True:
            generation, kind, target = await self.control_queue.get()
            if not self.current_input(generation):
                continue
            if kind == 'profile':
                if len(self.pins) >= self.control_queue.maxsize:
                    self.action_error = SKIPPED  # Each one is a file save; see enqueue.
                    continue
                admitted = await self.pin_profile(self.device.model, target)
                if isinstance(admitted, asyncio.Future):
                    self.pins.add(admitted)
                    admitted.add_done_callback(self.pins.discard)
                continue
            command = self.controls.dpi if kind == 'dpi' else self.controls.native
            try:
                result = await self.hardware_call(by_itself, command, target, generation=generation)
            except Exception as error:
                if ends_session(error):
                    raise
                self.action_error = 'Mouse command failed: ' + describe(error)
                logger.warning('%s: %s(%s) failed: %s', self.device.model, kind, target, error)
                continue
            if kind == 'dpi' and result is not None and self.dpi_changed is not None:
                self.dpi_changed(tuple(result))

    async def restore_dpi(self):
        """Put back the DPI Gillete last set (see the daemon's device preferences).

        While no session owns the mouse, its own DPI buttons change the DPI
        stored on it.
        """
        if self.dpi_target is None or self.dpi_target() is None or self.device.product_id == 0xE7:
            return  # On the cable the DPI cannot be written yet.

        def put_back():
            # Asked for only now: a DPI chosen while this waited for its turn is the one to keep.
            target = self.dpi_target()
            return f'{target[0]} x {target[1]}' if target is not None and by_itself(self.controls.set_dpi, target) else ''
        await self.restore_saved('DPI', put_back)

    async def restore_sensor(self):
        """Make the sensor settings again after the mouse was switched off."""
        if self.sensor_target is None or not self.sensor_target() or self.device.product_id == 0xE7:
            return  # On the cable they cannot be written yet.

        def put_back():
            target = self.sensor_target()  # As above.
            return str(target) if target and by_itself(self.controls.restore_sensor, target) else ''
        await self.restore_saved('sensor settings', put_back)

    async def restore_saved(self, what, put_back):
        """Run one of the two above; `put_back` returns what it had to set, if anything.

        A failed write that was rolled back is reported and the session carries on;
        a mouse that goes away ends it, and the next one tries again. A mouse that
        answers but has the wrong value is given up.
        """
        try:
            if restored := await self.hardware_call(put_back):
                logger.info('%s: %s set back to %s', self.device.model, what, restored)
        except Exception as error:
            if ends_session(error):
                raise
            self.action_error = f'Could not put the saved {what} back: ' + describe(error)
            logger.warning('%s: could not put the saved %s back: %s', self.device.model, what, error)

    async def watch_keymap(self):
        try:
            await self.output.keymap.watch(self.keymap_wake, lambda: self.sleeping)
        except Exception as error:
            self.keymap_error = error
            raise

    def workers(self):
        """What runs while the mouse is taken over. The first to end, or fail, ends the session."""
        jobs = [self.stream.process(Router(self.engine, trace=self.input_trace)), self.process_controls(),
                self.mode.watch_held(self.engine), battery.watch(self, self.battery_activity),
                self.watch_keymap(), self.stop_requested.wait()]
        if self.device.product_id != 0xE7:
            jobs.append(self.polling.watch(self.controls))
        return jobs

    # Settings of the running mouse, for the editor and the command line.

    async def settings_call(self, fn, *args):
        if not self.ready or self.controls is None:
            raise DeviceUnavailable('This mouse is not connected to Gillete right now')
        try:
            return await self.hardware_call(fn, *args)
        except RecoveryRequired as error:
            self.fail(error)  # As after a button: nothing is written on top of a journal that is still owed.
            raise

    async def read_settings(self):
        """Live DPI, stage table and polling rate."""
        return await self.settings_call(lambda: self.controls.read_settings())

    async def apply_settings(self, reviewed, draft):
        result = await self.settings_call(lambda: self.controls.apply_settings(reviewed, draft))
        if draft.polling is not None:
            self.polling.written(draft.polling)
        return result

    async def read_power(self):
        """Read-only hardware power and lighting state."""
        result = await self.settings_call(lambda: read_power(self.io))
        if isinstance(result.get('polling_hz'), int):
            self.polling.current = result['polling_hz']
        if isinstance(result.get('battery_percent'), int):
            self.record_battery(result['battery_percent'])
        return result

    async def apply_power(self, draft, *, polling=None):
        """Apply journaled hardware power/lighting and optional polling changes."""
        outcome = await self.settings_call(lambda: self.controls.apply_power(draft))
        if polling is not None:
            with already_saved('setting the polling rate', outcome):
                wrote = await self.settings_call(lambda: self.controls.set_polling(polling))
            self.polling.written(polling, wrote=wrote)
            if wrote and outcome.get('status') == 'unchanged':
                outcome = {'status': 'applied-readback-verified'}
        return outcome

    async def read_extras(self):
        """Read-only V3 HyperScroll Pro and V2/V3 optical sensor settings."""
        return await self.settings_call(lambda: read_extras(self.io))

    async def apply_extras(self, draft):
        """Apply journaled V3 HyperScroll Pro or V2/V3 sensor calibration changes."""
        return await self.settings_call(lambda: self.controls.apply_extras(draft))

    # The whole life of a session.

    async def run(self):
        self.failure = asyncio.get_running_loop().create_future()
        workers, failure = [], None
        try:
            if not self.coordinator.emergency_ready:
                # Known to be missing: do not take the mouse away for a chord that may not come.
                await self.confirm_stop()
                self.go_on()
            await self.read_mouse()
            self.build_engine()
            self.go_on()
            await self.prepare_output()
            self.go_on()
            await self.take_over()
            self.go_on()
            await self.admit_input()
            workers = [asyncio.create_task(worker) for worker in self.workers()]
            done, _ = await asyncio.wait([*workers, self.failure], return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                if isinstance(result := task.result(), Exception):
                    raise result
        except StopRequested:
            pass
        except Exception as error:
            failure = error
            self.failed(error)
            self.log_failure(error)
        finally:
            await self.clean_up(workers, failure)

    def log_failure(self, error):
        model = getattr(self.device, 'model', 'mouse')
        if not self.retryable:
            logger.error('%s: session failed', model, exc_info=error)
            return
        # Expected while a wireless mouse is off or a mode is lost: one
        # line per distinct failure, not a traceback or flood every retry.
        log = logger.debug if self.quiet_retry_error == self.error else logger.warning
        log('%s: session ended, will retry: %s', model, self.error)

    async def attempt(self, label, step, *, allow_retry=False):
        """One cleanup step. Its failure is recorded and never skips the steps after it."""
        try:
            result = step()
            if introspection.isawaitable(result):
                await result
        except Exception as error:
            self.cleanup_error(label, error, allow_retry=allow_retry)

    async def clean_up(self, workers, failure):
        self.ready = False
        if self.on_hold_changed:
            self.on_hold_changed()
        self.stop_requested.set()
        for fd in self.inputs.fds:
            asyncio.get_running_loop().remove_reader(fd)
        if self.mode.check is not None:
            workers.append(self.mode.check)
        for task in workers:
            task.cancel()
        # Release generated input before waiting for an admitted USB
        # operation to settle. A slow ioctl must not keep turbo running
        # after disconnect or Disable. Workers retain their resources
        # until they have exited; mode restoration comes afterward.
        if self.attached:
            await self.attempt('Input release failed', lambda: self.coordinator.detach(self.device.identity))
        elif self.engine is not None:
            await self.attempt('Input release failed', self.engine.disconnect)
        # An admitted setting transaction can fail during shutdown after
        # the initial disconnect. Do not lose its rollback/recovery error.
        results = await asyncio.gather(*workers, return_exceptions=True)
        if self.output is not None:
            await self.attempt('Output release failed', self.engine.ledger.release_all)
            await self.attempt('Output close failed', self.output.close)
            await self.attempt('Keyboard map cleanup failed', self.output.restore_keyboard)
        if self.lease is not None and self.lease.owed:
            await self.attempt(f'Mode recovery retained at {self.lease.path}',
                               lambda: self.hardware_call(self.lease.restore), allow_retry=True)
        # Only now: the restore waited for a setting someone else was still writing.
        for result in (*results, *self.late_errors):
            if isinstance(result, Exception) and result is not failure:
                self.cleanup_error('Session worker failed', result, allow_retry=True)
        if self.io is not None:
            await self.attempt('HID close failed', self.io.__exit__)
        for label, error in self.inputs.close():
            self.cleanup_error(label, error)
        # Never cancel an admitted profile switch: wait for it to settle
        # (bounded by the file-lock wait plus the save), after the mouse
        # itself has been restored.
        await asyncio.gather(*self.pins, return_exceptions=True)


def weakly(method):
    """A callback that does nothing once its object is gone."""
    reference = weakref.WeakMethod(method)

    def call(*args):
        if (target := reference()) is not None:
            target(*args)
    return call
