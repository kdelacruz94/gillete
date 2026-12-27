"""Installed desktop applications, resolved by ID using the system registry."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess
import threading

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


def activation_command(app):
    """Activate a DBusActivatable application, or None for any other.

    `gio launch` would do the same, but it can exit before its message has left
    the process, and then nothing opens. This call waits for the application's
    answer, so a failure is also seen and reported.
    """
    Gio, _ = desktop_api()
    name = Path(app.get_filename()).name.removesuffix('.desktop')
    if not app.get_boolean('DBusActivatable') or not Gio.dbus_is_name(name) or name.startswith(':'):
        return None
    path = '/' + name.replace('.', '/').replace('-', '_')
    return ('/usr/bin/gdbus', 'call', '--session', '--dest', name, '--object-path', path,
            '--method', 'org.freedesktop.Application.Activate', '@a{sv} {}')


def launch_command(action):
    if action.kind != 'launch':
        raise ConfigurationError('Expected a program-launch action')
    if action.desktop_id:
        app = desktop_application(action.desktop_id)
        filename = app.get_filename()
        if not filename or not Path(filename).is_absolute():
            raise ConfigurationError('The installed application has no desktop file')
        # GIO owns desktop Exec expansion, terminal launching and working-directory
        # handling. We never parse an Exec line as a shell command.
        command = activation_command(app) or ('/usr/bin/gio', 'launch', filename)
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


STARTING_LIMIT = 8


class Launcher:
    """Starts the programs one mouse's buttons are mapped to, and reports the ones that fail."""

    def __init__(self, report: Callable[[str], None]):
        # Called with a problem, or with '' once a program started. Programs
        # can outlive the session, so pass something that does not keep it alive.
        self.report = report
        self.running: set[asyncio.Future] = set()
        self.starting: set[asyncio.Task] = set()

    async def request(self, action):
        """A button press: start the program without making any input wait for it.

        Both mice share the lock a press is handled under, and finding and
        starting a program can take as long as a stalled disk does.
        """
        if len(self.starting) >= STARTING_LIMIT:
            self.report('Too many programs are being started at once; some were skipped')
            return
        task = asyncio.create_task(self.launch(action))
        self.starting.add(task)
        task.add_done_callback(self.starting.discard)

    async def launch(self, action):
        label = action.desktop_id or action.argv[0]
        try:
            process = await asyncio.to_thread(lambda: start_detached(launch_command(action)))
        except Exception as error:  # Whatever went wrong, only this launch failed.
            self.report(f'Cannot launch {label}: {error}')
            return
        self.report('')
        loop = asyncio.get_running_loop()
        exited = loop.create_future()
        report = self.report

        def finished(status):
            exited.set_result(status)
            if status:
                report(f'{label} exited with status {status}')

        def reap():
            status = process.wait()
            try:
                loop.call_soon_threadsafe(finished, status)
            except RuntimeError:
                pass  # The daemon's loop closed first; the program outlived it.

        # Reaped off the event loop: the program may run for as long as the
        # desktop session does, and the daemon never waits for it to end.
        threading.Thread(target=reap, name='launch reaper', daemon=True).start()
        self.running.add(exited)
        exited.add_done_callback(self.running.discard)
