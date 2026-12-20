"""Tests for Tier 3 Synapse 4 hardware parity: V2 battery curve, V3 Chroma effects,
V3 HyperScroll Pro, V2/V3 optical sensor calibration, and V3 side-plate detection.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
import struct

import pytest
import shiboken6

from gillete.cli import print_extras_report, print_power_report
from gillete.compile_onboard import SoftwareOnly, encode_action
from gillete.device_action_support import support as device_action_support
from gillete.device_controls import Controls, restore_setting
from gillete.gui import ActionDialog
from gillete.gui_a import LayoutAWindow
from gillete.hardware import Snapshot, read_journal
from gillete.hardware_extras import (
    ExtrasDraft,
    ExtrasTransaction,
    read_extras,
)
from gillete.journals import scan_interrupted
from gillete.mapping_view import MODEL_NAMES
from gillete.model import Action, ConfigurationError, Layers, MODELS, Profile
from gillete.power_controls import PowerDraft, PowerTransaction
from gillete.power_reads import read_power
from gillete.profiles import Configuration, ProfileStore
from gillete.protocol import Command, DeviceStatusError, ProtocolError
from gillete.reports import decode, decode_wired, is_wake_report, side_plate_notice
from gillete.service import Daemon
from gillete.shortcuts import describe


V2, V3 = MODELS


class FakeHardwareIO:
    """In-memory Razer command responder covering Class 0x00, 0x02, 0x07, 0x0B, 0x0F, 0x15."""

    def __init__(self, product: int, serial: str = 'SN-TEST-0001', mode: int = 3):
        self.product = product
        self.serial = serial
        self.mode = mode
        self.mismatch_setters: set[tuple[int, int]] = set()
        self.fail_getters: set[tuple[int, int]] = set()
        self.writes: list[tuple[int, int, bytes]] = []
        self.state: dict[tuple, bytes] = {
            (0, 0x85): bytes((2,)),                      # 500 Hz
            (7, 0x80): bytes((0, 0xCC)),                 # 80% battery
            (7, 0x81): bytes((0x4D,)),                   # ~30% low power
            (7, 0x82): bytes((0x80,)),                   # 50% LED max battery
            (7, 0x83): (60).to_bytes(2, 'big'),          # 60s sleep
            (7, 0x84): bytes((0, 0)),                    # not charging
            (7, 0x8B): bytes((1, 1, 0, 60, 0x20)),       # time to dim
            (7, 0x93): bytes((1, 1, 2)),                 # smart dim off
            (7, 0x94): bytes((0,)),                      # alkaline curve
            (7, 0x95): bytes((0,)),                      # low power inactive
            (15, 0x80): bytes((1, 0, 0, 0, 0, 4, 0, 0, 0, 0, 5, 0, 0, 0, 0)) + bytes(65),
            (15, 0x84, 1): bytes((1, 1, 0)),
            (15, 0x84, 4): bytes((1, 4, 0)),
            (15, 0x84, 5): bytes((1, 5, 85)),            # 34% side keypad backlight
            (15, 0x82, 1): bytes((1, 1, 1, 0, 0, 1, 0x00, 0xFF, 0x00)) + bytes(71),
            (15, 0x82, 4): bytes((1, 4, 1, 0, 0, 1, 0x00, 0xFF, 0x00)) + bytes(71),
            (15, 0x82, 5): bytes((1, 5, 1, 0, 0, 1, 0x00, 0xFF, 0x00)) + bytes(71),
            (2, 0xB0): bytes((1, 0)),                    # tactile
            (2, 0x96): bytes((1, 0)),                    # scroll accel off
            (2, 0x97): bytes((1, 0)),                    # Smart-Reel auto off (variable-length reply)
            (2, 0xA2): bytes((1, 2)),                    # scroll accel level 2
            (2, 0xA3): bytes((1, 2)),                    # Smart-Reel threshold level 2
            (0x15, 0x80): bytes((1, 1)),                 # standard preset
            (0x15, 0x87): bytes((1, 1, 5, 0x81, 0x82, 0x83, 0x84, 0x85, 0)),
            (0x15, 0x88): bytes((0,)),                   # browsing mode off
            (0x0B, 0x83): bytes((0, 4, 1)),              # Smart Tracking on
            (0x0B, 0x8B): bytes((0, 4, 1, 1)),           # Lift-off symmetric medium (mode=1, height=1)
        }

    def device_serial(self) -> str:
        return self.serial

    def execute(self, command: Command) -> bytes:
        if (command.category, command.operation) == (0, 0x84):
            return bytes((self.mode, 0))
        return self._exchange(command)

    def _exchange(self, command: Command) -> bytes:
        cat, op, payload = command.category, command.operation, command.payload
        if (cat, op) in self.fail_getters:
            raise DeviceStatusError(3)
        if (cat, op) == (0, 0x84):
            return bytes((self.mode, 0))
        if (cat, op) == (15, 0x84):
            return self.state[(15, 0x84, payload[1])]
        if (cat, op) == (15, 0x82):
            return self.state[(15, 0x82, payload[1])]
        if (cat, op) in self.state:
            return self.state[(cat, op)]
        # Setters
        self.writes.append((cat, op, payload))
        if (cat, op) in self.mismatch_setters:
            return payload  # Accept wire ACK without mutating state -> triggers readback mismatch
        setter_map = {
            (7, 0x03): (7, 0x83),
            (7, 0x01): (7, 0x81),
            (7, 0x14): (7, 0x94),
            (7, 0x02): (7, 0x82),
            (7, 0x13): (7, 0x93),
            (2, 0x30): (2, 0xB0),
            (2, 0x16): (2, 0x96),
            (2, 0x17): (2, 0x97),
            (2, 0x22): (2, 0xA2),
            (2, 0x23): (2, 0xA3),
            (0x15, 0x00): (0x15, 0x80),
            (0x15, 0x08): (0x15, 0x88),
            (0x0B, 0x03): (0x0B, 0x83),
            (0x0B, 0x0B): (0x0B, 0x8B),
        }
        if (cat, op) == (2, 0x17):
            self.state[(2, 0x97)] = payload[:2]
            return payload[:2]
        if (cat, op) == (15, 0x04):
            self.state[(15, 0x84, payload[1])] = payload
            return payload
        if (cat, op) == (15, 0x02):
            padded = payload + bytes(max(0, 80 - len(payload)))
            self.state[(15, 0x82, payload[1])] = padded
            return payload
        if (cat, op) in setter_map:
            self.state[setter_map[(cat, op)]] = payload
            return payload
        raise ProtocolError(f'Unexpected command ({cat:#x}, {op:#x})')


# ---- V2 battery curve & V3 Chroma effects --------------------------------------------------------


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
        wheel_mode='smart_reel',
        smart_reel_auto=True,
        smart_reel_level=4,
        scroll_stage='smooth_scroll',
        scroll_acceleration=True,
        scroll_accel_level=3,
        scroll_browsing_mode=True,
        smart_tracking=False,
        lift_off_distance='asymmetric_1_3',
    ))
    assert doc['status'] == 'applied-readback-verified'
    updated = read_extras(io)
    assert updated['wheel_mode'] == 'smart_reel'
    assert updated['smart_reel_auto'] is True
    assert updated['smart_reel_level'] == 4
    assert updated['scroll_stage']['name'] == 'smooth_scroll'
    assert updated['scroll_acceleration'] is True
    assert updated['scroll_accel_level'] == 3
    assert updated['scroll_browsing_mode'] is True
    assert updated['smart_tracking'] is False
    assert updated['lift_off_distance']['distance'] == 'asymmetric_1_3'
    assert updated['lift_off_distance']['asymmetric'] is True

    # Unchanged draft skips all writes.
    writes_before = len(io.writes)
    assert ExtrasTransaction(io, tmp_path / 'noop.json', io.serial, mode=3).apply(
        ExtrasDraft(wheel_mode='smart_reel', lift_off_distance='asymmetric_1_3'))['status'] == 'unchanged'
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
    assert read_extras(io)['lift_off_distance']['distance'] == 'asymmetric_1_3'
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
    assert partial['smart_tracking'] is False


def test_protocol_variable_length_chroma_and_smart_reel_replies():
    from gillete.protocol import checksum
    for cat, op, reply_payload in (
        (15, 0x80, bytes((1, 0, 0, 0, 0, 4, 0, 0, 0, 0))),
        (15, 0x82, bytes((1, 1, 1, 0, 0, 1, 0x00, 0xFF, 0x00))),
        (2, 0x97, bytes((1, 1))),
    ):
        cmd = Command(cat, op, bytes((1,)) + bytes(79))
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
    v3_snap = Snapshot(0xE8, V3, 'SN-1', 1, (1,), 1, set(), {}, {}, {})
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

    # restore_setting handles (0x15, 0x00, 0x80) recovery journals.
    journal = tmp_path / 'setting-scroll.json'
    doc = {'version': 1, 'kind': 'device-setting', 'product': 0xE8, 'serial': 'SN-TEST-0001',
           'category': 0x15, 'setter': 0x00, 'getter': 0x80,
           'query': '0100', 'before': '0101', 'after': '0105', 'status': 'prepared'}
    restored = restore_setting(io, journal, doc)
    assert restored['status'] == 'restored-readback-verified'
    assert io.state[(0x15, 0x80)] == bytes((1, 1))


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
    assert decode(V3, '00', raw_b4, side_plate='2-button').controls == frozenset({'side_1'})
    assert decode(V3, '00', raw_b5, side_plate='2-button').controls == frozenset({'side_2'})
    assert decode_wired(V3, '00', raw_b4, side_plate='2-button').controls == frozenset({'side_1'})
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

    class FakeSession:
        def __init__(self):
            self.ready = True
            self.sleeping = False
            self.side_plate = '2-button'
            self.device = SimpleNamespace(model=V3, product_id=0xE8, usb_path='1-1', transport='wireless')
            self.engine = None
            self.battery = None

        async def read_power(self):
            return read_power(io)

        async def apply_power(self, draft, *, polling=None):
            return controls.apply_power(draft)

        async def read_extras(self):
            return read_extras(io)

        async def apply_extras(self, draft):
            return controls.apply_extras(draft)

    daemon.sessions[V3] = FakeSession()
    assert daemon.status()['devices'][V3]['side_plate'] == '2-button'

    power_res = asyncio.run(daemon.settings_command('power-apply', V3, {
        'chroma_effect': 'static', 'chroma_color': '#22cc88',
    }))
    assert power_res['chroma_effects']['logo']['colors'] == ['#22cc88']

    extras_res = asyncio.run(daemon.settings_command('extras-apply', V3, {
        'wheel_mode': 'free_spin', 'scroll_stage': 'distinct', 'lift_off_distance': 'low',
    }))
    assert extras_res['wheel_mode'] == 'free_spin'
    assert extras_res['scroll_stage']['name'] == 'distinct'
    assert extras_res['lift_off_distance']['distance'] == 'low'

    with pytest.raises(ValueError, match='Invalid scroll'):
        asyncio.run(daemon.settings_command('extras-apply', V3, {'bogus': 1}))

    print_power_report({V3: power_res}, MODEL_NAMES)
    print_extras_report({V3: extras_res}, MODEL_NAMES)
    out = capsys.readouterr().out
    assert 'RGB effects:' in out and '#22cc88' in out
    assert 'HyperScroll preset: distinct' in out and 'Lift-off distance:  low' in out


# ---- GUI: ActionDialog, PowerCard, HardwareExtrasCard, MouseTab side plate -----------------------


def test_tier3_gui_widgets_and_side_plate_status(app, tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'cfg'))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))

    store = ProfileStore(tmp_path / 'profiles.json')
    cfg = Configuration()
    store.save(cfg, expected_revision=cfg.revision)

    # 1. ActionDialog exposes HyperScroll preset actions for software mode, hides them for standalone.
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
        assert '2-button' in window.mice[V3].side_plate_line.text()
        status_doc['devices'][V3]['side_plate'] = 'none'
        window.service_status(status_doc)
        assert 'detached' in window.mice[V3].side_plate_line.text()

        # 3. PowerCard V2 battery curve and V3 Chroma effects.
        v2_power = window.mice[V2].power_card
        sent = []
        v2_power.send = lambda cmd, settings=None, msg='': sent.append((cmd, settings))
        v2_power.show_view({'product': 0xB4, 'idle_sleep_seconds': 60, 'low_power_percent': 30,
                            'battery_curve': 'nimh'})
        assert v2_power.battery_curve.currentData() == 'nimh'
        v2_power.battery_curve.setCurrentIndex(v2_power.battery_curve.findData('lithium'))
        v2_power.apply_current()
        # Only modified fields are sent.
        assert sent[-1] == ('power-apply', {'battery_curve': 'lithium'})

        v3_power = window.mice[V3].power_card
        v3_sent = []
        v3_power.send = lambda cmd, settings=None, msg='': v3_sent.append((cmd, settings))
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
        v3_extras.send = lambda cmd, settings=None, msg='': ex_sent.append((cmd, settings))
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
        v3_extras.wheel_mode.setCurrentIndex(v3_extras.wheel_mode.findData('smart_reel'))
        v3_extras.lift_off.setCurrentIndex(v3_extras.lift_off.findData('low'))
        v3_extras.apply_current()
        assert ex_sent[-1] == ('extras-apply', {
            'wheel_mode': 'smart_reel',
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
        window.service.shutdown_ui()
        window.close()
        shiboken6.delete(window)
