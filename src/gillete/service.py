"""User-session daemon: owns the parts, answers commands, starts and stops cleanly.

Mice start disabled unless selected in the saved startup preferences. The GUI
can exit while this process keeps serving profiles and cancellable actions.

Each responsibility has its own module: supervisor (sessions and retries),
config_publisher (profile changes), emergency_guard (the stop chord),
desktop_session (suspend and seat), startup_choices, service_settings,
service_status and control_server. This one connects them.
"""

import asyncio
from collections.abc import Callable
import datetime
import fcntl
import logging
import os
import signal

from .config_publisher import ConfigPublisher, first_load
from .control_client import socket_path
from .control_server import ControlServer, HoldFeed
from .desktop_session import SeatWatch, SleepWatch
from .device_prefs import DevicePreferences, preference_path
from .device_session import DeviceSession
from .durable import journal_directory
from .emergency_guard import EmergencyGuard
from .focus import HyprlandWatcher, ProfileCoordinator
from .model import MODELS
from .notifications import Notifier
from .service_settings import SettingsCommands
from .service_status import service_status
from .startup_choices import DesktopNotReady, StartupChoices
from .session_errors import describe
from .supervisor import Supervisor


# How long a disable request waits for the session's cleanup before replying.
# The cleanup itself keeps running under the supervisor.
DISABLE_REPLY_SECONDS = 10
SUSPEND_SECONDS = 4  # logind goes ahead after five.


# Never log window titles, classes or launch argv.
logger = logging.getLogger(__name__)


def take_service_lock(directory):
    """The lock file's descriptor, held for as long as this service runs."""
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077:
        raise PermissionError('Service socket directory must be owned by you with mode 0700')
    lock = os.open(directory / 'service.lock', os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(lock)
        raise RuntimeError('A Gillete service is already running for this user; stop it first') from None
    except BaseException:
        os.close(lock)
        raise
    return lock


class Daemon:
    def __init__(self, store, *, trace_controls=False, session_factory=None):
        self.store = store
        self.session_factory = session_factory
        self.trace_controls = trace_controls
        self.started_at = datetime.datetime.now(datetime.UTC).isoformat(timespec='seconds')
        # Serializes enable and disable across local clients.
        self.command_lock = asyncio.Lock()
        # Work a session or a button started, which must settle before exit.
        self.background: set[asyncio.Task] = set()

        prepared, digest, error = first_load(store)
        self.coordinator = ProfileCoordinator(prepared)
        self.sleep = SleepWatch(self.suspended, self.resumed, self.sleep_monitor_lost)
        self.seat = SeatWatch(self.seat_lost, self.seat_returned)
        self.supervisor = Supervisor(self.coordinator, self.sleep, self.seat, create_session=self.create_session,
                                     restore_shortcut=lambda: self.emergency.recheck(),
                                     start_saved=lambda: self.startup.apply(),
                                     starting=lambda: self.startup.waiting(),
                                     on_dropped=lambda model, error: self.notifier.notify_dropped(model, error))
        self.shutdown = self.supervisor.shutdown
        self.coordinator.on_engine_error = self.supervisor.stop_identity
        self.coordinator.on_switched = self.notify_profile_switch
        self.config = ConfigPublisher(store, self.coordinator, self.supervisor, digest=digest, error=error,
                                      on_first=self.apply_startup)
        self.focus = HyprlandWatcher(self.coordinator, on_config_reloaded=lambda: self.emergency.wake.set(),
                                     on_keymap_event=self.supervisor.check_keymaps,
                                     on_lost=lambda: self.emergency.doubt())
        self.emergency = EmergencyGuard(self.focus, self.coordinator, self.supervisor,
                                        on_given_back=lambda reason: self.notifier.notify_given_back(reason))
        self.startup = StartupChoices(self.enable, self.can_start_saved, self.command_lock, self.supervisor.errors,
                                      on_dropped=lambda model, error: self.notifier.notify_dropped(model, error))
        preferences = DevicePreferences(preference_path(store.path))
        preferences.load()
        self.preferences = preferences
        self.settings = SettingsCommands(self.supervisor, preferences, self.config.require_loaded)
        self.notifier = Notifier(enabled=preferences.notifications)
        self.holds = HoldFeed(self.held_models, self.shutdown)
        self.server = ControlServer(self.check_request, self.command, self.holds)
        if prepared is not None:
            self.apply_startup(prepared)

    def apply_startup(self, prepared):
        """The saved emergency chord and startup choices, as at a normal start."""
        self.emergency.configure(prepared.config.emergency_shortcut)
        self.startup.pending.update(prepared.config.startup_models)

    # What the desktop's state means for the mice.

    async def suspended(self):
        await self.supervisor.release_engines('Suspend release failed: ')
        self.supervisor.stop_all()
        # Another system may run before the resume (hibernation). A stopped session adds no read either.
        self.supervisor.snapshots.clear()
        # logind waits for this (see SleepWatch), but only for five seconds.
        await self.supervisor.settled(SUSPEND_SECONDS)

    def resumed(self):
        self.supervisor.retry_now()

    def sleep_monitor_lost(self):
        self.supervisor.requested.clear()
        self.supervisor.stop_all()

    async def seat_lost(self):
        # Same as a suspend: release held output now, then end the sessions
        # without forgetting which mice were requested.
        await self.supervisor.release_engines('Seat change release failed: ')
        self.supervisor.stop_all()

    def seat_returned(self):
        self.supervisor.retry_now()

    def can_start_saved(self) -> bool:
        # A rejected later edit leaves the last good configuration in effect,
        # startup choices included; only no configuration at all waits.
        return (not self.shutdown.is_set() and self.supervisor.can_start()
                and self.coordinator.prepared is not None)

    # What a session asks of, and tells, the rest of the service.

    def create_session(self, model, device):
        factory, preferences = self.session_factory or DeviceSession, self.preferences
        session = factory(device, self.coordinator, journal_directory(), self.request_pin,
                          trace_controls=self.trace_controls, seat_active=lambda: self.seat.active)
        session.dpi_target = lambda: preferences.restore_target(model)
        session.sensor_target = lambda: preferences.sensor_target(model)
        session.polling_target = lambda profile: preferences.polling_target(model, profile)
        session.sensitivity_target = lambda profile: preferences.sensitivity_target(model, profile)
        session.external_shifted = lambda: self.other_mouse_shifted(model)
        session.shares_hypershift = preferences.inter_device_hypershift
        session.dpi_changed = lambda pair: self.remember_dpi(model, pair)
        session.on_hold_changed = self.holds.changed
        session.on_shift_toggled = lambda active: self.notifier.notify_hypershift_toggle(model, active)
        session.on_battery_recorded = lambda percent: self.notifier.check_battery(model, percent)
        return session

    def held_models(self):
        """Only momentary HyperShift, independent of any toggled layer."""
        return [model for model, session in self.supervisor.sessions.items()
                if session.ready and session.engine and session.engine.shift_holders]

    def other_mouse_shifted(self, model):
        """True when Inter-Device HyperShift is on and another mouse holds/latches HyperShift."""
        if not self.preferences.inter_device_hypershift():
            return False
        return any(other != model and session.ready and session.engine is not None
                   and (session.engine.shift_holders or session.engine.shift_latched)
                   for other, session in self.supervisor.sessions.items())

    def in_background(self, work) -> asyncio.Task:
        task = asyncio.create_task(work)
        self.background.add(task)
        task.add_done_callback(self.background.discard)
        return task

    async def request_pin(self, model, identifier):
        """A profile button: admit the pin as a task the daemon owns, and return it.

        The session that pressed the button neither runs nor cancels it.
        """
        return self.in_background(self.button_pin(model, identifier))

    async def button_pin(self, model, identifier):
        try:
            await self.config.pin(model, identifier)
        except Exception as error:
            # The mouse keeps running its current profile.
            logger.warning('%s: a profile button failed: %s', model, describe(error))
            session = self.supervisor.sessions.get(model)
            if session is not None:
                session.action_error = 'Could not switch profile: ' + describe(error)

    def remember_dpi(self, model, pair):
        """A mapped DPI button set this DPI: notify OSD and put it back after reconnect."""
        self.notifier.notify_dpi(model, tuple(pair))
        if self.preferences.remember(model, pair) or self.settings.warning:
            self.in_background(self.settings.save())

    def notify_profile_switch(self, model, config, profile):
        self.notifier.notify_profile(model, config.profiles[profile].name, pinned=(model in config.pinned))

    # Commands from the control socket.

    def status(self):
        return service_status(self)

    def check_request(self, data):
        if not isinstance(data, dict) or set(data) - {'command', 'model', 'profile', 'config_path', 'settings'}:
            raise ValueError('Invalid service request')
        if not isinstance(data.get('command'), str) or not isinstance(data.get('settings', {}), dict):
            raise ValueError('Invalid service request')
        if data.get('config_path') is not None and data['config_path'] != str(self.store.path.resolve()):
            raise ValueError('A service using a different profile file is already running; stop it before switching configurations')

    async def command(self, data):
        self.check_request(data)
        command = data.get('command')
        # Status and the emergency stop must answer while an enable or
        # disable is waiting on a slow mouse, so they never queue for it.
        if command == 'status':
            return self.status()
        if command == 'shutdown':
            self.stop()
            return self.status()
        self.refuse_shutdown()
        if command == 'stop-actions':
            await self.stop_actions()
            return self.status()
        async with self.command_lock:
            self.refuse_shutdown()
            return await self.queued_command(command, data)

    async def queued_command(self, command, data):
        """The commands that take effect one at a time."""
        model, request = data.get('model'), data.get('settings') or {}
        if command in self.settings.switches:
            return await self.settings.switches[command](request)
        about_a_mouse = {'enable', 'disable', 'pin', 'select-profile', *self.settings.handlers}
        if command not in about_a_mouse:
            raise ValueError('Unknown service command')
        if model not in MODELS:
            raise ValueError('Unknown mouse model')
        if command in self.settings.handlers:
            return await self.settings.handlers[command](model, request)
        if command == 'enable':
            await self.enable(model)
        elif command == 'disable':
            await self.disable(model)
        else:
            profile = data.get('profile')
            if not isinstance(profile, str) and (command == 'pin' or profile is not None):
                raise ValueError('Choose a profile or the legacy automatic selector')
            await self.config.pin(model, None if command == 'pin' and profile == 'automatic' else profile)
        return self.status()

    def refuse_shutdown(self):
        if self.shutdown.is_set():
            raise ValueError('The service is shutting down')

    def stop(self):
        self.startup.forget()
        self.shutdown.set()
        self.supervisor.wake.set()
        self.emergency.wake.set()

    async def stop_actions(self):
        """Cancel every engine's generated output, even if one of them fails."""
        self.startup.forget()
        failures = await self.supervisor.release_engines('Stop all failed: ')
        if failures:
            raise RuntimeError('Stop all could not release ' + '; '.join(
                f'{model}: {reason}' for model, reason in failures))

    def monitored(self) -> bool:
        return (self.sleep.ready and not self.sleep.suspended and self.coordinator.available
                and not self.coordinator.focus_pending)

    async def enable(self, model, wanted: Callable[[], bool] = lambda: True):
        """Take a mouse over. `wanted` is asked once more after the shortcut is there, which can take a while."""
        self.config.require_loaded()
        self.startup.pending.discard(model)
        if not self.monitored():
            raise DesktopNotReady('Focus and suspend monitoring must be available with current focus details before enabling a mouse')
        # A shutdown during the compositor request must finish ownership
        # verification so cleanup can remove any shortcut that was created.
        installation = asyncio.create_task(self.emergency.install())
        try:
            await asyncio.shield(installation)
        except asyncio.CancelledError:
            await installation
            raise
        if self.shutdown.is_set() or not self.monitored():
            raise DesktopNotReady('Desktop monitoring changed while enabling the mouse; try again when ready')
        if wanted():
            await self.supervisor.request(model)

    async def disable(self, model):
        self.startup.withdraw(model)
        self.supervisor.withdraw(model)
        if model in self.supervisor.sessions:
            try:
                # Bound the reply, not the cleanup: the supervisor still
                # collects the session once it has restored the mouse.
                await asyncio.wait_for(asyncio.shield(self.supervisor.tasks[model]), DISABLE_REPLY_SECONDS)
            except TimeoutError:
                raise RuntimeError('Mouse is still shutting down') from None

    # The process.

    def jobs(self):
        """Everything that runs until shutdown. The first to end, or fail, ends the service."""
        return [self.focus.run(), self.sleep.run(), self.seat.run(), self.config.watch(self.shutdown),
                self.supervisor.run(), self.emergency.watch(self.shutdown), self.shutdown.wait()]

    async def run(self, path=None):
        if os.geteuid() == 0:
            raise RuntimeError('Run the service as your desktop user, not root')
        path = path or socket_path()
        # Only the process that owns the lock may tear anything down: the
        # emergency receipt and socket path are shared with a running service.
        lock = take_service_lock(path.parent)
        server, jobs = None, []
        try:
            path.unlink(missing_ok=True)
            server = await self.server.start(path)
            jobs = [asyncio.create_task(job) for job in self.jobs()]
            for sig in (signal.SIGINT, signal.SIGTERM):
                asyncio.get_running_loop().add_signal_handler(sig, self.shutdown.set)
            done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
            for job in done:
                job.result()
        except Exception:
            logger.exception('Service stopped by an error')
            raise
        finally:
            try:
                await self.tear_down(server, jobs)
            finally:
                if server:
                    path.unlink(missing_ok=True)
                os.close(lock)

    async def tear_down(self, server, jobs):
        self.shutdown.set()
        self.supervisor.stop_all()  # The mice go back at once, not after the last client has its answer.
        self.holds.changed()
        if server:
            server.close()
            await server.wait_closed()
        self.startup.forget()
        # Stop supervisors first so none can create a new session during teardown.
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        # Finish any admitted enable/disable request before releasing its
        # resources. New mutation requests now fail the shutdown check.
        async with self.command_lock:
            self.supervisor.requested.clear()
        self.supervisor.close()
        await self.notifier.close()
        await asyncio.gather(*self.supervisor.tasks.values(), return_exceptions=True)
        await self.supervisor.modes.hand_back(self.supervisor.sessions, self.supervisor.devices)
        # Admitted profile switches settle (bounded by the file-lock wait).
        await asyncio.gather(*self.background, return_exceptions=True)
        await self.emergency.remove()
