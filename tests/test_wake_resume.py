"""Resuming driver mode in place after a sleep (2026-12-22).

Both receivers come back from most sleeps in normal mode. The session used to
end and be rebuilt, which let the side buttons through unmapped for about 0.8 s.
It now keeps the grab and the virtual devices and only takes driver mode again.
"""

import asyncio
import struct
import time
from types import SimpleNamespace

import pytest

from gillete import mode_watch, supervisor as supervisor_module
from gillete.driver_mode import ModeLease
from gillete.model import MODELS
from gillete.protocol import DamagedReply, DeviceStatusError, DeviceUnavailable, ProtocolError
from service_helpers import Awake, keys, LINK_DOWN, LINK_UP, MOTION, PRESS, RELEASE, sleepy, until
from session_helpers import idle_mouse


V2, V3 = MODELS
RECEIVERS = [(V2, 0xB4), (V3, 0xE8)]
GRACE = mode_watch.WAKE_GRACE_SECONDS  # As shipped.
DRIVER, NORMAL = b'\3\0', b'\0\0'
F13_DOWN = b'\0\0\x68' + bytes(5)                      # A key stored on the mouse, not a side button.
BACK_DOWN = struct.pack('<BBbbhh', 0x08, 0, 0, 0, 0, 0)  # A stored "mouse button 4".


def test_a_waking_receiver_gets_the_several_seconds_it_was_seen_to_need():
    # The tests below shorten this. The slowest receiver measured answered "timeout" for several seconds.
    # docs/user-guide.md promises that presses are held back for 15 seconds at most.
    assert GRACE == 15


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(mode_watch, 'WAKE_RETRY_SECONDS', .02)
    monkeypatch.setattr(mode_watch, 'WAKE_RELEASE_SECONDS', .005)
    monkeypatch.setattr(mode_watch, 'WAKE_GRACE_SECONDS', 1)


@pytest.mark.parametrize('model, product', RECEIVERS)
def test_a_mouse_that_wakes_in_normal_mode_keeps_its_session(tmp_path, monkeypatch, model, product):
    async def check():
        async with Awake(monkeypatch, tmp_path, model, product) as mouse:
            output = mouse.session.output
            for _ in range(3):
                await mouse.sleep()
                mouse.writers['01'].send(LINK_UP)
                mouse.writers['00'].send(MOTION)
                await until(lambda: mouse.io.mode == DRIVER and mouse.session.mode.confirmed)
                assert await mouse.tap() == [1, 0]
            assert mouse.session.ready and not mouse.task.done() and mouse.session.output is output
            assert mouse.io.writes == [(0, 4, DRIVER)] * 3
            assert mouse.journal['status'] == 'driver-mode-active'  # Still true, so a crash is still recovered.
        assert mouse.io.mode == NORMAL and mouse.journal['status'] == 'normal-mode-restored'
    asyncio.run(check())


def test_a_press_sent_in_normal_mode_is_never_translated(tmp_path, monkeypatch):
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            held = {0x02}
            monkeypatch.setattr(mouse.session.inputs, 'held_keys', lambda: held)
            await mouse.sleep()
            mouse.writers['02'].send(PRESS)  # "1" in normal mode: whichever button has it stored.
            await until(lambda: mouse.session.waking)
            await asyncio.sleep(.03)
            assert mouse.io.writes == []  # The mode never changes under a held button.
            mouse.writers['02'].send(RELEASE)
            held.clear()
            await until(lambda: mouse.io.mode == DRIVER and mouse.session.mode.confirmed)
            assert keys(mouse.session) == []
            assert await mouse.tap() == [1, 0]
    asyncio.run(check())


@pytest.mark.parametrize('interface, raw', [('02', F13_DOWN), ('00', BACK_DOWN), ('01', b'\2\xe9' + bytes(14))])
def test_an_untranslatable_report_before_the_mode_check_wakes_the_mouse(tmp_path, monkeypatch, interface, raw):
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            await mouse.sleep()
            mouse.writers[interface].send(raw)
            await until(lambda: mouse.io.mode == DRIVER and mouse.session.mode.confirmed)
            assert not mouse.task.done() and keys(mouse.session) == []
            assert await mouse.tap() == [1, 0]
    asyncio.run(check())


def test_a_report_nobody_knows_from_a_mouse_that_was_only_just_away_is_no_error(tmp_path, monkeypatch):
    """It was used a moment ago, so only the lost link says that it may be in normal mode."""
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            assert await mouse.tap() == [1, 0]
            await mouse.sleep()
            mouse.session.mode.last_input_at = time.monotonic()
            mouse.session.stream.accept('02', F13_DOWN)
            await until(lambda: mouse.io.mode == DRIVER and mouse.session.mode.confirmed)
            assert not mouse.task.done() and await mouse.tap() == [1, 0]
    asyncio.run(check())


def test_the_same_report_in_confirmed_driver_mode_still_ends_the_session(tmp_path, monkeypatch):
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            assert await mouse.tap() == [1, 0]
            mouse.writers['02'].send(F13_DOWN)
            await asyncio.wait_for(mouse.task, 15)
            assert mouse.session.retryable and 'Unrecognized button' in mouse.session.error
    asyncio.run(check())


def test_a_button_that_never_releases_ends_the_session_without_a_mode_write(tmp_path, monkeypatch):
    async def check():
        monkeypatch.setattr(mode_watch, 'WAKE_GRACE_SECONDS', .05)
        async with Awake(monkeypatch, tmp_path) as mouse:
            monkeypatch.setattr(mouse.session.inputs, 'held_keys', lambda: {0x02})
            await mouse.sleep()
            mouse.writers['00'].send(MOTION)
            await asyncio.wait_for(mouse.task, 15)
            assert mouse.session.retryable and mouse.session.retry_pace == 'on-release'
            assert 'KEY_1' in mouse.session.error and mouse.io.writes == []
    asyncio.run(check())


@pytest.mark.parametrize('change', [
    lambda mouse: setattr(mouse.io, 'serial', 'other'),
    lambda mouse: sleepy(mouse.session, slots=b'\1\1\2'),
])
def test_another_identity_or_slot_table_gets_the_full_setup(tmp_path, monkeypatch, change):
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            await mouse.sleep()
            change(mouse)
            mouse.writers['00'].send(MOTION)
            await asyncio.wait_for(mouse.task, 15)
            assert mouse.session.retry_pace == 'now' and (0, 4, DRIVER) not in mouse.io.writes
    asyncio.run(check())


def test_a_lost_reply_to_the_mode_change_is_checked_again_not_resent(tmp_path, monkeypatch):
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            await mouse.sleep()
            mouse.io.lose_reply = True
            mouse.writers['00'].send(MOTION)
            await until(lambda: mouse.session.mode.confirmed and mouse.io.mode == DRIVER)
            assert await mouse.tap() == [1, 0]
            assert mouse.io.writes == [(0, 4, DRIVER)] and not mouse.task.done()
    asyncio.run(check())


def test_a_mouse_that_sleeps_again_before_the_switch_is_left_alone(tmp_path, monkeypatch):
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            monkeypatch.setattr(mouse.session.inputs, 'held_keys', lambda: {0x02})
            await mouse.sleep()
            mouse.writers['00'].send(MOTION)
            await until(lambda: mouse.session.waking)
            mouse.writers['01'].send(LINK_DOWN)
            await until(lambda: mouse.session.sleeping and not mouse.session.waking)
            await asyncio.sleep(.05)
            assert mouse.io.writes == [] and not mouse.task.done()
    asyncio.run(check())


def test_the_saved_dpi_is_put_back_after_a_wake(tmp_path, monkeypatch):
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            applied = []
            mouse.session.controls = SimpleNamespace(set_dpi=lambda pair: applied.append(pair) or True)
            mouse.session.dpi_target = lambda: (1600, 1600)
            await mouse.sleep()
            mouse.writers['00'].send(MOTION)
            await until(lambda: mouse.session.mode.confirmed and applied)
            assert applied == [(1600, 1600)] and not mouse.task.done()
    asyncio.run(check())


def test_the_sensor_settings_are_put_back_when_the_mouse_was_switched_off(tmp_path, monkeypatch):
    async def check():
        wanted = {'smart_tracking': True}
        async with Awake(monkeypatch, tmp_path) as mouse:
            applied = []
            mouse.session.controls = SimpleNamespace(restore_sensor=lambda settings: applied.append(settings) or True)
            mouse.session.sensor_target = lambda: wanted
            await mouse.sleep()
            mouse.writers['00'].send(MOTION)
            await until(lambda: mouse.session.mode.confirmed and applied)
            assert applied == [wanted] and not mouse.task.done()
    asyncio.run(check())


def test_the_cable_keeps_the_full_setup(tmp_path, monkeypatch):
    async def check():
        async with Awake(monkeypatch, tmp_path, V3, 0xE8) as mouse:
            mouse.session.device.product_id = 0xE7
            await mouse.sleep()
            mouse.writers['00'].send(MOTION)
            await asyncio.wait_for(mouse.task, 15)
            assert mouse.session.retry_pace == 'now' and (0, 4, DRIVER) not in mouse.io.writes
    asyncio.run(check())


class ModeIO:
    product = 0xB4

    def __init__(self):
        self.mode, self.serial, self.writes = NORMAL, 'test', 0

    def device_serial(self):
        return self.serial

    def execute(self, _command):
        return self.mode

    def _exchange(self, command):
        self.writes += 1
        self.mode = command.payload


def test_a_lease_resumes_only_its_own_mouse_from_normal_mode(tmp_path):
    io = ModeIO()
    lease = ModeLease(io, tmp_path / 'mode-1.json')
    with pytest.raises(ProtocolError, match='not owned'):
        lease.resume()
    lease.enter()
    lease.resume()
    assert io.writes == 1  # Already in driver mode: nothing to write.
    io.mode = NORMAL
    lease.resume()
    assert io.mode == DRIVER and io.writes == 2
    io.mode = b'\1\0'
    with pytest.raises(ProtocolError, match='Unexpected current mode'):
        lease.resume()
    io.mode, io.serial = NORMAL, 'other'
    with pytest.raises(ProtocolError, match='Another mouse'):
        lease.resume()
    assert io.writes == 2
    io.serial = 'test'
    lease.restore()
    with pytest.raises(ProtocolError, match='not owned'):
        lease.resume()


@pytest.mark.parametrize('trailing_release', [False, True])
def test_the_first_press_after_a_drop_with_a_button_held_is_a_new_one(tmp_path, monkeypatch, trailing_release):
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            mouse.writers['02'].send(PRESS)
            await until(lambda: keys(mouse.session) == [1])
            await mouse.sleep()
            await until(lambda: keys(mouse.session) == [1, 0])  # Let go for the button that cannot say so.
            if trailing_release:
                mouse.writers['02'].send(RELEASE)
            mouse.writers['01'].send(LINK_UP)
            mouse.writers['00'].send(MOTION)
            await until(lambda: mouse.session.mode.confirmed)
            assert await mouse.tap() == [1, 0]
    asyncio.run(check())


def test_a_side_plate_swapped_while_the_mouse_was_off_is_known_after_the_wake(tmp_path, monkeypatch):
    async def check():
        async with Awake(monkeypatch, tmp_path, V3, 0xE8) as mouse:
            assert mouse.session.stream.side_plate == '12-button'
            await mouse.sleep()
            mouse.io.plate = b'\1'
            mouse.writers['00'].send(MOTION)
            await until(lambda: mouse.io.mode == DRIVER and mouse.session.mode.confirmed)
            assert mouse.session.stream.side_plate == '2-button'
            mouse.writers['00'].send(BACK_DOWN)  # Side 1 on that plate; an error on the other.
            await until(lambda: keys(mouse.session) == [1])
            assert not mouse.task.done()
    asyncio.run(check())


@pytest.mark.parametrize('trouble', ['a lost reply to the mode change', 'no answer to the step itself'])
def test_what_a_wake_has_to_put_back_is_not_skipped_when_a_step_has_to_be_repeated(tmp_path, monkeypatch, trouble):
    async def check():
        async with Awake(monkeypatch, tmp_path, V3, 0xE8) as mouse:
            silent, exchange = {'plate', 'dpi'} if 'step' in trouble else set(), mouse.io._exchange

            def answer(step):
                if step in silent:
                    silent.remove(step)
                    raise DeviceUnavailable('No matching completed reply; request was not resent')

            def plate(command):
                if (command.category, command.operation) == (0, 0xB9):
                    answer('plate')
                return exchange(command)

            def set_dpi(pair):
                answer('dpi')
                mouse.io.dpi = pair
                return True
            await mouse.sleep()
            mouse.io.dpi, mouse.io.plate, mouse.io._exchange = (800, 800), b'\1', plate
            mouse.io.lose_reply = 'reply' in trouble
            mouse.session.controls = SimpleNamespace(set_dpi=set_dpi)
            mouse.session.dpi_target = lambda: (1600, 1600)
            mouse.writers['00'].send(MOTION)
            await until(lambda: mouse.io.mode == DRIVER and mouse.session.mode.confirmed)
            assert mouse.io.dpi == (1600, 1600) and mouse.session.stream.side_plate == '2-button'
            assert mouse.io.writes == [(0, 4, DRIVER)] and not mouse.task.done()
    asyncio.run(check())


def test_a_link_that_is_back_before_its_loss_is_handled_does_not_leave_the_mouse_asleep(tmp_path, monkeypatch):
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            mouse.writers['02'].send(PRESS)
            await until(lambda: keys(mouse.session) == [1])
            mouse.writers['01'].send(LINK_DOWN)
            mouse.writers['01'].send(LINK_UP)  # Read together, before either is routed.
            await until(lambda: keys(mouse.session) == [1, 0])  # What it held is let go all the same.
            assert not mouse.session.sleeping and mouse.session.mode.needs_check
    asyncio.run(check())


def test_a_damaged_answer_to_the_wake_check_is_asked_again(tmp_path, monkeypatch):
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            await mouse.sleep()
            answer, damaged = mouse.io.execute, [DamagedReply('No valid HID reply within the malformed-report limit')]

            def once(command):
                if damaged:
                    raise damaged.pop()
                return answer(command)
            mouse.io.execute = once
            mouse.writers['00'].send(MOTION)
            await until(lambda: mouse.session.mode.confirmed and mouse.io.mode == DRIVER)
            assert await mouse.tap() == [1, 0] and not mouse.task.done()
    asyncio.run(check())


@pytest.mark.parametrize('trouble', [DeviceStatusError(1), DeviceStatusError(4), DamagedReply('No valid HID reply')])
def test_a_side_plate_the_mouse_was_too_busy_to_name_is_asked_for_again(tmp_path, monkeypatch, trouble):
    """Unknown, the plate would make the first press on a 2-button plate look like a protocol error."""
    async def check():
        async with Awake(monkeypatch, tmp_path, V3, 0xE8) as mouse:
            exchange, troubles = mouse.io._exchange, [trouble]

            def plate(command):
                if (command.category, command.operation) == (0, 0xB9) and troubles:
                    raise troubles.pop()
                return exchange(command)
            await mouse.sleep()
            mouse.io.plate, mouse.io._exchange = b'\1', plate
            mouse.writers['00'].send(MOTION)
            await until(lambda: mouse.session.mode.confirmed)
            assert mouse.session.stream.side_plate == '2-button' and not mouse.task.done()
    asyncio.run(check())


def test_a_dpi_chosen_while_the_mouse_wakes_is_the_one_that_stays(tmp_path, monkeypatch):
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            session, wanted, applied = mouse.session, [(800, 800)], []
            session.controls = SimpleNamespace(set_dpi=lambda pair: applied.append(pair) or True)
            session.dpi_target = lambda: wanted[0]
            await session.io_lock.acquire()  # The editor's change has its turn first.
            restore = asyncio.create_task(session.restore_dpi())
            await asyncio.sleep(.02)
            wanted[0] = (1800, 1800)
            session.io_lock.release()
            await restore
            assert applied == [(1800, 1800)]
    asyncio.run(check())


def test_the_saved_dpi_is_not_tried_on_the_cable_that_cannot_take_it(tmp_path, monkeypatch):
    async def check():
        async with Awake(monkeypatch, tmp_path, V3, 0xE8) as mouse:
            session = mouse.session
            session.device.product_id = 0xE7
            session.controls = SimpleNamespace(set_dpi=lambda _pair: pytest.fail('Written over the cable'))
            session.dpi_target = lambda: (1600, 1600)
            await session.restore_dpi()
            assert session.action_error == ''
    asyncio.run(check())


@pytest.mark.parametrize('lost, back, exchange', [(.02, .05, .1), (.05, .15, .2), (.02, .1, .05)])
def test_a_press_in_normal_mode_does_nothing_when_the_link_drops_during_the_mode_check(
        tmp_path, monkeypatch, lost, back, exchange):
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            await mouse.sleep()
            answer = mouse.io.execute

            def slowly(command):
                time.sleep(exchange)
                return answer(command)
            mouse.io.execute = slowly
            mouse.writers['01'].send(LINK_UP)
            await until(lambda: not mouse.session.sleeping)
            mouse.writers['02'].send(PRESS)
            await asyncio.sleep(lost)
            mouse.writers['01'].send(LINK_DOWN)
            await asyncio.sleep(back - lost)
            mouse.writers['01'].send(LINK_UP)
            await asyncio.sleep(2 * exchange)
            mouse.writers['02'].send(RELEASE)
            mouse.writers['00'].send(MOTION)
            await until(lambda: mouse.io.mode == DRIVER and mouse.session.mode.confirmed)
            assert keys(mouse.session) == []  # Which button it was is not known.
            assert await mouse.tap() == [1, 0]
    asyncio.run(check())


def test_more_side_buttons_than_a_report_has_room_for_leave_the_held_ones_as_they_are(tmp_path, monkeypatch):
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            mouse.writers['02'].send(PRESS)
            await until(lambda: keys(mouse.session) == [1])
            mouse.writers['02'].send(b'\0\0' + b'\1' * 6)  # A rollover: it names no key, and says so.
            await asyncio.sleep(.03)
            assert keys(mouse.session) == [1] and mouse.session.mode.confirmed and not mouse.task.done()
            mouse.writers['02'].send(RELEASE)
            await until(lambda: keys(mouse.session) == [1, 0])
            assert await mouse.tap() == [1, 0]
            mouse.writers['02'].send(b'\0\0' + b'\2' * 6)  # The keyboard says that it is broken.
            await asyncio.wait_for(mouse.task, 15)
            assert mouse.session.retryable and 'Keyboard error report' in mouse.session.error
    asyncio.run(check())


@pytest.mark.parametrize('asleep', [True, False])
def test_a_v3_that_is_put_on_its_cable_is_not_shown_as_asleep(tmp_path, monkeypatch, asleep):
    """Its receiver says that the link is gone, just as for a nap, but stays plugged in."""
    async def check():
        async with Awake(monkeypatch, tmp_path, V3, 0xE8) as mouse:
            supervisor = mouse.daemon.supervisor
            supervisor.requested.add(V3)
            if asleep:
                await mouse.sleep()
            cable = idle_mouse(V3, product_id=0xE7, usb_path='3-1', transport='USB wired', plugged=(V3, 0xE7, '3-1', '9'))
            monkeypatch.setattr(supervisor_module, 'discover', lambda: [mouse.session.device, cable])
            monkeypatch.setattr(supervisor, 'can_start', lambda: True)
            await supervisor.step()
            if asleep:
                await asyncio.wait_for(asyncio.wait([mouse.task]), 15)
                await supervisor.step()
                shown = mouse.daemon.status()['devices'][V3]
                assert shown['error'] == supervisor_module.ONE_TRANSPORT and not shown['sleeping']
                assert V3 in supervisor.requested and V3 not in supervisor.sessions
            else:  # It answers through its receiver: it is not on the cable.
                assert not mouse.task.done() and await mouse.tap() == [1, 0]
    asyncio.run(check())
