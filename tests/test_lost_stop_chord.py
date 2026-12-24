"""The stop chord is lost while mice are taken over, and does not come back.

A press is only taken with a way to stop what it starts. So a mouse whose chord
is gone for good must be given back: its clicks would wait for ever.
"""

import asyncio
from contextlib import asynccontextmanager
import logging

import pytest

from gillete.model import MODELS
from gillete.service import Daemon
from gillete.stop_shortcut import StopShortcut
from service_helpers import compositor, fake_mouse, keys, keys_store, PRESS, RELEASE, until


V2 = MODELS[0]
FOREIGN = {'key': 'Pause', 'modmask': StopShortcut.parse('Ctrl+Alt+Pause').mask, 'dispatcher': 'exec', 'arg': 'user action'}


@asynccontextmanager
async def remapped_mouse(monkeypatch, tmp_path):
    """The service with its supervisor and its watch over the chord, and one mouse that is ready."""
    daemon = Daemon(keys_store(tmp_path))
    daemon.coordinator.available = daemon.sleep.ready = True
    daemon.emergency.retry = .01
    toasts = []

    def show(summary, body, **options):
        toasts.append((summary, body, options['urgency']))
        return 1
    daemon.notifier._sender = show
    mouse = fake_mouse(monkeypatch, daemon, tmp_path)
    daemon.session_factory = mouse.factory
    monkeypatch.setattr('gillete.supervisor.discover', lambda: [mouse.device])
    daemon.supervisor.requested.add(V2)
    jobs = [asyncio.create_task(job) for job in (daemon.supervisor.run(), daemon.emergency.watch(daemon.shutdown))]
    try:
        await until(lambda: mouse.made and mouse.made[-1][0].ready)
        yield daemon, mouse, compositor(daemon, tmp_path), toasts
    finally:
        daemon.stop()
        await asyncio.wait_for(asyncio.gather(*jobs), 15)
        tasks = tuple(daemon.supervisor.tasks.values())
        daemon.supervisor.close()
        await asyncio.wait_for(asyncio.gather(*tasks), 15)
        await daemon.notifier.close()
        for _, writer in mouse.made:
            writer.close()


def test_a_chord_that_another_program_took_gives_the_mice_back_for_good(monkeypatch, tmp_path, caplog):
    async def check():
        async with remapped_mouse(monkeypatch, tmp_path) as (daemon, mouse, desktop, toasts):
            session, writer = mouse.made[0]
            writer.send(PRESS)
            await until(lambda: keys(session) == [1])
            desktop.bindings.append(FOREIGN)
            daemon.emergency.wake.set()
            await until(lambda: V2 not in daemon.supervisor.sessions)
            assert keys(session) == [1, 0] and not session.lease.owed
            state = daemon.status()
            assert not state['devices'][V2]['requested'] and state['emergency_shortcut'] is None
            assert state['devices'][V2]['error'].startswith('Ctrl+Alt+Pause is already bound in Hyprland')
            await until(lambda: toasts)
            await asyncio.sleep(.05)
            assert len(mouse.made) == 1 and FOREIGN in desktop.bindings
            (summary, body, urgency), = toasts
            assert 'software control stopped' in summary and 'already bound' in body and urgency == 2
    with caplog.at_level(logging.WARNING, 'gillete'):
        asyncio.run(check())
    assert caplog.text.count('The emergency shortcut is not bound: Ctrl+Alt+Pause is already bound') == 1


def test_a_chord_that_hyprland_keeps_refusing_gives_the_mice_back_until_it_is_bound(monkeypatch, tmp_path, caplog):
    async def check():
        async with remapped_mouse(monkeypatch, tmp_path) as (daemon, mouse, desktop, toasts):
            first, _writer = mouse.made[0]
            desktop.bindings.clear()
            desktop.fail = RuntimeError('Hyprland did not answer in time')
            daemon.emergency.wake.set()
            await until(lambda: first.error and V2 not in daemon.supervisor.sessions)
            assert not first.lease.owed and first.retryable
            state = daemon.status()['devices'][V2]
            assert state['requested'] and state['error'] == ('Emergency shortcut is not installed: '
                                                             'Hyprland did not answer in time')
            mouse.reached.clear()
            for tries in (2, 3):  # Tried again, without taking the mouse away each time.
                daemon.supervisor.retry_now(V2)
                await until(lambda tries=tries: len(mouse.made) >= tries and V2 not in daemon.supervisor.sessions)
            assert not mouse.reached.is_set()
            (summary, body, urgency), = toasts
            assert summary == 'Gillete: software control paused' and urgency == 2
            assert 'did not answer in time. The mice work without Gillete' in body
            desktop.fail = None
            daemon.supervisor.retry_now(V2)
            await until(lambda: mouse.made[-1][0].ready)
            assert desktop.base() and not daemon.status()['emergency_error']
            mouse.made[-1][1].send(PRESS)
            await until(lambda: keys(mouse.made[-1][0]) == [1])
    with caplog.at_level(logging.INFO, 'gillete.emergency_guard'):
        asyncio.run(check())
    assert [record.getMessage() for record in caplog.records if record.name == 'gillete.emergency_guard'] == [
        'The emergency shortcut is not bound: Hyprland did not answer in time', 'The emergency shortcut is bound again']


def test_a_chord_that_is_back_after_two_failures_costs_only_the_presses_in_between(monkeypatch, tmp_path):
    async def check():
        async with remapped_mouse(monkeypatch, tmp_path) as (daemon, mouse, desktop, toasts):
            session, writer = mouse.made[0]
            daemon.emergency.retry = .1
            desktop.bindings.clear()
            desktop.fail = RuntimeError('Hyprland is reloading')
            before = len(desktop.calls)
            daemon.emergency.wake.set()
            await until(lambda: len(desktop.calls) == before + 2)
            writer.send(PRESS)
            writer.send(RELEASE)
            desktop.fail = None
            await until(lambda: daemon.coordinator.emergency_ready)
            writer.send(PRESS)
            await until(lambda: keys(session) == [1])
            assert len(mouse.made) == 1 and session.ready and not toasts
    asyncio.run(check())


@pytest.mark.parametrize('failing', ['collision', 'timeout'])
def test_a_mouse_that_is_still_starting_is_left_to_its_own_check(monkeypatch, tmp_path, failing):
    from gillete.emergency import BindCollision
    from session_helpers import FakeSession
    daemon = Daemon(keys_store(tmp_path))
    said = []
    daemon.emergency.on_given_back = said.append
    starting = daemon.supervisor.sessions[V2] = FakeSession()
    error = BindCollision('taken') if failing == 'collision' else TimeoutError()
    for failures in range(1, 6):
        daemon.emergency.give_back(error, failures)
    assert not starting.stop_requested.is_set() and not said
