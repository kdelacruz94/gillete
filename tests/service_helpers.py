"""Stand-ins for the mice, the desktop and the service around them, for tests that run real sessions or a real service."""

import asyncio
import contextlib
import json
import signal
import socket
import struct
from types import SimpleNamespace
from typing import Any

from gillete.bindings import Location
from gillete.compile_onboard import CONTROL_IDS
from gillete.device_controls import Controls
from gillete.device_session import DeviceSession
import gillete.device_session as sessions
from gillete.devices import Device
from gillete.model import Action, Layers, MODEL_CONTROLS, MODELS, Profile
from gillete.mouse_snapshot import Snapshot
from gillete.profiles import ProfileStore
from gillete.protocol import DeviceStatusError, DeviceUnavailable
from gillete.service import Daemon
from gillete.settings import Stages
from gillete.stop_shortcut import StopShortcut
from narrowing import present
from session_helpers import FakeSession, idle_mouse

V2, V3 = MODELS


def shortcut_of(daemon) -> Any:
    """The service's stop shortcut, for a test to replace what it asks of the desktop."""
    return present(daemon.emergency.shortcut)


def quiet_service(store, monkeypatch):
    """A real Daemon with focus, suspend, seat and shortcut monitoring replaced
    and no mice discovered: it never reaches the compositor or a device."""
    daemon = Daemon(store)

    async def idle():
        await asyncio.Future()

    async def nothing():
        pass
    daemon.focus.run = daemon.sleep.run = daemon.seat.run = idle
    shortcut_of(daemon).install = shortcut_of(daemon).remove = nothing
    monkeypatch.setattr('gillete.supervisor.discover', list)
    return daemon


@contextlib.asynccontextmanager
async def serving(store, path, monkeypatch):
    """The quiet_service daemon serving its control socket at `path`."""
    daemon = quiet_service(store, monkeypatch)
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


def stored_actions(model):
    return {(control, shifted): Action('disabled')
            for control in MODEL_CONTROLS[model] for shifted in (False, True)}


def attached_session(daemon, model, tmp_path):
    """A real DeviceSession with an engine, as a running session has after preflight."""
    from gillete.engine import Engine
    from gillete.macros import KeyLedger, RecordingOutput
    device = Device(model, 'Test', '2.4 GHz', 0xB4 if model == MODELS[0] else 0xE8, '/test', 'test-' + model)
    session = DeviceSession(device, daemon.coordinator, tmp_path, daemon.config.pin)
    session.engine = Engine(model, daemon.coordinator.config.select(model, daemon.coordinator.window),
                            KeyLedger(RecordingOutput()), stored=stored_actions(model))
    daemon.supervisor.sessions[model] = session
    return session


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
    if isinstance(vars(daemon.emergency.shortcut).get('hyprctl'), Compositor):
        return daemon.emergency.shortcut.hyprctl
    daemon.emergency.shortcut.receipt = tmp_path / 'emergency.json'
    daemon.emergency.shortcut.hyprctl = Compositor(daemon.emergency.shortcut)
    return daemon.emergency.shortcut.hyprctl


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
        def __exit__(self, *_): self.closed = True
        def device_serial(self): return 'test'
        def execute(self, command): return self.mode
        def _exchange(self, command):
            if (command.category, command.operation) == (0, 0xB9): return b'\3'  # The 12-button side plate.
            self.mode = command.payload
            return None
    class Output(RecordingOutput):
        def __init__(self, suffix, signature=None):
            super().__init__()
            self.keymap = SimpleNamespace(watch=self.watch)
            self.lost = loop.create_future()  # Set an error here: Hyprland dropped the keymap.
        async def watch(self, _wake, _sleeping): await self.lost
        async def prepare_keyboard(self): pass
        async def restore_keyboard(self): pass
        def close(self): pass
    loop = asyncio.get_running_loop()
    reached = asyncio.Event()
    class Lease(ModeLease):
        def enter(self):
            loop.call_soon_threadsafe(reached.set)
            if gate is not None and not gate.wait(15):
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
        monkeypatch.setattr(session.inputs, 'open', lambda: session.inputs.fds.update({fd: '02'}))
        made.append((session, writer))
        return session, writer
    def factory(_device, _coordinator, _state, _pin, **kwargs):
        return make(**kwargs)[0]
    return SimpleNamespace(device=device, Output=Output, reached=reached, make=make, factory=factory, made=made)


def running_session(monkeypatch, daemon, tmp_path, model=MODELS[0], *, gate=None):
    """A real DeviceSession with faked hardware (see fake_mouse), already running."""
    mouse = fake_mouse(monkeypatch, daemon, tmp_path, model, gate=gate)
    session, writer = mouse.make()
    daemon.supervisor.sessions[model] = session
    daemon.supervisor.tasks[model] = asyncio.create_task(session.run())
    return session, writer, mouse.reached


async def until_ready(daemon, session, model=MODELS[0]):
    async with asyncio.timeout(15):
        while not session.ready:
            assert not daemon.supervisor.tasks[model].done(), session.error
            await asyncio.sleep(.001)


def keys_store(tmp_path):
    """side_1 holds F23 while pressed: held output a fence must release."""
    store = ProfileStore(tmp_path / 'profiles.json')
    config = store.read()
    config.profiles['default'] = Profile('default', 'Default', Layers(normal={
        'side_1': Action('keys', keys=('KEY_F23',))}))
    store.save(config, expected_revision=0)
    return store


PRESS, RELEASE = b'\0\0\x1e' + bytes(5), bytes(8)  # side_1 on the keyboard interface


def keys(session):
    return [value for kind, _, value in session.output.events if kind == 'key']


async def until(condition, timeout=15):
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(.001)


MOTION = struct.pack('<BBbbhh', 0, 0, 0, 0, 5, 0)
DRIVER, NORMAL = b'\3\0', b'\0\0'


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


def two_inputs(monkeypatch, session):
    """Pointer and keyboard interfaces as datagram sockets standing in for hidraw."""
    writers = {}

    def open_inputs():
        for number in ('00', '02'):
            reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
            reader.setblocking(False)
            session.inputs.fds[reader.detach()] = number
            writers[number] = writer
    monkeypatch.setattr(session.inputs, 'open', open_inputs)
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


async def finish(daemon, session, writers):
    for writer in writers.values():
        writer.close()
    session.stop_requested.set()
    await asyncio.gather(daemon.supervisor.tasks[V2], return_exceptions=True)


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
        serial='test', bank=1, active=1, assigned=(1,), metadata={}, unread=''))
    return session, full


async def tick(daemon):
    await daemon.supervisor.step()
    await asyncio.sleep(0)
    await daemon.supervisor.step()


class LiveSession(FakeSession):
    def __init__(self, mouse, tmp_path):
        super().__init__(idle_mouse(V2 if mouse.product == 0xB4 else MODELS[1]), ready=True)
        self.controls = controls(mouse, tmp_path)

    async def read_settings(self):
        return self.controls.read_settings()

    async def apply_settings(self, reviewed, draft):
        return self.controls.apply_settings(reviewed, draft)


LINK_DOWN = bytes.fromhex('05090201000000000000000000000000')
LINK_UP = bytes.fromhex('05090301000000000000000000000000')


def three_inputs(monkeypatch, session):
    """Pointer, notification/vendor and side-key interfaces as datagram sockets."""
    writers = {}

    def open_inputs():
        for number in ('00', '01', '02'):
            reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
            reader.setblocking(False)
            session.inputs.fds[reader.detach()] = number
            writers[number] = writer

    monkeypatch.setattr(session.inputs, 'open', open_inputs)
    return writers


async def started_three(monkeypatch, daemon, tmp_path, *, model=V3, product=0xE8, profile=None):
    mouse = fake_mouse(monkeypatch, daemon, tmp_path, model=model)
    mouse.device.product_id = product
    if profile is not None:
        daemon.coordinator.config.profiles['default'] = profile
    session, unused = mouse.make()
    unused.close()
    writers = three_inputs(monkeypatch, session)
    daemon.supervisor.sessions[model] = session
    daemon.supervisor.tasks[model] = asyncio.create_task(session.run())
    await until_ready(daemon, session, model)
    session.io.product = product
    return session, writers, mouse


def sleepy(session, *, serial='test', slots=b'\1\1'):
    """Give the fake transport a real mode and slot table, and record every write."""
    io, original = session.io, session.io.execute
    io.writes, io.lose_reply, io.serial, io.plate = [], False, serial, b'\0'

    def execute(command):
        return {(0, 0x84): lambda: io.mode, (5, 0x80): lambda: slots[1:2], (5, 0x81): lambda: slots,
                (5, 0x84): lambda: slots[1:2]}.get((command.category, command.operation),
                                                  lambda: original(command))()

    def exchange(command):
        if (command.category, command.operation) == (0, 0xB9):
            return io.plate
        io.writes.append((command.category, command.operation, command.payload))
        io.mode = command.payload
        if io.lose_reply:
            io.lose_reply = False
            raise DeviceUnavailable('No matching completed reply; request was not resent')
        return None
    io.execute, io._exchange, io.device_serial = execute, exchange, lambda: io.serial
    return io


class Awake:
    """One session per test, put to sleep and woken in normal mode."""
    def __init__(self, monkeypatch, tmp_path, model=V2, product=0xB4):
        self.args = monkeypatch, tmp_path, model, product

    async def __aenter__(self):
        monkeypatch, tmp_path, model, product = self.args
        self.daemon = Daemon(keys_store(tmp_path))
        self.daemon.coordinator.available = True
        self.session, self.writers, _ = await started_three(
            monkeypatch, self.daemon, tmp_path, model=model, product=product)
        self.task = self.daemon.supervisor.tasks[model]
        self.io = sleepy(self.session)
        # started_three switches the product after the start; the journal is this mouse's.
        self.session.lease.document['product'] = product
        return self

    async def __aexit__(self, *_):
        for writer in self.writers.values():
            writer.close()
        self.session.stop_requested.set()
        await asyncio.gather(self.task, return_exceptions=True)

    async def sleep(self):
        self.writers['01'].send(LINK_DOWN)
        await until(lambda: self.session.sleeping)
        self.io.mode = NORMAL

    async def tap(self):
        """Press and release side 1; return the key events that came out."""
        before = len(keys(self.session))
        self.writers['02'].send(PRESS)
        await asyncio.sleep(.02)
        self.writers['02'].send(RELEASE)
        await asyncio.sleep(.02)
        return keys(self.session)[before:]

    @property
    def journal(self):
        return json.loads(self.session.lease.path.read_text())


def chords(desktop):
    return sorted((binding['key'], binding['modmask']) for binding in desktop.bindings)


def bound(shortcut):
    """The configured chord and every modifier superset Gillete binds for it."""
    return sorted((chord.key, chord.mask) for chord in (shortcut.shortcut, *shortcut.shortcut.variants))


class Desktop:
    """Inert bind registry at the compositor IPC boundary, not a desktop."""
    def __init__(self, shortcut, *, backend='lua'):
        self.shortcut, self.backend = shortcut, backend
        self.bindings, self.calls = [], []
        self.refuse_unbind = False

    async def __call__(self, *args):
        self.calls.append(args)
        if args == ('-j', 'binds'):
            return json.dumps(self.bindings)
        if args[0] == 'eval' and self.backend == 'legacy':
            return 'unknown request'
        if (args[0] == 'eval' and args[1].startswith('hl.bind(')
                or args[:2] == ('keyword', 'bind')):
            if self.backend == 'lua':
                chord = StopShortcut.parse(json.JSONDecoder().raw_decode(args[1], len('hl.bind('))[0])
                assert args[1].startswith('hl.bind(' + json.dumps(chord.lua) + ', ')
            else:
                mods, key, rest = args[2].split(', ', 2)
                chord = StopShortcut.parse('+'.join((*mods.split(), key)))
                assert rest == 'exec, ' + self.shortcut.command
            # Only the configured chord and its modifier supersets are ever bound.
            assert chord == self.shortcut.shortcut or chord in self.shortcut.shortcut.variants
            self.bindings.append({'key': chord.key, 'keycode': 0, 'modmask': chord.mask,
                'dispatcher': 'HL.Dispatcher(exec_cmd)' if self.backend == 'lua' else 'exec',
                'arg': '100' if self.backend == 'lua' else self.shortcut.command,
                'description': self.shortcut.description, 'submap': ''})
        elif args[0] == 'eval' and args[1].startswith('hl.unbind('):
            chord = args[1][len('hl.unbind('):-1]
            decoded = json.loads(chord)
            if not self.refuse_unbind:
                self.bindings[:] = [binding for binding in self.bindings
                    if StopShortcut.parse(decoded).matches(binding) is False]
        elif args[:2] == ('keyword', 'unbind'):
            mods, key = args[2].split(', ')
            chord = StopShortcut.parse('+'.join((*mods.split(), key)))
            if not self.refuse_unbind:
                self.bindings[:] = [b for b in self.bindings if not chord.matches(b)]
        else:
            raise AssertionError(args)
        return 'ok'
