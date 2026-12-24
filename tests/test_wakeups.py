"""A notice that arrives while the last one is still being handled is never lost."""

import asyncio
import time
from typing import Any

import pytest

from gillete.keyboard_map import KeyboardLost, KeyboardMap
from gillete.model import MODELS
from gillete.service import Daemon
from gillete.wakeups import woken
from narrowing import present
from service_helpers import Compositor, compositor, keys, keys_store, PRESS, RELEASE, running_session, until, until_ready
from session_helpers import FakeSession



def test_a_notice_is_taken_when_the_wait_ends_and_not_later():
    async def check():
        wake, stop = asyncio.Event(), asyncio.Event()
        assert not await woken(wake, .01) and not wake.is_set()
        asyncio.get_running_loop().call_soon(wake.set)
        assert await woken(wake, 15, stop) and not wake.is_set()
        wake.set()  # While the caller works on the last one.
        assert await woken(wake, 15) and not wake.is_set()
        asyncio.get_running_loop().call_soon(stop.set)
        assert not await woken(wake, 15, stop)
    asyncio.run(check())


def test_a_second_reload_during_the_reinstall_puts_the_stop_chord_back_again(tmp_path, monkeypatch):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        session, writer, _ = running_session(monkeypatch, daemon, tmp_path)
        desktop = compositor(daemon, tmp_path)
        watch = asyncio.create_task(daemon.emergency.watch(daemon.shutdown))
        bind, seen = Compositor.__call__, []

        async def reload_once(self, *args):
            result = await bind(self, *args)
            if args[0] == 'eval':
                seen.append(args)
                if len(seen) == 2:  # The chord is confirmed; its variants are being bound.
                    desktop.bindings.clear()
                    daemon.emergency.wake.set()
            return result
        try:
            await until_ready(daemon, session)
            assert daemon.emergency.interval == 60  # The timer is no help here.
            monkeypatch.setattr(Compositor, '__call__', reload_once)
            desktop.bindings.clear()
            daemon.emergency.wake.set()
            await until(lambda: len(seen) > 2 and desktop.base() and daemon.coordinator.emergency_ready)
            writer.send(PRESS)
            await until(lambda: keys(session) == [1])
            assert desktop.base()
        finally:
            watch.cancel()
            writer.close()
            session.stop_requested.set()
            await asyncio.gather(watch, daemon.supervisor.tasks[MODELS[0]], return_exceptions=True)
    asyncio.run(check())


def test_a_keymap_lost_during_a_check_is_noticed_at_once():
    async def check():
        keymap = KeyboardMap('gillete-virtual-input-' + 'a' * 32, 'test')
        checks, lost = [], False

        async def verify():
            checks.append(gone := lost)
            await asyncio.sleep(.02)
            if gone:
                raise KeyboardLost('gone')
        keymap.verify = verify
        wake = asyncio.Event()
        watch = asyncio.create_task(keymap.watch(wake, lambda: True, interval=60))
        wake.set()
        await until(lambda: checks)
        lost = True
        wake.set()
        started = time.monotonic()
        with pytest.raises(KeyboardLost):
            await watch
        assert time.monotonic() - started < 15 and checks == [False, True]
    asyncio.run(check())


@pytest.mark.parametrize('asleep', [False, True])
def test_the_keymap_of_a_sleeping_mouse_is_checked_only_on_a_notice(asleep):
    async def check():
        keymap = KeyboardMap('gillete-virtual-input-' + 'a' * 32, 'test')
        checks = []

        async def verify():
            checks.append(1)
        keymap.verify = verify
        wake = asyncio.Event()
        watch = asyncio.create_task(keymap.watch(wake, lambda: asleep, interval=.001))
        await asyncio.sleep(.05)
        assert bool(checks) != asleep
        before = len(checks)
        wake.set()
        await until(lambda: len(checks) > before)
        watch.cancel()
        await asyncio.gather(watch, return_exceptions=True)
    asyncio.run(check())


def test_each_mouse_gets_its_own_keymap_notice(tmp_path):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        for model in MODELS:
            daemon.supervisor.sessions[model] = FakeSession()
        present(daemon.focus.on_keymap_event)()
        notices = [session.keymap_wake for session in daemon.supervisor.sessions.values()]
        assert notices[0] is not notices[1]
        assert [await woken(wake, .01) for wake in notices] == [True, True]
    asyncio.run(check())


@pytest.mark.parametrize('found_by', ['an Enable', 'a session', 'a reload'])
def test_a_stop_chord_that_could_not_be_confirmed_is_tried_again_soon(tmp_path, found_by):
    """Until it is bound, no mouse may type. The other mouse must not stay silent until the next sweep."""
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        guard, working = daemon.emergency, []

        class Shortcut:
            async def install(self):
                if not working:
                    raise RuntimeError('Hyprland did not answer in time')

            async def verify(self):
                return bool(working)
        shortcut: Any = Shortcut()
        guard.shortcut, guard.retry = shortcut, .01
        daemon.supervisor.sessions[MODELS[0]] = FakeSession(ready=True)
        watch = asyncio.create_task(guard.watch(daemon.shutdown))
        await asyncio.sleep(.02)
        if found_by == 'a reload':
            await guard.recheck()
        else:
            with pytest.raises(RuntimeError):
                await (guard.install() if found_by == 'an Enable' else guard.check())
        assert not daemon.coordinator.emergency_ready
        working.append(True)
        await until(lambda: daemon.coordinator.emergency_ready)
        assert not guard.error
        daemon.shutdown.set()
        await asyncio.wait_for(watch, 15)
    asyncio.run(check())


def test_no_press_is_taken_over_after_hyprland_was_lost_until_the_stop_chord_was_looked_for(tmp_path, monkeypatch):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        session, writer, _ = running_session(monkeypatch, daemon, tmp_path)
        desktop = compositor(daemon, tmp_path)
        watch = asyncio.create_task(daemon.emergency.watch(daemon.shutdown))
        try:
            await until_ready(daemon, session)
            present(daemon.focus.on_lost)()  # It crashed, and the one that is started next knows no chord.
            assert not daemon.coordinator.emergency_ready
            desktop.bindings.clear()
            desktop.hold = asyncio.Event()
            writer.send(PRESS)
            writer.send(RELEASE)
            await asyncio.sleep(.05)
            assert keys(session) == [] and not session.stop_requested.is_set()
            desktop.hold.set()
            await until(lambda: daemon.coordinator.emergency_ready)
            assert desktop.base()
            writer.send(PRESS)
            await until(lambda: keys(session) == [1])
        finally:
            watch.cancel()
            writer.close()
            session.stop_requested.set()
            await asyncio.gather(watch, daemon.supervisor.tasks[MODELS[0]], return_exceptions=True)
    asyncio.run(check())


def test_a_lost_hyprland_does_not_shorten_the_pause_before_the_stop_chord_is_tried_again(tmp_path):
    daemon = Daemon(keys_store(tmp_path))
    daemon.coordinator.emergency_ready = True
    present(daemon.focus.on_lost)()
    assert daemon.emergency.wake.is_set() and not daemon.coordinator.emergency_ready
    daemon.emergency.wake.clear()
    present(daemon.focus.on_lost)()  # Once a second for as long as it is away.
    assert not daemon.emergency.wake.is_set()


def test_a_stop_chord_that_stays_away_is_not_asked_for_without_a_pause(tmp_path):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        asked = []

        class Shortcut:
            async def install(self):
                asked.append(1)
                raise RuntimeError('Hyprland did not answer in time')

            async def verify(self):
                return False
        shortcut: Any = Shortcut()
        daemon.emergency.shortcut, daemon.emergency.retry = shortcut, .05
        daemon.supervisor.sessions[MODELS[0]] = FakeSession(ready=True)
        watch = asyncio.create_task(daemon.emergency.watch(daemon.shutdown))
        await daemon.emergency.recheck()
        await asyncio.sleep(.12)
        assert len(asked) <= 4  # The recheck, then at 0, 50 and 150 ms.
        daemon.shutdown.set()
        await asyncio.wait_for(watch, 15)
    asyncio.run(check())
