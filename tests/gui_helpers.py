"""Editor windows for tests: opening one on a profile file, answering what it asks, and clearing up."""

from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMenu, QMessageBox
import shiboken6

from gillete import profile_transfer as transfer
from gillete.device_images import FILES, MARKER, SOURCES
from gillete.gui import MainWindow
from gillete.gui_action_dialog import ActionDialog
from gillete.gui_applications import ApplicationPicker
from gillete.gui_jobs import HardwareJob
from gillete.gui_profile_transfer import ImportPreview
from gillete.gui_rule_preview import RulePreviewDialog
from gillete.gui_standalone import StandaloneDialog
from gillete.model import Action, Layers, MODELS, Profile, sequence
from gillete.profile_transfer import plan_import
from gillete.profiles import Configuration, ProfileStore, Rule, Window

V2, V3 = MODELS
KEY = lambda *keys: Action('keys', keys=tuple('KEY_' + k for k in keys))
RULES = [Rule('default', app_class='firefox'), Rule('default', app_class='kitty')]


def stand_in_images(directory, marked=False):
    """Plain pictures with the processed sizes; no Razer photos in tests.

    marked adds the markers of crops this app made from the recorded downloads.
    """
    directory.mkdir(parents=True, exist_ok=True)
    for key, name in FILES.items():
        width, height = SOURCES[key].result
        image = QImage(width, height, QImage.Format.Format_ARGB32)
        image.fill(QColor('#444444'))
        image.save(str(directory / name))
        if marked:
            (directory / (name + MARKER)).write_text(SOURCES[key].sha256 + '\n')
    return directory


def running_job() -> Any:
    """Stands for a request that is still under way. Nobody looks inside it."""
    return object()


def submenu(menu, title) -> QMenu:
    """The submenu whose title begins with this."""
    found = next(action.menu() for action in menu.actions() if action.menu() and action.text().startswith(title))
    assert isinstance(found, QMenu)
    return found


def classic_window(path, config):
    store = ProfileStore(path / 'classic.json')
    store.save(config, expected_revision=0)
    window = MainWindow(store)
    window.service.timer.stop()
    return window, store


def edit_elsewhere(store, change):
    config = store.read()
    change(config)
    store.save(config, expected_revision=config.revision)


def lock_out(store, monkeypatch):
    """Refuse saves as while another program holds the file. Returns what lets them through again."""
    real = store.save

    def busy(*_args, **_options):
        raise TimeoutError('Profiles are being saved by another program; try again')
    monkeypatch.setattr(store, 'save', busy)
    return lambda: monkeypatch.setattr(store, 'save', real)


def settings_snapshot():
    return SimpleNamespace(product=0xB4, settings={
        'dpi': '01070807080000', 'polling': '01',
        'stages': '0101050104b004b000000203e803e800000304b004b000000406400640000005070807080000'})


def everyday():
    return Profile('default', 'Everyday', overrides={
        V2: Layers(normal={'side_1': KEY('LEFTCTRL', 'W'), 'side_2': KEY('F9')},
                   shifted={'wheel_tilt_left': KEY('HOME')}),
        V3: Layers(normal={'dpi_up': Action('disabled')})})


def config_with(*profiles, rules=()):
    return Configuration(profiles={p.id: p for p in profiles}, rules=list(rules))


def open_window(path, config, images=None):
    from gillete.gui_a import LayoutAWindow
    store = ProfileStore(path / 'profiles.json')
    store.save(config, expected_revision=0)
    window = LayoutAWindow(store, images=images, download=False)
    window.service.timer.stop()
    sent = []
    window.service.send = lambda *args, **kwargs: sent.append((args, kwargs))
    window.service.stop_actions = lambda: sent.append((('stop-actions',), {'own_request': True}))
    return window, store, sent


def close(window):
    window.service.shutdown_ui()
    window.close()
    for job in window.findChildren(HardwareJob):
        job.wait()  # As gui_app does: Qt ends the process when it deletes a thread that still runs.
    shiboken6.delete(window)


def status(profile='default', mode='automatic', focus=None):
    device = {'requested': True, 'active': True, 'profile': profile, 'error': '', 'mode': mode,
              'retry_in_ms': 0, 'action_error': ''}
    return {'running': True, 'focus_available': True, 'focus_pending': False, 'focus_error': '',
            'suspend_monitor': True, 'configuration_error': '', 'startup_pending': [],
            'focus': focus or {'address': '0x1', 'app_class': 'firefox', 'title': 'Mozilla Firefox', 'executable': ''},
            'devices': {V2: dict(device), V3: dict(device)}}


def wait_for(predicate):
    import time
    deadline = time.monotonic() + 15
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(5)
    return predicate()


def answer_rules_question(monkeypatch, button):
    asked = []

    def answer(box):
        asked.append(box.text())
        next(b for b in box.buttons() if b.text() == button).click()
        return 0
    monkeypatch.setattr(QMessageBox, 'exec', answer)
    return asked


def dialogs():
    profile = everyday()
    config = config_with(profile, Profile('work', 'Writing'), rules=RULES)
    bundle = SimpleNamespace(profiles={'default': profile}, root='default', rules=tuple(RULES))
    return {'standalone': lambda: StandaloneDialog(profile, V2),
            'macro steps': lambda: ActionDialog(sequence(('KEY_A',), ('KEY_B',)), config.profiles, model=V2, control='side_1'),
            'rule preview': lambda: RulePreviewDialog(config),
            'applications': lambda: ApplicationPicker([Window('0x1', 'firefox', 'Mozilla', '/usr/bin/firefox'),
                                                       Window('0x2', 'kitty', 'Terminal', '/usr/bin/kitty')]),
            'import': lambda: ImportPreview(plan_import(config, bundle))}


# The controls of risky_document whose actions an import lists, and turns off unless they are allowed.
NINE = ['left_click', 'side_1', 'side_2', 'side_3', 'side_4', 'side_5', 'side_6', 'side_7', 'side_8']


def risky_document():
    """An exported profile whose buttons type keys, run things or change mouse settings."""
    source = Configuration()
    source.profiles['risky'] = Profile('risky', 'Risky', Layers(normal={
        'left_click': Action('launch', argv=('sh', '-c', 'touch /tmp/x')),
        'side_1': sequence(('KEY_A',)),
        'side_2': Action('keys', keys=('KEY_POWER',)),
        'side_3': Action('keys', keys=('KEY_LEFTMETA', 'KEY_ENTER')),
        'side_4': Action('keys', keys=('KEY_A',)),
        'side_5': Action('turbo', keys=('BTN_LEFT',), playback='held'),
        'side_6': Action('scroll', axis='REL_WHEEL', value=1),
        'side_7': Action('dpi', target='up'),
        'side_9': Action('profile', target='risky'),
        'side_10': Action('disabled'),
    }), overrides={MODELS[1]: Layers(normal={'side_8': Action('device', target='wheel_mode_cycle')})})
    return transfer.export_document(source, 'risky')


def windows_without_owner(app):
    """The windows that nothing else deletes.

    Dialogs, menus and the lists of combo boxes are top-level widgets too, but Qt
    deletes them with their parent. Deleting one again afterwards is a crash.
    """
    return [window for window in app.topLevelWidgets() if window.parent() is None]


@contextmanager
def own_windows(app):
    """Delete the windows opened inside, and leave the ones from before alone."""
    earlier = {shiboken6.getCppPointer(window)[0] for window in app.topLevelWidgets()}
    yield app
    app.closeAllWindows()
    app.processEvents()
    for window in windows_without_owner(app):
        if shiboken6.isValid(window) and shiboken6.getCppPointer(window)[0] not in earlier:
            shiboken6.delete(window)
