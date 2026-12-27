"""Wherever a recovery path is cut off, what comes next can finish it.

The other tests cut a path off at the places someone thought of. These go through all of them: every command
to the mouse and every file put in place is a step, and at each one the program can be killed, a reply lost,
the mouse gone or the disk full. A step that is added later is covered without a new test.

Each property has its controls: the same check, on code with one of its rules broken, has to fail. A check
that looks at nothing would pass there, too.
"""

import asyncio
from copy import deepcopy
import errno
import itertools
import json
import os
import random
from types import SimpleNamespace

import pytest

from gillete import config_publisher, driver_mode, durable, journaled_write, journals, onboard, recovery
from gillete.bindings import Location
from gillete.device_controls import ButtonSetting
from gillete.devices import Device
from gillete.driver_mode import ModeLease, recover_leases, UNFINISHED
from gillete.focus import ProfileCoordinator
from gillete.hardware_extras import ExtrasDraft, ExtrasTransaction, decode_wheel_button_modes
from gillete.journals import new_journal, scan_interrupted
from gillete.model import Action, Layers, MODELS, Profile
from gillete.onboard import Programmer
from gillete.power_controls import PowerDraft, PowerTransaction
from gillete.profiles import Configuration, prepare, ProfileStore, Rule, Window
from gillete.protocol import DeviceUnavailable, ProtocolError
from gillete.service import Daemon
from gillete.settings import decode_dpi, plan, SettingsDraft, SettingsTransaction, Stages
from fake_hardware import FakeHardwareIO
from service_helpers import attached_session, dpi_raw, stages_raw


V2, V3 = MODELS
TROUBLES = ('killed', 'reply lost', 'mouse gone', 'disk full')


class Killed(BaseException):
    """The program ended here. What it still tries on the way out reaches neither the mouse nor the disk."""


class Cut:
    """What goes wrong at step number `at`. Only a lost reply is over after that step."""

    def __init__(self, trouble='', at=0):
        self.trouble, self.at, self.steps = trouble, at, 0

    def step(self):
        self.steps += 1
        if self.trouble == 'killed' and self.steps >= self.at:
            raise Killed

    def command(self, send):
        self.step()
        if self.trouble == 'mouse gone' and self.steps >= self.at:
            raise DeviceUnavailable('No answer')
        reply = send()
        if self.trouble == 'reply lost' and self.steps == self.at:
            raise DeviceUnavailable('The reply was lost')
        return reply

    def file(self, write):
        self.step()
        if self.trouble == 'disk full' and self.steps >= self.at:
            raise OSError(errno.ENOSPC, 'No space left on device')
        write()


class Scene:
    """The cut that both the mouse and the disk go by."""

    def __init__(self, monkeypatch):
        self.cut, self.mouse = Cut(), None
        replace = os.replace  # The last step of durable.write_atomic, which writes every file.
        monkeypatch.setattr(os, 'replace', lambda written, path: self.cut.file(lambda: replace(written, path)))
        # Flushing guards against a power failure, which is not played here, and takes most of the time.
        monkeypatch.setattr(os, 'fsync', lambda _descriptor: None)

    def attempt(self, cut, work, *args):
        """Whether the work ended well. Afterwards everything answers again."""
        self.cut = cut
        try:
            work(*args)
            return True
        except (Killed, OSError, ProtocolError):
            return False
        finally:
            self.cut = Cut()
            if self.mouse is not None:
                self.mouse.wheel_in_between = False  # That is over long before anyone comes back to the mouse.


@pytest.fixture
def scene(monkeypatch):
    return Scene(monkeypatch)


# ---- a change of the mouse that is interrupted ---------------------------------------------------------------

STAGES, DPI, POLLING = (4, 0x86), (4, 0x85), (0, 0x85)
SLEEP, LOW_POWER, WHEEL = (7, 0x83), (7, 0x81), (2, 0xB0)
MODES, TRACKING, LIFT, STEPS = (0x15, 0x8B), (0x0B, 0x83), (0x0B, 0x8B), (0x0B, 0x85)
BUTTONS = (0x40, 0x41, 0x42)


class Registers(FakeHardwareIO):
    """A V3 whose every command is a step."""

    def __init__(self, scene):
        super().__init__(0xE8, mode=0)
        self.scene, scene.mouse = scene, self
        self.state |= {(5, 0x84): b'\1', (2, 0x84): bytes((len(BUTTONS), *BUTTONS)),
                       **{(button, layer): bytes((2, 2, 0, button, layer, 0, 0)) for button in BUTTONS for layer in (0, 1)},
                       **{(button, 'flag'): b'\0' for button in BUTTONS}}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def device_serial(self):
        return self.scene.cut.command(lambda: self.serial)

    def require_normal_mode(self):
        assert self.mode == 0

    def execute(self, command):
        return self.scene.cut.command(lambda: self.answer(command))

    _exchange = execute

    def answer(self, command):
        pair = command.category, command.operation
        if pair not in ((4, 5), (4, 6), (0, 5)):
            return super()._exchange(command)
        self.state[pair[0], pair[1] | 0x80] = command.payload
        if pair == (4, 6):  # The table brings the DPI of its active stage with it.
            table = Stages.decode(command.payload, self.product)
            self.state[DPI] = dpi_raw(*table.values[table.active - 1])
        return command.payload

    def read_binding_record(self, bank, button, layer):
        return self.scene.cut.command(lambda: bytes((bank, button)) + self.state[button, 'flag'] + self.state[button, layer])

    def read_binding(self, bank, button, layer):
        return self.read_binding_record(bank, button, layer)[3:]

    def write_binding(self, _bank, button, layer, function):
        self.scene.cut.command(lambda: self.state.update({(button, layer): function, (button, 'flag'): bytes((layer,))}))


def key_function(chance, page):
    return bytes((2, 2, page, chance.randrange(4, 100), 0, 0, 0))


class Family:
    """A kind of change: `change` makes it, `choose` is what the user sets before the restore, and so keeps."""

    product = 0xE8

    def relevant(self, state):
        return state


class Power(Family):
    """Two registers that have nothing to do with each other."""

    def __init__(self, mouse, chance):
        mouse.state |= {SLEEP: chance.randrange(60, 300).to_bytes(2, 'big'), LOW_POWER: bytes((chance.randrange(20, 60),))}
        self.draft = PowerDraft(idle_sleep_seconds=chance.randrange(300, 600), low_power_percent=chance.randrange(30, 60))

    def change(self, mouse, path):
        PowerTransaction(mouse, path, mouse.serial).apply(self.draft)

    def choose(self, mouse, chance):
        mouse.state[SLEEP] = chance.randrange(600, 900).to_bytes(2, 'big')
        return [SLEEP]


class Sensitivity(Family):
    """The stage table and the current DPI, of which each write changes the other's meaning."""

    def __init__(self, mouse, chance):
        self.active = chance.randrange(1, 4)
        mouse.state |= {STAGES: stages_raw(self.active, self.table(chance, 1000)), DPI: self.dpi(chance, 2000), POLLING: b'\1'}
        self.draft = SettingsDraft(dpi=(chance.randrange(3000, 4000),) * 2, stages=self.table(chance, 4000),
                                   active=chance.randrange(1, 4), polling=chance.choice([None, 125, 500]))

    @staticmethod
    def table(chance, start):
        return tuple((value, value) for value in chance.sample(range(start, start + 1000), 3))

    @staticmethod
    def dpi(chance, start):
        return dpi_raw(*[chance.randrange(start, start + 1000)] * 2)

    def change(self, mouse, path):
        read = SimpleNamespace(product=mouse.product, settings={
            name: mouse.state[register].hex() for name, register in (('stages', STAGES), ('dpi', DPI), ('polling', POLLING))})
        SettingsTransaction(mouse, path, mouse.serial, 1).apply(plan(read, self.draft))

    def choose(self, mouse, chance):
        if chance.random() < .5:
            mouse.state[DPI] = self.dpi(chance, 5000)
            return [DPI]
        table = self.table(chance, 6000)
        if chance.random() < .5:  # Other stages around the DPI that is in use now, which stays with them.
            table = (decode_dpi(mouse.state[DPI], mouse.product), *table[1:])
        mouse.state |= {STAGES: stages_raw(1, table), DPI: dpi_raw(*table[0])}
        return [STAGES, DPI]


class Wheel(Family):
    """What a press of a button changes."""

    def __init__(self, mouse, chance):
        self.before, self.after, self.other = chance.sample([b'\1\0', b'\1\1', b'\1\2'], 3)
        mouse.state[WHEEL] = self.before

    def change(self, mouse, path):
        setting = ButtonSetting(mouse, path, mouse.serial, 'wheel_mode')
        with setting.operation():
            setting.commit({'wheel_mode': self.before}, {'wheel_mode': self.after})

    def choose(self, mouse, _chance):
        mouse.state[WHEEL] = self.other
        return [WHEEL]


class WheelButton(Family):
    """Which wheel modes are in use, and the one that is chosen. The mouse leaves one that is not in use."""

    def __init__(self, mouse, chance):
        before, after, self.other = chance.sample(range(1, 8), 3)
        mouse.state |= {MODES: bytes((1, before)), WHEEL: self.one_of(before, chance)}
        modes = decode_wheel_button_modes(bytes((1, after)))
        self.draft = ExtrasDraft(wheel_button_modes=modes, wheel_mode=chance.choice([None, chance.choice(modes.split(','))]))

    @staticmethod
    def one_of(modes, chance):
        return bytes((1, chance.choice([mode for mode in range(3) if modes >> mode & 1])))

    def change(self, mouse, path):
        ExtrasTransaction(mouse, path, mouse.serial).apply(self.draft)

    def choose(self, mouse, chance):
        mouse.state |= {MODES: bytes((1, self.other)), WHEEL: self.one_of(self.other, chance)}
        return [MODES, WHEEL]


class Sensor(Family):
    """Smart Tracking and the lift-off distance. Turning the one off sets the other to high."""

    SINGLE = {'low': b'\0\4\1\0', 'medium': b'\0\4\1\1', 'high': b'\0\4\1\2'}

    def __init__(self, mouse, chance):
        tracking, separate = chance.random() < .5, chance.random() < .5
        self.before = {TRACKING: bytes((0, 4, tracking)), LIFT: chance.choice(list(self.SINGLE.values()))}
        if tracking and separate:
            self.before |= {LIFT: b'\0\4\4\0', STEPS: b'\0\4\1' + bytes((chance.randrange(10, 20), chance.randrange(9))) + bytes(5)}
        mouse.state |= self.before
        others = [name for name, raw in self.SINGLE.items() if raw != mouse.state[LIFT]]
        if tracking:
            self.draft = ExtrasDraft(smart_tracking=False, lift_off_distance=chance.choice(others) if separate else None)
        else:
            self.draft = ExtrasDraft(smart_tracking=True, lift_off_steps=22 if separate else None)
        self.picks_separate = chance.random() < .3

    def change(self, mouse, path):
        ExtrasTransaction(mouse, path, mouse.serial).apply(self.draft)

    def choose(self, mouse, chance):
        if self.picks_separate:
            mouse.state |= {TRACKING: b'\0\4\1', LIFT: b'\0\4\4\0', STEPS: b'\0\4\1' + bytes((chance.randrange(22, 26), 10)) + bytes(5)}
            return [TRACKING, LIFT, STEPS]
        # Neither what the change found or left there, nor high, which the mouse goes to by itself.
        mouse.state[LIFT] = bytes((0, 4, 1, chance.randrange(3, 9)))
        return [LIFT]

    def relevant(self, state):
        """The steps say nothing while one distance is used, and cannot be set then."""
        return {register: raw for register, raw in state.items() if register != STEPS or state[LIFT][2] == 4}


class SensorV2(Sensor):
    """The same on a V2. Only its switch turns Smart Tracking off again, so whether that is on says nothing."""

    product = 0xB4

    def __init__(self, mouse, chance):
        super().__init__(mouse, chance)
        lifts = [name for name, raw in self.SINGLE.items() if raw != mouse.state[LIFT]]
        self.draft = (ExtrasDraft(lift_off_steps=22) if chance.random() < .5 else
                      ExtrasDraft(lift_off_distance=chance.choice([*lifts, 'asymmetric_1_3'])))

    def relevant(self, state):
        return {register: raw for register, raw in super().relevant(state).items() if register != TRACKING}


class Assignments(Family):
    """A profile saved on the mouse. Writing one layer of a button changes what the mouse says about both."""

    def __init__(self, mouse, chance):
        for button in BUTTONS:
            mouse.state |= {(button, layer): key_function(chance, 0) for layer in (0, 1)}
            mouse.state[button, 'flag'] = chance.choice([b'\0', b'\1'])
        places = [Location(1, button, layer) for button in BUTTONS for layer in (0, 1)]
        self.profile = {where: key_function(chance, 1) for where in chance.sample(places, chance.randrange(1, 5))}

    def change(self, mouse, path):
        Programmer(mouse, path, mouse.serial, set(BUTTONS)).apply(self.profile)

    def choose(self, mouse, chance):
        button = chance.choice([where.control for where in self.profile])
        mouse.state |= {(button, 0): key_function(chance, 2), (button, 'flag'): b'\0'}
        return [(button, 0), (button, 1), (button, 'flag')]


FAMILIES = [Power, Sensitivity, Wheel, WheelButton, Sensor, SensorV2, Assignments]


def interrupt(scene, monkeypatch, folder, family, trouble, at, seed):
    """One change with one trouble, then restores until nothing is listed. Returns whether the trouble came at all."""
    chance = random.Random(f'{family.__name__} {seed}')
    mouse = Registers(scene)
    mouse.product = family.product
    monkeypatch.setattr(recovery.hardware, 'transport', lambda _device: mouse)
    path, case = folder / 'change.json', f'{family.__name__}: {trouble} at step {at}, seed {seed}'
    work = family(mouse, chance)
    original = dict(mouse.state)
    cut = Cut(trouble, at)
    done = scene.attempt(cut, work.change, mouse, path)
    changed = work.relevant(mouse.state) != work.relevant(original)
    listed = scan_interrupted(folder)
    assert done or listed or not changed, f'{case}: the mouse is changed, and nothing says so'
    assert not (done and listed), f'{case}: a finished change is listed as interrupted'
    assert changed or not done, f'{case}: nothing was changed'

    expected = dict(original)
    if listed:
        device = Device(V3, 'Test', '2.4 GHz', mouse.product, '/test', 'test')
        if chance.random() < .5:
            expected |= {register: mouse.state[register] for register in work.choose(mouse, chance)}
        for _ in range(chance.randrange(4)):  # Restoring is interrupted as well.
            if scan_interrupted(folder):
                scene.attempt(Cut(chance.choice(TROUBLES), chance.randrange(1, 20)), recovery.restore, device, path)
            if scan_interrupted(folder) and chance.random() < .2:  # And the user sets something once more.
                expected |= {register: mouse.state[register] for register in work.choose(mouse, chance)}
        if scan_interrupted(folder):
            recovery.restore(device, path)
        assert not scan_interrupted(folder), f'{case}: a restore that ended well is still listed'
        assert work.relevant(mouse.state) == work.relevant(expected), f'{case}: not what the mouse had before'
    path.unlink(missing_ok=True)
    return cut.steps >= at


def interrupt_everywhere(scene, monkeypatch, folder, family, seeds):
    for seed, trouble in itertools.product(seeds, TROUBLES):
        at = 1
        while interrupt(scene, monkeypatch, folder, family, trouble, at, seed):
            at += 1
        assert at > 5, 'The change has hardly a step'


@pytest.mark.parametrize('family', FAMILIES)
def test_a_change_cut_off_anywhere_can_be_undone(scene, monkeypatch, tmp_path, family):
    interrupt_everywhere(scene, monkeypatch, tmp_path, family, range(12))


RECEIVERS = [(V2, 0xB4), (V3, 0xE8)]


@pytest.fixture(params=RECEIVERS, ids=['V2', 'V3'])
def sensitivity(scene, monkeypatch, tmp_path, request):
    """A change from 800 to 1800 DPI that was cut off, after which the user picked 2400."""
    model, product = request.param
    mouse = Registers(scene)
    mouse.product = product
    monkeypatch.setattr(recovery.hardware, 'transport', lambda _device: mouse)
    path, device = tmp_path / 'change.json', Device(model, 'Test', '2.4 GHz', product, '/test', 'test')

    def cut_off(dpi=800, polling=None):
        path.unlink(missing_ok=True)
        table = ((400, 400), (800, 800), (1800, 1800))
        mouse.state |= {STAGES: stages_raw(2, table), DPI: dpi_raw(dpi, dpi), POLLING: b'\1'}
        work = Sensitivity(SimpleNamespace(state={}), random.Random(0))
        work.draft = SettingsDraft(dpi=(1800, 1800), active=3, polling=polling)
        original, change = dict(mouse.state), Cut('killed', 9)
        assert not scene.attempt(change, work.change, mouse, path)
        assert mouse.state[STAGES] == stages_raw(3, table) and scan_interrupted(tmp_path)
        mouse.state[DPI] = dpi_raw(2400, 2400)
        return original

    def attempt(cut):
        return scene.attempt(cut, recovery.restore, device, path)

    def restore_cut_off_between_the_writes(**settings):
        """The original table is back and brought its 800 DPI, and the 2400 are only in the journal."""
        for at in itertools.count(1):
            original = cut_off(**settings)
            assert not attempt(Cut('killed', at))
            if mouse.state[STAGES] == original[STAGES]:
                break
        assert mouse.state[DPI] == dpi_raw(800, 800)
        assert json.loads(path.read_text())['kept'] == {'dpi': dpi_raw(2400, 2400).hex()}
        return original
    return SimpleNamespace(mouse=mouse, path=path, cut_off=cut_off, restore=lambda: recovery.restore(device, path),
                           attempt=attempt, restore_cut_off_between_the_writes=restore_cut_off_between_the_writes)


@pytest.mark.parametrize('trouble', TROUBLES)
def test_a_dpi_picked_after_the_change_survives_a_restore_that_is_cut_off(sensitivity, trouble):
    between_the_writes = 0
    for at in itertools.count(1):
        original = sensitivity.cut_off()
        cut = Cut(trouble, at)
        if sensitivity.attempt(cut) and cut.steps < at:
            break
        between_the_writes += sensitivity.mouse.state == original  # The table is back, and brought its 800 DPI.
        result = sensitivity.restore() if scan_interrupted(sensitivity.path.parent) else json.loads(sensitivity.path.read_text())
        assert (result['status'], result['changed_since']) == ('restored-readback-verified', ['dpi']), at
        assert sensitivity.mouse.state == original | {DPI: dpi_raw(2400, 2400)}, at
        sensitivity.restore()  # Chosen once more, it is an undo of everything.
        assert sensitivity.mouse.state == original, at
    assert between_the_writes or trouble == 'disk full'


def test_the_last_pick_counts_when_there_were_two(sensitivity):
    for at in itertools.count(1):
        original = sensitivity.cut_off()
        assert not sensitivity.attempt(Cut('killed', at))
        if 'kept' in (journal := json.loads(sensitivity.path.read_text())):
            break
    assert journal['kept'] == {'dpi': dpi_raw(2400, 2400).hex()} and sensitivity.mouse.state[STAGES] != original[STAGES]
    sensitivity.mouse.state[DPI] = dpi_raw(1800, 1800)  # What the change had set, so not a pick to keep.
    assert sensitivity.restore()['changed_since'] == [] and sensitivity.mouse.state == original


@pytest.mark.parametrize('trouble', TROUBLES)
def test_the_dpi_of_a_table_that_the_user_gave_up_again_does_not_come_back(sensitivity, trouble):
    kept_the_table = 0
    for at in itertools.count(1):
        original = sensitivity.cut_off(polling=125)
        sensitivity.mouse.state |= {STAGES: stages_raw(1, ((5000, 5000), (6000, 6000))), DPI: dpi_raw(5000, 5000)}
        cut = Cut(trouble, at)
        if sensitivity.attempt(cut) and cut.steps < at:
            break
        kept_the_table += json.loads(sensitivity.path.read_text()).get('kept', {}).keys() == {'stages', 'dpi'}
        sensitivity.mouse.state |= {STAGES: original[STAGES], DPI: original[DPI]}  # By hand, before the next restore.
        if scan_interrupted(sensitivity.path.parent):
            assert sensitivity.restore()['changed_since'] == [], at
        assert sensitivity.mouse.state == original, at
    assert kept_the_table


def test_a_pick_other_than_the_dpi_of_the_active_stage_is_never_replaced(sensitivity):
    original = sensitivity.restore_cut_off_between_the_writes(dpi=900)  # Set next to the active stage of 800.
    sensitivity.mouse.state[DPI] = dpi_raw(900, 900)  # The table does not bring this one, so it was picked.
    assert sensitivity.restore()['changed_since'] == [] and sensitivity.mouse.state == original


@pytest.mark.parametrize('kept', [dpi_raw(50, 50), dpi_raw(60000, 60000), b'\1\3'])
def test_a_kept_dpi_that_no_mouse_has_is_never_written(sensitivity, kept):
    sensitivity.restore_cut_off_between_the_writes()
    sensitivity.path.write_text(json.dumps(json.loads(sensitivity.path.read_text()) | {'kept': {'dpi': kept.hex()}}))
    before, journal = dict(sensitivity.mouse.state), sensitivity.path.read_text()
    with pytest.raises(ProtocolError, match='DPI'):
        sensitivity.restore()
    assert sensitivity.mouse.state == before and sensitivity.path.read_text() == journal


def test_a_value_set_back_after_a_restore_was_cut_off_does_not_block_the_next_one(scene, monkeypatch, tmp_path):
    mouse, path = Registers(scene), tmp_path / 'change.json'
    work, original = Power(mouse, random.Random(0)), dict(mouse.state)
    assert not scene.attempt(Cut('killed', 8), work.change, mouse, path)
    assert mouse.state != original
    transaction = PowerTransaction(mouse, path, mouse.serial)
    mouse.state[SLEEP] = (700).to_bytes(2, 'big')
    assert not scene.attempt(Cut('killed', 6), lambda: transaction.restore(json.loads(path.read_text())))
    assert 'idle_sleep_seconds' in json.loads(path.read_text())['kept']
    mouse.state[SLEEP] = original[SLEEP]
    assert transaction.restore(json.loads(path.read_text()))['status'] == 'restored-readback-verified'
    assert mouse.state == original


@pytest.mark.parametrize('kept', [None, {'dpi': 'zz'}, {'dpi': 5}, []])
def test_a_journal_of_an_older_release_is_restored_and_a_damaged_one_refused(sensitivity, kept):
    original = sensitivity.cut_off()
    document = json.loads(sensitivity.path.read_text())
    assert 'kept' not in document  # As older releases leave it. Only a restore adds it.
    if kept is None:
        assert sensitivity.restore()['changed_since'] == ['dpi']
        assert sensitivity.mouse.state == original | {DPI: dpi_raw(2400, 2400)}
    else:
        sensitivity.path.write_text(json.dumps(document | {'kept': kept}))
        before = dict(sensitivity.mouse.state)
        with pytest.raises(ProtocolError, match='Malformed settings recovery values'):
            sensitivity.restore()
        assert sensitivity.mouse.state == before


def rewriting(monkeypatch, change):
    """What is written to a journal goes through `change` first; None leaves the file alone."""
    write = durable.write_atomic

    def write_atomic(path, data):
        data = change(path, data)
        if data is not None:
            write(path, data)
    monkeypatch.setattr(durable, 'write_atomic', write_atomic)


def journal_after_the_first_write(monkeypatch):
    rewriting(monkeypatch, lambda path, data: data if path.exists() or b'"prepared"' not in data else None)


def restored_before_it_is(monkeypatch):
    rewriting(monkeypatch, lambda _path, data: data.replace(b'restore-required', b'restored-readback-verified'))


def prepared_is_not_listed(monkeypatch):
    monkeypatch.setattr(journals, 'INTERRUPTED', journals.INTERRUPTED - {'prepared'})


def restore_takes_everything_back(monkeypatch):
    for module in (journaled_write, onboard):
        monkeypatch.setattr(module, 'INTERRUPTED', frozenset())


@pytest.mark.parametrize('family', FAMILIES)
@pytest.mark.parametrize('broken, complaint', [
    (journal_after_the_first_write, 'nothing says so'), (prepared_is_not_listed, 'nothing says so'),
    (restored_before_it_is, 'nothing says so|not what the mouse had before'),
    (restore_takes_everything_back, 'not what the mouse had before')])
def test_control_a_broken_rule_of_the_journal_is_noticed(scene, monkeypatch, tmp_path, family, broken, complaint):
    broken(monkeypatch)
    with pytest.raises(AssertionError, match=complaint):
        interrupt_everywhere(scene, monkeypatch, tmp_path, family, range(12))


# ---- a mouse that comes back ---------------------------------------------------------------------------------

class Receiver:
    """Two mice of one model that take turns at a receiver. Each keeps its own input mode while it is away."""
    product = 0xB4

    def __init__(self, scene):
        self.scene, self.here, self.modes = scene, 'first', {'first': 0, 'second': 0}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def device_serial(self):
        return self.scene.cut.command(lambda: self.here)

    def execute(self, _command):
        return self.scene.cut.command(lambda: bytes((self.modes[self.here], 0)))

    def _exchange(self, command):
        return self.scene.cut.command(lambda: self.modes.update({self.here: command.payload[0]}))


class Service:
    """What the service does with its lease when mice come, go, sleep and wake, and when it ends itself."""

    def __init__(self, scene, folder, seed):
        self.scene, self.folder, self.chance = scene, folder, random.Random(seed)
        self.receiver, self.lease, self.story = Receiver(scene), None, [f'seed {seed}']

    def start(self):
        if self.lease is None:
            recover_leases(self.folder, self.receiver.product, lambda: self.receiver)
            self.lease = ModeLease(self.receiver, new_journal(self.folder, 'driver-mode'), owner='service')
            self.lease.enter()

    def wake(self):
        """The mouse slept and started again in its normal mode."""
        self.receiver.modes[self.receiver.here] = 0
        if self.lease is not None:
            self.lease.resume()

    def stop(self):
        if self.lease is not None:
            self.lease.restore()
            self.lease = None

    def crash(self):
        self.lease = None

    def swap(self):
        self.receiver.here = 'second' if self.receiver.here == 'first' else 'first'

    def happen(self):
        event = self.chance.choice([self.start, self.start, self.wake, self.wake, self.stop, self.crash, self.swap])
        cut = Cut(self.chance.choice(['', *TROUBLES]), self.chance.randrange(1, 9))
        self.story.append(f'{event.__name__} ({cut.trouble} at {cut.at})' if cut.trouble else event.__name__)
        if not self.scene.attempt(cut, event) and self.lease is not None:
            # The session ends, and gives the mouse back if it can. A program that was killed cannot.
            self.scene.attempt(Cut('killed') if cut.trouble == 'killed' else Cut(), self.lease.restore)
            self.lease = None

    def unfinished(self):
        return {document['serial'] for path in self.folder.glob('mode-*.json')
                if (document := json.loads(path.read_text()))['status'] in UNFINISHED}

    def check(self):
        for serial, mode in self.receiver.modes.items():
            assert mode == 0 or serial in self.unfinished(), f'{self.story}: {serial} is left in driver mode unnoticed'

    def settle(self):
        """The service starts again with each mouse in turn, and everything answers."""
        self.lease = None
        for _ in self.receiver.modes:
            recover_leases(self.folder, self.receiver.product, lambda: self.receiver)
            self.swap()
        assert self.receiver.modes == {'first': 0, 'second': 0}, f'{self.story}: not back in normal mode'
        assert not self.unfinished(), f'{self.story}: still listed'


def reconnect(scene, folder, seeds):
    for seed in seeds:
        service = Service(scene, folder / str(seed), seed)
        service.folder.mkdir()
        for _ in range(12):
            service.happen()
            service.check()
        service.settle()


def test_a_mouse_in_driver_mode_always_finds_its_way_back(scene, tmp_path):
    reconnect(scene, tmp_path, range(300))


def resume_whatever_answers(monkeypatch):
    def resume(lease):
        if lease.mode() == b'\0\0':
            lease.set_mode(b'\3\0')
    monkeypatch.setattr(ModeLease, 'resume', resume)


def restored_before_the_mode_is_set(monkeypatch):
    restore = ModeLease.restore

    def early(lease):
        if lease.document is not None:
            lease.record('normal-mode-restored')
        restore(lease)
    monkeypatch.setattr(ModeLease, 'restore', early)


def leftovers_only_when_active(monkeypatch):
    monkeypatch.setattr(driver_mode, 'UNFINISHED', ('driver-mode-active',))


@pytest.mark.parametrize('broken, complaint', [
    (journal_after_the_first_write, 'unnoticed'), (resume_whatever_answers, 'unnoticed'),
    (restored_before_the_mode_is_set, 'unnoticed'), (leftovers_only_when_active, 'not back in normal mode|still listed')])
def test_control_a_broken_rule_of_the_lease_is_noticed(scene, monkeypatch, tmp_path, broken, complaint):
    broken(monkeypatch)
    with pytest.raises(AssertionError, match=complaint):
        reconnect(scene, tmp_path, range(300))


# ---- the last good profiles ----------------------------------------------------------------------------------

class ProfilesFile:
    """The profiles file while others write to it, and the service that has to live with what they write."""

    def __init__(self, scene, folder, seed):
        self.scene, self.chance, self.story = scene, random.Random(seed), [f'seed {seed}']
        folder.mkdir()
        self.store = ProfileStore(folder / 'profiles.json')
        self.good = Configuration(profiles={name: self.profile(name) for name in ('default', 'game')},
                                  rules=[Rule('game', app_class='game')])
        self.store.save(self.good, expected_revision=0)
        self.saved = self.store.path.read_bytes()  # The last file that could be used.
        self.problem = ''  # What is wrong with the file now: 'unreadable', or the mouse that cannot play it.
        self.daemon = Daemon(self.store)
        self.sessions = [attached_session(self.daemon, model, folder) for model in MODELS]
        self.daemon.config.clock = itertools.count(step=2 * config_publisher.RECHECK_SECONDS).__next__

    def profile(self, name):
        key = self.chance.choice(['KEY_F21', 'KEY_F22', 'KEY_F23', 'KEY_F24'])
        return Profile(name, f'{name} {self.chance.random()}', Layers(normal={'side_1': Action('keys', keys=(key,))}))

    def changed(self):
        config = deepcopy(self.good)
        name = self.chance.choice(['default', 'game'])
        config.profiles[name] = self.profile(name)
        config.revision += 1
        return config

    def write(self, config):
        self.store.path.write_bytes(json.dumps(config.json()).encode())

    def accept(self):
        self.saved, self.problem = self.store.path.read_bytes(), ''
        self.good = self.store.read()

    # What can happen to the file.

    async def edit(self):
        self.write(self.changed())
        self.accept()

    async def edit_nobody_can_play(self):
        """A second layer that no button leads to."""
        config, self.problem = self.changed(), self.chance.choice(MODELS)
        config.profiles['draft'] = Profile('draft', 'Draft', Layers(shifted={'side_1': Action('keys', keys=('KEY_A',))}))
        config.pinned[self.problem] = 'draft'
        self.write(config)

    async def cut_short(self):
        self.store.path.write_bytes(self.saved[:self.chance.randrange(len(self.saved) - 2)])
        self.problem = 'unreadable'

    async def remove(self):
        self.store.path.unlink(missing_ok=True)
        self.problem = 'unreadable'

    async def put_back(self):
        self.store.path.write_bytes(self.saved)
        self.problem = ''

    async def save_that_is_killed(self):
        if not self.problem:
            config = self.changed()
            assert not self.scene.attempt(Cut('killed'), lambda: self.store.save(config, expected_revision=self.good.revision))

    async def pin(self):
        model = self.chance.choice(MODELS)
        possible = self.problem in ('', model)  # The choice may be what the file needs.
        try:
            await self.daemon.command({'command': 'pin', 'model': model, 'profile': self.chance.choice(['default', 'game'])})
        except ValueError as error:
            assert not possible, f'{self.story}: refused, {error}'
        else:
            assert possible, f'{self.story}: chosen in a file that cannot be used'
            self.accept()

    async def look_elsewhere(self):
        await self.daemon.coordinator.focus_changed(Window(str(self.chance.random()), self.chance.choice(['game', 'mail'])))

    async def play(self):
        coordinator = self.daemon.coordinator
        for session in self.sessions:
            await coordinator.attach(session.device.identity, session.engine)
        for _ in range(12):
            event = self.chance.choice([self.edit, self.edit_nobody_can_play, self.cut_short, self.remove, self.put_back,
                                        self.save_that_is_killed, self.pin, self.look_elsewhere])
            self.story.append(event.__name__)
            await event()
            before = [(session.engine, session.engine.profile, session.engine.generation) for session in self.sessions]
            await self.daemon.config.reload()
            self.check()
            for engine, profile, generation in before:  # A new generation is what stops a running action.
                assert engine.profile != profile or engine.generation == generation, f'{self.story}: interrupted for nothing'
        for session in self.sessions:
            await coordinator.detach(session.device.identity)

    def check(self):
        coordinator, error = self.daemon.coordinator, self.daemon.config.error
        assert coordinator.config is not None and coordinator.config.json() == self.good.json(), f'{self.story}: not the last good profiles'
        assert bool(self.problem) is bool(error), f'{self.story}: the file is {self.problem or "good"}, and the service says {error!r}'
        for session in self.sessions:
            wanted = self.good.select(session.device.model, coordinator.window)
            assert session.engine.profile == wanted, f'{self.story}: a mouse runs something else'
            assert not session.stop_requested.is_set(), f'{self.story}: a mouse was stopped'


def edit_the_file(scene, folder, seeds):
    async def check():
        for seed in seeds:
            await ProfilesFile(scene, folder / str(seed), seed).play()
    asyncio.run(check())


def test_the_last_good_profiles_stay_in_effect_whatever_happens_to_the_file(scene, tmp_path):
    edit_the_file(scene, tmp_path, range(100))


def published_unchecked(monkeypatch):
    monkeypatch.setattr(config_publisher.ConfigPublisher, 'validate', lambda *_: None)


def broken_means_a_fresh_start(monkeypatch):
    read_changed = config_publisher.ConfigPublisher.read_changed

    async def lenient(publisher):
        try:
            return await read_changed(publisher)
        except ValueError:
            return prepare(Configuration()), ''
    monkeypatch.setattr(config_publisher.ConfigPublisher, 'read_changed', lenient)


def switched_only_after_the_next_focus(monkeypatch):
    async def reload(coordinator, prepared):
        coordinator.prepared = prepared
        return {}
    monkeypatch.setattr(ProfileCoordinator, 'reload', reload)


def everything_starts_over(monkeypatch):
    reload = ProfileCoordinator.reload

    async def forgetful(coordinator, prepared):
        coordinator.selected.clear()
        return await reload(coordinator, prepared)
    monkeypatch.setattr(ProfileCoordinator, 'reload', forgetful)


@pytest.mark.parametrize('broken, complaint', [
    (everything_starts_over, 'interrupted for nothing'), (published_unchecked, 'not the last good profiles'),
    (broken_means_a_fresh_start, 'not the last good profiles'),
    (switched_only_after_the_next_focus, 'a mouse runs something else')])
def test_control_a_broken_rule_of_publishing_is_noticed(scene, monkeypatch, tmp_path, broken, complaint):
    broken(monkeypatch)
    with pytest.raises(AssertionError, match=complaint):
        edit_the_file(scene, tmp_path, range(100))
