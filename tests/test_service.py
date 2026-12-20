import asyncio
import contextlib
import json
import signal
import struct
import time
from types import SimpleNamespace

import pytest

from gillete.compile_onboard import CONTROL_IDS
from gillete.device_controls import Controls, restore_setting
from gillete.device_session import DeviceSession
from gillete.devices import Device
from gillete.emergency import BindCollision, EmergencyShortcut
from gillete.focus import ProfileCoordinator
from gillete.hardware import Snapshot
from gillete.model import MODELS
from gillete.onboard import Location
from gillete.profiles import Configuration, ProfileStore, Window, prepare
from gillete.protocol import ProtocolError
from gillete.service import Daemon, request
from gillete.stop_shortcut import StopShortcut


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
        def __init__(self, suffix, signature=None): pass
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
            def __init__(self, suffix, signature=None): pass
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
            name, call = args[1].split('(', 1)
            chord = StopShortcut.parse(json.JSONDecoder().raw_decode(call)[0])
            if name == 'hl.bind':
                bindings.append({'key': chord.key, 'modmask': chord.mask, 'description': shortcut.description,
                                 'dispatcher': 'HL.Dispatcher(exec_cmd)', 'arg': '179'})
            elif name == 'hl.unbind':
                bindings[:] = [binding for binding in bindings if not chord.matches(binding)]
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
    from gillete.journals import scan_interrupted
    io.fail = True
    with pytest.raises(TimeoutError):
        restore_setting(io, path, document)
    assert [entry['path'] for entry in scan_interrupted(tmp_path)] == [str(path)]
    restore_setting(io, path, json.loads(path.read_text()))
    assert not scan_interrupted(tmp_path)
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
            raise BindCollision('Emergency shortcut already bound')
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


def test_suspend_monitor_cancels_held_output_and_resume_does_not_restart_macro(tmp_path):
    from gillete.engine import Engine
    from gillete.macros import KeyLedger, RecordingOutput
    from gillete.model import Action, Layers, Profile
    from gillete.sleep_watcher import (
        ClosedEvent,
        LOGIN1_MANAGER_INTERFACE,
        LOGIN1_PATH,
        PREPARE_FOR_SLEEP,
        PrepareForSleepEvent,
        ReadyEvent,
    )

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

        queue = asyncio.Queue()

        class FakeMonitor:
            def __init__(self):
                self.closed = False

            async def events(self):
                while True:
                    event = await queue.get()
                    yield event
                    if isinstance(event, ClosedEvent):
                        return

            async def close(self):
                self.closed = True

        monitor = FakeMonitor()
        daemon.sleep_monitor_factory = lambda: monitor
        task = asyncio.create_task(daemon.watch_sleep())
        try:
            queue.put_nowait(ReadyEvent(owner=':1.7'))
            queue.put_nowait(PrepareForSleepEvent(
                sender=':1.7',
                path=LOGIN1_PATH,
                interface=LOGIN1_MANAGER_INTERFACE,
                member=PREPARE_FOR_SLEEP,
                params=(True,),
            ))
            await asyncio.wait_for(stop.wait(), 1)
            assert daemon.suspended and daemon.sleep_monitor_ready
            assert not engine.macros.jobs and not engine.ledger.holders
            count = len(output.events)
            queue.put_nowait(PrepareForSleepEvent(
                sender=':1.7',
                path=LOGIN1_PATH,
                interface=LOGIN1_MANAGER_INTERFACE,
                member=PREPARE_FOR_SLEEP,
                params=(False,),
            ))
            async with asyncio.timeout(1):
                while daemon.suspended:
                    await asyncio.sleep(.001)
            assert stop.is_set() and len(output.events) == count and not engine.macros.jobs
            assert daemon.requested == {MODELS[0]}  # Supervisor may create a new, empty session.
        finally:
            queue.put_nowait(ClosedEvent())
            with pytest.raises(RuntimeError, match='Suspend monitor disconnected'):
                await task
        assert not daemon.sleep_monitor_ready and not daemon.requested
        assert monitor.closed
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
            def __init__(self, device, *_args, trace_controls=False, seat_active=None):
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


def test_status_reports_the_mode_leases_live_sessions_hold(tmp_path):
    daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
    assert daemon.status()['owned_leases'] == []
    lease = SimpleNamespace(path=tmp_path / 'mode-live.json')
    daemon.sessions = {MODELS[0]: SimpleNamespace(lease=lease, ready=False, engine=None),
                       MODELS[1]: SimpleNamespace(lease=None, ready=False, engine=None)}
    assert daemon.status()['owned_leases'] == [str(lease.path)]


class LeftoverMouse:
    """A mode-only fake transport; `current` starts in driver mode."""
    product = 0xE8

    def __init__(self):
        self.current, self.serial, self.writes, self.opened, self.fail = b'\3\0', 'test-mouse', [], 0, None

    def __enter__(self):
        self.opened += 1
        if self.fail:
            raise self.fail
        return self

    def __exit__(self, *_):
        pass

    def device_serial(self):
        return self.serial

    def execute(self, command):
        assert (command.category, command.operation) == (0, 0x84)
        return self.current

    def _exchange(self, command):
        assert (command.category, command.operation) == (0, 4)
        self.current = command.payload
        self.writes.append(command.payload)


@pytest.fixture
def leftover(tmp_path, monkeypatch):
    import gillete.device_session as device_session
    import gillete.service as services
    from gillete.onboard import durable_json
    state = tmp_path / 'state'
    state.mkdir()
    mouse = LeftoverMouse()
    device = SimpleNamespace(model=MODELS[1], product_id=0xE8, usb_path='1-2')

    def transport(found):
        assert found is device
        return mouse
    monkeypatch.setattr(services, 'discover', lambda: [device])
    monkeypatch.setattr(services, 'journal_directory', lambda: state)
    monkeypatch.setattr(device_session, 'transport', transport)

    def lease(status, name='mode-left.json'):
        durable_json(state / name, {'version': 1, 'kind': 'driver-mode', 'product': 0xE8, 'serial': 'test-mouse',
                                    'before': '0000', 'status': status, 'owner': 'service'})
        return state / name
    return SimpleNamespace(daemon=Daemon(ProfileStore(tmp_path / 'profiles.json')), mouse=mouse, lease=lease,
                           services=services)


def lease_status(path):
    return json.loads(path.read_text())['status']


def test_first_supervise_tick_restores_a_leftover_lease_for_a_mouse_nobody_enabled(leftover):
    path = leftover.lease('driver-mode-active')
    leftover.lease('normal-mode-restored', 'mode-finished.json')
    assert not leftover.daemon.requested
    asyncio.run(leftover.daemon.supervise_once())
    assert leftover.mouse.opened == 1  # A finished lease is never acted on.
    assert leftover.mouse.writes == [b'\0\0'] and leftover.mouse.current == b'\0\0'
    assert lease_status(path) == 'normal-mode-restored'
    assert not leftover.daemon.sessions and not leftover.daemon.requested
    assert leftover.daemon.status()['devices'][MODELS[1]]['mode_recovery_error'] == ''


@pytest.mark.parametrize('mode, writes', [(b'\3\0', [b'\0\0']), (b'\0\0', [])])
def test_prepared_lease_writes_normal_mode_only_if_the_mouse_is_in_driver_mode(leftover, mode, writes):
    path = leftover.lease('prepared')
    leftover.mouse.current = mode
    asyncio.run(leftover.daemon.supervise_once())
    assert leftover.mouse.writes == writes and leftover.mouse.current == b'\0\0'
    assert lease_status(path) == 'normal-mode-restored'


def live(lease):
    return SimpleNamespace(lease=lease, ready=False, engine=None, stop_requested=asyncio.Event())


def test_leases_live_sessions_hold_and_models_with_a_session_are_skipped(leftover):
    daemon = leftover.daemon
    held = leftover.lease('driver-mode-active', 'mode-held.json')
    daemon.sessions = {MODELS[0]: live(SimpleNamespace(path=held))}
    asyncio.run(daemon.supervise_once())
    assert daemon.status()['owned_leases'] == [str(held)]
    assert leftover.mouse.opened == 0 and lease_status(held) == 'driver-mode-active'
    # A session for this mouse's model, its enable still in flight, owns every
    # leftover lease for it until it ends.
    orphan = leftover.lease('driver-mode-active')
    daemon.sessions = {MODELS[1]: live(None)}
    asyncio.run(daemon.supervise_once())
    assert leftover.mouse.opened == 0 and lease_status(orphan) == 'driver-mode-active'
    daemon.sessions = {}
    asyncio.run(daemon.supervise_once())
    assert lease_status(orphan) == lease_status(held) == 'normal-mode-restored'


def test_failed_recovery_is_recorded_for_the_device_and_retried_only_after_30_seconds(leftover, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(leftover.services, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    daemon, mouse = leftover.daemon, leftover.mouse
    path = leftover.lease('driver-mode-active')
    mouse.fail = BlockingIOError(11, 'Resource temporarily unavailable')

    async def check():
        await daemon.supervise_once()
        assert mouse.opened == 1
        device = daemon.status()['devices'][MODELS[1]]
        assert device['mode_recovery_error'].startswith('Driver-mode recovery failed: ')
        assert device['error'] == device['mode_recovery_error']
        supervisor = asyncio.create_task(daemon.supervise())
        await asyncio.sleep(.05)
        clock[0] += 29.9
        await asyncio.sleep(.6)  # At least one more real tick, still inside the backoff.
        assert not supervisor.done() and mouse.opened == 1
        mouse.fail = None
        clock[0] += .2
        await asyncio.sleep(.6)
        assert not supervisor.done() and mouse.opened == 2
        daemon.shutdown.set()
        await supervisor
    asyncio.run(check())
    assert lease_status(path) == 'normal-mode-restored' and mouse.writes == [b'\0\0']
    device = daemon.status()['devices'][MODELS[1]]
    assert device['mode_recovery_error'] == device['error'] == ''


def isolated(store, monkeypatch):
    """A real Daemon with focus, suspend, seat and shortcut monitoring replaced
    and no mice discovered: it never reaches the compositor or a device."""
    import gillete.service as services
    daemon = Daemon(store)

    async def idle():
        await asyncio.Future()

    async def nothing():
        pass
    daemon.focus.run = daemon.watch_sleep = daemon.watch_seat = idle
    daemon.emergency.install = daemon.emergency.remove = nothing
    monkeypatch.setattr(services, 'discover', lambda: [])
    return daemon


@contextlib.asynccontextmanager
async def serving(store, path, monkeypatch):
    """The isolated daemon serving its control socket at `path`."""
    daemon = isolated(store, monkeypatch)
    task = asyncio.create_task(daemon.run(path))
    try:
        for _ in range(300):
            if path.exists() or task.done():
                break
            await asyncio.sleep(.01)
        assert path.exists(), task.done() and task.exception()
        yield daemon
    finally:
        daemon.shutdown.set()
        await task
        for sig in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_running_loop().remove_signal_handler(sig)


def test_hypershift_watch_is_config_scoped_and_closes_on_shutdown(tmp_path, monkeypatch):
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        path = tmp_path / 'run/control.sock'
        async with serving(store, path, monkeypatch) as daemon:
            with pytest.raises(RuntimeError, match='different profile'):
                await request('watch-hypershift', path=path, config_path=tmp_path / 'other.json')
            assert not daemon.hold_watchers
            reader, writer = await asyncio.open_unix_connection(str(path))
            try:
                writer.write(json.dumps({'command': 'watch-hypershift', 'config_path': str(store.path)}).encode() + b'\n')
                await writer.drain()
                assert json.loads(await asyncio.wait_for(reader.readline(), 2)) == {'ok': True, 'result': []}
                assert len(daemon.hold_watchers) == 1
                await request('shutdown', path=path, config_path=store.path)
                assert await asyncio.wait_for(reader.read(), 2) == b''
                assert not daemon.hold_watchers
            finally:
                writer.close()
                await writer.wait_closed()
    asyncio.run(check())


async def send_raw(path, payload):
    reader, writer = await asyncio.open_unix_connection(str(path), limit=1024 * 1024)
    try:
        writer.write(payload)
        await writer.drain()
        return json.loads(await asyncio.wait_for(reader.readline(), 5))
    finally:
        writer.close()
        await writer.wait_closed()


def another_user(monkeypatch):
    import os
    import gillete.service as services
    # SO_PEERCRED reports the connecting process's pid, uid and gid.
    monkeypatch.setattr(services, 'struct', SimpleNamespace(unpack=lambda _format, raw: (1, os.getuid() + 1, 1)))
    return b'{"command": "status"}\n'


SOCKET_GUARDS = {
    'another user': (another_user, 'accepts only its owning user'),
    # One byte over the limit, yet short enough for the stream reader's own cap.
    'over 16 KiB': (lambda _: b'{"command": "status"}'.ljust(16385) + b'\n', 'too large'),
    'malformed JSON': (lambda _: b'{"command": "status"\n', 'Expecting'),
}


@pytest.mark.parametrize('case', SOCKET_GUARDS)
def test_control_socket_refuses_a_request_before_running_it(tmp_path, monkeypatch, case):
    request_for, message = SOCKET_GUARDS[case]

    async def check():
        path = tmp_path / 'run/control.sock'
        async with serving(ProfileStore(tmp_path / 'profiles.json'), path, monkeypatch) as daemon:
            ran = []
            command = daemon.command
            async def spy(data):
                ran.append(data)
                return await command(data)
            daemon.command = spy
            assert (await send_raw(path, b'{"command": "status"}\n'))['ok'] is True
            ran.clear()
            reply = await send_raw(path, request_for(monkeypatch))
            assert reply['ok'] is False and message in reply['error'] and ran == []
            monkeypatch.setattr('gillete.service.struct', struct)  # The owner again.
            assert (await send_raw(path, b'{"command": "status"}\n'))['ok'] is True
    asyncio.run(check())


def test_service_refuses_a_socket_directory_other_users_can_read(tmp_path, monkeypatch):
    directory = tmp_path / 'run'
    directory.mkdir()
    directory.chmod(0o755)
    async def check():
        daemon = isolated(ProfileStore(tmp_path / 'profiles.json'), monkeypatch)
        with pytest.raises(PermissionError, match='mode 0700'):
            await asyncio.wait_for(daemon.run(directory / 'control.sock'), 3)
    asyncio.run(check())
    assert sorted(directory.iterdir()) == []  # No socket and no lock file.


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


def test_reload_error_survives_forced_rechecks_until_original_bytes_return(tmp_path):
    from gillete.service import CONFIG_RECHECK_SECONDS
    async def check():
        store = keys_store(tmp_path)
        original = store.path.read_bytes()
        daemon = Daemon(store)
        now = 1
        daemon.clock = lambda: now
        good = daemon.coordinator.prepared
        store.path.write_text('{"version":')
        for _ in range(3):
            await daemon.reload_config()
            assert daemon.status()['configuration_error']
            assert daemon.coordinator.prepared is good
            now += CONFIG_RECHECK_SECONDS + 1
        store.path.write_bytes(original)
        await daemon.reload_config()
        assert not daemon.status()['configuration_error']
        assert daemon.coordinator.prepared is good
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
            return await original(prepared)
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


def timed(work):
    started = time.perf_counter()
    work()
    return time.perf_counter() - started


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
        # Reading and preparing this library is the work that must stay off the
        # loop. Timed on this machine, so a slower one gets a matching budget: a
        # stall of half that means part of it is back on the loop.
        budget = min(timed(lambda: prepare(store.read())) for _ in range(3)) / 2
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
        assert pin_stall < budget and reload_stall < budget, (pin_stall, reload_stall, budget)
        daemon.sessions.clear()
        for model in MODELS:
            await daemon.coordinator.detach(model)
    asyncio.run(check())


def hold_profile_lock(store):
    import fcntl
    import os
    store.path.parent.mkdir(parents=True, exist_ok=True)
    holder = os.open(store.path.with_suffix('.lock'), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(holder, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return holder


def two_profile_store(tmp_path, *, button=False):
    from gillete.model import Action, Layers, Profile
    store = ProfileStore(tmp_path / 'profiles.json')
    config = store.read()
    if button:
        config.profiles['default'] = Profile('default', 'Default', Layers(normal={
            'side_1': Action('profile', target='other')}))
    config.profiles['other'] = Profile('other', 'Other')
    store.save(config, expected_revision=0)
    return store


def test_profile_button_pin_gives_up_on_a_held_file_lock_and_the_daemon_keeps_answering(tmp_path):
    import os
    async def check():
        store = two_profile_store(tmp_path)
        daemon = Daemon(store)
        session = attached_session(daemon, MODELS[0], tmp_path)
        await daemon.coordinator.attach(MODELS[0], session.engine)
        holder = hold_profile_lock(store)
        try:
            loop = asyncio.get_running_loop()
            started = loop.time()
            task = await daemon.request_pin(MODELS[0], 'other')
            await asyncio.sleep(.2)
            assert not task.done() and daemon.pin_tasks == {task}
            await asyncio.wait_for(daemon.command({'command': 'status'}), .1)
            await asyncio.wait_for(daemon.command({'command': 'stop-actions'}), .1)
            await asyncio.wait_for(task, 2.5)
            assert loop.time() - started < 2.5
        finally:
            os.close(holder)
        assert session.action_error.startswith('Could not switch profile: ')
        assert 'another program' in session.action_error
        assert daemon.coordinator.config.pinned == {} and store.read().pinned == {}
        assert not session.stop_requested.is_set() and not daemon.pin_tasks
        daemon.sessions.clear()
        await daemon.coordinator.detach(MODELS[0])
    asyncio.run(check())


class Compositor:
    """Fake Hyprland bind registry (Lua backend) for the daemon's stop chord."""
    def __init__(self, shortcut):
        self.shortcut, self.bindings, self.calls = shortcut, [], []
        self.fail = None  # An exception every request raises, like a compositor going away.
        self.hold = None  # An Event each bind waits for, to observe the time before a reinstall.

    async def __call__(self, *args):
        self.calls.append(args)
        if self.fail is not None:
            raise self.fail
        if args == ('-j', 'binds'):
            return json.dumps(self.bindings)
        name, call = args[1].split('(', 1)
        chord = StopShortcut.parse(json.JSONDecoder().raw_decode(call)[0])
        if name == 'hl.bind' and self.hold is not None:
            await self.hold.wait()
        if name == 'hl.bind':
            self.bindings.append({'key': chord.key, 'modmask': chord.mask, 'arg': '1',
                                  'dispatcher': 'HL.Dispatcher(exec_cmd)', 'description': self.shortcut.description})
        else:
            self.bindings[:] = [binding for binding in self.bindings if not chord.matches(binding)]
        return 'ok\n'

    def base(self):
        return [binding for binding in self.bindings if self.shortcut.shortcut.matches(binding)]


def compositor(daemon, tmp_path):
    if isinstance(vars(daemon.emergency).get('hyprctl'), Compositor):
        return daemon.emergency.hyprctl
    daemon.emergency.receipt = tmp_path / 'emergency.json'
    daemon.emergency.hyprctl = Compositor(daemon.emergency)
    return daemon.emergency.hyprctl


def fake_mouse(monkeypatch, daemon, tmp_path, model=MODELS[0], *, gate=None):
    """Fake the hardware seams so a real DeviceSession's run() reaches ready.

    The stop chord lives in a fake compositor; each session confirms (and
    binds) it before its readers start. make(**kwargs) builds a session and
    the writer of its input (a datagram socket standing in for hidraw);
    factory has the daemon's session-factory signature and records into made.
    """
    import socket
    import gillete.device_session as sessions
    from gillete.driver_mode import ModeLease
    from gillete.macros import RecordingOutput
    device = Device(model, 'Test', '2.4 GHz', 0xB4, '/test', 'test')
    snapshot = Snapshot(0xB4, model, 'test', 1, (1,), 1, set(CONTROL_IDS[model].values()),
                        {Location(1, c, l): bytes((1, c, 0)) + bytes.fromhex('0202001e000000')
                         for c in CONTROL_IDS[model].values() for l in (0, 1)},
                        {'dpi': '01070807080000', 'stages': '01010101032003200000' + '00' * 28})
    class IO:
        product, mode, closed = 0xB4, bytes(2), False
        def __enter__(self): return self
        def __exit__(self): self.closed = True
        def device_serial(self): return 'test'
        def execute(self, command): return self.mode
        def _exchange(self, command): self.mode = command.payload
    class Output(RecordingOutput):
        def __init__(self, suffix, signature=None):
            super().__init__()
            self.keymap = SimpleNamespace(watch=self.watch)
            self.lost = loop.create_future()  # Set an error here: Hyprland dropped the keymap.
        async def watch(self): await self.lost
        async def prepare_keyboard(self): pass
        async def restore_keyboard(self): pass
        def close(self): pass
    loop = asyncio.get_running_loop()
    reached = asyncio.Event()
    class Lease(ModeLease):
        def enter(self):
            loop.call_soon_threadsafe(reached.set)
            if gate is not None and not gate.wait(3):
                raise RuntimeError('Test lease gate was not opened')
            return super().enter()
    io = IO()
    monkeypatch.setattr(sessions, 'inspect', lambda *_: snapshot)
    monkeypatch.setattr(sessions, 'transport', lambda *_: io)
    monkeypatch.setattr(sessions, 'UInputOutput', Output)
    monkeypatch.setattr(sessions, 'ModeLease', Lease)
    monkeypatch.setattr(sessions, 'Controls', lambda *_args: SimpleNamespace())
    state = tmp_path / 'state'
    state.mkdir(exist_ok=True)
    compositor(daemon, tmp_path)
    made = []
    def make(**kwargs):
        session = DeviceSession(device, daemon.coordinator, state, daemon.request_pin, **kwargs)
        reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        reader.setblocking(False)
        fd = reader.detach()
        monkeypatch.setattr(session, 'open_inputs', lambda: session.fds.update({fd: '02'}))
        made.append((session, writer))
        return session, writer
    def factory(_device, _coordinator, _state, _pin, **kwargs):
        return make(**kwargs)[0]
    return SimpleNamespace(device=device, Output=Output, reached=reached, make=make, factory=factory, made=made)


def running_session(monkeypatch, daemon, tmp_path, model=MODELS[0], *, gate=None):
    """A real DeviceSession with faked hardware (see fake_mouse), already running."""
    mouse = fake_mouse(monkeypatch, daemon, tmp_path, model, gate=gate)
    session, writer = mouse.make()
    daemon.sessions[model] = session
    daemon.tasks[model] = asyncio.create_task(session.run())
    return session, writer, mouse.reached


async def until_ready(daemon, session, model=MODELS[0]):
    async with asyncio.timeout(2):
        while not session.ready:
            assert not daemon.tasks[model].done(), session.error
            await asyncio.sleep(.001)


@pytest.mark.parametrize('file_lock', ['released', 'held'])
def test_disable_during_an_admitted_pin_leaves_the_file_and_published_config_in_agreement(tmp_path, monkeypatch, file_lock):
    import os
    async def check():
        store = two_profile_store(tmp_path, button=True)
        daemon = Daemon(store)
        daemon.coordinator.available = True
        session, writer, _ = running_session(monkeypatch, daemon, tmp_path)
        daemon.requested.add(MODELS[0])
        publications = []
        original = daemon.coordinator.reload
        async def record(prepared):
            publications.append(daemon.publication_lock.locked())
            return await original(prepared)
        daemon.coordinator.reload = record
        holder = None
        try:
            await until_ready(daemon, session)
            holder = hold_profile_lock(store)
            writer.send(b'\0\0\x1e' + bytes(5))
            writer.send(bytes(8))
            async with asyncio.timeout(1):
                while not daemon.pin_tasks:
                    await asyncio.sleep(.001)
            pin, = daemon.pin_tasks
            disable = asyncio.create_task(daemon.command({'command': 'disable', 'model': MODELS[0]}))
            await asyncio.sleep(.2)
            assert not pin.done() and not disable.done()
            if file_lock == 'released':
                os.close(holder)
                holder = None
            await asyncio.wait_for(disable, 4)
            assert pin.done() and daemon.tasks[MODELS[0]].done()
        finally:
            if holder is not None:
                os.close(holder)
            writer.close()
            session.stop_requested.set()
            await asyncio.gather(daemon.tasks[MODELS[0]], *daemon.pin_tasks, return_exceptions=True)
        on_disk = store.read().pinned.get(MODELS[0])
        assert daemon.coordinator.config.pinned.get(MODELS[0]) == on_disk
        assert on_disk == ('other' if file_lock == 'released' else None)
        assert publications == ([True] if file_lock == 'released' else [])
        if file_lock == 'held':
            assert 'Could not switch profile' in session.action_error
    asyncio.run(check())


def test_session_attaching_during_a_pin_save_that_rejects_the_candidate_never_runs_it(tmp_path):
    from gillete.model import Action, Layers, Profile
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        config = store.read()
        # A shifted layer with no HyperShift trigger cannot run on a mouse
        # whose stored actions resolve every button.
        config.profiles['shifty'] = Profile('shifty', 'Shifty', Layers(shifted={'side_1': Action('keys', keys=('KEY_A',))}))
        store.save(config, expected_revision=0)
        daemon = Daemon(store)
        first = attached_session(daemon, MODELS[0], tmp_path)
        first.failure = asyncio.get_running_loop().create_future()
        await daemon.coordinator.attach(first.device.identity, first.engine)
        late = None
        saving, finish = asyncio.Event(), asyncio.Event()
        original_save = store.save
        def slow_save(*args, **kwargs):
            asyncio.run_coroutine_threadsafe(mark(), loop).result()
            asyncio.run_coroutine_threadsafe(finish.wait(), loop).result()
            return original_save(*args, **kwargs)
        async def mark(): saving.set()
        loop = asyncio.get_running_loop()
        store.save = slow_save
        pin = asyncio.create_task(daemon.pin(MODELS[1], 'shifty'))
        await asyncio.wait_for(saving.wait(), 1)
        # A session reaches attachment while the save is in flight; its
        # preflight ran against the configuration before the pin.
        late = attached_session(daemon, MODELS[1], tmp_path)
        late.failure = asyncio.get_running_loop().create_future()
        await daemon.coordinator.attach(late.device.identity, late.engine)
        finish.set()
        await asyncio.wait_for(pin, 2)
        candidate = daemon.coordinator.prepared
        assert candidate.config.pinned == {MODELS[1]: 'shifty'} and store.read().pinned == {MODELS[1]: 'shifty'}
        assert late.stop_requested.is_set() and 'Assign HyperShift' in str(late.failure.result())
        assert late.device.identity not in daemon.coordinator.engines and late.engine.profile.id == 'default'
        assert first.device.identity in daemon.coordinator.engines and first.checked is candidate
        assert not first.stop_requested.is_set()
        daemon.sessions.clear()
        await daemon.coordinator.detach(first.device.identity)
    asyncio.run(check())


@pytest.mark.parametrize('publication', ['reload', 'pin'])
def test_session_preflighted_against_an_old_configuration_checks_the_new_one_before_input(tmp_path, monkeypatch, publication):
    import threading
    async def check():
        store = two_profile_store(tmp_path)
        daemon = Daemon(store)
        daemon.coordinator.available = True
        gate = threading.Event()
        session, writer, reached = running_session(monkeypatch, daemon, tmp_path, gate=gate)
        checks = []
        original = session.validate_profiles
        def spy(config):
            checks.append((config, session.ready, session.device.identity in daemon.coordinator.engines))
            return original(config)
        session.validate_profiles = spy
        verified = []
        original_verify = session.verify_required_macros
        async def verify(prepared):
            verified.append(prepared)
            await original_verify(prepared)
        session.verify_required_macros = verify
        try:
            await asyncio.wait_for(reached.wait(), 1)
            old = session.preflight
            assert old is daemon.coordinator.prepared
            if publication == 'reload':
                await asyncio.to_thread(external_pin, store, MODELS[0], 'other')
                await daemon.reload_config()
            else:
                await daemon.pin(MODELS[0], 'other')
            new = daemon.coordinator.prepared
            assert new is not old and not daemon.config_error
            gate.set()
            await until_ready(daemon, session)
            assert session.preflight is new and verified == [old, new]
            assert (new, False, False) in checks
            assert session.engine.profile.id == 'other'
        finally:
            gate.set()
            writer.close()
            session.stop_requested.set()
            await asyncio.wait_for(daemon.tasks[MODELS[0]], 2)
    asyncio.run(check())


@pytest.mark.parametrize('rejection', ['invalid for the mouse', 'corrupt'])
def test_rejected_profile_change_keeps_the_mice_on_the_last_good_configuration(tmp_path, rejection):
    from gillete.model import Action, Layers, Profile
    async def check():
        store = two_profile_store(tmp_path)
        daemon = Daemon(store)
        sessions = {model: attached_session(daemon, model, tmp_path) for model in MODELS}
        for session in sessions.values():
            await daemon.coordinator.attach(session.device.identity, session.engine)
        daemon.requested.update(MODELS)
        daemon.startup_pending.add(MODELS[0])
        good = daemon.coordinator.prepared
        if rejection == 'corrupt':
            store.path.write_text('{"version": 1, "profiles": [')
        else:
            # A shifted layer with no HyperShift trigger cannot run on these mice.
            await asyncio.to_thread(external_pin, store, MODELS[0], 'other')
            config = store.read()
            config.profiles['other'] = Profile('other', 'Other', Layers(shifted={'side_1': Action('keys', keys=('KEY_A',))}))
            store.save(config, expected_revision=config.revision)
        await daemon.reload_config()
        assert daemon.config_error.startswith('Latest profile change was not applied: ')
        assert daemon.status()['configuration_error'] == daemon.config_error
        assert daemon.coordinator.prepared is good and daemon.requested == set(MODELS)
        assert daemon.startup_pending == {MODELS[0]}
        assert not any(s.stop_requested.is_set() for s in sessions.values())
        assert all(s.device.identity in daemon.coordinator.engines for s in sessions.values())
        # The next valid file is applied and clears the error.
        config = Configuration()
        config.profiles['other'] = Profile('other', 'Other')
        config.pinned[MODELS[0]] = 'other'
        store.path.unlink()
        store.save(config, expected_revision=0)
        await daemon.reload_config()
        assert not daemon.config_error and daemon.coordinator.prepared is not good
        assert sessions[MODELS[0]].engine.profile.id == 'other'
        daemon.sessions.clear()
        for session in sessions.values():
            await daemon.coordinator.detach(session.device.identity)
    asyncio.run(check())


def test_a_rejected_profile_change_does_not_hold_back_the_saved_startup_mice(tmp_path, monkeypatch):
    # The mice keep the last good configuration, and so do its startup choices.
    installed = []
    async def install(shortcut):
        installed.append(shortcut.label)
        shortcut.installed = True
    monkeypatch.setattr(EmergencyShortcut, 'install', install)
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        config = Configuration()
        config.startup_models = [MODELS[1]]
        store.save(config, expected_revision=0)
        daemon = Daemon(store)
        assert not daemon.config_error and daemon.startup_pending == {MODELS[1]}
        store.path.write_text('{"version": 1, "profiles": [')
        await daemon.reload_config()
        assert daemon.config_error.startswith('Latest profile change was not applied')
        daemon.sleep_monitor_ready = daemon.coordinator.available = True
        await daemon.coordinator.focus_changed(Window('0x1', 'app'))
        await daemon.start_preferences()
        assert daemon.requested == {MODELS[1]} and not daemon.startup_pending and installed
    asyncio.run(check())


@pytest.mark.parametrize('problem', ['invalid', 'corrupt'])
def test_daemon_started_with_a_bad_profile_file_is_inert_until_the_file_is_fixed(tmp_path, monkeypatch, problem):
    installed = []
    async def install(shortcut):
        installed.append(shortcut.label)
        shortcut.installed = True
    monkeypatch.setattr(EmergencyShortcut, 'install', install)
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        store.path.parent.mkdir(parents=True, exist_ok=True)
        if problem == 'corrupt':
            store.path.write_text('{"version": 1, "profiles": [')
        else:
            store.path.write_text(json.dumps({'version': 1, 'profiles': [{'id': 'default', 'name': 'Default'}],
                                              'pinned': {MODELS[0]: 'missing'}}))
        daemon = Daemon(store)
        daemon.sleep_monitor_ready = daemon.coordinator.available = True
        state = daemon.status()
        assert state['configuration_error'].startswith('Profile file could not be loaded: ')
        assert state['emergency_shortcut'] is None and 'emergency_shortcut_saved' not in state
        assert 'emergency_shortcut_configured' not in state and not state['emergency_shortcut_restart_required']
        assert all(device['mode'] is None for device in state['devices'].values())
        for command in ({'command': 'enable', 'model': MODELS[0]},
                        {'command': 'pin', 'model': MODELS[0], 'profile': 'default'}):
            with pytest.raises(ValueError, match='Profile file could not be loaded'):
                await daemon.command(command)
        await daemon.coordinator.focus_changed(Window('0x1', 'app'))
        await daemon.reload_config()
        await daemon.supervise_once()
        assert daemon.config_error and not daemon.requested and not daemon.sessions and not installed
        # The file is fixed: the saved chord and startup choices apply as at a normal start.
        config = Configuration()
        config.startup_models = [MODELS[1]]
        config.emergency_shortcut = chord = StopShortcut.parse('Super+Alt+Pause').label
        store.path.unlink()
        store.save(config, expected_revision=0)
        await daemon.reload_config()
        assert not daemon.config_error and daemon.startup_pending == {MODELS[1]}
        await daemon.start_preferences()
        assert daemon.requested == {MODELS[1]} and installed == [chord]
        state = daemon.status()
        assert state['emergency_shortcut'] == chord
        assert state['devices'][MODELS[1]]['mode'] == 'automatic'
    asyncio.run(check())


def test_engine_that_fails_to_switch_stops_only_its_own_mouse(tmp_path):
    from gillete.model import Action, Layers, Profile
    async def check():
        store = two_profile_store(tmp_path)
        daemon = Daemon(store)
        sessions = {}
        for model in MODELS:
            session = attached_session(daemon, model, tmp_path)
            session.failure = asyncio.get_running_loop().create_future()
            await daemon.coordinator.attach(session.device.identity, session.engine)
            sessions[model] = session
        daemon.requested.update(MODELS)
        first, second = (sessions[model] for model in MODELS)
        async def broken(_profile): raise RuntimeError('output release failed')
        second.engine.change_profile = broken
        old = daemon.coordinator.prepared
        config = store.read()
        config.profiles['default'] = Profile('default', 'Default', Layers(normal={'side_2': Action('keys', keys=('KEY_B',))}))
        await asyncio.to_thread(store.save, config, expected_revision=config.revision)
        await daemon.reload_config()
        new = daemon.coordinator.prepared
        assert new is not old and not daemon.config_error
        assert first.engine.profile is new.config.profiles['default'] and not first.stop_requested.is_set()
        assert second.stop_requested.is_set() and 'output release failed' in str(second.failure.result())
        assert second.engine.profile is old.config.profiles['default']
        assert second.device.identity not in daemon.coordinator.engines
        assert first.device.identity in daemon.coordinator.engines
        daemon.sessions.clear()
        await daemon.coordinator.detach(first.device.identity)
    asyncio.run(check())


def keys_store(tmp_path):
    """side_1 holds F23 while pressed: held output a fence must release."""
    from gillete.model import Action, Layers, Profile
    store = ProfileStore(tmp_path / 'profiles.json')
    config = store.read()
    config.profiles['default'] = Profile('default', 'Default', Layers(normal={
        'side_1': Action('keys', keys=('KEY_F23',))}))
    store.save(config, expected_revision=0)
    return store


PRESS, RELEASE = b'\0\0\x1e' + bytes(5), bytes(8)  # side_1 on the keyboard interface


def keys(session):
    return [value for kind, _, value in session.output.events if kind == 'key']


async def until(condition, timeout=2):
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(.001)


def test_binds_cleared_with_a_healthy_keymap_fence_input_until_the_stop_is_reinstalled(tmp_path, monkeypatch):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        daemon.emergency_interval = .1
        session, writer, _ = running_session(monkeypatch, daemon, tmp_path)
        desktop = compositor(daemon, tmp_path)
        watch = asyncio.create_task(daemon.watch_emergency())
        try:
            await until_ready(daemon, session)
            assert daemon.status()['emergency_shortcut'] == 'Ctrl+Alt+Pause'
            writer.send(PRESS)
            await until(lambda: keys(session) == [1])
            desktop.hold = asyncio.Event()
            # A Hyprland config reload clears the binds; the virtual keymap stays healthy.
            desktop.bindings.clear()
            await until(lambda: daemon.status()['emergency_shortcut'] is None, timeout=.5)
            await until(lambda: keys(session) == [1, 0])  # Held output released by the fence.
            writer.send(RELEASE)
            writer.send(PRESS)  # A new press while the stop is missing.
            writer.send(RELEASE)
            await asyncio.sleep(.1)
            assert keys(session) == [1, 0] and session.ready and not session.stop_requested.is_set()
            desktop.hold.set()
            await until(lambda: daemon.status()['emergency_shortcut'] == 'Ctrl+Alt+Pause')
            assert desktop.base() and not daemon.status()['emergency_error']
            writer.send(PRESS)
            await until(lambda: keys(session) == [1, 0, 1])  # Input resumes.
            writer.send(RELEASE)
            await until(lambda: keys(session) == [1, 0, 1, 0])
        finally:
            watch.cancel()
            writer.close()
            session.stop_requested.set()
            await asyncio.gather(watch, daemon.tasks[MODELS[0]], return_exceptions=True)
    asyncio.run(check())


@pytest.mark.parametrize('vanished', ['reload clears keymap and binds', 'while no session was active', 'during setup'])
def test_a_session_admits_no_input_until_the_stop_chord_is_back(tmp_path, monkeypatch, vanished):
    import threading
    from gillete.keyboard_map import KeyboardLost
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        desktop = compositor(daemon, tmp_path)
        await daemon.install_emergency()  # As enable does.
        assert desktop.base() and daemon.status()['emergency_shortcut'] == 'Ctrl+Alt+Pause'
        gate = threading.Event()
        if vanished == 'reload clears keymap and binds':
            first, first_writer, _ = running_session(monkeypatch, daemon, tmp_path)
            await until_ready(daemon, first)
            desktop.bindings.clear()
            first.output.lost.set_exception(KeyboardLost('Gillete function-key map was not retained by Hyprland'))
            await asyncio.wait_for(daemon.tasks[MODELS[0]], 2)
            first_writer.close()
            gate.set()  # The rebuilt session goes straight through setup.
        elif vanished == 'while no session was active':
            desktop.bindings.clear()
            gate.set()
        desktop.hold = asyncio.Event()
        start = len(desktop.calls)
        session, writer, reached = running_session(monkeypatch, daemon, tmp_path, gate=gate)
        try:
            await asyncio.wait_for(reached.wait(), 1)
            if vanished == 'during setup':
                desktop.bindings.clear()  # Hyprland reloads while the session awaits mode entry.
                gate.set()
            # The session reached its admission boundary and is reinstalling the chord.
            await until(lambda: any(call[:1] == ('eval',) and call[1].startswith('hl.bind(')
                                    for call in desktop.calls[start:]))
            writer.send(PRESS)
            await asyncio.sleep(.05)
            assert not session.ready and keys(session) == [] and not desktop.base()
            assert daemon.status()['emergency_shortcut'] is None
            desktop.hold.set()
            await until_ready(daemon, session)
            assert desktop.base() and daemon.status()['emergency_shortcut'] == 'Ctrl+Alt+Pause'
            writer.send(RELEASE)
            await until(lambda: keys(session) == [1, 0])  # Read only once the stop was back.
        finally:
            gate.set()
            if desktop.hold is not None:
                desktop.hold.set()
            writer.close()
            session.stop_requested.set()
            await asyncio.wait_for(daemon.tasks[MODELS[0]], 2)
    asyncio.run(check())


def test_a_queued_wheel_command_is_dropped_while_the_stop_chord_is_missing(tmp_path):
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        desktop = compositor(daemon, tmp_path)
        await daemon.install_emergency()
        session = attached_session(daemon, MODELS[0], tmp_path)
        await daemon.coordinator.attach(session.device.identity, session.engine)
        daemon.coordinator.available = True
        applied = []
        controls = SimpleNamespace(dpi=applied.append, native=applied.append)
        await session.enqueue('dpi', 800)  # The wheel turned while the chord was bound.
        desktop.hold = asyncio.Event()
        desktop.bindings.clear()
        recheck = asyncio.create_task(daemon.check_emergency())
        await until(lambda: not daemon.coordinator.emergency_ready)
        # Admitted at the current generation just before the flag fell.
        session.control_queue.put_nowait((session.engine.generation, 'dpi', 1600))
        worker = asyncio.create_task(session.process_controls(controls))
        try:
            await until(session.control_queue.empty)
            await asyncio.sleep(.05)
            assert applied == []
            desktop.hold.set()
            await asyncio.wait_for(recheck, 1)
            await session.enqueue('dpi', 2400)
            await until(lambda: applied == [2400])
        finally:
            desktop.hold.set()
            session.control_queue.put_nowait(None)
            await asyncio.wait_for(worker, 1)
            await asyncio.gather(recheck, return_exceptions=True)
            daemon.sessions.clear()
            await daemon.coordinator.detach(session.device.identity)
    asyncio.run(check())


def test_a_failed_reinstall_is_reported_and_retried(tmp_path):
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        desktop = compositor(daemon, tmp_path)
        await daemon.install_emergency()
        attached_session(daemon, MODELS[0], tmp_path)  # A session exists, so the stop is watched.
        daemon.emergency_interval, daemon.emergency_retry = .05, .01
        desktop.bindings.clear()
        desktop.fail = RuntimeError('Emergency shortcut: Hyprland is reloading')
        watch = asyncio.create_task(daemon.watch_emergency())
        try:
            await until(lambda: daemon.status()['emergency_error'])
            state = daemon.status()
            assert 'Hyprland is reloading' in state['emergency_error'] and state['emergency_shortcut'] is None
            tries = len(desktop.calls)
            await until(lambda: len(desktop.calls) >= tries + 2)  # Retried with backoff.
            desktop.fail = None
            await until(lambda: daemon.status()['emergency_shortcut'] == 'Ctrl+Alt+Pause')
            assert not daemon.status()['emergency_error'] and desktop.base()
        finally:
            watch.cancel()
            await asyncio.gather(watch, return_exceptions=True)
            daemon.sessions.clear()
    asyncio.run(check())


def test_status_names_a_variant_left_to_another_program(tmp_path):
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        desktop = compositor(daemon, tmp_path)
        foreign = {'key': 'Pause', 'modmask': StopShortcut.parse('Ctrl+Alt+Super+Pause').mask,
                   'dispatcher': 'exec', 'arg': 'user action'}
        desktop.bindings.append(foreign)
        await daemon.install_emergency()
        state = daemon.status()
        assert state['emergency_shortcut'] == 'Ctrl+Alt+Pause'
        assert state['emergency_skipped'] == ['Ctrl+Alt+Super+Pause'] and foreign in desktop.bindings
    asyncio.run(check())


def startup_daemon(tmp_path, model=MODELS[0]):
    store = ProfileStore(tmp_path / 'profiles.json')
    config = store.read()
    config.startup_models = [model]
    store.save(config, expected_revision=0)
    daemon = Daemon(store)
    daemon.coordinator.available = daemon.sleep_monitor_ready = True
    now = [0.0]
    daemon.clock = lambda: now[0]
    return daemon, now


@pytest.mark.parametrize('failures', [1, 3])
def test_a_startup_shortcut_timeout_is_retried_with_backoff(tmp_path, failures):
    async def check():
        daemon, now = startup_daemon(tmp_path)
        compositor(daemon, tmp_path)
        install = daemon.emergency.install
        attempts = []
        async def slow_compositor():
            attempts.append(now[0])
            if len(attempts) <= failures:
                raise TimeoutError()
            await install()
        daemon.emergency.install = slow_compositor
        await daemon.start_preferences()
        assert attempts == [0] and daemon.startup_pending == {MODELS[0]}
        assert daemon.errors[MODELS[0]].endswith('; retrying')
        await daemon.start_preferences()
        assert attempts == [0]  # Not before the backoff.
        now[0] = 2
        await daemon.start_preferences()
        now[0] = 6
        await daemon.start_preferences()
        now[0] = 60
        await daemon.start_preferences()
        if failures == 1:
            assert attempts == [0, 2] and daemon.requested == {MODELS[0]}
            assert MODELS[0] not in daemon.errors and daemon.status()['emergency_shortcut']
        else:
            assert attempts == [0, 2, 6] and not daemon.requested and not daemon.startup_pending
            assert daemon.errors[MODELS[0]] == 'Startup: TimeoutError'
    asyncio.run(check())


def test_a_bind_collision_at_startup_is_recorded_and_not_retried(tmp_path):
    async def check():
        daemon, now = startup_daemon(tmp_path)
        desktop = compositor(daemon, tmp_path)
        desktop.bindings.append({'key': 'Pause', 'modmask': 12, 'dispatcher': 'exec', 'arg': 'user action'})
        with pytest.raises(BindCollision):
            await daemon.emergency.install()  # The real collision branch.
        calls = len(desktop.calls)
        await daemon.start_preferences()
        assert len(desktop.calls) > calls
        error = daemon.status()['devices'][MODELS[0]]['error']
        assert error.startswith('Startup: Ctrl+Alt+Pause is already bound') and 'retrying' not in error
        assert not daemon.requested and not daemon.startup_pending
        calls = len(desktop.calls)
        now[0] = 60
        await daemon.start_preferences()
        assert len(desktop.calls) == calls
        assert desktop.bindings == [{'key': 'Pause', 'modmask': 12, 'dispatcher': 'exec', 'arg': 'user action'}]
    asyncio.run(check())


def test_a_bind_collision_at_session_admission_is_not_retried(tmp_path, monkeypatch):
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        daemon.coordinator.available = True
        session, writer, _ = running_session(monkeypatch, daemon, tmp_path)
        desktop = daemon.emergency.hyprctl
        desktop.bindings.append({'key': 'Pause', 'modmask': 12, 'dispatcher': 'exec', 'arg': 'user action'})
        try:
            await asyncio.wait_for(daemon.tasks[MODELS[0]], 2)
        finally:
            writer.close()
        assert 'already bound' in session.error and not session.retryable and not session.ready
    asyncio.run(check())


def test_a_failed_shortcut_removal_at_shutdown_is_logged(tmp_path, caplog):
    import logging
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        async def idle():
            await asyncio.Future()
        daemon.focus.run = daemon.watch_sleep = daemon.watch_seat = idle
        daemon.watch_config = daemon.supervise = daemon.watch_emergency = idle
        async def remove():
            raise RuntimeError('Emergency shortcut: compositor went away')
        daemon.emergency.remove = remove
        daemon.shutdown.set()
        try:
            with caplog.at_level(logging.WARNING, logger='gillete.service'):
                await daemon.run(tmp_path / 'runtime/control.sock')
        finally:
            for sig in (signal.SIGINT, signal.SIGTERM):
                asyncio.get_running_loop().remove_signal_handler(sig)
        warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
        assert len(warnings) == 1 and 'could not be removed' in warnings[0].getMessage()
        assert 'compositor went away' in caplog.text
    asyncio.run(check())


def test_a_failing_macro_is_shown_as_the_action_error_and_logged(tmp_path, monkeypatch, caplog):
    import errno
    import logging
    from gillete.model import Action, Layers, Profile, Step
    async def check():
        store = ProfileStore(tmp_path / 'profiles.json')
        config = store.read()
        config.profiles['default'] = Profile('default', 'Default', Layers(normal={
            'side_1': Action('macro', steps=(Step('down', key='KEY_F23'), Step('up', key='KEY_F23')))}))
        store.save(config, expected_revision=0)
        daemon = Daemon(store)
        daemon.coordinator.available = True
        mouse = fake_mouse(monkeypatch, daemon, tmp_path)
        def closed(self, code, value):
            raise OSError(errno.ENODEV, 'virtual keyboard closed')
        monkeypatch.setattr(mouse.Output, 'key', closed)
        session, writer = mouse.make()
        daemon.sessions[MODELS[0]] = session
        daemon.tasks[MODELS[0]] = asyncio.create_task(session.run())
        try:
            with caplog.at_level(logging.ERROR, logger='gillete'):
                await until_ready(daemon, session)
                writer.send(PRESS)
                writer.send(RELEASE)
                await until(lambda: daemon.status()['devices'][MODELS[0]]['action_error'])
            assert 'virtual keyboard closed' in daemon.status()['devices'][MODELS[0]]['action_error']
            assert any(record.exc_info and MODELS[0] in record.getMessage() and 'side_1' in record.getMessage()
                       for record in caplog.records)
        finally:
            writer.close()
            session.stop_requested.set()
            await asyncio.gather(daemon.tasks[MODELS[0]], return_exceptions=True)
    asyncio.run(check())
