"""Installed desktop applications, resolved by ID using the system registry."""

from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess

from .model import Action, ConfigurationError


@dataclass(frozen=True)
class DesktopApplication:
    identifier: str
    name: str
    description: str = ''


def desktop_api():
    try:
        import gi
        gi.require_version('Gio', '2.0')
        gi.require_version('GioUnix', '2.0')
        from gi.repository import Gio, GioUnix  # ty: ignore[missing-module-member]
        return Gio, GioUnix
    except (ImportError, ValueError) as error:
        raise RuntimeError('Desktop application support needs the python-gobject and glib2 packages') from error


def installed_applications():
    Gio, _ = desktop_api()
    apps = [DesktopApplication(app.get_id(), app.get_display_name(), app.get_description() or '')
            for app in Gio.AppInfo.get_all() if app.get_id() and app.should_show()]
    return sorted(apps, key=lambda app: (app.name.casefold(), app.identifier))


def desktop_application(identifier):
    # Validate IDs even for callers outside the profile importer.
    Action('launch', desktop_id=identifier)
    _, GioUnix = desktop_api()
    try:
        app = GioUnix.DesktopAppInfo.new(identifier)
    except TypeError:
        # PyGObject raises for a constructor's documented nullable return.
        app = None
    if app is None or app.get_is_hidden():
        raise ConfigurationError(f'Desktop application is no longer installed: {identifier}')
    return app


def scope_runner():
    """systemd-run when it can reach this user's service manager, otherwise None.

    `systemd-run --user` reaches the manager through its private socket. A
    session bus alone is not enough: under dbus-run-session, or any bus the
    manager is not on, every launch would fail instead of running directly.
    """
    runner = shutil.which('systemd-run')
    runtime = os.environ.get('XDG_RUNTIME_DIR')
    if runner and runtime and Path(runtime, 'systemd/private').exists():
        return runner
    return None


def launch_command(action):
    if action.kind != 'launch':
        raise ConfigurationError('Expected a program-launch action')
    if action.desktop_id:
        app = desktop_application(action.desktop_id)
        filename = app.get_filename()
        if not filename or not Path(filename).is_absolute():
            raise ConfigurationError('The installed application has no desktop file')
        # GIO owns desktop Exec expansion, D-Bus activation, terminal launching and
        # working-directory handling. We never parse an Exec line as a shell command.
        command = ('/usr/bin/gio', 'launch', filename)
    else:
        command = action.argv
    # A transient scope of its own takes the program (and, for gio, the
    # application it starts) out of the daemon's cgroup, so the unit's process
    # cleanup on stop or restart does not reach it. Without systemd-run the
    # program is spawned directly, as before.
    runner = scope_runner()
    return (runner, '--user', '--scope', '--collect', '--', *command) if runner else command


def start_detached(argv):
    """Start a launched program so that it outlives the daemon.

    A plain Popen, not asyncio's subprocess support: asyncio kills a child it
    still tracks when its event loop closes, so a clean daemon stop would end
    the program a mouse button started. The program gets its own session (no
    signals aimed at the daemon's process group reach it) and the usual 022
    umask rather than the unit's 077, which is meant for the daemon's own files.
    """
    return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True, umask=0o022)
