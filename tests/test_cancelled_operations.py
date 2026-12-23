"""Stopping a session, or losing the mouse's link, while a worker thread is still talking to the mouse.

The worker cannot be interrupted. It has to be waited for, its failure must not
hide the stop, and an unrecovered write must not disappear with it.
"""

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from gillete import device_session as sessions, mode_watch
from gillete.protocol import DeviceStatusError, DeviceUnavailable, ProtocolError, RecoveryRequired
from gillete.service import Daemon
from service_helpers import Awake, fake_mouse, keys_store, LINK_DOWN, LINK_UP, MOTION, NORMAL, until



class Exchange:
    """An operation in a worker thread that stays inside the mouse until it is let go."""

    def __init__(self, error=None):
        self.error, self.started, self.release = error, threading.Event(), threading.Event()
        self.inside = 0

    def __call__(self, *_):
        self.inside += 1
        self.started.set()
        assert self.release.wait(15)
        self.inside -= 1
        if self.error is not None:
            raise self.error
        return b'\3\0'


async def ended(task):
    await asyncio.wait({task}, timeout=15)
    assert task.done()


@pytest.mark.parametrize('error, reported', [
    (ProtocolError('Settings changed since the review'), ''),  # Refused, or put back: nothing is owed.
    (DeviceStatusError(3), ''),
    (RecoveryRequired('Settings recovery required: x.json'), 'Session worker failed: Settings recovery required: x.json'),
])
def test_a_command_that_fails_during_a_stop_does_not_hide_the_stop(tmp_path, monkeypatch, error, reported):
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            session, write = mouse.session, Exchange(error)
            session.controls = SimpleNamespace(dpi=write)
            await session.enqueue('dpi', 'up')
            await until(write.started.is_set)
            session.stop_requested.set()
            await until(lambda: not session.ready)
            assert mouse.io.mode != NORMAL  # Nothing is given back while the worker is at it.
            write.release.set()
            await ended(mouse.task)
            assert mouse.io.mode == NORMAL and mouse.journal['status'] == 'normal-mode-restored'
            assert session.error == reported and session.retryable is (not reported)
    asyncio.run(check())


def test_a_polling_write_that_fails_after_a_cancel_ends_cancelled(tmp_path, monkeypatch):
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            write = Exchange(ProtocolError('Settings readback mismatch'))
            task = asyncio.create_task(mouse.session.polling.apply(SimpleNamespace(set_polling=write), 125))
            await until(write.started.is_set)
            task.cancel()
            write.release.set()
            await ended(task)
            assert task.cancelled() and mouse.session.action_error == ''
    asyncio.run(check())


def test_a_stop_ends_the_wake_check_of_a_mouse_that_does_not_answer(tmp_path, monkeypatch):
    async def check():
        monkeypatch.setattr(mode_watch, 'WAKE_GRACE_SECONDS', 60)
        async with Awake(monkeypatch, tmp_path) as mouse:
            await mouse.sleep()
            answer, query = mouse.io.execute, Exchange(DeviceUnavailable('No matching completed reply'))
            mouse.io.execute = query
            mouse.writers['00'].send(MOTION)
            await until(query.started.is_set)
            check = mouse.session.mode.check
            mouse.session.stop_requested.set()
            await until(lambda: not mouse.session.ready)
            mouse.io.execute = answer  # For giving the mouse back.
            query.release.set()
            await ended(mouse.task)
            assert check.cancelled() and mouse.io.mode == NORMAL  # Not asked again until the grace period is over.
    asyncio.run(check())


def test_the_mouse_stays_locked_until_a_wake_check_that_was_cancelled_twice_is_over(tmp_path, monkeypatch):
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            session = mouse.session
            await mouse.sleep()
            answer, query = mouse.io.execute, Exchange()
            mouse.io.execute = query
            mouse.writers['00'].send(MOTION)
            await until(query.started.is_set)
            check, cancels = session.mode.check, []
            cancel = check.cancel
            session.mode.check = SimpleNamespace(done=check.done, cancelled=check.cancelled, result=check.result,
                                                 cancel=lambda: cancels.append(cancel()))
            mouse.writers['01'].send(LINK_DOWN)  # Cancelled when the notice is read, and when its turn comes.
            await until(lambda: len(cancels) == 2)
            await asyncio.sleep(.02)
            assert query.inside == 1 and session.io_lock.locked()
            mouse.io.execute = answer
            query.release.set()
            await until(lambda: not session.io_lock.locked())
            assert query.inside == 0 and not mouse.task.done()
            mouse.writers['01'].send(LINK_UP)
            mouse.writers['00'].send(MOTION)
            await until(lambda: session.mode.confirmed)
            assert await mouse.tap() == [1, 0]
    asyncio.run(check())


def test_an_unrecovered_write_ends_the_session_even_if_the_link_dropped_meanwhile(tmp_path, monkeypatch):
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            session, write = mouse.session, Exchange(RecoveryRequired('Settings recovery required: settings-x.json'))
            session.controls = SimpleNamespace(set_dpi=write)
            session.dpi_target = lambda: (1600, 1600)
            await mouse.sleep()
            mouse.writers['00'].send(MOTION)
            await until(write.started.is_set)
            mouse.writers['01'].send(LINK_DOWN)
            await until(lambda: session.sleeping)
            write.release.set()
            await ended(mouse.task)
            assert session.error == 'Settings recovery required: settings-x.json' and not session.retryable
            assert mouse.io.mode == NORMAL
    asyncio.run(check())


def test_making_the_virtual_keyboard_never_holds_up_the_other_mouse(tmp_path, monkeypatch):
    """evdev waits for udev while it opens the new node; a stop meanwhile must still close it."""
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        opened, go, closed = threading.Event(), threading.Event(), []
        mouse = fake_mouse(monkeypatch, daemon, tmp_path)
        make = sessions.UInputOutput

        def slow(*args, **kwargs):
            output = make(*args, **kwargs)
            output.close = lambda: closed.append(True)
            opened.set()
            assert go.wait(15)
            return output
        monkeypatch.setattr(sessions, 'UInputOutput', slow)
        session, writer = mouse.make()
        task = asyncio.create_task(session.run())
        try:
            await until(opened.is_set)
            started = time.monotonic()
            await asyncio.sleep(.01)  # The loop goes on.
            assert time.monotonic() - started < 5 and not task.done()
            session.stop_requested.set()
        finally:
            go.set()
            await asyncio.wait_for(task, 15)
            writer.close()
        assert closed == [True] and not session.error
    asyncio.run(check())


def test_a_setting_that_could_not_be_rolled_back_ends_the_session_as_a_button_command_does(tmp_path, monkeypatch):
    """Going on would write new settings on top of a journal that is still owed to the mouse."""
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            def unrecovered(*_):
                raise RecoveryRequired('Settings recovery required: settings-x.json')
            mouse.session.controls = SimpleNamespace(apply_settings=unrecovered)
            mouse.io.mode = b'\3\0'
            with pytest.raises(RecoveryRequired):  # Whoever asked is told, too.
                await mouse.session.apply_settings({}, SimpleNamespace(polling=None))
            await ended(mouse.task)
            assert mouse.session.error == 'Settings recovery required: settings-x.json' and not mouse.session.retryable
            assert mouse.io.mode == NORMAL
    asyncio.run(check())


@pytest.mark.parametrize('first', ['unplugged', 'suspended'])
def test_a_setting_that_fails_after_its_session_ended_still_keeps_the_mouse_off(tmp_path, monkeypatch, first):
    """The write was already on its way. Its journal is owed to the mouse, whichever came first."""
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            session, write = mouse.session, Exchange(RecoveryRequired('Settings recovery required: settings-x.json'))
            session.controls = SimpleNamespace(apply_settings=write)
            asked = asyncio.create_task(session.apply_settings({}, SimpleNamespace(polling=None)))
            await until(write.started.is_set)
            if first == 'unplugged':
                session.fail(DeviceUnavailable('Mouse transport unavailable'))
            else:
                session.stop_requested.set()
            await until(lambda: not session.ready)
            write.release.set()
            with pytest.raises(RecoveryRequired):
                await asked
            await ended(mouse.task)
            assert 'Settings recovery required: settings-x.json' in session.error
            assert not session.retryable and session.late_errors
            assert mouse.io.mode == NORMAL
    asyncio.run(check())


def test_a_setting_refused_while_the_session_ends_does_not_stop_the_next_one(tmp_path, monkeypatch):
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            session, write = mouse.session, Exchange(ProtocolError('Settings changed since the review'))
            session.controls = SimpleNamespace(apply_settings=write)
            asked = asyncio.create_task(session.apply_settings({}, SimpleNamespace(polling=None)))
            await until(write.started.is_set)
            session.fail(DeviceUnavailable('Mouse transport unavailable'))
            write.release.set()
            with pytest.raises(ProtocolError, match='changed since'):
                await asked
            await ended(mouse.task)
            assert session.error == 'Mouse transport unavailable' and session.retryable
    asyncio.run(check())
