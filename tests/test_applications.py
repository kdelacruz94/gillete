import asyncio
import gc
import json
import os
import subprocess
import sys
import threading
from types import SimpleNamespace

from typing import Any

import pytest

from gillete import applications
from gillete.applications import launch_command
from gillete.compile_onboard import SoftwareOnly, encode_action
from gillete.device_session import DeviceSession
from gillete.engine import Engine
from gillete.focus import ProfileCoordinator
from gillete.macros import KeyLedger, RecordingOutput
from gillete.model import Action, ConfigurationError, Layers, MODELS, Profile
from gillete.profiles import Configuration
from gillete.startup import desktop_argument
from session_helpers import idle_mouse


def test_desktop_action_roundtrip_and_software_only_status():
    action = Action('launch', desktop_id='org.example.Editor.desktop')
    assert Action.parse(action.json()) == action
    with pytest.raises(SoftwareOnly, match='service'):
        encode_action(action, MODELS[0])
    bad_ids: tuple[Any, ...] = ('/tmp/app.desktop', '../app.desktop', 'missing-suffix', 'bad\0.desktop', 123)
    for identifier in bad_ids:
        with pytest.raises(ConfigurationError):
            Action('launch', desktop_id=identifier)
    with pytest.raises(ConfigurationError):
        Action('launch', desktop_id='app.desktop', argv=('/usr/bin/true',))
    disabled_ids: tuple[Any, ...] = ('app.desktop', 123)
    for identifier in disabled_ids:
        with pytest.raises(ConfigurationError):
            Action('disabled', desktop_id=identifier)


def test_command_launch_from_both_layers_delivers_literal_argv_and_reports_failure(tmp_path, monkeypatch):
    # Today's direct spawn; the scoped launch is covered below with a fake systemd-run.
    monkeypatch.setattr(applications, 'scope_runner', lambda: None)
    async def check():
        script = tmp_path / 'record.py'
        script.write_text('import json,sys\nfrom pathlib import Path\nPath(sys.argv[1]).write_text(json.dumps(sys.argv[2:]))\n')
        output = tmp_path / 'argv.json'
        args = ('$(touch ignored)', 'one;two', 'space name', '`id`', '%f')
        action = Action('launch', argv=(sys.executable, str(script), str(output), *args))
        assert launch_command(action) == action.argv
        session = DeviceSession(idle_mouse(), ProfileCoordinator(Configuration()), tmp_path, None)
        profile = Profile('launch', 'Launch', Layers({'side_1': action, 'dpi_up': Action('hypershift', playback='held')},
                                                   {'side_1': action}))
        engine = Engine(MODELS[0], profile, KeyLedger(RecordingOutput()), launch=session.launcher.launch)
        for shifted in (False, True):
            if shifted:
                await engine.press('dpi_up')
            await engine.press('side_1')
            await engine.press('side_1')  # A held report never launches twice.
            assert len(session.launcher.running) == 1
            await engine.release('side_1')
            await asyncio.gather(*session.launcher.running)
            assert json.loads(output.read_text()) == list(args) and not session.action_error
            output.unlink()
        await engine.release('dpi_up')
        await session.launcher.launch(Action('launch', argv=(str(tmp_path / 'missing-program'),)))
        assert 'Cannot launch' in session.action_error and not session.error
        await session.launcher.launch(Action('launch', argv=(sys.executable, '-c', 'raise SystemExit(7)')))
        await asyncio.gather(*session.launcher.running)
        assert 'status 7' in session.action_error and not session.error
        starts = Action('launch', argv=(sys.executable, '-c', ''))
        await session.launcher.launch(starts)
        assert session.action_error == ''
        # What another button reported is not this one's to clear.
        session.action_error = 'Could not switch profile: the file is locked'
        await session.launcher.launch(starts)
        await asyncio.gather(*session.launcher.running)
        assert session.action_error == 'Could not switch profile: the file is locked'
    asyncio.run(check())


def test_a_launched_program_outlives_the_daemon_loop_in_its_own_session_with_umask_022(tmp_path, monkeypatch):
    # asyncio kills a child it still tracks when its loop closes, so a clean
    # daemon stop would end the program; the unit's UMask=0077 must not leak.
    monkeypatch.setattr(applications, 'scope_runner', lambda: None)
    started = []
    start_detached = applications.start_detached
    def recorded(argv):
        process = start_detached(argv)
        started.append(process)
        return process
    monkeypatch.setattr(applications, 'start_detached', recorded)
    script = tmp_path / 'linger.py'
    script.write_text('import os, sys, time\nfrom pathlib import Path\n'
                      'mask = os.umask(0)\nPath(sys.argv[1]).write_text(oct(mask))\ntime.sleep(60)\n')
    report = tmp_path / 'umask'

    async def launch():
        session = DeviceSession(idle_mouse(), ProfileCoordinator(Configuration()), tmp_path, None)
        await session.launcher.launch(Action('launch', argv=(sys.executable, str(script), str(report))))
        assert not session.action_error
        deadline = asyncio.get_running_loop().time() + 10
        while not report.exists() or not report.read_text():
            assert asyncio.get_running_loop().time() < deadline
            await asyncio.sleep(.02)

    previous = os.umask(0o077)
    try:
        asyncio.run(launch())
    finally:
        os.umask(previous)
    gc.collect()  # An asyncio subprocess transport kills its child when collected.
    (process,) = started
    try:
        assert process.poll() is None, 'The program ended with the loop that launched it'
        assert os.getsid(process.pid) == process.pid != os.getsid(0)
        assert report.read_text() == '0o22'
    finally:
        process.kill()
        process.wait()


def fake_systemd_run(tmp_path):
    """A systemd-run that records its arguments, then runs the command after --."""
    tools = tmp_path / 'bin'
    tools.mkdir()
    runner = tools / 'systemd-run'
    runner.write_text(f'#!{sys.executable}\n'
                      'import json, os, sys\nfrom pathlib import Path\n'
                      f'Path({str(tmp_path / "systemd-run.json")!r}).write_text(json.dumps(sys.argv[1:]))\n'
                      'command = sys.argv[sys.argv.index("--") + 1:]\nos.execvp(command[0], command)\n')
    runner.chmod(0o755)
    return runner


def reachable_manager(tmp_path, monkeypatch):
    """A runtime directory holding the user service manager's private socket path."""
    runtime = tmp_path / 'runtime'
    (runtime / 'systemd').mkdir(parents=True)
    (runtime / 'systemd/private').touch()
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(runtime))
    return runtime


def test_argv_launch_runs_in_its_own_transient_scope_with_the_argv_unchanged(tmp_path, monkeypatch):
    runner = fake_systemd_run(tmp_path)
    monkeypatch.setenv('PATH', f'{runner.parent}{os.pathsep}{os.environ["PATH"]}')
    reachable_manager(tmp_path, monkeypatch)
    script = tmp_path / 'record.py'
    script.write_text('import json,sys\nfrom pathlib import Path\nPath(sys.argv[1]).write_text(json.dumps(sys.argv[2:]))\n')
    output = tmp_path / 'argv.json'
    action = Action('launch', argv=(sys.executable, str(script), str(output), 'space name', '$(touch ignored)', '--'))
    assert launch_command(action) == (str(runner), '--user', '--scope', '--collect', '--', *action.argv)
    async def check():
        session = DeviceSession(idle_mouse(), ProfileCoordinator(Configuration()), tmp_path, None)
        await session.launcher.launch(action)
        await asyncio.gather(*session.launcher.running)
        assert not session.action_error
    asyncio.run(check())
    assert json.loads((tmp_path / 'systemd-run.json').read_text()) == ['--user', '--scope', '--collect', '--', *action.argv]
    assert json.loads(output.read_text()) == ['space name', '$(touch ignored)', '--']


def test_desktop_launch_runs_gio_in_its_own_transient_scope(tmp_path, monkeypatch):
    runner = fake_systemd_run(tmp_path)
    monkeypatch.setenv('PATH', f'{runner.parent}{os.pathsep}{os.environ["PATH"]}')
    reachable_manager(tmp_path, monkeypatch)
    desktop = tmp_path / 'example.desktop'
    monkeypatch.setattr(applications, 'desktop_application',
                        lambda identifier: SimpleNamespace(get_filename=lambda: str(desktop), get_boolean=lambda _key: False))
    action = Action('launch', desktop_id='example.desktop')
    assert launch_command(action) == (str(runner), '--user', '--scope', '--collect', '--',
                                      '/usr/bin/gio', 'launch', str(desktop))
    monkeypatch.setattr(applications.shutil, 'which', lambda name: None)
    assert launch_command(action) == ('/usr/bin/gio', 'launch', str(desktop))


def test_argv_launch_spawns_directly_without_a_reachable_systemd_run(tmp_path, monkeypatch):
    action = Action('launch', argv=('/usr/bin/true', 'one'))
    runner = fake_systemd_run(tmp_path)
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(tmp_path / 'runtime'))
    monkeypatch.setenv('PATH', f'{runner.parent}{os.pathsep}{os.environ["PATH"]}')
    assert launch_command(action) == action.argv  # No service manager for this runtime directory.
    # A session bus the manager is not on (dbus-run-session) does not reach it either.
    (tmp_path / 'runtime').mkdir()
    (tmp_path / 'runtime/bus').touch()
    monkeypatch.setenv('DBUS_SESSION_BUS_ADDRESS', f'unix:path={tmp_path / "runtime/bus"}')
    assert launch_command(action) == action.argv
    reachable_manager(tmp_path, monkeypatch)
    assert launch_command(action)[:5] == (str(runner), '--user', '--scope', '--collect', '--')
    monkeypatch.setattr(applications.shutil, 'which', lambda name: None)
    assert launch_command(action) == action.argv


def test_system_desktop_registry_precedence_and_real_launch(tmp_path):
    user, system = tmp_path / 'user', tmp_path / 'system'
    for root in (user, system):
        (root / 'applications').mkdir(parents=True)
    output = tmp_path / 'result.json'
    script = tmp_path / 'record arguments.py'
    script.write_text(
        'import json,os,sys\nfrom pathlib import Path\nPath(sys.argv[1]).write_text(json.dumps({"args":sys.argv[2:],"cwd":os.getcwd()}))\n'
    )
    workdir = tmp_path / 'working'
    workdir.mkdir()
    args = ['space argument', '$(id)', 'semi;colon', '%f']
    desktop = ('[Desktop Entry]\nType=Application\nName=Example editor\nName[fr]=Éditeur\n'
               'Comment=Edit files\nPath=' + str(workdir) + '\nExec=' +
               ' '.join(desktop_argument(v) for v in [sys.executable, str(script), str(output), *args]) + ' %U\n')
    (system / 'applications/example.desktop').write_text(desktop.replace('Example editor', 'System version'))
    (user / 'applications/example.desktop').write_text(desktop)
    (system / 'applications/hidden.desktop').write_text(desktop)
    (user / 'applications/hidden.desktop').write_text('[Desktop Entry]\nHidden=true\n')
    (user / 'applications/nomenu.desktop').write_text(desktop + 'NoDisplay=true\n')
    (user / 'applications/other-desktop.desktop').write_text(desktop + 'OnlyShowIn=KDE;\n')
    (user / 'applications/uninstalled.desktop').write_text(desktop + 'TryExec=/no/such/program\n')
    program = '''
import asyncio,json,sys,time
from pathlib import Path
from types import SimpleNamespace
from gillete.applications import installed_applications, launch_command
from gillete.device_session import DeviceSession
from gillete.focus import ProfileCoordinator
from gillete.model import Action
from gillete.profiles import Configuration
async def main():
    root=Path(sys.argv[1])
    apps=installed_applications()
    assert [(a.identifier,a.name) for a in apps] == [('example.desktop','Example editor')], apps
    action=Action('launch', desktop_id='example.desktop')
    assert launch_command(action)[2] == str(root/'user/applications/example.desktop')
    session=DeviceSession(SimpleNamespace(product_id=0xB4),ProfileCoordinator(Configuration()),root,None)
    await session.launcher.launch(action)
    await asyncio.gather(*session.launcher.running)
    assert not session.action_error, session.action_error
    for _ in range(100):
        if (root/'result.json').exists():
            break
        await asyncio.sleep(.01)
    assert (root/'result.json').exists()
    await session.launcher.launch(Action('launch',desktop_id='missing.desktop'))
    assert 'no longer installed' in session.action_error and not session.error
asyncio.run(main())
'''
    env = {**os.environ, 'XDG_DATA_HOME': str(user), 'XDG_DATA_DIRS': str(system),
           'XDG_CURRENT_DESKTOP': 'Hyprland', 'LC_ALL': 'C', 'LANGUAGE': 'C',
           # No reachable user bus, so the launch never creates a scope on the real service manager.
           'XDG_RUNTIME_DIR': str(tmp_path / 'no-runtime')}
    env.pop('DBUS_SESSION_BUS_ADDRESS', None)
    result = subprocess.run([sys.executable, '-c', program, str(tmp_path)], env=env, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stderr.decode()
    assert json.loads(output.read_text()) == {'args': args, 'cwd': str(workdir)}


def test_desktop_launch_uses_dbus_activation_in_a_private_session_bus(tmp_path):
    data = tmp_path / 'data'
    (data / 'applications').mkdir(parents=True)
    (data / 'applications/org.gillete.LaunchTest.desktop').write_text(
        '[Desktop Entry]\nType=Application\nName=Activation test\nDBusActivatable=true\nExec=/usr/bin/false\n')
    helper = tmp_path / 'application.py'
    helper.write_text('''
import sys
from pathlib import Path
import gi
gi.require_version('Gio','2.0')
from gi.repository import Gio, GLib
root = Path(sys.argv[1])
loop = GLib.MainLoop()
info = Gio.DBusNodeInfo.new_for_xml(
    '<node><interface name="org.freedesktop.Application">'
    '<method name="Activate"><arg type="a{sv}" direction="in"/></method></interface></node>')
def method(connection, sender, path, interface, name, parameters, invocation):
    assert name == 'Activate'
    (root/'activated').touch()
    invocation.return_value(None)
    GLib.timeout_add(100, loop.quit)
def bus_acquired(connection, name):
    connection.register_object('/org/gillete/LaunchTest', info.interfaces[0], method, None, None)
def name_acquired(connection, name):
    (root/'ready').touch()
owner = Gio.bus_own_name(Gio.BusType.SESSION, 'org.gillete.LaunchTest', Gio.BusNameOwnerFlags.NONE,
                        bus_acquired, name_acquired, None)
GLib.timeout_add(30000, loop.quit)
loop.run()
Gio.bus_unown_name(owner)
''')
    program = '''
import asyncio,subprocess,sys
from pathlib import Path
from types import SimpleNamespace
from gillete.device_session import DeviceSession
from gillete.focus import ProfileCoordinator
from gillete.model import Action
from gillete.profiles import Configuration
async def main():
    root=Path(sys.argv[1])
    app=subprocess.Popen([sys.executable,str(root/'application.py'),str(root)])
    try:
        for _ in range(1500):
            if (root/'ready').exists(): break
            await asyncio.sleep(.01)
        assert (root/'ready').exists()
        session=DeviceSession(SimpleNamespace(product_id=0xB4),ProfileCoordinator(Configuration()),root,None)
        await session.launcher.launch(Action('launch',desktop_id='org.gillete.LaunchTest.desktop'))
        await asyncio.gather(*session.launcher.running)
        assert not session.action_error, session.action_error
        for _ in range(1500):
            if (root/'activated').exists(): break
            await asyncio.sleep(.01)
        assert (root/'activated').exists()
        assert app.wait(timeout=15) == 0
    finally:
        if app.poll() is None:
            app.terminate()
        app.wait(timeout=15)
asyncio.run(main())
'''
    env = {**os.environ, 'XDG_DATA_HOME': str(data), 'XDG_DATA_DIRS': str(tmp_path / 'empty')}
    result = subprocess.run(['dbus-run-session', '--', sys.executable, '-c', program, str(tmp_path)],
                            env=env, capture_output=True, timeout=45)
    assert result.returncode == 0, result.stderr.decode()
    assert (tmp_path / 'activated').exists()
    # Without the application on the bus the button reports it, where it used to do nothing.
    silent = program.replace("app=subprocess.Popen([sys.executable,str(root/'application.py'),str(root)])",
                             "app=subprocess.Popen(['true'])").split("        assert not session.action_error")[0] + (
        "        assert 'exited with status' in session.action_error, session.action_error\n"
        "    finally:\n        app.wait(timeout=15)\nasyncio.run(main())\n")
    result = subprocess.run(['dbus-run-session', '--', sys.executable, '-c', silent, str(tmp_path)],
                            env=env, capture_output=True, timeout=45)
    assert result.returncode == 0, result.stderr.decode()


@pytest.mark.parametrize('identifier, entry, activated', [
    ('org.example.App-Name', 'DBusActivatable=true', True), ('org.example.Plain', '', False),
    ('plain-name', 'DBusActivatable=true', False)])  # Not a bus name, so it can only be started from its Exec line.
def test_only_bus_activatable_applications_are_activated_over_the_bus(tmp_path, monkeypatch, identifier, entry, activated):
    monkeypatch.setattr(applications, 'scope_runner', lambda: None)
    path = tmp_path / f'{identifier}.desktop'
    path.write_text(f'[Desktop Entry]\nType=Application\nName=Test\nExec=/usr/bin/true\n{entry}\n')
    _, GioUnix = applications.desktop_api()
    monkeypatch.setattr(applications, 'desktop_application',
                        lambda _identifier: GioUnix.DesktopAppInfo.new_from_filename(str(path)))
    command = launch_command(Action('launch', desktop_id=path.name))
    if activated:
        assert command == ('/usr/bin/gdbus', 'call', '--session', '--dest', 'org.example.App-Name', '--object-path',
                           '/org/example/App_Name', '--method', 'org.freedesktop.Application.Activate', '@a{sv} {}')
    else:
        assert command == ('/usr/bin/gio', 'launch', str(path))


def test_a_press_never_waits_for_the_program_it_starts(tmp_path, monkeypatch):
    async def check():
        opened, asked = threading.Event(), []

        def stalled(argv):
            asked.append(argv)
            assert opened.wait(15)
            raise OSError('Disk unavailable')
        monkeypatch.setattr(applications, 'start_detached', stalled)
        session = DeviceSession(idle_mouse(), ProfileCoordinator(Configuration()), tmp_path, None)
        action = Action('launch', argv=('/usr/bin/true',))
        for _ in range(applications.STARTING_LIMIT):
            await asyncio.wait_for(session.launcher.request(action), 1)
        assert not session.action_error
        await session.launcher.request(action)
        assert 'some were skipped' in session.action_error
        starting = set(session.launcher.starting)
        assert len(starting) == applications.STARTING_LIMIT
        opened.set()
        await asyncio.wait_for(asyncio.gather(*starting), 15)
        assert session.action_error == 'Cannot launch /usr/bin/true: Disk unavailable'
        assert not session.launcher.starting and len(asked) == applications.STARTING_LIMIT
    asyncio.run(check())
