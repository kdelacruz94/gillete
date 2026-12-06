import asyncio
import json
import signal
import time
from types import SimpleNamespace

import pytest

from gillete.compile_onboard import CONTROL_IDS
from gillete.device_controls import Controls, restore_setting
from gillete.device_session import DeviceSession
from gillete.devices import Device
from gillete.emergency import EmergencyShortcut
from gillete.focus import ProfileCoordinator
from gillete.hardware import Snapshot
from gillete.model import MODELS
from gillete.onboard import Location
from gillete.profiles import Configuration, ProfileStore, Window
from gillete.protocol import ProtocolError
from gillete.service import Daemon, request


def test_session_rejects_unreachable_shift_before_output_or_input_ownership(tmp_path, monkeypatch):
    import gillete.device_session as sessions
    from gillete.model import Action, Layers, Profile
    device = Device(MODELS[1], 'Test', '2.4 GHz', 0xE8, '/test', 'test')
    snapshot = Snapshot(0xE8, device.model, 'test', 1, (1,), 1, set(CONTROL_IDS[device.model].values()),
                        {Location(1, c, l): bytes((1, c, 0)) + bytes.fromhex('0202001e000000')
                         for c in CONTROL_IDS[device.model].values() for l in (0, 1)}, {})
    monkeypatch.setattr(sessions, 'inspect', lambda _: snapshot)
    def forbidden(*_): raise AssertionError('Preflight must precede input/output ownership')
    monkeypatch.setattr(sessions, 'UInputOutput', forbidden)
    monkeypatch.setattr(sessions, 'transport', forbidden)
    async def check():
        config = Configuration(profiles={'default': Profile('default', 'Default', Layers(
            shifted={'side_1': Action('keys', keys=('KEY_F23',))}))})
        coordinator = ProfileCoordinator(config)
        coordinator.available = True
        session = DeviceSession(device, coordinator, tmp_path, None)
        monkeypatch.setattr(session, 'open_inputs', forbidden)
        await session.run()
        assert 'HyperShift configuration needs attention' in session.error and not session.ready
        assert not list(tmp_path.glob('*.json'))
        # The same validation also protects live config reloads and pins.
        config.profiles['default'].common.normal['ring_finger'] = Action('hypershift', playback='held')
        session.validate_profiles(config)
        config.profiles['default'].common.normal.clear()
        with pytest.raises(ProtocolError, match='HyperShift configuration'):
            session.validate_profiles(config)
    asyncio.run(check())


@pytest.mark.parametrize('fail_keyboard_setup', [False, True])
def test_session_restores_mode_and_releases_inputs_even_if_output_close_fails(tmp_path, monkeypatch, fail_keyboard_setup):
    import gillete.device_session as sessions
    device = Device(MODELS[1], 'Test', '2.4 GHz', 0xE8, '/test', 'test')
    snapshot = Snapshot(0xE8, device.model, 'test', 1, (1,), 1, set(CONTROL_IDS[device.model].values()),
                        {Location(1, c, l): bytes((1, c, 0)) + bytes.fromhex('0202001e000000')
                         for c in CONTROL_IDS[device.model].values() for l in (0, 1)}, {})
    class IO:
        product = 0xE8
        mode = bytes(2)
        closed = False
        def __enter__(self): return self
        def __exit__(self): self.closed = True
        def device_serial(self): return 'test'
        def execute(self, command): return self.mode
        def _exchange(self, command): self.mode = command.payload
    io = IO()
    class Output:
        def __init__(self, suffix): pass
        async def prepare_keyboard(self):
            if fail_keyboard_setup:
                raise RuntimeError('Keymap setup failure')
        async def restore_keyboard(self): pass
        def close(self): raise OSError('Output unavailable')
    source = SimpleNamespace(closed=False)
    def close_source(): source.closed = True
    source.close = close_source
    monkeypatch.setattr(sessions, 'inspect', lambda _: snapshot)
    monkeypatch.setattr(sessions, 'transport', lambda _: io)
    monkeypatch.setattr(sessions, 'UInputOutput', Output)
    async def check():
        coordinator = ProfileCoordinator(Configuration())
        coordinator.available = True
        async def fail_attach(*_): raise RuntimeError('Attach failure')
        monkeypatch.setattr(coordinator, 'attach', fail_attach)
        session = DeviceSession(device, coordinator, tmp_path, None)
        monkeypatch.setattr(session, 'open_inputs', lambda: session.evdev.append(source))
        await session.run()
        if fail_keyboard_setup:
            assert io.mode == bytes(2) and not io.closed and not source.closed
            assert 'Keymap setup failure' in session.error and 'Output close failed' in session.error
            assert not list(tmp_path.glob('mode-*.json'))
            return
        assert io.mode == bytes(2) and io.closed and source.closed
        assert 'Attach failure' in session.error and 'Output close failed' in session.error
        journal = next(tmp_path.glob('mode-*.json'))
        assert json.loads(journal.read_text())['status'] == 'normal-mode-restored'
    asyncio.run(check())


def test_daemon_starts_disabled_and_manual_pin_is_durable(tmp_path):
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        daemon = Daemon(store)
        assert all(not d['requested'] and not d['active'] for d in daemon.status()['devices'].values())
        await daemon.command({'command': 'pin', 'model': MODELS[0], 'profile': 'default'})
        assert store.read().pinned == {MODELS[0]: 'default'}
        await daemon.command({'command': 'pin', 'model': MODELS[0], 'profile': 'automatic'})
        assert store.read().pinned == {}
        with pytest.raises(ValueError, match='monitoring'):
            await daemon.command({'command': 'enable', 'model': MODELS[0]})
    asyncio.run(check())


def test_pending_focus_blocks_enable_and_saved_startup_until_details_settle(tmp_path):
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        config = store.read()
        config.startup_models = [MODELS[0]]
        store.save(config, expected_revision=0)
        daemon = Daemon(store)
        daemon.sleep_monitor_ready = True
        await daemon.coordinator.focus_changed(Window('one', 'app'))
        await daemon.coordinator.focus_event(moved=True)
        installs = []
        async def install(): installs.append(True)
        daemon.emergency.install = install
        with pytest.raises(ValueError, match='current focus'):
            await daemon.command({'command': 'enable', 'model': MODELS[1]})
        await daemon.start_preferences()
        assert not daemon.requested and not installs and daemon.startup_pending == {MODELS[0]}
        assert daemon.status()['focus_available'] and daemon.status()['focus_pending']
        await daemon.coordinator.focus_changed(Window('two', 'other'), revision=daemon.coordinator.focus_revision)
        await daemon.start_preferences()
        assert daemon.requested == {MODELS[0]} and installs == [True]
        assert not daemon.status()['focus_pending']
    asyncio.run(check())


def test_stop_during_keyboard_setup_never_takes_mouse_ownership(tmp_path, monkeypatch):
    import gillete.device_session as sessions
    device = Device(MODELS[1], 'Test', '2.4 GHz', 0xE8, '/test', 'test')
    snapshot = Snapshot(0xE8, device.model, 'test', 1, (1,), 1, set(CONTROL_IDS[device.model].values()),
                        {Location(1, c, l): bytes((1, c, 0)) + bytes.fromhex('0202001e000000')
                         for c in CONTROL_IDS[device.model].values() for l in (0, 1)}, {})
    monkeypatch.setattr(sessions, 'inspect', lambda _: snapshot)
    def forbidden(*_): raise AssertionError('Cancelled startup must not open/grab/change mouse mode')
    monkeypatch.setattr(sessions, 'transport', forbidden)
    async def check():
        started, finish = asyncio.Event(), asyncio.Event()
        released = []
        class Output:
            def __init__(self, suffix): pass
            async def prepare_keyboard(self):
                started.set()
                await finish.wait()
            async def restore_keyboard(self): released.append('keyboard restored')
            def close(self): released.append('closed')
        monkeypatch.setattr(sessions, 'UInputOutput', Output)
        coordinator = ProfileCoordinator(Configuration())
        coordinator.available = True
        session = DeviceSession(device, coordinator, tmp_path, None)
        monkeypatch.setattr(session, 'open_inputs', forbidden)
        task = asyncio.create_task(session.run())
        await asyncio.wait_for(started.wait(), 1)
        session.stop_requested.set()
        finish.set()
        await asyncio.wait_for(task, 1)
        assert released == ['closed', 'keyboard restored']
        assert not session.ready and not session.error and not list(tmp_path.iterdir())
    asyncio.run(check())


def test_existing_emergency_binding_is_never_overwritten(tmp_path):
    async def check():
        shortcut = EmergencyShortcut(SimpleNamespace(signature='test'), receipt=tmp_path / 'emergency.json')
        calls = []
        async def hyprctl(*args):
            calls.append(args)
            return json.dumps([{'key': 'Pause', 'modmask': 12, 'dispatcher': 'exec', 'arg': 'user-command'}])
        shortcut.hyprctl = hyprctl
        with pytest.raises(RuntimeError, match='already bound'):
            await shortcut.install()
        shortcut.installed = True
        await shortcut.remove()
        assert all(c == ('-j', 'binds') for c in calls)
    asyncio.run(check())


def test_lua_emergency_binding_is_verified_recovered_and_removed(tmp_path):
    async def check():
        shortcut = EmergencyShortcut(SimpleNamespace(signature='test'), receipt=tmp_path / 'emergency.json')
        bindings = []
        async def hyprctl(*args):
            if args == ('-j', 'binds'):
                return json.dumps(bindings)
            assert args[0] == 'eval'
            if args[1].startswith('hl.bind('):
                bindings.append({'key': 'Pause', 'modmask': 12, 'description': shortcut.description,
                                 'dispatcher': 'HL.Dispatcher(exec_cmd)', 'arg': '179'})
            elif args[1].startswith('hl.unbind('):
                bindings.clear()
            return 'ok\n'
        shortcut.hyprctl = hyprctl
        await shortcut.install()
        assert shortcut.installed and bindings
        recovered = EmergencyShortcut(SimpleNamespace(signature='test'), receipt=shortcut.receipt)
        recovered.hyprctl = hyprctl
        await recovered.install()
        await recovered.remove()
        assert not bindings and not shortcut.receipt.exists()
    asyncio.run(check())


def test_uncertain_device_setting_is_rolled_back_and_journal_is_recoverable(tmp_path):
    class IO:
        product = 0xE8
        current = b'\1\0'
        fail = True
        def device_serial(self): return 'test'
        def execute(self, command): return self.current
        def _exchange(self, command):
            self.current = command.payload
            if self.fail:
                self.fail = False
                raise TimeoutError('ACK lost after write')
    io = IO()
    controls = Controls(io, SimpleNamespace(serial='test'), tmp_path)
    with pytest.raises(TimeoutError):
        controls.write_checked(2, 0x30, 0xB0, b'\1\0', b'\1\1', b'\1\0')
    assert io.current == b'\1\0'
    path = next(tmp_path.glob('setting-*.json'))
    document = json.loads(path.read_text())
    assert document['status'] == 'rolled-back-readback-verified'
    io.current = b'\1\2'
    restore_setting(io, path, document)
    assert io.current == b'\1\0'


def test_saved_startup_waits_for_monitors_and_disable_cancels_pending_choice(tmp_path):
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        config = store.read()
        config.startup_models = list(MODELS)
        store.save(config, expected_revision=0)
        daemon = Daemon(store)
        installs = []
        async def install(): installs.append(True)
        daemon.emergency.install = install
        await daemon.start_preferences()
        assert not daemon.requested and not installs
        await daemon.command({'command': 'disable', 'model': MODELS[0]})
        daemon.sleep_monitor_ready = True
        await daemon.start_preferences()
        assert not daemon.requested
        daemon.coordinator.available = True
        daemon.suspended = True
        await daemon.start_preferences()
        assert not daemon.requested
        daemon.suspended = False
        await daemon.start_preferences()
        assert daemon.requested == {MODELS[1]} and len(installs) == 1
        await daemon.start_preferences()
        assert len(installs) == 1 and not daemon.startup_pending
        # User startup choices persist; live disabling does not silently rewrite them.
        assert store.read().startup_models == list(MODELS)
    asyncio.run(check())


def test_startup_failure_is_visible_and_never_retried_without_explicit_enable(tmp_path):
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        config = store.read()
        config.startup_models = [MODELS[0]]
        store.save(config, expected_revision=0)
        daemon = Daemon(store)
        daemon.coordinator.available = daemon.sleep_monitor_ready = True
        attempts = []
        async def conflict():
            attempts.append(True)
            raise RuntimeError('Emergency shortcut already bound')
        daemon.emergency.install = conflict
        await daemon.start_preferences()
        await daemon.start_preferences()
        assert len(attempts) == 1 and not daemon.requested and not daemon.startup_pending
        assert 'already bound' in daemon.status()['devices'][MODELS[0]]['error']
        with pytest.raises(ValueError, match='different profile'):
            await daemon.command({'command': 'enable', 'model': MODELS[1], 'config_path': '/different.json'})
        assert len(attempts) == 1
    asyncio.run(check())


def test_focus_change_during_startup_enable_keeps_both_mice_waiting(tmp_path):
    # Seen 2026-12-02 at login: focus moved while the first mouse installed the
    # emergency shortcut, and both saved startup mice were dropped for good.
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        config = store.read()
        config.startup_models = list(MODELS)
        store.save(config, expected_revision=0)
        daemon = Daemon(store)
        daemon.sleep_monitor_ready = True
        await daemon.coordinator.focus_changed(Window('one', 'app'))
        installs = []
        async def install():
            installs.append(True)
            if len(installs) == 1:
                await daemon.coordinator.focus_event(moved=True)
        daemon.emergency.install = install
        await daemon.start_preferences()
        assert not daemon.requested and daemon.startup_pending == set(MODELS)
        assert not any(d['error'] for d in daemon.status()['devices'].values())
        await daemon.coordinator.focus_changed(Window('two', 'other'), revision=daemon.coordinator.focus_revision)
        await daemon.start_preferences()
        assert daemon.requested == set(MODELS) and not daemon.startup_pending
    asyncio.run(check())


def test_cancelling_startup_waits_for_shortcut_ownership_before_cleanup(tmp_path):
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        config = store.read()
        config.startup_models = [MODELS[1]]
        store.save(config, expected_revision=0)
        daemon = Daemon(store)
        daemon.sleep_monitor_ready = daemon.coordinator.available = True
        started, finish = asyncio.Event(), asyncio.Event()
        installed = []
        async def install():
            started.set()
            await finish.wait()
            installed.append(True)
        daemon.emergency.install = install
        task = asyncio.create_task(daemon.start_preferences())
        await started.wait()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done() and not daemon.requested
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert installed == [True] and not daemon.requested
    asyncio.run(check())


def test_focus_loss_rejects_new_input_before_it_can_start_an_action(tmp_path):
    from gillete.reports import Frame
    async def check():
        session = DeviceSession(SimpleNamespace(), ProfileCoordinator(Configuration()), tmp_path, None)
        seen = []
        async def feed(frame): seen.append(frame)
        session.frames.put_nowait((time.monotonic(), 0, Frame('pointer', frozenset({'left_click'}))))
        with pytest.raises(ProtocolError, match='focus monitoring'):
            await session.process_frames(SimpleNamespace(feed=feed))
        assert not seen
    asyncio.run(check())


def test_suspend_monitor_cancels_held_output_and_resume_does_not_restart_macro(tmp_path, monkeypatch):
    import gillete.service as services
    from gillete.engine import Engine
    from gillete.macros import KeyLedger, RecordingOutput
    from gillete.model import Action, Layers, Profile
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        profile = Profile('default', 'Default', Layers(normal={
            'side_1': Action('turbo', keys=('KEY_1',), playback='toggle', press_ms=500, interval_ms=1000)}))
        daemon.coordinator.config.profiles['default'] = profile
        output = RecordingOutput()
        engine = Engine(MODELS[0], profile, KeyLedger(output))
        await daemon.coordinator.attach('test', engine)
        daemon.requested.add(MODELS[0])
        stop = asyncio.Event()
        daemon.sessions[MODELS[0]] = SimpleNamespace(stop_requested=stop)
        await engine.press('side_1')
        await engine.release('side_1')
        await asyncio.sleep(0)
        assert engine.macros.jobs and engine.ledger.holders
        reader = asyncio.StreamReader()
        class Monitor:
            stdout, returncode = reader, None
            def terminate(self): self.returncode = 0
            async def wait(self): return self.returncode
        monitor = Monitor()
        async def spawn(*args, **kwargs):
            assert args[:2] == ('dbus-monitor', '--system')
            return monitor
        monkeypatch.setattr(services.asyncio, 'create_subprocess_exec', spawn)
        task = asyncio.create_task(daemon.watch_sleep())
        try:
            reader.feed_data(b'signal member=NameAcquired\nboolean true\n')
            await asyncio.wait_for(stop.wait(), 1)
            assert daemon.suspended and daemon.sleep_monitor_ready
            assert not engine.macros.jobs and not engine.ledger.holders
            count = len(output.events)
            reader.feed_data(b'boolean false\n')
            async with asyncio.timeout(1):
                while daemon.suspended:
                    await asyncio.sleep(.001)
            assert stop.is_set() and len(output.events) == count and not engine.macros.jobs
            assert daemon.requested == {MODELS[0]}  # Supervisor may create a new, empty session.
        finally:
            reader.feed_eof()
            with pytest.raises(RuntimeError, match='Suspend monitor disconnected'):
                await task
        assert not daemon.sleep_monitor_ready and not daemon.requested
        assert monitor.returncode == 0
    asyncio.run(check())


def test_real_service_socket_startup_config_identity_and_orderly_shutdown(tmp_path, monkeypatch):
    import gillete.service as services
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        config = store.read()
        config.startup_models = [MODELS[1]]
        store.save(config, expected_revision=0)
        daemon = Daemon(store)
        ready = asyncio.Event()
        restored = []
        class Session:
            def __init__(self, device, *_args, trace_controls=False):
                assert not trace_controls
                self.ready = False
                self.engine = None
                self.error = ''
                self.stop_requested = asyncio.Event()
            async def run(self):
                self.ready = True
                ready.set()
                try:
                    await self.stop_requested.wait()
                finally:
                    self.ready = False
                    restored.append(True)
        async def focus():
            daemon.coordinator.available = True
            await asyncio.Future()
        async def sleep_monitor():
            daemon.sleep_monitor_ready = True
            await asyncio.Future()
        shortcut = []
        async def install(): shortcut.append('installed')
        async def remove(): shortcut.append('removed')
        monkeypatch.setattr(services, 'DeviceSession', Session)
        monkeypatch.setattr(services, 'discover', lambda: [SimpleNamespace(model=MODELS[1])])
        daemon.focus.run = focus
        daemon.watch_sleep = sleep_monitor
        daemon.emergency.install, daemon.emergency.remove = install, remove
        path = tmp_path / 'runtime/control.sock'
        task = asyncio.create_task(daemon.run(path))
        try:
            await asyncio.wait_for(ready.wait(), 3)
            state = await request('status', path=path, config_path=store.path)
            assert state['devices'][MODELS[1]]['active'] and not state['devices'][MODELS[0]]['requested']
            with pytest.raises(RuntimeError, match='different profile'):
                await request('disable', model=MODELS[1], path=path, config_path=tmp_path / 'other.json')
            assert not restored
            await request('shutdown', path=path, config_path=store.path)
            await asyncio.wait_for(task, 3)
            assert restored == [True] and shortcut == ['installed', 'removed']
            assert not path.exists()
            with pytest.raises(ValueError, match='shutting down'):
                await daemon.command({'command': 'enable', 'model': MODELS[1]})
        finally:
            daemon.shutdown.set()
            await task
            for sig in (signal.SIGINT, signal.SIGTERM):
                asyncio.get_running_loop().remove_signal_handler(sig)
    asyncio.run(check())


def test_second_daemon_leaves_the_running_service_shortcut_and_receipt_alone(tmp_path):
    import fcntl
    import os
    async def check():
        bindings = []
        calls = []
        async def hyprctl(*args):
            calls.append(args)
            if args == ('-j', 'binds'):
                return json.dumps(bindings)
            if args[1].startswith('hl.bind('):
                bindings.append({'key': 'Pause', 'modmask': 12, 'description': running.description,
                                 'dispatcher': 'HL.Dispatcher(exec_cmd)', 'arg': '179'})
            elif args[1].startswith('hl.unbind('):
                bindings.clear()
            return 'ok\n'
        receipt = tmp_path / 'emergency.json'
        running = EmergencyShortcut(SimpleNamespace(signature='test'), receipt=receipt)
        running.hyprctl = hyprctl
        await running.install()
        before_bindings, before_receipt = list(bindings), receipt.read_text()
        calls.clear()
        path = tmp_path / 'runtime/control.sock'
        path.parent.mkdir(mode=0o700)
        holder = os.open(path.parent / 'service.lock', os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path.write_text('live socket')
        try:
            second = Daemon(ProfileStore(tmp_path / 'profiles.json'))
            second.emergency = EmergencyShortcut(SimpleNamespace(signature='test'), receipt=receipt)
            second.emergency.hyprctl = hyprctl
            with pytest.raises(RuntimeError, match='already running for this user; stop it first'):
                await second.run(path)
        finally:
            os.close(holder)
        assert bindings == before_bindings and receipt.read_text() == before_receipt
        assert not calls and path.read_text() == 'live socket'
    asyncio.run(check())


def turbo_engine(model):
    from gillete.engine import Engine
    from gillete.macros import KeyLedger, RecordingOutput
    from gillete.model import Action, Layers, Profile
    profile = Profile('default', 'Default', Layers(normal={
        'side_1': Action('turbo', keys=('KEY_1',), playback='toggle', press_ms=500, interval_ms=1000)}))
    return Engine(model, profile, KeyLedger(RecordingOutput())), profile


class StuckSession:
    """A session whose cleanup waits until the test lets it finish."""
    def __init__(self, finish):
        self.ready, self.engine, self.error, self.retryable = True, None, '', True
        self.action_error = ''
        self.stop_requested = asyncio.Event()
        self.finish = finish
        self.restored = False

    async def run(self):
        await self.stop_requested.wait()
        self.ready = False
        await self.finish.wait()
        self.restored = True


def test_status_and_stop_actions_answer_while_a_disable_waits_on_a_stuck_session(tmp_path):
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        engine, profile = turbo_engine(MODELS[0])
        daemon.coordinator.config.profiles['default'] = profile
        await daemon.coordinator.attach('test', engine)
        finish = asyncio.Event()
        session = StuckSession(finish)
        daemon.sessions[MODELS[1]] = session
        daemon.tasks[MODELS[1]] = asyncio.create_task(session.run())
        daemon.requested.add(MODELS[1])
        await engine.press('side_1')
        await engine.release('side_1')
        await asyncio.sleep(0)
        assert engine.macros.jobs and engine.ledger.holders
        disable = asyncio.create_task(daemon.command({'command': 'disable', 'model': MODELS[1]}))
        await asyncio.sleep(0)
        assert daemon.command_lock.locked() and not disable.done()
        state = await asyncio.wait_for(daemon.command({'command': 'status'}), .1)
        assert not state['devices'][MODELS[1]]['requested']
        await asyncio.wait_for(daemon.command({'command': 'stop-actions'}), .1)
        assert not engine.macros.jobs and not engine.ledger.holders
        assert not disable.done()
        finish.set()
        await asyncio.wait_for(disable, 1)
        assert session.restored
        await daemon.coordinator.detach('test')
    asyncio.run(check())


def test_disable_on_a_slow_session_replies_after_the_timeout_and_cleanup_still_finishes(tmp_path, monkeypatch):
    import gillete.service as services
    assert services.DISABLE_REPLY_SECONDS == 10
    # Fake clock: shorten the reply wait instead of sleeping ten seconds.
    monkeypatch.setattr(services, 'DISABLE_REPLY_SECONDS', .05)
    monkeypatch.setattr(services, 'discover', lambda: [])
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        finish = asyncio.Event()
        session = StuckSession(finish)
        daemon.sessions[MODELS[0]] = session
        daemon.tasks[MODELS[0]] = asyncio.create_task(session.run())
        daemon.requested.add(MODELS[0])
        with pytest.raises(RuntimeError, match='Mouse is still shutting down'):
            await daemon.command({'command': 'disable', 'model': MODELS[0]})
        assert not daemon.command_lock.locked() and not daemon.tasks[MODELS[0]].done()
        finish.set()
        await asyncio.wait_for(asyncio.shield(daemon.tasks[MODELS[0]]), 1)
        assert session.restored
        await daemon.supervise_once()
        assert MODELS[0] not in daemon.sessions and MODELS[0] not in daemon.requested
        assert not daemon.status()['devices'][MODELS[0]]['error']
    asyncio.run(check())


def test_stop_actions_stops_every_engine_when_one_release_fails(tmp_path):
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        broken, profile = turbo_engine(MODELS[0])
        working, _ = turbo_engine(MODELS[1])
        daemon.coordinator.config.profiles['default'] = profile
        await daemon.coordinator.attach('first', broken)
        await daemon.coordinator.attach('second', working)
        async def fail(**_kwargs): raise RuntimeError('output write failed')
        broken.cancel = fail
        sessions = {model: SimpleNamespace(stop_requested=asyncio.Event(), action_error='') for model in MODELS}
        daemon.sessions.update(sessions)
        await working.press('side_1')
        await working.release('side_1')
        await asyncio.sleep(0)
        assert working.macros.jobs
        with pytest.raises(RuntimeError, match=f'{MODELS[0]}: output write failed') as raised:
            await daemon.command({'command': 'stop-actions'})
        assert MODELS[1] not in str(raised.value)
        assert not working.macros.jobs and not working.ledger.holders
        assert sessions[MODELS[0]].stop_requested.is_set() and 'output write failed' in sessions[MODELS[0]].action_error
        assert not sessions[MODELS[1]].stop_requested.is_set() and not sessions[MODELS[1]].action_error
        daemon.sessions.clear()
        del broken.cancel
        await daemon.coordinator.detach('first')
        await daemon.coordinator.detach('second')
    asyncio.run(check())


def test_unchanged_profile_file_is_parsed_once_until_the_forced_recheck(tmp_path, monkeypatch):
    import os
    import gillete.profiles as profiles
    parsed = []
    real = profiles.parse_bytes
    def spy(*args):
        parsed.append(True)
        return real(*args)
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        config = store.read()
        config.profiles['default'].name = 'Before'
        store.save(config, expected_revision=0)
        monkeypatch.setattr(profiles, 'parse_bytes', spy)
        daemon = Daemon(store)
        now = [100.0]
        daemon.clock = lambda: now[0]
        await daemon.reload_config()
        now[0] += 5
        await daemon.reload_config()
        assert len(parsed) == 1 and not daemon.config_error
        # Rewrite in place with the same inode, size and modification time.
        stat = store.path.stat()
        data = store.path.read_bytes().replace(b'"Before"', b'"Latest"')
        with open(store.path, 'r+b') as file:
            file.write(data)
        os.utime(store.path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        after = store.path.stat()
        assert (after.st_ino, after.st_mtime_ns, after.st_size) == (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        now[0] += 4
        await daemon.reload_config()
        assert len(parsed) == 1 and daemon.coordinator.config.profiles['default'].name == 'Before'
        now[0] += 2
        await daemon.reload_config()
        assert len(parsed) == 2 and daemon.coordinator.config.profiles['default'].name == 'Latest'
    asyncio.run(check())


def test_oversized_profile_file_is_rejected_by_the_watcher_before_hashing_or_parsing(tmp_path, monkeypatch):
    import gillete.profiles as profiles
    import gillete.service as services
    calls = []
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        daemon = Daemon(store)
        monkeypatch.setattr(profiles, 'parse_bytes', lambda *args: calls.append('parse'))
        monkeypatch.setattr(services, 'hashlib', SimpleNamespace(sha256=lambda *args: calls.append('hash')))
        store.path.write_bytes(b' ' * (5 * 1024 * 1024))
        await daemon.reload_config()
        assert 'size limit' in daemon.config_error and not calls
    asyncio.run(check())


def test_deeply_nested_profile_file_sets_config_error_and_the_watch_keeps_running(tmp_path):
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        daemon = Daemon(store)
        store.path.write_bytes(b'[' * 200_000 + b']' * 200_000)
        watch = asyncio.create_task(daemon.watch_config())
        try:
            async with asyncio.timeout(5):
                while not daemon.config_error:
                    await asyncio.sleep(.01)
            assert 'nested too deeply' in daemon.config_error
            await asyncio.sleep(.6)
            assert not watch.done()
        finally:
            daemon.shutdown.set()
            await asyncio.wait_for(watch, 2)
    asyncio.run(check())


def test_deleting_the_profile_file_loads_the_default_configuration(tmp_path):
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        config = store.read()
        config.profiles['default'].name = 'Custom'
        store.save(config, expected_revision=0)
        daemon = Daemon(store)
        assert daemon.coordinator.config.profiles['default'].name == 'Custom'
        store.path.unlink()
        await daemon.reload_config()
        assert daemon.coordinator.config.json() == Configuration().json() and not daemon.config_error
    asyncio.run(check())


def test_reload_and_pin_started_together_publish_in_lock_order(tmp_path):
    from gillete.model import Profile
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        daemon = Daemon(store)
        published = []
        original = daemon.coordinator.reload
        async def record(prepared):
            published.append(dict(prepared.config.pinned))
            await original(prepared)
        daemon.coordinator.reload = record
        # Someone else adds a profile; the watcher has not seen it yet.
        config = store.read()
        config.profiles['other'] = Profile('other', 'Other')
        store.save(config, expected_revision=0)
        reload = asyncio.create_task(daemon.reload_config())
        pin = asyncio.create_task(daemon.pin(MODELS[0], 'other'))
        await asyncio.gather(reload, pin)
        assert published == [{}, {MODELS[0]: 'other'}]
        assert daemon.coordinator.config.pinned == {MODELS[0]: 'other'}
        assert daemon.coordinator.config.json() == store.read().json()
        # The pin's own file is recognised and not parsed or published again.
        await daemon.reload_config()
        assert len(published) == 2 and not daemon.config_error
    asyncio.run(check())


def stored_actions(model):
    from gillete.model import Action, MODEL_CONTROLS
    return {(control, shifted): Action('disabled')
            for control in MODEL_CONTROLS[model] for shifted in (False, True)}


def attached_session(daemon, model, tmp_path):
    """A real DeviceSession with an engine, as a running session has after preflight."""
    from gillete.engine import Engine
    from gillete.macros import KeyLedger, RecordingOutput
    device = Device(model, 'Test', '2.4 GHz', 0xB4 if model == MODELS[0] else 0xE8, '/test', 'test-' + model)
    session = DeviceSession(device, daemon.coordinator, tmp_path, daemon.pin)
    session.engine = Engine(model, daemon.coordinator.config.select(model, daemon.coordinator.window),
                            KeyLedger(RecordingOutput()), stored=stored_actions(model))
    daemon.sessions[model] = session
    return session


def large_library(store, count=20, steps=1_000):
    """count profiles, all reachable on both mice through rules, each with a long macro."""
    from gillete.model import Action, Layers, Profile, Step
    from gillete.profiles import Rule
    config = store.read()
    for index in range(1, count):
        keys = tuple(Step('down' if n % 2 == 0 else 'up', key='KEY_A') for n in range(steps))
        config.profiles[f'p{index}'] = Profile(f'p{index}', f'Profile {index}', Layers(normal={
            'side_1': Action('macro', steps=keys)}))
        config.rules.append(Rule(f'p{index}', app_class=f'app-{index}'))
    store.save(config, expected_revision=config.revision)


def external_pin(store, model, identifier):
    config = store.read()
    config.pinned[model] = identifier
    store.save(config, expected_revision=config.revision)


def test_pinning_the_v2_keeps_the_v3_turbo_when_its_profile_is_unchanged(tmp_path):
    from gillete.model import Profile
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        engine, profile = turbo_engine(MODELS[1])
        config = store.read()
        config.profiles['default'] = profile
        config.profiles['other'] = Profile('other', 'Other')
        store.save(config, expected_revision=0)
        daemon = Daemon(store)
        v2, _ = turbo_engine(MODELS[0])
        await daemon.coordinator.attach('v2', v2)
        await daemon.coordinator.attach('v3', engine)
        await engine.press('side_1')
        await engine.release('side_1')
        await asyncio.sleep(0)
        generation = engine.generation
        assert engine.macros.jobs
        await daemon.pin(MODELS[0], 'other')
        assert daemon.coordinator.config.revision == 2 and v2.profile.id == 'other'
        assert engine.macros.jobs and engine.generation == generation
        await daemon.coordinator.detach('v2')
        await daemon.coordinator.detach('v3')
    asyncio.run(check())


def test_pin_and_reload_with_a_large_library_do_no_structural_validation_on_the_loop(tmp_path, monkeypatch):
    from gillete.profiles import Configuration
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        large_library(store, count=20, steps=1_000)
        daemon = Daemon(store)
        for model in MODELS:
            session = attached_session(daemon, model, tmp_path)
            await daemon.coordinator.attach(model, session.engine)
        checked = []
        for session in daemon.sessions.values():
            original = session.validate_profiles
            def spy(config, original=original, model=session.device.model):
                checked.append(model)
                return original(config)
            session.validate_profiles = spy
        on_loop = []
        validate = Configuration.validate
        def spy_validate(config):
            try:
                asyncio.get_running_loop()
                on_loop.append(True)
            except RuntimeError:
                pass
            return validate(config)
        monkeypatch.setattr(Configuration, 'validate', spy_validate)
        await daemon.pin(MODELS[0], 'p3')
        assert sorted(checked) == sorted(MODELS)
        # Another program edits the file (off the loop: it is not the daemon).
        await asyncio.to_thread(external_pin, store, MODELS[1], 'p4')
        checked.clear()
        await daemon.reload_config()
        assert sorted(checked) == sorted(MODELS) and not daemon.config_error
        assert daemon.coordinator.config.pinned == {MODELS[0]: 'p3', MODELS[1]: 'p4'}
        assert not on_loop
        daemon.sessions.clear()
        for model in MODELS:
            await daemon.coordinator.detach(model)
    asyncio.run(check())


def test_pin_and_reload_never_stall_the_loop_and_stop_actions_answers_during_a_pin(tmp_path):
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        large_library(store, count=20, steps=1_000)
        daemon = Daemon(store)
        for model in MODELS:
            session = attached_session(daemon, model, tmp_path)
            await daemon.coordinator.attach(model, session.engine)
        loop = asyncio.get_running_loop()
        gaps = []
        async def ticker():
            last = loop.time()
            while True:
                await asyncio.sleep(.001)
                now = loop.time()
                gaps.append(now - last)
                last = now
        timer = asyncio.create_task(ticker())
        try:
            await asyncio.sleep(.01)
            pin = asyncio.create_task(daemon.pin(MODELS[0], 'p5'))
            await asyncio.sleep(0)
            assert not pin.done()
            await asyncio.wait_for(daemon.command({'command': 'stop-actions'}), .1)
            await pin
            pin_stall = max(gaps)
            gaps.clear()
            await asyncio.to_thread(external_pin, store, MODELS[1], 'p6')
            gaps.clear()
            await daemon.reload_config()
            await asyncio.sleep(.01)
            reload_stall = max(gaps)
        finally:
            timer.cancel()
            await asyncio.gather(timer, return_exceptions=True)
        assert daemon.coordinator.config.pinned == {MODELS[0]: 'p5', MODELS[1]: 'p6'}
        assert pin_stall < .05 and reload_stall < .05, (pin_stall, reload_stall)
        daemon.sessions.clear()
        for model in MODELS:
            await daemon.coordinator.detach(model)
    asyncio.run(check())
