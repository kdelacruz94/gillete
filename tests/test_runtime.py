import asyncio
from pathlib import Path
import socket
from types import SimpleNamespace

from evdev import ecodes

from gillete import runtime
from gillete.engine import Engine
from gillete.macros import KeyLedger, RecordingOutput
from gillete.model import Action, Layers, MODELS, Profile
from gillete.reports import Frame, decode
from gillete.runtime import Router
from gillete.stored_actions import decode as decode_stored
from narrowing import present
from session_helpers import idle_mouse


def test_cross_interface_shift_chord_and_wheel_have_balanced_outputs():
    async def check():
        profile = Profile('p', 'P', Layers(normal={
            'ring_finger': Action('hypershift', playback='held'),
            'side_1': Action('keys', keys=('KEY_A',)),
            'wheel_down': Action('keys', keys=('KEY_1',))},
            shifted={'side_1': Action('keys', keys=('KEY_LEFTCTRL', 'KEY_K'))}))
        sink = RecordingOutput()
        engine = Engine(MODELS[1], profile, KeyLedger(sink))
        router = Router(engine)
        await router.feed(present(decode(MODELS[1], '01', b'\4\x59' + bytes(14))))
        await router.feed(present(decode(MODELS[1], '02', b'\0\0\x1e' + bytes(5))))
        await router.feed(present(decode(MODELS[1], '01', b'\4' + bytes(15))))
        await router.feed(present(decode(MODELS[1], '02', bytes(8))))
        await router.feed(Frame('00:pointer', motion=(('REL_X', 5),), pulses=(('wheel_down', 2),)))
        assert sink.events[:4] == [('key', ecodes.KEY_LEFTCTRL, 1), ('key', ecodes.KEY_K, 1),
                                  ('key', ecodes.KEY_K, 0), ('key', ecodes.KEY_LEFTCTRL, 0)]
        assert sink.events[4:] == [('relative', ecodes.REL_X, 5), ('key', ecodes.KEY_1, 1),
                                  ('key', ecodes.KEY_1, 0), ('key', ecodes.KEY_1, 1), ('key', ecodes.KEY_1, 0)]
        await router.close()
        assert not engine.ledger.holders
    asyncio.run(check())


def test_duplicate_reports_and_focus_cancellation_require_a_fresh_press():
    async def check():
        profile = Profile('p', 'P', Layers(normal={'side_1': Action('turbo', keys=('KEY_1',), playback='toggle')}))
        sink = RecordingOutput()
        engine = Engine(MODELS[1], profile, KeyLedger(sink))
        router = Router(engine)
        frame = Frame('02:keyboard', frozenset({'side_1'}))
        await router.feed(frame)
        await asyncio.sleep(.01)
        await router.feed(frame)
        assert engine.macros.jobs
        await engine.cancel()
        count = len(sink.events)
        await router.feed(frame)
        await asyncio.sleep(.12)
        assert len(sink.events) == count and not engine.macros.jobs
        await router.feed(Frame('02:keyboard'))
        await router.feed(frame)
        await asyncio.sleep(.01)
        assert engine.macros.jobs
        await router.close()
        assert not engine.ledger.holders
    asyncio.run(check())


def test_exact_saved_assignments_decode_and_unknown_synapse_actions_stay_unknown():
    assert decode_stored(bytes.fromhex('020200e0000000'), MODELS[0]) == Action('keys', keys=('KEY_LEFTCTRL',))
    assert decode_stored(bytes.fromhex('02020222000000'), MODELS[0]) == Action('keys', keys=('KEY_LEFTSHIFT', 'KEY_5'))
    assert decode_stored(bytes.fromhex('0201001e000000'), MODELS[1]) == Action('keys', keys=('KEY_1',))
    assert decode_stored(bytes.fromhex('0d04004b008e00'), MODELS[0]) is None
    assert decode_stored(bytes.fromhex('05020000000000'), MODELS[0]) is None


def test_describing_synapse_families_does_not_claim_known_timing_or_executable_macros():
    from gillete.compile_onboard import describe_function
    for raw, name in (('0d04004b008e00', 'Pageup'), ('0d04004e008e00', 'Pagedown'),
                      ('0d04001c008e00', 'Y'), ('0e0301008e0000', 'LeftClick')):
        function = bytes.fromhex(raw)
        description = describe_function(function)
        assert name in description and '0x008e' in description and 'unverified' in description
        assert decode_stored(function, MODELS[0]) is None
    function = bytes.fromhex('05020000000000')
    assert 'reference 0x0000' in describe_function(function) and 'unresolved' in describe_function(function)
    assert decode_stored(function, MODELS[0]) is None


def test_default_mouse_drag_survives_focus_change_but_not_emergency_stop():
    async def check():
        output = RecordingOutput()
        stored = {('left_click', False): Action('keys', keys=('BTN_LEFT',))}
        engine = Engine(MODELS[1], Profile('p', 'P'), KeyLedger(output), stored=stored)
        await engine.press('left_click')
        await engine.change_profile(Profile('next', 'Next'))
        assert output.events == [('key', ecodes.BTN_LEFT, 1)]
        await engine.release('left_click')
        assert output.events[-1] == ('key', ecodes.BTN_LEFT, 0)
        await engine.press('left_click')
        await engine.cancel(preserve_pointer=False)
        assert output.events[-1] == ('key', ecodes.BTN_LEFT, 0)
        assert not engine.ledger.holders
    asyncio.run(check())


def test_virtual_keyboard_targets_the_hyprland_instance_the_focus_watcher_selected(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from gillete import device_session as sessions, keyboard_map, runtime
    from gillete.device_session import DeviceSession
    from gillete.focus import HyprlandWatcher, ProfileCoordinator
    from gillete.profiles import Configuration

    # A daemon started by systemd may lack the variable; the watcher finds the
    # instance by its event socket and the keymap must follow that choice.
    monkeypatch.delenv('HYPRLAND_INSTANCE_SIGNATURE', raising=False)
    monkeypatch.chdir(tmp_path)  # The path of a socket has to be short.
    Path('hypr/watched').mkdir(parents=True)
    coordinator = ProfileCoordinator(Configuration())
    watcher = HyprlandWatcher(coordinator, runtime=Path())
    assert watcher.signature == '' and coordinator.signature == ''
    with socket.socket(socket.AF_UNIX) as listening:
        listening.bind('hypr/watched/.socket2.sock')
        listening.listen()
        watcher.socket_path()
    assert watcher.signature == coordinator.signature == 'watched'

    class Device:
        def __init__(self, events, **kwargs): pass
        def close(self): pass
    class Process:
        returncode = 0
        async def communicate(self): return b'ok', b''
    commands = []
    async def run(*argv, **kwargs):
        commands.append(argv)
        return Process()
    monkeypatch.setattr(runtime, 'UInput', Device)
    monkeypatch.setattr(keyboard_map.asyncio, 'create_subprocess_exec', run)
    output = runtime.UInputOutput('00e8', signature=coordinator.signature)
    asyncio.run(output.keymap.hyprctl('-j', 'devices'))
    assert commands == [('hyprctl', '-i', 'watched', '-j', 'devices')]

    # A session hands the watcher's choice to the output it creates.
    created = []
    def created_output(suffix, signature=None):
        created.append(signature)
        raise RuntimeError('stop after output creation')
    monkeypatch.setattr(sessions, 'UInputOutput', created_output)
    monkeypatch.setattr(sessions, 'from_snapshot', lambda snapshot: ({}, None))
    monkeypatch.setattr(sessions, 'recover_leases', lambda *_args: None)
    monkeypatch.setattr(DeviceSession, 'inspect_mouse', lambda self: SimpleNamespace(settings={}, metadata={}))
    monkeypatch.setattr(DeviceSession, 'validate_profiles', lambda self, config: None)
    coordinator.available = True
    session = DeviceSession(idle_mouse(), coordinator, tmp_path, None)
    asyncio.run(session.run())
    assert created == ['watched'] and session.error == 'stop after output creation'


def test_wheel_burst_mapped_to_dpi_skips_excess_commands_and_keeps_the_session(tmp_path):
    from gillete.device_session import DeviceSession
    from gillete.focus import ProfileCoordinator
    from gillete.profiles import Configuration
    async def check():
        profile = Profile('default', 'Default', Layers(normal={'wheel_up': Action('dpi', target='up')}))
        coordinator = ProfileCoordinator(Configuration(profiles={'default': profile}))
        session = DeviceSession(idle_mouse(), coordinator, tmp_path, None)
        session.failure = asyncio.get_running_loop().create_future()
        engine = Engine(MODELS[0], profile, KeyLedger(RecordingOutput()),
                        dpi=lambda target: session.enqueue('dpi', target))
        session.engine = engine
        await Router(engine).feed(Frame('00:pointer', pulses=(('wheel_up', 40),)))
        assert not session.stop_requested.is_set() and not session.failure.done()
        assert session.action_error == 'Too many mouse commands at once; some were skipped'
        assert session.control_queue.qsize() == session.control_queue.maxsize
    asyncio.run(check())


def test_the_virtual_device_gets_every_key_and_movement(monkeypatch):
    sent = []
    monkeypatch.setattr(runtime, 'UInput', lambda *_args, **_options: SimpleNamespace(
        write=lambda *event: sent.append(event), syn=lambda: sent.append('syn'), close=lambda: sent.append('close')))
    output = runtime.UInputOutput('test')
    output.key(ecodes.KEY_A, 1)
    output.relative(ecodes.REL_X, -5)
    output.close()
    output.close()
    assert sent == [(ecodes.EV_KEY, ecodes.KEY_A, 1), 'syn', (ecodes.EV_REL, ecodes.REL_X, -5), 'syn', 'close']


def test_hypershift_is_pressed_first_and_released_last_within_one_report():
    async def check():
        def key(name):
            return Action('keys', keys=(name,))
        # Names on both sides of the trigger's, so that no sorting by name can pass.
        shift = Action('hypershift', playback='held')
        profile = Profile('p', 'P', Layers(normal={'ring_finger': shift, 'dpi_up': key('KEY_1'), 'side_1': key('KEY_2')},
                                           shifted={'dpi_up': key('KEY_A'), 'side_1': key('KEY_B')}))
        sink = RecordingOutput()
        engine = Engine(MODELS[1], profile, KeyLedger(sink))
        router, order = Router(engine), []
        release = engine.release

        async def released(control):
            order.append(control)
            await release(control)
        engine.release = released
        held = frozenset({'ring_finger', 'dpi_up', 'side_1'})
        await router.feed(Frame('00:pointer', held))
        assert {event[1] for event in sink.events} == {ecodes.KEY_A, ecodes.KEY_B}  # Not the keys without HyperShift.
        await router.feed(Frame('00:pointer'))
        assert order[-1] == 'ring_finger' and set(order) == held and not engine.ledger.holders
        await router.close()
    asyncio.run(check())
