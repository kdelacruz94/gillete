"""The one write procedure every register family shares, checked for each family.

What matters is what is on the mouse and on disk after each possible failure:
the originals are journaled before the first setter, a failure puts them back,
and a rollback that cannot be verified says so and keeps the journal.
"""

import json
from types import SimpleNamespace

import pytest

from gillete import journaled_write, recovery
from gillete.device_controls import ButtonSetting, Controls
from gillete.hardware_extras import ExtrasDraft, ExtrasTransaction
from gillete.journals import CHANGED_SINCE, scan_interrupted
from gillete.model import MODELS
from gillete.mouse_snapshot import Snapshot
from gillete.power_controls import POWER_SPECS, PowerDraft, PowerTransaction, validate_field_bytes
from gillete.protocol import DeviceUnavailable, ProtocolError, RecoveryRequired
from fake_hardware import FakeHardwareIO


def power(io, state):
    PowerTransaction(io, state / 'change.json', io.serial, mode=3).apply(
        PowerDraft(idle_sleep_seconds=300, low_power_percent=20))


def extras(io, state):
    ExtrasTransaction(io, state / 'change.json', io.serial, mode=3).apply(
        ExtrasDraft(scroll_acceleration=True, smart_reel_auto=True))


def button(io, state):
    change = ButtonSetting(io, state / 'change.json', io.serial, 'wheel_mode', mode=3)
    with change.operation():
        change.commit({'wheel_mode': b'\1\0'}, {'wheel_mode': b'\1\1'})


FAMILIES = {'power': (power, 'Power settings'), 'extras': (extras, 'Scroll/sensor'), 'button': (button, 'Setting')}


class Mouse(FakeHardwareIO):
    """Loses the acknowledgement of chosen writes, after applying them."""

    def __init__(self, lose=()):
        super().__init__(0xE8, mode=3)
        self.lose, self.sets = set(lose), 0

    def _exchange(self, command):
        reply = super()._exchange(command)
        if command.operation < 0x80:
            self.sets += 1
            if self.sets in self.lose:
                raise DeviceUnavailable('Reply lost')
        return reply


@pytest.fixture(params=FAMILIES)
def family(request):
    return FAMILIES[request.param]


def journal(state):
    return json.loads((state / 'change.json').read_text())


def test_the_originals_are_on_disk_before_the_first_setter(family, tmp_path, monkeypatch):
    io, order = Mouse(), []
    durable, exchange = journaled_write.durable_json, io._exchange
    monkeypatch.setattr(journaled_write, 'durable_json',
                        lambda path, document: (order.append(document['status']), durable(path, document)))
    monkeypatch.setattr(io, '_exchange', lambda command: (
        order.append('set') if command.operation < 0x80 else None, exchange(command))[1])
    family[0](io, tmp_path)
    assert order[:2] == ['prepared', 'set'] and order[-1] == 'applied-readback-verified'
    assert journal(tmp_path)['status'] == 'applied-readback-verified'


def test_a_lost_acknowledgement_puts_every_original_back(family, tmp_path):
    io = Mouse(lose={1})
    before = dict(io.state)
    with pytest.raises(DeviceUnavailable, match='Reply lost'):
        family[0](io, tmp_path)
    assert io.state == before and journal(tmp_path)['status'] == 'rolled-back-readback-verified'


def test_a_failed_rollback_names_a_journal_that_restores_the_mouse(family, tmp_path, monkeypatch):
    io = Mouse(lose={1, 2})
    before = dict(io.state)
    with pytest.raises(RecoveryRequired, match=f'{family[1]} recovery required: .*change.json'):
        family[0](io, tmp_path)
    document = journal(tmp_path)
    assert document['status'] == 'restore-required' and document['restore_failure'] == 'Reply lost'
    # The person restores it later, in the mouse's normal mode.
    io.mode = 0
    io.__enter__, io.__exit__ = lambda: io, lambda *_: None
    monkeypatch.setattr(recovery.hardware, 'transport', lambda _device: Opened(io))
    recovery.restore(SimpleNamespace(product_id=0xE8, model=MODELS[1]), tmp_path / 'change.json')
    assert io.state == before and journal(tmp_path)['status'] == 'restored-readback-verified'


def interrupted(change, state):
    """The mouse and the journal of a change whose rollback failed, too."""
    io = Mouse(lose={1, 2})
    with pytest.raises(RecoveryRequired):
        change(io, state)
    io.mode, io.lose = 0, set()
    return io, journal(state)


def test_a_restore_keeps_what_was_set_again_after_the_interrupted_change(tmp_path):
    io, document = interrupted(power, tmp_path)
    transaction = PowerTransaction(io, tmp_path / 'change.json', io.serial)
    low_power, sleep = (7, 0x81), (7, 0x83)
    original = {low_power: bytes((0x4D,)), sleep: (60).to_bytes(2, 'big')}
    io.state[sleep] = (420).to_bytes(2, 'big')  # Chosen by the user since.
    io.sets = 0
    result = transaction.restore(document)
    assert (result['status'], result['changed_since']) == ('restored-readback-verified', ['idle_sleep_seconds'])
    assert (io.state[sleep], io.state[low_power], io.sets) == ((420).to_bytes(2, 'big'), original[low_power], 1)
    # Once more is an undo of everything, as for a journal of a change that ended well.
    result = transaction.restore(journal(tmp_path))
    assert (result['status'], result['changed_since']) == ('restored-readback-verified', [])
    assert {name: io.state[name] for name in original} == original


def test_a_restore_with_nothing_left_to_restore_writes_nothing_and_closes_the_journal(tmp_path):
    io, document = interrupted(button, tmp_path)
    path = (tmp_path / 'change.json').rename(tmp_path / 'setting-1.json')
    assert [entry['path'] for entry in scan_interrupted(tmp_path)] == [str(path)]
    register = next(name for name, value in io.state.items() if name[:2] == (2, 0xB0))
    io.state[register], io.sets = b'\1\2', 0
    result = ButtonSetting(io, path, io.serial, 'wheel_mode').restore(document)
    assert (result['status'], result['changed_since'], io.sets) == (CHANGED_SINCE, ['wheel_mode'], 0)
    assert io.state[register] == b'\1\2' and not scan_interrupted(tmp_path)


def test_a_journal_without_what_the_change_wrote_is_restored_completely(tmp_path):
    io, document = interrupted(power, tmp_path)
    del document['after']
    io.state[(7, 0x83)] = (420).to_bytes(2, 'big')
    result = PowerTransaction(io, tmp_path / 'change.json', io.serial).restore(document)
    assert not result['changed_since'] and io.state[(7, 0x83)] == (60).to_bytes(2, 'big')
    with pytest.raises(ProtocolError, match='Malformed'):
        PowerTransaction(io, tmp_path / 'change.json', io.serial).restore({**document, 'after': {'idle_sleep_seconds': 'x'}})


class Opened:
    def __init__(self, io):
        self.io = io

    def __enter__(self):
        return self.io

    def __exit__(self, *_error):
        return False


@pytest.mark.parametrize('change', ['serial', 'mode'])
def test_another_mouse_or_input_mode_is_refused_before_anything_is_written(family, tmp_path, change):
    io = Mouse()
    apply = family[0]
    if change == 'mode':
        io.mode = 0
    else:
        serial, io.device_serial = io.serial, lambda: 'another-mouse'
        assert serial != io.device_serial()
    with pytest.raises(ProtocolError):
        apply(io, tmp_path)
    assert not io.sets and not (tmp_path / 'change.json').exists()


def test_an_existing_journal_is_never_overwritten(family, tmp_path):
    (tmp_path / 'change.json').write_text('{}')
    io = Mouse()
    with pytest.raises(ProtocolError, match='already exists'):
        family[0](io, tmp_path)
    assert not io.sets and (tmp_path / 'change.json').read_text() == '{}'


def test_a_button_checks_the_mouse_before_it_changes_the_wheel(tmp_path):
    io = Mouse()
    io.device_serial = lambda: 'another-mouse'
    controls = Controls(io, Snapshot(0xE8, MODELS[1], 'SN-TEST-0001', 1, (1,), 1, set(), {}, {}, {}), tmp_path)
    with pytest.raises(ProtocolError, match='identity differs'):
        controls.native('wheel_mode_cycle')
    assert not io.sets and not list(tmp_path.glob('*.json'))


@pytest.mark.parametrize('field, value', [
    ('query', '0101'), ('setter', 0x31), ('category', 5), ('before', '0107'), ('before', 'zz'), ('before', None)])
def test_an_altered_button_journal_is_refused(tmp_path, field, value):
    io = FakeHardwareIO(0xE8, mode=0)
    document = {'version': 1, 'kind': 'device-setting', 'product': 0xE8, 'serial': io.serial, 'category': 2,
                'setter': 0x30, 'getter': 0xB0, 'query': '0100', 'before': '0100', 'after': '0101',
                'status': 'prepared', field: value}
    with pytest.raises(ProtocolError):
        ButtonSetting.recorded(io, tmp_path / 'change.json', io.serial, document).restore(document)
    assert not io.writes


@pytest.mark.parametrize('name', ['rgb_scroll_wheel', 'rgb_logo', 'rgb_backlight', 'chroma_effect_scroll_wheel',
                                  'chroma_effect_logo', 'chroma_effect_backlight'])
def test_every_lighting_zone_is_checked_before_a_journal_restores_it(name):
    # The keypad backlight used to skip both checks.
    with pytest.raises(ProtocolError):
        validate_field_bytes(name, b'\1', 0xE8)


def test_every_power_setting_is_checked_before_a_journal_restores_it():
    for name, (*_, products) in POWER_SPECS.items():
        with pytest.raises(ProtocolError) as refused:
            validate_field_bytes(name, b'', products[0])
        assert 'has no check' not in str(refused.value), name


def test_a_change_that_could_not_be_put_back_is_never_made(tmp_path, monkeypatch):
    io = Mouse()
    transaction = PowerTransaction(io, tmp_path / 'change.json', io.serial, mode=3)
    monkeypatch.setattr(transaction, 'encode', lambda _draft, _before: {'idle_sleep_seconds': b'\1\2\3'})
    with pytest.raises(ProtocolError):
        transaction.apply(PowerDraft(idle_sleep_seconds=60))
    assert not io.writes and not (tmp_path / 'change.json').exists()


def test_an_original_outside_the_offered_range_is_put_back(tmp_path):
    """Another program can store a sleep time Gillete never offers; undoing a change still has to restore it."""
    io, original = Mouse(), (1200).to_bytes(2, 'big')
    io.state[(7, 0x83)] = original
    PowerTransaction(io, tmp_path / 'change.json', io.serial, mode=3).apply(PowerDraft(idle_sleep_seconds=60))
    assert io.state[(7, 0x83)] == (60).to_bytes(2, 'big')
    io.mode = 0
    PowerTransaction(io, tmp_path / 'change.json', io.serial).restore(journal(tmp_path))
    assert io.state[(7, 0x83)] == original


def test_an_original_that_could_not_be_restored_is_never_overwritten(tmp_path):
    io = Mouse()
    io.state[(0x15, 0x80)] = b'\1\0'  # No stage selected: not a value the setter takes.
    with pytest.raises(ProtocolError, match='No haptic scroll stages'):
        ExtrasTransaction(io, tmp_path / 'change.json', io.serial, mode=3).apply(ExtrasDraft(scroll_stage='distinct'))
    assert not io.sets and not (tmp_path / 'change.json').exists()


def test_the_wheel_button_goes_all_the_way_round(tmp_path):
    """From precision tactile to tactile the V3 reports free spin first. That ended the mouse's session."""
    io = FakeHardwareIO(0xE8)
    controls = Controls(io, SimpleNamespace(serial=io.serial, product=io.product), tmp_path)
    modes = []
    for _press in range(6):
        controls.native('wheel_mode_cycle')
        modes.append(io.state[(2, 0xB0)][1])
    assert modes == [1, 2, 0, 1, 2, 0]
    assert not scan_interrupted(tmp_path)


@pytest.mark.parametrize('drops, ends_as', [(1, 1), (2, 1), (1000, 0)])
def test_a_wheel_mode_that_was_acknowledged_but_not_set_is_sent_again(tmp_path, monkeypatch, drops, ends_as):
    """The V3 does that for up to 0.2 s after a change, which undid the change and could end the mouse's session."""
    monkeypatch.setattr(journaled_write, 'SETTLE_SECONDS', .1)
    monkeypatch.setattr(journaled_write, 'RESEND_SECONDS', .02)
    monkeypatch.setattr(journaled_write, 'sleep', lambda _seconds: None)
    io = FakeHardwareIO(0xE8)
    io.wheel_drops = drops
    if ends_as:
        extras_of(io, tmp_path).apply(ExtrasDraft(wheel_mode='free_spin'))
        assert io.writes == [(2, 0x30, b'\1\1')] * (drops + 1)
    else:
        with pytest.raises(ProtocolError, match='readback mismatch'):
            extras_of(io, tmp_path).apply(ExtrasDraft(wheel_mode='free_spin'))
    assert io.state[(2, 0xB0)] == bytes((1, ends_as)) and not scan_interrupted(tmp_path)


def extras_of(io, folder):
    return ExtrasTransaction(io, folder / 'change.json', io.serial, mode=3)


def test_only_the_wheel_mode_is_waited_for(tmp_path, monkeypatch):
    monkeypatch.setattr(journaled_write, 'SETTLE_SECONDS', .05)
    waits = []
    monkeypatch.setattr(journaled_write, 'sleep', waits.append)
    io = FakeHardwareIO(0xE8)
    io.mismatch_setters = {(2, 0x16), (2, 0x30)}
    with pytest.raises(ProtocolError, match='readback mismatch'):
        ExtrasTransaction(io, tmp_path / 'other.json', io.serial, mode=3).apply(ExtrasDraft(scroll_acceleration=True))
    assert not waits
    with pytest.raises(ProtocolError, match='readback mismatch'):  # A mode that never comes is still a failure.
        ExtrasTransaction(io, tmp_path / 'wheel.json', io.serial, mode=3).apply(ExtrasDraft(wheel_mode='free_spin'))
    assert waits
    assert json.loads((tmp_path / 'wheel.json').read_text())['status'] == 'rolled-back-readback-verified'
