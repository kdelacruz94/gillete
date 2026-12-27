"""Power, lighting, scroll wheel, sensor and side plate: read, written, rolled back and restored."""

from __future__ import annotations

import argparse
import asyncio
import errno
from pathlib import Path
import struct

import pytest
from PySide6.QtWidgets import QMessageBox
import shiboken6

from gillete.cli_hardware import (EXTRAS_OPTIONS, EXTRAS_REPORT, POWER_OPTIONS, POWER_REPORT, print_extras_report,
                                  print_power_report)
from gillete.compile_onboard import SoftwareOnly, encode_action
from gillete.device_action_support import support as device_action_support
from gillete.device_controls import ButtonSetting, Controls
from gillete.gui_action_dialog import ActionDialog
from gillete.gui_a import LayoutAWindow
from gillete.gui_a_extras import level_box
from gillete.gui_a_settings_card import display, value_of
from gillete.durable import read_journal
from gillete.mouse_snapshot import Snapshot
from gillete.hardware_extras import (
    ExtrasDraft,
    ExtrasTransaction,
    encode_field,
    read_extras,
)
from gillete.journals import scan_interrupted
from gillete.mapping_view import MODEL_NAMES
from gillete.model import Action, ConfigurationError, Layers, MODELS, Profile
from gillete.power_controls import POWER_SPECS, PowerDraft, PowerTransaction
from gillete.power_reads import POWER_GETTERS, read_power
from gillete.profiles import Configuration, ProfileStore
from gillete.protocol import Command, DamagedReply, DeviceUnavailable, ProtocolError, RecoveryRequired
from gillete.reports import decode, decode_wired, is_wake_report, side_plate_notice
from gillete.service import Daemon
from gillete.shortcuts import describe
from fake_hardware import FakeHardwareIO
from narrowing import present
from session_helpers import FakeSession, idle_mouse


V2, V3 = MODELS


# ---- V2 battery curve & V3 Chroma effects --------------------------------------------------------


ANOTHER_VALUE = {  # Of every setting, than the one FakeHardwareIO starts with.
    PowerDraft: {'idle_sleep_seconds': 120, 'low_power_percent': 50, 'battery_curve': 'lithium',
                 'led_max_battery_brightness': 20, 'smart_illumination': 'half', 'rgb_brightness': 60, 'chroma_effect': 'spectrum'},
    ExtrasDraft: {'wheel_mode': 'free_spin', 'wheel_button_modes': 'tactile,precision_tactile', 'smart_reel_auto': True,
                  'smart_reel_level': 4, 'scroll_stage': 'distinct',
                  'scroll_acceleration': True, 'scroll_accel_level': 4, 'scroll_browsing_mode': True, 'smart_tracking': False,
                  'lift_off_distance': 'low', 'lift_off_steps': 20, 'landing_steps': 5},
}


@pytest.mark.parametrize('kind, transaction', [(PowerDraft, PowerTransaction), (ExtrasDraft, ExtrasTransaction)])
def test_every_setting_that_can_be_asked_for_is_written(tmp_path, kind, transaction):
    """One left out on the way would be dropped without a word: nothing to write counts as a success."""
    values = ANOTHER_VALUE[kind]
    assert set(values) == set(kind.__dataclass_fields__) - {'chroma_color'}  # A part of the effect.
    for name, value in values.items():
        io = FakeHardwareIO(0xB4 if name == 'battery_curve' else 0xE8)
        done = transaction(io, tmp_path / f'{name}.json', io.serial, mode=3).apply(kind(**{name: value}))
        assert done['status'] == 'applied-readback-verified' and io.writes, name


READ_AS = {'rgb_brightness': 'chroma_brightness', 'chroma_effect': 'chroma_effects', 'chroma_color': 'chroma_effects',
           'lift_off_steps': 'lift_off_distance', 'landing_steps': 'lift_off_distance'}


@pytest.mark.parametrize('kind, read, options, report', [
    (PowerDraft, read_power, POWER_OPTIONS, POWER_REPORT), (ExtrasDraft, read_extras, EXTRAS_OPTIONS, EXTRAS_REPORT)])
def test_every_setting_that_can_be_written_is_read_shown_and_offered(kind, read, options, report):
    """One left out of a table is missing from the command line or from the answer, and nothing else says so."""
    settings = set(kind.__dataclass_fields__)
    seen = {READ_AS.get(name, name) for name in settings}
    answers = [read(FakeHardwareIO(product)) for product in (0xB4, 0xE8)]
    assert not any(answer['unsupported'] for answer in answers)
    assert seen <= {name for answer in answers for name in answer}
    assert seen <= {name for name, *_ in report}
    assert {option.setting for option in options} - {'preset', 'polling'} == settings  # polling is one of the DPI card's.


def test_the_third_wheel_mode_is_precision_tactile_and_its_old_name_still_selects_it():
    """Synapse: Tactile 0, FreeSpin 1, MicroTactile 2. Smart-Reel, its name up to release 23, is another register."""
    assert [encode_field('wheel_mode', name) for name in ('tactile', 'free_spin', 'precision_tactile', 'smart_reel')] == [
        bytes((1, 0)), bytes((1, 1)), bytes((1, 2)), bytes((1, 2))]
    parser = argparse.ArgumentParser()
    option = next(option for option in EXTRAS_OPTIONS if option.setting == 'wheel_mode')
    option.add(parser)
    assert [option.value(parser.parse_args(['--wheel-mode', name])) for name in ('precision_tactile', 'smart_reel')] == [
        'precision_tactile'] * 2
    assert 'smart_reel' not in parser.format_help()
    with pytest.raises(SystemExit):
        parser.parse_args(['--wheel-mode', 'ratchet'])


def test_the_wheel_button_skips_the_modes_that_are_not_in_use(tmp_path):
    io = FakeHardwareIO(0xE8)
    controls = Controls(io, Snapshot(0xE8, V3, io.serial, 1, (1,), 1, set(), {}, {}, {}), tmp_path)

    def presses(count):
        for _ in range(count):
            controls.native('wheel_mode_cycle')
            yield read_extras(io)['wheel_mode']
    controls.apply_extras(ExtrasDraft(wheel_button_modes='precision_tactile,tactile'))
    assert read_extras(io)['wheel_button_modes'] == 'tactile,precision_tactile'
    assert list(presses(3)) == ['precision_tactile', 'tactile', 'precision_tactile']
    controls.apply_extras(ExtrasDraft(wheel_button_modes='precision_tactile'))
    writes = len(io.writes)
    assert list(presses(2)) == ['precision_tactile'] * 2 and len(io.writes) == writes
    io.fail_getters.add((0x15, 0x8B))  # A mouse that does not say which: all of them, as before.
    io.state[(0x15, 0x8B)] = b'\1\7'
    assert list(presses(3)) == ['tactile', 'free_spin', 'precision_tactile']
    io._exchange = lost(io._exchange, (0x15, 0x8B))
    with pytest.raises(DeviceUnavailable):
        controls.native('wheel_mode_cycle')


def lost(exchange, getter):
    def ask(command):
        if (command.category, command.operation) == getter:
            raise DeviceUnavailable('No answer')
        return exchange(command)
    return ask


def test_taking_the_current_wheel_mode_out_of_use_goes_to_the_next_one_and_back(tmp_path):
    """The V3 leaves the mode by itself, and acknowledges a mode that is not in use without going to it."""
    io = FakeHardwareIO(0xE8)
    path, _ = change(io, tmp_path, wheel_button_modes='free_spin,precision_tactile')
    assert read_journal(path)['after'] == {'wheel_button_modes': '0106', 'wheel_mode': '0101'}
    assert read_extras(io)['wheel_mode'] == 'free_spin'
    for settings in ({'wheel_mode': 'tactile'}, {'wheel_mode': 'tactile', 'wheel_button_modes': 'free_spin'}):
        with pytest.raises(ProtocolError, match='The wheel button skips tactile'):
            change(io, tmp_path, **settings)
    ExtrasTransaction(io, path, io.serial, mode=3).restore(read_journal(path))
    assert (io.state[(0x15, 0x8B)], io.state[(2, 0xB0)]) == (b'\1\7', b'\1\0')
    path, _ = change(io, tmp_path, wheel_button_modes='tactile,precision_tactile', wheel_mode='precision_tactile')
    assert io.writes[-2:] == [(0x15, 0x0B, b'\1\5'), (2, 0x30, b'\1\2')]


@pytest.mark.parametrize('modes', ['', 'tactile,', 'tactile, free_spin', 'all', ['tactile'], 7])
def test_wheel_button_modes_that_say_nothing_clear_are_refused(modes):
    with pytest.raises(ProtocolError, match='one or more of'):
        encode_field('wheel_button_modes', modes)


@pytest.mark.parametrize('setting', ['smart_reel_level', 'scroll_accel_level'])
def test_the_scroll_levels_are_the_five_the_mouse_takes(app, tmp_path, setting):
    """0 to 4. They were offered as 1 to 5, of which the V3 rejects the 5."""
    option = next(option for option in EXTRAS_OPTIONS if option.setting == setting)
    box = level_box()
    assert option.choices == (0, 1, 2, 3, 4) == tuple(range(box.minimum(), box.maximum() + 1))
    io = FakeHardwareIO(0xE8)
    for level in option.choices:
        ExtrasTransaction(io, tmp_path / f'{level}.json', io.serial, mode=3).apply(ExtrasDraft(**{setting: level}))
        answer = read_extras(io)
        assert answer[setting] == level and display(box, level) and value_of(box) == level
    for level in (-1, 5, True, '2'):
        with pytest.raises(ProtocolError, match='between 0 and 4'):
            encode_field(setting, level)


def test_every_power_register_that_is_written_may_be_read_back():
    assert {(category, getter) for category, _setter, getter, *_ in POWER_SPECS.values()} <= POWER_GETTERS


def test_v2_battery_curve_read_apply_rollback_and_restore(tmp_path):
    io = FakeHardwareIO(0xB4, mode=3)
    report = read_power(io)
    assert report['battery_curve'] == 'alkaline'

    journal = tmp_path / 'curve.json'
    doc = PowerTransaction(io, journal, io.serial, mode=3).apply(PowerDraft(battery_curve='lithium'))
    assert doc['status'] == 'applied-readback-verified'
    assert read_power(io)['battery_curve'] == 'lithium'

    # Unchanged write is skipped without writing.
    writes_before = len(io.writes)
    assert PowerTransaction(io, tmp_path / 'noop.json', io.serial, mode=3).apply(
        PowerDraft(battery_curve='lithium'))['status'] == 'unchanged'
    assert len(io.writes) == writes_before

    # Restore brings back alkaline.
    restored = PowerTransaction(io, journal, io.serial, mode=3).restore(read_journal(journal))
    assert restored['status'] == 'restored-readback-verified'
    assert read_power(io)['battery_curve'] == 'alkaline'

    # Mismatch triggers rollback.
    io.mismatch_setters.add((7, 0x14))
    bad_journal = tmp_path / 'bad.json'
    with pytest.raises(ProtocolError, match='readback mismatch'):
        PowerTransaction(io, bad_journal, io.serial, mode=3).apply(PowerDraft(battery_curve='nimh'))
    assert read_journal(bad_journal)['status'] == 'rolled-back-readback-verified'
    assert read_power(io)['battery_curve'] == 'alkaline'

    # V3 refuses V2-only battery curve.
    v3_io = FakeHardwareIO(0xE8, mode=3)
    with pytest.raises(ProtocolError, match='V2'):
        PowerTransaction(v3_io, tmp_path / 'v3.json', v3_io.serial, mode=3).apply(PowerDraft(battery_curve='nimh'))


def test_v3_chroma_effects_read_apply_restore_and_gates(tmp_path):
    io = FakeHardwareIO(0xE8, mode=3)
    report = read_power(io)
    assert report['chroma_effects']['scroll_wheel']['effect'] == 'static'
    assert report['chroma_effects']['scroll_wheel']['colors'] == ['#00ff00']

    journal = tmp_path / 'chroma.json'
    doc = PowerTransaction(io, journal, io.serial, mode=3).apply(
        PowerDraft(chroma_effect='static', chroma_color='#11aaee'))
    assert doc['status'] == 'applied-readback-verified'
    after = read_power(io)
    assert after['chroma_effects']['scroll_wheel']['colors'] == ['#11aaee']
    assert after['chroma_effects']['logo']['colors'] == ['#11aaee']

    # Switch to spectrum (0 colors) and reactive (rate=2, 1 color).
    PowerTransaction(io, tmp_path / 'spec.json', io.serial, mode=3).apply(PowerDraft(chroma_effect='spectrum'))
    assert read_power(io)['chroma_effects']['logo']['effect'] == 'spectrum'
    assert read_power(io)['chroma_effects']['logo']['colors'] == []

    PowerTransaction(io, tmp_path / 'react.json', io.serial, mode=3).apply(
        PowerDraft(chroma_effect='reactive', chroma_color='#ff00aa'))
    react = read_power(io)['chroma_effects']['scroll_wheel']
    assert react['effect'] == 'reactive' and react['rate'] == 2 and react['colors'] == ['#ff00aa']

    # Restore original green static effect.
    restored = PowerTransaction(io, journal, io.serial, mode=3).restore(read_journal(journal))
    assert restored['status'] == 'restored-readback-verified'
    assert read_power(io)['chroma_effects']['scroll_wheel']['colors'] == ['#00ff00']

    # Journals of older releases have the 0 that the V3 answers with where its setter wants the profile.
    document = read_journal(journal)
    assert document['before']['chroma_effect_logo'].startswith('0004')
    PowerTransaction(io, tmp_path / 'off.json', io.serial, mode=3).apply(PowerDraft(chroma_effect='off'))
    PowerTransaction(io, journal, io.serial, mode=3).restore(document)
    assert read_power(io)['chroma_effects']['logo']['effect'] == 'static'
    assert all(payload[0] == 1 for category, setter, payload in io.writes if (category, setter) == (15, 2))

    # V2 and wired V3 (0xE7) refuse Chroma effect writes.
    v2_io = FakeHardwareIO(0xB4, mode=3)
    with pytest.raises(ProtocolError, match='V3'):
        PowerTransaction(v2_io, tmp_path / 'v2.json', v2_io.serial, mode=3).apply(PowerDraft(chroma_effect='off'))
    wired_io = FakeHardwareIO(0xE7, mode=3)
    with pytest.raises(ProtocolError, match='Wired'):
        PowerTransaction(wired_io, tmp_path / 'wired.json', wired_io.serial, mode=3).apply(PowerDraft(chroma_effect='off'))


# ---- V3 HyperScroll Pro & V2/V3 optical sensor calibration ---------------------------------------


def test_extras_v3_read_apply_rollback_restore_and_journal_scan(tmp_path):
    io = FakeHardwareIO(0xE8, mode=3)
    view = read_extras(io)
    assert view['writable'] is True
    assert view['wheel_mode'] == 'tactile'
    assert view['smart_reel_auto'] is False
    assert view['smart_reel_level'] == 2
    assert view['scroll_stage'] == {'profile': 1, 'stage': 1, 'name': 'standard'}
    assert view['scroll_stage_info']['count'] == 5
    assert view['scroll_acceleration'] is False
    assert view['scroll_accel_level'] == 2
    assert view['scroll_browsing_mode'] is False
    assert view['smart_tracking'] is True
    assert view['lift_off_distance'] == {'mode': 1, 'height': 1, 'asymmetric': False, 'distance': 'medium'}

    journal = tmp_path / 'extras.json'
    doc = ExtrasTransaction(io, journal, io.serial, mode=3).apply(ExtrasDraft(
        wheel_mode='precision_tactile',
        smart_reel_auto=True,
        smart_reel_level=4,
        scroll_stage='smooth_scroll',
        scroll_acceleration=True,
        scroll_accel_level=3,
        scroll_browsing_mode=True,
        smart_tracking=False,
        lift_off_distance='low',
    ))
    assert doc['status'] == 'applied-readback-verified'
    updated = read_extras(io)
    assert updated['wheel_mode'] == 'precision_tactile'
    assert updated['smart_reel_auto'] is True
    assert updated['smart_reel_level'] == 4
    assert updated['scroll_stage']['name'] == 'smooth_scroll'
    assert updated['scroll_acceleration'] is True
    assert updated['scroll_accel_level'] == 3
    assert updated['scroll_browsing_mode'] is True
    assert updated['smart_tracking'] is False
    assert updated['lift_off_distance']['distance'] == 'low'

    # Unchanged draft skips all writes.
    writes_before = len(io.writes)
    assert ExtrasTransaction(io, tmp_path / 'noop.json', io.serial, mode=3).apply(
        ExtrasDraft(wheel_mode='precision_tactile', lift_off_distance='low'))['status'] == 'unchanged'
    assert len(io.writes) == writes_before

    # Interrupted journal detection recognizes device-extras.
    stuck = tmp_path / 'interrupted.json'
    stuck.write_text('{"version": 1, "kind": "device-extras", "status": "restore-required", '
                     '"product": 232, "serial": "SN-TEST-0001", "before": {"wheel_mode": "0100"}}')
    found = scan_interrupted(tmp_path)
    assert any(entry['kind'] == 'device-extras' and Path(entry['path']) == stuck for entry in found)

    # Readback mismatch rolls back cleanly.
    io.mismatch_setters.add((0x0B, 0x0B))
    bad = tmp_path / 'mismatch.json'
    with pytest.raises(ProtocolError, match='readback mismatch'):
        ExtrasTransaction(io, bad, io.serial, mode=3).apply(ExtrasDraft(lift_off_distance='high'))
    assert read_journal(bad)['status'] == 'rolled-back-readback-verified'
    assert read_extras(io)['lift_off_distance']['distance'] == 'low'
    io.mismatch_setters.clear()

    # Restore reverts all modified registers back to baseline.
    restored = ExtrasTransaction(io, journal, io.serial, mode=3).restore(read_journal(journal))
    assert restored['status'] == 'restored-readback-verified'
    final = read_extras(io)
    assert final['wheel_mode'] == 'tactile'
    assert final['smart_reel_auto'] is False
    assert final['smart_reel_level'] == 2
    assert final['scroll_stage']['name'] == 'standard'
    assert final['smart_tracking'] is True
    assert final['lift_off_distance']['distance'] == 'medium'


def test_extras_v2_and_wired_v3_boundaries(tmp_path):
    v2_io = FakeHardwareIO(0xB4, mode=3)
    v2_view = read_extras(v2_io)
    assert v2_view['writable'] is True
    assert 'wheel_mode' not in v2_view
    assert v2_view['smart_tracking'] is True
    assert v2_view['lift_off_distance']['distance'] == 'medium'

    # V2 writes sensor settings cleanly but rejects V3-only scroll fields.
    doc = ExtrasTransaction(v2_io, tmp_path / 'v2-sensor.json', v2_io.serial, mode=3).apply(
        ExtrasDraft(smart_tracking=False, lift_off_distance='high'))
    assert doc['status'] == 'applied-readback-verified'
    assert read_extras(v2_io)['lift_off_distance']['distance'] == 'high'
    with pytest.raises(ProtocolError, match='V3'):
        ExtrasTransaction(v2_io, tmp_path / 'v2-scroll.json', v2_io.serial, mode=3).apply(
            ExtrasDraft(scroll_stage='distinct'))

    # Wired V3 reads OK (writable=False) and refuses writes.
    wired_io = FakeHardwareIO(0xE7, mode=3)
    wired_view = read_extras(wired_io)
    assert wired_view['writable'] is False
    assert wired_view['wheel_mode'] == 'tactile'
    with pytest.raises(ProtocolError, match='Wired'):
        ExtrasTransaction(wired_io, tmp_path / 'wired.json', wired_io.serial, mode=3).apply(
            ExtrasDraft(smart_tracking=False))

    # Unsupported getter status is isolated into 'unsupported' without breaking other fields.
    v2_io.fail_getters.add((0x0B, 0x8B))
    partial = read_extras(v2_io)
    assert 'lift_off_distance' in partial['unsupported']
    assert partial['smart_tracking'] is True  # See test_the_v2_keeps_smart_tracking_on_until_it_is_switched_off.


def change(io, folder, **settings):
    path = folder / f'{len(list(folder.iterdir()))}.json'
    return path, ExtrasTransaction(io, path, io.serial, mode=3).apply(ExtrasDraft(**settings))['status']


def lift_off(io):
    return read_extras(io)['lift_off_distance']


@pytest.mark.parametrize('model, product', [(V2, 0xB4), (V3, 0xE8)])
def test_separate_lift_off_and_landing_distances(tmp_path, capsys, model, product):
    io = FakeHardwareIO(product)
    io.state[(0x0B, 0x83)] = bytes((0, 4, 0))
    first, status = change(io, tmp_path, lift_off_distance='separate')
    assert status == 'applied-readback-verified' and lift_off(io) == {
        'mode': 4, 'height': 0, 'asymmetric': True, 'distance': 'separate', 'lift': 13, 'landing': 12}
    assert read_extras(io)['smart_tracking'] is True  # They do not work without it.
    change(io, tmp_path, lift_off_steps=26, landing_steps=1)
    change(io, tmp_path, landing_steps=25)
    assert (lift_off(io)['lift'], lift_off(io)['landing']) == (26, 25)
    assert io.writes[-2:] == [(0x0B, 0x0B, b'\0\4\4\0'), (0x0B, 0x05, b'\0\4\x19\x18')]
    assert change(io, tmp_path, lift_off_distance='separate')[1] == 'unchanged'  # It keeps the steps that are there.
    print_extras_report({model: read_extras(io)}, MODEL_NAMES)
    assert 'Lift-off distance:  separate (lift-off 26, landing 25)' in capsys.readouterr().out
    other, _ = change(io, tmp_path, lift_off_distance='low')
    assert lift_off(io)['distance'] == 'low'
    ExtrasTransaction(io, other, io.serial, mode=3).restore(read_journal(other))
    assert (lift_off(io)['lift'], lift_off(io)['landing']) == (26, 25)
    ExtrasTransaction(io, first, io.serial, mode=3).restore(read_journal(first))
    assert lift_off(io)['distance'] == 'medium' and read_extras(io)['smart_tracking'] is (product == 0xB4)


@pytest.mark.parametrize('settings, why', [
    ({'lift_off_steps': 5, 'landing_steps': 5}, 'must be lower'), ({'lift_off_steps': 12}, 'must be lower'),
    ({'lift_off_steps': 27}, 'between 2 and 26'), ({'landing_steps': 0}, 'between 1 and 25'), ({'lift_off_steps': True}, 'between'),
    ({'lift_off_distance': 'low', 'lift_off_steps': 5}, 'belong to separate'),
    ({'lift_off_distance': 'separate', 'smart_tracking': False}, 'need Smart Tracking'),
    ({'lift_off_distance': 'asymmetric_1_2'}, 'no asymmetric')])
def test_lift_off_distances_the_v3_does_not_have_are_refused(tmp_path, settings, why):
    io = FakeHardwareIO(0xE8)
    with pytest.raises(ProtocolError, match=why):
        change(io, tmp_path, **settings)
    assert not io.writes and not list(tmp_path.glob('*.json'))


def test_the_v2_keeps_its_asymmetric_pairs(tmp_path):
    io = FakeHardwareIO(0xB4)
    change(io, tmp_path, lift_off_distance='asymmetric_1_3')
    assert lift_off(io)['distance'] == 'asymmetric_1_3' and [write[:2] for write in io.writes] == [(0x0B, 0x0B)]


def test_the_v2_keeps_smart_tracking_on_until_it_is_switched_off(tmp_path):
    """It confirms the command and does nothing, which was taken for a failed change that could not be undone either."""
    io = FakeHardwareIO(0xB4)
    assert change(io, tmp_path, smart_tracking=False)[1] == 'unchanged' and not io.writes
    path, status = change(io, tmp_path, smart_tracking=False, lift_off_distance='low')
    assert status == 'applied-readback-verified' and lift_off(io)['distance'] == 'low'
    assert set(read_journal(path)['before']) == {'lift_off_distance'}
    change(io, tmp_path, lift_off_distance='separate')
    with pytest.raises(ProtocolError, match='Choose low, medium or high'):
        change(io, tmp_path, smart_tracking=False)


def test_the_v2_can_undo_turning_smart_tracking_on(tmp_path):
    io = FakeHardwareIO(0xB4)
    io.switched_off_and_on()
    io.mode = 3
    io.mismatch_setters.add((0x0B, 0x05))  # The last step of the change fails.
    path = tmp_path / 'change.json'
    with pytest.raises(ProtocolError, match='readback mismatch') as failure:
        ExtrasTransaction(io, path, io.serial, mode=3).apply(ExtrasDraft(lift_off_steps=20, landing_steps=5))
    assert not isinstance(failure.value, RecoveryRequired)
    assert read_journal(path)['status'] == 'rolled-back-readback-verified' and lift_off(io)['distance'] == 'medium'


def test_separate_distances_need_smart_tracking_again_after_the_v2_was_switched_off(tmp_path):
    def distances():
        return lift_off(io)['lift'], lift_off(io)['landing']
    io = FakeHardwareIO(0xB4)
    io.state[(0x0B, 0x8B)] = bytes((0, 4, 4, 0))
    assert distances() == (1, 1)  # What a mouse has that was not told any.
    change(io, tmp_path, lift_off_distance='separate')
    assert distances() == (13, 12)
    # A change cut off by the switch itself: the original is written back, though it needs Smart Tracking again.
    path, _ = change(io, tmp_path, lift_off_steps=20, landing_steps=5)
    document = read_journal(path) | {'status': 'restore-required'}
    io.switched_off_and_on()
    io.mode = 3
    assert distances() == (20, 5) and read_extras(io)['smart_tracking'] is False
    assert ExtrasTransaction(io, path, io.serial, mode=3).restore(document)['changed_since'] == []
    assert distances() == (13, 12) and read_extras(io)['smart_tracking'] is True


def test_turning_smart_tracking_off_keeps_the_lift_off_distance(tmp_path):
    """The V3 goes to high by itself. That was not noticed, because only what was asked for was read back."""
    io = FakeHardwareIO(0xE8)
    path, _ = change(io, tmp_path, smart_tracking=False)
    assert (read_extras(io)['smart_tracking'], lift_off(io)['distance']) == (False, 'medium')
    ExtrasTransaction(io, path, io.serial, mode=3).restore(read_journal(path))
    assert (read_extras(io)['smart_tracking'], lift_off(io)['distance']) == (True, 'medium')
    change(io, tmp_path, lift_off_distance='separate')
    with pytest.raises(ProtocolError, match='Choose low, medium or high'):
        change(io, tmp_path, smart_tracking=False)
    change(io, tmp_path, smart_tracking=False, lift_off_distance='low')
    assert (read_extras(io)['smart_tracking'], lift_off(io)['distance']) == (False, 'low')


def test_a_journal_of_an_older_release_restores_separate_distances(tmp_path):
    """It has their mode, set by Synapse, but not the steps, which that release left as they were."""
    io = FakeHardwareIO(0xE8)
    change(io, tmp_path, lift_off_steps=20, landing_steps=5)
    path, _ = change(io, tmp_path, lift_off_distance='low')
    document = read_journal(path)
    document['before']['lift_off_distance'] = document['before']['lift_off_distance'][:8]
    assert ExtrasTransaction(io, path, io.serial, mode=3).restore(document)['status'] == 'restored-readback-verified'
    assert (lift_off(io)['lift'], lift_off(io)['landing']) == (20, 5)


def test_a_wheel_without_presets_has_no_browsing_mode(tmp_path):
    """As the V3's: it acknowledges the setting and stays without it."""
    io = FakeHardwareIO(0xE8)
    io.state |= {(0x15, 0x80): bytes((1, 0)), (0x15, 0x87): bytes((1,)) + bytes(8)}
    answer = read_extras(io)
    assert {'scroll_stage', 'scroll_stage_info', 'scroll_browsing_mode'} == set(answer['unsupported'])
    assert 'scroll_browsing_mode' not in answer
    with pytest.raises(ProtocolError, match='No haptic scroll stages'):
        change(io, tmp_path, scroll_browsing_mode=True)
    assert not io.writes and not list(tmp_path.glob('*.json'))


def test_protocol_variable_length_chroma_and_smart_reel_replies():
    from gillete.protocol import checksum
    for cat, op, reply_payload in (
        (15, 0x80, bytes((1, 0, 0, 0, 0, 4, 0, 0, 0, 0))),
        (15, 0x82, bytes((1, 1, 1, 0, 0, 1, 0x00, 0xFF, 0x00))),
        (2, 0x97, bytes((1, 1))),
    ):
        cmd = Command(cat, op, bytes((1, 1)) + bytes(78))
        report = bytearray(90)
        report[0] = 2
        report[1] = 0x1F
        report[5:8] = bytes((len(reply_payload), cat, op))
        report[8:8 + len(reply_payload)] = reply_payload
        report[88] = checksum(report)
        assert cmd.decode(bytes(report)) == reply_payload

    # Non-allowlisted commands still enforce strict exact length.
    strict = Command(7, 0x83, bytes(2))
    bad = bytearray(90)
    bad[0], bad[1], bad[5], bad[6], bad[7] = 2, 0x1F, 1, 7, 0x83
    bad[88] = checksum(bad)
    with pytest.raises(ProtocolError, match='Unexpected response payload size'):
        strict.decode(bytes(bad))


# ---- HyperScroll preset native button actions ----------------------------------------------------


def test_hyperscroll_preset_native_actions_and_restore(tmp_path):
    up = Action('device', target='scroll_stage_up')
    down = Action('device', target='scroll_stage_down')
    assert describe(up) == 'Next HyperScroll preset'
    assert describe(down) == 'Previous HyperScroll preset'
    with pytest.raises(SoftwareOnly):
        encode_action(up, V3)

    # Standalone alternatives reject software-only HyperScroll preset cycling.
    with pytest.raises(ConfigurationError):
        Profile('p1', 'Test', standalone={V3: Layers(normal={'top_rear': up})})

    # Action support checks: wireless V3 OK, V2 & wired V3 unavailable.
    v3_snap = Snapshot(0xE8, V3, 'SN-TEST-0001', 1, (1,), 1, set(), {}, {}, {})
    wired_snap = Snapshot(0xE7, V3, 'SN-1', 1, (1,), 1, set(), {}, {}, {})
    assert device_action_support(up, V3, v3_snap).available is True
    assert device_action_support(up, V2, None).available is False
    assert device_action_support(up, V3, wired_snap).available is False

    # Controls.native wraps around stage count from 15:87 (5 stages).
    io = FakeHardwareIO(0xE8, mode=3)
    controls = Controls(io, v3_snap, tmp_path)
    controls.native('scroll_stage_up')
    assert io.state[(0x15, 0x80)] == bytes((1, 2))
    controls.native('scroll_stage_down')
    assert io.state[(0x15, 0x80)] == bytes((1, 1))
    controls.native('scroll_stage_down')  # wraps 1 -> 5
    assert io.state[(0x15, 0x80)] == bytes((1, 5))

    # A (0x15, 0x00, 0x80) journal restores the stage, in the normal mode recovery runs in.
    io = FakeHardwareIO(0xE8, mode=0)
    io.state[(0x15, 0x80)] = bytes((1, 5))
    journal = tmp_path / 'setting-scroll.json'
    doc = {'version': 1, 'kind': 'device-setting', 'product': 0xE8, 'serial': 'SN-TEST-0001',
           'category': 0x15, 'setter': 0x00, 'getter': 0x80,
           'query': '0100', 'before': '0101', 'after': '0105', 'status': 'prepared'}
    restored = ButtonSetting.recorded(io, journal, 'SN-TEST-0001', doc).restore(doc)
    assert restored['status'] == 'restored-readback-verified'
    assert io.state[(0x15, 0x80)] == bytes((1, 1))


@pytest.mark.parametrize('lost', [DeviceUnavailable('No matching completed reply; request was not resent'),
                                  DamagedReply('Reply checksum mismatch'), OSError(errno.EPIPE, 'Broken pipe')])
def test_a_lost_answer_about_the_presets_is_asked_for_again(tmp_path, lost):
    io = FakeHardwareIO(0xE8, mode=3)
    controls = Controls(io, Snapshot(0xE8, V3, 'SN-TEST-0001', 1, (1,), 1, set(), {}, {}, {}), tmp_path)
    count, answer, asked = (0x15, 0x87), io._exchange, []

    def exchange(command):
        if (command.category, command.operation) == count:
            asked.append(1)
            if len(asked) == 1:
                raise lost
        return answer(command)
    io._exchange = exchange
    with pytest.raises(type(lost)):
        controls.native('scroll_stage_down')
    assert io.state[(0x15, 0x80)] == bytes((1, 1))
    controls.native('scroll_stage_down')
    assert io.state[(0x15, 0x80)] == bytes((1, 5))  # Not 6, which this mouse does not have.
    controls.native('scroll_stage_down')
    assert len(asked) == 2


# ---- V3 swappable side plate notices & 2-button decoding -----------------------------------------


def test_v3_side_plate_notices_and_two_button_pointer_decoding():
    assert side_plate_notice('01', bytes((5, 0x0E, 1)) + bytes(13)) == '2-button'
    assert side_plate_notice('01', bytes((5, 0x0E, 3)) + bytes(13)) == '12-button'
    assert side_plate_notice('01', bytes((5, 0x0E, 4)) + bytes(13)) == '6-button'
    assert side_plate_notice('01', bytes((5, 0x0E, 0)) + bytes(13)) == 'none'
    assert side_plate_notice('01', bytes((5, 0x09, 2)) + bytes(13)) is None
    assert is_wake_report('01', bytes((5, 0x0E, 1)) + bytes(13)) is False

    raw_b4 = struct.pack('<BBbbhh', 0x08, 0, 0, 0, 0, 0)
    raw_b5 = struct.pack('<BBbbhh', 0x10, 0, 0, 0, 0, 0)
    # Default 12-button plate keeps strict bit rejection.
    with pytest.raises(ProtocolError):
        decode(V3, '00', raw_b4)
    # 2-button plate decodes 0x08 -> side_1 and 0x10 -> side_2 on both wireless and wired V3.
    assert present(decode(V3, '00', raw_b4, side_plate='2-button')).controls == frozenset({'side_1'})
    assert present(decode(V3, '00', raw_b5, side_plate='2-button')).controls == frozenset({'side_2'})
    assert present(decode_wired(V3, '00', raw_b4, side_plate='2-button')).controls == frozenset({'side_1'})
    # V2 never accepts 2-button extra bits.
    with pytest.raises(ProtocolError):
        decode(V2, '00', raw_b4, side_plate='2-button')


# ---- Daemon RPC & CLI formatting -----------------------------------------------------------------


def test_daemon_rpc_and_cli_reports(tmp_path, capsys):
    store = ProfileStore(tmp_path / 'profiles.json')
    daemon = Daemon(store)
    io = FakeHardwareIO(0xE8, mode=3)
    snap = Snapshot(0xE8, V3, io.serial, 1, (1,), 1, set(), {}, {}, {})
    controls = Controls(io, snap, tmp_path)

    class Session(FakeSession):
        async def read_power(self):
            return read_power(io)

        async def apply_power(self, draft, *, polling=None):
            return controls.apply_power(draft)

        async def read_extras(self):
            return read_extras(io)

        async def apply_extras(self, draft):
            return controls.apply_extras(draft)

    daemon.supervisor.sessions[V3] = Session(idle_mouse(V3), ready=True, side_plate='2-button')
    assert daemon.status()['devices'][V3]['side_plate'] == '2-button'

    power_res = asyncio.run(daemon.settings.handlers['power-apply'](V3, {
        'chroma_effect': 'static', 'chroma_color': '#22cc88',
    }))
    assert power_res['chroma_effects']['logo']['colors'] == ['#22cc88']

    extras_res = asyncio.run(daemon.settings.handlers['extras-apply'](V3, {
        'wheel_mode': 'free_spin', 'scroll_stage': 'distinct', 'lift_off_distance': 'low',
    }))
    assert extras_res['wheel_mode'] == 'free_spin'
    assert extras_res['scroll_stage']['name'] == 'distinct'
    assert extras_res['lift_off_distance']['distance'] == 'low'

    with pytest.raises(ValueError, match='Invalid scroll'):
        asyncio.run(daemon.settings.handlers['extras-apply'](V3, {'bogus': 1}))

    print_power_report({V3: power_res}, MODEL_NAMES)
    print_extras_report({V3: extras_res}, MODEL_NAMES)
    out = capsys.readouterr().out
    assert 'RGB effects:' in out and '#22cc88' in out
    assert 'HyperScroll preset: distinct' in out and 'Lift-off distance:  low' in out


# ---- GUI: ActionDialog, PowerCard, HardwareExtrasCard, MouseTab side plate -----------------------


def test_the_cards_and_dialog_show_hardware_extras_and_side_plate_status(app, tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'cfg'))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))

    store = ProfileStore(tmp_path / 'profiles.json')
    cfg = Configuration()
    store.save(cfg, expected_revision=cfg.revision)

    # 1. ActionDialog shows HyperScroll preset actions only for an assignment that has one: the V3's wheel has no presets.
    dlg = ActionDialog(Action('device', target='wheel_mode_cycle'), cfg.profiles, model=V3)
    assert [dlg.device_action.itemData(index) for index in range(dlg.device_action.count())] == [
        'wheel_mode_cycle', 'onboard_profile_cycle']
    dlg.close()
    dlg = ActionDialog(Action('device', target='scroll_stage_up'), cfg.profiles, model=V3)
    assert dlg.device_action.findData('scroll_stage_up') >= 0
    assert dlg.device_action.findData('scroll_stage_down') >= 0
    assert dlg.device_action.currentData() == 'scroll_stage_up'
    dlg.close()

    standalone_dlg = ActionDialog(Action('device', target='wheel_mode_cycle'), cfg.profiles,
                                  standalone_model=V3)
    assert standalone_dlg.device_action.findData('scroll_stage_up') == -1
    standalone_dlg.close()

    window = LayoutAWindow(store)
    try:
        window.service.timer.stop()
        # Simulate awake wireless V2 and V3 sessions.
        status_doc = {
            'running': True,
            'devices': {
                V2: {'requested': True, 'active': True, 'sleeping': False, 'profile': 'default'},
                V3: {'requested': True, 'active': True, 'sleeping': False, 'profile': 'default',
                     'side_plate': '2-button'},
            },
        }
        window.service.last = status_doc
        window.service_status(status_doc)

        # 2. MouseTab V3 Status card reflects live detected side plate.
        assert '2-button' in present(window.mice[V3].side_plate_line).text()
        status_doc['devices'][V3]['side_plate'] = 'none'
        window.service_status(status_doc)
        assert 'detached' in present(window.mice[V3].side_plate_line).text()
        for unread in ({**status_doc, 'devices': {**status_doc['devices'], V3: Daemon(store).status()['devices'][V3]}}, None):
            window.service.last = unread
            window.service_status(unread)  # No plate is claimed that nobody has seen.
            assert present(window.mice[V3].side_plate_line).text() == 'Side plate: not read'
        window.service.last = status_doc
        window.service_status(status_doc)

        # 3. PowerCard V2 battery curve and V3 Chroma effects.
        v2_power = window.mice[V2].power_card
        sent = []
        v2_power.send = lambda command, settings=None, message=None: sent.append((command, settings))
        v2_power.show_view({'product': 0xB4, 'idle_sleep_seconds': 60, 'low_power_percent': 30,
                            'battery_curve': 'nimh'})
        assert v2_power.battery_curve.currentData() == 'nimh'
        v2_power.battery_curve.setCurrentIndex(v2_power.battery_curve.findData('lithium'))
        v2_power.apply_current()
        # Only modified fields are sent.
        assert sent[-1] == ('power-apply', {'battery_curve': 'lithium'})

        v3_power = window.mice[V3].power_card
        v3_sent = []
        v3_power.send = lambda command, settings=None, message=None: v3_sent.append((command, settings))
        v3_power.show_view({
            'product': 0xE8, 'idle_sleep_seconds': 60, 'low_power_percent': 30,
            'chroma_brightness': {'logo': {'percent': 0}},
            'led_max_battery_brightness': {'percent': 0},
            'chroma_effects': {'logo': {'effect': 'static', 'colors': ['#336699']}},
            'smart_illumination': {'enabled': True, 'mode': 'off'},
        })
        # Default 'Keep current' omits chroma_effect and unchanged fields send nothing.
        assert v3_power.chroma_effect.currentData() is None
        assert v3_power.chroma_color.text() == '#336699'
        v3_power.apply_current()
        assert v3_sent == []
        # Selecting an effect sends only the effect and hex color without touching sleep/RGB brightness.
        v3_power.chroma_effect.setCurrentIndex(v3_power.chroma_effect.findData('breathing'))
        v3_power.chroma_color.setText('#ff8800')
        v3_power.apply_current()
        assert v3_sent[-1] == ('power-apply', {'chroma_effect': 'breathing', 'chroma_color': '#ff8800'})

        # 4. HardwareExtrasCard V3 wireless, V3 wired read-only, and sleeping guard.
        v3_extras = window.mice[V3].extras_card
        ex_sent = []
        v3_extras.send = lambda command, settings=None, message=None: ex_sent.append((command, settings))
        v3_extras.show_view({
            'product': 0xE8, 'writable': True,
            'wheel_mode': 'tactile',
            'scroll_stage': {'profile': 1, 'stage': 2, 'name': 'distinct'},
            'scroll_acceleration': False,
            'scroll_browsing_mode': True,
            'smart_tracking': True,
            'lift_off_distance': {'mode': 1, 'height': 1, 'asymmetric': False, 'distance': 'medium'},
        })
        assert v3_extras.apply_button.isEnabled()
        assert v3_extras.scroll_stage.currentData() == 'distinct'
        v3_extras.wheel_mode.setCurrentIndex(v3_extras.wheel_mode.findData('precision_tactile'))
        v3_extras.lift_off.setCurrentIndex(v3_extras.lift_off.findData('low'))
        v3_extras.apply_current()
        assert ex_sent[-1] == ('extras-apply', {
            'wheel_mode': 'precision_tactile',
            'lift_off_distance': 'low',
        })

        # Wired V3 (0xE7) is strictly read-only.
        v3_extras.show_view({'product': 0xE7, 'writable': False, 'wheel_mode': 'tactile'})
        assert not v3_extras.apply_button.isEnabled()
        assert 'read-only' in v3_extras.summary.text()

        # Sleeping mouse clears view and disables reads without waking the radio.
        status_doc['devices'][V3]['sleeping'] = True
        window.service_status(status_doc)
        assert v3_extras.view is None
        assert 'asleep' in v3_extras.summary.text()
        assert not v3_extras.read_button.isEnabled()
    finally:
        monkeypatch.setattr(QMessageBox, 'question', lambda *_args: QMessageBox.StandardButton.Discard)  # Nothing was really sent.
        window.service.shutdown_ui()
        window.close()
        shiboken6.delete(window)


@pytest.mark.parametrize('name', ['wheel_mode', 'scroll_stage', 'lift_off_distance'])
@pytest.mark.parametrize('value', [['low'], {}, 3, 'sideways'])
def test_a_choice_that_is_not_one_of_the_names_is_refused(name, value):
    with pytest.raises(ProtocolError, match='must be one of'):
        encode_field(name, value)


@pytest.mark.parametrize('name, value, before, expected', [
    ('smart_reel_auto', True, b'\2\0', b'\2\1'), ('smart_reel_auto', True, None, b'\1\1'),
    ('smart_reel_level', 3, b'\2\1', b'\2\3'), ('smart_reel_level', 3, None, b'\1\3'), ('smart_reel_level', 3, b'\2', b'\1\3')])
def test_a_scroll_setting_keeps_the_bytes_it_is_not_about(name, value, before, expected):
    assert encode_field(name, value, before) == expected


@pytest.mark.parametrize('read, getter', [(read_power, (7, 0x83)), (read_extras, (2, 0xB0))])
def test_a_damaged_reply_is_not_taken_for_a_setting_the_mouse_lacks(read, getter):
    io = FakeHardwareIO(0xE8)
    plain = io._exchange

    def damaged(command):
        if (command.category, command.operation) == getter:
            raise DamagedReply('Every reply was damaged')
        return plain(command)
    io._exchange = damaged
    with pytest.raises(DamagedReply):
        read(io)
