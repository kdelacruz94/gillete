"""User-session daemon and private local control socket.

Mice start disabled unless selected in the saved startup preferences. The GUI
can exit while this process keeps serving profiles and cancellable actions.
"""

import asyncio
from dataclasses import asdict
import datetime
import fcntl
import hashlib
import json
import logging
import os
from pathlib import Path
import signal
import socket
import struct
import time

from . import build_identity
from .activity import ActivityWatch
from .device_prefs import DevicePreferences, preference_path
from .device_session import DeviceSession, SessionInterrupted, recover_device_mode, unreachable_error
from .onboard import durable_json
from .devices import discover
from .diagnostics import transport_identity
from .emergency import BindCollision, EmergencyShortcut
from .focus import HyprlandWatcher, ProfileCoordinator
from .hardware import journal_directory
from .hotplug import HotplugWatch
from .inotify_watch import DirectoryWatch
from .macros import key_label
from .model import ConfigurationError, MODELS
from .notifications import Notifier
from .protocol import ProtocolError
from .profiles import Configuration, parse_prepared, prepare, read_capped_bytes
from .settings import POLLING, SettingsDraft
from .sleep_watcher import (
    ClosedEvent,
    GioSleepMonitor,
    LOGIN1_BUS_NAME,
    LOGIN1_MANAGER_INTERFACE,
    LOGIN1_PATH,
    NameOwnerChangedEvent,
    PREPARE_FOR_SLEEP,
    PrepareForSleepEvent,
    ReadyEvent,
    SleepMonitorFactory,
    SleepSignalGuard,
)


SEAT_GRACE_SECONDS = 15
MODE_RECOVERY_BACKOFF = 30
MODE_RECOVERY_MAX_BACKOFF = 300
RETRY_BASE_SECONDS = 5
RETRY_MAX_SECONDS = 30
# A failed session's mouse is watched for real wake input (see activity.py).
# Watched, a mouse that is asleep, off or had a button held is retried on its
# first wake report, this soon after the failure (growing to
# WAKE_RETRY_MAX_SECONDS while wake attempts keep failing), and other failures
# after the usual backoff once it has been used. A sleeping/unreachable mouse
# skips short timed retries altogether and uses this 24-hour fallback so
# Gillete never sends periodic radio probes to an idle mouse.
WAKE_RETRY_SECONDS = 1
WAKE_RETRY_MAX_SECONDS = 5
IDLE_RETRY_MAX_SECONDS = 86400
# How long a disable request waits for the session's cleanup before replying.
# The cleanup itself keeps running under the supervisor.
DISABLE_REPLY_SECONDS = 10
# An unchanged stat token skips reading the profile file, but the file is
# still read and hashed this often in case a rewrite kept the same token.
CONFIG_RECHECK_SECONDS = 10
CONFIG_WATCH_SECONDS = 2.0
# How often the supervisor runs a fallback discovery sweep when steady-state
# (all requested mice have live ready sessions, no startup/recovery timer is
# pending, and Linux netlink hotplug is active) versus while transitioning.
SUPERVISE_ACTIVE_SECONDS = 0.5
SUPERVISE_IDLE_SECONDS = 60.0
# Fallback recheck interval when Linux inotify is watching the config directory.
CONFIG_INOTIFY_FALLBACK_SECONDS = 30.0
# A pin waits at most this long for another program's lock on the profile file.
SAVE_LOCK_SECONDS = 2
# While any mouse session exists, Hyprland's configreloaded event triggers an
# immediate emergency-chord check; this periodic check is the fallback safety
# sweep. A failed reinstall retries after 1, 2, 4 and 8 seconds, then here.
EMERGENCY_CHECK_SECONDS = 60
EMERGENCY_RETRY_SECONDS = 1
# A startup enable whose shortcut install timed out or failed (not a bind
# collision) is attempted this many times, 2 then 4 seconds apart.
STARTUP_ATTEMPTS = 3
STARTUP_RETRY_SECONDS = 2
# A virtual keymap Hyprland dropped with the desktop session active is
# retried; this many such retries within the window drop the mouse.
KEYMAP_RETRY_LIMIT = 4
KEYMAP_RETRY_SECONDS = 120


# Never log window titles, classes or launch argv.
logger = logging.getLogger(__name__)


SETTINGS_COMMANDS = frozenset({'settings-read', 'settings-apply', 'dpi-keep',
                               'power-read', 'power-apply', 'polling-profile', 'sensitivity-profile',
                               'extras-read', 'extras-apply'})


def settings_view(raw, model, product):
    """Decoded live settings for the editor: hex as read, plus plain values."""
    from .settings import DPI_MAX, Stages, decode_dpi, decode_polling
    view = {'model': model, 'product': product, 'settings': raw, 'dpi_max': DPI_MAX[product],
            # The wired V3's setting writes are not validated yet.
            'writable': product != 0xE7}
    try:
        view['dpi'] = list(decode_dpi(bytes.fromhex(raw['dpi']), product))
        stages = Stages.decode(bytes.fromhex(raw['stages']), product)
        view['stages'] = {'active': stages.active, 'values': [list(v) for v in stages.values]}
    except (KeyError, ValueError) as error:
        raise ValueError('The mouse returned DPI values Gillete does not recognize: ' + str(error)) from error
    try:
        view['polling'] = decode_polling(bytes.fromhex(raw['polling']), product)
    except (KeyError, ValueError):
        view['polling'] = None
    return view


class DesktopNotReady(ValueError):
    """Enable refused because focus, suspend or session monitoring is not settled."""


def socket_path():
    return Path(os.environ.get('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}') / 'gillete/control.sock'


class Daemon:
    def __init__(self, store, *, trace_controls=False, session_factory=None):
        self.store = store
        self.session_factory = session_factory
        self.trace_controls = trace_controls
        # An unreadable or invalid file does not stop the service: it starts
        # inert (status and focus work; enable and pin are refused) until the
        # first valid publication applies the saved chord and startup choices.
        prepared, digest, failure = None, None, None
        try:
            data, digest = self.read_profile_file()
            prepared = parse_prepared(data, store.path) if data is not None else prepare(Configuration())
        except Exception as error:
            failure = error
        self.coordinator = ProfileCoordinator(prepared)
        self.emergency_wake = asyncio.Event()
        self.keymap_wake = asyncio.Event()
        self.supervisor_wake = asyncio.Event()
        self.config_wake = asyncio.Event()
        self.focus = HyprlandWatcher(self.coordinator, on_config_reloaded=self.emergency_wake.set,
                                     on_keymap_event=self.keymap_wake.set)
        self.config_watch = DirectoryWatch(store.path, self.config_wake.set)
        self.emergency = None
        self.requested = set()
        self.startup_pending = set()
        if prepared is not None:
            self.apply_startup(prepared)
        self.sessions = {}
        self.hold_watchers: set[asyncio.Event] = set()
        self.tasks = {}
        self.errors = {}
        self.retry_at = {}
        self.retry_counts = {}
        self.last_retry_log = {}
        # Retrying on activity: the earliest time a report from the mouse may
        # start a session, the passive watches, and when each mouse's current
        # outage began (to log how long reconnecting took).
        self.wake_at = {}
        self.activity = ActivityWatch(on_wake=self.supervisor_wake.set)
        self.recovery_activity = ActivityWatch(on_wake=self.supervisor_wake.set)
        self.hotplug = HotplugWatch(self.supervisor_wake.set)
        self.down_since = {}
        # Consecutive failures of sessions that input from the mouse started;
        # only these lengthen the wait for the next one (a long sleep does not).
        self.woken_failures = {}
        self.woken = set()
        # The last full read of each mouse, reused when the same mouse
        # reconnects (DeviceSession.inspect_mouse).
        self.snapshots = {}
        self.preferences = DevicePreferences(preference_path(store.path))
        self.preferences.load()
        self.preferences_lock = asyncio.Lock()
        self.preference_warning = ''
        self.notifier = Notifier(enabled=self.preferences.notifications)
        # Leftover driver-mode recovery per discovered device, keyed by (model,
        # product, USB path): the journal-directory state last scanned, lease
        # names already checked, and the last failure with its retry time.
        self.mode_recovery = {}
        self.keymap_retries = {}  # model -> clock times of its recent keymap retries
        self.startup_attempts = {}  # model -> failed startup enables so far
        self.startup_retry_at = {}  # model -> clock time of its next startup attempt
        self.suspended = False
        self.sleep_monitor_ready = False
        self.sleep_monitor_factory: SleepMonitorFactory = GioSleepMonitor
        self.sleep_guard = SleepSignalGuard()
        # The desktop session can go inactive without a suspend (a console
        # switch, another login on the seat). The compositor then drops every
        # input device, including the virtual keyboard, and the user loses
        # access to the mouse nodes until the session is active again.
        self.seat_active = True
        self.seat_monitor_ready = False
        self.seat_changed_at = None
        self.seat_query = None
        self.shutdown = asyncio.Event()
        self.config_error = ('' if failure is None else
                             'Profile file could not be loaded: ' + (str(failure) or type(failure).__name__))
        self.command_lock = asyncio.Lock()
        self.started_at = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds')
        # Shortcut ownership: enable's install, the admission and periodic
        # checks and shutdown's removal never interleave on the compositor.
        # A separate lock, so a session confirming its shortcut never waits
        # behind a disable that is waiting for that session.
        self.emergency_lock = asyncio.Lock()
        self.emergency_error = ''
        self.emergency_interval = EMERGENCY_CHECK_SECONDS
        self.emergency_retry = EMERGENCY_RETRY_SECONDS
        self.coordinator.emergency_ready = False
        self.coordinator.confirm_emergency = self.confirm_emergency
        self.coordinator.on_engine_error = self.engine_failed
        # Serializes every read-through-publication of the configuration
        # (file reloads and profile pins), so the later one is in effect.
        # Sessions take the same lock to attach.
        self.publication_lock = self.coordinator.publication
        self.pin_tasks = set()
        self.config_token = None
        # Only identify bytes that were successfully published. In particular,
        # a repeated parse failure must not look like a return to a good file.
        self.config_digest = digest if prepared is not None else None
        self.config_checked_at = 0.0
        self.clock = time.monotonic

    def apply_startup(self, prepared):
        """The saved emergency chord and startup choices, as at a normal start."""
        config = prepared.config
        self.emergency = EmergencyShortcut(self.focus, shortcut=config.emergency_shortcut)
        self.startup_pending = set(config.startup_models)

    def refuse_without_configuration(self):
        if self.coordinator.prepared is None:
            raise ValueError(self.config_error or 'No profile configuration is loaded')

    def validate_config(self, config):
        for session in self.sessions.values():
            session.validate_profiles(config)

    async def publish(self, prepared):
        """Commit a validated candidate, on the loop, with the publication lock held.

        A session whose device check has not seen this candidate (one that
        reached preflight after validate_config ran) is checked now. One that
        rejects it is stopped fail-closed, and detached first, so it never
        runs the candidate; the other sessions do.
        """
        rejected = []
        for session in list(self.sessions.values()):
            if getattr(session, 'engine', None) is None or getattr(session, 'checked', None) is prepared:
                continue
            try:
                session.validate_profiles(prepared)
            except Exception as error:
                rejected.append((session, error))
        for session, error in rejected:
            await self.stop_session(session, getattr(getattr(session, 'device', None), 'identity', None),
                                    'The new profile configuration cannot run on this mouse: ', error)
        failures = await self.coordinator.reload(prepared)
        # A mouse that could not switch (for example an output release
        # error) is stopped fail-closed; the other keeps the new configuration.
        for identity, error in failures.items():
            session = next((s for s in self.sessions.values()
                            if getattr(getattr(s, 'device', None), 'identity', None) == identity), None)
            await self.stop_session(session, identity, 'Could not apply the new profile configuration: ', error)

    async def engine_failed(self, identity, reason, error):
        session = next((s for s in self.sessions.values()
                        if getattr(getattr(s, 'device', None), 'identity', None) == identity), None)
        await self.stop_session(session, identity, reason, error)

    async def stop_session(self, session, identity, reason, error):
        """Stop one mouse fail-closed with the error, and detach its engine."""
        if session is not None:
            failure = ProtocolError(reason + (str(error) or type(error).__name__))
            fail = getattr(session, 'fail', None)
            if fail is not None:
                fail(failure)
            else:
                session.stop_requested.set()
        if identity in self.coordinator.engines:
            try:
                await self.coordinator.detach(identity)
            except Exception:
                pass  # The session's teardown closes its virtual device.

    async def request_pin(self, model, identifier):
        """A profile button: admit the pin as a task the daemon owns, and return it.

        The session that pressed the button neither runs nor cancels it.
        """
        task = asyncio.create_task(self.button_pin(model, identifier))
        self.pin_tasks.add(task)
        task.add_done_callback(self.pin_tasks.discard)
        return task

    async def button_pin(self, model, identifier):
        try:
            await self.pin(model, identifier)
        except Exception as error:
            # The mouse keeps running its current profile.
            session = self.sessions.get(model)
            if session is not None:
                session.action_error = 'Could not switch profile: ' + (str(error) or type(error).__name__)

    def prepare_pin(self, model, identifier, *, current=None):
        """Worker thread: read the profile file, apply the pin and prepare it."""
        config = self.store.read()
        if identifier is None or identifier == ':automatic':
            config.pinned.pop(model, None)
        elif identifier in (':next', ':prev'):
            order = list(config.profiles)
            if not order:
                raise ValueError('No profiles configured')
            active = current if current in config.profiles else config.pinned.get(model, config.defaults[model])
            index = order.index(active) if active in order else 0
            step = 1 if identifier == ':next' else -1
            config.pinned[model] = order[(index + step) % len(order)]
        else:
            if identifier not in config.profiles:
                raise ValueError('Unknown profile')
            config.pinned[model] = identifier
        return prepare(config)

    async def pin(self, model, identifier):
        self.refuse_without_configuration()
        # The publication lock is held until the save and the publication
        # have settled, whether they succeeded or failed.
        async with self.publication_lock:
            session = self.sessions.get(model)
            current = (session.engine.profile.id
                       if session is not None and getattr(session, 'engine', None) is not None else None)
            prepared = await asyncio.to_thread(self.prepare_pin, model, identifier, current=current)
            # Only the device-dependent check runs on the loop.
            self.validate_config(prepared)
            config = prepared.config
            save = asyncio.create_task(asyncio.to_thread(
                self.store.save, config, expected_revision=config.revision, lock_timeout=SAVE_LOCK_SECONDS))
            try:
                encoded = await asyncio.shield(save)
            except asyncio.CancelledError:
                # A saved file is still published, so it and the running
                # configuration agree.
                try:
                    encoded = await save
                except Exception:
                    raise asyncio.CancelledError from None
                await self.publish(prepared)
                self.config_token, self.config_digest = None, hashlib.sha256(encoded).hexdigest()
                self.config_error = ''
                raise
            # The watcher re-reads the new file once and finds it is what was
            # just published, so it does not parse it again.
            await self.publish(prepared)
            self.config_token, self.config_digest = None, hashlib.sha256(encoded).hexdigest()
            self.config_error = ''

    def held_models(self):
        """Only momentary HyperShift, independent of any toggled layer."""
        return [model for model, session in self.sessions.items()
                if session.ready and getattr(session.engine, 'shift_holders', None)]

    def other_mouse_shifted(self, model):
        """True when Inter-Device HyperShift is on and another mouse holds/latches HyperShift."""
        if not self.preferences.inter_device_hypershift():
            return False
        return any(
            other != model and session.ready and getattr(session, 'engine', None) is not None
            and (session.engine.shift_holders or session.engine.shift_latched)
            for other, session in self.sessions.items()
        )

    def holds_changed(self):
        # Called from input handling. Each viewer reads the latest state on
        # its own task, so a slow editor can never hold up a button release.
        for changed in self.hold_watchers:
            changed.set()

    async def watch_holds(self, reader, writer):
        """Send a snapshot on connection and on changes, until either end closes."""
        changed = asyncio.Event()
        self.hold_watchers.add(changed)
        closed = asyncio.create_task(reader.read(1))
        closed.add_done_callback(lambda _: changed.set())
        previous = None
        try:
            while not self.shutdown.is_set() and not closed.done():
                changed.clear()
                held = self.held_models()
                if held != previous:
                    writer.write((json.dumps({'ok': True, 'result': held}) + '\n').encode())
                    await asyncio.wait_for(writer.drain(), 3)
                    previous = held
                await changed.wait()
        except OSError:
            pass
        finally:
            self.hold_watchers.discard(changed)
            closed.cancel()
            await asyncio.gather(closed, return_exceptions=True)

    def status(self):
        now = time.monotonic()
        held = self.held_models()
        config, emergency = self.coordinator.config, self.emergency
        routes = {model: transport_identity(session.device) for model, session in self.sessions.items()
                  if getattr(session, 'device', None) is not None}
        batteries = {model: session.battery.status(now) for model, session in self.sessions.items()
                     if session.ready and getattr(session, 'battery', None) is not None
                     and not (model in self.tasks and self.tasks[model].done())}
        return {'running': True, 'config_path': str(self.store.path.resolve()),
                'build': build_identity(), 'pid': os.getpid(), 'started_at': self.started_at,
                'startup_pending': sorted(self.startup_pending),
                'focus_available': self.coordinator.available,
                'focus_pending': self.coordinator.focus_pending,
                'focus': asdict(self.coordinator.window), 'focus_error': self.focus.last_error,
                'suspended': self.suspended, 'suspend_monitor': self.sleep_monitor_ready,
                'session_active': self.seat_active, 'session_monitor': self.seat_monitor_ready,
                # Without a loaded configuration the chord is unknown: the
                # configured and saved entries are left out.
                # Claimed only while the base chord is confirmed bound.
                'emergency_shortcut': (emergency.label if emergency is not None and emergency.installed
                                       and self.coordinator.emergency_ready else None),
                'emergency_error': self.emergency_error,
                'emergency_skipped': list(emergency.skipped) if emergency is not None else [],
                **({'emergency_shortcut_configured': emergency.label} if emergency is not None else {}),
                **({'emergency_shortcut_saved': config.emergency_shortcut} if config else {}),
                'emergency_shortcut_restart_required': bool(emergency is not None and config
                                                            and emergency.label != config.emergency_shortcut),
                'configuration_error': self.config_error,
                'preference_warning': self.preference_warning,
                'inter_device_hypershift': self.preferences.inter_device_hypershift(),
                'notifications': self.preferences.notifications(),
                'owned_leases': sorted(str(s.lease.path) for m, s in self.sessions.items()
                                       if getattr(s, 'lease', None) and not (m in self.tasks and self.tasks[m].done())),
                'devices': {model: {'requested': model in self.requested,
                                    'hypershift_held': model in held,
                                    'active': bool(self.sessions.get(model) and self.sessions[model].ready
                                                   and not (model in self.tasks and self.tasks[model].done())),
                                    'profile': (self.sessions[model].engine.profile.id
                                                if self.sessions.get(model) and self.sessions[model].engine
                                                and not (model in self.tasks and self.tasks[model].done()) else None),
                                    'error': self.errors.get(model, ''),
                                    'mode_recovery_error': next((r['error'] for k, r in self.mode_recovery.items()
                                                                 if k[0] == model and r.get('error')), ''),
                                    'transport': routes.get(model),
                                    'battery': batteries.get(model),
                                    'retry_in_ms': (int(max(0, self.retry_at.get(model, 0) - now) * 1000)
                                                    if model in self.requested and model not in self.sessions else 0),
                                    'retry_on_input': (model in self.requested and model not in self.sessions
                                                       and model in self.wake_at),
                                    'waking': bool(getattr(self.sessions.get(model), 'waking', False)),
                                    'sleeping': bool(getattr(self.sessions.get(model), 'sleeping', False)),
                                    **({'side_plate': getattr(self.sessions.get(model), 'side_plate', '12-button')}
                                       if model == MODELS[1] else {}),
                                    'action_error': getattr(self.sessions.get(model), 'action_error', ''),
                                    'active_macros': sum(not job.done() for job in self.sessions[model].engine.macros.jobs.values()) if self.sessions.get(model) and self.sessions[model].engine else 0,
                                    'mode': (None if config is None else
                                             'pinned' if model in config.pinned else 'automatic'),
                                    **({'input_trace': self.sessions[model].input_trace.document(self.sessions[model].engine)}
                                       if self.trace_controls and model in self.sessions
                                       and self.sessions[model].engine is not None
                                       and self.sessions[model].input_trace is not None else {})} for model in MODELS}}

    def check_request(self, data):
        if not isinstance(data, dict) or set(data) - {'command', 'model', 'profile', 'config_path', 'settings'}:
            raise ValueError('Invalid service request')
        if 'settings' in data and not isinstance(data['settings'], dict):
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
            self.startup_pending.clear()
            self.shutdown.set()
            self.supervisor_wake.set()
            self.emergency_wake.set()
            return self.status()
        if command == 'stop-actions':
            if self.shutdown.is_set():
                raise ValueError('The service is shutting down')
            await self.stop_actions()
            return self.status()
        # Serialize enable/disable and shortcut ownership across local clients.
        async with self.command_lock:
            return await self._command(data)

    async def stop_actions(self):
        """Cancel every engine's generated output, even if one of them fails."""
        self.startup_pending.clear()
        failures = await self.release_engines('Stop all failed: ')
        if failures:
            raise RuntimeError('Stop all could not release ' + '; '.join(
                f'{model}: {reason}' for model, reason in failures))

    async def release_engines(self, label):
        """Cancel every engine's output; a session that cannot release is stopped.

        Returns the (model, reason) failures.
        """
        failures = []
        async with self.coordinator.lock:
            for identity, engine in list(self.coordinator.engines.items()):
                model = getattr(engine, 'model', identity)
                try:
                    await engine.cancel(preserve_pointer=False)
                except Exception as error:
                    failures.append((model, str(error) or type(error).__name__))
                    continue
                # Never report success while the ledger still holds a key.
                ledger = getattr(engine, 'ledger', None)
                if ledger is not None and (held := sorted({code for codes in ledger.owners.values() for code in codes})):
                    failures.append((model, 'Still holding ' + ', '.join(map(key_label, held))))
        for model, reason in failures:
            # Closing the session's virtual device makes the kernel release
            # whatever this engine could not.
            session = self.sessions.get(model)
            if session is not None:
                session.action_error = label + reason
                session.stop_requested.set()
        return failures

    async def emergency_lost(self, error):
        """The stop chord is not confirmed bound: admit no input, release held output."""
        self.coordinator.emergency_ready = False
        if error is not None:
            self.emergency_error = str(error) or type(error).__name__
        await self.release_engines('Emergency shortcut missing; release failed: ')

    def emergency_confirmed(self):
        self.coordinator.emergency_ready = True
        self.emergency_error = ''

    async def install_emergency(self):
        """Enable: install the chord (and its variants) under shortcut ownership."""
        async with self.emergency_lock:
            try:
                if self.emergency is None:
                    raise RuntimeError('No emergency shortcut is configured')
                await self.emergency.install()
            except Exception as error:
                await self.emergency_lost(error)
                raise
            self.emergency_confirmed()

    async def check_emergency(self):
        """Verify the base chord is bound; reinstall it, with install's collision checks, if not."""
        async with self.emergency_lock:
            try:
                if self.emergency is None:
                    raise RuntimeError('No emergency shortcut is configured')
                if not await self.emergency.verify():
                    # Fence running input before the compositor round trips.
                    await self.emergency_lost(None)
                    await self.emergency.install()
            except Exception as error:
                await self.emergency_lost(error)
                raise
            self.emergency_confirmed()

    async def confirm_emergency(self):
        """Session admission: readers start only once the chord is confirmed bound."""
        try:
            await self.check_emergency()
        except BindCollision:
            raise  # Another program's bind holds the chord: permanent, not retried.
        except Exception as error:
            raise SessionInterrupted('Emergency shortcut is not installed: '
                                     + (str(error) or type(error).__name__)) from error

    async def watch_emergency(self):
        """Re-read the stop chord on Hyprland config reloads and on a fallback timer.

        A Hyprland config reload clears every bind but can leave the keymap,
        and so each session, healthy. A failed reinstall retries with backoff.
        """
        failures = 0
        while not self.shutdown.is_set():
            delay = (self.emergency_interval if not failures else
                     min(self.emergency_interval, self.emergency_retry * 2 ** (failures - 1)))
            self.emergency_wake.clear()
            try:
                await asyncio.wait_for(self.emergency_wake.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
            if not self.sessions or self.emergency is None or self.shutdown.is_set():
                failures = 0
                continue
            try:
                await self.check_emergency()
            except Exception:
                failures += 1
            else:
                failures = 0

    async def _command(self, data):
        self.check_request(data)
        command, model = data.get('command'), data.get('model')
        if command == 'status':
            return self.status()
        if self.shutdown.is_set() and command != 'shutdown':
            raise ValueError('The service is shutting down')
        if command in {'enable', 'disable', 'pin', 'select-profile', *SETTINGS_COMMANDS} and model not in MODELS:
            raise ValueError('Unknown mouse model')
        if command in SETTINGS_COMMANDS:
            return await self.settings_command(command, model, data.get('settings') or {})
        if command in {'enable', 'pin', 'select-profile'}:
            self.refuse_without_configuration()
        if command == 'enable':
            self.startup_pending.discard(model)
            if (not self.sleep_monitor_ready or not self.coordinator.available
                    or self.coordinator.focus_pending or self.suspended):
                raise DesktopNotReady('Focus and suspend monitoring must be available with current focus details before enabling a mouse')
            # A shutdown during the compositor request must finish ownership
            # verification so cleanup can remove any shortcut that was created.
            installation = asyncio.create_task(self.install_emergency())
            try:
                await asyncio.shield(installation)
            except asyncio.CancelledError:
                await installation
                raise
            if (self.shutdown.is_set() or self.suspended or not self.sleep_monitor_ready
                    or not self.coordinator.available or self.coordinator.focus_pending):
                raise DesktopNotReady('Desktop monitoring changed while enabling the mouse; try again when ready')
            if model in self.tasks and self.tasks[model].done():
                await self.collect_session(model, self.tasks[model])
            self.requested.add(model)
            self.errors.pop(model, None)
            self.retry_at[model] = 0
            self.retry_counts.pop(model, None)
            self.last_retry_log.pop(model, None)
            # An explicit enable reads the mouse in full: its memory may have
            # been changed while it was disabled.
            self.snapshots.pop(model, None)
            self.forget_outage(model)
            self.supervisor_wake.set()
        elif command == 'disable':
            self.startup_pending.discard(model)
            self.requested.discard(model)
            self.retry_counts.pop(model, None)
            self.last_retry_log.pop(model, None)
            self.forget_outage(model)
            self.supervisor_wake.set()
            if model in self.sessions:
                self.sessions[model].stop_requested.set()
                try:
                    # Bound the reply, not the cleanup: the supervisor still
                    # collects the session once it has restored the mouse.
                    await asyncio.wait_for(asyncio.shield(self.tasks[model]), DISABLE_REPLY_SECONDS)
                except TimeoutError:
                    raise RuntimeError('Mouse is still shutting down') from None
        elif command in {'pin', 'select-profile'}:
            if command == 'pin' and not isinstance(data.get('profile'), str):
                raise ValueError('Choose a profile or the legacy automatic selector')
            identifier = data.get('profile')
            if command == 'pin' and identifier == 'automatic': identifier = None
            await self.pin(model, identifier)
        elif command == 'inter-device-hypershift':
            payload = data.get('settings') if isinstance(data.get('settings'), dict) else data
            enabled = payload.get('enabled')
            if type(enabled) is not bool:
                raise ValueError('Choose true or false for inter-device HyperShift')
            changed = self.preferences.set_inter_device_hypershift(enabled)
            if changed or self.preference_warning:
                await self.save_preferences()
            return {'inter_device_hypershift': self.preferences.inter_device_hypershift(),
                    'warning': self.preference_warning}
        elif command == 'notifications':
            payload = data.get('settings') if isinstance(data.get('settings'), dict) else data
            enabled = payload.get('enabled')
            if type(enabled) is not bool:
                raise ValueError('Choose true or false for desktop notifications')
            changed = self.preferences.set_notifications(enabled)
            if changed or self.preference_warning:
                await self.save_preferences()
            return {'notifications': self.preferences.notifications(),
                    'warning': self.preference_warning}
        elif command == 'stop-actions':
            await self.stop_actions()
        elif command == 'shutdown':
            self.startup_pending.clear()
            self.shutdown.set()
            self.supervisor_wake.set()
            self.emergency_wake.set()
        else:
            raise ValueError('Unknown service command')
        return self.status()

    def live_session(self, model):
        session = self.sessions.get(model)
        if (session is None or not session.ready
                or (model in self.tasks and self.tasks[model].done())):
            raise ValueError('Gillete is not connected to this mouse right now. Move it to wake it, '
                             'or take it over on the Status tab.')
        if getattr(session, 'sleeping', False):
            raise ValueError('This mouse is asleep right now. Move it to wake it, then try again.')
        return session

    async def settings_command(self, command, model, request):
        """DPI and polling through the running session (see device_controls)."""
        if command == 'dpi-keep':
            keep = request.get('keep')
            if type(keep) is not bool:
                raise ValueError('Choose whether to keep the DPI')
            pair = None
            if (keep and model in self.sessions and self.sessions[model].ready
                    and not getattr(self.sessions[model], 'sleeping', False)):
                session = self.live_session(model)
                pair = settings_view(await session.read_settings(), model, session.device.product_id)['dpi']
            self.preferences.set_keep(model, keep, pair)
            await self.save_preferences()
            return {'model': model, **self.preference_view(model)}
        if command == 'polling-profile':
            self.refuse_without_configuration()
            config = self.coordinator.config
            assert config is not None
            profile_id = request.get('profile')
            polling = request.get('polling')
            if not isinstance(profile_id, str) or profile_id not in config.profiles:
                raise ValueError('Unknown profile')
            if polling is not None and type(polling) is not int:
                raise ValueError('Polling rate must be 125, 500, 1000 or omitted')
            changed = self.preferences.set_profile_polling(model, profile_id, polling)
            if changed or self.preference_warning:
                await self.save_preferences()
            session = self.sessions.get(model)
            if session is not None and session.ready:
                session.notify_polling_change()
            return {'model': model, 'profile_polling': self.preferences.profile_polling(model),
                    'warning': self.preference_warning}
        if command == 'sensitivity-profile':
            self.refuse_without_configuration()
            config = self.coordinator.config
            assert config is not None
            profile_id = request.get('profile')
            sensitivity = request.get('sensitivity')
            if not isinstance(profile_id, str) or profile_id not in config.profiles:
                raise ValueError('Unknown profile')
            if sensitivity is not None and type(sensitivity) is not int:
                raise ValueError('Sensitivity must be an integer percentage (25..300) or omitted')
            changed = self.preferences.set_profile_sensitivity(model, profile_id, sensitivity)
            if changed or self.preference_warning:
                await self.save_preferences()
            return {'model': model, 'profile_sensitivity': self.preferences.profile_sensitivity(model),
                    'warning': self.preference_warning}
        session = self.live_session(model)
        if command == 'power-read':
            return {**await session.read_power(),
                    'profile_polling': self.preferences.profile_polling(model),
                    'profile_sensitivity': self.preferences.profile_sensitivity(model)}
        if command == 'power-apply':
            from .power_controls import PowerDraft, max_battery_preset
            allowed = {'preset', 'idle_sleep_seconds', 'low_power_percent', 'battery_curve',
                       'led_max_battery_brightness', 'smart_illumination', 'rgb_brightness',
                       'chroma_effect', 'chroma_color', 'polling'}
            if set(request) - allowed:
                raise ValueError('Invalid power settings field')
            preset = request.get('preset')
            if preset is not None:
                if preset != 'max-battery':
                    raise ValueError('Unknown power preset')
                base = max_battery_preset(session.device.product_id)
            else:
                base = PowerDraft()
            draft = PowerDraft(
                idle_sleep_seconds=request.get('idle_sleep_seconds', base.idle_sleep_seconds),
                low_power_percent=request.get('low_power_percent', base.low_power_percent),
                battery_curve=request.get('battery_curve', base.battery_curve),
                led_max_battery_brightness=request.get('led_max_battery_brightness', base.led_max_battery_brightness),
                smart_illumination=request.get('smart_illumination', base.smart_illumination),
                rgb_brightness=request.get('rgb_brightness', base.rgb_brightness),
                chroma_effect=request.get('chroma_effect', base.chroma_effect),
                chroma_color=request.get('chroma_color', base.chroma_color),
            )
            polling = request.get('polling')
            if polling is not None and (type(polling) is not int or polling not in POLLING):
                raise ValueError('Polling rate must be 125, 500 or 1000 Hz')
            outcome = await session.apply_power(draft, polling=polling)
            return {**await session.read_power(),
                    'profile_polling': self.preferences.profile_polling(model),
                    'profile_sensitivity': self.preferences.profile_sensitivity(model),
                    'outcome': outcome.get('status', 'applied') if isinstance(outcome, dict) else 'applied'}
        if command == 'extras-read':
            return await session.read_extras()
        if command == 'extras-apply':
            from .hardware_extras import ExtrasDraft
            allowed = {'wheel_mode', 'smart_reel_auto', 'smart_reel_level', 'scroll_stage',
                       'scroll_acceleration', 'scroll_accel_level', 'scroll_browsing_mode',
                       'smart_tracking', 'lift_off_distance'}
            if set(request) - allowed:
                raise ValueError('Invalid scroll or sensor settings field')
            draft = ExtrasDraft(
                wheel_mode=request.get('wheel_mode'),
                smart_reel_auto=request.get('smart_reel_auto'),
                smart_reel_level=request.get('smart_reel_level'),
                scroll_stage=request.get('scroll_stage'),
                scroll_acceleration=request.get('scroll_acceleration'),
                scroll_accel_level=request.get('scroll_accel_level'),
                scroll_browsing_mode=request.get('scroll_browsing_mode'),
                smart_tracking=request.get('smart_tracking'),
                lift_off_distance=request.get('lift_off_distance'),
            )
            outcome = await session.apply_extras(draft)
            return {**await session.read_extras(),
                    'outcome': outcome.get('status', 'applied') if isinstance(outcome, dict) else 'applied'}
        if command == 'settings-apply':
            reviewed, draft = request.get('reviewed'), request.get('draft')
            if (not isinstance(reviewed, dict) or not isinstance(draft, dict)
                    or set(draft) - {'dpi', 'stages', 'active', 'polling'}
                    or any(not isinstance(v, str) for v in reviewed.values())):
                raise ValueError('Invalid settings change')
            def as_pair(value: object) -> tuple[int, int]:
                if not isinstance(value, (list, tuple)) or len(value) != 2:
                    raise ValueError('Invalid DPI pair')
                x, y = value
                if type(x) is not int or type(y) is not int:
                    raise ValueError('Invalid DPI pair')
                return x, y

            raw_dpi = draft.get('dpi')
            raw_stages = draft.get('stages')
            dpi_pair: tuple[int, int] | None = None if raw_dpi is None else as_pair(raw_dpi)
            stages_tuple: tuple[tuple[int, int], ...] | None = (
                None if raw_stages is None else tuple(as_pair(v) for v in raw_stages)
            )
            change = SettingsDraft(dpi=dpi_pair, stages=stages_tuple,
                                   active=draft.get('active'), polling=draft.get('polling'))
            await session.apply_settings(reviewed, change)
        view = settings_view(await session.read_settings(), model, session.device.product_id)
        if command == 'settings-apply' and (self.preferences.remember(model, view['dpi']) or self.preference_warning):
            await self.save_preferences()
        return {**view, **self.preference_view(model)}

    def preference_view(self, model):
        entry = self.preferences.entry(model)
        return {'keep_dpi': entry['keep_dpi'], 'saved_dpi': list(entry['dpi']) if entry['dpi'] else None,
                'warning': self.preference_warning}

    def remember_dpi(self, model, pair):
        """A mapped DPI button set this DPI: notify OSD and put it back after reconnect."""
        self.notifier.notify_dpi(model, tuple(pair))
        if self.preferences.remember(model, pair) or self.preference_warning:
            task = asyncio.create_task(self.save_preferences())
            self.pin_tasks.add(task)
            task.add_done_callback(self.pin_tasks.discard)

    def notify_profile_switch(self, model, profile_id):
        config = self.coordinator.config
        if config is None or profile_id not in config.profiles:
            return
        self.notifier.notify_profile(model, config.profiles[profile_id].name,
                                     pinned=(model in config.pinned))

    async def save_preferences(self):
        async with self.preferences_lock:
            document = self.preferences.document()
            try:
                await asyncio.to_thread(self.preferences.save, document, writer=durable_json)
                self.preference_warning = ''
            except OSError as error:
                self.preference_warning = f'DPI preferences are in effect for this session only. Could not save: {error}'
                logger.warning('%s', self.preference_warning)

    async def client(self, reader, writer):
        try:
            try:
                raw = writer.get_extra_info('socket').getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                _, uid, _ = struct.unpack('3i', raw)
                if uid != os.getuid():
                    raise PermissionError('Service accepts only its owning user')
                line = await asyncio.wait_for(reader.readline(), 3)
                if len(line) > 16384:
                    raise ValueError('Service request is too large')
                data = json.loads(line)
                if isinstance(data, dict) and data.get('command') == 'watch-hypershift':
                    self.check_request(data)
                    await self.watch_holds(reader, writer)
                    return
                result = {'ok': True, 'result': await self.command(data)}
            except Exception as error:
                result = {'ok': False, 'error': str(error)}
            try:
                writer.write((json.dumps(result) + '\n').encode())
                await writer.drain()
            except OSError:
                pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    async def start_preferences(self):
        # A rejected later edit leaves the last good configuration in effect,
        # startup choices included; only no configuration at all waits.
        if (not self.startup_pending or self.shutdown.is_set() or self.suspended or not self.seat_active
                or not self.sleep_monitor_ready or not self.coordinator.available
                or self.coordinator.focus_pending or self.coordinator.prepared is None):
            return
        for model in list(self.startup_pending):
            if self.clock() < self.startup_retry_at.get(model, 0):
                continue
            async with self.command_lock:
                # A user's Disable / Stop action may have arrived while waiting.
                if model not in self.startup_pending or self.shutdown.is_set():
                    continue
                try:
                    await self._command({'command': 'enable', 'model': model})
                    self.startup_attempts.pop(model, None)
                except DesktopNotReady:
                    # Focus or suspend state moved while the shortcut was being
                    # installed (common in the first seconds after login). That
                    # is the same wait as before the attempt, not a failure:
                    # keep the choice and try again once the monitors settle.
                    self.startup_pending.add(model)
                    return
                except (OSError, ValueError, RuntimeError) as error:
                    attempts = self.startup_attempts.get(model, 0) + 1
                    if (isinstance(error, (TimeoutError, RuntimeError)) and not isinstance(error, BindCollision)
                            and attempts < STARTUP_ATTEMPTS):
                        # The compositor may still be starting just after login.
                        self.startup_attempts[model] = attempts
                        self.startup_retry_at[model] = self.clock() + STARTUP_RETRY_SECONDS * 2 ** (attempts - 1)
                        logger.warning('%s: startup enable failed, retrying', model, exc_info=True)
                        self.startup_pending.add(model)
                        self.errors[model] = f'Startup: {str(error) or type(error).__name__}; retrying'
                        continue
                    self.startup_attempts.pop(model, None)
                    self.errors[model] = 'Startup: ' + (str(error) or type(error).__name__)
                    logger.exception('%s: startup enable failed', model)

    def supervisor_idle(self) -> bool:
        """True when steady-state: all requested mice are ready or parked passively,
        nothing is starting, and no short timed retry/recovery is active."""
        if self.suspended or not self.seat_active:
            return True
        if not self.hotplug.active or self.startup_pending:
            return False
        if not self.coordinator.available:
            return False
        now = time.monotonic()
        for model in self.requested:
            session = self.sessions.get(model)
            if session is not None:
                if not session.ready or (model in self.tasks and self.tasks[model].done()):
                    return False
                continue
            # A mouse waiting passively on ActivityWatch needs no 0.5 s poll;
            # ActivityWatch wakes supervisor_wake immediately on real input.
            if model in self.wake_at and self.activity.watching(model) and now < self.retry_at.get(model, 0):
                continue
            return False
        for record in self.mode_recovery.values():
            if record.get('retry_at') and not record.get('wait_for_input'):
                return False
        return True

    async def supervise(self):
        while not self.shutdown.is_set():
            self.supervisor_wake.clear()
            await self.supervise_once()
            if self.shutdown.is_set():
                break
            timeout = SUPERVISE_IDLE_SECONDS if self.supervisor_idle() else SUPERVISE_ACTIVE_SECONDS
            if self.supervisor_wake.is_set():
                continue
            wake = asyncio.create_task(self.supervisor_wake.wait())
            stop = asyncio.create_task(self.shutdown.wait())
            try:
                await asyncio.wait((wake, stop), timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for waiter in (wake, stop):
                    if not waiter.done():
                        waiter.cancel()
                await asyncio.gather(wake, stop, return_exceptions=True)

    def reset_retry(self, model=None):
        models = (model,) if model is not None else tuple(set(self.retry_counts) | set(self.retry_at) | set(self.last_retry_log))
        for item in models:
            self.retry_counts.pop(item, None)
            self.last_retry_log.pop(item, None)
            self.retry_at[item] = 0
            self.wake_at.pop(item, None)
        for key, record in self.mode_recovery.items():
            if model is None or key[0] == model:
                self.recovery_activity.disarm(key)
                record.pop('wait_for_input', None)
                record['retry_at'] = 0
        self.supervisor_wake.set()

    async def collect_session(self, model, task):
        if self.tasks.get(model) is not task:
            return
        session = self.sessions.pop(model)
        self.tasks.pop(model)
        try:
            task.result()
        except asyncio.CancelledError:
            session.error, session.retryable = 'Mouse session was cancelled', False
        except Exception as error:
            # An exception escaping run() has no verified cleanup outcome.
            session.error, session.retryable = str(error) or type(error).__name__, False
            logger.error('%s: session escaped its cleanup', model, exc_info=error)
        if session.error:
            self.errors[model] = session.error
            if session.retryable and getattr(session, 'retry_reason', '') == 'keymap':
                if self.keymap_retry_exhausted(model):
                    session.retryable = False
                    self.errors[model] += (f' (repeated {KEYMAP_RETRY_LIMIT} times in '
                                           f'{KEYMAP_RETRY_SECONDS // 60} minutes)')
                    self.requested.discard(model)
                else:
                    # A Hyprland reload also clears the binds: put the
                    # stop chord back now (the rebuilt session confirms
                    # it again before reading input).
                    await self.recheck_emergency()
            elif (not session.retryable and getattr(session, 'seat_sensitive', False)
                    and await self.seat_interrupted()):
                self.errors[model] = 'Paused while the desktop session was inactive: ' + session.error
            elif not session.retryable:
                self.requested.discard(model)
            if model not in self.requested:
                self.retry_counts.pop(model, None)
                self.last_retry_log.pop(model, None)
                self.forget_outage(model)
                logger.info('%s: session dropped: %s', model, self.errors[model])
            elif session.retryable:
                count = self.retry_counts.get(model, 0) + 1
                self.retry_counts[model] = count
                now = time.monotonic()
                self.down_since.setdefault(model, now)
                delay = min(RETRY_MAX_SECONDS, RETRY_BASE_SECONDS * 2 ** (count - 1))
                pace = getattr(session, 'retry_pace', 'backoff')
                device = getattr(session, 'device', None)
                woken = self.woken_failures[model] = (self.woken_failures.get(model, 0) + 1
                                                      if model in self.woken else 0)
                if pace == 'now' and count == 1:
                    delay = 0
                    self.wake_at.pop(model, None)
                elif device is not None and self.activity.arm(model, device, wake_on_release=(pace == 'on-release')):
                    # Watched: a genuine wake report from the mouse starts the retry.
                    self.wake_at[model] = now + (min(WAKE_RETRY_MAX_SECONDS, WAKE_RETRY_SECONDS * 2 ** max(0, woken - 3))
                                                 if pace != 'backoff' else delay)
                    # A sleeping/unreachable mouse waits passively rather than
                    # burning battery on 5s..300s periodic RF wake probes.
                    delay = (IDLE_RETRY_MAX_SECONDS if pace == 'on-activity'
                             else min(IDLE_RETRY_MAX_SECONDS, RETRY_BASE_SECONDS * 2 ** (count - 1)))
                else:
                    self.wake_at.pop(model, None)
                self.retry_at[model] = now + delay
                log = logger.debug if self.last_retry_log.get(model) == self.errors[model] else logger.info
                self.last_retry_log[model] = self.errors[model]
                log('%s: session will retry %s: %s', model,
                    'when the mouse is used again' if model in self.wake_at else f'in {delay} s', self.errors[model])
            else:
                self.retry_counts.pop(model, None)
                self.last_retry_log.pop(model, None)
                self.retry_at[model] = time.monotonic() + RETRY_BASE_SECONDS
                logger.info('%s: session paused: %s', model, self.errors[model])
        else:
            self.retry_counts.pop(model, None)
            self.last_retry_log.pop(model, None)
            self.retry_at[model] = 0
            self.forget_outage(model)
            logger.info('%s: session stopped', model)

    def forget_outage(self, model):
        self.wake_at.pop(model, None)
        self.down_since.pop(model, None)
        self.woken_failures.pop(model, None)
        self.woken.discard(model)
        self.activity.disarm(model)

    async def supervise_once(self):
        await self.start_preferences()
        for model, task in list(self.tasks.items()):
            if self.sessions[model].ready:
                self.errors.pop(model, None)
                self.retry_counts.pop(model, None)
                self.last_retry_log.pop(model, None)
                self.wake_at.pop(model, None)
                self.woken_failures.pop(model, None)
                for key, record in self.mode_recovery.items():
                    if key[0] == model:
                        self.recovery_activity.disarm(key)
                        record.pop('wait_for_input', None)
                        record.pop('failures', None)
                        self.clear_mode_error(record, model)
                if model in self.down_since:
                    logger.info('%s: session ready again after %.1f s', model, time.monotonic() - self.down_since.pop(model))
            if task.done():
                await self.collect_session(model, task)
        devices = await asyncio.to_thread(discover)
        await self.recover_modes(devices)
        if not self.coordinator.available:
            for session in self.sessions.values():
                session.stop_requested.set()
        if self.coordinator.prepared is None:
            return  # No configuration loaded: no session can start.
        for model in list(self.requested):
            if model not in self.sessions and not self.seat_active:
                self.errors.setdefault(model, 'Waiting for the desktop session to become active')
            if (model in self.sessions or self.suspended or not self.seat_active or not self.sleep_monitor_ready
                    or not self.coordinator.available or self.coordinator.focus_pending):
                continue
            now = time.monotonic()
            woken = False
            if now < self.retry_at.get(model, 0):
                wake = self.wake_at.get(model)
                if wake is None or now < wake or not self.activity.active(model):
                    continue
                woken = True
                logger.debug('%s: the mouse sent input; retrying now', model)
            matches = [d for d in devices if d.model == model]
            if len(matches) != 1:
                self.errors[model] = 'Connect exactly one transport for this mouse' if matches else 'Mouse not connected'
                continue
            session = (self.session_factory or DeviceSession)(matches[0], self.coordinator, journal_directory(),
                                                              self.request_pin, trace_controls=self.trace_controls,
                                                              seat_active=lambda: self.seat_active)
            self.activity.disarm(model)
            (self.woken.add if woken else self.woken.discard)(model)
            session.quiet_retry_error = self.last_retry_log.get(model, '')
            session.snapshot_cache = self.snapshots
            session.dpi_target = lambda model=model: self.preferences.restore_target(model)
            session.dpi_changed = lambda pair, model=model: self.remember_dpi(model, pair)
            session.polling_target = lambda profile_id, model=model: self.preferences.polling_target(model, profile_id)
            session.sensitivity_target = lambda profile_id, model=model: self.preferences.sensitivity_target(model, profile_id)
            session.external_shifted = lambda model=model: self.other_mouse_shifted(model)
            session.on_hold_changed = self.holds_changed
            session.on_shift_toggled = lambda active, model=model: self.notifier.notify_hypershift_toggle(model, active)
            session.on_profile_notified = lambda pid, model=model: self.notify_profile_switch(model, pid)
            session.on_battery_recorded = lambda pct, model=model: self.notifier.check_battery(model, pct)
            session.keymap_wake = self.keymap_wake
            self.sessions[model] = session
            task = asyncio.create_task(session.run())
            task.add_done_callback(lambda _t: self.supervisor_wake.set())
            self.tasks[model] = task
            log = logger.debug if model in self.last_retry_log else logger.info
            log('%s: session starting', model)

    def keymap_retry_exhausted(self, model):
        """Record a keymap retry; True on the limit-th within the window."""
        now = self.clock()
        recent = [at for at in self.keymap_retries.get(model, ()) if now - at < KEYMAP_RETRY_SECONDS]
        recent.append(now)
        self.keymap_retries[model] = recent
        return len(recent) >= KEYMAP_RETRY_LIMIT

    async def recheck_emergency(self):
        if self.emergency is None:
            return
        try:
            await self.check_emergency()
        except Exception:
            pass  # Reported as emergency_error; admission and the watch retry it.

    def read_profile_file(self):
        """Worker thread: the capped bytes and their SHA-256, or None if missing."""
        try:
            data = read_capped_bytes(self.store.path, self.store.MAX_BYTES)
        except FileNotFoundError:
            return None, 'missing'
        return data, hashlib.sha256(data).hexdigest()

    async def read_changed_config(self):
        """Return the candidate configuration and its digest, or None if unchanged."""
        now = self.clock()
        try:
            stat = self.store.path.stat()
            token = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        except FileNotFoundError:
            token = 'missing'
        if token == self.config_token and now - self.config_checked_at < CONFIG_RECHECK_SECONDS:
            return None
        # Record the attempt first: a file that cannot be read or parsed is
        # not retried until it changes or the next forced check.
        self.config_token, self.config_checked_at = token, now
        if token != 'missing' and stat.st_size > self.store.MAX_BYTES:
            raise ConfigurationError('Configuration exceeds size limit')
        data, digest = await asyncio.to_thread(self.read_profile_file)
        if digest == self.config_digest:
            self.config_error = ''
            return None
        if data is None:
            return await asyncio.to_thread(prepare, Configuration()), digest
        return await asyncio.to_thread(parse_prepared, data, self.store.path), digest

    async def recover_modes(self, devices):
        """Return mice with no live session to normal mode after a crash.

        Runs off the event loop through the transport a session would open, so
        the usual rediscovery, identity checks and hidraw lock apply. Leases a
        live session holds are skipped, and so is every mouse of a model that
        has a session (an enable in flight included). A device is rescanned only
        after the journal directory or the set of held leases changes; a failure
        is recorded for that device and retried after MODE_RECOVERY_BACKOFF seconds.
        """
        if self.shutdown.is_set() or self.suspended or not self.seat_active:
            return
        state = journal_directory()
        owned = {str(s.lease.path) for s in self.sessions.values() if getattr(s, 'lease', None)}
        try:
            changed = (state.stat().st_mtime_ns, frozenset(owned))
        except OSError:
            changed = (None, frozenset(owned))  # No journal directory yet, so no lease to recover.
        keys = set()
        for device in devices:
            key = (device.model, getattr(device, 'product_id', None), getattr(device, 'usb_path', None))
            keys.add(key)
            record = self.mode_recovery.setdefault(key, {'examined': set()})
            # A requested mouse waiting passively on input recovers any leftover
            # lease inside DeviceSession.run() as soon as it wakes.
            if (key[1] is None or device.model in self.sessions
                    or (device.model in self.requested and device.model in self.wake_at)
                    or record.get('scanned') == changed):
                continue
            if record.get('wait_for_input'):
                if not self.recovery_activity.active(key):
                    continue
                self.recovery_activity.disarm(key)
                record['wait_for_input'] = False
                record['retry_at'] = 0
            elif time.monotonic() < record.get('retry_at', 0):
                continue
            try:
                examined = await asyncio.to_thread(recover_device_mode, device, state, owned | record['examined'])
            except Exception as error:
                record['error'] = 'Driver-mode recovery failed: ' + (str(error) or type(error).__name__)
                if unreachable_error(error) and self.recovery_activity.arm(key, device):
                    record['wait_for_input'] = True
                    record.pop('retry_at', None)
                else:
                    failures = record.get('failures', 0) + 1
                    record['failures'] = failures
                    backoff = (min(MODE_RECOVERY_MAX_BACKOFF, MODE_RECOVERY_BACKOFF * 2 ** (failures - 1))
                               if unreachable_error(error) else MODE_RECOVERY_BACKOFF)
                    record['retry_at'] = time.monotonic() + backoff
                self.errors.setdefault(device.model, record['error'])
                continue
            record['examined'].update(examined)  # Never reopen the mouse for another serial's lease.
            record['scanned'] = changed
            record.pop('failures', None)
            record.pop('wait_for_input', None)
            self.recovery_activity.disarm(key)
            self.clear_mode_error(record, device.model)
        for key in set(self.mode_recovery) - keys:
            # A replugged mouse is checked again from scratch.
            self.recovery_activity.disarm(key)
            self.clear_mode_error(self.mode_recovery.pop(key), key[0])
            self.snapshots.pop(key[0], None)
            self.activity.disarm(key[0])
            self.reset_retry(key[0])

    def clear_mode_error(self, record, model):
        message = record.pop('error', None)
        if message is not None and self.errors.get(model) == message:
            self.errors.pop(model)

    async def reload_config(self):
        async with self.publication_lock:
            await self._reload_config()

    async def _reload_config(self):
        try:
            candidate = await self.read_changed_config()
            if candidate is None:
                return
            prepared, digest = candidate
            self.validate_config(prepared)
            inert = self.coordinator.prepared is None
            await self.publish(prepared)
            if inert:
                self.apply_startup(prepared)
            self.config_digest = digest
            self.config_error = ''
        except Exception as error:
            # A rejected change stops nothing: the mice keep the last good
            # configuration until a valid file is published. Any failure is
            # reported this way, so the watch task never dies.
            message = 'Latest profile change was not applied: ' + (str(error) or type(error).__name__)
            if self.config_error != message:
                self.config_error = message
                logger.exception('Latest profile change was not applied')

    async def watch_config(self):
        self.config_watch.start()
        try:
            while not self.shutdown.is_set():
                self.config_wake.clear()
                await self.reload_config()
                if self.shutdown.is_set():
                    break
                if not self.config_watch.active:
                    self.config_watch.start()
                timeout = CONFIG_INOTIFY_FALLBACK_SECONDS if self.config_watch.active else CONFIG_WATCH_SECONDS
                if self.config_wake.is_set():
                    continue
                wake = asyncio.create_task(self.config_wake.wait())
                stop = asyncio.create_task(self.shutdown.wait())
                try:
                    await asyncio.wait((wake, stop), timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for waiter in (wake, stop):
                        if not waiter.done():
                            waiter.cancel()
                    await asyncio.gather(wake, stop, return_exceptions=True)
        finally:
            self.config_watch.stop()

    async def _terminate_subprocess(self, process):
        if process is None or process.returncode is not None:
            return
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), 3)
        except asyncio.TimeoutError:
            if process.returncode is None:
                process.kill()
            await process.wait()

    async def _on_suspend(self):
        self.suspended = True
        # Another system may run before the resume (hibernation).
        self.snapshots.clear()
        await self.release_engines('Suspend release failed: ')
        for session in self.sessions.values():
            session.stop_requested.set()

    async def watch_sleep(self):
        monitor = self.sleep_monitor_factory()
        guard = SleepSignalGuard(
            bus_name=getattr(monitor, 'bus_name', LOGIN1_BUS_NAME),
            object_path=getattr(monitor, 'object_path', LOGIN1_PATH),
            interface=getattr(monitor, 'interface', LOGIN1_MANAGER_INTERFACE),
            member=getattr(monitor, 'member', PREPARE_FOR_SLEEP),
        )
        self.sleep_guard = guard
        try:
            async for event in monitor.events():
                if isinstance(event, ReadyEvent):
                    guard.set_owner(event.owner)
                    self.sleep_monitor_ready = guard.owner is not None
                    if self.sleep_monitor_ready and event.suspended and not self.suspended:
                        guard.suspended = True
                        await self._on_suspend()
                elif isinstance(event, NameOwnerChangedEvent):
                    if guard.handle_name_owner_changed(
                        sender=event.sender,
                        path=event.path,
                        interface=event.interface,
                        member=event.member,
                        params=event.params,
                    ):
                        self.sleep_monitor_ready = guard.owner is not None
                elif isinstance(event, PrepareForSleepEvent):
                    if not self.sleep_monitor_ready:
                        guard.rejected += 1
                        continue
                    transition = guard.handle_prepare_for_sleep(
                        sender=event.sender,
                        path=event.path,
                        interface=event.interface,
                        member=event.member,
                        params=event.params,
                        destination=event.destination,
                    )
                    if transition is True:
                        await self._on_suspend()
                    elif transition is False:
                        self.suspended = False
                        self.reset_retry()
                elif isinstance(event, ClosedEvent):
                    raise RuntimeError('Suspend monitor disconnected')
            raise RuntimeError('Suspend monitor disconnected')
        finally:
            self.sleep_monitor_ready = False
            self.requested.clear()
            for session in self.sessions.values():
                session.stop_requested.set()
            await monitor.close()

    async def busctl(self, *args):
        process = await asyncio.create_subprocess_exec(
            'busctl', '--system', '--json=short', *args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(process.communicate(), 3)
        except BaseException:
            if process.returncode is None:
                process.kill()
            await process.wait()
            raise
        if process.returncode or len(out) > 65536:
            raise RuntimeError('Desktop session query failed')
        return json.loads(out)['data']

    async def desktop_session(self):
        """Object path of the logind session this service's desktop runs in."""
        session = os.environ.get('XDG_SESSION_ID', '')
        if not session:
            # "auto" is the caller's session, or else the user's display session.
            session = await self.busctl('get-property', 'org.freedesktop.login1', '/org/freedesktop/login1/session/auto',
                                        'org.freedesktop.login1.Session', 'Id')
        path, = await self.busctl('call', 'org.freedesktop.login1', '/org/freedesktop/login1',
                                  'org.freedesktop.login1.Manager', 'GetSession', 's', str(session))
        if not isinstance(path, str) or not path.startswith('/org/freedesktop/login1/session/'):
            raise RuntimeError('Unexpected desktop session path')
        return path

    async def refresh_seat(self):
        if self.seat_query is None:
            return
        active = await self.busctl('get-property', 'org.freedesktop.login1', self.seat_query,
                                   'org.freedesktop.login1.Session', 'Active')
        if not isinstance(active, bool):
            raise RuntimeError('Unexpected desktop session state')
        if active != self.seat_active:
            self.seat_active = active
            self.seat_changed_at = time.monotonic()
            if not active:
                # Same as a suspend: release held output now, then end the
                # sessions without forgetting which mice were requested.
                await self.release_engines('Seat change release failed: ')
                for session in self.sessions.values():
                    session.stop_requested.set()
            else:
                self.reset_retry()

    async def seat_interrupted(self):
        """True when a failure may have come from the session going inactive."""
        if not self.seat_monitor_ready:
            return False
        try:
            await self.refresh_seat()
        except (OSError, ValueError, RuntimeError, asyncio.TimeoutError):
            return False
        return (not self.seat_active or self.seat_changed_at is not None
                and time.monotonic() - self.seat_changed_at < SEAT_GRACE_SECONDS)

    async def watch_seat(self):
        # Never ends the service: without a session monitor, mice behave as
        # before this watcher existed (a seat loss needs a manual Enable).
        while not self.shutdown.is_set():
            process = None
            try:
                self.seat_query = await self.desktop_session()
                process = await asyncio.create_subprocess_exec(
                    'dbus-monitor', '--system',
                    f"type='signal',sender='org.freedesktop.login1',interface='org.freedesktop.DBus.Properties',member='PropertiesChanged',path='{self.seat_query}'",
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, limit=16384)
                stdout = process.stdout
                assert stdout is not None
                while line := await stdout.readline():
                    if b'member=NameAcquired' in line:
                        await self.refresh_seat()
                        self.seat_monitor_ready = True
                    elif b'member=PropertiesChanged' in line and self.seat_monitor_ready:
                        await self.refresh_seat()
            except (OSError, ValueError, RuntimeError, asyncio.TimeoutError):
                pass
            finally:
                self.seat_monitor_ready = False
                self.seat_query = None
                if not self.seat_active:
                    self.seat_active, self.seat_changed_at = True, time.monotonic()
                await self._terminate_subprocess(process)
            await asyncio.sleep(5)

    async def run(self, path=None):
        if os.geteuid() == 0:
            raise RuntimeError('Run the service as your desktop user, not root')
        path = path or socket_path()
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if path.parent.stat().st_uid != os.getuid() or path.parent.stat().st_mode & 0o077:
            raise PermissionError('Service socket directory must be owned by you with mode 0700')
        lock_fd = os.open(path.parent / 'service.lock', os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        # Only the process that owns the lock may tear anything down: the
        # emergency receipt and socket path are shared with a running service.
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(lock_fd)
            raise RuntimeError('A Gillete service is already running for this user; stop it first') from None
        except BaseException:
            os.close(lock_fd)
            raise
        jobs = []
        server = None
        try:
            path.unlink(missing_ok=True)
            server = await asyncio.start_unix_server(self.client, str(path), limit=16385)
            os.chmod(path, 0o600)
            self.hotplug.start()
            jobs = [asyncio.create_task(self.focus.run()), asyncio.create_task(self.watch_sleep()),
                    asyncio.create_task(self.watch_seat()),
                    asyncio.create_task(self.watch_config()), asyncio.create_task(self.supervise()),
                    asyncio.create_task(self.watch_emergency()),
                    asyncio.create_task(self.shutdown.wait())]
            for sig in (signal.SIGINT, signal.SIGTERM):
                asyncio.get_running_loop().add_signal_handler(sig, self.shutdown.set)
            done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
            for job in done:
                job.result()
        except Exception:
            logger.exception('Service stopped by an error')
            raise
        finally:
            self.shutdown.set()
            self.holds_changed()
            if server:
                server.close()
                await server.wait_closed()
            self.startup_pending.clear()
            # Stop supervisors first so none can create a new session during teardown.
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            # Finish any admitted enable/disable request before releasing its
            # resources. New mutation requests now fail the shutdown check.
            async with self.command_lock:
                self.requested.clear()
            for session in self.sessions.values():
                session.stop_requested.set()
            self.activity.close_all()
            self.recovery_activity.close_all()
            self.hotplug.close()
            self.config_watch.stop()
            await self.notifier.close()
            await asyncio.gather(*self.tasks.values(), return_exceptions=True)
            # Admitted profile switches settle (bounded by the file-lock wait).
            await asyncio.gather(*self.pin_tasks, return_exceptions=True)
            try:
                if self.emergency is not None:
                    async with self.emergency_lock:
                        await self.emergency.remove()
            except (OSError, ValueError, RuntimeError):
                logger.warning('Emergency shortcut could not be removed at shutdown', exc_info=True)
            if server:
                path.unlink(missing_ok=True)
            os.close(lock_fd)


async def request(command, *, model=None, profile=None, path=None, config_path=None, settings=None):
    reader, writer = await asyncio.open_unix_connection(str(path or socket_path()), limit=1024 * 1024)
    try:
        data = {'command': command}
        if model is not None:
            data['model'] = model
        if profile is not None:
            data['profile'] = profile
        if settings is not None:
            data['settings'] = settings
        if config_path is not None:
            data['config_path'] = str(Path(config_path).resolve())
        writer.write((json.dumps(data) + '\n').encode())
        await writer.drain()
        reply = json.loads(await asyncio.wait_for(reader.readline(), 30))
        if not reply.get('ok'):
            raise RuntimeError(reply.get('error', 'Service request failed'))
        return reply['result']
    finally:
        writer.close()
        await writer.wait_closed()
