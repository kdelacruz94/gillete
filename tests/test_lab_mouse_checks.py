"""The two hands-on lab tools that write to a mouse, run against simulated ones.

Whatever happens in between, both must leave the mouse exactly as they found it.
"""
import asyncio
import json
import os
import signal
import socket
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from evdev import ecodes

from gillete import hardware
from gillete.bindings import Location
from gillete.lab import guided_test, settings_check
from gillete.model import MODELS
from gillete.mouse_snapshot import Snapshot
from gillete.protocol import ProtocolError
from mouse_helpers import RegisterMouse as SettingsMouse
from session_helpers import idle_mouse


# --- settings_check -------------------------------------------------------------------------------

class Pad:
    """The test window's process: `answer` writes what the user did in it, `opens` is whether it shows up."""

    def __init__(self, directory, answer=None, opens=True, stays=False):
        self.directory, self.answer, self.opens, self.stays = directory, answer, opens, stays
        self.returncode, self.terminated = None, False

    async def spawn(self, *command, **_):
        assert command[1:4] == ('-m', 'gillete.lab.settings_check', 'pad')
        if self.opens:
            (self.directory / 'pad-ready.json').write_text('{"version": 1}')
        else:
            self.returncode = 1
        return self

    async def wait(self):
        if self.stays and not self.terminated:
            await asyncio.Event().wait()
        if self.answer is not None and self.returncode is None:
            self.answer()
        self.returncode = 0 if self.returncode is None else self.returncode
        return self.returncode

    def terminate(self):
        self.terminated, self.returncode = True, -signal.SIGTERM


class Check:
    """One prepared settings check on a simulated V2."""

    def __init__(self, tmp_path, monkeypatch):
        self.mouse, self.directory = SettingsMouse(), tmp_path / 'check'
        self.original = dict(self.mouse.values)
        self.records = {Location(1, 0x40, 0): b'\1\x40\0' + bytes(7)}
        self.device = idle_mouse(MODELS[0])
        self.failures, self.settings_seen = [], []
        monkeypatch.setattr(settings_check, 'discover', lambda: [self.device, idle_mouse(MODELS[1])])
        monkeypatch.setattr(settings_check, 'inspect', self.inspect)
        monkeypatch.setattr(hardware, 'transport', lambda _: nullcontext(self.mouse))
        self.monkeypatch = monkeypatch
        settings_check.prepare(0xB4, self.directory)

    def inspect(self, device, bank=None):
        assert device is self.device
        if self.failures:
            raise self.failures.pop()
        self.settings_seen.append(dict(self.mouse.values))
        return Snapshot(0xB4, MODELS[0], self.mouse.serial, 1, (1,), 1, {0x40}, dict(self.records),
                        {name: value.hex() for name, value in self.mouse.values.items()})

    def run(self, pad, seconds=30):
        self.monkeypatch.setattr(settings_check.asyncio, 'create_subprocess_exec', pad.spawn)
        asyncio.run(settings_check.run(self.directory, seconds))

    def says_power_cycled(self):
        (self.directory / 'action.json').write_text('{"version": 1, "action": "power-cycled"}')

    def result(self):
        return json.loads((self.directory / 'result.json').read_text())


@pytest.fixture
def check(tmp_path, monkeypatch):
    return Check(tmp_path, monkeypatch)


def test_preparing_reads_the_mouse_and_never_writes(tmp_path, monkeypatch, capsys):
    check = Check(tmp_path, monkeypatch)
    out = capsys.readouterr().out
    assert 'read only' in out and 'Polling: 1000 Hz → 500 Hz' in out
    assert not check.mouse.writes and check.mouse.values == check.original
    assert (check.directory / 'prepared.json').stat().st_mode & 0o077 == 0
    with pytest.raises(ValueError, match='Choose a new'):
        settings_check.prepare(0xB4, check.directory)


def test_settings_that_survive_a_power_cycle_are_verified_then_restored(check, capsys):
    check.failures = [ProtocolError('Mouse is still waking up')]  # The first look at it is retried.
    check.run(Pad(check.directory, check.says_power_cycled))
    assert check.result() == {'version': 1, 'power_cycle_verified': True, 'original_settings_restored': True,
                              'normal_mode_verified': True, 'saved_bindings_unchanged': 1}
    before, during, after = check.settings_seen[-3:]
    assert during['dpi'][1:5] == bytes.fromhex('076c076c') and during['polling'] == b'\2'
    assert before == after == check.mouse.values == check.original
    assert json.loads((check.directory / 'settings.json').read_text())['status'] == 'restored-readback-verified'
    out = capsys.readouterr().out
    assert out.index('READY') < out.index('VERIFIED') < out.index('RESTORED')
    with pytest.raises(ValueError, match='already started'):
        check.run(Pad(check.directory))


def test_closing_the_window_restores_without_claiming_a_power_cycle(check):
    check.run(Pad(check.directory))
    assert check.result()['power_cycle_verified'] is False
    assert check.mouse.writes and check.mouse.values == check.original


@pytest.mark.parametrize('ending', ['the window never opens', 'the settings were lost', 'the bindings differ',
                                    'the time runs out'])
def test_a_check_that_goes_wrong_still_restores_the_mouse(check, ending):
    if ending == 'the window never opens':
        with pytest.raises(RuntimeError, match='exited before becoming ready'):
            check.run(Pad(check.directory, opens=False))
    elif ending == 'the settings were lost':
        def lost():
            check.mouse.values['polling'] = check.original['polling']
            check.says_power_cycled()
        with pytest.raises(ProtocolError, match='did not match after'):
            check.run(Pad(check.directory, lost))
    elif ending == 'the bindings differ':
        def changed():
            check.records[Location(1, 0x40, 0)] = b'\1\x40\1' + bytes(7)
            check.says_power_cycled()
        with pytest.raises(ProtocolError, match='retain recovery journal'):
            check.run(Pad(check.directory, changed))
        assert not (check.directory / 'result.json').exists()
    else:
        pad = Pad(check.directory, stays=True)
        check.run(pad, seconds=.05)
        assert pad.terminated and check.result()['power_cycle_verified'] is False
    assert check.mouse.values == check.original


def test_nothing_is_written_to_a_mouse_that_changed_since_the_preparation(check):
    check.records[Location(1, 0x40, 0)] = b'\1\x40\1' + bytes(7)
    with pytest.raises(ProtocolError, match='prepare again'):
        check.run(Pad(check.directory))
    assert not check.mouse.writes and not (check.directory / 'settings.json').exists()


def test_a_mouse_that_stays_silent_is_reported_after_six_looks(check, monkeypatch):
    pauses = []
    async def sleep(seconds): pauses.append(seconds)
    monkeypatch.setattr(settings_check.asyncio, 'sleep', sleep)
    check.failures = [OSError('No answer')] * 6
    with pytest.raises(OSError, match='No answer'):
        asyncio.run(settings_check.inspect_awake(check.device, 1))
    assert pauses == [.5] * 5 and not check.failures


def test_the_test_window_records_that_the_mouse_was_power_cycled(check, app, monkeypatch):
    from PySide6 import QtWidgets
    from PySide6.QtCore import QTimer

    def click():
        window = next(w for w in app.topLevelWidgets() if w.windowTitle().startswith('Gillete settings check'))
        assert 'Polling: 500 Hz' in window.findChild(QtWidgets.QLabel).text()
        assert (check.directory / 'pad-ready.json').exists()
        window.findChildren(QtWidgets.QPushButton)[0].click()
    QTimer.singleShot(50, click)
    with monkeypatch.context() as patch:
        patch.setattr(QtWidgets, 'QApplication', lambda _: app)
        assert settings_check.pad(check.directory, 30) == 0
    assert json.loads((check.directory / 'action.json').read_text())['action'] == 'power-cycled'


def test_the_mouse_to_check_must_be_unambiguous(monkeypatch):
    for devices in ([], [idle_mouse(MODELS[0]), idle_mouse(MODELS[0])]):
        monkeypatch.setattr(settings_check, 'discover', lambda found=devices: found)
        with pytest.raises(ProtocolError, match='exactly one'):
            settings_check.connected(0xB4)


@pytest.mark.parametrize('arguments, message', [
    (['prepare'], '--product is required'), (['run', '--seconds', '5'], '30..300'), (['prepare', '--product', 'e7'], 'invalid choice')])
def test_settings_check_refuses_incomplete_arguments(tmp_path, monkeypatch, capsys, arguments, message):
    monkeypatch.setattr('sys.argv', ['settings_check', *arguments, '--directory', str(tmp_path / 'new')])
    with pytest.raises(SystemExit):
        settings_check.main()
    assert message in capsys.readouterr().err


# --- guided_test ----------------------------------------------------------------------------------

SIDE_12 = 0x4B
TRIGGERS = {0xE8: 0x39, 0xB4: 0x0B}


class BindingMouse:
    """One onboard slot (bank 1) that the active view (bank 0) mirrors."""

    def __init__(self, product, mirrored=True):
        self.product, self.mirrored = product, mirrored
        count = 33 if product == 0xE8 else 21
        controls = [SIDE_12, TRIGGERS[product], *range(0x80, 0x80 + count - 2)]
        self.inventory = bytes((count, *controls))
        self.stored = {(control, layer): bytes((2, 2, 0, 4 + layer, 0, 0, 0)) for control in controls for layer in (0, 1)}
        self.stored[TRIGGERS[product], 0] = bytes.fromhex('0c010100000000')
        self.active = dict(self.stored)
        self.writes = []

    def __enter__(self): return self
    def __exit__(self, *_): return None
    def device_serial(self): return 'guided-test'
    def require_normal_mode(self): return None

    def execute(self, command):
        assert (command.category, command.operation, len(command.payload)) == (2, 0x84, len(self.inventory))
        return self.inventory

    def read_binding(self, bank, control, layer):
        return (self.stored if bank else self.active)[control, layer]

    def write_binding(self, bank, control, layer, function):
        assert bank == 1
        self.writes.append((control, layer))
        self.stored[control, layer] = function
        if self.mirrored:
            self.active[control, layer] = function


class Keyboard:
    """The V3's keyboard node: every read hands over the next batch of events."""

    def __init__(self, batches):
        self.batches, self.closed = batches, False
        self.reader, writer = os.pipe()
        os.write(writer, b'x')  # Always ready to be read.
        os.close(writer)

    def fileno(self): return self.reader
    def capabilities(self): return {ecodes.EV_KEY: [ecodes.KEY_F24]}

    def read(self):
        return [SimpleNamespace(type=kind, code=code, value=value) for kind, code, value in (self.batches.pop(0) if self.batches else [])]

    def close(self):
        self.closed = True
        os.close(self.reader)


def key(code, value):
    return ecodes.EV_KEY, code, value


class Guided:
    """Runs guided_test on a V3 whose keyboard sends `batches`, and keeps the mouse it ran on."""

    def __init__(self, journal, monkeypatch):
        self.journal, self.monkeypatch = journal, monkeypatch
        self.mouse, self.original = BindingMouse(0xE8), {}

    def __call__(self, batches, *arguments, mouse=None):
        mouse, monkeypatch = mouse or BindingMouse(0xE8), self.monkeypatch
        keyboard = Keyboard(list(batches))
        device = idle_mouse(MODELS[1], interfaces=[{'kind': 'hidraw', 'number': '00', 'path': '/dev/hidraw-other'},
                                                   {'kind': 'hidraw', 'number': '03', 'path': '/dev/hidraw-config'},
                                                   {'kind': 'input', 'number': '01', 'path': '/dev/input/event-keys'}])
        self.mouse, self.original = mouse, dict(mouse.stored)
        monkeypatch.setattr(guided_test, 'discover', lambda: [device])
        monkeypatch.setattr(guided_test, 'InputDevice', lambda _: keyboard)
        monkeypatch.setattr(guided_test, 'BindingHID', lambda *opened: {('/dev/hidraw-config', 0xE8): mouse}[opened])
        monkeypatch.setattr('sys.argv', ['guided_test', '--journal', str(self.journal), *arguments])
        before = signal.getsignal(signal.SIGTERM)
        try:
            guided_test.main()
        finally:
            assert signal.getsignal(signal.SIGTERM) is before and keyboard.closed
            assert mouse.stored == self.original


@pytest.fixture
def guided(tmp_path, monkeypatch):
    return Guided(tmp_path / 'journal.json', monkeypatch)


def test_a_physical_press_and_release_passes_and_the_button_is_restored(guided, capsys):
    guided([[key(ecodes.KEY_F24, 1)], [key(ecodes.KEY_F24, 0)]])
    out = capsys.readouterr().out
    assert 'physical press/release passed' in out and 'RESTORED' in out
    assert guided.mouse.writes == [(SIDE_12, 0)] * 2 and guided.mouse.active == guided.original
    assert json.loads(guided.journal.read_text())['status'] == 'restored-readback-verified'


def test_the_standalone_test_needs_both_layers(guided, capsys):
    events = [[key(ecodes.KEY_F24, 1), key(ecodes.KEY_F24, 0)], [key(ecodes.KEY_F23, 1), key(ecodes.KEY_F23, 0)]]
    guided(events, '--standalone')
    assert 'physical press/release passed' in capsys.readouterr().out
    assert {layer for _, layer in guided.mouse.writes} == {0, 1}


def test_a_button_nobody_presses_is_reported_as_unverified_and_restored(guided, capsys):
    guided([], '--seconds', '1')
    out = capsys.readouterr().out
    assert 'timed out; physical behavior unverified' in out and 'RESTORED' in out


def test_lost_input_or_a_wrong_mouse_view_restores_the_button(guided):
    with pytest.raises(ProtocolError, match='dropped'):
        guided([[(ecodes.EV_SYN, ecodes.SYN_DROPPED, 0)]])
    guided.journal.unlink()
    with pytest.raises(ProtocolError, match='active view did not'):
        guided([], mouse=BindingMouse(0xE8, mirrored=False))


def test_nothing_is_written_when_the_mouse_is_not_what_the_test_expects(guided):
    other = BindingMouse(0xE8)
    other.active[SIDE_12, 0] = bytes(7)
    with pytest.raises(ProtocolError, match='not mirrored'):
        guided([], mouse=other)
    assert not other.writes
    no_trigger = BindingMouse(0xE8)
    no_trigger.stored[TRIGGERS[0xE8], 0] = bytes(7)
    with pytest.raises(ProtocolError, match='HyperShift trigger'):
        guided([], '--standalone', mouse=no_trigger)
    short = BindingMouse(0xE8)
    short.inventory = short.inventory[:1] + short.inventory[1:2] * 33
    with pytest.raises(ProtocolError, match='inventory changed'):
        guided([], mouse=short)
    assert not no_trigger.writes and not short.writes and not guided.journal.exists()


def test_a_v2_is_watched_through_its_raw_keyboard_reports(tmp_path, monkeypatch, capsys):
    mouse = BindingMouse(0xB4)
    original = dict(mouse.stored)
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)  # One read is one report, as on hidraw.
    composite, boot = os.dup(ours.fileno()), os.open(os.devnull, os.O_RDONLY)
    # Report 1 carries modifiers and keys; report 3 is not a keyboard's and is skipped.
    for report in (b'\3' + bytes(15), b'\1\0\x73' + bytes(13), b'\1' + bytes(15)):
        theirs.send(report)
    paths = {'/dev/hidraw-one': (composite, 314), '/dev/hidraw-two': (boot, 61)}
    interfaces = [{'kind': 'hidraw', 'number': number, 'path': path} for number, path in
                  (('00', '/dev/hidraw-config'), ('01', '/dev/hidraw-one'), ('02', '/dev/hidraw-two'))]
    really_open, really_read = os.open, Path.read_bytes

    def descriptor(path):
        return bytes(paths[f'/dev/{path.parts[-3]}'][1]) if path.name == 'report_descriptor' else really_read(path)
    monkeypatch.setattr(guided_test, 'discover', lambda: [idle_mouse(MODELS[0], interfaces=interfaces)])
    monkeypatch.setattr(guided_test, 'BindingHID', lambda *_: mouse)
    monkeypatch.setattr(guided_test.select, 'select', lambda readers, *_: ([composite], [], []))
    monkeypatch.setattr(Path, 'read_bytes', descriptor)
    monkeypatch.setattr(os, 'open', lambda path, *rest, **more: paths[path][0] if path in paths else really_open(path, *rest, **more))
    monkeypatch.setattr('sys.argv', ['guided_test', '--product', '00b4', '--journal', str(tmp_path / 'journal.json')])
    try:
        guided_test.main()
    finally:
        ours.close()
        theirs.close()
    out = capsys.readouterr().out
    assert 'F24 key-up from physical V2 HID report' in out and 'physical press/release passed' in out
    assert mouse.stored == original
    for descriptor_number in (composite, boot):
        with pytest.raises(OSError, match='Bad file descriptor'):
            os.fstat(descriptor_number)
