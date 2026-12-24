"""Real packet buffers, simulated outputs: no desktop or physical mouse access."""

import asyncio
from copy import deepcopy
import socket
import threading
import time
from types import SimpleNamespace
from typing import Any

from evdev import ecodes as E
import pytest


from gillete.device_session import DeviceSession
from gillete.devices import Device
from gillete.compile_onboard import CONTROL_IDS
from gillete.engine import Engine
from gillete.focus import ProfileCoordinator
from gillete.macros import KeyLedger, RecordingOutput
from gillete.mouse_snapshot import Snapshot
from gillete.model import Action, Layers, MODELS, Profile
from gillete.profiles import Configuration, Rule, Window, prepare
from gillete.bindings import Location
from gillete.protocol import DamagedReply, DeviceStatusError, DeviceUnavailable, RecoveryRequired
from gillete.reports import Frame
from gillete.runtime import Router
from narrowing import present
from session_helpers import handle_commands, idle_mouse


class TrackedRouter(Router):
    def __init__(self, engine):
        super().__init__(engine)
        self.receipts = asyncio.Queue()

    async def feed(self, frame, **kwargs):
        await super().feed(frame, **kwargs)
        self.receipts.put_nowait(frame)

    async def processed(self, count=1):
        for _ in range(count):
            await asyncio.wait_for(self.receipts.get(), 15)


async def setup_session(tmp_path, model=MODELS[0]):
    first = Profile('default', 'First', Layers(normal={'side_1': Action('keys', keys=('KEY_A',))}))
    second = Profile('next', 'Second', Layers(normal={'side_1': Action('keys', keys=('KEY_B',))}))
    config = Configuration(profiles={'default': first, 'next': second}, rules=[Rule('next', app_class='next')])
    coordinator = ProfileCoordinator(config)
    pins = []
    async def pin(model, profile): pins.append((model, profile))
    session = DeviceSession(idle_mouse(model), coordinator, tmp_path, pin)
    output = RecordingOutput()
    engine = Engine(model, first, KeyLedger(output), input_boundary=session.stream.capture_pending,
                    dpi=lambda target: session.enqueue('dpi', target),
                    device_action=lambda target: session.enqueue('native', target),
                    select_profile=lambda target: session.enqueue('profile', target))
    session.engine = engine
    session.failure = asyncio.get_running_loop().create_future()
    await coordinator.attach('test', engine)
    await coordinator.focus_changed(Window('one', 'first'))
    return session, output, pins


@pytest.mark.parametrize('buffer', ['hidraw', 'python'])
@pytest.mark.parametrize('boundary', ['focus', 'pinned_focus', 'profile', 'emergency', 'monitor_lost', 'focus_query'])
def test_buffered_press_never_runs_after_cancellation_until_release_and_fresh_press(tmp_path, buffer, boundary):
    async def check():
        session, output, _ = await setup_session(tmp_path)
        engine, coordinator = session.engine, session.coordinator
        reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        reader.setblocking(False)
        session.inputs.fds[reader.fileno()] = '02'
        router = TrackedRouter(engine)
        task = None
        press = b'\0\0\x1e' + bytes(5)
        try:
            writer.send(press)
            if buffer == 'python':
                session.stream.read(reader.fileno())
            if boundary == 'focus':
                await coordinator.focus_changed(Window('two', 'next'))
            elif boundary == 'pinned_focus':
                coordinator.config.pinned[MODELS[0]] = 'default'
                await coordinator.focus_changed(Window('two', 'next'))
            elif boundary == 'profile':
                config = deepcopy(coordinator.config)
                config.pinned[MODELS[0]] = 'next'
                await coordinator.reload(prepare(config))
            elif boundary == 'emergency':
                await engine.cancel(preserve_pointer=False)
            elif boundary == 'focus_query':
                await coordinator.focus_event(moved=True)
                await coordinator.focus_changed(Window('two', 'next'), revision=coordinator.focus_revision)
            else:
                await coordinator.unavailable()
                await coordinator.focus_changed(Window('two', 'next'))
            task = asyncio.create_task(session.stream.process(router))
            await router.processed()
            assert not output.events and 'side_1' in engine.disarmed
            # A duplicate held report is not a new press in the new generation.
            writer.send(press)
            session.stream.read(reader.fileno())
            await router.processed()
            assert not output.events
            for raw in (bytes(8), press, bytes(8)):
                writer.send(raw)
                session.stream.read(reader.fileno())
                await router.processed()
            key = E.KEY_A if boundary in {'pinned_focus', 'emergency'} else E.KEY_B
            assert output.events == [('key', key, 1), ('key', key, 0)]
            assert not engine.disarmed and not engine.ledger.holders
        finally:
            session.stop_requested.set()
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            await coordinator.detach('test')
            reader.close()
            writer.close()
    asyncio.run(check())


def test_stale_reports_preserve_pointer_motion_and_releases_but_not_wheel_actions():
    async def check():
        profile = Profile('p', 'P', Layers(normal={'wheel_up': Action('turbo', keys=('KEY_1',), playback='toggle')}))
        stored = {('left_click', False): Action('keys', keys=('BTN_LEFT',))}
        output = RecordingOutput()
        engine = Engine(MODELS[0], profile, KeyLedger(output), stored=stored)
        router = Router(engine)
        await router.feed(Frame('pointer', frozenset({'left_click'})))
        await engine.cancel()  # Ordinary focus change preserves a native drag.
        await router.feed(Frame('pointer', motion=(('REL_X', 5),), pulses=(('wheel_up', 2),)), activate=False)
        assert output.events == [('key', E.BTN_LEFT, 1), ('key', E.BTN_LEFT, 0), ('relative', E.REL_X, 5)]
        assert not engine.macros.jobs and not engine.ledger.holders
        await router.feed(Frame('pointer', pulses=(('wheel_up', 1),)))
        await asyncio.sleep(0)
        assert engine.macros.jobs
        await router.close()
        assert not engine.ledger.holders
    asyncio.run(check())


def test_report_waiting_on_mode_query_is_rechecked_after_focus_changes(tmp_path):
    async def check():
        session, output, _ = await setup_session(tmp_path)
        querying, finish = asyncio.Event(), asyncio.Event()
        async def mode_query():
            querying.set()
            await finish.wait()
        session.mode.verify = mode_query
        session.mode.needs_check = True
        reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        reader.setblocking(False)
        session.inputs.fds[reader.fileno()] = '02'
        router = TrackedRouter(session.engine)
        task = asyncio.create_task(session.stream.process(router))
        try:
            writer.send(b'\0\0\x1e' + bytes(5))
            session.stream.read(reader.fileno())
            await asyncio.wait_for(querying.wait(), 15)
            await session.coordinator.focus_changed(Window('two', 'next'))
            finish.set()
            await router.processed()
            assert not output.events and 'side_1' in session.engine.disarmed
        finally:
            finish.set()
            session.stop_requested.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await session.coordinator.detach('test')
            reader.close()
            writer.close()
    asyncio.run(check())


def test_old_cross_interface_trigger_and_button_wait_for_release_without_restarting_shift():
    async def check():
        profile = Profile('p', 'P', Layers(normal={'ring_finger': Action('hypershift', playback='toggle'),
                                                  'side_1': Action('keys', keys=('KEY_A',))},
                                          shifted={'side_1': Action('keys', keys=('KEY_B',))}))
        output = RecordingOutput()
        engine = Engine(MODELS[1], profile, KeyLedger(output))
        router = Router(engine)
        for source, control in (('vendor', 'ring_finger'), ('side', 'side_1')):
            await router.feed(Frame(source, frozenset({control})), activate=False)
            await router.feed(Frame(source, frozenset({control})))
        assert not engine.shifted and not output.events
        for source in ('side', 'vendor'):
            await router.feed(Frame(source))
        await router.feed(Frame('vendor', frozenset({'ring_finger'})))
        await router.feed(Frame('side', frozenset({'side_1'})))
        assert engine.shifted and output.events == [('key', E.KEY_B, 1)]
        await router.close()
        assert output.events[-1] == ('key', E.KEY_B, 0)
    asyncio.run(check())


@pytest.mark.parametrize('reason', ['cancel', 'stop', 'unavailable', 'focus_pending'])
def test_button_command_waiting_for_hardware_lock_cannot_write_after_cancellation(tmp_path, reason):
    async def check():
        session, _, pins = await setup_session(tmp_path)
        writes = []
        controls = SimpleNamespace(dpi=lambda target: writes.append(('dpi', target)),
                                   native=lambda target: writes.append(('native', target)))
        engine = session.engine
        engine.profile.common.normal.update({'side_2': Action('dpi', target='up'),
                                              'side_3': Action('profile', target='next'),
                                              'side_4': Action('device', target='wheel_mode_cycle')})
        for control in ('side_2', 'side_3', 'side_4'):
            await engine.press(control)
            await engine.release(control)
        await session.io_lock.acquire()
        session.controls = controls
        task = asyncio.create_task(session.process_controls())
        await asyncio.sleep(0)  # First command has left the queue and waits for the lock.
        assert session.control_queue.qsize() == 2
        if reason == 'cancel':
            await engine.cancel()
        elif reason == 'stop':
            session.stop_requested.set()
        elif reason == 'focus_pending':
            session.coordinator.focus_pending = True
        else:
            session.coordinator.available = False
        session.io_lock.release()
        await handle_commands(session, worker=task)
        assert not writes and not pins
        # A subsequently enabled, freshly pressed action still works normally.
        session.stop_requested.clear()
        session.coordinator.available = True
        session.coordinator.focus_pending = False
        for control in ('side_2', 'side_3', 'side_4'):
            await engine.press(control)
            await engine.release(control)
        await handle_commands(session)
        assert writes == [('dpi', 'up'), ('native', 'wheel_mode_cycle')]
        assert pins == [(MODELS[0], 'next')]
    asyncio.run(check())


def test_pending_focus_drains_motion_releases_and_held_state_but_never_activates_actions(tmp_path):
    async def check():
        session, output, pins = await setup_session(tmp_path)
        engine, coordinator = session.engine, session.coordinator
        engine.stored = {('left_click', False): Action('keys', keys=('BTN_LEFT',))}
        router = TrackedRouter(engine)
        task = asyncio.create_task(session.stream.process(router))
        async def frame(held=(), **kwargs):
            session.stream.frames.put_nowait((time.monotonic(), engine.generation, Frame('test', frozenset(held), **kwargs)))
            await router.processed()
        try:
            await frame(('left_click',))
            await coordinator.focus_event(moved=True)
            assert coordinator.available and coordinator.focus_pending and not session.current_input(engine.generation)
            await frame(('left_click', 'side_1'), motion=(('REL_X', 5),), pulses=(('wheel_up', 1),))
            assert output.events == [('key', E.BTN_LEFT, 1), ('relative', E.REL_X, 5)]
            assert 'side_1' in engine.disarmed
            await frame(('side_1',))  # Release the existing drag while the query is pending.
            assert output.events[-1] == ('key', E.BTN_LEFT, 0)
            writes = []
            controls = SimpleNamespace(dpi=lambda target: writes.append(target), native=lambda target: writes.append(target))
            for kind, target in (('dpi', 'up'), ('native', 'wheel_mode_cycle'), ('profile', 'next')):
                await session.enqueue(kind, target)
            await handle_commands(session, controls)
            assert not writes and not pins
            await coordinator.focus_changed(Window('two', 'next'), revision=coordinator.focus_revision)
            assert not coordinator.focus_pending and session.current_input(engine.generation)
            await frame(('side_1',))  # Still held is not a fresh press in the new profile.
            assert not engine.ledger.holders
            await frame()
            await frame(('side_1',))
            await frame()
            assert output.events[-2:] == [('key', E.KEY_B, 1), ('key', E.KEY_B, 0)]
        finally:
            session.stop_requested.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await coordinator.detach('test')
    asyncio.run(check())


def test_admitted_hardware_operation_finishes_before_cancellation_releases_its_lock(tmp_path):
    async def check():
        session, _, _ = await setup_session(tmp_path)
        started, finish = asyncio.Event(), threading.Event()
        writes = []
        loop = asyncio.get_running_loop()
        def operation():
            loop.call_soon_threadsafe(started.set)
            if not finish.wait(15): raise RuntimeError('Test worker was not released')
            writes.append('completed')
        task = asyncio.create_task(session.hardware_call(operation, generation=session.engine.generation))
        try:
            await asyncio.wait_for(started.wait(), 15)
            task.cancel()
            await session.engine.cancel()
            await asyncio.sleep(0)
            assert not task.done() and session.io_lock.locked()
        finally:
            finish.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert writes == ['completed'] and not session.io_lock.locked()
    asyncio.run(check())


def test_command_queue_overflow_skips_the_excess_command_and_keeps_the_session(tmp_path):
    async def check():
        session, _, pins = await setup_session(tmp_path)
        writes = []
        controls = SimpleNamespace(dpi=lambda target: writes.append(target))
        for _ in range(session.control_queue.maxsize):
            await session.enqueue('dpi', 'up')
        await session.enqueue('dpi', 'skipped')
        assert not session.stop_requested.is_set() and not session.failure.done()
        assert session.action_error == 'Too many mouse commands at once; some were skipped'
        await handle_commands(session, controls)
        assert writes == ['up'] * session.control_queue.maxsize and not pins
    asyncio.run(check())


@pytest.mark.parametrize('kind', ['dpi', 'native'])
@pytest.mark.parametrize('error, reported', [
    (DeviceStatusError(3), 'Mouse command failed: Command rejected'),
    (DamagedReply('Damaged reply'), 'Mouse command failed: Damaged reply'),
    (ValueError(), 'Mouse command failed: ValueError'),
    (DeviceUnavailable('Receiver unplugged'), None),
    (RecoveryRequired('The old value is not back'), None)])
def test_a_button_command_the_mouse_refuses_is_reported_and_only_a_lost_mouse_ends_the_session(tmp_path, caplog, kind, error, reported):
    async def check():
        session, _, _ = await setup_session(tmp_path)
        outcomes, asked = [error, (800, 800)], []

        def command(target, **_options):
            asked.append(target)
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        session.dpi_changed = lambda pair: asked.append(pair)
        await session.enqueue(kind, 'first')
        await session.enqueue(kind, 'second')
        controls = SimpleNamespace(**{kind: command})
        if reported is None:
            session.controls = controls
            with pytest.raises(type(error), match=str(error)):
                await asyncio.wait_for(session.process_controls(), 15)
            assert asked == ['first'] and not session.action_error
        else:
            await handle_commands(session, controls)
            assert asked == ['first', 'second'] + [(800, 800)] * (kind == 'dpi')
            assert session.action_error == reported and not session.stop_requested.is_set()
            assert f'{kind}(first) failed' in caplog.text
    asyncio.run(check())


@pytest.mark.parametrize('failure', ['undrained', 'overflow', 'disconnect'])
def test_uncertain_input_buffer_stops_before_queued_actions_execute(tmp_path, failure):
    async def check():
        session, output, _ = await setup_session(tmp_path)
        reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        reader.setblocking(False)
        session.inputs.fds[reader.fileno()] = '02'
        try:
            if failure == 'overflow':
                for _ in range(session.stream.frames.maxsize):
                    session.stream.frames.put_nowait((0, session.engine.generation, Frame('side')))
            for _ in range(129 if failure == 'undrained' else 1):
                writer.send(b'' if failure == 'disconnect' else b'\0\0\x1e' + bytes(5))
            await session.engine.cancel()
            assert session.stop_requested.is_set() and session.failure.done()
            assert str(session.failure.result())
            await asyncio.wait_for(session.stream.process(Router(session.engine)), 15)
            assert not output.events
        finally:
            reader.close()
            writer.close()
    asyncio.run(check())


@pytest.mark.parametrize('worker_error', [None, DeviceUnavailable('No reply after disconnect'),
                                        RecoveryRequired('Settings recovery required at timeout.json')])
def test_disconnect_releases_turbo_before_waiting_for_an_admitted_usb_operation(tmp_path, monkeypatch, worker_error):
    import gillete.device_session as sessions
    async def check():
        model = MODELS[0]
        device = Device(model, 'Test', '2.4 GHz', 0xB4, '/test', 'test')
        snapshot = Snapshot(0xB4, model, 'test', 1, (1,), 1, set(CONTROL_IDS[model].values()),
                            {Location(1, c, l): bytes((1, c, 0)) + bytes.fromhex('0202001e000000')
                             for c in CONTROL_IDS[model].values() for l in (0, 1)},
                            {'dpi': '01070807080000', 'stages': '01010101032003200000' + '00' * 28})
        class IO:
            product, mode, closed = 0xB4, bytes(2), False
            def __enter__(self): return self
            def __exit__(self, *_): self.closed = True
            def device_serial(self): return 'test'
            def execute(self, command): return self.mode
            def _exchange(self, command): self.mode = command.payload
        io = IO()
        pressed, blocked, finish = asyncio.Event(), asyncio.Event(), threading.Event()
        loop = asyncio.get_running_loop()
        class Output(RecordingOutput):
            def __init__(self, suffix, signature=None):
                super().__init__()
                self.closed = False
                self.keymap = SimpleNamespace(watch=self.watch)
            async def watch(self, _wake, _sleeping): await asyncio.Future()
            async def prepare_keyboard(self): pass
            async def restore_keyboard(self): pass
            def close(self): self.closed = True
            def key(self, code, value):
                super().key(code, value)
                if code == E.KEY_1 and value: pressed.set()
        class Controls:
            def __init__(self, *_args): pass
            def dpi(self, target):
                loop.call_soon_threadsafe(blocked.set)
                if not finish.wait(60): raise RuntimeError('Test USB operation was not released')
                if worker_error is not None: raise worker_error
        monkeypatch.setattr(sessions, 'inspect', lambda *_: snapshot)
        monkeypatch.setattr(sessions, 'transport', lambda *_: io)
        monkeypatch.setattr(sessions, 'UInputOutput', Output)
        monkeypatch.setattr(sessions, 'Controls', Controls)
        profile = Profile('default', 'Default', Layers(normal={
            'side_1': Action('turbo', keys=('KEY_1',), playback='toggle'),
            'side_2': Action('dpi', target='up')}))
        coordinator = ProfileCoordinator(Configuration(profiles={'default': profile}))
        coordinator.available = True
        session = DeviceSession(device, coordinator, tmp_path, None)
        reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        reader.setblocking(False)
        fd = reader.detach()  # DeviceSession owns/ closes this real packet socket.
        monkeypatch.setattr(session.inputs, 'open', lambda: session.inputs.fds.update({fd: '02'}))
        task = asyncio.create_task(session.run())
        try:
            async with asyncio.timeout(15):
                while not session.ready:
                    assert not task.done(), session.error
                    await asyncio.sleep(.001)
            writer.send(b'\0\0\x1e' + bytes(5))
            await asyncio.wait_for(pressed.wait(), 15)
            writer.send(bytes(8))
            writer.send(b'\0\0\x1f' + bytes(5))
            await asyncio.wait_for(blocked.wait(), 15)
            session.fail(DeviceUnavailable('Mouse input disconnected'))
            async with asyncio.timeout(15):  # Well before the blocked USB operation gives up.
                while session.engine.macros.jobs or session.engine.ledger.holders:
                    await asyncio.sleep(.001)
            count = len(session.output.events)
            assert not task.done() and session.io_lock.locked() and not io.closed
            assert io.mode == b'\3\0'
            await asyncio.sleep(.02)
            assert len(session.output.events) == count  # No repeating keys while USB finishes.
        finally:
            finish.set()
            session.stop_requested.set()
            await asyncio.wait_for(task, 15)
            writer.close()
        assert io.mode == bytes(2) and io.closed and session.output.closed
        assert 'disconnected' in session.error and not session.ready
        assert not session.engine.macros.jobs and not session.engine.ledger.holders
        assert session.retryable is (worker_error is None or isinstance(worker_error, DeviceUnavailable))
        if worker_error is not None:
            assert 'Session worker failed' in session.error and str(worker_error) in session.error
        keys = [value for kind, code, value in session.output.events if kind == 'key' and code == E.KEY_1]
        assert keys and keys[::2] == [1] * (len(keys) // 2) and keys[1::2] == [0] * (len(keys) // 2)
    asyncio.run(check())


def test_uinput_key_whose_syn_fails_stays_owned_until_stop_all_releases_it(tmp_path):
    from gillete.runtime import UInputOutput
    from gillete.service import Daemon
    from gillete.profiles import ProfileStore
    class FakeUInput:
        def __init__(self):
            self.events, self.fail_syn = [], False
        def write(self, kind, code, value):
            self.events.append((kind, code, value))
        def syn(self):
            if self.fail_syn:
                raise OSError('syn failed')
            self.events.append('syn')
    async def check():
        output = UInputOutput.__new__(UInputOutput)
        device: Any = FakeUInput()
        output.device, output.closed = device, False
        profile = Profile('default', 'Default', Layers(normal={'side_1': Action('keys', keys=('KEY_A',))}))
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        present(daemon.coordinator.config).profiles['default'] = profile
        engine = Engine(MODELS[0], profile, KeyLedger(output))
        await daemon.coordinator.attach('test', engine)
        output.device.fail_syn = True
        with pytest.raises(OSError, match='syn failed'):
            await engine.press('side_1')
        assert output.device.events == [(E.EV_KEY, E.KEY_A, 1)]
        assert set(engine.ledger.holders) == {E.KEY_A}
        output.device.fail_syn = False
        await daemon.command({'command': 'stop-actions'})
        assert output.device.events[-2:] == [(E.EV_KEY, E.KEY_A, 0), 'syn']
        assert not engine.ledger.owners and not engine.ledger.holders
        await daemon.coordinator.detach('test')
    asyncio.run(check())


def test_focus_change_releases_an_orphaned_macro_but_keeps_a_native_drag(tmp_path):
    from gillete.model import Step
    class FlakyOutput(RecordingOutput):
        fail_up = False
        def key(self, code, value):
            if value == 0 and self.fail_up:
                raise OSError('uinput write failed')
            super().key(code, value)
    async def check():
        profile = Profile('default', 'Default', Layers(normal={'side_1': Action('macro', playback='once', steps=(
            Step('down', key='KEY_LEFTCTRL'), Step('wait', milliseconds=10), Step('up', key='KEY_LEFTCTRL')))}))
        coordinator = ProfileCoordinator(Configuration(profiles={'default': profile}))
        output = FlakyOutput()
        engine = Engine(MODELS[0], profile, KeyLedger(output),
                        stored={('left_click', False): Action('keys', keys=('BTN_LEFT',))})
        await coordinator.attach('test', engine)
        await coordinator.focus_changed(Window('0x1', 'first'))
        await engine.press('left_click')
        await engine.press('side_1')
        await engine.release('side_1')
        output.fail_up = True
        await asyncio.wait_for(asyncio.gather(*engine.macros.jobs.values(), return_exceptions=True), 15)
        await asyncio.sleep(0)
        assert engine.macros.orphans and set(engine.ledger.holders) == {E.BTN_LEFT, E.KEY_LEFTCTRL}
        output.fail_up = False
        assert await coordinator.focus_changed(Window('0x2', 'second'))
        assert ('key', E.KEY_LEFTCTRL, 0) in output.events
        assert set(engine.ledger.holders) == {E.BTN_LEFT} and 'left_click' in engine.pressed
        assert not engine.macros.orphans
        await coordinator.detach('test')
        assert not engine.ledger.holders
    asyncio.run(check())
