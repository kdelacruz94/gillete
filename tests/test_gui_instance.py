import os
from pathlib import Path
import subprocess
import sys
import time
from tempfile import TemporaryDirectory

import pytest


@pytest.fixture
def env(tmp_path):
    # os.environ already carries conftest's hermetic settings (temporary HOME and
    # cache, no session bus or compositor, GILLETE_DOWNLOAD_IMAGES=0), so the
    # editor started below downloads nothing.
    # Unix socket paths have a 108-byte limit, independent of config path length.
    with TemporaryDirectory(prefix='gillete-test-runtime-') as runtime:
        yield {**os.environ, 'QT_QPA_PLATFORM': 'offscreen', 'XDG_RUNTIME_DIR': runtime,
               'XDG_CONFIG_HOME': str(tmp_path / 'config'), 'XDG_STATE_HOME': str(tmp_path / 'state'),
               'PYTHONPATH': str(Path(__file__).resolve().parents[1] / 'src')}


def test_second_real_editor_launch_reopens_hidden_window_and_exits(tmp_path, env):
    primary = '''
import sys
from pathlib import Path
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
from gillete.gui import start, window_class
from gillete.profiles import ProfileStore
root = Path(sys.argv[1])
app = QApplication([])
timer = QTimer()
def check():
    window = next((w for w in app.topLevelWidgets() if isinstance(w, window_class())), None)
    if window is None:
        return
    window.service.timer.stop()
    if not (root / 'ready').exists():
        window.hide()
        (root / 'ready').touch()
    elif window.isVisible():
        (root / 'shown').touch()
        app.quit()
timer.timeout.connect(check)
timer.start(25)
QTimer.singleShot(8000, lambda: app.exit(2))
raise SystemExit(start(ProfileStore(root / 'profiles.json')))
'''
    process = subprocess.Popen([sys.executable, '-c', primary, str(tmp_path)], env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 5
        while not (tmp_path / 'ready').exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(.01)
        assert (tmp_path / 'ready').exists()
        second = subprocess.run([sys.executable, '-m', 'gillete.cli', '--config', str(tmp_path / 'profiles.json'), 'gui'],
                                env=env, capture_output=True, timeout=8)
        assert second.returncode == 0, second.stderr.decode()
        out, error = process.communicate(timeout=5)
        assert process.returncode == 0, error.decode()
        assert (tmp_path / 'shown').exists()
        assert not list((Path(env['XDG_RUNTIME_DIR']) / 'gillete').glob('*.sock'))
    finally:
        if process.poll() is None:
            process.kill()
        process.communicate()


def test_quit_joins_in_flight_dpi_jobs_on_both_mouse_pages(tmp_path, env):
    # A running QThread destroyed with its card aborts the process. Exercise
    # the production event loop and teardown in a disposable child.
    script = '''
import asyncio, resource
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from gillete import gui, gui_a_dpi, gui_diagnostics, gui_hardware
from gillete.model import MODELS
gui_diagnostics.discover = gui_hardware.discover = lambda: []
finished = set()
async def slow(command, model, **kwargs):
    await asyncio.sleep(.25)
    finished.add(model)
    return {}
gui_a_dpi.request = slow
app = QApplication([])
def check():
    window = next(w for w in app.topLevelWidgets() if isinstance(w, gui.window_class()))
    for tab in window.mice.values():
        tab.dpi_card.send('settings-read')
    QTimer.singleShot(10, window.request_quit)
QTimer.singleShot(0, check)
QTimer.singleShot(4000, lambda: app.exit(2))
result = gui.start()
assert finished == set(MODELS)
raise SystemExit(result)
'''
    result = subprocess.run([sys.executable, '-c', script], env=env, cwd=tmp_path, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr.decode()


def test_classic_layout_opens_when_no_editor_is_running(tmp_path, env):
    # The documented way to reach classic-only features: quit the editor from the
    # tray, then run `gillete gui --layout classic`.
    script = '''
import sys
from pathlib import Path
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from gillete.cli import main
from gillete.gui import MainWindow
root = Path(sys.argv[1])
app = QApplication([])
def check():
    windows = [w for w in app.topLevelWidgets() if isinstance(w, MainWindow) and w.isVisible()]
    if windows:
        windows[0].service.timer.stop()
        (root / 'opened').write_text(type(windows[0]).__name__)
        app.quit()
timer = QTimer()
timer.timeout.connect(check)
timer.start(25)
QTimer.singleShot(8000, lambda: app.exit(2))
raise SystemExit(main(['--config', str(root / 'profiles.json'), 'gui', '--layout', 'classic']))
'''
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path)], env=env, capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr.decode()
    assert (tmp_path / 'opened').read_text() == 'MainWindow'
    assert not list((Path(env['XDG_RUNTIME_DIR']) / 'gillete').glob('*.sock'))


def test_editor_reclaims_stale_socket_after_process_crash(tmp_path, env):
    script = '''
import os,sys
from pathlib import Path
from PySide6.QtCore import QCoreApplication
from gillete.gui_instance import EditorInstance
app = QCoreApplication([])
instance = EditorInstance(Path(sys.argv[1]))
assert instance.claim(show=True, start_service=False)
if sys.argv[2] == 'crash':
    os._exit(0)
instance.close()
'''
    for mode in ('crash', 'clean'):
        result = subprocess.run([sys.executable, '-c', script, str(tmp_path / 'profiles.json'), mode],
                                env=env, capture_output=True, timeout=5)
        assert result.returncode == 0, result.stderr.decode()
    assert not list((Path(env['XDG_RUNTIME_DIR']) / 'gillete').glob('*.sock'))
