"""Each kind of action, from parsing to output: presets, captured keys, repeat scroll, DPI clutch and cycle, profile cycle, URLs."""

import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import asyncio
from dataclasses import replace
from types import SimpleNamespace

from evdev import ecodes
import pytest
import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from gillete.compile_onboard import SoftwareOnly, describe_function, encode_action
from gillete.device_action_support import support as device_action_support
from gillete.device_controls import Controls
from gillete.engine import Engine, PLAY
from gillete.gui_action_dialog import COMPOSERS, HINTS, KINDS, ROWS, ActionDialog
from gillete.gui_presets import initial_ui_kind
from gillete.hypershift import availability
from gillete.macros import KeyLedger, RecordingOutput
from gillete.mapping_labels import action_text
from gillete.model import (ACTION_KINDS, Action, ConfigurationError, Layers, MODELS, Profile,
                           double_click, is_double_click, open_url, sequence, url_target)
from gillete.profile_activation import reachable_profiles
from gillete.profile_transfer import export_document, plan_import
from gillete.profiles import Configuration, ProfileStore, Rule
from gillete.reports import Frame
from gillete.runtime import Router
from gillete.service import Daemon
from gillete.shortcuts import describe, friendly_key, parse_chord, parse_key
from gillete.stored_actions import decode as decode_stored

V2, V3 = MODELS


# ---- Model, aliases, onboard codec & transfer ----------------------------------------------------

def test_aliases_and_labels_cover_media_and_mouse_functions():
    assert parse_key('Volume Up') == 'KEY_VOLUMEUP'
    assert parse_key('Volume Down') == 'KEY_VOLUMEDOWN'
    assert parse_key('Mute Volume') == 'KEY_MUTE'
    assert parse_key('Mic Mute') == 'KEY_MICMUTE'
    assert parse_key('Play/Pause') == 'KEY_PLAYPAUSE'
    assert parse_key('Next Track') == 'KEY_NEXTSONG'
    assert parse_key('Prev Track') == 'KEY_PREVIOUSSONG'
    assert parse_key('Media Stop') == 'KEY_STOPCD'
    assert parse_key('Brightness Up') == 'KEY_BRIGHTNESSUP'
    assert parse_key('Brightness Down') == 'KEY_BRIGHTNESSDOWN'
    assert parse_key('Mouse 4') == 'BTN_SIDE'
    assert parse_key('Mouse 5') == 'BTN_EXTRA'
    assert parse_chord('Ctrl+Shift+Z') == ('KEY_LEFTCTRL', 'KEY_LEFTSHIFT', 'KEY_Z')
    assert friendly_key('KEY_VOLUMEUP') == 'VolumeUp'
    assert friendly_key('KEY_NEXTSONG') == 'NextTrack'
    assert action_text(Action('keys', keys=('KEY_VOLUMEUP',))) == 'Volume up'
    assert action_text(Action('keys', keys=('KEY_MICMUTE',))) == 'Mic mute'
    assert action_text(double_click()) == 'Double click'
    assert action_text(Action('dpi', target='clutch', value=40)) == 'DPI clutch · 40%'
    assert action_text(Action('profile', target=':next')) == 'Next profile'
    assert action_text(Action('profile', target=':prev')) == 'Previous profile'
    assert action_text(Action('profile', target=':automatic')) == 'Automatic profiles'
    assert action_text(open_url('https://example.com')) == 'Open https://example.com'


def test_new_action_variants_parse_validate_and_enforce_onboard_limits():
    clutch = Action('dpi', target='clutch', value=40)
    assert Action.parse(clutch.json()) == clutch
    assert Action.parse({'kind': 'dpi', 'target': 'up', 'value': 99}).value == 1
    for bad in (0, 4, 201):
        with pytest.raises(ConfigurationError):
            Action('dpi', target='clutch', value=bad)

    rep_scroll = Action('scroll', axis='REL_WHEEL', value=-1, playback='held', interval_ms=50)
    assert Action.parse(rep_scroll.json()) == rep_scroll
    assert describe(rep_scroll) == 'Repeat scroll down · held · 50 ms'
    with pytest.raises(ConfigurationError):
        Action('scroll', axis='REL_WHEEL', value=1, playback='count')

    assert is_double_click(Action.parse(double_click().json()))
    assert describe(double_click()) == 'Double click'

    url_action = open_url('https://example.com/path?a=1')
    assert url_target(url_action) == 'https://example.com/path?a=1'
    assert Action.parse(url_action.json()) == url_action
    for bad_url in ('', 'example.com', 'file:///etc/passwd', 'javascript:alert(1)', 'https://bad url.com', 'https:///'):
        with pytest.raises(ConfigurationError):
            open_url(bad_url)

    # Onboard encoding: KEY_STOPCD compiles; software-only DPI/scroll modes do not.
    stop_bytes = encode_action(Action('keys', keys=('KEY_STOPCD',)), V2)
    assert stop_bytes == bytes.fromhex('0a0200b7000000')
    assert decode_stored(stop_bytes, V2) == Action('keys', keys=('KEY_STOPCD',))
    assert describe_function(bytes.fromhex('06010600000000')) == 'DPI cycle up'
    assert describe_function(bytes.fromhex('06010700000000')) == 'DPI cycle down'
    for raw, name in (('0e016800140000', 'Scroll left'), ('0e036900140000', 'Scroll right'), ('0a0200cd000000', 'PlayPause'),
                      ('0a0200e9000000', 'VolumeUp'), ('0a0200ea000000', 'VolumeDown')):
        assert describe_function(bytes.fromhex(raw)) == name
    for action in (clutch, Action('dpi', target='cycle_up'), Action('dpi', target='cycle_down'), rep_scroll):
        with pytest.raises(SoftwareOnly):
            encode_action(action, V2)
        with pytest.raises(ConfigurationError):
            Profile('p', 'P', standalone={V2: Layers(normal={'side_1': action})})


def test_profile_special_targets_validate_reachability_and_export_cleanly():
    p1 = Profile('p1', 'One', Layers(normal={'side_1': Action('profile', target=':next'),
                                             'side_2': Action('profile', target=':automatic')}))
    p2 = Profile('p2', 'Two', Layers(normal={'side_1': Action('profile', target=':prev')}))
    p3 = Profile('p3', 'Three')
    config = Configuration({'p1': p1, 'p2': p2, 'p3': p3}, {V2: 'p1', V3: 'p1'}, pinned={V2: 'p1'})
    config.validate()
    # :next makes all profiles reachable for preflight.
    reached = [p.id for p in reachable_profiles(config, V2, stored=None)]
    assert set(reached) == {'p1', 'p2', 'p3'}
    # Export does not try to resolve ':next' as a missing profile ID.
    doc = export_document(config, 'p1')
    assert [p['id'] for p in doc['profiles']] == ['p1']
    plan = plan_import(Configuration(), plan_import_bundle(doc))
    imported = plan.configuration(allow_actions=True)
    assert imported.profiles[plan.root].common.normal['side_1'] == Action('profile', target=':next')

    # :automatic reaches default and rule profiles even while pinned elsewhere.
    p_auto = Profile('auto', 'Auto', Layers(normal={'side_1': Action('profile', target=':automatic')}))
    cfg2 = Configuration({'p3': p3, 'p2': p2, 'auto': p_auto}, {V2: 'p3', V3: 'p3'},
                         pinned={V2: 'auto'}, rules=[Rule('p2', app_class='app')])
    assert {p.id for p in reachable_profiles(cfg2, V2, stored=None)} == {'auto', 'p3', 'p2'}


def plan_import_bundle(document):
    from gillete.profile_transfer import parse_bundle
    return parse_bundle(document)


def test_pulse_guard_and_support_for_clutch_and_repeat_scroll():
    profile = Profile('p', 'P', Layers(normal={'dpi_up': Action('hypershift', playback='held'),
                                               'wheel_up': Action('dpi', target='clutch', value=50),
                                               'wheel_down': Action('scroll', axis='REL_WHEEL', value=-1, playback='held')},
                                       shifted={'wheel_up': Action('keys', keys=('KEY_VOLUMEUP',)),
                                                'wheel_down': Action('keys', keys=('KEY_VOLUMEDOWN',))}))
    state = availability(profile, V2)
    assert any('sensitivity clutch' in issue for issue in state.issues)
    assert any('held scroll' in issue for issue in state.issues)

    # Shifted volume on wheel_up / wheel_down has zero issues.
    clean = Profile('p', 'P', Layers(normal={'dpi_up': Action('hypershift', playback='held')},
                                     shifted={'wheel_up': Action('keys', keys=('KEY_VOLUMEUP',)),
                                              'wheel_down': Action('keys', keys=('KEY_VOLUMEDOWN',))}))
    assert not availability(clean, V2).issues

    # Sensitivity clutch is pure software: no mouse read or writable transport required.
    wired_snap = SimpleNamespace(model=V3, product=0xE7, assigned=(1,), active=1, settings={}, metadata={})
    assert device_action_support(Action('dpi', target='clutch', value=50), V3, None) is None
    assert device_action_support(Action('dpi', target='clutch', value=50), V3, wired_snap) is None
    assert device_action_support(Action('dpi', target='cycle_up'), V3, wired_snap).available is False


# ---- Runtime execution: HyperShift volume, repeat scroll, clutch, DPI cycle, profile cycle -------

def test_hypershift_scroll_volume_and_repeat_scroll_runtime():
    async def run():
        out = RecordingOutput()
        profile = Profile('p', 'P', Layers(
            normal={'dpi_up': Action('hypershift', playback='held'),
                    'wheel_up': Action('scroll', axis='REL_WHEEL', value=1),
                    'wheel_down': Action('scroll', axis='REL_WHEEL', value=-1),
                    'side_1': Action('scroll', axis='REL_WHEEL', value=-1, playback='held', interval_ms=15),
                    'side_2': Action('scroll', axis='REL_HWHEEL', value=1, playback='toggle', interval_ms=15)},
            shifted={'wheel_up': Action('keys', keys=('KEY_VOLUMEUP',)),
                     'wheel_down': Action('keys', keys=('KEY_VOLUMEDOWN',))},
        ))
        engine = Engine(V2, profile, KeyLedger(out))
        router = Router(engine)

        # Normal scroll emits REL_WHEEL.
        await router.feed(Frame('00:pointer', pulses=(('wheel_up', 1),)))
        assert out.events == [('relative', ecodes.REL_WHEEL, 1)]
        out.events.clear()

        # Hold HyperShift + scroll up x2 and down x1 emits KEY_VOLUMEUP / KEY_VOLUMEDOWN pairs.
        await router.feed(Frame('01:vendor', controls=frozenset({'dpi_up'})))
        await router.feed(Frame('00:pointer', pulses=(('wheel_up', 2), ('wheel_down', 1))))
        assert out.events == [
            ('key', ecodes.KEY_VOLUMEUP, 1), ('key', ecodes.KEY_VOLUMEUP, 0),
            ('key', ecodes.KEY_VOLUMEUP, 1), ('key', ecodes.KEY_VOLUMEUP, 0),
            ('key', ecodes.KEY_VOLUMEDOWN, 1), ('key', ecodes.KEY_VOLUMEDOWN, 0),
        ]
        out.events.clear()
        await router.feed(Frame('01:vendor', controls=frozenset()))

        # Held repeat scroll emits multiple times while held and stops on release.
        await router.feed(Frame('02:keyboard', controls=frozenset({'side_1'})))
        await asyncio.sleep(0.055)
        await router.feed(Frame('02:keyboard', controls=frozenset()))
        held_count = len(out.events)
        assert held_count >= 2
        assert all(ev == ('relative', ecodes.REL_WHEEL, -1) for ev in out.events)
        await asyncio.sleep(0.03)
        assert len(out.events) == held_count
        out.events.clear()

        # Toggle repeat scroll starts on press, keeps running after release, stops on second press.
        await router.feed(Frame('02:keyboard', controls=frozenset({'side_2'})))
        await router.feed(Frame('02:keyboard', controls=frozenset()))
        await asyncio.sleep(0.055)
        assert len(out.events) >= 2
        assert all(ev == ('relative', ecodes.REL_HWHEEL, 1) for ev in out.events)
        await router.feed(Frame('02:keyboard', controls=frozenset({'side_2'})))
        await router.feed(Frame('02:keyboard', controls=frozenset()))
        stopped_count = len(out.events)
        await asyncio.sleep(0.03)
        assert len(out.events) == stopped_count
        await router.close()

    asyncio.run(run())


def test_sensitivity_clutch_scales_motion_with_subpixel_accuracy_and_stacking():
    async def run():
        out = RecordingOutput()
        profile = Profile('p', 'P', Layers(
            normal={'side_1': Action('dpi', target='clutch', value=50),
                    'side_2': Action('dpi', target='clutch', value=25),
                    'dpi_up': Action('hypershift', playback='held')},
            shifted={'side_3': Action('dpi', target='clutch', value=40)},
        ))
        engine = Engine(V2, profile, KeyLedger(out))
        router = Router(engine)

        # Unclutched: 1:1 passthrough.
        await router.feed(Frame('00:pointer', motion=(('REL_X', 3), ('REL_Y', -2))))
        assert out.events == [('relative', ecodes.REL_X, 3), ('relative', ecodes.REL_Y, -2)]
        out.events.clear()

        # Hold 50% clutch: 10 ticks of +1 X and -1 Y accumulate to exact +5 / -5 with zero drift.
        await router.feed(Frame('02:keyboard', controls=frozenset({'side_1'})))
        assert engine.sensitivity_scale == 50
        for _ in range(10):
            await router.feed(Frame('00:pointer', motion=(('REL_X', 1), ('REL_Y', -1))))
        assert sum(v for _, axis, v in out.events if axis == ecodes.REL_X) == 5
        assert sum(v for _, axis, v in out.events if axis == ecodes.REL_Y) == -5
        out.events.clear()

        # Nested 25% clutch overrides while held; releasing it restores 50%.
        await router.feed(Frame('02:keyboard', controls=frozenset({'side_1', 'side_2'})))
        assert engine.sensitivity_scale == 25
        await router.feed(Frame('00:pointer', motion=(('REL_X', 8),)))
        assert out.events == [('relative', ecodes.REL_X, 2)]
        out.events.clear()
        await router.feed(Frame('02:keyboard', controls=frozenset({'side_1'})))
        assert engine.sensitivity_scale == 50
        await router.feed(Frame('02:keyboard', controls=frozenset()))
        assert engine.sensitivity_scale == 100

        # Shifted clutch survives HyperShift release until the clutch key itself releases, and clears on cancel().
        await router.feed(Frame('01:vendor', controls=frozenset({'dpi_up'})))
        await router.feed(Frame('02:keyboard', controls=frozenset({'side_3'})))
        assert engine.sensitivity_scale == 40
        await router.feed(Frame('01:vendor', controls=frozenset()))
        assert engine.sensitivity_scale == 40
        await engine.cancel()
        assert engine.sensitivity_scale == 100
        await router.close()

    asyncio.run(run())


def test_controls_dpi_cycle_wraps_around_stages(tmp_path):
    from gillete.settings import encode_dpi

    class FakeIO:
        product = 0xE8

        def __init__(self):
            base_stages = bytearray(38)
            base_stages[0] = 1
            base_stages[1] = 1
            base_stages[2] = 3
            for idx, val in enumerate((800, 1600, 3200)):
                off = 3 + idx * 7
                base_stages[off] = idx + 1
                base_stages[off + 1:off + 3] = val.to_bytes(2, 'big')
                base_stages[off + 3:off + 5] = val.to_bytes(2, 'big')
            self.stages = bytes(base_stages)
            self.dpi = encode_dpi(b'\x01' + (800).to_bytes(2, 'big') * 2 + b'\x00\x00', (800, 800), self.product)

        def device_serial(self):
            return 'TESTSER'

        def execute(self, cmd):
            if (cmd.category, cmd.operation) == (0, 0x84):
                return b'\x03\x00'
            if (cmd.category, cmd.operation) == (5, 0x84):
                return b'\x01'
            if (cmd.category, cmd.operation) == (4, 0x86):
                return self.stages
            if (cmd.category, cmd.operation) == (4, 0x85):
                return self.dpi
            raise AssertionError(f'Unexpected command: {cmd}')

        def _exchange(self, cmd):
            if (cmd.category, cmd.operation) == (4, 6):
                self.stages = cmd.payload
            elif (cmd.category, cmd.operation) == (4, 5):
                self.dpi = cmd.payload
            else:
                raise AssertionError(f'Unexpected write: {cmd}')

    io = FakeIO()
    snapshot = SimpleNamespace(serial='TESTSER', active=1, assigned=(1,), bank=1)
    controls = Controls(io, snapshot, tmp_path)
    # Stage 1 -> cycle_down wraps to stage 3 (3200 DPI).
    assert controls.dpi('cycle_down') == (3200, 3200)
    # Stage 3 -> cycle_up wraps back to stage 1 (800 DPI).
    assert controls.dpi('cycle_up') == (800, 800)
    # Regular down clamps at stage 1.
    assert controls.dpi('down') == (800, 800)


def test_service_prepare_pin_cycles_profiles_and_returns_to_automatic(tmp_path):
    store = ProfileStore(tmp_path / 'profiles.json')
    cfg = Configuration({'p1': Profile('p1', 'One'), 'p2': Profile('p2', 'Two'), 'p3': Profile('p3', 'Three')},
                        {V2: 'p1', V3: 'p1'})
    store.save(cfg, expected_revision=0)
    daemon = Daemon(store)

    # Next from p1 -> p2; next from p3 -> p1; prev from p1 -> p3; automatic unpins.
    assert daemon.config.prepare_pin(V2, ':next', current='p1').config.pinned[V2] == 'p2'
    assert daemon.config.prepare_pin(V2, ':next', current='p3').config.pinned[V2] == 'p1'
    assert daemon.config.prepare_pin(V2, ':prev', current='p1').config.pinned[V2] == 'p3'
    cfg.pinned[V2] = 'p2'
    store.save(cfg, expected_revision=1)
    assert V2 not in daemon.config.prepare_pin(V2, ':automatic').config.pinned


# ---- ActionDialog categories, key capture, URL launch, and both-mice apply -----------------------

def test_action_dialog_categories_media_mouse_shortcut_clutch_profile_and_url(app):
    profiles = {'default': Profile('default', 'Default'), 'game': Profile('game', 'Game')}

    # 1. VolumeUp opens in Multimedia category and round-trips cleanly.
    dialog = ActionDialog(Action('keys', keys=('KEY_VOLUMEUP',)), profiles, control='wheel_up')
    try:
        assert dialog.kind.currentData() == 'ui:media'
        assert dialog.media_action.currentData() == 'KEY_VOLUMEUP'
        dialog.media_action.setCurrentIndex(dialog.media_action.findData('KEY_VOLUMEDOWN'))
        dialog.save()
        assert dialog.result() == dialog.DialogCode.Accepted
        assert dialog.action == Action('keys', keys=('KEY_VOLUMEDOWN',))
    finally:
        shiboken6.delete(dialog)

    # 2. Mouse function: Double click saves and reopens in Mouse function; held repeat scroll works on buttons.
    dialog = ActionDialog(Action(), profiles, control='side_1')
    try:
        dialog.kind.setCurrentIndex(dialog.kind.findData('ui:mouse'))
        dialog.mouse_action.setCurrentIndex(dialog.mouse_action.findData('double_click'))
        dialog.save()
        assert dialog.result() == dialog.DialogCode.Accepted and is_double_click(dialog.action)
    finally:
        shiboken6.delete(dialog)

    dialog = ActionDialog(double_click(), profiles, control='side_1')
    try:
        assert dialog.kind.currentData() == 'ui:mouse'
        assert dialog.mouse_action.currentData() == 'double_click'
        dialog.mouse_action.setCurrentIndex(dialog.mouse_action.findData('scroll:REL_WHEEL:-1:held'))
        dialog.interval.setValue(45)
        dialog.save()
        assert dialog.action == Action('scroll', axis='REL_WHEEL', value=-1, playback='held', interval_ms=45)
    finally:
        shiboken6.delete(dialog)

    # Pulse controls omit held repeat scroll and clutch.
    dialog = ActionDialog(Action(), profiles, control='wheel_up')
    try:
        assert dialog.mouse_action.findData('scroll:REL_WHEEL:1:held') == -1
        assert dialog.dpi_direction.findData('clutch') == -1
    finally:
        shiboken6.delete(dialog)

    # 3. Desktop shortcut preset.
    dialog = ActionDialog(Action(), profiles, control='side_1')
    try:
        dialog.kind.setCurrentIndex(dialog.kind.findData('ui:shortcut'))
        dialog.shortcut_action.setCurrentIndex(0)  # Copy (Ctrl+C)
        dialog.save()
        assert dialog.action == Action('keys', keys=('KEY_LEFTCTRL', 'KEY_C'))
    finally:
        shiboken6.delete(dialog)

    # 4. DPI clutch + presets + no support note even without a snapshot.
    dialog = ActionDialog(Action(), profiles, control='side_1', model=V3)
    try:
        dialog.kind.setCurrentIndex(dialog.kind.findData('dpi'))
        dialog.dpi_direction.setCurrentIndex(dialog.dpi_direction.findData('clutch'))
        assert dialog.support_note.isHidden()
        dialog.clutch_percent.setValue(35)
        dialog.save()
        assert dialog.action == Action('dpi', target='clutch', value=35)
    finally:
        shiboken6.delete(dialog)

    # 5. Profile cycling and Automatic.
    dialog = ActionDialog(Action(), profiles, control='side_1')
    try:
        dialog.kind.setCurrentIndex(dialog.kind.findData('profile'))
        dialog.target.setCurrentIndex(dialog.target.findData(':next'))
        dialog.save()
        assert dialog.action == Action('profile', target=':next')
    finally:
        shiboken6.delete(dialog)

    # 6. Website / URL launch: rejects bad URL, saves valid URL, reopens in URL mode.
    dialog = ActionDialog(Action(), profiles, control='side_1')
    try:
        dialog.kind.setCurrentIndex(dialog.kind.findData('launch'))
        dialog.launch_type.setCurrentIndex(dialog.launch_type.findData('url'))
        dialog.url.setText('not-a-url')
        dialog.save()
        assert dialog.result() != dialog.DialogCode.Accepted and 'URL' in dialog.error.text()
        dialog.url.setText('https://example.com')
        dialog.save()
        assert dialog.result() == dialog.DialogCode.Accepted and url_target(dialog.action) == 'https://example.com'
        saved_url = dialog.action
    finally:
        shiboken6.delete(dialog)

    dialog = ActionDialog(saved_url, profiles, control='side_1')
    try:
        assert dialog.kind.currentData() == 'launch'
        assert dialog.launch_type.currentData() == 'url'
        assert dialog.url.text() == 'https://example.com'
    finally:
        shiboken6.delete(dialog)

    # 7. Standalone dialog filters out software-only media, mouse, DPI, and scroll options.
    dialog = ActionDialog(Action(), {}, standalone_model=V2, control='side_1')
    try:
        assert dialog.media_action.findData('KEY_VOLUMEUP') >= 0
        assert dialog.media_action.findData('KEY_MICMUTE') == -1
        assert dialog.mouse_action.findData('btn:BTN_SIDE') >= 0
        assert dialog.mouse_action.findData('double_click') == -1
        assert dialog.dpi_direction.findData('clutch') == -1
        assert dialog.dpi_direction.findData('cycle_up') == -1
        assert initial_ui_kind(Action('keys', keys=('KEY_MICMUTE',)), standalone_model=V2) == 'keys'
    finally:
        shiboken6.delete(dialog)


def test_key_capture_button_captures_chords_enter_escape_and_modifiers(app):
    dialog = ActionDialog(Action('keys', keys=('KEY_A',)), {}, control='side_1')
    try:
        dialog.show()
        app.processEvents()
        btn = dialog.capture_button
        # 1. Capture Ctrl+Shift+K.
        btn.click()
        assert btn.isChecked()
        QTest.keyClick(btn, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
        assert not btn.isChecked()
        assert dialog.keys.text() == 'Ctrl+Shift+K'

        # 2. Capturing Return populates Enter and does NOT accept the dialog.
        btn.click()
        QTest.keyClick(btn, Qt.Key.Key_Return)
        assert not btn.isChecked()
        assert dialog.keys.text() == 'Enter'
        assert dialog.result() == 0

        # 3. Bare Escape cancels capture without overwriting keys.
        btn.click()
        QTest.keyClick(btn, Qt.Key.Key_Escape)
        assert not btn.isChecked()
        assert dialog.keys.text() == 'Enter'

        # 4. Tapping a lone modifier captures it on release.
        btn.click()
        QTest.keyPress(btn, Qt.Key.Key_Control)
        assert btn.isChecked()
        QTest.keyRelease(btn, Qt.Key.Key_Control)
        assert not btn.isChecked()
        assert dialog.keys.text() == 'Ctrl'
    finally:
        dialog.close()
        shiboken6.delete(dialog)


def test_layout_a_apply_to_both_mice_saves_and_undoes_atomically(app, tmp_path, monkeypatch):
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
    profile = Profile('default', 'Everyday',
                      overrides={V2: Layers(normal={'dpi_up': Action('hypershift', playback='held')}),
                                 V3: Layers(normal={'ring_finger': Action('hypershift', playback='held')})})
    store.save(Configuration({'default': profile}, {V2: 'default', V3: 'default'}), expected_revision=0)
    window = LayoutAWindow(store, images=DeviceImages(tmp_path / 'img'), download=False)
    window.service.timer.stop()

    def pick_volume_both(dialog):
        assert dialog.also_other.isEnabled()
        dialog.also_other.setChecked(True)
        dialog.kind.setCurrentIndex(dialog.kind.findData('ui:media'))
        dialog.media_action.setCurrentIndex(dialog.media_action.findData('KEY_VOLUMEUP'))
        dialog.save()
        return dialog.DialogCode.Accepted

    monkeypatch.setattr(ActionDialog, 'exec', pick_volume_both)
    try:
        window.mice[V2].edit('wheel_up', True)
        saved = store.read().profiles['default']
        assert saved.resolve(V2, 'wheel_up', shifted=True) == Action('keys', keys=('KEY_VOLUMEUP',))
        assert saved.resolve(V3, 'wheel_up', shifted=True) == Action('keys', keys=('KEY_VOLUMEUP',))

        # Single Undo reverts both mice together.
        window.undo()
        reverted = store.read().profiles['default']
        assert reverted.resolve(V2, 'wheel_up', shifted=True) == Action()
        assert reverted.resolve(V3, 'wheel_up', shifted=True) == Action()

        # On V3 shifted dpi_up, V2's normal dpi_up is HyperShift so also_other is disabled.
        seen_enabled = []
        monkeypatch.setattr(ActionDialog, 'exec',
                            lambda d: seen_enabled.append(d.also_other.isEnabled()) or d.DialogCode.Rejected)
        window.mice[V3].edit('dpi_up', True)
        assert seen_enabled == [False]

        # On V3-only ring_finger, also_other is absent.
        has_checkbox = []
        monkeypatch.setattr(ActionDialog, 'exec',
                            lambda d: has_checkbox.append(d.also_other is not None) or d.DialogCode.Rejected)
        window.mice[V3].edit('ring_finger', False)
        assert has_checkbox == [False]
    finally:
        window.service.shutdown_ui()
        window.close()
        shiboken6.delete(window)


ONE_OF_EACH = [Action(), Action('disabled'), Action('keys', keys=('KEY_A',)), sequence(('KEY_A',)),
               Action('turbo', keys=('KEY_A',), playback='held'), Action('hypershift', playback='held'), Action('profile', target=':next'),
               Action('launch', argv=('kitty',)), Action('scroll', axis='REL_WHEEL', value=1), Action('dpi', target='up'),
               Action('device', target='wheel_mode_cycle')]


def test_every_kind_of_action_can_be_chosen_composed_and_named():
    """What docs/architecture.md says to change for a new kind; leaving one out would only show at a click."""
    assert {action.kind for action in ONE_OF_EACH} == ACTION_KINDS
    assert ACTION_KINDS <= {kind for _label, kind in KINDS} and ACTION_KINDS - set(HINTS) == {'macro'}  # Its steps say it.
    assert ACTION_KINDS - set(COMPOSERS) == ACTION_KINDS - set(ROWS) == ACTION_KINDS - set(PLAY) == {'passthrough', 'disabled'}
    for action in ONE_OF_EACH:
        assert describe(action) not in ('', action.kind)


PLAYBACKS = ('once', 'count', 'held', 'toggle')


def playable(action):
    """The action in every playback the model lets it have."""
    for playback in PLAYBACKS:
        try:
            yield replace(action, playback=playback, count=2 if playback == 'count' else 1, interval_ms=20, press_ms=5)
        except ConfigurationError:
            pass


@pytest.mark.parametrize('action', [*ONE_OF_EACH, Action('dpi', target='clutch', value=50), Action('dpi', target='on_the_fly')],
                         ids=lambda action: f'{action.kind} {action.target}'.strip())
def test_stop_all_leaves_nothing_of_a_held_action_behind(action):
    """A release does nothing after it, so what a press remembered has to be forgotten by the stop itself."""
    async def nothing(_target):
        pass

    async def check(played):
        engine = Engine(V3, Profile('p', 'P', Layers(normal={'side_1': played})), KeyLedger(RecordingOutput()),
                        launch=nothing, select_profile=nothing, dpi=nothing, device_action=nothing)

        def remembered():
            return {name: value.copy() if hasattr(value, 'copy') else value for name, value in vars(engine).items()
                    if isinstance(value, (bool, set, dict, list))}
        before = remembered()
        await engine.press('side_1')
        await engine.cancel(preserve_pointer=False)
        await engine.release('side_1')
        assert remembered() == before, played
    for played in playable(action):
        asyncio.run(check(played))


@pytest.mark.parametrize('action', ONE_OF_EACH, ids=lambda action: action.kind)
def test_every_kind_of_action_does_something_in_every_playback(action):
    """A kind that nothing plays would be a button that is silently dead."""
    async def check(played):
        out, asked = RecordingOutput(), []

        async def ask(target):
            asked.append(target)
        engine = Engine(V3, Profile('p', 'P', Layers(normal={'side_1': played})), KeyLedger(out), launch=ask,
                        select_profile=ask, dpi=ask, device_action=ask)
        engine.on_hold_changed = lambda: asked.append('held')
        engine.on_shift_toggled = asked.append
        await engine.press('side_1')
        await asyncio.sleep(.03)
        assert not engine.macros.errors
        assert bool(out.events or asked) is (action.kind not in ('passthrough', 'disabled')), played
        await engine.release('side_1')
        await engine.disconnect()
        assert not engine.ledger.holders
    for played in playable(action):
        asyncio.run(check(played))


@pytest.mark.parametrize('action', ONE_OF_EACH, ids=lambda action: action.kind)
def test_the_dialog_offers_the_playbacks_a_kind_can_have(app, action):
    dialog = ActionDialog(action, {}, model=V3, control='side_1')
    try:
        offered = {dialog.playback.itemData(row) for row in range(dialog.playback.count())
                   if dialog.playback.model().item(row).isEnabled()}
        if 'playback' in dialog.rows_for(action.kind):
            assert offered == {played.playback for played in playable(action)}
        else:
            assert action.kind not in {'macro', 'turbo', 'scroll', 'hypershift'}
    finally:
        shiboken6.delete(dialog)
