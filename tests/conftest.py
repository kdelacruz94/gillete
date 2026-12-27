"""Shared test setup.

Every test runs hermetically. HOME and the XDG directories point at a fresh
temporary directory, so no test reads or writes the real profile file, the
state journals, the picture cache or the running service's control socket.
None sees the mice plugged into this computer either: /sys looks empty.
Python subprocesses import the source tree under test.
The session bus and the compositor are out of reach, Qt draws offscreen, and
picture downloads are off: a test that still tries one fails.
"""

from copy import deepcopy
import getpass
import os
import sys
from pathlib import Path
import tempfile
from types import SimpleNamespace

import pytest

from gillete import device_images, devices, hardware
from gillete import wired_backend as backend
from gillete.lab import wired_binding_probe as probe
from gillete.lab import wired_capture as capture
from gillete import wired_routes as wired
from gillete.lab import wired_probe
from gillete.durable import read_journal
from gillete.hid import ReadOnlyHID
from gillete.wired_routes import WiredQueryHID

# Before anything imports them, or a failed assert in one says nothing about the values.
pytest.register_assert_rewrite('fake_hardware', 'gui_helpers', 'lab_helpers', 'macro_helpers', 'mouse_helpers',
                               'service_helpers', 'session_helpers')

from mouse_helpers import fake_sysfs, WiredMouse as Mouse


# Never a window on the desktop that runs the tests.
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
# Nor its looks: a theme such as qt6ct sets its own font once the event loop runs, in the middle of a test.
for _name in ('QT_QPA_PLATFORMTHEME', 'QT_STYLE_OVERRIDE', 'QT_FONT_DPI', 'QT_SCALE_FACTOR', 'QT_SCREEN_SCALE_FACTORS'):
    os.environ.pop(_name, None)

SOURCE = Path(__file__).resolve().parents[1] / 'src'

# The real session's buses, compositor and display, and the owner's own picture
# folder and layout choice.
UNSET = ('DBUS_SESSION_BUS_ADDRESS', 'HYPRLAND_INSTANCE_SIGNATURE', 'WAYLAND_DISPLAY', 'DISPLAY',
         'GILLETE_DEVICE_IMAGES', 'GILLETE_LAYOUT')


def inherited_git_variables(environ):
    """Git exports its repository to a hook: GIT_DIR, GIT_INDEX_FILE and more.

    A test that runs git with those inherited commits into the repository that
    started the suite, not into its temporary one, so no test keeps any.
    """
    return sorted(name for name in environ if name.startswith('GIT_'))


def pytest_configure(config):
    """Say it once, instead of in every test that opens a socket: its path can be 107 characters long."""
    if hasattr(config, 'workerinput'):
        return  # The run that started this one has looked.
    folder = Path(config.option.basetemp or Path(tempfile.gettempdir()) / f'pytest-of-{getpass.getuser()}/pytest-9999').absolute()
    if len(f'{folder}/popen-gw99/home9999/run/gillete/control.sock') > 107:
        raise pytest.UsageError(f'The tests need a shorter temporary folder than {folder}, for their sockets. Set TMPDIR=/tmp.')


@pytest.fixture(autouse=True)
def hermetic(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp('home')
    runtime = home / 'run'
    runtime.mkdir(mode=0o700)
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(home / '.config'))
    monkeypatch.setenv('XDG_STATE_HOME', str(home / '.local/state'))
    monkeypatch.setenv('XDG_CACHE_HOME', str(home / '.cache'))
    monkeypatch.setenv('XDG_DATA_HOME', str(home / '.local/share'))
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(runtime))
    monkeypatch.setenv('GILLETE_DOWNLOAD_IMAGES', '0')
    # Python subprocesses import the tree under test, not whatever copy an
    # editable install in the interpreter's environment points at.
    monkeypatch.setenv('PYTHONPATH', os.pathsep.join(filter(None, (str(SOURCE), os.environ.get('PYTHONPATH')))))
    for name in (*UNSET, *inherited_git_variables(os.environ)):
        monkeypatch.delenv(name, raising=False)
    # The defaults, not the function: many modules import discover by name.
    monkeypatch.setattr(devices.discover, '__defaults__', (home / 'sys', home / 'dev'))
    attempts = []

    def no_download(url, timeout=20):
        attempts.append(url)
        raise device_images.ImageError('Tests never download pictures')
    monkeypatch.setattr(device_images, 'download', no_download)
    opened = refuse_message_boxes(monkeypatch)
    yield
    release_modifiers()
    assert not attempts, f'A test tried to download {attempts}'
    assert not opened, f'A message nobody would close was opened: {opened}'
    assert not polling_panels(), 'A window still polls the service. Close it with shutdown_ui(), or it runs in later tests'
    assert not (left := editor_windows()), f'{left} still exists, so its timers run in later tests. Delete it with shiboken6.delete()'


def refuse_message_boxes(monkeypatch):
    """Fail a test that opens a message it did not expect. It would wait for a click for ever."""
    opened = []
    if widgets := sys.modules.get('PySide6.QtWidgets'):
        def refuse(_parent, title, message, *_buttons, **_options):
            opened.append(f'{title}: {message}')
            return widgets.QMessageBox.StandardButton.Cancel
        for kind in ('question', 'warning', 'information', 'critical'):
            monkeypatch.setattr(widgets.QMessageBox, kind, refuse)
    return opened


def polling_panels():
    """The service panels a test left running, stopped."""
    module, widgets = sys.modules.get('gillete.gui_service'), sys.modules.get('PySide6.QtWidgets')
    if not (module and widgets and widgets.QApplication.instance()):
        return []
    left = {panel for window in widgets.QApplication.topLevelWidgets()
            for panel in (window, *window.findChildren(module.ServicePanel))
            if isinstance(panel, module.ServicePanel) and panel.timer.isActive()}
    for panel in left:
        panel.shutdown_ui()
    return left


def editor_windows():
    """The kinds of editor window a test left behind, deleted."""
    module, widgets = sys.modules.get('gillete.gui_editor_window'), sys.modules.get('PySide6.QtWidgets')
    if not (module and widgets and widgets.QApplication.instance()):
        return []
    left = [window for window in widgets.QApplication.topLevelWidgets() if isinstance(window, module.EditorWindow)]
    import shiboken6
    for window in left:
        shiboken6.delete(window)
    return [type(window).__name__ for window in left]


def release_modifiers():
    """QTest leaves Ctrl or Shift held after a shortcut; the next test shares the application."""
    widgets, test = sys.modules.get('PySide6.QtWidgets'), sys.modules.get('PySide6.QtTest')
    if widgets and test and widgets.QApplication.instance() and widgets.QApplication.keyboardModifiers().value:
        from PySide6.QtCore import Qt
        test.QTest.keyRelease(widgets.QWidget(), Qt.Key.Key_Control)


@pytest.fixture(scope='session')
def app():
    """One QApplication for the whole run.

    It is never deleted: deleting it while another module's widgets or
    threads still use it crashes the interpreter.
    """
    from PySide6.QtWidgets import QApplication
    application = QApplication.instance() or QApplication([])
    yield application
    application.closeAllWindows()
    application.processEvents()


@pytest.fixture
def tmp_path(tmp_path_factory):
    """pytest's own, without the name of the test in it, which leaves too little room for the path of a socket."""
    return tmp_path_factory.mktemp('t')


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """No real mice, service socket, config or cache; pictures are stand-ins."""
    from gillete import gui_diagnostics, gui_hardware
    from gui_helpers import stand_in_images
    for name in ('run', 'config', 'cache'):
        (tmp_path / name).mkdir(mode=0o700)
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(tmp_path / 'run'))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    monkeypatch.setenv('GILLETE_DEVICE_IMAGES', str(stand_in_images(tmp_path / 'pictures')))
    monkeypatch.setattr(gui_diagnostics, 'discover', list)
    monkeypatch.setattr(gui_hardware, 'discover', list)
    return tmp_path


@pytest.fixture(params=['default', 'classic'])
def editor(request, app, isolated):
    """Each window on the same profiles; `actions` is what holds its profile buttons."""
    from gillete.model import Profile
    from gui_helpers import classic_window, close, config_with, everyday, open_window
    config = config_with(everyday(), Profile('work', 'Writing'))
    if request.param == 'classic':
        window, store = classic_window(isolated, config)
    else:
        window, store, _ = open_window(isolated, config)
    yield SimpleNamespace(window=window, store=store, actions=window.profile_actions, classic=request.param == 'classic')
    close(window)


# Wired-transport fixtures shared by several test modules.

@pytest.fixture
def environment(tmp_path, monkeypatch):
    sysfs, device = fake_sysfs(tmp_path)
    monkeypatch.setattr(wired_probe, 'discover', lambda *_: [device])
    mouse = Mouse()
    monkeypatch.setattr(wired, 'WiredQueryHID', lambda _: mouse)
    report_path = tmp_path / 'inspection.json'
    report = wired_probe.run(report_path, query=True, sysfs=sysfs)
    assert report['status'] == 'read-only-state-verified'
    monkeypatch.setattr(capture, 'discover', lambda: [device])
    monkeypatch.setattr(wired, 'descriptors', lambda _: deepcopy(report['descriptors']))
    directory = tmp_path / 'proposal'
    capture.prepare(report_path, directory)
    mouse.writes = []
    mouse.lose_ack = False
    def exchange(_io, command):
        if command.operation < 0x80:
            mouse.writes.append(command)
            mouse.mode = command.payload
            if mouse.lose_ack:
                mouse.lose_ack = False
                raise TimeoutError('Mode applied but reply lost')
            return command.payload
        if (command.category, command.operation) == (4, 0x85) and hasattr(mouse, 'dpi'):
            return mouse.dpi
        return Mouse._exchange(mouse, command)
    monkeypatch.setattr(ReadOnlyHID, '_exchange', exchange)
    monkeypatch.setattr(ReadOnlyHID, '__enter__', lambda io: io)
    monkeypatch.setattr(ReadOnlyHID, '__exit__', lambda *_: None)
    monkeypatch.setattr(capture, 'socket_path', lambda: tmp_path / 'absent.sock')
    return sysfs, device, mouse, report, directory


@pytest.fixture
def connected(environment, monkeypatch):
    _,device,mouse,report,directory=environment
    for entry in report['descriptors'].values(): entry['hid_driver']='hid-generic'
    monkeypatch.setattr(backend,'discover',lambda:[device])
    monkeypatch.setattr(hardware,'discover',lambda:[device])
    monkeypatch.setattr(wired,'WiredQueryHID',WiredQueryHID)
    return device,mouse,report,directory


@pytest.fixture
def experiment(connected,monkeypatch):
    device,mouse,_,directory=connected
    functions={0:bytes.fromhex('0201001e000000'),1:bytes.fromhex('0201001f000000')}
    low=ReadOnlyHID._exchange
    mouse.lose_binding_ack=False
    def exchange(io,command):
        if (command.category,command.operation)==(2,0x8C) and command.payload[1]==0x4B:
            return command.payload[:2]+b'\0'+functions[command.payload[2]]
        if (command.category,command.operation)==(2,0x0C):
            mouse.writes.append(command)
            functions[command.payload[2]]=command.payload[3:]
            if mouse.lose_binding_ack:
                mouse.lose_binding_ack=False
                raise TimeoutError('Binding applied but reply lost')
            return command.payload
        return low(io,command)
    monkeypatch.setattr(ReadOnlyHID,'_exchange',exchange)
    monkeypatch.setattr(probe,'socket_path',lambda:directory/'absent.sock')
    directory=directory.parent/'binding-proposal'
    probe.prepare(directory)
    prepared=read_journal(directory/'prepared.json')
    root=directory/'run';root.mkdir()
    io=probe.TestHID('/dev/hidraw-test',prepared,root/'binding.json')
    return device,mouse,functions,prepared,root,io
