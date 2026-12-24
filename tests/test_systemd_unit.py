"""Isolated lifecycle check for the shipped user unit.

It starts a throwaway transient unit with `systemd-run --user`, set up like
packaging/gillete.service, on a temporary HOME (the default profile path layout)
and a temporary runtime directory with a fake compositor. It never touches
gillete.service, the real profile file or a running service's socket, and no
mouse is enabled. The check covers three things:

- the daemon reports the compositor ready although HYPRLAND_INSTANCE_SIGNATURE is empty;
- a program started through the launch path survives `systemctl --user stop` of the unit;
- after kill -9 the unit is running again within RestartSec + 10 s.

Skipped unless GILLETE_SYSTEMD_TESTS=1. Run it only in a session where a
short-lived extra user unit is acceptable.
"""

import asyncio
import configparser
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
import uuid

import pytest

from gillete.control_client import request


ROOT = Path(__file__).resolve().parents[1]
# The real desktop session, read when the module is imported, before
# conftest gives each test a temporary runtime directory and no session bus:
# this test needs the user's own service manager.
SESSION = dict(os.environ)

pytestmark = pytest.mark.skipif(os.environ.get('GILLETE_SYSTEMD_TESTS') != '1',
                                reason='starts a throwaway systemd user unit; set GILLETE_SYSTEMD_TESTS=1 to run it')

# The unit's main process runs the daemon in the same event loop that first starts
# one harmless program through the launch path, as a mouse button would
# (the session's Launcher), and records each launched pid.
MAIN = '''
import asyncio, sys
from pathlib import Path
from types import SimpleNamespace
from gillete import applications
from gillete.device_session import DeviceSession
from gillete.focus import ProfileCoordinator
from gillete.model import Action
from gillete.profiles import Configuration, ProfileStore
from gillete.service import Daemon

pids = Path(sys.argv[1])
spawn = applications.start_detached
def recorded(argv):
    process = spawn(argv)
    with pids.open('a') as file:
        file.write(f'{process.pid}\\n')
    return process
applications.start_detached = recorded

async def main():
    session = DeviceSession(SimpleNamespace(product_id=0xB4), ProfileCoordinator(Configuration()), pids.parent, None)
    await session.launcher.launch(Action('launch', argv=('sleep', '300')))
    assert not session.action_error, session.action_error
    await Daemon(ProfileStore()).run()
asyncio.run(main())
'''

HYPRCTL = '''
import json, sys
with open(sys.argv[0] + '.log', 'a') as log:
    log.write(json.dumps(sys.argv[1:]) + '\\n')
if 'activewindow' in sys.argv:
    print(json.dumps({'address': '0x1', 'class': 'lifecycle-test', 'title': 'Lifecycle test', 'pid': 0}))
elif 'clients' in sys.argv:
    print('[]')
else:
    print('{}')
'''


def unit_settings():
    """The shipped unit's [Service] settings, apart from what it runs."""
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = lambda optionstr: optionstr
    parser.read(ROOT / 'packaging/gillete.service')
    return {key: value for key, value in parser['Service'].items() if key not in {'ExecStart', 'Type'}}


def systemctl(*arguments):
    return subprocess.run(['systemctl', '--user', *arguments], text=True, capture_output=True, timeout=30,
                          env=SESSION)


def unit_value(unit, name):
    return systemctl('show', '--property', name, '--value', unit).stdout.strip()


def wait_for(predicate, timeout, message):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(.2)
    raise AssertionError(message)


def alive(pid):
    try:
        return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0] != 'Z'
    except (OSError, IndexError):
        return False


def compositor_ready(control):
    try:
        return asyncio.run(request('status', path=control))['focus_available']
    except (OSError, RuntimeError, ValueError):
        return False


class FakeCompositor:
    """A Hyprland event socket that stays quiet, and a hyprctl that answers focus queries."""

    def __init__(self, runtime, tools, signature):
        directory = runtime / 'hypr' / signature
        directory.mkdir(parents=True)
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(directory / '.socket2.sock'))
        self.server.listen()
        self.clients = []
        threading.Thread(target=self.accept, daemon=True).start()
        self.hyprctl = tools / 'hyprctl'
        self.hyprctl.write_text(f'#!{sys.executable}\n{HYPRCTL}')
        self.hyprctl.chmod(0o755)

    def accept(self):
        while True:
            try:
                client, _ = self.server.accept()
            except OSError:
                return
            self.clients.append(client)

    def calls(self):
        log = Path(str(self.hyprctl) + '.log')
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def close(self):
        self.server.close()
        for client in self.clients:
            client.close()


def test_throwaway_unit_reaches_the_compositor_keeps_launched_programs_and_restarts():
    settings = unit_settings()
    restart_seconds = float(settings['RestartSec'].removesuffix('s'))
    real_runtime = SESSION.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')
    unit = f'gillete-lifecycle-test-{uuid.uuid4().hex[:12]}.service'
    launched = []
    # A short base keeps the control socket path under the Unix socket length limit.
    with TemporaryDirectory(prefix='gillete-unit-') as temporary:
        home = Path(temporary)
        runtime, tools = home / 'run', home / 'bin'
        runtime.mkdir(mode=0o700)
        tools.mkdir()
        # systemd-run reaches the real user service manager through its private
        # socket, to give each launched program its own scope.
        (runtime / 'systemd').mkdir()
        (runtime / 'systemd/private').symlink_to(Path(real_runtime) / 'systemd/private')
        compositor = FakeCompositor(runtime, tools, 'lifecycle')
        (home / 'main.py').write_text(MAIN)
        pids = home / 'launched'
        environment = {
            'HOME': str(home), 'XDG_CONFIG_HOME': str(home / '.config'), 'XDG_STATE_HOME': str(home / '.local/state'),
            'XDG_CACHE_HOME': str(home / '.cache'), 'XDG_RUNTIME_DIR': str(runtime),
            'HYPRLAND_INSTANCE_SIGNATURE': '', 'PATH': f'{tools}{os.pathsep}{os.environ["PATH"]}',
            'PYTHONPATH': str(ROOT / 'src'),
        }
        command = ['systemd-run', '--user', '--unit', unit, '--collect', '--quiet',
                   *(f'--property={key}={value}' for key, value in settings.items()),
                   *(f'--setenv={key}={value}' for key, value in environment.items()),
                   '--', sys.executable, str(home / 'main.py'), str(pids)]
        control = runtime / 'gillete/control.sock'
        try:
            subprocess.run(command, check=True, timeout=30, env=SESSION)
            wait_for(lambda: compositor_ready(control), 20, 'The daemon never reported the compositor ready')
            assert ['-i', 'lifecycle', '-j', 'activewindow'] in compositor.calls()

            first = int(unit_value(unit, 'MainPID'))
            assert first > 0
            os.kill(first, signal.SIGKILL)
            wait_for(lambda: unit_value(unit, 'ActiveState') == 'active'
                     and int(unit_value(unit, 'MainPID') or 0) not in (0, first),
                     restart_seconds + 10, 'The unit did not restart after kill -9')
            wait_for(lambda: compositor_ready(control), 20, 'The restarted daemon never reported the compositor ready')

            launched = [int(line) for line in pids.read_text().split()]
            assert len(launched) == 2  # One launch per daemon start.
            assert all(alive(pid) for pid in launched), 'A launched program died with the daemon that started it'
            for pid in launched:
                assert unit not in Path(f'/proc/{pid}/cgroup').read_text()
            stopped = systemctl('stop', unit)
            assert stopped.returncode == 0, stopped.stderr
            wait_for(lambda: unit_value(unit, 'ActiveState') in ('inactive', 'failed', ''), 30, 'The unit did not stop')
            assert all(alive(pid) for pid in launched), 'Stopping the unit killed a launched program'
        finally:
            systemctl('stop', unit)
            systemctl('reset-failed', unit)
            if pids.exists():
                launched = [int(line) for line in pids.read_text().split()]
            for pid in launched:
                if alive(pid):
                    os.kill(pid, signal.SIGTERM)
            compositor.close()
