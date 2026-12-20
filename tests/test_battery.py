"""No status client talks to a mouse, and a stale level is never a current one."""

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from gillete import battery, cli, device_session, service
from gillete.model import MODELS
from gillete.protocol import Command, DeviceStatusError, ProtocolError
from gillete.wired_probe import validate_query
from test_service import fake_mouse, keys_store, until, until_ready
from test_wake_and_dpi import MOTION, cache_session, CachedMouse, finish, two_inputs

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
    cache = {}
    session, _ = cache_session(monkeypatch, CachedMouse(), cache)
    snapshot = SimpleNamespace(serial='test', bank=1, active=1, assigned=(1,), metadata={'battery': '007d'})
    monkeypatch.setattr(device_session, 'inspect', lambda _: snapshot)
    assert session.inspect_mouse() is snapshot and session.battery.percent == 49
    other, full = cache_session(monkeypatch, CachedMouse(), cache)
    assert other.inspect_mouse() is snapshot and not full
    assert other.battery.status(time.monotonic()) is None


def test_periodic_read_needs_new_input_and_a_failed_read_leaves_remapping_running(tmp_path, monkeypatch):
    async def check():
        monkeypatch.setattr(battery, 'REFRESH_SECONDS', .04)
        daemon = service.Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        mouse = fake_mouse(monkeypatch, daemon, tmp_path)
        session, unused = mouse.make()
        unused.close()
        writers = two_inputs(monkeypatch, session)
        daemon.sessions[V2] = session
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
        daemon.tasks[V2] = asyncio.create_task(session.run())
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


def test_expired_and_inactive_readings_are_not_shown_as_fresh():
    level = battery.Battery()
    level.record(0, 20)
    state = {'active': True, 'battery': level.status(20)}
    live = battery.view(V2, state)
    assert live.label == '0%' and live.low and 'AA' in live.detail
    assert 'USB-C' in battery.view(V3, state).detail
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
    monkeypatch.setattr(service, 'request', request)
    assert cli.main(['battery', '--json']) == 0
    raw = capsys.readouterr().out
    levels = json.loads(raw)
    assert 'private' not in raw and set(levels) == set(MODELS)
    assert levels[V2]['label'] == '12%' and levels[V2]['low']
    assert levels[V3]['percent'] is None and 'Waiting' in levels[V3]['detail']
    assert cli.main(['battery']) == 0
    plain = capsys.readouterr().out
    assert 'Naga V2 HyperSpeed' in plain and '12%' in plain and 'Naga V3 Pro' in plain
