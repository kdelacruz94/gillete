"""The service's status document, which the editor, tray, bar and command line read."""

from dataclasses import asdict
import os
import time

from . import build_identity
from .diagnostics import transport_identity
from .model import MODELS


def service_status(daemon):
    now = time.monotonic()
    coordinator, guard, settings = daemon.coordinator, daemon.emergency, daemon.settings
    held = daemon.held_models()
    return {'running': True, 'config_path': str(daemon.store.path.resolve()),
            'build': build_identity(), 'pid': os.getpid(), 'started_at': daemon.started_at,
            'startup_pending': sorted(daemon.startup.pending),
            'focus_available': coordinator.available, 'focus_pending': coordinator.focus_pending,
            'focus': asdict(coordinator.window), 'focus_error': daemon.focus.last_error,
            'suspended': daemon.sleep.suspended, 'suspend_monitor': daemon.sleep.ready,
            'session_active': daemon.seat.active, 'session_monitor': daemon.seat.ready,
            **emergency_status(guard, coordinator),
            'configuration_error': daemon.config.error,
            'preference_warning': settings.warning,
            'inter_device_hypershift': settings.preferences.inter_device_hypershift(),
            'notifications': settings.preferences.notifications(),
            'owned_leases': sorted(str(session.lease.path) for model in daemon.supervisor.sessions
                                   if (session := daemon.supervisor.running(model)) and session.lease),
            'devices': {model: device_status(daemon, model, model in held, now) for model in MODELS}}


def emergency_status(guard, coordinator):
    """Without a loaded configuration the chord is unknown: its configured and saved entries are left out."""
    shortcut, config = guard.shortcut, coordinator.config
    status = {
        # Claimed only while the base chord is confirmed bound.
        'emergency_shortcut': (shortcut.label if shortcut is not None and shortcut.installed
                               and coordinator.emergency_ready else None),
        'emergency_error': guard.error,
        'emergency_skipped': list(shortcut.skipped) if shortcut is not None else [],
        'emergency_shortcut_restart_required': bool(shortcut is not None and config
                                                    and shortcut.label != config.emergency_shortcut)}
    if shortcut is not None:
        status['emergency_shortcut_configured'] = shortcut.label
    if config:
        status['emergency_shortcut_saved'] = config.emergency_shortcut
    return status


def device_status(daemon, model, held, now):
    supervisor, config = daemon.supervisor, daemon.coordinator.config
    session, retry = supervisor.sessions.get(model), supervisor.retries[model]
    running = supervisor.running(model)
    engine = running and running.engine
    waiting = model in supervisor.requested and session is None
    active = running is not None and running.ready
    battery = running.battery if active else None
    status = {
        'requested': model in supervisor.requested,
        'hypershift_held': held,
        'active': active,
        'profile': engine.profile.id if engine else None,
        'error': supervisor.errors.get(model, ''),
        'mode_recovery_error': supervisor.modes.error(model),
        'transport': (transport_identity(session.device) if session else None),
        'battery': battery.status(now) if battery is not None else None,
        'retry_in_ms': int(max(0, retry.at - now) * 1000) if waiting else 0,
        'retry_on_input': waiting and retry.wake_at is not None,
        'waking': session is not None and session.waking,
        'sleeping': session is not None and session.sleeping,
        'action_error': session.action_error if session else '',
        'active_macros': sum(not job.done() for job in engine.macros.jobs.values()) if engine else 0,
        'mode': None if config is None else 'pinned' if model in config.pinned else 'automatic'}
    if model == MODELS[1]:
        status['side_plate'] = session.side_plate if session else None
    if daemon.trace_controls and engine and session.input_trace is not None:
        status['input_trace'] = session.input_trace.document(engine)
    return status
