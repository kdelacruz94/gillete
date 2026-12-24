"""The whole service and both mice through events in an order nobody thought of.

Presses, naps, replugs, suspends, screen locks, commands, edits and lost replies, picked by a seed. How they
interleave with the service is up to the clock, so a failure may need a few runs to come back. Whatever
happens, no key may stay down, no mouse in the service's mode, and nothing open.
"""

import asyncio
import json
import os
import random
import socket
import threading
import time
from types import SimpleNamespace
from typing import ClassVar

import pytest

from gillete import activity, device_session, hardware, mode_recovery, mode_watch, profile_polling, supervisor
from gillete.compile_onboard import CONTROL_IDS
from gillete.desktop_session import SeatChanged, SeatReady
from gillete.devices import Device
from gillete.driver_mode import UNFINISHED
from gillete.durable import journal_directory
from gillete.hid import TransportBusy
from gillete.macros import RecordingOutput
from gillete.model import Action, Layers, MODELS, Profile, Step
from gillete.profiles import ProfileStore, Rule, Window
from gillete.protocol import Command, DamagedReply, DeviceStatusError, DeviceUnavailable, ProtocolError
from gillete.reports import is_wake_report
from gillete.service import Daemon
from gillete.session_errors import held_buttons_error
from gillete.sleep_watcher import PrepareForSleepEvent, ReadyEvent
from fake_hardware import FakeHardwareIO
from service_helpers import compositor, dpi_raw, LINK_DOWN, LINK_UP, MOTION, PRESS, RELEASE, stages_raw, until

V2, V3 = MODELS
FAST = {supervisor: {'RETRY_BASE_SECONDS': .05, 'RETRY_MAX_SECONDS': .2, 'WAKE_RETRY_SECONDS': .01,
                     'WAKE_RETRY_MAX_SECONDS': .05, 'SUPERVISE_ACTIVE_SECONDS': .01},
        mode_watch: {'WAKE_PROBE_SECONDS': .01, 'WAKE_RETRY_SECONDS': .005, 'WAKE_RETRY_MAX_SECONDS': .02,
                     'WAKE_GRACE_SECONDS': .3, 'WAKE_RELEASE_SECONDS': .002, 'HELD_CHECK_SECONDS': .05},
        mode_recovery: {'BACKOFF_SECONDS': .05, 'MAX_BACKOFF_SECONDS': .1},
        profile_polling: {'STEP_UP_SECONDS': .01, 'STEP_DOWN_SECONDS': .03, 'MIN_WRITE_INTERVAL_SECONDS': .02}}
SIDE_KEYS = range(0x1E, 0x26)  # What Side 1 to Side 8 send in the service's mode.
EVENTS = {'press': 14, 'release': 14, 'motion': 8, 'fall_asleep': 3, 'wake_up': 5, 'unplug': 1, 'plug_in': 3,
          'lose_replies': 1, 'answer_well': 3, 'suspend': 1, 'resume': 2, 'lock': .5, 'unlock': 2, 'forget_shortcut': 1,
          'edit': 1.5, 'focus': 3, 'enable': 5, 'disable': 1.5, 'pin': 2, 'stop_actions': 2, 'change_settings': 3,
          'change_power': 2, 'change_extras': 1, 'change_polling': 2}


class SimulatedMouse(FakeHardwareIO):
    """Answers like a mouse that can sleep, be unplugged and lose replies, and sends what its buttons do."""

    def __init__(self, model, product, chance):
        super().__init__(product, serial=f'SN-{model}', mode=0)
        self.model, self.chance = model, chance
        self.awake = self.plugged = True
        self.losing = 0.0
        self.busy, self.opened = threading.Lock(), None
        self.held, self.nodes, self.watchers = set(), [], []
        self.state |= {(4, 0x85): dpi_raw(1600, 1600), (4, 0x86): stages_raw(2, [(800, 800), (1600, 1600)]), (0, 0xB9): b'\3',
                       (5, 0x80): b'\1', (5, 0x81): b'\1\1', (5, 0x84): b'\1', (0, 0x81): b'\1\1'}

    def device(self):
        nodes = [{'kind': 'hidraw', 'number': number, 'path': f'/dev/hidraw-{self.model}-{number}', 'readable': True, 'writable': True}
                 for number in ('00', '01', '02', '03')]
        nodes.append({'kind': 'input', 'number': '00', 'path': f'/dev/input-{self.model}', 'readable': True, 'writable': True})
        return Device(self.model, 'Simulated', '2.4 GHz', self.product, f'/usb/{self.model}', '', nodes)

    def reached(self):
        time.sleep(.0003)
        if not self.plugged:
            raise DeviceUnavailable('Unplugged')
        if not self.awake:
            raise DeviceStatusError(4)

    def lost(self, share=1.0):
        return self.chance.random() < self.losing * share

    def answer(self, command):
        wanted = command.category, command.operation
        if wanted == (0, 4):
            if self.lost(.5):
                raise DeviceUnavailable('Lost on the way')
            self.reached()
            self.mode = command.payload[0]
            if self.lost():
                raise DeviceUnavailable('The answer was lost')
            return command.payload
        self.reached()
        if self.lost():
            raise self.chance.choice([DeviceUnavailable('No answer'), DamagedReply('Damaged'), DeviceStatusError(1)])
        if wanted in ((4, 5), (4, 6), (0, 5)):
            self.state[wanted[0], wanted[1] | 0x80] = command.payload
            return command.payload
        if wanted == (2, 0x84):
            controls = sorted(set(CONTROL_IDS[self.model].values()))
            return bytes([len(controls), *controls])[:len(command.payload)].ljust(len(command.payload), b'\0')
        if wanted == (2, 0x8C):
            return command.payload[:2] + bytes.fromhex('000202001e000000')
        return super()._exchange(command)

    def open_inputs(self, inputs):
        self.refuse_held()
        writers = {}
        for number in ('00', '01', '02'):
            reader, writer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            reader.setblocking(False)
            writer.setblocking(False)
            inputs.fds[reader.detach()] = number
            writers[number] = writer
        self.close_nodes()
        self.nodes.append(writers)

    def refuse_held(self):
        if not self.plugged:
            raise DeviceUnavailable('Unplugged')
        if self.held:
            raise held_buttons_error({30})

    def close_nodes(self):
        for writers in self.nodes:
            for writer in writers.values():
                writer.close()
        self.nodes.clear()

    def send(self, number, report):
        if number == '02':
            self.held = {30} if any(report) else set()
        for writers in self.nodes:
            try:
                writers[number].send(report)
            except OSError:
                pass  # Nobody reads it any more.
        for watch, key in list(self.watchers):
            if key in watch.watches and is_wake_report(number, report, allow_release=watch.wake_on_release.get(key, False)):
                self.wake(watch, key)

    def wake(self, watch, key):
        if key in watch.watches:
            watch.seen.setdefault(key, watch.clock())
            watch.watches.pop(key)
            if watch.on_wake:
                watch.on_wake()


class Transport:
    """One opening of a simulated mouse. Two at once, or two exchanges at once, are the service's mistake."""

    def __init__(self, mouse):
        self.mouse, self.product = mouse, mouse.product

    def __enter__(self):
        if not self.mouse.plugged:
            raise DeviceUnavailable('Unplugged')
        if self.mouse.opened is not None:
            raise TransportBusy('Already open')
        self.mouse.opened = self
        return self

    def __exit__(self, *_error):
        if self.mouse.opened is self:
            self.mouse.opened = None

    def execute(self, command):
        if self.mouse.opened is not self:
            raise DeviceUnavailable('Unplugged since')
        assert self.mouse.busy.acquire(blocking=False), 'Two threads talk to one mouse'
        try:
            return self.mouse.answer(command)
        finally:
            self.mouse.busy.release()
    _exchange = execute

    def device_serial(self):
        self.execute(Command(0, 0x84, bytes(2)))
        return self.mouse.serial

    def require_normal_mode(self):
        if any(self.execute(Command(0, 0x84, bytes(2)))):
            raise ProtocolError('Not in its normal mode')

    def read_binding_record(self, bank, control, layer):
        return self.execute(Command(2, 0x8C, bytes((bank, control, layer)) + bytes(7)))


class Monitor:
    """What the login manager says, from a queue."""

    def __init__(self, first):
        self.queue, self.at_the_seat = asyncio.Queue(), True
        self.queue.put_nowait(first)

    async def events(self):
        while True:
            yield await self.queue.get()

    def delay_sleep(self):
        return os.open(os.devnull, os.O_RDONLY)

    async def active(self):
        return self.at_the_seat

    async def close(self):
        pass


class Output(RecordingOutput):
    made: ClassVar[list['Output']] = []

    def __init__(self, suffix, signature=None):
        super().__init__()
        self.closed, self.lost, self.keymap = False, False, SimpleNamespace(watch=self.watch)
        self.made.append(self)

    async def watch(self, _wake, _sleeping):
        await asyncio.Event().wait()

    async def prepare_keyboard(self):
        await asyncio.sleep(.001)

    async def restore_keyboard(self):
        pass

    def key(self, code, value):
        assert not self.closed, 'A key after the keyboard was closed'
        super().key(code, value)

    def down(self):
        last = {code: value for kind, code, value in self.events if kind == 'key'}
        return [code for code, value in last.items() if value]

    def close(self):
        self.closed = True


def profiles_with_every_kind(path):
    chord = (Step('down', 'KEY_LEFTSHIFT'), Step('wait', milliseconds=9), Step('down', 'KEY_B'), Step('wait', milliseconds=9),
             Step('up', 'KEY_B'), Step('up', 'KEY_LEFTSHIFT'))
    sides = [Action('keys', keys=('KEY_F23',)), Action('turbo', keys=('KEY_A',), playback='toggle', interval_ms=12, press_ms=5),
             Action('dpi', target='cycle_up'), Action('profile', target=':next'), Action('macro', steps=chord, playback='held'),
             Action('hypershift', playback='held'), Action('dpi', target='clutch', value=50), Action('profile', target=':automatic')]
    store = ProfileStore(path)
    config = store.read()
    for name in ('default', 'other'):
        config.profiles[name] = Profile(name, name.title(), Layers(normal={f'side_{n}': action for n, action in enumerate(sides, 1)}))
    config.rules = [Rule('other', app_class='game')]
    store.save(config, expected_revision=0)
    return store


class World:
    """The service with both mice, a desktop and a login manager, and what can happen to them."""

    def __init__(self, folder, monkeypatch, seed):
        self.chance = random.Random(seed)
        self.mice = {V2: SimulatedMouse(V2, 0xB4, self.chance), V3: SimulatedMouse(V3, 0xE8, self.chance)}
        self.store = profiles_with_every_kind(folder / 'profiles.json')
        self.daemon = daemon = Daemon(self.store)
        self.desktop = compositor(daemon, folder)
        self.sleep, self.seat = Monitor(ReadyEvent(':1.5')), Monitor(SeatReady())
        self.windows, self.commands, self.jobs = 0, [], []
        self.stand_in(monkeypatch)

    def stand_in(self, monkeypatch):
        products = {mouse.product: mouse for mouse in self.mice.values()}
        for module in (device_session, hardware):
            monkeypatch.setattr(module, 'transport', lambda device: Transport(products[device.product_id]))
        for module, times in FAST.items():
            for name, value in times.items():
                monkeypatch.setattr(module, name, value)
        monkeypatch.setattr(Output, 'made', [])
        monkeypatch.setattr(device_session, 'UInputOutput', Output)
        monkeypatch.setattr(supervisor, 'discover', lambda: [mouse.device() for mouse in self.mice.values() if mouse.plugged])

        def arm(watch, key, device, *, wake_on_release=False):
            watch.disarm(key)
            mouse = products[device.product_id]
            if mouse.plugged:
                watch.watches[key], watch.wake_on_release[key] = [], wake_on_release
                mouse.watchers.append((watch, key))
            return mouse.plugged
        monkeypatch.setattr(activity.ActivityWatch, 'arm', arm)
        create = self.daemon.create_session

        def create_session(model, device):
            session, mouse = create(model, device), self.mice[model]
            session.inputs.open = lambda: mouse.open_inputs(session.inputs)
            session.inputs.check_released, session.inputs.held_keys = mouse.refuse_held, lambda: set(mouse.held)
            return session
        monkeypatch.setattr(self.daemon.supervisor, 'create_session', create_session)
        monkeypatch.setattr(self.daemon.supervisor.hotplug, 'start', lambda: True)
        monkeypatch.setattr(self.daemon.notifier, '_enabled', lambda: False)
        monkeypatch.setattr(self.daemon.sleep, 'factory', lambda: self.sleep)
        monkeypatch.setattr(self.daemon.seat, 'factory', lambda: self.seat)

    async def start(self):
        daemon = self.daemon
        self.jobs = [asyncio.create_task(job) for job in (
            daemon.sleep.run(), daemon.seat.run(), daemon.config.watch(daemon.shutdown), daemon.supervisor.run(),
            daemon.emergency.watch(daemon.shutdown))]
        await self.look_at('terminal')
        await until(lambda: daemon.sleep.ready and daemon.seat.ready)

    # ---- what can happen -----------------------------------------------------------------------
    def happen(self):
        event, = self.chance.choices(list(EVENTS), list(EVENTS.values()))
        getattr(self, event)(self.mice[self.chance.choice(MODELS)])

    def press(self, mouse):
        if mouse.awake and mouse.plugged:
            mouse.send('02', bytes((0, 0, self.chance.choice(SIDE_KEYS))) + bytes(5))

    def release(self, mouse):
        if mouse.awake:
            mouse.send('02', RELEASE)

    def motion(self, mouse):
        if mouse.awake:
            mouse.send('00', MOTION)

    def fall_asleep(self, mouse):
        if mouse.awake:
            mouse.send('02', RELEASE)
            mouse.send('01', LINK_DOWN)
            mouse.awake = False
            if self.chance.random() < .7:
                mouse.mode = 0

    def wake_up(self, mouse):
        if not mouse.awake:
            mouse.awake = True
            if self.chance.random() < .8:
                mouse.send('01', LINK_UP)
            mouse.send('00', MOTION)

    def unplug(self, mouse):
        if mouse.plugged:
            mouse.plugged, mouse.opened, mouse.mode, mouse.held = False, None, 0, set()
            mouse.close_nodes()
            for watch, key in mouse.watchers:
                mouse.wake(watch, key)
            mouse.watchers.clear()
            self.daemon.supervisor.wake.set()

    def plug_in(self, mouse):
        if not mouse.plugged:
            mouse.plugged = mouse.awake = True
            self.daemon.supervisor.wake.set()

    def lose_replies(self, mouse):
        mouse.losing = .1

    def answer_well(self, mouse):
        mouse.losing = 0.0

    def announce_sleep(self, suspending):
        self.sleep.queue.put_nowait(PrepareForSleepEvent(
            ':1.5', '/org/freedesktop/login1', 'org.freedesktop.login1.Manager', 'PrepareForSleep', (suspending,)))

    def suspend(self, _mouse):
        self.announce_sleep(True)

    def resume(self, _mouse):
        self.announce_sleep(False)

    def lock(self, _mouse):
        self.seat.at_the_seat = False
        self.seat.queue.put_nowait(SeatChanged())

    def unlock(self, _mouse):
        self.seat.at_the_seat = True
        self.seat.queue.put_nowait(SeatChanged())

    def forget_shortcut(self, _mouse):
        self.desktop.bindings.clear()
        self.daemon.emergency.wake.set()

    def edit(self, _mouse):
        config = self.store.read()
        config.profiles['other'].name = f'Other {self.chance.randrange(99)}'
        try:
            self.store.save(config, expected_revision=config.revision, lock_timeout=.01)
        except (TimeoutError, ValueError):
            pass  # The service was saving a pin.

    async def look_at(self, program):
        self.windows += 1
        coordinator = self.daemon.coordinator
        await coordinator.focus_event(moved=True)
        await coordinator.focus_changed(Window(f'0x{self.windows}', program, 'Title'), revision=coordinator.focus_revision)

    def focus(self, _mouse):
        self.commands.append(asyncio.create_task(self.look_at(self.chance.choice(['game', 'terminal']))))

    def command(self, name, mouse=None, **data):
        async def ask():
            try:
                await self.daemon.command({'command': name, **({'model': mouse.model} if mouse else {}), **data})
            except (OSError, RuntimeError, ValueError):
                pass  # Refused, or the mouse went away.
        self.commands.append(asyncio.create_task(ask()))

    def enable(self, mouse):
        self.command('enable', mouse)

    def disable(self, mouse):
        self.command('disable', mouse)

    def pin(self, mouse):
        self.command('pin', mouse, profile=self.chance.choice(['default', 'other', 'automatic']))

    def stop_actions(self, _mouse):
        self.command('stop-actions')

    def change_settings(self, mouse):
        self.command('settings-apply', mouse, settings={'reviewed': {}, 'draft': {'dpi': [self.chance.choice([800, 1600])] * 2}})

    def change_power(self, mouse):
        self.command('power-apply', mouse, settings={'idle_sleep_seconds': self.chance.choice([60, 300]),
                                                     'polling': self.chance.choice([125, 1000])})

    def change_extras(self, mouse):
        self.command('extras-apply', mouse, settings={'smart_tracking': self.chance.random() < .5})

    def change_polling(self, mouse):
        self.command('polling-profile', mouse, settings={'profile': self.chance.choice(['default', 'other']),
                                                         'polling': self.chance.choice([None, 125, 1000])})

    # ---- how it ends ---------------------------------------------------------------------------
    async def calm_down(self):
        for mouse in self.mice.values():
            self.answer_well(mouse)
            self.plug_in(mouse)
            self.release(mouse)
            self.wake_up(mouse)
        self.resume(None)
        self.unlock(None)
        await asyncio.wait(self.commands, timeout=15)
        await self.look_at('terminal')
        await until(self.daemon.monitored)
        for mouse in self.mice.values():
            self.enable(mouse)

    async def works_again(self, mouse):
        """Whether the mouse gets a session in which Side 1 presses a key."""
        sessions = self.daemon.supervisor.sessions
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            self.motion(mouse)
            await asyncio.sleep(.01)
            if (session := sessions.get(mouse.model)) is not None and session.ready and mouse.mode == 3:
                before = len(session.output.events)
                mouse.send('02', PRESS)
                await asyncio.sleep(.01)
                mouse.send('02', RELEASE)
                await asyncio.sleep(.01)
                if len(session.output.events) > before:
                    return True
        return False

    async def stop(self):
        for mouse in self.mice.values():
            self.answer_well(mouse)
        reachable = [mouse for mouse in self.mice.values() if mouse.plugged and mouse.awake]
        self.daemon.shutdown.set()
        await asyncio.wait_for(self.daemon.tear_down(None, self.jobs), 30)
        for command in self.commands:
            command.cancel()
        await asyncio.gather(*self.commands, return_exceptions=True)
        await asyncio.sleep(.05)
        for mouse in self.mice.values():
            mouse.close_nodes()
        return reachable


@pytest.mark.parametrize('seed', range(3))
@pytest.mark.parametrize('ending', ['calms down', 'stops in the middle'])
def test_nothing_is_left_behind_whatever_happens_in_which_order(tmp_path, monkeypatch, seed, ending):
    async def day():
        world = World(tmp_path, monkeypatch, seed)
        await world.start()
        try:
            for mouse in world.mice.values():
                world.enable(mouse)
            for _ in range(200):
                world.happen()
                if world.chance.random() < .08:
                    world.chance.choice(world.commands[-4:]).cancel()  # The program that asked went away.
                await asyncio.sleep(world.chance.choice([0, 0, .001, .003, .01, .03]))
                assert not [job for job in world.jobs if job.done()], 'A part of the service ended'
            if ending == 'calms down':
                await world.calm_down()
                for mouse in world.mice.values():
                    assert await world.works_again(mouse), (mouse.model, world.daemon.supervisor.errors)
        finally:
            reachable = await world.stop()
        assert [task for task in asyncio.all_tasks() if task is not asyncio.current_task()] == []
        assert [output.down() for output in Output.made if output.down() or not output.closed] == []
        assert [mouse.model for mouse in world.mice.values() if mouse.opened] == []
        assert {mouse.model: mouse.mode for mouse in reachable} == {mouse.model: 0 for mouse in reachable}
        if len(reachable) == len(MODELS):
            leases = {path.name: json.loads(path.read_text())['status'] for path in journal_directory().glob('mode-*.json')}
            assert not [name for name, status in leases.items() if status in UNFINISHED]
            assert leases or ending != 'calms down'  # In the middle, every try may have been refused so far.
    asyncio.run(day())
