"""Defects found in reviews whose cause crossed modules: one test each, so they stay fixed."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess

from evdev import ecodes
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
import pytest

from gillete import inotify_watch, journals
from gillete.device_controls import Controls
from gillete.device_prefs import DevicePreferences
from gillete.gui_presets import KeyCaptureButton, qt_event_to_chord
from gillete.mouse_snapshot import Snapshot
from gillete.hyprland_ipc import query_socket
from gillete.inotify_watch import DirectoryWatch
from gillete.journals import prune
from gillete.macro_library import MacroLibrary
from gillete.model import Action, ConfigurationError, MODELS, sequence, validate_url
from gillete.notifications import Notifier
from gillete.power_controls import PowerTransaction, encode_brightness_byte, max_battery_preset
from gillete.power_reads import decode_chroma_brightness, read_power
from gillete.profiles import ProfileStore
from gillete.protocol import Command, ProtocolError, checksum
from gillete.service import Daemon
from gillete.settings import SettingsTransaction
from gillete.stored_actions import decode as decode_stored
from session_helpers import FakeSession, idle_mouse


V2, V3 = MODELS


def test_p0_smart_reel_set_variable_length_reply_decodes_cleanly():
    cmd = Command(2, 0x17, bytes((1, 1)) + bytes(78))
    reply = bytearray(90)
    reply[0], reply[1], reply[5], reply[6], reply[7] = 2, 0x1F, 2, 2, 0x17
    reply[8:10] = bytes((1, 1))
    reply[88] = checksum(reply)
    assert cmd.decode(bytes(reply)) == bytes((1, 1))


def test_v3_brightness_exact_roundtrip_and_backlight_zone5_dimming(tmp_path):
    # Every percentage 0..100 roundtrips cleanly without +1% drift or spurious flash writes.
    for pct in range(101):
        raw = encode_brightness_byte(pct)
        decoded = decode_chroma_brightness(bytes((1, 4, raw)))['percent']
        assert decoded == pct, f'{pct}% -> raw={raw} -> {decoded}%'

    # Max-battery preset zeroes all three V3 zones including zone 5 (12-button side keypad backlight).
    from fake_hardware import FakeHardwareIO
    io = FakeHardwareIO(0xE8, mode=3)
    assert read_power(io)['chroma_brightness']['backlight']['percent'] == 34
    doc = PowerTransaction(io, tmp_path / 'maxbat.json', io.serial, mode=3).apply(max_battery_preset(0xE8))
    assert doc['status'] == 'applied-readback-verified'
    after = read_power(io)
    assert after['chroma_brightness']['scroll_wheel']['percent'] == 0
    assert after['chroma_brightness']['logo']['percent'] == 0
    assert after['chroma_brightness']['backlight']['percent'] == 0


def test_wired_v3_write_gates_in_settings_and_controls(tmp_path):
    from fake_hardware import FakeHardwareIO
    io = FakeHardwareIO(0xE7, mode=3)
    snap = Snapshot(0xE7, V3, io.serial, 1, (1,), 1, set(), {}, {}, {})
    controls = Controls(io, snap, tmp_path)
    with pytest.raises(ProtocolError, match='Wired'):
        controls.dpi('up')
    with pytest.raises(ProtocolError, match='Wired'):
        controls.native('wheel_mode_cycle')
    tx = SettingsTransaction(io, tmp_path / 'wired.json', io.serial, 1, mode=3)
    with pytest.raises(ProtocolError, match='Wired'):
        tx.guard()


def test_journals_prune_cleans_sibling_and_orphan_lock_files(tmp_path, monkeypatch):
    for i in range(4):
        j = tmp_path / f'power-{i}.json'
        j.write_text(json.dumps({'version': 1, 'kind': 'device-power', 'owner': 'service',
                                 'status': 'applied-readback-verified'}))
        j.with_suffix('.lock').write_text('')
        os.utime(j, (1000 + i, 1000 + i))
    receipt = tmp_path / '20260101T000000Z-1.json'  # The editor's: not even read.
    receipt.symlink_to('power-0.json')
    monkeypatch.setattr(journals, 'read', lambda path, read=journals.read: read(path) if path != receipt else pytest.fail('read'))
    orphan = tmp_path / 'orphan.lock'
    orphan.write_text('')
    os.utime(orphan, (1000, 1000))
    fresh = tmp_path / 'fresh.lock'  # Of a change to the other mouse that is about to write its journal.
    fresh.write_text('')
    removed = prune(tmp_path, 'device-power', keep=2)
    assert len(removed) == 2
    assert not (tmp_path / 'power-0.lock').exists()
    assert not (tmp_path / 'power-1.lock').exists()
    assert (tmp_path / 'power-2.lock').exists()
    assert not orphan.exists() and fresh.exists()


def test_stored_actions_decodes_dpi_cycle_and_macro_library_long_duplicate(tmp_path):
    assert decode_stored(bytes.fromhex('06010600000000'), V2) == Action('dpi', target='cycle_up')
    assert decode_stored(bytes.fromhex('06010700000000'), V3) == Action('dpi', target='cycle_down')

    lib = MacroLibrary(tmp_path / 'macros.json')
    long_name = 'A' * 256
    entry = lib.add(long_name, sequence(('KEY_A',)))
    dup = lib.duplicate(entry.id)
    assert len(dup.name) <= 256 and dup.name.endswith(' copy')
    dup2 = lib.duplicate(entry.id)
    assert len(dup2.name) <= 256 and dup2.name.endswith(' copy 2')

    with pytest.raises(ConfigurationError):
        validate_url('https://example.com/\x7fbad')


def test_key_capture_tab_and_numpad_keys(app):
    btn = KeyCaptureButton()
    captured = []
    btn.captured.connect(captured.append)

    btn.setChecked(True)
    assert btn.focusNextPrevChild(True) is False
    tab_ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Tab, Qt.KeyboardModifier.ControlModifier)
    assert btn.event(tab_ev) is True
    assert captured[-1] == 'Ctrl+Tab'
    assert not btn.isChecked()

    kp_mul = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Asterisk, Qt.KeyboardModifier.KeypadModifier)
    assert qt_event_to_chord(kp_mul) == ('KEY_KPASTERISK',)
    kp_5 = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_5, Qt.KeyboardModifier.KeypadModifier)
    assert qt_event_to_chord(kp_5) == ('KEY_KP5',)


def test_a_captured_letter_is_the_key_that_was_pressed_whatever_the_layout_prints_on_it():
    def chord(key, scan_code, modifiers=Qt.KeyboardModifier.ControlModifier):
        return qt_event_to_chord(QKeyEvent(QEvent.Type.KeyPress, key, modifiers, scan_code, 0, 0))
    wayland = 8  # Added to the number of the kernel.
    assert chord(Qt.Key.Key_Z, ecodes.KEY_Y + wayland) == ('KEY_LEFTCTRL', 'KEY_Y')  # German: plays as Ctrl+Z there.
    assert chord(Qt.Key.Key_Odiaeresis, ecodes.KEY_SEMICOLON + wayland) == ('KEY_LEFTCTRL', 'KEY_SEMICOLON')
    assert chord(Qt.Key.Key_Less, ecodes.KEY_102ND + wayland) == ('KEY_LEFTCTRL', 'KEY_102ND')
    assert chord(Qt.Key.Key_Z, 0) == ('KEY_LEFTCTRL', 'KEY_Z')  # Not told which key it was.
    assert chord(Qt.Key.Key_Home, ecodes.KEY_KP7 + wayland, Qt.KeyboardModifier.KeypadModifier) == ('KEY_HOME',)  # No Num Lock.
    assert chord(Qt.Key.Key_F5, ecodes.KEY_F5 + wayland) == ('KEY_LEFTCTRL', 'KEY_F5')


def test_hyprland_ipc_socket_and_inotify_watch(tmp_path):
    sock_path = tmp_path / '.socket.sock'

    async def run_ipc():
        async def handle(reader, writer):
            req = await reader.read(1024)
            assert req == b'j/activewindow'
            writer.write(b'{"address":"0x1","class":"test","title":"ok"}')
            await writer.drain()
            writer.close()
            await writer.wait_closed()
        server = await asyncio.start_unix_server(handle, str(sock_path))
        try:
            reply = await query_socket(sock_path, 'j/activewindow')
            assert json.loads(reply)['class'] == 'test'
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(run_ipc())

    target = tmp_path / 'profiles.json'

    async def run_inotify():
        hit = asyncio.Event()
        watch = DirectoryWatch(target, hit.set)
        assert watch.start() is True
        try:
            tmp_file = tmp_path / 'profiles.tmp'
            tmp_file.write_text('{}')
            os.replace(tmp_file, target)
            await asyncio.wait_for(hit.wait(), 15)
        finally:
            watch.stop()

    async def run_replaced_directory():
        hit, directory = asyncio.Event(), tmp_path / 'config'
        directory.mkdir()
        watch = DirectoryWatch(directory / 'profiles.json', hit.set)
        assert watch.start() is True
        try:
            directory.rename(tmp_path / 'old')  # As a configuration manager swaps a directory.
            directory.mkdir()
            await asyncio.wait_for(hit.wait(), 15)
            assert not watch.active and watch.start() is True
            hit.clear()
            (directory / 'profiles.json').write_text('{}')
            await asyncio.wait_for(hit.wait(), 15)
            assert watch.active
        finally:
            watch.stop()

    async def run_linked_file():
        hit, real, elsewhere, link = asyncio.Event(), tmp_path / 'dotfiles', tmp_path / 'other', tmp_path / 'linked'
        for directory in (real, elsewhere, link):
            directory.mkdir()
            if directory is not link:
                (directory / 'profiles.json').write_text('{}')
        (link / 'profiles.json').symlink_to(real / 'profiles.json')
        watch = DirectoryWatch(link / 'profiles.json', hit.set)
        assert watch.start() is True
        try:
            (real / 'profiles.json').write_text('{"edited": "where it really is"}')
            await asyncio.wait_for(hit.wait(), 15)
            assert watch.active
            hit.clear()
            (tmp_path / 'new link').symlink_to(elsewhere / 'profiles.json')
            os.replace(tmp_path / 'new link', link / 'profiles.json')
            await asyncio.wait_for(hit.wait(), 15)
            assert not watch.active and watch.start() is True  # It follows the link to its new target.
            hit.clear()
            (elsewhere / 'profiles.json').write_text('{"edited": "at the new target"}')
            await asyncio.wait_for(hit.wait(), 15)
        finally:
            watch.stop()

    asyncio.run(run_inotify())
    asyncio.run(run_replaced_directory())
    asyncio.run(run_linked_file())


def test_notifier_replace_ids_and_battery_hysteresis():
    sent = []
    next_id = [100]

    def fake_send(summary, body, *, replaces_id=0, timeout_ms=0, urgency=1, icon=''):
        nid = replaces_id or next_id[0]
        if not replaces_id:
            next_id[0] += 1
        sent.append((summary, body, replaces_id, urgency))
        return nid

    async def run_osd():
        enabled = [True]
        osd = Notifier(enabled=lambda: enabled[0], sender=fake_send)
        osd.notify_dpi(V3, (800, 800))
        await asyncio.gather(*list(osd._tasks))
        osd.notify_dpi(V3, (1600, 1600))
        await asyncio.gather(*list(osd._tasks))
        assert len(sent) == 2
        assert sent[0][2] == 0 and sent[1][2] == 100  # second toast replaces first in place

        # Battery hysteresis: alerts once at <=20%, once at <=5%, silent in between, resets >=25%.
        sent.clear()
        osd.check_battery(V3, 20)
        osd.check_battery(V3, 18)
        await asyncio.gather(*list(osd._tasks))
        assert len(sent) == 1 and sent[0][3] == 1
        osd.check_battery(V3, 5)
        osd.check_battery(V3, 4)
        await asyncio.gather(*list(osd._tasks))
        assert len(sent) == 2 and sent[1][3] == 2
        osd.check_battery(V3, 30)  # recharged -> resets state
        osd.check_battery(V3, 19)
        await asyncio.gather(*list(osd._tasks))
        assert len(sent) == 3

        enabled[0] = False
        osd.notify_hypershift_toggle(V3, True)
        assert not osd._tasks
        await osd.close()

    asyncio.run(run_osd())


def test_daemon_supervisor_idle_when_suspended_and_power_apply_polling_validation(tmp_path):
    store = ProfileStore(tmp_path / 'profiles.json')
    daemon = Daemon(store)
    daemon.sleep.suspended = True
    assert daemon.supervisor.idle() is True
    daemon.sleep.suspended = False
    daemon.seat.active = False
    assert daemon.supervisor.idle() is True

    # Preferences persist notifications=False and default True.
    prefs = DevicePreferences(tmp_path / 'devices.json')
    assert prefs.notifications() is True
    assert prefs.set_notifications(False) is True
    prefs.save()
    reloaded = DevicePreferences(tmp_path / 'devices.json')
    assert reloaded.notifications() is False

    # Invalid polling value fails BEFORE mutating hardware.
    from fake_hardware import FakeHardwareIO
    io = FakeHardwareIO(0xE8, mode=3)
    snap = Snapshot(0xE8, V3, io.serial, 1, (1,), 1, set(), {}, {}, {})
    controls = Controls(io, snap, tmp_path)
    applied = []

    class Session(FakeSession):
        async def read_power(self):
            return read_power(io)

        async def apply_power(self, draft, *, polling=None):
            applied.append((draft, polling))
            return controls.apply_power(draft)

    daemon.supervisor.sessions[V3] = Session(idle_mouse(V3), ready=True)
    with pytest.raises(ValueError, match='Polling rate'):
        asyncio.run(daemon.settings.handlers['power-apply'](V3, {'idle_sleep_seconds': 120, 'polling': 250}))
    assert applied == []


def test_v2_power_card_hides_battery_curve_when_firmware_omits_it(tmp_path, monkeypatch):
    """Live Naga V2 HyperSpeed (0x00B4) firmware returns status 5 for 07:94; hide unsupported control."""
    import os
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'cfg'))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    monkeypatch.setenv('XDG_CACHE_HOME', str(tmp_path / 'cache'))
    from PySide6.QtWidgets import QApplication
    from gillete.gui_a import LayoutAWindow
    from gillete.profiles import Configuration, ProfileStore
    from gui_helpers import close

    app = QApplication.instance() or QApplication([])
    store = ProfileStore(tmp_path / 'profiles.json')
    cfg = Configuration()
    store.save(cfg, expected_revision=cfg.revision)
    window = LayoutAWindow(store)
    try:
        window.service.timer.stop()
        v2_power = window.mice[V2].power_card
        v2_power.show_view({'product': 0xB4, 'idle_sleep_seconds': 60, 'low_power_percent': 30,
                            'unsupported': {'battery_curve': 'status 5'}})
        assert not v2_power.battery_curve.isVisibleTo(v2_power.controls_box)
        assert not v2_power.battery_curve_label.isVisibleTo(v2_power.controls_box)
        assert 'battery_curve' not in v2_power.baseline

        v2_power.show_view({'product': 0xB4, 'idle_sleep_seconds': 60, 'low_power_percent': 30,
                            'battery_curve': 'lithium'})
        assert v2_power.battery_curve.isVisibleTo(v2_power.controls_box)
        assert v2_power.battery_curve_label.isVisibleTo(v2_power.controls_box)
        assert v2_power.baseline['battery_curve'] == 'lithium'
    finally:
        close(window)
        app.processEvents()


def test_watching_the_settings_folder_starts_no_other_program(tmp_path, monkeypatch):
    """Looking the C library up by name runs ldconfig, on the loop that handles the mice."""
    started = []

    def refuse(*args, **_kwargs):
        started.append(args)
        raise OSError('Nothing may be started here')
    monkeypatch.setattr(subprocess, 'Popen', refuse)
    inotify_watch._load_libc.cache_clear()

    async def check():
        watch = DirectoryWatch(tmp_path / 'profiles.json', lambda: None)
        assert watch.start()
        watch.stop()
    asyncio.run(check())
    assert not started
