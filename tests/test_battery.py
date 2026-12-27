"""No status client talks to a mouse, and a stale level is never a current one."""

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any

import pytest

from gillete import battery, cli, control_client, device_session, service
from gillete.model import MODELS
from gillete.protocol import Command, DeviceStatusError, ProtocolError
from gillete.wired_routes import validate_query
from service_helpers import cache_session, CachedMouse, fake_mouse, finish, keys_store, MOTION, two_inputs, until, until_ready

V2, V3 = MODELS


@pytest.mark.parametrize('raw,expected', [(0, 0), (51, 20), (125, 49), (156, 61), (255, 100)])
def test_same_scale_as_the_mouse_memory_read(raw, expected):
    assert battery.percentage(bytes((0, raw))) == expected


@pytest.mark.parametrize('reply', [b'', b'\x80', bytes(3), DeviceStatusError(4), OSError('gone')])
def test_missing_or_malformed_reports_are_not_empty_batteries(reply):
    def execute(command):
        assert command == Command(7, 0x80, bytes(2))
        if isinstance(reply, Exception):
            raise reply
        return reply
    assert battery.read_percent(SimpleNamespace(execute=execute)) is None


def test_wired_battery_query_accepts_only_the_read_shape():
    validate_query(battery.BATTERY_QUERY)
    for command in (Command(7, 0, bytes(2)), Command(7, 0x80, bytes(1)),
                    Command(7, 0x80, b'\x01\0'), Command(7, 0x80, bytes(2), transaction=0x3F)):
        with pytest.raises(ProtocolError):
            validate_query(command)


def test_reconnect_does_not_reuse_a_level_from_the_binding_cache(monkeypatch):
    async def check():
        cache = {}
        monkeypatch.setattr(device_session, 'recover_leases', lambda *_: None)
        session, _ = cache_session(monkeypatch, CachedMouse(), cache)
        snapshot = SimpleNamespace(serial='test', bank=1, active=1, assigned=(1,), metadata={'battery': '007d'},
                                   settings={}, unread='')
        monkeypatch.setattr(device_session, 'inspect', lambda _: snapshot)
        await session.read_mouse()
        assert session.snapshot is snapshot and session.battery.percent == 49
        other, full = cache_session(monkeypatch, CachedMouse(), cache)
        await other.read_mouse()
        assert other.snapshot is snapshot and not full
        assert other.battery.status(time.monotonic()) is None
    asyncio.run(check())


def test_a_mouse_that_is_low_when_it_connects_is_reported(tmp_path, monkeypatch):
    """The first reading comes with the inspection, in a worker thread, where no toast could be sent."""
    async def check():
        daemon, shown = service.Daemon(keys_store(tmp_path)), []
        daemon.coordinator.available = True
        daemon.notifier._sender = lambda summary, body, **_: shown.append((summary, body)) or 1
        mouse = fake_mouse(monkeypatch, daemon, tmp_path)
        device_session.inspect(mouse.device).metadata['battery'] = '0026'
        daemon.session_factory = mouse.factory
        session = daemon.supervisor.sessions[V2] = daemon.create_session(V2, mouse.device)
        daemon.supervisor.tasks[V2] = asyncio.create_task(session.run())
        await until_ready(daemon, session)
        await until(lambda: shown)
        session.record_battery(14)
        await asyncio.gather(*daemon.notifier._tasks)
        assert shown == [('Naga V2 HyperSpeed battery low', '15% remaining')]
        session.stop_requested.set()
        await daemon.supervisor.tasks[V2]
        mouse.made[0][1].close()
    asyncio.run(check())


def test_periodic_read_needs_new_input_and_a_failed_read_leaves_remapping_running(tmp_path, monkeypatch):
    async def check():
        monkeypatch.setattr(battery, 'REFRESH_SECONDS', .04)
        daemon = service.Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        mouse = fake_mouse(monkeypatch, daemon, tmp_path)
        session, unused = mouse.make()
        unused.close()
        writers = two_inputs(monkeypatch, session)
        daemon.supervisor.sessions[V2] = session
        snapshot = device_session.inspect(mouse.device)
        snapshot.metadata['battery'] = '009c'
        io = device_session.transport(mouse.device)
        original = io.execute
        reads = []

        def execute(command):
            if command != battery.BATTERY_QUERY:
                return original(command)
            assert session.io_lock.locked()
            reads.append(command)
            if len(reads) == 1:
                raise DeviceStatusError(4)
            return bytes((0, 51))

        io.execute = execute
        daemon.supervisor.tasks[V2] = asyncio.create_task(session.run())
        try:
            await until_ready(daemon, session)
            for _ in range(10):
                assert daemon.status()['devices'][V2]['battery']['percent'] == 61
            await asyncio.sleep(.12)
            assert not reads
            writers['00'].send(MOTION)
            await until(lambda: session.battery.failed)
            old = daemon.status()['devices'][V2]['battery']
            assert old['percent'] == 61 and old['stale']
            assert session.ready and not session.action_error
            await asyncio.sleep(.12)
            assert len(reads) == 1
            writers['00'].send(MOTION)
            await until(lambda: session.battery.percent == 20)
            assert not session.battery.failed and len(reads) == 2
        finally:
            await finish(daemon, session, writers)
        assert not session.error and daemon.status()['devices'][V2]['battery'] is None
    asyncio.run(check())


@pytest.mark.parametrize('state', ['sleeping', 'waking', 'a command waits', 'a command runs'])
def test_no_level_is_asked_for_while_the_mouse_sleeps_wakes_or_has_a_command(tmp_path, monkeypatch, state):
    async def check():
        daemon = service.Daemon(keys_store(tmp_path))
        session, unused = fake_mouse(monkeypatch, daemon, tmp_path).make()
        unused.close()
        asked = []

        async def ask(call, *_args):
            asked.append(call)
            await asyncio.Future()  # Once is enough.
        session.hardware_call = ask
        pause = asyncio.sleep
        monkeypatch.setattr(battery, 'asyncio', SimpleNamespace(sleep=lambda _seconds: pause(0)))
        mode = SimpleNamespace(sleeping=state == 'sleeping', waking=state == 'waking')
        session.mode = mode
        if state == 'a command waits':
            session.control_queue.put_nowait('dpi')
        elif state == 'a command runs':
            await session.io_lock.acquire()
        used: Any = SimpleNamespace(clear=lambda: None, wait=lambda: pause(0))  # The mouse is in use all the time.
        watching = asyncio.create_task(battery.watch(session, used))
        for _ in range(20):
            await pause(0)
        assert session.busy and not asked
        mode.sleeping = mode.waking = False
        if state == 'a command waits':
            session.control_queue.get_nowait()
        elif state == 'a command runs':
            session.io_lock.release()
        await until(lambda: asked)
        assert asked == [battery.read_percent]
        watching.cancel()
    asyncio.run(check())


def test_expired_and_inactive_readings_are_not_shown_as_fresh():
    level = battery.Battery()
    level.record(0, 20)
    state = {'active': True, 'battery': level.status(20)}
    live = battery.view(V2, state)
    assert live.label == '0%' and live.low and 'AA' in live.detail
    assert 'USB-C' in battery.view(V3, state).detail
    plugged = battery.view(V3, state | {'transport': {'product': 0xE7}})
    assert plugged.low and plugged.detail == 'Battery 0% · just now · USB connected'
    state['battery'] = level.status(20 + 2 * battery.REFRESH_SECONDS)
    stale = battery.view(V2, state)
    assert stale.label == '~0%' and '2 h ago' in stale.detail and 'replace' not in stale.detail
    state['active'] = False
    assert battery.view(V2, state).percent is None
    assert battery.view(V2, None).percent is None
    assert battery.view(V3, {'active': True}).percent is None


def test_refresh_cadence_is_60_min_normally_20_min_at_30_pct_10_min_when_low_and_5_min_when_wired():
    assert battery.refresh_interval(60) == 3600
    assert battery.refresh_interval(None) == 3600
    assert battery.refresh_interval(30) == 1200
    assert battery.refresh_interval(25) == 1200
    assert battery.refresh_interval(20) == 600
    assert battery.refresh_interval(5) == 600
    assert battery.refresh_interval(60, wired=True) == 300


def test_widget_command_only_exposes_battery_data(monkeypatch, capsys):
    async def request(command, **kwargs):
        assert command == 'status'
        return {'focus': {'title': 'private'}, 'devices': {
            V2: {'active': True, 'profile': 'private', 'battery': {'percent': 12, 'age_seconds': 45, 'stale': False}},
            V3: {'active': False, 'requested': True, 'error': 'private'}}}
    monkeypatch.setattr(control_client, 'request', request)
    assert cli.main(['battery', '--json']) == 0
    raw = capsys.readouterr().out
    levels = json.loads(raw)
    assert 'private' not in raw and set(levels) == set(MODELS)
    assert levels[V2]['label'] == '12%' and levels[V2]['low']
    assert levels[V3]['percent'] is None and 'Waiting' in levels[V3]['detail']
    assert cli.main(['battery']) == 0
    plain = capsys.readouterr().out
    assert 'Naga V2 HyperSpeed' in plain and '12%' in plain and 'Naga V3 Pro' in plain
