"""The service pauses mice while the desktop session is inactive and resumes them after."""

import asyncio
import errno
from types import SimpleNamespace

import pytest

import gillete.service as service
from gillete.device_session import DeviceSession, seat_sensitive_error
from gillete.devices import Device
from gillete.focus import ProfileCoordinator
from gillete.keyboard_map import KeyboardLost, KeyboardMap
from gillete.model import MODELS
from gillete.profiles import Configuration, ProfileStore
from gillete.protocol import DeviceUnavailable, ProtocolError

MODEL = MODELS[0]
SESSION_PATH = '/org/freedesktop/login1/session/_33'


def ended(daemon, *, error, retryable=False, seat_sensitive=True, retry_reason=''):
    daemon.requested.add(MODEL)
    daemon.sessions[MODEL] = SimpleNamespace(ready=False, retryable=retryable, error=error, retry_reason=retry_reason,
                                             seat_sensitive=seat_sensitive, stop_requested=asyncio.Event())
    done = asyncio.get_running_loop().create_future()
    done.set_result(None)
    daemon.tasks[MODEL] = done


def ready_daemon(tmp_path, monkeypatch, created):
    daemon = service.Daemon(ProfileStore(tmp_path / 'profiles.json'))
    daemon.coordinator.available = daemon.sleep_monitor_ready = True
    monkeypatch.setattr(service, 'discover', lambda: [SimpleNamespace(model=MODEL)])

    class Session:
        ready, error = False, ''

        def __init__(self, *_args, trace_controls=False, seat_active=None):
            self.stop_requested = asyncio.Event()
            created.append(self)

        async def run(self):
            await self.stop_requested.wait()
    monkeypatch.setattr(service, 'DeviceSession', Session)
    return daemon


def session_bus(daemon, states):
    """Answer logind queries from a list of Active values, last one repeating."""
    calls = []

    async def busctl(*args):
        calls.append(args)
        if args[0] == 'call':
            return [SESSION_PATH]
        if args[-1] == 'Id':
            return '3'
        return states[0] if len(states) == 1 else states.pop(0)
    daemon.busctl = busctl
    return calls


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
        keymap.path, keymap.address, keymap.rules = '/unused', '0x1', {}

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
        daemon.seat_monitor_ready, daemon.seat_query = True, SESSION_PATH
        states = [False]
        session_bus(daemon, states)
        ended(daemon, error='Gillete function-key map was not retained by Hyprland')
        await daemon.supervise_once()
        state = daemon.status()['devices'][MODEL]
        assert state['requested'] and not created
        assert state['error'].startswith('Paused while the desktop session was inactive')
        assert daemon.status()['session_active'] is False
        daemon.retry_at[MODEL] = 0
        await daemon.supervise_once()
        assert not created and daemon.errors[MODEL].startswith('Paused')
        daemon.errors.clear()
        await daemon.supervise_once()
        assert daemon.errors[MODEL] == 'Waiting for the desktop session to become active'
        states[0] = True
        await daemon.refresh_seat()
        await daemon.supervise_once()
        assert len(created) == 1
        created[0].stop_requested.set()
        await daemon.tasks[MODEL]
    asyncio.run(check())


def test_failure_just_after_the_session_returns_still_retries(tmp_path, monkeypatch):
    # The device ACLs can come back a moment after logind reports the session active.
    async def check():
        daemon = ready_daemon(tmp_path, monkeypatch, [])
        daemon.seat_monitor_ready, daemon.seat_query = True, SESSION_PATH
        session_bus(daemon, [True])
        daemon.seat_changed_at = service.time.monotonic()
        ended(daemon, error="[Errno 13] Permission denied: '/dev/hidraw8'")
        await daemon.supervise_once()
        assert daemon.status()['devices'][MODEL]['requested']
    asyncio.run(check())


@pytest.mark.parametrize('case', ['no monitor', 'not seat sensitive', 'session steady'])
def test_other_permanent_failures_still_stop_the_mouse(tmp_path, monkeypatch, case):
    async def check():
        daemon = ready_daemon(tmp_path, monkeypatch, [])
        daemon.seat_monitor_ready = case != 'no monitor'
        daemon.seat_query = SESSION_PATH
        session_bus(daemon, [True])
        if case == 'not seat sensitive':
            daemon.seat_changed_at = service.time.monotonic()
        ended(daemon, error='Mouse identity changed', seat_sensitive=case != 'not seat sensitive')
        await daemon.supervise_once()
        assert not daemon.status()['devices'][MODEL]['requested']
        assert daemon.errors[MODEL] == 'Mouse identity changed'
    asyncio.run(check())


def test_session_going_inactive_releases_output_and_stops_sessions_but_keeps_requests(tmp_path):
    async def check():
        daemon = service.Daemon(ProfileStore(tmp_path / 'profiles.json'))
        daemon.seat_query = SESSION_PATH
        cancelled = []

        class Engine:
            async def cancel(self, *, preserve_pointer):
                cancelled.append(preserve_pointer)
        daemon.coordinator.engines['test'] = Engine()
        stop = asyncio.Event()
        daemon.requested.add(MODEL)
        daemon.sessions[MODEL] = SimpleNamespace(stop_requested=stop)
        states = [False]
        session_bus(daemon, states)
        await daemon.refresh_seat()
        assert stop.is_set() and cancelled == [False] and daemon.requested == {MODEL}
        assert daemon.seat_active is False and daemon.seat_changed_at is not None
        states[0] = True
        await daemon.refresh_seat()
        assert daemon.seat_active and cancelled == [False]
    asyncio.run(check())


def test_startup_mice_wait_for_an_active_session(tmp_path):
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        config = store.read()
        config.startup_models = [MODEL]
        store.save(config, expected_revision=0)
        daemon = service.Daemon(store)
        daemon.coordinator.available = daemon.sleep_monitor_ready = True
        daemon.seat_active = False
        commands = []

        async def command(data):
            commands.append(data)
        daemon._command = command
        await daemon.start_preferences()
        assert not commands
        daemon.seat_active = True
        await daemon.start_preferences()
        assert commands == [{'command': 'enable', 'model': MODEL}]
    asyncio.run(check())


def test_watcher_follows_property_signals_and_never_ends_the_service(tmp_path, monkeypatch):
    async def check():
        daemon = service.Daemon(ProfileStore(tmp_path / 'profiles.json'))
        monkeypatch.delenv('XDG_SESSION_ID', raising=False)
        states = [True, False]
        calls = session_bus(daemon, states)
        reader = asyncio.StreamReader()
        spawned = []

        class Monitor:
            stdout, returncode = reader, None
            def terminate(self): self.returncode = 0
            async def wait(self): return self.returncode

        async def spawn(*args, **kwargs):
            spawned.append(args)
            return Monitor()
        monkeypatch.setattr(service.asyncio, 'create_subprocess_exec', spawn)
        task = asyncio.create_task(daemon.watch_seat())
        try:
            reader.feed_data(b'signal member=NameAcquired\n')
            async with asyncio.timeout(1):
                while not daemon.seat_monitor_ready:
                    await asyncio.sleep(.001)
            assert daemon.seat_active and daemon.status()['session_monitor']
            assert f"path='{SESSION_PATH}'" in spawned[0][-1]
            assert ('get-property', 'org.freedesktop.login1', '/org/freedesktop/login1/session/auto',
                    'org.freedesktop.login1.Session', 'Id') in calls
            reader.feed_data(b'signal path=' + SESSION_PATH.encode() + b'; member=PropertiesChanged\n')
            async with asyncio.timeout(1):
                while daemon.seat_active:
                    await asyncio.sleep(.001)
            reader.feed_eof()
            async with asyncio.timeout(1):
                while daemon.seat_monitor_ready:
                    await asyncio.sleep(.001)
            # A lost monitor must not leave mice paused forever.
            assert daemon.seat_active and not task.done()
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    asyncio.run(check())


def test_a_button_held_during_a_restart_waits_and_retries(tmp_path):
    # A wake or reconnect often lands mid-click. Grabbing then would strand the
    # press, so the session refuses, but the mouse must stay requested.
    from gillete.device_session import ButtonsHeld, retryable_session_error

    class Source:
        info = SimpleNamespace(vendor=0x1532, product=0xB4)
        def active_keys(self): return [272]
        def grab(self): raise AssertionError('A held button must not be grabbed')
        def close(self): pass

    async def check():
        device = Device(MODEL, 'Test', '2.4 GHz', 0xB4, '/test', 'test')
        device.interfaces = [{'kind': 'input', 'path': '/dev/input/test'}]
        session = DeviceSession(device, ProfileCoordinator(Configuration()), tmp_path, None)
        import gillete.device_session as sessions
        original = sessions.InputDevice
        sessions.InputDevice = lambda _path: Source()
        try:
            with pytest.raises(ButtonsHeld) as caught:
                session.open_inputs()
        finally:
            sessions.InputDevice = original
        assert retryable_session_error(caught.value)
        assert "held: BTN_LEFT" in str(caught.value) and "replug" in str(caught.value)
    asyncio.run(check())


LOST = 'Gillete function-key map was not retained by Hyprland'


def supervised_mice(tmp_path, monkeypatch):
    """A daemon whose supervisor builds real sessions on faked hardware."""
    from test_service import compositor, fake_mouse
    daemon = service.Daemon(ProfileStore(tmp_path / 'profiles.json'))
    daemon.coordinator.available = daemon.sleep_monitor_ready = True
    desktop = compositor(daemon, tmp_path)
    mouse = fake_mouse(monkeypatch, daemon, tmp_path)
    monkeypatch.setattr(service, 'discover', lambda: [mouse.device])
    daemon.session_factory = mouse.factory
    daemon.requested.add(MODEL)
    return daemon, desktop, mouse


async def stop_all(daemon, mouse):
    for session, writer in mouse.made:
        session.stop_requested.set()
        writer.close()
    await asyncio.gather(*daemon.tasks.values(), return_exceptions=True)


def test_keymap_lost_with_the_session_active_keeps_the_mouse_and_rebuilds_it(tmp_path, monkeypatch):
    from test_service import until
    async def check():
        daemon, desktop, mouse = supervised_mice(tmp_path, monkeypatch)
        try:
            await daemon.supervise_once()
            first, _ = mouse.made[0]
            await until(lambda: first.ready)
            # A Hyprland config reload drops the virtual keymap and every bind.
            desktop.bindings.clear()
            first.output.lost.set_exception(KeyboardLost(LOST))
            await asyncio.wait_for(daemon.tasks[MODEL], 2)
            assert first.retryable and first.retry_reason == 'keymap'
            await daemon.supervise_once()
            state = daemon.status()['devices'][MODEL]
            assert state['requested'] and LOST in state['error'] and state['retry_in_ms'] > 0
            assert desktop.base() and daemon.status()['emergency_shortcut']  # Put back on the retry.
            await daemon.supervise_once()
            assert len(mouse.made) == 1  # Not before the backoff.
            daemon.retry_at[MODEL] = 0  # The backoff elapsed.
            await daemon.supervise_once()
            assert len(mouse.made) == 2
            second, _ = mouse.made[1]
            await until(lambda: second.ready)
        finally:
            await stop_all(daemon, mouse)
    asyncio.run(check())


@pytest.mark.parametrize('spacing, dropped', [(30, True), (41, False)])
def test_the_fourth_keymap_retry_within_two_minutes_drops_the_mouse(tmp_path, monkeypatch, spacing, dropped):
    from test_service import compositor
    async def check():
        daemon = ready_daemon(tmp_path, monkeypatch, [])
        compositor(daemon, tmp_path)
        now = [0.0]
        daemon.clock = lambda: now[0]
        for attempt in range(4):
            now[0] = attempt * spacing  # 0, 30, 60, 90 s, or 0, 41, 82, 123 s
            ended(daemon, error=LOST, retryable=True, seat_sensitive=True, retry_reason='keymap')
            await daemon.supervise_once()
            last = attempt == 3
            assert daemon.status()['devices'][MODEL]['requested'] is not (dropped and last)
        assert daemon.errors[MODEL] == (LOST + ' (repeated 4 times in 2 minutes)' if dropped else LOST)
    asyncio.run(check())


def test_a_keymap_loss_followed_by_an_unverified_cleanup_is_not_retried(tmp_path, monkeypatch):
    from test_service import until
    async def check():
        daemon, _, mouse = supervised_mice(tmp_path, monkeypatch)
        async def unverified(_self):
            raise RuntimeError('Keymap file could not be retired')
        monkeypatch.setattr(mouse.Output, 'restore_keyboard', unverified)
        try:
            await daemon.supervise_once()
            session, _ = mouse.made[0]
            await until(lambda: session.ready)
            session.output.lost.set_exception(KeyboardLost(LOST))
            await asyncio.wait_for(daemon.tasks[MODEL], 2)
            assert not session.retryable and not session.retry_reason
            await daemon.supervise_once()
            state = daemon.status()['devices'][MODEL]
            assert not state['requested'] and 'Keyboard map cleanup failed' in state['error']
        finally:
            await stop_all(daemon, mouse)
    asyncio.run(check())
