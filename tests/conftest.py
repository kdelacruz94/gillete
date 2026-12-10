"""Shared test setup.

Every test runs hermetically. HOME and the XDG directories point at a fresh
temporary directory, so no test reads or writes the real profile file, the
state journals, the picture cache or the running service's control socket.
Python subprocesses import the source tree under test.
The session bus and the compositor are out of reach, Qt draws offscreen, and
picture downloads are off: a test that still tries one fails.
"""

from copy import deepcopy
import os
from pathlib import Path

import pytest

from gillete import device_images, hardware
from gillete import wired_backend as backend
from gillete import wired_binding_probe as probe
from gillete import wired_capture as capture
from gillete import wired_probe as wired
from gillete.hardware import read_journal
from gillete.hid import ReadOnlyHID
from gillete.wired_probe import WiredQueryHID
from test_wired_probe import Mouse, fake_sysfs


# Never a window on the desktop that runs the tests.
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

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
    attempts = []

    def no_download(url, timeout=20):
        attempts.append(url)
        raise device_images.ImageError('Tests never download pictures')
    monkeypatch.setattr(device_images, 'download', no_download)
    yield
    assert not attempts, f'A test tried to download {attempts}'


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


# Wired-transport fixtures shared by several test modules.

@pytest.fixture
def environment(tmp_path, monkeypatch):
    sysfs, device = fake_sysfs(tmp_path)
    monkeypatch.setattr(wired, 'discover', lambda *_: [device])
    mouse = Mouse()
    monkeypatch.setattr(wired, 'WiredQueryHID', lambda _: mouse)
    report_path = tmp_path / 'inspection.json'
    report = wired.run(report_path, query=True, sysfs=sysfs)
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
