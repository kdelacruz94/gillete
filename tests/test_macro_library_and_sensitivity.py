"""The macro library, text snippets, on-the-fly DPI, HyperShift across both mice, and per-profile speed and polling."""

import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import asyncio
from types import SimpleNamespace

from evdev import ecodes
import pytest
from PySide6.QtWidgets import QMessageBox
import shiboken6

from gillete.device_prefs import DevicePreferences, preference_path
from gillete.engine import Engine
from gillete.gui_action_dialog import ActionDialog
from gillete.gui_presets import MACRO_INSERT_ITEMS, text_to_macro
from gillete.hypershift import availability
from gillete.macro_library import MAX_MACROS, MacroLibrary, NamedMacro, library_path
from gillete.macros import KeyLedger, RecordingOutput
from gillete.model import Action, ConfigurationError, Layers, MODELS, Profile, sequence
from gillete.profiles import Configuration, ProfileStore
from gillete.reports import Frame
from gillete.runtime import Router
from gillete.service import Daemon
from gui_helpers import wait_for
from session_helpers import FakeSession, idle_mouse

V2, V3 = MODELS


# ---- Macro Library & Text Snippets ---------------------------------------------------------------

def test_macro_library_crud_and_isolation(tmp_path):
    assert library_path(tmp_path / 'profiles.json') == tmp_path / 'macros.json'
    assert library_path(tmp_path / 'custom.json') == tmp_path / 'custom.json.macros.json'

    lib = MacroLibrary(tmp_path / 'macros.json')
    assert lib.read() == {}
    seq = sequence(('KEY_LEFTALT', 'KEY_H'), ('KEY_O',), ('KEY_A',))
    entry = lib.add('AutoFit', seq)
    assert entry.name == 'AutoFit' and entry.action == seq
    assert lib.read()[entry.id] == entry

    renamed = lib.update(entry.id, name='Excel AutoFit')
    assert renamed.name == 'Excel AutoFit'
    copy = lib.duplicate(entry.id)
    assert copy.name == 'Excel AutoFit copy' and copy.action == seq
    copy2 = lib.duplicate(entry.id)
    assert copy2.name == 'Excel AutoFit copy 2'
    assert lib.delete(copy.id) is True
    assert lib.delete('missing') is False
    assert set(lib.read()) == {entry.id, copy2.id}

    with pytest.raises(ConfigurationError):
        lib.add('Bad', Action('keys', keys=('KEY_A',)))
    with pytest.raises(ConfigurationError):
        lib.add('   ', seq)


def test_a_full_macro_library_takes_no_more_and_stays_as_it_is(tmp_path, monkeypatch):
    library, steps = MacroLibrary(tmp_path / 'macros.json'), sequence(('KEY_A',))
    entries = {str(number): NamedMacro(str(number), f'Macro {number}', steps) for number in range(MAX_MACROS)}
    library.save(entries)
    for add in (lambda: library.add('One more', steps), lambda: library.duplicate('0')):
        with pytest.raises(ConfigurationError, match='limit is 500'):
            add()
    assert library.read() == entries
    library.delete('0')
    assert library.add('One more', steps).name == 'One more'


def test_text_to_macro_produces_balanced_steps_and_rejects_invalid_input():
    macro = text_to_macro('Hi!\n', key_ms=10, gap_ms=5)
    assert macro.kind == 'macro' and macro.playback == 'once'
    keys_down = [s.key for s in macro.steps if s.kind == 'down']
    assert keys_down == ['KEY_LEFTSHIFT', 'KEY_H', 'KEY_I', 'KEY_LEFTSHIFT', 'KEY_1', 'KEY_ENTER']
    with pytest.raises(ConfigurationError):
        text_to_macro('')
    with pytest.raises(ConfigurationError):
        text_to_macro('héllo')


# ---- On-The-Fly Sensitivity, Per-Profile Sensitivity & Inter-Device HyperShift -------------------

def test_on_the_fly_sensitivity_steps_dpi_with_wheel_while_held():
    async def run():
        out = RecordingOutput()
        dpi_calls = []

        async def dpi_handler(direction):
            dpi_calls.append(direction)

        profile = Profile('p', 'P', Layers(normal={
            'side_1': Action('dpi', target='on_the_fly'),
            'wheel_up': Action('scroll', axis='REL_WHEEL', value=1),
            'wheel_down': Action('scroll', axis='REL_WHEEL', value=-1),
        }))
        engine = Engine(V2, profile, KeyLedger(out), dpi=dpi_handler)
        router = Router(engine)

        # Normal scroll passes through.
        await router.feed(Frame('00:pointer', pulses=(('wheel_up', 1),)))
        assert out.events == [('relative', ecodes.REL_WHEEL, 1)] and dpi_calls == []
        out.events.clear()

        # Holding on-the-fly button turns wheel pulses into DPI steps and suppresses scroll.
        await router.feed(Frame('02:keyboard', controls=frozenset({'side_1'})))
        await router.feed(Frame('00:pointer', pulses=(('wheel_up', 2), ('wheel_down', 1))))
        assert dpi_calls == ['up', 'up', 'down']
        assert out.events == []

        # Releasing restores normal scroll.
        await router.feed(Frame('02:keyboard', controls=frozenset()))
        await router.feed(Frame('00:pointer', pulses=(('wheel_down', 1),)))
        assert out.events == [('relative', ecodes.REL_WHEEL, -1)]
        await router.close()

    asyncio.run(run())

    bad = Profile('p', 'P', Layers(normal={'wheel_up': Action('dpi', target='on_the_fly')}))
    assert any('on-the-fly sensitivity' in issue for issue in availability(bad, V2).issues)


def test_the_largest_settings_file_that_can_be_saved_can_be_read_back(tmp_path):
    prefs = DevicePreferences(tmp_path / 'devices.json')
    names = [f'{number:03}'.ljust(256, '🎯') for number in range(200)]  # Such a character takes twelve bytes in the file.
    for model in MODELS:
        for name in names:
            assert prefs.set_profile_polling(model, name, 1000) and prefs.set_profile_sensitivity(model, name, 80)
    prefs.save()
    assert prefs.path.stat().st_size > 2_000_000
    reloaded = DevicePreferences(prefs.path)
    assert all(reloaded.profile_polling(model) == dict.fromkeys(names, 1000)
               and reloaded.profile_sensitivity(model) == dict.fromkeys(names, 80) for model in MODELS)


def test_per_profile_sensitivity_composes_with_clutch_and_inter_device_hypershift(tmp_path):
    prefs = DevicePreferences(tmp_path / 'devices.json')
    assert prefs.sensitivity_target(V2, 'game') == 100
    assert prefs.set_profile_sensitivity(V2, 'game', 80) is True
    assert prefs.set_profile_sensitivity(V2, 'game', 80) is False
    assert prefs.inter_device_hypershift() is False
    assert prefs.set_inter_device_hypershift(True) is True
    prefs.save()

    reloaded = DevicePreferences(tmp_path / 'devices.json')
    assert reloaded.sensitivity_target(V2, 'game') == 80
    assert reloaded.inter_device_hypershift() is True
    assert reloaded.entry(V2) == {'dpi': None, 'keep_dpi': True}

    async def run():
        out = RecordingOutput()
        external = [False]
        profile = Profile('game', 'Game', Layers(
            normal={'side_1': Action('dpi', target='clutch', value=50),
                    'side_2': Action('keys', keys=('KEY_A',))},
            shifted={'side_2': Action('keys', keys=('KEY_B',))},
        ))
        engine = Engine(V2, profile, KeyLedger(out),
                        profile_sensitivity=lambda pid: reloaded.sensitivity_target(V2, pid),
                        external_shifted=lambda: external[0])
        router = Router(engine)
        assert engine.sensitivity_scale == 80
        # 80% profile * 50% clutch = 40% effective speed.
        await router.feed(Frame('02:keyboard', controls=frozenset({'side_1'})))
        assert engine.sensitivity_scale == 40
        await router.feed(Frame('00:pointer', motion=(('REL_X', 10),)))
        assert out.events == [('relative', ecodes.REL_X, 4)]
        out.events.clear()
        await router.feed(Frame('02:keyboard', controls=frozenset()))

        # Inter-device HyperShift activates shifted layer from external mouse.
        external[0] = True
        assert engine.shifted is True
        await router.feed(Frame('02:keyboard', controls=frozenset({'side_2'})))
        await router.feed(Frame('02:keyboard', controls=frozenset()))
        assert out.events == [('key', ecodes.KEY_B, 1), ('key', ecodes.KEY_B, 0)]
        await router.close()

    asyncio.run(run())

    # Daemon.other_mouse_shifted respects the inter_device_hypershift preference.
    store = ProfileStore(tmp_path / 'profiles.json')
    store.save(Configuration(), expected_revision=0)
    daemon = Daemon(store)
    daemon.preferences.set_inter_device_hypershift(False)
    v3_engine = SimpleNamespace(shift_holders={'ring_finger'}, shift_latched=False)
    daemon.supervisor.sessions[V3] = FakeSession(idle_mouse(V3), ready=True, engine=v3_engine)
    assert daemon.other_mouse_shifted(V2) is False
    daemon.preferences.set_inter_device_hypershift(True)
    assert daemon.other_mouse_shifted(V2) is True
    assert daemon.other_mouse_shifted(V3) is False


# ---- GUI: ActionDialog text snippet + library + quick insert, MacrosPage, PowerCard, SettingsPage -

def test_action_dialog_text_snippet_otf_insert_and_library(app, tmp_path, monkeypatch):
    lib = MacroLibrary(tmp_path / 'macros.json')
    saved = lib.add('Wave', sequence(('KEY_A',), ('KEY_B',)))

    # Type text snippet saves a balanced macro.
    dialog = ActionDialog(Action(), {}, control='side_1', macro_library=lib)
    try:
        dialog.kind.setCurrentIndex(dialog.kind.findData('ui:text'))
        dialog.snippet_text.setPlainText('OK\n')
        dialog.snippet_delay.setValue(10)
        dialog.save()
        assert dialog.result() == dialog.DialogCode.Accepted
        assert dialog.action.kind == 'macro' and len(dialog.action.steps) > 4
    finally:
        shiboken6.delete(dialog)

    # On-the-fly sensitivity saves cleanly on holdable buttons and is omitted on wheel_up.
    dialog = ActionDialog(Action(), {}, control='side_1')
    try:
        dialog.kind.setCurrentIndex(dialog.kind.findData('dpi'))
        dialog.dpi_direction.setCurrentIndex(dialog.dpi_direction.findData('on_the_fly'))
        dialog.save()
        assert dialog.action == Action('dpi', target='on_the_fly')
    finally:
        shiboken6.delete(dialog)

    dialog = ActionDialog(Action(), {}, control='wheel_up')
    try:
        assert dialog.dpi_direction.findData('on_the_fly') == -1
    finally:
        shiboken6.delete(dialog)

    # Macro editor quick-insert and library apply.
    dialog = ActionDialog(Action(), {}, control='side_1', macro_library=lib)
    try:
        dialog.kind.setCurrentIndex(dialog.kind.findData('macro'))
        dialog.macro.insert(MACRO_INSERT_ITEMS[0][1])  # Left click
        assert dialog.macro.count() == 3
        monkeypatch.setattr(QMessageBox, 'question', lambda *_args: QMessageBox.StandardButton.Yes)
        dialog.macro.use(saved.action)
        assert dialog.macro.read() == saved.action.steps
        dialog.save()
        assert dialog.action == saved.action
    finally:
        shiboken6.delete(dialog)


def test_layout_a_macro_library_power_tuning_and_inter_device_hypershift_ui(app, tmp_path, monkeypatch):
    from gillete import gui_diagnostics, gui_hardware
    from gillete.device_images import DeviceImages
    from gillete.gui_a import LayoutAWindow

    for name in ('run', 'config', 'cache'):
        (tmp_path / name).mkdir(mode=0o700)
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(tmp_path / 'run'))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    monkeypatch.setattr(gui_diagnostics, 'discover', list)
    monkeypatch.setattr(gui_hardware, 'discover', list)

    store = ProfileStore(tmp_path / 'profiles.json')
    p_def = Profile('default', 'Everyday')
    p_game = Profile('game', 'Game')
    store.save(Configuration({'default': p_def, 'game': p_game}, {V2: 'default', V3: 'default'}), expected_revision=0)
    window = LayoutAWindow(store, images=DeviceImages(tmp_path / 'img'), download=False)
    window.service.timer.stop()
    try:
        # 1. Macro library assign to chosen button.
        seq = sequence(('KEY_LEFTCTRL', 'KEY_K'), ('KEY_M',))
        window.macro_library.add('Mode Switch', seq)
        window.macros_page.refresh()
        assert window.macros_page.library.list.count() == 1
        window.macros_page.library.list.setCurrentRow(0)
        window.macros_page.button.setCurrentIndex(window.macros_page.button.findData('side_1'))
        window.macros_page.library.assign()
        assert store.read().profiles['default'].overrides[V2].normal['side_1'] == seq

        # 2. PowerCard per-profile polling & sensitivity saves locally when offline.
        power = window.mice[V3].power_card.tuning
        power.profile_picker.setCurrentIndex(power.profile_picker.findData('game'))
        power.polling.setCurrentIndex(power.polling.findData(1000))
        power.sensitivity.setValue(75)
        power.save()
        assert wait_for(lambda: power.job is None)
        saved_prefs = DevicePreferences(preference_path(store.path))
        assert saved_prefs.polling_target(V3, 'game') == 1000
        assert saved_prefs.sensitivity_target(V3, 'game') == 75
        assert '1000 Hz' in power.summary.text() and '75% speed' in power.summary.text()

        # 3. SettingsPage Inter-Device HyperShift checkbox persists offline and syncs from status.
        settings = window.settings_page
        assert not settings.inter_device_hs.isChecked()
        settings.inter_device_hs.click()
        assert wait_for(lambda: settings.job is None)
        assert DevicePreferences(preference_path(store.path)).inter_device_hypershift() is True
        settings.sync_state({'inter_device_hypershift': False})
        assert not settings.inter_device_hs.isChecked()
    finally:
        window.service.shutdown_ui()
        window.close()
        shiboken6.delete(window)
