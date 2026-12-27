"""Waking mice, reconnecting on input, and keeping the DPI (2026-12-10).

A wireless mouse that wakes sends input before its receiver answers queries.
The session now waits that out with the pointer moving, the daemon retries a
quiet mouse when it sends something instead of on a timer, a reconnect reuses
the last full read, and the DPI set through Gillete is put back on connect.
"""

import asyncio
import json
import os
import struct
import time
from types import SimpleNamespace

import pytest

import gillete.device_session as sessions
from gillete import input_stream, mode_watch, service, session_errors
from gillete.activity import ActivityWatch
from gillete.device_controls import Controls
from gillete.device_prefs import DevicePreferences
from gillete.devices import Device
from gillete.model import Action, Layers, MODELS, Profile
from gillete.profile_polling import ProfilePolling
from gillete.profiles import ProfileStore, Window
from gillete.protocol import DamagedReply, DeviceStatusError, DeviceUnavailable, ProtocolError, RecoveryRequired, WriteInterrupted
from gillete.service import Daemon
from gillete.settings import SettingsDraft
from narrowing import present
from service_helpers import (cache_session, CachedMouse, controls, dpi_raw, DRIVER, fake_mouse, finish, keys,
                             keys_store, LiveSession, MOTION, NORMAL, PRESS, RELEASE, scripted_mode, SettingsMouse,
                             shortcut_of, tick, two_inputs, until, until_ready)
from session_helpers import FakeSession



V2 = MODELS[0]
# ---- DPI on the mouse ---------------------------------------------------------------------------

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
    result = asyncio.run(Daemon(default).settings.keep_dpi(V2, {'keep': False}))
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


SEPARATE = {'smart_tracking': True, 'lift_off_distance': 'separate', 'lift_off_steps': 20, 'landing_steps': 5}


@pytest.mark.parametrize('settings, usable', [
    (SEPARATE, True), ({'smart_tracking': True}, True), ({'smart_tracking': False}, False), ([], False),
    (SEPARATE | {'landing_steps': 20}, False), (SEPARATE | {'lift_off_steps': 27}, False), (SEPARATE | {'lift_off_steps': '20'}, False),
    (SEPARATE | {'lift_off_distance': 'low'}, False), (SEPARATE | {'wheel_mode': 'tactile'}, False)])
def test_only_sensor_settings_that_a_mouse_can_have_are_taken_from_the_file(tmp_path, settings, usable):
    path = tmp_path / 'devices.json'
    preferences = DevicePreferences(path)
    assert preferences.remember_sensor(V2, settings) is usable
    preferences.save()
    assert DevicePreferences(path).sensor_target(V2) == (settings if usable else {})
    path.write_text(json.dumps({'version': 1, 'mice': {V2: {'sensor': settings, 'dpi': [800, 800]}}}))
    again = DevicePreferences(path)
    assert again.sensor_target(V2) == (settings if usable else {}) and again.restore_target(V2) == (800, 800)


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
    monkeypatch.setattr(mode_watch, 'IDLE_GAP_SECONDS', .2)
    monkeypatch.setattr(mode_watch, 'WAKE_PROBE_SECONDS', .02)
    monkeypatch.setattr(mode_watch, 'WAKE_RETRY_SECONDS', .02)
    monkeypatch.setattr(mode_watch, 'WAKE_GRACE_SECONDS', 1)


def motion(session):
    return [value for kind, _, value in session.output.events if kind == 'relative']


async def started(monkeypatch, daemon, tmp_path):
    mouse = fake_mouse(monkeypatch, daemon, tmp_path)
    session, _ = mouse.make()
    writers = two_inputs(monkeypatch, session)
    daemon.supervisor.sessions[V2] = session
    daemon.supervisor.tasks[V2] = asyncio.create_task(session.run())
    await until_ready(daemon, session)
    return session, writers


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
            assert session.ready and not daemon.supervisor.tasks[V2].done()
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
                await asyncio.wait_for(daemon.supervisor.tasks[V2], 15)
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
        monkeypatch.setattr(mode_watch, 'WAKE_GRACE_SECONDS', .1)
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        session, writers = await started(monkeypatch, daemon, tmp_path)
        try:
            scripted_mode(session, [reply])
            await asyncio.sleep(.3)
            writers['00'].send(MOTION)
            await asyncio.wait_for(daemon.supervisor.tasks[V2], 15)
            assert not session.ready and session.retryable and session.retry_pace == pace
        finally:
            await finish(daemon, session, writers)
    asyncio.run(check())


def test_a_session_puts_the_saved_settings_back_before_it_admits_input(tmp_path, monkeypatch):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        daemon.preferences.remember(V2, (1800, 1800))
        mouse = fake_mouse(monkeypatch, daemon, tmp_path)
        applied = []
        monkeypatch.setattr(sessions, 'Controls', lambda *_a: SimpleNamespace(
            set_dpi=lambda pair: applied.append(pair) or True,
            restore_sensor=lambda settings: applied.append(settings) or True))
        session, writer = mouse.make()
        session.dpi_target = lambda: daemon.preferences.restore_target(V2)
        session.sensor_target = lambda: SEPARATE
        daemon.supervisor.sessions[V2] = session
        daemon.supervisor.tasks[V2] = asyncio.create_task(session.run())
        try:
            await until_ready(daemon, session)
            assert applied == [(1800, 1800), SEPARATE] and session.action_error == ''
        finally:
            writer.close()
            session.stop_requested.set()
            await asyncio.gather(daemon.supervisor.tasks[V2], return_exceptions=True)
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
        daemon.supervisor.sessions[V2] = session
        daemon.supervisor.tasks[V2] = asyncio.create_task(session.run())
        try:
            await until_ready(daemon, session)
            assert 'saved DPI' in session.action_error
        finally:
            writer.close()
            session.stop_requested.set()
            await asyncio.gather(daemon.supervisor.tasks[V2], return_exceptions=True)
    asyncio.run(check())


@pytest.mark.parametrize('unread', ['', 'Every reply was damaged'])
def test_a_mouse_is_read_again_when_what_a_profile_needs_did_not_arrive(tmp_path, monkeypatch, unread):
    """One damaged reply while a session starts must not switch the mouse off."""
    async def check():
        store = keys_store(tmp_path)
        config = store.read()
        config.profiles['default'].common.normal['side_2'] = Action('dpi', target='up')
        store.save(config, expected_revision=config.revision)
        daemon = Daemon(store)
        daemon.coordinator.available = True
        mouse = fake_mouse(monkeypatch, daemon, tmp_path)
        snapshot = sessions.inspect(mouse.device)
        read = snapshot.settings.pop('dpi')
        snapshot.unread, cache = unread, {}
        session, writer = mouse.make()
        session.snapshot_cache = cache
        await session.run()
        writer.close()
        assert session.retryable is bool(unread) and cache.keys() == (set() if unread else {V2})
        assert ('could not be read from the mouse: Every reply' if unread else 'Device-action configuration') in session.error
        # The next read is complete.
        snapshot.settings['dpi'], snapshot.unread = read, ''
        monkeypatch.setattr(sessions, 'Controls', lambda *_a: SimpleNamespace(set_dpi=lambda _pair: False))
        session, writer = mouse.make()
        daemon.supervisor.sessions[V2] = session
        daemon.supervisor.tasks[V2] = asyncio.create_task(session.run())
        await until_ready(daemon, session)
        session.stop_requested.set()
        await daemon.supervisor.tasks[V2]
        writer.close()
    asyncio.run(check())


@pytest.mark.parametrize('how', ['edit', 'pin'])
def test_a_profile_that_needs_an_unread_setting_makes_the_running_session_read_it(tmp_path, monkeypatch, how):
    """It was refused for as long as that session lasted, and the other mouse did not get the edit either."""
    async def check():
        store = keys_store(tmp_path)
        config = store.read()
        config.profiles['stages'] = Profile('stages', 'Stages', Layers(normal={'side_2': Action('dpi', target='up')}))
        store.save(config, expected_revision=config.revision)
        daemon = Daemon(store)
        daemon.coordinator.available = True
        mouse = fake_mouse(monkeypatch, daemon, tmp_path)
        snapshot = sessions.inspect(mouse.device)
        del snapshot.settings['dpi']
        snapshot.unread = 'Every reply was damaged'
        session, writer = mouse.make()
        daemon.supervisor.requested.add(V2)
        daemon.supervisor.sessions[V2], daemon.supervisor.tasks[V2] = session, asyncio.create_task(session.run())
        await until_ready(daemon, session)
        if how == 'pin':
            await daemon.config.pin(V2, 'stages')
        else:
            config = store.read()
            config.defaults[V2] = 'stages'
            store.save(config, expected_revision=config.revision)
            await daemon.config.reload()
        assert daemon.config.error == '' and present(daemon.coordinator.config).select(V2, Window()).id == 'stages'
        await asyncio.wait_for(daemon.supervisor.tasks[V2], 15)
        assert 'could not be read from the mouse' in session.error and session.retryable
        writer.close()
    asyncio.run(check())


# ---- Session: reusing the last full read ------------------------------------------------------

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

class QuietSession(FakeSession):
    """A session that fails the way a sleeping mouse makes it fail."""
    made = []
    pace = 'on-activity'

    def __init__(self, device, *_a, **_kw):
        super().__init__(device, retry_reason='retry', error='Device timeout', retry_pace=QuietSession.pace)
        QuietSession.made.append(self)

    async def run(self):
        return


def quiet_daemon(tmp_path, monkeypatch, device, pace):
    daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
    daemon.coordinator.available = True
    daemon.sleep.ready = True
    daemon.supervisor.requested.add(V2)
    monkeypatch.setattr('gillete.supervisor.discover', lambda: [device])
    monkeypatch.setattr(service, 'journal_directory', lambda: tmp_path)
    monkeypatch.setattr('gillete.mode_recovery.journal_directory', lambda: tmp_path)
    QuietSession.made, QuietSession.pace = [], pace
    daemon.session_factory = QuietSession
    return daemon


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
            assert len(QuietSession.made) == 1 and daemon.supervisor.activity.watching(V2)
            assert daemon.status()['devices'][V2]['retry_on_input']
            assert daemon.status()['devices'][V2]['retry_in_ms'] > 4000  # The fallback, not the wake retry.
            await tick(daemon)
            assert len(QuietSession.made) == 1  # Nothing from the mouse: no attempt.
            os.write(writer, MOTION)
            await until(lambda: daemon.supervisor.activity.active(V2))
            daemon.supervisor.retries[V2].wake_at = 0  # As if the wake delay (1 s, or the backoff) has passed.
            await tick(daemon)
            assert len(QuietSession.made) == 2
        finally:
            os.close(writer)
            daemon.supervisor.activity.close_all()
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
        daemon.supervisor.snapshots[V2] = ('/usb/1', object())
        daemon.coordinator.available = daemon.sleep.ready = True
        shortcut_of(daemon).hyprctl = None

        async def install():
            daemon.emergency.confirmed()
        monkeypatch.setattr(daemon.emergency, 'install', install)
        await daemon.enable(V2)
        assert V2 not in daemon.supervisor.snapshots
    asyncio.run(check())


# ---- Daemon: live DPI through the session ---------------------------------------------------------

def test_the_editor_reads_and_sets_the_dpi_through_the_running_session(tmp_path):
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        mouse = SettingsMouse()
        daemon.supervisor.sessions[V2] = LiveSession(mouse, tmp_path)
        view = await daemon.settings.handlers['settings-read'](V2, {})
        assert view['dpi'] == [400, 400] and view['stages'] == {'active': 1, 'values': [[400, 400], [800, 800],
                                                                                        [1800, 1800]]}
        assert view['polling'] == 1000 and view['keep_dpi'] and view['saved_dpi'] is None
        view = await daemon.settings.handlers['settings-apply'](V2, {'reviewed': view['settings'],
                                                                    'draft': {'dpi': [1800, 1800]}})
        assert mouse.dpi() == (1800, 1800) and view['stages']['active'] == 3
        assert view['saved_dpi'] == [1800, 1800]
        saved = json.loads((tmp_path / 'devices.json').read_text())
        assert saved['mice'][V2] == {'dpi': [1800, 1800], 'keep_dpi': True}
        view = await daemon.settings.handlers['dpi-keep'](V2, {'keep': False})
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
        daemon.supervisor.sessions[V2] = LiveSession(mouse, tmp_path)
        view = await daemon.settings.handlers['settings-read'](V2, {})
        with pytest.raises(ValueError, match='Invalid DPI pair'):
            await daemon.settings.handlers['settings-apply'](V2, {'reviewed': view['settings'], 'draft': draft})
        assert mouse.dpi() == (400, 400)
    asyncio.run(check())


def test_settings_commands_need_a_connected_mouse(tmp_path):
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        with pytest.raises(ValueError, match='not connected'):
            await daemon.settings.handlers['settings-read'](V2, {})
        with pytest.raises(ValueError, match='Invalid service request'):
            daemon.check_request({'command': 'settings-read', 'model': V2, 'settings': 'x'})
    asyncio.run(check())


def test_a_mapped_dpi_button_updates_the_dpi_kept_for_reconnects(tmp_path):
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        daemon.remember_dpi(V2, (800, 800))
        await asyncio.gather(*daemon.background)
        assert DevicePreferences(tmp_path / 'devices.json').restore_target(V2) == (800, 800)
    asyncio.run(check())


def test_failed_dpi_save_warns_without_undoing_the_live_change_and_retries(tmp_path):
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        daemon = Daemon(store)
        mouse = SettingsMouse()
        daemon.supervisor.sessions[V2] = LiveSession(mouse, tmp_path)
        view = await daemon.settings.handlers['settings-read'](V2, {})
        # A file appeared after startup and must not be overwritten.
        path = tmp_path / 'devices.json'
        path.write_text('unrelated')
        result = await daemon.settings.handlers['settings-apply'](V2, {'reviewed': view['settings'],
                                                                     'draft': {'dpi': [800, 800]}})
        assert result['warning'] and result['dpi'] == [800, 800] and mouse.dpi() == (800, 800)
        assert path.read_text() == 'unrelated'
        assert (await daemon.settings.handlers['settings-read'](V2, {}))['warning']
        path.unlink()
        daemon.remember_dpi(V2, (800, 800))
        await asyncio.gather(*daemon.background)
        assert not (await daemon.settings.handlers['settings-read'](V2, {}))['warning']
        assert Daemon(store).preferences.restore_target(V2) == (800, 800)
    asyncio.run(check())


def test_unreachable_errors_cover_sleep_busy_and_timeouts():
    assert session_errors.unreachable_error(DeviceUnavailable('No matching completed reply'))
    assert session_errors.unreachable_error(DeviceStatusError(4)) and session_errors.unreachable_error(DeviceStatusError(1))
    assert not session_errors.unreachable_error(DeviceStatusError(3))
    assert not session_errors.unreachable_error(ProtocolError('Mouse identity changed'))


def test_a_long_sleep_does_not_lengthen_the_wait_after_the_mouse_wakes(tmp_path, monkeypatch):
    async def check():
        node = tmp_path / 'hidraw0'
        os.mkfifo(node)
        device = Device(V2, 'Test', '2.4 GHz', 0xB4, '/usb/1', 'test',
                        [{'kind': 'hidraw', 'number': '00', 'path': str(node)}])
        daemon = quiet_daemon(tmp_path, monkeypatch, device, 'on-activity')
        try:
            for _ in range(12):  # An hour of fallback attempts on a sleeping mouse.
                daemon.supervisor.retries[V2].at = 0
                await tick(daemon)
            assert daemon.supervisor.retries[V2].count == 12
            assert daemon.status()['devices'][V2]['retry_in_ms'] > 250_000  # Fallback capped at five minutes.
            assert daemon.supervisor.retries[V2].wake_at - asyncio.get_running_loop().time() < 1.5  # A wake still retries within ~1 s.
        finally:
            daemon.supervisor.activity.close_all()
    asyncio.run(check())


def test_a_change_that_is_saved_but_not_read_back_says_so_and_is_kept_for_reconnects(tmp_path):
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        mouse = SettingsMouse()
        session = daemon.supervisor.sessions[V2] = LiveSession(mouse, tmp_path)
        view = await daemon.settings.handlers['settings-read'](V2, {})

        async def asleep():
            raise DeviceUnavailable('Device timeout')
        session.read_settings = asleep
        with pytest.raises(ValueError, match='saved on the mouse, but reading it back afterwards failed: Device timeout'):
            await daemon.settings.handlers['settings-apply'](V2, {'reviewed': view['settings'], 'draft': {'dpi': [800, 800]}})
        assert mouse.dpi() == (800, 800)
        assert DevicePreferences(tmp_path / 'devices.json').restore_target(V2) == (800, 800)
    asyncio.run(check())


def test_a_reconnect_from_the_cached_read_does_not_trust_its_polling_rate(tmp_path, monkeypatch):
    """The cached read can be older than the rate a profile set since: the mouse is asked again."""
    for name in ('STEP_UP_SECONDS', 'STEP_DOWN_SECONDS', 'MIN_WRITE_INTERVAL_SECONDS'):
        monkeypatch.setattr(f'gillete.profile_polling.{name}', .01)

    class Mouse(SettingsMouse):
        def __enter__(self): return self
        def __exit__(self, *_): return None
        def require_normal_mode(self): assert self.values[(0, 0x84)] == bytes(2)

        def execute(self, command):
            fixed = {(5, 0x80): b'\1', (5, 0x81): b'\1\1', (7, 0x80): b'\0\xff'}
            return fixed.get((command.category, command.operation)) or super().execute(command)

        def _exchange(self, command):
            if (command.category, command.operation) == (0, 4):
                self.values[(0, 0x84)] = command.payload
            else:
                super()._exchange(command)

    async def check():
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        io = Mouse()
        io.values[(0, 0x84)] = bytes(2)
        fake = fake_mouse(monkeypatch, daemon, tmp_path)
        sessions.inspect(fake.device).settings['polling'] = io.values[(0, 0x85)].hex()  # The full read saw 1000 Hz.
        monkeypatch.setattr(sessions, 'transport', lambda *_: io)
        monkeypatch.setattr(sessions, 'Controls', Controls)
        cache: dict = {}
        for wanted, stored, cached in ((125, b'\x08', False), (1000, b'\1', True)):
            session, writer = fake.make()
            session.snapshot_cache, session.polling_target = cache, lambda _profile, hz=wanted: hz
            task = asyncio.create_task(session.run())
            await until(lambda now=session, hz=wanted: now.polling.current == hz and now.polling_writes)
            assert io.values[(0, 0x85)] == stored and session.cached_inspection is cached
            session.stop_requested.set()
            await asyncio.wait_for(task, 15)
            writer.close()
            assert not session.error
    asyncio.run(check())


def polling_session(hardware_call):
    return SimpleNamespace(device=SimpleNamespace(model=V2), polling_target=lambda _profile: 125, ready=True,
                           mode=SimpleNamespace(confirmed=True), engine=SimpleNamespace(profile=SimpleNamespace(id='p')),
                           polling_writes={}, action_error='', hardware_call=hardware_call)


def test_a_polling_rate_waits_until_the_mouse_is_known_to_be_in_driver_mode():
    """After a power cycle the receiver reports its link before the mouse was moved: it is in normal mode then."""
    session = polling_session(None)
    polling = ProfilePolling(session)
    session.mode.confirmed = False
    assert polling.wanted() is None
    session.mode.confirmed = True
    assert polling.wanted() == 125


@pytest.mark.parametrize('cause, kind', [(DeviceUnavailable('No reply'), WriteInterrupted),
                                         (ProtocolError('Settings readback mismatch'), RecoveryRequired)])
def test_a_mouse_that_sleeps_during_an_automatic_polling_write_is_not_given_up(cause, kind):
    """Nobody asked for that write. A mouse that answers and has the wrong value is still stopped for good."""
    def set_polling(_hz):
        raise RecoveryRequired('Settings recovery required: x.json') from cause

    async def check():
        async def hardware_call(call, *arguments):
            return call(*arguments)
        session = polling_session(hardware_call)
        with pytest.raises(ProtocolError) as ended:
            await ProfilePolling(session).apply(SimpleNamespace(set_polling=set_polling), 125)
        assert type(ended.value) is kind
        assert session_errors.retryable_session_error(ended.value) is (kind is WriteInterrupted)
        assert session.polling_writes  # The next session waits before it writes again.
    asyncio.run(check())


@pytest.mark.parametrize('refusals', [1, 2, 9])
def test_a_polling_rate_that_was_refused_is_tried_a_few_more_times(monkeypatch, refusals):
    for name in ('STEP_UP_SECONDS', 'STEP_DOWN_SECONDS', 'MIN_WRITE_INTERVAL_SECONDS'):
        monkeypatch.setattr(f'gillete.profile_polling.{name}', .001)

    async def check():
        async def hardware_call(call, *arguments):
            await asyncio.sleep(0)
            return call(*arguments)
        session = polling_session(hardware_call)
        polling, asked = ProfilePolling(session), []

        def set_polling(hz):
            asked.append(hz)
            if len(asked) <= refusals:
                raise DamagedReply('Every reply was damaged')
            return True
        watch = asyncio.create_task(polling.watch(SimpleNamespace(set_polling=set_polling)))
        await until(lambda: len(asked) == min(refusals + 1, 3))
        assert session.polling_writes  # A refused one may have been written and put back: it counts for the pause.
        await asyncio.sleep(.05)
        if refusals < 3:
            assert polling.current == 125 and session.action_error == '' and len(asked) == refusals + 1
        else:
            assert polling.current is None and session.action_error.endswith('was damaged') and len(asked) == 3
            polling.changed.set()  # Another profile, or the same one again.
            await until(lambda: len(asked) == 4)
        watch.cancel()
        await asyncio.gather(watch, return_exceptions=True)
    asyncio.run(check())


BACK_DOWN = struct.pack('<BBbbhh', 0x08, 0, 0, 0, 0, 0)  # A stored "mouse button 4": not a button in driver mode.


@pytest.mark.parametrize('uptime', [60, 4000])
def test_a_tap_from_before_the_takeover_never_ends_the_session(tmp_path, monkeypatch, uptime):
    """Its report is in normal mode. Right after a boot, too: the clock counts from there."""
    async def check():
        started = time.monotonic()
        clock = SimpleNamespace(monotonic=lambda: time.monotonic() - started + uptime)
        monkeypatch.setattr(input_stream, 'time', clock)
        monkeypatch.setattr(mode_watch, 'time', clock)
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        session, unused = fake_mouse(monkeypatch, daemon, tmp_path).make()
        unused.close()
        writers = two_inputs(monkeypatch, session)
        opened = session.inputs.open

        def open_and_tap():
            opened()
            writers['00'].send(BACK_DOWN)
            writers['00'].send(bytes(8))
        monkeypatch.setattr(session.inputs, 'open', open_and_tap)
        task = asyncio.create_task(session.run())
        await until(lambda: session.ready or task.done())
        await asyncio.sleep(.05)
        assert not task.done() and not session.error
        session.stop_requested.set()
        await asyncio.wait_for(task, 15)
        for writer in writers.values():
            writer.close()
    asyncio.run(check())
