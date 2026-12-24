"""The service pauses mice while the desktop session is inactive and resumes them after."""

import asyncio
import errno
import shutil
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import gillete.service as service
from gillete.desktop_session import GioSeatMonitor
from gillete.device_session import DeviceSession
from gillete.session_errors import seat_sensitive_error
from gillete.devices import Device
from gillete.focus import ProfileCoordinator
from gillete.keyboard_map import KeyboardLost, KeyboardMap
from gillete.model import MODELS
from gillete.profiles import Configuration, ProfileStore
from gillete.protocol import DeviceUnavailable, ProtocolError
from service_helpers import until
from session_helpers import FakeSession, idle_mouse

MODEL = MODELS[0]


def ended(daemon, *, error, retryable=False, seat_sensitive=True, retry_reason=''):
    daemon.supervisor.requested.add(MODEL)
    daemon.supervisor.sessions[MODEL] = FakeSession(retryable=retryable, error=error, retry_reason=retry_reason,
                                                    seat_sensitive=seat_sensitive)
    done = asyncio.get_running_loop().create_future()
    done.set_result(None)
    daemon.supervisor.tasks[MODEL] = done


def ready_daemon(tmp_path, monkeypatch, created):
    daemon = service.Daemon(ProfileStore(tmp_path / 'profiles.json'))
    daemon.coordinator.available = daemon.sleep.ready = True
    monkeypatch.setattr('gillete.supervisor.discover', lambda: [idle_mouse(MODEL)])

    class Session(FakeSession):
        def __init__(self, device, *_args, trace_controls=False, seat_active=None):
            super().__init__(device)
            created.append(self)

        async def run(self):
            await self.stop_requested.wait()
    monkeypatch.setattr(service, 'DeviceSession', Session)
    return daemon


def session_state(daemon, active):
    """A connected monitor whose reads answer from this list, for tests that change it."""
    states = [active]

    async def read():
        return states[0]
    daemon.seat.monitor, daemon.seat.ready = SimpleNamespace(active=read), True
    return states


def test_only_lost_keyboard_and_denied_access_are_seat_sensitive():
    assert seat_sensitive_error(KeyboardLost('Gillete function-key map was not retained by Hyprland'))
    assert seat_sensitive_error(PermissionError(errno.EACCES, 'Permission denied'))
    assert seat_sensitive_error(OSError(errno.EPERM, 'Operation not permitted'))
    assert not seat_sensitive_error(OSError(errno.EIO, 'I/O error'))
    assert not seat_sensitive_error(ProtocolError('Mouse identity changed after inspection'))
    assert not seat_sensitive_error(RuntimeError('Virtual keyboard changed during keymap preparation'))


def test_keyboard_that_vanished_from_hyprland_is_reported_as_lost():
    async def check():
        keymap = KeyboardMap('gillete-virtual-input-00b4-' + '0' * 32, signature='test')
        keymap.compiled = SimpleNamespace(layout_names={'English (US)'})
        keymap.path, keymap.address, keymap.rules = Path('/unused'), '0x1', {}

        async def hyprctl(*args):
            return '{"keyboards": []}'
        keymap.hyprctl = hyprctl
        with pytest.raises(KeyboardLost, match='not retained'):
            await keymap.verify()
    asyncio.run(check())


def test_cleanup_failure_that_vetoes_a_retry_also_vetoes_the_seat_exception(tmp_path):
    async def check():
        device = Device(MODEL, 'Test', '2.4 GHz', 0xB4, '/test', 'test')
        session = DeviceSession(device, ProfileCoordinator(Configuration()), tmp_path, None)
        session.seat_sensitive = True
        session.cleanup_error('Session worker failed', DeviceUnavailable('gone'), allow_retry=True)
        assert session.seat_sensitive
        session.cleanup_error('Mode recovery retained at /x', ProtocolError('recovery'), allow_retry=True)
        assert not session.seat_sensitive
    asyncio.run(check())


def test_failure_while_the_session_is_inactive_keeps_the_mouse_and_resumes_it(tmp_path, monkeypatch):
    async def check():
        created = []
        daemon = ready_daemon(tmp_path, monkeypatch, created)
        states = session_state(daemon, False)
        ended(daemon, error='Gillete function-key map was not retained by Hyprland')
        await daemon.supervisor.step()
        state = daemon.status()['devices'][MODEL]
        assert state['requested'] and not created
        assert state['error'].startswith('Paused while the desktop session was inactive')
        assert daemon.status()['session_active'] is False
        daemon.supervisor.retries[MODEL].at = 0
        await daemon.supervisor.step()
        assert not created and daemon.supervisor.errors[MODEL].startswith('Paused')
        daemon.supervisor.errors.clear()
        await daemon.supervisor.step()
        assert daemon.supervisor.errors[MODEL] == 'Waiting for the desktop session to become active'
        daemon.supervisor.retries[MODEL].at = time.monotonic() + 600
        daemon.supervisor.wake.clear()
        states[0] = True
        await daemon.seat.refresh()
        assert daemon.supervisor.wake.is_set()  # Its return is enough: nothing waits for the next attempt.
        await daemon.supervisor.step()
        assert len(created) == 1
        created[0].stop_requested.set()
        await daemon.supervisor.tasks[MODEL]
    asyncio.run(check())


def test_failure_just_after_the_session_returns_still_retries(tmp_path, monkeypatch):
    # The device ACLs can come back a moment after logind reports the session active.
    async def check():
        daemon = ready_daemon(tmp_path, monkeypatch, [])
        session_state(daemon, True)
        daemon.seat.changed_at = time.monotonic()
        ended(daemon, error="[Errno 13] Permission denied: '/dev/hidraw8'")
        await daemon.supervisor.step()
        assert daemon.status()['devices'][MODEL]['requested']
    asyncio.run(check())


@pytest.mark.parametrize('case', ['no monitor', 'not seat sensitive', 'session steady'])
def test_other_permanent_failures_still_stop_the_mouse(tmp_path, monkeypatch, case):
    async def check():
        daemon = ready_daemon(tmp_path, monkeypatch, [])
        session_state(daemon, True)
        daemon.seat.ready = case != 'no monitor'
        if case == 'not seat sensitive':
            daemon.seat.changed_at = time.monotonic()
        ended(daemon, error='Mouse identity changed', seat_sensitive=case != 'not seat sensitive')
        await daemon.supervisor.step()
        assert not daemon.status()['devices'][MODEL]['requested']
        assert daemon.supervisor.errors[MODEL] == 'Mouse identity changed'
    asyncio.run(check())


def test_session_going_inactive_releases_output_and_stops_sessions_but_keeps_requests(tmp_path):
    async def check():
        daemon = service.Daemon(ProfileStore(tmp_path / 'profiles.json'))
        cancelled = []

        class Engine:
            ledger = None

            async def cancel(self, *, preserve_pointer):
                cancelled.append(preserve_pointer)
        engine: Any = Engine()
        daemon.coordinator.engines['test'] = engine
        stop = asyncio.Event()
        daemon.supervisor.requested.add(MODEL)
        daemon.supervisor.sessions[MODEL] = FakeSession(stop_requested=stop)
        states = session_state(daemon, False)
        await daemon.seat.refresh()
        assert stop.is_set() and cancelled == [False] and daemon.supervisor.requested == {MODEL}
        assert daemon.seat.active is False and daemon.seat.changed_at is not None
        states[0] = True
        await daemon.seat.refresh()
        assert daemon.seat.active and cancelled == [False]
    asyncio.run(check())


def test_startup_mice_wait_for_an_active_session(tmp_path):
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        config = store.read()
        config.startup_models = [MODEL]
        store.save(config, expected_revision=0)
        daemon = service.Daemon(store)
        daemon.coordinator.available = daemon.sleep.ready = True
        daemon.seat.active = False
        commands = []

        async def enable(model, _wanted):
            commands.append(model)
        daemon.startup.enable = enable
        await daemon.startup.apply()
        assert not commands
        daemon.seat.active = True
        await daemon.startup.apply()
        assert commands == [MODEL]
    asyncio.run(check())


@pytest.fixture
def logind(tmp_path):
    if shutil.which('dbus-daemon') is None:
        pytest.skip('dbus-daemon is not installed')
    from fake_logind import Logind, private_bus
    with private_bus(tmp_path) as address:
        yield SimpleNamespace(address=address, service=Logind(address), Logind=Logind)


def followed(tmp_path, monkeypatch, logind):
    monkeypatch.setattr('gillete.desktop_session.SEAT_RETRY_SECONDS', .05)
    daemon = service.Daemon(ProfileStore(tmp_path / 'profiles.json'))
    daemon.seat.factory = lambda: GioSeatMonitor(bus_address=logind.address)
    return daemon


@pytest.mark.parametrize('session_id', ['', '7'])
def test_the_session_is_followed_over_the_system_bus(tmp_path, monkeypatch, logind, session_id):
    async def check():
        monkeypatch.setenv('XDG_SESSION_ID', session_id)
        daemon = followed(tmp_path, monkeypatch, logind)
        task = asyncio.create_task(daemon.seat.run())
        try:
            await until(lambda: daemon.seat.ready)
            assert daemon.seat.active and daemon.status()['session_monitor']
            asked = [arguments for _path, member, arguments in logind.service.calls if member == 'GetSession']
            assert asked == [(session_id or '3',)]  # The service's own session, or the display session.
            logind.service.announce(False)
            await until(lambda: not daemon.seat.active)
            logind.service.announce(True)
            await until(lambda: daemon.seat.active)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert not daemon.seat.ready
    asyncio.run(check())


def test_a_forged_change_signal_cannot_pause_the_mice(tmp_path, monkeypatch, logind):
    async def check():
        from fake_logind import SESSION, GLib, connect
        daemon = followed(tmp_path, monkeypatch, logind)
        task = asyncio.create_task(daemon.seat.run())
        try:
            await until(lambda: daemon.seat.ready)
            forger = connect(logind.address)
            changes = GLib.Variant('(sa{sv}as)', (SESSION, {'Active': GLib.Variant('b', False)}, []))
            forger.emit_signal(None, logind.service.path, 'org.freedesktop.DBus.Properties', 'PropertiesChanged', changes)
            forger.emit_signal(daemon.seat.monitor.unique_name, logind.service.path, 'org.freedesktop.DBus.Properties',
                               'PropertiesChanged', changes)
            forger.flush_sync(None)
            logind.service.announce()  # Sent after both, so they have been handled once this is.
            before = len(logind.service.calls)
            await until(lambda: len(logind.service.calls) > before)
            assert daemon.seat.active
            forger.close_sync(None)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    asyncio.run(check())


def test_a_lost_monitor_never_leaves_mice_paused_and_is_opened_again(tmp_path, monkeypatch, logind, caplog):
    async def check():
        daemon = followed(tmp_path, monkeypatch, logind)
        logind.service.active = False
        task = asyncio.create_task(daemon.seat.run())
        try:
            await until(lambda: daemon.seat.ready and not daemon.seat.active)
            woken = []
            monkeypatch.setattr(daemon.seat, 'on_active', lambda: woken.append(1))
            opened, daemon.seat.factory = [], refuse(daemon.seat.factory)
            daemon.seat.monitor.connection.close_sync(None)
            await until(lambda: not daemon.seat.ready)
            assert daemon.seat.active and woken == [1] and not task.done()  # The mice do not wait for their next retry.
            daemon.seat.factory = lambda: opened.append(1) or GioSeatMonitor(bus_address=logind.address)
            await until(lambda: daemon.seat.ready)
            assert opened and not daemon.seat.active
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert 'Desktop session changes are not followed right now' in caplog.text
    asyncio.run(check())


def refuse(_factory):
    return lambda: GioSeatMonitor(bus_address='unix:path=/nonexistent/bus')


@pytest.mark.parametrize('fault, reason', [('path', 'Unexpected desktop session path'), ('active', 'Unexpected desktop session state')])
def test_an_answer_that_is_not_logind_shaped_is_refused(tmp_path, monkeypatch, logind, fault, reason):
    async def check():
        daemon = followed(tmp_path, monkeypatch, logind)
        setattr(logind.service, fault, {'path': '/elsewhere', 'active': 'yes'}[fault])
        assert reason in await asyncio.wait_for(daemon.seat.follow(), 10)
        assert daemon.seat.active and not daemon.seat.ready
    asyncio.run(check())


def test_a_state_that_cannot_be_read_does_not_excuse_a_failure(tmp_path, caplog):
    async def check():
        daemon = service.Daemon(ProfileStore(tmp_path / 'profiles.json'))

        async def unreadable():
            raise TimeoutError('logind did not answer')
        daemon.seat.monitor, daemon.seat.ready = SimpleNamespace(active=unreadable), True
        assert not await daemon.seat.interrupted()
        assert 'logind did not answer' in caplog.text
    asyncio.run(check())


def test_a_button_held_during_a_restart_waits_and_retries(tmp_path, monkeypatch):
    # A wake or reconnect often lands mid-click. Grabbing then would strand the
    # press, so the session refuses, but the mouse must stay requested.
    from gillete.session_errors import ButtonsHeld, retryable_session_error

    class Source:
        info = SimpleNamespace(vendor=0x1532, product=0xB4)
        def active_keys(self): return [272]
        def grab(self): raise AssertionError('A held button must not be grabbed')
        def close(self): pass

    async def check():
        device = Device(MODEL, 'Test', '2.4 GHz', 0xB4, '/test', 'test')
        device.interfaces = [{'kind': 'input', 'path': '/dev/input/test'}]
        session = DeviceSession(device, ProfileCoordinator(Configuration()), tmp_path, None)
        monkeypatch.setattr('gillete.mouse_inputs.InputDevice', lambda _path: Source())
        with pytest.raises(ButtonsHeld) as caught:
            session.inputs.open()
        assert retryable_session_error(caught.value)
        assert "held: BTN_LEFT" in str(caught.value) and "replug" in str(caught.value)
    asyncio.run(check())


LOST = 'Gillete function-key map was not retained by Hyprland'


def supervised_mice(tmp_path, monkeypatch):
    """A daemon whose supervisor builds real sessions on faked hardware."""
    from service_helpers import compositor, fake_mouse
    daemon = service.Daemon(ProfileStore(tmp_path / 'profiles.json'))
    daemon.coordinator.available = daemon.sleep.ready = True
    desktop = compositor(daemon, tmp_path)
    mouse = fake_mouse(monkeypatch, daemon, tmp_path)
    monkeypatch.setattr('gillete.supervisor.discover', lambda: [mouse.device])
    daemon.session_factory = mouse.factory
    daemon.supervisor.requested.add(MODEL)
    return daemon, desktop, mouse


async def stop_all(daemon, mouse):
    for session, writer in mouse.made:
        session.stop_requested.set()
        writer.close()
    await asyncio.gather(*daemon.supervisor.tasks.values(), return_exceptions=True)


def test_keymap_lost_with_the_session_active_keeps_the_mouse_and_rebuilds_it(tmp_path, monkeypatch):
    from service_helpers import until
    async def check():
        daemon, desktop, mouse = supervised_mice(tmp_path, monkeypatch)
        try:
            await daemon.supervisor.step()
            first, _ = mouse.made[0]
            await until(lambda: first.ready)
            # A Hyprland config reload drops the virtual keymap and every bind.
            desktop.bindings.clear()
            first.output.lost.set_exception(KeyboardLost(LOST))
            await asyncio.wait_for(daemon.supervisor.tasks[MODEL], 15)
            assert first.retryable and first.retry_reason == 'keymap'
            await daemon.supervisor.step()
            state = daemon.status()['devices'][MODEL]
            assert state['requested'] and LOST in state['error'] and state['retry_in_ms'] > 0
            assert desktop.base() and daemon.status()['emergency_shortcut']  # Put back on the retry.
            await daemon.supervisor.step()
            assert len(mouse.made) == 1  # Not before the backoff.
            daemon.supervisor.retries[MODEL].at = 0  # The backoff elapsed.
            await daemon.supervisor.step()
            assert len(mouse.made) == 2
            second, _ = mouse.made[1]
            await until(lambda: second.ready)
        finally:
            await stop_all(daemon, mouse)
    asyncio.run(check())


@pytest.mark.parametrize('spacing, dropped', [(30, True), (41, False)])
def test_the_fourth_keymap_retry_within_two_minutes_drops_the_mouse(tmp_path, monkeypatch, spacing, dropped):
    from service_helpers import compositor
    async def check():
        daemon = ready_daemon(tmp_path, monkeypatch, [])
        compositor(daemon, tmp_path)
        now = [0.0]
        daemon.supervisor.clock = lambda: now[0]
        for attempt in range(4):
            now[0] = attempt * spacing  # 0, 30, 60, 90 s, or 0, 41, 82, 123 s
            ended(daemon, error=LOST, retryable=True, seat_sensitive=True, retry_reason='keymap')
            await daemon.supervisor.step()
            last = attempt == 3
            assert daemon.status()['devices'][MODEL]['requested'] is not (dropped and last)
        assert daemon.supervisor.errors[MODEL] == (LOST + ' (repeated 4 times in 2 minutes)' if dropped else LOST)
    asyncio.run(check())


@pytest.mark.parametrize('held, kept', [(2, True), (1, False)])
def test_reloads_that_were_each_repaired_never_drop_the_mouse(tmp_path, monkeypatch, held, kept):
    """Somebody edits hyprland.conf: every save of it takes the keymap away again."""
    from service_helpers import compositor
    async def check():
        created = []
        daemon = ready_daemon(tmp_path, monkeypatch, created)
        supervisor, now = daemon.supervisor, [0.0]
        compositor(daemon, tmp_path)
        supervisor.clock = lambda: now[0]
        supervisor.requested.add(MODEL)
        for reload in range(8):
            supervisor.retries[MODEL].at = 0  # The backoff elapsed.
            await supervisor.step()
            if MODEL not in supervisor.requested:
                break
            session = created[reload]
            session.ready = True
            await supervisor.step()
            now[0] += held
            session.retry_reason = 'keymap'
            session.fail(LOST)
            await supervisor.tasks[MODEL]
            await supervisor.step()
        assert (MODEL in supervisor.requested) is kept and len(created) == (8 if kept else 4)
    asyncio.run(check())


def test_the_older_of_two_answers_about_the_session_never_counts_last(tmp_path):
    """A failed mouse asks logind while a console switch is being read, and that read began first."""
    async def check():
        daemon = service.Daemon(ProfileStore(tmp_path / 'profiles.json'))
        late, asked = asyncio.Event(), []

        async def read():
            asked.append(None)
            if len(asked) > 1:
                return False
            await late.wait()
            return True
        daemon.seat.monitor, daemon.seat.ready = SimpleNamespace(active=read), True
        both = asyncio.gather(daemon.seat.refresh(), daemon.seat.refresh())
        await asyncio.sleep(.01)
        late.set()
        await both
        assert len(asked) == 2 and not daemon.seat.active
    asyncio.run(check())


def test_a_keymap_loss_followed_by_an_unverified_cleanup_is_not_retried(tmp_path, monkeypatch):
    from service_helpers import until
    async def check():
        daemon, _, mouse = supervised_mice(tmp_path, monkeypatch)
        async def unverified(_self):
            raise RuntimeError('Keymap file could not be retired')
        monkeypatch.setattr(mouse.Output, 'restore_keyboard', unverified)
        try:
            await daemon.supervisor.step()
            session, _ = mouse.made[0]
            await until(lambda: session.ready)
            session.output.lost.set_exception(KeyboardLost(LOST))
            await asyncio.wait_for(daemon.supervisor.tasks[MODEL], 15)
            assert not session.retryable and not session.retry_reason
            await daemon.supervisor.step()
            state = daemon.status()['devices'][MODEL]
            assert not state['requested'] and 'Keyboard map cleanup failed' in state['error']
        finally:
            await stop_all(daemon, mouse)
    asyncio.run(check())
