"""Which mice are looked for and how often, and what an Enable does while a failure is being judged."""

import asyncio
import errno
import threading
import time
from types import SimpleNamespace

import pytest

from gillete import device_session, driver_mode, supervisor as supervisor_module
from gillete.model import MODELS
from gillete.service import Daemon
from service_helpers import fake_mouse, keys_store, until
from session_helpers import FakeSession, idle_mouse


V2, V3 = MODELS


def finished_session(supervisor, model):
    """A mouse whose session ended because it lost access to its nodes: only logind can say why."""
    async def ended():
        return None
    supervisor.requested.add(model)
    supervisor.sessions[model] = FakeSession(idle_mouse(model), error='No access', retryable=False, seat_sensitive=True)
    supervisor.tasks[model] = asyncio.create_task(ended())


@pytest.mark.parametrize('enabled', MODELS)
def test_an_enable_while_a_failure_is_judged_is_neither_lost_nor_fatal(tmp_path, monkeypatch, enabled):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        supervisor = daemon.supervisor
        monkeypatch.setattr(supervisor_module, 'discover', list)
        for model in MODELS:
            finished_session(supervisor, model)
        await asyncio.sleep(0)
        asked, answer = asyncio.Event(), asyncio.Event()

        async def interrupted():
            asked.set()
            await answer.wait()
            return False
        monkeypatch.setattr(daemon.seat, 'interrupted', interrupted)
        step = asyncio.create_task(supervisor.step())
        await asyncio.wait_for(asked.wait(), 15)
        enable = asyncio.create_task(supervisor.request(enabled))
        await asyncio.sleep(0)
        answer.set()
        await asyncio.wait_for(asyncio.gather(step, enable), 15)
        assert supervisor.requested == {enabled}
        assert not supervisor.sessions and not supervisor.tasks and 'No access' not in supervisor.errors.get(enabled, '')
        assert next(error for model, error in supervisor.errors.items() if model != enabled) == 'No access'
    asyncio.run(check())


def test_an_unplugged_mouse_is_looked_for_when_something_is_plugged_in(tmp_path, monkeypatch):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        supervisor, plugged, sweeps = daemon.supervisor, [], []
        monkeypatch.setattr(supervisor_module, 'discover', lambda: sweeps.append(len(plugged)) or list(plugged))
        monkeypatch.setattr(supervisor_module, 'SUPERVISE_ACTIVE_SECONDS', .01)
        monkeypatch.setattr(supervisor.hotplug, 'start', lambda: True)
        monkeypatch.setattr(supervisor.hotplug, 'sock', SimpleNamespace(close=lambda: None, fileno=lambda: -1))
        daemon.sleep.ready = daemon.coordinator.available = True
        started = []
        monkeypatch.setattr(supervisor, 'start', lambda model, device: started.append(device))
        supervisor.requested.add(V3)
        run = asyncio.create_task(supervisor.run())
        await until(lambda: supervisor.errors.get(V3) == 'Mouse not connected')
        assert supervisor.idle()
        await asyncio.sleep(.1)
        assert len(sweeps) == 1  # No sweeps while nothing changes.
        plugged += [idle_mouse(V3), idle_mouse(V3, product_id=0xE7, usb_path='1-2')]  # Its receiver and its cable.
        supervisor.hotplug.on_change()
        await until(lambda: supervisor.errors.get(V3) == 'Connect exactly one transport for this mouse')
        assert supervisor.idle()
        await asyncio.sleep(.1)
        assert len(sweeps) == 2
        plugged.pop()
        supervisor.hotplug.on_change()
        await until(lambda: started)
        assert not supervisor.idle()
        supervisor.shutdown.set()
        await asyncio.wait_for(run, 15)
        supervisor.hotplug.sock = None  # Without notices, timed sweeps have to find it.
        supervisor.absent.add(V3)
        assert not supervisor.idle()
    asyncio.run(check())


def test_a_mouse_that_becomes_ready_during_a_pass_is_seen_by_the_next_one_soon(tmp_path, monkeypatch):
    """Its old error stayed in the status for up to a minute, and a failure in that minute was waited out as a repeated one."""
    async def check():
        supervisor, looking, answer = Daemon(keys_store(tmp_path)).supervisor, threading.Event(), threading.Event()

        def look():
            looking.set()
            assert answer.wait(15)
            return [idle_mouse(V3)]
        monkeypatch.setattr(supervisor_module, 'discover', look)
        monkeypatch.setattr(supervisor.hotplug, 'sock', SimpleNamespace(close=lambda: None, fileno=lambda: -1))
        supervisor.coordinator.available = True
        session = supervisor.sessions[V3] = FakeSession(idle_mouse(V3))
        supervisor.requested.add(V3)
        supervisor.errors[V3], supervisor.retries[V3].count = 'Mouse asleep', 5
        supervisor.tasks[V3] = asyncio.create_task(session.stop_requested.wait())
        step = asyncio.create_task(supervisor.step())
        await until(looking.is_set)
        session.ready = True
        answer.set()
        await asyncio.wait_for(step, 15)
        assert supervisor.errors[V3] == 'Mouse asleep' and not supervisor.idle()
        await supervisor.step()
        assert V3 not in supervisor.errors and supervisor.retries[V3].count == 0 and supervisor.idle()
        session.stop_requested.set()
        await supervisor.tasks[V3]
        supervisor.hotplug.sock = None
    asyncio.run(check())


@pytest.mark.parametrize('retryable', [False, True])
def test_giving_up_on_a_mouse_is_a_warning_and_a_notification(tmp_path, monkeypatch, caplog, retryable):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        told = []
        monkeypatch.setattr(daemon.notifier, 'notify_dropped', lambda *what: told.append(what))
        finished_session(daemon.supervisor, V3)
        daemon.supervisor.sessions[V3].retryable = retryable
        daemon.supervisor.sessions[V3].seat_sensitive = False
        await asyncio.sleep(0)
        with caplog.at_level('INFO'):
            await daemon.supervisor.collect(V3, daemon.supervisor.tasks[V3])
        warned = [record.message for record in caplog.records if record.levelname == 'WARNING']
        assert (told, warned) == (([], []) if retryable else ([(V3, 'No access')], [f'{V3}: session dropped: No access']))
    asyncio.run(check())


@pytest.mark.parametrize('retryable', [True, False])
def test_a_disable_while_a_failure_is_judged_is_not_reported_as_giving_up(tmp_path, retryable):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        supervisor, told, judging, answer = daemon.supervisor, [], asyncio.Event(), asyncio.Event()

        async def wait(*_):
            judging.set()
            await answer.wait()
            return False
        supervisor.on_dropped = lambda *what: told.append(what)
        supervisor.restore_shortcut, supervisor.seat.interrupted = wait, wait
        finished_session(supervisor, V2)
        supervisor.sessions[V2].retryable = retryable
        supervisor.sessions[V2].retry_reason = 'keymap' if retryable else ''
        await asyncio.sleep(0)
        collected = asyncio.create_task(supervisor.collect(V2, supervisor.tasks[V2]))
        await judging.wait()
        await daemon.disable(V2)
        answer.set()
        await collected
        # What a permanent failure says about the mouse still matters; a retry that is no longer wanted does not.
        assert not told and supervisor.errors == ({} if retryable else {V2: 'No access'})
    asyncio.run(check())


@pytest.mark.parametrize('waits_for', ['the mouse', 'another try', 'the start of the service'])
def test_a_disabled_mouse_no_longer_says_what_it_was_waiting_for(tmp_path, monkeypatch, waits_for):
    """“Mouse not connected” stayed on a mouse that nobody wants any more."""
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = daemon.sleep.ready = True
        supervisor = daemon.supervisor
        monkeypatch.setattr(supervisor_module, 'discover', list)
        if waits_for == 'the start of the service':
            daemon.startup.pending.add(V2)
            daemon.startup.failed(V2, TimeoutError('No answer'))
        else:
            supervisor.requested.add(V2)
            if waits_for == 'another try':
                finished_session(supervisor, V2)
                supervisor.sessions[V2].retryable = True
                supervisor.restore_shortcut = lambda: asyncio.sleep(0)
                supervisor.seat.interrupted = lambda: asyncio.sleep(0, False)
                await asyncio.sleep(0)
                await supervisor.collect(V2, supervisor.tasks[V2])
            else:
                await supervisor.step()
        supervisor.errors[V3] = 'Another mouse'
        assert daemon.status()['devices'][V2]['error']
        state = await daemon.command({'command': 'disable', 'model': V2})
        assert not state['devices'][V2]['error'] and state['devices'][V3]['error'] == 'Another mouse'
        # Why a mouse was given up is still worth reading after a Disable.
        await daemon.command({'command': 'disable', 'model': V3})
        assert daemon.status()['devices'][V3]['error'] == 'Another mouse'
    asyncio.run(check())


def test_a_full_disk_leaves_the_mouse_alone_until_there_is_room_for_its_journal(tmp_path, monkeypatch):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = daemon.sleep.ready = True
        mouse, supervisor = fake_mouse(monkeypatch, daemon, tmp_path), daemon.supervisor
        monkeypatch.setattr(supervisor_module, 'discover', lambda: [mouse.device])
        supervisor.create_session = lambda _model, _device: mouse.make()[0]
        write, full = driver_mode.durable_json, True

        def journal(path, document):
            if full:
                raise OSError(errno.ENOSPC, 'No space left on device')
            return write(path, document)
        monkeypatch.setattr(driver_mode, 'durable_json', journal)
        supervisor.requested.add(V2)
        await supervisor.step()
        await until(lambda: supervisor.tasks[V2].done())
        await supervisor.step()
        assert supervisor.requested == {V2} and supervisor.errors[V2].startswith('The disk is full.')
        assert 'recovery retained' not in supervisor.errors[V2].lower()
        full = False
        supervisor.retry_now(V2)
        await supervisor.step()
        await until(lambda: supervisor.sessions[V2].ready)
        supervisor.stop_all()
        await supervisor.tasks[V2]
        for _session, writer in mouse.made:
            writer.close()
    asyncio.run(check())


def test_a_read_that_a_suspend_interrupts_is_not_kept_for_after_it(tmp_path, monkeypatch):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = daemon.sleep.ready = True
        mouse, supervisor = fake_mouse(monkeypatch, daemon, tmp_path), daemon.supervisor
        monkeypatch.setattr(supervisor_module, 'discover', lambda: [mouse.device])
        supervisor.create_session = lambda _model, _device: mouse.make()[0]
        inspect, reading, finish = device_session.inspect, threading.Event(), threading.Event()

        def slow(device):
            reading.set()
            finish.wait(15)
            return inspect(device)
        monkeypatch.setattr(device_session, 'inspect', slow)
        supervisor.requested.add(V2)
        await supervisor.step()
        await until(reading.is_set)
        suspending = asyncio.create_task(daemon.suspended())
        await until(lambda: supervisor.sessions[V2].stop_requested.is_set())
        finish.set()
        await suspending
        assert supervisor.tasks[V2].done() and not supervisor.snapshots
        for _session, writer in mouse.made:
            writer.close()
    asyncio.run(check())


def test_enabling_again_forgets_everything_but_the_keymap_failures(tmp_path):
    """A keyboard map that keeps failing would otherwise be tried for ever by a mouse that is switched off and on."""
    supervisor = Daemon(keys_store(tmp_path)).supervisor
    assert [supervisor.keymap_retry_exhausted(V2) for _ in range(supervisor_module.KEYMAP_RETRY_LIMIT - 1)][-1] is False
    supervisor.retries[V2].woken_failures = 4
    supervisor.forget_outage(V2)
    assert supervisor.retries[V2].woken_failures == 0
    assert supervisor.keymap_retry_exhausted(V2) is True


def test_enabling_a_mouse_does_not_wait_out_the_pause_after_earlier_failures(tmp_path):
    async def check():
        supervisor = Daemon(keys_store(tmp_path)).supervisor
        supervisor.retries[V2].count, supervisor.retries[V2].at = 9, time.monotonic() + 600
        assert not supervisor.due(V2)
        await supervisor.request(V2)
        assert supervisor.due(V2) and supervisor.retries[V2].count == 0
    asyncio.run(check())


def test_every_mouse_is_given_back_when_hyprland_cannot_be_followed(tmp_path, monkeypatch):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        supervisor, daemon.sleep.ready, daemon.coordinator.available = daemon.supervisor, True, True
        monkeypatch.setattr(supervisor_module, 'discover', list)
        mouse = fake_mouse(monkeypatch, daemon, tmp_path)
        session, writer = mouse.make()
        supervisor.requested.add(V2)
        supervisor.sessions[V2], supervisor.tasks[V2] = session, asyncio.create_task(session.run())
        await until(lambda: session.ready)
        await supervisor.step()
        assert not session.stop_requested.is_set()
        daemon.coordinator.available = False
        await supervisor.step()
        assert session.stop_requested.is_set() and V2 in supervisor.requested
        await asyncio.wait_for(supervisor.tasks[V2], 15)
        writer.close()
    asyncio.run(check())


def plugged_in(daemon, monkeypatch, tmp_path):
    """A mouse whose one node cannot be opened yet, a clock to move, and what its sessions were told."""
    daemon.coordinator.available = daemon.sleep.ready = True
    supervisor, clock, told = daemon.supervisor, [100.0], []
    node = {'kind': 'hidraw', 'number': '00', 'path': '/dev/hidraw77', 'readable': False, 'writable': False}
    mouse = fake_mouse(monkeypatch, daemon, tmp_path)
    mouse.device.interfaces.append(node)
    supervisor.arrivals.clock = lambda: clock[0]
    supervisor.on_dropped = lambda *what: told.append(what)
    supervisor.create_session = lambda _model, _device: mouse.make()[0]
    monkeypatch.setattr(supervisor_module, 'discover', lambda: [mouse.device])
    supervisor.requested.add(V2)
    return supervisor, mouse, node, clock, told


@pytest.mark.parametrize('missing', ['hidraw', 'input'])
def test_a_new_mouse_is_not_opened_before_all_its_nodes_are_there(tmp_path, monkeypatch, missing):
    """The kernel tells of the USB device before its drivers have made the nodes; the first try cost five seconds."""
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        supervisor, mouse, node, clock, _told = plugged_in(daemon, monkeypatch, tmp_path)
        node.update(readable=True, writable=True)
        mouse.device.missing = (missing,)
        await supervisor.step()
        assert not mouse.made and daemon.status()['devices'][V2]['error'] == 'Waiting for access to the mouse'
        assert not supervisor.idle()  # It looks again soon, whether or not the kernel says more.
        mouse.device.missing = ()
        await supervisor.step()
        assert len(mouse.made) == 1
        supervisor.stop_all()
        await asyncio.gather(*supervisor.tasks.values())
        # A mouse that has been there for long and lacks a node is not waited for in silence.
        mouse.device.missing = (missing,)
        clock[0] += 60
        assert not supervisor.arrivals.opening(mouse.device)
    asyncio.run(check())


def test_a_mouse_that_waits_for_hyprland_says_so_until_it_is_ready(tmp_path, monkeypatch):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        supervisor, mouse, node, _clock, _told = plugged_in(daemon, monkeypatch, tmp_path)
        node.update(readable=True, writable=True)
        daemon.coordinator.available = False
        await supervisor.step()
        assert not mouse.made and daemon.status()['devices'][V2]['error'] == 'Waiting for Hyprland'
        daemon.coordinator.available = True
        await supervisor.step()
        await until(lambda: supervisor.sessions[V2].ready)
        await supervisor.step()
        assert not daemon.status()['devices'][V2]['error']
        supervisor.stop_all()
        await supervisor.tasks[V2]
        mouse.made[0][1].close()
    asyncio.run(check())


def denied(*_):
    raise PermissionError(errno.EACCES, 'Permission denied', '/dev/hidraw77')


def test_a_mouse_is_not_opened_until_udev_has_given_access_to_it(tmp_path, monkeypatch):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        supervisor, mouse, node, clock, told = plugged_in(daemon, monkeypatch, tmp_path)
        recovered = []

        async def recover(devices):
            recovered.append(list(devices))
        monkeypatch.setattr(supervisor.modes, 'recover', recover)
        monkeypatch.setattr(supervisor.hotplug, 'sock', SimpleNamespace(close=lambda: None, fileno=lambda: -1))
        await supervisor.step()
        assert not mouse.made and supervisor.errors[V2] == 'Waiting for access to the mouse'
        assert recovered == [[]]  # Nor by the check for a mouse a crash left in driver mode.
        supervisor.requested.clear()
        assert not supervisor.idle()  # No notice comes when udev is done.
        supervisor.requested.add(V2)
        clock[0] += 1
        node.update(readable=True, writable=True)
        await supervisor.step()
        await until(lambda: supervisor.sessions[V2].ready)
        await supervisor.step()
        assert recovered[-1] == [mouse.device] and V2 not in supervisor.errors and not told
        supervisor.stop_all()
        await supervisor.tasks[V2]
        mouse.made[0][1].close()
        monkeypatch.undo()
    asyncio.run(check())


def test_access_that_never_comes_is_reported(tmp_path, monkeypatch):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        supervisor, mouse, _node, clock, told = plugged_in(daemon, monkeypatch, tmp_path)
        monkeypatch.setattr(device_session, 'inspect', denied)
        await supervisor.step()
        clock[0] += 60
        await supervisor.step()
        await until(lambda: supervisor.finished(V2))
        await supervisor.step()
        assert V2 not in supervisor.requested and told == [(V2, "[Errno 13] Permission denied: '/dev/hidraw77'")]
        mouse.made[0][1].close()
    asyncio.run(check())


@pytest.mark.parametrize('seconds, kept', [(1, True), (60, False)])
def test_a_node_that_opens_later_than_the_others_only_delays_a_new_mouse(tmp_path, monkeypatch, seconds, kept):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        supervisor, mouse, node, clock, told = plugged_in(daemon, monkeypatch, tmp_path)
        node.update(readable=True, writable=True)
        monkeypatch.setattr(device_session, 'inspect', denied)
        supervisor.arrivals.update([mouse.device])
        clock[0] += seconds
        await supervisor.step()
        await until(lambda: supervisor.finished(V2))
        await supervisor.step()
        assert (V2 in supervisor.requested, bool(told)) == (kept, not kept)
        mouse.made[0][1].close()
    asyncio.run(check())


def test_a_disk_that_is_full_when_a_mouse_is_given_back_does_not_give_the_mouse_up(tmp_path, monkeypatch):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        supervisor, mouse, node, _clock, told = plugged_in(daemon, monkeypatch, tmp_path)
        node.update(readable=True, writable=True)
        write, full = driver_mode.durable_json, False

        def journal(path, document):
            if full:
                raise OSError(errno.ENOSPC, 'No space left on device')
            return write(path, document)
        monkeypatch.setattr(driver_mode, 'durable_json', journal)

        async def ended():
            await until(lambda: supervisor.finished(V2))
            await supervisor.step()
            supervisor.retry_now(V2)
        await supervisor.step()
        await until(lambda: supervisor.sessions[V2].ready)
        full = True
        await daemon.sleep.suspend()
        await ended()
        assert 'back in normal mode' in supervisor.errors[V2]
        daemon.sleep.suspended = False
        await supervisor.step()  # Still full: the journal that is left cannot be finished either.
        await ended()
        assert supervisor.requested == {V2} and not told
        full = False
        await supervisor.step()
        await until(lambda: supervisor.sessions[V2].ready)
        supervisor.stop_all()
        await supervisor.tasks[V2]
        for _session, writer in mouse.made:
            writer.close()
    asyncio.run(check())
