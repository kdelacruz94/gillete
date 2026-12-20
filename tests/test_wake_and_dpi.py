"""Waking mice, reconnecting on input, and keeping the DPI (2026-12-10).

A wireless mouse that wakes sends input before its receiver answers queries.
The session now waits that out with the pointer moving, the daemon retries a
quiet mouse when it sends something instead of on a timer, a reconnect reuses
the last full read, and the DPI set through Gillete is put back on connect.
"""

import asyncio
import json
import os
import socket
import struct
from types import SimpleNamespace

import pytest

import gillete.device_session as sessions
from gillete import service
from gillete.activity import ActivityWatch
from gillete.device_controls import Controls
from gillete.device_prefs import DevicePreferences
from gillete.devices import Device
from gillete.model import MODELS
from gillete.profiles import ProfileStore
from gillete.protocol import DeviceStatusError, DeviceUnavailable, ProtocolError
from gillete.service import Daemon
from gillete.settings import SettingsDraft, Stages

from test_service import PRESS, RELEASE, fake_mouse, keys, keys_store, until, until_ready


V2 = MODELS[0]
MOTION = struct.pack('<BBbbhh', 0, 0, 0, 0, 5, 0)
DRIVER, NORMAL = b'\3\0', b'\0\0'


# ---- DPI on the mouse ---------------------------------------------------------------------------

def stages_raw(active, values):
    raw = bytearray(b'\1' + bytes((active, len(values))))
    for identifier, (x, y) in enumerate(values, 1):
        raw += bytes((identifier,)) + x.to_bytes(2, 'big') + y.to_bytes(2, 'big') + bytes(2)
    return bytes(raw.ljust(38, b'\0'))


def dpi_raw(x, y):
    return b'\1' + x.to_bytes(2, 'big') + y.to_bytes(2, 'big') + bytes(2)


class SettingsMouse:
    """A receiver mouse in driver mode that stores DPI, stages and polling."""
    GETTERS = {(4, 6): (4, 0x86), (4, 5): (4, 0x85), (0, 5): (0, 0x85)}

    def __init__(self, product=0xB4, active=1, dpi=(400, 400), values=((400, 400), (800, 800), (1800, 1800))):
        self.product = product
        self.values = {(4, 0x86): stages_raw(active, values), (4, 0x85): dpi_raw(*dpi),
                       (0, 0x85): b'\1', (0, 0x84): DRIVER}
        self.writes = []

    def device_serial(self):
        return 'test'

    def execute(self, command):
        if (command.category, command.operation) == (5, 0x84):
            return b'\1'
        return self.values[(command.category, command.operation)]

    def _exchange(self, command):
        self.writes.append((command.category, command.operation))
        self.values[self.GETTERS[(command.category, command.operation)]] = command.payload

    def dpi(self):
        raw = self.values[(4, 0x85)]
        return int.from_bytes(raw[1:3], 'big'), int.from_bytes(raw[3:5], 'big')

    def stages(self):
        return Stages.decode(self.values[(4, 0x86)], self.product)


def controls(mouse, tmp_path):
    return Controls(mouse, SimpleNamespace(serial='test', active=1), tmp_path)


def test_setting_a_dpi_a_stage_holds_selects_that_stage(tmp_path):
    mouse = SettingsMouse()
    assert controls(mouse, tmp_path).set_dpi((1800, 1800)) is True
    assert mouse.dpi() == (1800, 1800) and mouse.stages().active == 3
    assert mouse.stages().values == ((400, 400), (800, 800), (1800, 1800))


def test_setting_a_dpi_no_stage_holds_changes_only_the_current_dpi(tmp_path):
    mouse = SettingsMouse(active=2, dpi=(800, 800))
    assert controls(mouse, tmp_path).set_dpi((1600, 1600)) is True
    assert mouse.dpi() == (1600, 1600)
    assert mouse.stages().active == 2 and (4, 6) not in mouse.writes


def test_setting_the_dpi_the_mouse_already_has_writes_nothing(tmp_path):
    mouse = SettingsMouse(active=3, dpi=(1800, 1800))
    assert controls(mouse, tmp_path).set_dpi((1800, 1800)) is False
    assert mouse.writes == []


def test_a_dpi_button_reports_the_dpi_it_selected(tmp_path):
    mouse = SettingsMouse(active=2, dpi=(800, 800))
    assert controls(mouse, tmp_path).dpi('up') == (1800, 1800)
    assert mouse.dpi() == (1800, 1800)


def test_wired_dpi_writes_stay_refused(tmp_path):
    mouse = SettingsMouse(product=0xE7)
    with pytest.raises(ProtocolError, match='Wired'):
        controls(mouse, tmp_path).set_dpi((1800, 1800))
    assert mouse.writes == []


def test_a_settings_change_is_refused_when_the_mouse_changed_since_it_was_read(tmp_path):
    mouse = SettingsMouse()
    reviewed = controls(mouse, tmp_path).read_settings()
    mouse.values[(4, 0x85)] = dpi_raw(800, 800)  # The mouse's own DPI button, meanwhile.
    with pytest.raises(ProtocolError, match='changed after inspection'):
        controls(mouse, tmp_path).apply_settings(reviewed, SettingsDraft(dpi=(1800, 1800), active=3))
    assert mouse.writes == []


def test_a_plain_dpi_from_the_editor_is_set_like_a_restored_one(tmp_path):
    mouse = SettingsMouse()
    reviewed = controls(mouse, tmp_path).read_settings()
    mouse.values[(4, 0x85)] = dpi_raw(800, 800)  # An absolute DPI does not depend on the read.
    controls(mouse, tmp_path).apply_settings(reviewed, SettingsDraft(dpi=(1800, 1800)))
    assert mouse.dpi() == (1800, 1800) and mouse.stages().active == 3


def test_a_reviewed_settings_change_is_applied_in_driver_mode(tmp_path):
    mouse = SettingsMouse()
    reviewed = controls(mouse, tmp_path).read_settings()
    controls(mouse, tmp_path).apply_settings(reviewed, SettingsDraft(dpi=(800, 800), active=2, polling=500))
    assert mouse.stages().active == 2 and mouse.dpi() == (800, 800) and mouse.values[(0, 0x85)] == b'\2'


# ---- Device preferences ------------------------------------------------------------------------

def test_custom_profiles_have_independent_preferences_even_when_named_devices_json(tmp_path):
    default = keys_store(tmp_path)
    original = default.path.read_bytes()
    custom = ProfileStore(tmp_path / 'devices.json')
    custom.path.write_bytes(original)
    other = ProfileStore(tmp_path / 'games.json')
    asyncio.run(Daemon(custom).command({'command': 'dpi-keep', 'model': V2, 'settings': {'keep': False}}))
    assert custom.path.read_bytes() == original
    assert not Daemon(custom).preferences.entry(V2)['keep_dpi']
    assert Daemon(other).preferences.entry(V2)['keep_dpi']
    # Even the default store must leave an unrelated devices.json in place.
    result = asyncio.run(Daemon(default).settings_command('dpi-keep', V2, {'keep': False}))
    assert custom.path.read_bytes() == original
    assert result['warning']


def test_device_preferences_keep_the_dpi_by_default_and_survive_a_restart(tmp_path):
    path = tmp_path / 'devices.json'
    preferences = DevicePreferences(path)
    assert preferences.restore_target(V2) is None
    assert preferences.remember(V2, (1800, 1800)) is True
    assert preferences.remember(V2, (1800, 1800)) is False  # Unchanged: nothing to save.
    preferences.save()
    again = DevicePreferences(path)
    assert again.restore_target(V2) == (1800, 1800)
    again.set_keep(V2, False)
    assert again.restore_target(V2) is None and again.remember(V2, (800, 800)) is False


@pytest.mark.parametrize('contents', ['not json', json.dumps({'version': 9, 'mice': {}}),
                                      json.dumps({'version': 1, 'mice': {V2: {'dpi': [5, 5], 'keep_dpi': 'yes'}}})])
def test_a_damaged_device_preference_file_means_the_defaults(tmp_path, contents):
    path = tmp_path / 'devices.json'
    path.write_text(contents)
    preferences = DevicePreferences(path)
    assert preferences.entry(V2) == {'dpi': None, 'keep_dpi': True}


# ---- Passive activity watch ---------------------------------------------------------------------

def test_the_activity_watch_fires_once_on_the_first_report_and_sends_nothing(tmp_path):
    async def check():
        node = tmp_path / 'hidraw0'
        os.mkfifo(node)
        device = SimpleNamespace(interfaces=[{'kind': 'hidraw', 'number': '00', 'path': str(node)},
                                             {'kind': 'hidraw', 'number': '03', 'path': '/nonexistent'}])
        watch = ActivityWatch()
        assert watch.arm(V2, device) and watch.watching(V2) and not watch.active(V2)
        writer = os.open(node, os.O_WRONLY | os.O_NONBLOCK)
        try:
            os.write(writer, MOTION)
            await until(lambda: watch.active(V2))
            assert not watch.watching(V2)  # One report is enough; the watch closed itself.
            watch.disarm(V2)
            assert not watch.active(V2)
        finally:
            os.close(writer)
            watch.close_all()
    asyncio.run(check())


def test_a_mouse_whose_nodes_cannot_be_opened_is_not_watched():
    async def check():
        device = SimpleNamespace(interfaces=[{'kind': 'hidraw', 'number': '00', 'path': '/nonexistent/hidraw'}])
        assert ActivityWatch().arm(V2, device) is False
    asyncio.run(check())


# ---- Session: a waking mouse ---------------------------------------------------------------------

@pytest.fixture
def quick_wake(monkeypatch):
    monkeypatch.setattr(sessions, 'IDLE_GAP_SECONDS', .2)
    monkeypatch.setattr(sessions, 'WAKE_PROBE_SECONDS', .02)
    monkeypatch.setattr(sessions, 'WAKE_RETRY_SECONDS', .02)
    monkeypatch.setattr(sessions, 'WAKE_GRACE_SECONDS', 1)


def two_inputs(monkeypatch, session):
    """Pointer and keyboard interfaces as datagram sockets standing in for hidraw."""
    writers = {}

    def open_inputs():
        for number in ('00', '02'):
            reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
            reader.setblocking(False)
            session.fds[reader.detach()] = number
            writers[number] = writer
    monkeypatch.setattr(session, 'open_inputs', open_inputs)
    return writers


def scripted_mode(session, replies):
    """The mouse's answers to the mode check, in order; the last one repeats."""
    original, asked = session.io.execute, []

    def execute(command):
        if (command.category, command.operation) != (0, 0x84):
            return original(command)
        asked.append(command)
        reply = replies.pop(0) if len(replies) > 1 else replies[0]
        if isinstance(reply, Exception):
            raise reply
        return reply
    session.io.execute = execute
    return asked


def motion(session):
    return [value for kind, _, value in session.output.events if kind == 'relative']


async def started(monkeypatch, daemon, tmp_path):
    mouse = fake_mouse(monkeypatch, daemon, tmp_path)
    session, _ = mouse.make()
    writers = two_inputs(monkeypatch, session)
    daemon.sessions[V2] = session
    daemon.tasks[V2] = asyncio.create_task(session.run())
    await until_ready(daemon, session)
    return session, writers


async def finish(daemon, session, writers):
    for writer in writers.values():
        writer.close()
    session.stop_requested.set()
    await asyncio.gather(daemon.tasks[V2], return_exceptions=True)


def test_a_waking_mouse_keeps_its_session_and_its_pointer_moves(tmp_path, monkeypatch, quick_wake):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        session, writers = await started(monkeypatch, daemon, tmp_path)
        try:
            asked = scripted_mode(session, [DeviceStatusError(4)] * 6 + [DRIVER])
            await asyncio.sleep(.3)  # Idle long enough to have slept.
            writers['00'].send(MOTION)
            await until(lambda: session.waking)
            await until(lambda: motion(session) == [5])  # The pointer moves while the mode is unconfirmed.
            writers['02'].send(PRESS)  # Held back: the mouse could be in normal mode.
            await until(lambda: not session.waking)
            writers['02'].send(RELEASE)
            await asyncio.sleep(.05)
            assert keys(session) == [] and len(asked) == 7
            writers['02'].send(PRESS)
            await until(lambda: keys(session) == [1])  # Mapped again, no reconnect.
            writers['02'].send(RELEASE)
            await until(lambda: keys(session) == [1, 0])
            assert session.ready and not daemon.tasks[V2].done()
        finally:
            await finish(daemon, session, writers)
    asyncio.run(check())


@pytest.mark.parametrize('second_mode', [DRIVER, NORMAL])
def test_a_second_wake_checks_mode_even_if_the_first_probe_finished_between_frames(
        tmp_path, monkeypatch, quick_wake, second_mode):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        session, writers = await started(monkeypatch, daemon, tmp_path)
        try:
            asked = scripted_mode(session, [DeviceUnavailable('waking')] * 3 + [DRIVER, second_mode])
            await asyncio.sleep(.3)
            writers['00'].send(MOTION)
            await until(lambda: len(asked) == 4 and not session.waking)
            await asyncio.sleep(.3)
            writers['02'].send(PRESS)
            await until(lambda: len(asked) > 4 or keys(session))
            assert len(asked) >= 5  # Normal mode can already have triggered a cleanup read.
            if second_mode == NORMAL:
                await asyncio.wait_for(daemon.tasks[V2], 2)
                assert not keys(session)
            else:
                await until(lambda: keys(session) == [1])
        finally:
            await finish(daemon, session, writers)
    asyncio.run(check())


def test_an_awake_mouse_translates_the_first_press_after_a_pause(tmp_path, monkeypatch, quick_wake):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        session, writers = await started(monkeypatch, daemon, tmp_path)
        try:
            asked = scripted_mode(session, [DRIVER])
            await asyncio.sleep(.3)
            writers['02'].send(PRESS)
            await until(lambda: keys(session) == [1])
            assert len(asked) == 1
            writers['02'].send(RELEASE)
            await until(lambda: keys(session) == [1, 0])
        finally:
            await finish(daemon, session, writers)
    asyncio.run(check())


@pytest.mark.parametrize('reply, pace', [(DeviceStatusError(4), 'on-activity'), (NORMAL, 'now')])
def test_a_mouse_that_stays_unreachable_or_comes_back_in_normal_mode_reconnects(tmp_path, monkeypatch, quick_wake,
                                                                                reply, pace):
    async def check():
        monkeypatch.setattr(sessions, 'WAKE_GRACE_SECONDS', .1)
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        session, writers = await started(monkeypatch, daemon, tmp_path)
        try:
            scripted_mode(session, [reply])
            await asyncio.sleep(.3)
            writers['00'].send(MOTION)
            await asyncio.wait_for(daemon.tasks[V2], 2)
            assert not session.ready and session.retryable and session.retry_pace == pace
        finally:
            await finish(daemon, session, writers)
    asyncio.run(check())


def test_a_session_puts_the_saved_dpi_back_before_it_admits_input(tmp_path, monkeypatch):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        daemon.preferences.remember(V2, (1800, 1800))
        mouse = fake_mouse(monkeypatch, daemon, tmp_path)
        applied = []
        monkeypatch.setattr(sessions, 'Controls', lambda *_a: SimpleNamespace(
            set_dpi=lambda pair: applied.append(pair) or True))
        session, writer = mouse.make()
        session.dpi_target = lambda: daemon.preferences.restore_target(V2)
        daemon.sessions[V2] = session
        daemon.tasks[V2] = asyncio.create_task(session.run())
        try:
            await until_ready(daemon, session)
            assert applied == [(1800, 1800)] and session.action_error == ''
        finally:
            writer.close()
            session.stop_requested.set()
            await asyncio.gather(daemon.tasks[V2], return_exceptions=True)
    asyncio.run(check())


def test_a_failed_dpi_restore_is_reported_and_the_session_runs(tmp_path, monkeypatch):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        mouse = fake_mouse(monkeypatch, daemon, tmp_path)

        def refuse(_pair):
            raise ProtocolError('Device settings readback mismatch')
        monkeypatch.setattr(sessions, 'Controls', lambda *_a: SimpleNamespace(set_dpi=refuse))
        session, writer = mouse.make()
        session.dpi_target = lambda: (1800, 1800)
        daemon.sessions[V2] = session
        daemon.tasks[V2] = asyncio.create_task(session.run())
        try:
            await until_ready(daemon, session)
            assert 'saved DPI' in session.action_error
        finally:
            writer.close()
            session.stop_requested.set()
            await asyncio.gather(daemon.tasks[V2], return_exceptions=True)
    asyncio.run(check())


# ---- Session: reusing the last full read ------------------------------------------------------

class CachedMouse:
    """Answers the cache check: normal mode, serial and one assigned slot."""
    product = 0xB4

    def __init__(self, serial='test', unreachable=False):
        self.serial, self.unreachable, self.queries = serial, unreachable, 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def require_normal_mode(self):
        self.queries += 1
        if self.unreachable:
            raise DeviceStatusError(4)

    def device_serial(self):
        self.queries += 1
        return self.serial

    def execute(self, command):
        self.queries += 1
        return {(5, 0x80): b'\1', (5, 0x81): b'\1\1'}[(command.category, command.operation)]


def cache_session(monkeypatch, mouse, cache):
    device = Device(V2, 'Test', '2.4 GHz', 0xB4, '/usb/1', 'test')
    session = sessions.DeviceSession(device, SimpleNamespace(), None, None)
    session.snapshot_cache = cache
    full = []
    monkeypatch.setattr(sessions, 'transport', lambda _device: mouse)
    monkeypatch.setattr(sessions, 'inspect', lambda _device: full.append(1) or SimpleNamespace(
        serial='test', bank=1, active=1, assigned=(1,)))
    return session, full


def test_a_reconnect_of_the_same_mouse_reuses_the_last_full_read(monkeypatch):
    cache = {}
    mouse = CachedMouse()
    session, full = cache_session(monkeypatch, mouse, cache)
    first = session.inspect_mouse()
    assert full == [1] and cache[V2][1] is first
    assert session.inspect_mouse() is first and full == [1] and mouse.queries == 4


def test_another_serial_or_a_moved_receiver_reads_the_mouse_again(monkeypatch):
    cache = {}
    session, full = cache_session(monkeypatch, CachedMouse(serial='other'), cache)
    session.inspect_mouse()
    session.inspect_mouse()
    assert full == [1, 1]
    cache[V2] = ('/usb/elsewhere', cache[V2][1])
    session.inspect_mouse()
    assert full == [1, 1, 1]


def test_a_sleeping_mouse_fails_the_cache_check_and_keeps_the_read_for_its_wake(monkeypatch):
    cache = {}
    session, full = cache_session(monkeypatch, CachedMouse(), cache)
    first = session.inspect_mouse()
    asleep = CachedMouse(unreachable=True)
    monkeypatch.setattr(sessions, 'transport', lambda _device: asleep)
    with pytest.raises(DeviceStatusError):
        session.inspect_mouse()
    assert full == [1] and cache[V2][1] is first
    monkeypatch.setattr(sessions, 'transport', lambda _device: CachedMouse())
    assert session.inspect_mouse() is first and full == [1]


# ---- Daemon: retrying when the mouse is used ---------------------------------------------------

class QuietSession:
    """A session that fails the way a sleeping mouse makes it fail."""
    made = []

    def __init__(self, device, *_a, pace='on-activity', **_kw):
        self.device, self.ready, self.retryable, self.retry_reason = device, False, True, 'retry'
        self.error, self.seat_sensitive, self.quiet_retry_error = 'Device timeout', False, ''
        self.stop_requested, self.engine, self.lease = asyncio.Event(), None, None
        self.retry_pace = QuietSession.pace
        QuietSession.made.append(self)

    async def run(self):
        return


def quiet_daemon(tmp_path, monkeypatch, device, pace):
    daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
    daemon.coordinator.available = True
    daemon.sleep_monitor_ready = True
    daemon.requested.add(V2)
    monkeypatch.setattr(service, 'discover', lambda: [device])
    monkeypatch.setattr(service, 'journal_directory', lambda: tmp_path)
    QuietSession.made, QuietSession.pace = [], pace
    daemon.session_factory = QuietSession
    return daemon


async def tick(daemon):
    await daemon.supervise_once()
    await asyncio.sleep(0)
    await daemon.supervise_once()


@pytest.mark.parametrize('pace', ['on-activity', 'backoff'])
def test_a_quiet_mouse_is_retried_when_it_sends_input_not_on_a_short_timer(tmp_path, monkeypatch, pace):
    async def check():
        node = tmp_path / 'hidraw0'
        os.mkfifo(node)
        device = Device(V2, 'Test', '2.4 GHz', 0xB4, '/usb/1', 'test',
                        [{'kind': 'hidraw', 'number': '00', 'path': str(node)}])
        daemon = quiet_daemon(tmp_path, monkeypatch, device, pace)
        await tick(daemon)
        writer = os.open(node, os.O_WRONLY | os.O_NONBLOCK)  # The watch holds the reading end.
        try:
            assert len(QuietSession.made) == 1 and daemon.activity.watching(V2)
            assert daemon.status()['devices'][V2]['retry_on_input']
            assert daemon.status()['devices'][V2]['retry_in_ms'] > 4000  # The fallback, not the wake retry.
            await tick(daemon)
            assert len(QuietSession.made) == 1  # Nothing from the mouse: no attempt.
            os.write(writer, MOTION)
            await until(lambda: daemon.activity.active(V2))
            daemon.wake_at[V2] = 0  # As if the wake delay (1 s, or the backoff) has passed.
            await tick(daemon)
            assert len(QuietSession.made) == 2
        finally:
            os.close(writer)
            daemon.activity.close_all()
    asyncio.run(check())


def test_an_unwatched_mouse_keeps_the_timed_backoff(tmp_path, monkeypatch):
    async def check():
        device = Device(V2, 'Test', '2.4 GHz', 0xB4, '/usb/1', 'test')
        daemon = quiet_daemon(tmp_path, monkeypatch, device, 'on-activity')
        await tick(daemon)
        state = daemon.status()['devices'][V2]
        assert not state['retry_on_input'] and 0 < state['retry_in_ms'] <= 5000
    asyncio.run(check())


def test_a_mouse_switched_back_on_is_retried_at_once(tmp_path, monkeypatch):
    async def check():
        device = Device(V2, 'Test', '2.4 GHz', 0xB4, '/usb/1', 'test')
        daemon = quiet_daemon(tmp_path, monkeypatch, device, 'now')
        await tick(daemon)
        assert daemon.status()['devices'][V2]['retry_in_ms'] == 0
        await tick(daemon)
        assert len(QuietSession.made) == 2
    asyncio.run(check())


def test_enable_reads_the_mouse_in_full_again(tmp_path, monkeypatch):
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        daemon.snapshots[V2] = ('/usb/1', object())
        daemon.coordinator.available = daemon.sleep_monitor_ready = True
        daemon.emergency.hyprctl = None

        async def install():
            daemon.emergency_confirmed()
        monkeypatch.setattr(daemon, 'install_emergency', install)
        await daemon._command({'command': 'enable', 'model': V2})
        assert V2 not in daemon.snapshots
    asyncio.run(check())


# ---- Daemon: live DPI through the session ---------------------------------------------------------

class LiveSession:
    def __init__(self, mouse, tmp_path):
        self.ready, self.device = True, SimpleNamespace(product_id=mouse.product)
        self.controls = controls(mouse, tmp_path)

    async def read_settings(self):
        return self.controls.read_settings()

    async def apply_settings(self, reviewed, draft):
        return self.controls.apply_settings(reviewed, draft)


def test_the_editor_reads_and_sets_the_dpi_through_the_running_session(tmp_path):
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        mouse = SettingsMouse()
        daemon.sessions[V2] = LiveSession(mouse, tmp_path)
        view = await daemon.settings_command('settings-read', V2, {})
        assert view['dpi'] == [400, 400] and view['stages'] == {'active': 1, 'values': [[400, 400], [800, 800],
                                                                                        [1800, 1800]]}
        assert view['polling'] == 1000 and view['keep_dpi'] and view['saved_dpi'] is None
        view = await daemon.settings_command('settings-apply', V2, {'reviewed': view['settings'],
                                                                    'draft': {'dpi': [1800, 1800]}})
        assert mouse.dpi() == (1800, 1800) and view['stages']['active'] == 3
        assert view['saved_dpi'] == [1800, 1800]
        saved = json.loads((tmp_path / 'devices.json').read_text())
        assert saved['mice'][V2] == {'dpi': [1800, 1800], 'keep_dpi': True}
        view = await daemon.settings_command('dpi-keep', V2, {'keep': False})
        assert not view['keep_dpi'] and daemon.preferences.restore_target(V2) is None
    asyncio.run(check())


@pytest.mark.parametrize('draft', [
    {'dpi': [800.5, 800]},
    {'stages': [['800', 800]], 'active': 1},
])
def test_settings_command_does_not_coerce_invalid_axis_values(tmp_path, draft):
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        mouse = SettingsMouse()
        daemon.sessions[V2] = LiveSession(mouse, tmp_path)
        view = await daemon.settings_command('settings-read', V2, {})
        with pytest.raises(ValueError, match='Invalid DPI pair'):
            await daemon.settings_command('settings-apply', V2, {'reviewed': view['settings'], 'draft': draft})
        assert mouse.dpi() == (400, 400)
    asyncio.run(check())


def test_settings_commands_need_a_connected_mouse(tmp_path):
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        with pytest.raises(ValueError, match='not connected'):
            await daemon.settings_command('settings-read', V2, {})
        with pytest.raises(ValueError, match='Invalid service request'):
            daemon.check_request({'command': 'settings-read', 'model': V2, 'settings': 'x'})
    asyncio.run(check())


def test_a_mapped_dpi_button_updates_the_dpi_kept_for_reconnects(tmp_path):
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        daemon.remember_dpi(V2, (800, 800))
        await asyncio.gather(*daemon.pin_tasks)
        assert DevicePreferences(tmp_path / 'devices.json').restore_target(V2) == (800, 800)
    asyncio.run(check())


def test_failed_dpi_save_warns_without_undoing_the_live_change_and_retries(tmp_path):
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        daemon = Daemon(store)
        mouse = SettingsMouse()
        daemon.sessions[V2] = LiveSession(mouse, tmp_path)
        view = await daemon.settings_command('settings-read', V2, {})
        # A file appeared after startup and must not be overwritten.
        path = tmp_path / 'devices.json'
        path.write_text('unrelated')
        result = await daemon.settings_command('settings-apply', V2, {'reviewed': view['settings'],
                                                                     'draft': {'dpi': [800, 800]}})
        assert result['warning'] and result['dpi'] == [800, 800] and mouse.dpi() == (800, 800)
        assert path.read_text() == 'unrelated'
        assert (await daemon.settings_command('settings-read', V2, {}))['warning']
        path.unlink()
        daemon.remember_dpi(V2, (800, 800))
        await asyncio.gather(*daemon.pin_tasks)
        assert not (await daemon.settings_command('settings-read', V2, {}))['warning']
        assert Daemon(store).preferences.restore_target(V2) == (800, 800)
    asyncio.run(check())


def test_unreachable_errors_cover_sleep_busy_and_timeouts():
    assert sessions.unreachable_error(DeviceUnavailable('No matching completed reply'))
    assert sessions.unreachable_error(DeviceStatusError(4)) and sessions.unreachable_error(DeviceStatusError(1))
    assert not sessions.unreachable_error(DeviceStatusError(3))
    assert not sessions.unreachable_error(ProtocolError('Mouse identity changed'))


def test_a_long_sleep_does_not_lengthen_the_wait_after_the_mouse_wakes(tmp_path, monkeypatch):
    async def check():
        node = tmp_path / 'hidraw0'
        os.mkfifo(node)
        device = Device(V2, 'Test', '2.4 GHz', 0xB4, '/usb/1', 'test',
                        [{'kind': 'hidraw', 'number': '00', 'path': str(node)}])
        daemon = quiet_daemon(tmp_path, monkeypatch, device, 'on-activity')
        try:
            for _ in range(12):  # An hour of fallback attempts on a sleeping mouse.
                daemon.retry_at[V2] = 0
                await tick(daemon)
            assert daemon.retry_counts[V2] == 12
            assert daemon.status()['devices'][V2]['retry_in_ms'] > 250_000  # Fallback capped at five minutes.
            assert daemon.wake_at[V2] - asyncio.get_running_loop().time() < 1.5  # A wake still retries within ~1 s.
        finally:
            daemon.activity.close_all()
    asyncio.run(check())
