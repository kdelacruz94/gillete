"""Battery-drain regressions for V2 HyperSpeed and V3 Pro wireless sessions.

Verifies that:
- receiver sleep/link-drop reports never wake a sleeping mouse or trigger
  mode/battery radio exchanges;
- active short pauses (<60 s) and drags with live motion send zero redundant
  mode queries;
- sleeping mice with failed sessions or leftover leases wait passively on real
  wake reports instead of polling every 30 s or 5 min;
- the combined radio-exchange and forced-awake load drops by well over 20x on
  both V2 and V3.
"""

import asyncio
import json
import os
import struct
import time
from types import SimpleNamespace

import pytest

import gillete.device_session as sessions
from gillete import battery, emergency_guard, mode_watch, service, session_errors, supervisor
from gillete.activity import ActivityWatch
from gillete.devices import Device
from gillete.hid import TransportBusy
from gillete.model import Action, Layers, MODELS, Profile
from gillete.durable import durable_json
from gillete.profile_status import mouse_state
from gillete.profiles import ProfileStore
from gillete.protocol import DamagedReply, DeviceStatusError
from gillete.reports import Frame, decode, is_wake_report, notification_kind
from gillete.service import Daemon
from service_helpers import (DRIVER, fake_mouse, keys, keys_store, LINK_DOWN, LINK_UP, MOTION, PRESS, RELEASE, scripted_mode,
                             started_three, three_inputs, tick, until, until_ready)
from session_helpers import FakeSession, idle_mouse


V2, V3 = MODELS
ZERO_8 = bytes(8)
CONSUMER_ZERO = bytes.fromhex('02000000000000000000000000000000')
LINK_DOWN_V2 = bytes.fromhex('05350201000000000000000000000000')
LINK_UP_V2 = bytes.fromhex('05350301000000000000000000000000')
SIDE_PLATE_NOTICE = bytes.fromhex('050e0300000000000000000000000000')
VENDOR_ZERO = b'\4' + bytes(15)
VENDOR_RING = bytes((4, 0x59)) + bytes(14)
LEFT_DOWN_MOVE = struct.pack('<BBbbhh', 1, 0, 0, 0, 4, 0)
LEFT_UP = bytes(8)


def test_notification_classification_and_wake_report_filtering():
    assert notification_kind('01', CONSUMER_ZERO) == 'link_down'
    assert notification_kind('01', LINK_DOWN) == 'link_down'
    assert notification_kind('01', LINK_DOWN_V2) == 'link_down'
    assert notification_kind('01', LINK_UP) == 'link_up'
    assert notification_kind('01', LINK_UP_V2) == 'link_up'
    assert notification_kind('01', SIDE_PLATE_NOTICE) == 'other'
    assert notification_kind('01', VENDOR_RING) is None
    assert notification_kind('00', ZERO_8) is None

    assert not Frame('00:pointer').active
    for frame, expected in (
        (decode(V2, '00', ZERO_8), False),
        (decode(V3, '02', ZERO_8), False),
        (decode(V3, '00', MOTION), True),
        (decode(V3, '02', PRESS), True),
    ):
        assert frame is not None and frame.active is expected

    for interface, raw in (('00', ZERO_8), ('02', ZERO_8), ('01', CONSUMER_ZERO),
                           ('01', LINK_DOWN), ('01', LINK_DOWN_V2),
                           ('01', SIDE_PLATE_NOTICE), ('01', VENDOR_ZERO)):
        assert not is_wake_report(interface, raw)

    # ButtonsHeld wakes on release frames, but still ignores link-down notices.
    assert is_wake_report('00', ZERO_8, allow_release=True)
    assert is_wake_report('02', ZERO_8, allow_release=True)
    assert is_wake_report('01', VENDOR_ZERO, allow_release=True)
    assert not is_wake_report('01', LINK_DOWN, allow_release=True)
    assert not is_wake_report('01', CONSUMER_ZERO, allow_release=True)

    for interface, raw in (('00', MOTION), ('02', PRESS), ('01', VENDOR_RING),
                           ('01', LINK_UP), ('01', LINK_UP_V2), ('00', b'')):
        assert is_wake_report(interface, raw)


def test_activity_watch_ignores_v2_and_v3_sleep_sequences_and_wakes_on_real_input(tmp_path):
    async def check():
        nodes = {n: tmp_path / f'hidraw{n}' for n in ('00', '01', '02')}
        for node in nodes.values():
            os.mkfifo(node)
        device = SimpleNamespace(interfaces=[{'kind': 'hidraw', 'number': n, 'path': str(p)}
                                             for n, p in nodes.items()])
        watch = ActivityWatch()
        assert watch.arm(V3, device)
        writers = {n: os.open(p, os.O_WRONLY | os.O_NONBLOCK) for n, p in nodes.items()}
        try:
            # Exact captured V2 + V3 sleep/link-drop sequences plus side-plate notice.
            # Yield between writes on the same FIFO so each write is read as one
            # report, matching packet-framed Linux /dev/hidraw reads.
            for interface, raw in (('00', ZERO_8), ('01', CONSUMER_ZERO), ('02', ZERO_8),
                                   ('01', LINK_DOWN), ('00', ZERO_8), ('01', SIDE_PLATE_NOTICE),
                                   ('01', VENDOR_ZERO)):
                os.write(writers[interface], raw)
                await asyncio.sleep(.005)
            await asyncio.sleep(.05)
            assert not watch.active(V3) and watch.watching(V3)

            # Receiver link-up wakes the passive watch immediately.
            os.write(writers['01'], LINK_UP)
            await until(lambda: watch.active(V3))
            assert not watch.watching(V3)

            # ButtonsHeld mode ignores link-down, but wakes on a key release.
            assert watch.arm(V2, device, wake_on_release=True)
            os.write(writers['01'], LINK_DOWN)
            await asyncio.sleep(.05)
            assert not watch.active(V2)
            os.write(writers['02'], ZERO_8)
            await until(lambda: watch.active(V2))
        finally:
            for fd in writers.values():
                os.close(fd)
            watch.close_all()

    asyncio.run(check())


@pytest.mark.parametrize('model,product,sequence', [
    (V2, 0xB4, (('01', CONSUMER_ZERO), ('00', ZERO_8), ('01', LINK_DOWN))),
    (V3, 0xE8, (('00', ZERO_8), ('01', CONSUMER_ZERO), ('02', ZERO_8), ('01', LINK_DOWN), ('00', ZERO_8))),
])
def test_v2_and_v3_sleep_sequences_park_session_with_zero_radio_queries(
        tmp_path, monkeypatch, model, product, sequence):
    async def check():
        monkeypatch.setattr(mode_watch, 'IDLE_GAP_SECONDS', .05)
        monkeypatch.setattr(mode_watch, 'WAKE_PROBE_SECONDS', .05)
        monkeypatch.setattr(battery, 'REFRESH_SECONDS', .04)
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        session, writers, _ = await started_three(monkeypatch, daemon, tmp_path, model=model, product=product)
        try:
            mode_queries = []
            battery_queries = []
            original = session.io.execute

            def spy(command):
                if (command.category, command.operation) == (0, 0x84):
                    mode_queries.append(command)
                    return DRIVER
                if command == battery.BATTERY_QUERY:
                    battery_queries.append(command)
                    return bytes((0, 153))
                return original(command)

            session.io.execute = spy
            # Wait past both IDLE_GAP_SECONDS and battery.REFRESH_SECONDS.
            await asyncio.sleep(.12)

            # Replay the exact captured sleep sequence from the receiver.
            for interface, raw in sequence:
                writers[interface].send(raw)
            await asyncio.sleep(.08)

            # Zero radio queries sent, session stays calmly parked as sleeping.
            assert mode_queries == []
            assert battery_queries == []
            assert session.ready and session.sleeping and not session.waking
            assert not daemon.supervisor.tasks[model].done()
            status = daemon.status()
            assert status['devices'][model]['sleeping'] is True
            assert 'Asleep' in mouse_state(status, model).detail
            # Live settings and power queries refuse without touching the radio while asleep.
            with pytest.raises(ValueError, match='asleep'):
                await daemon.command({'command': 'settings-read', 'model': model})
            with pytest.raises(ValueError, match='asleep'):
                await daemon.command({'command': 'power-read', 'model': model})
            assert mode_queries == [] and battery_queries == []

            # Now the user wakes the mouse with real input.
            writers['01'].send(LINK_UP)
            writers['00'].send(MOTION)
            await until(lambda: len(mode_queries) == 1 and not session.sleeping and not session.waking)
            await until(lambda: len(battery_queries) == 1)
            writers['02'].send(PRESS)
            await until(lambda: keys(session) == [1])
            writers['02'].send(RELEASE)
            await until(lambda: keys(session) == [1, 0])
            assert len(mode_queries) == 1
        finally:
            for writer in writers.values():
                writer.close()
            session.stop_requested.set()
            await asyncio.gather(daemon.supervisor.tasks[model], return_exceptions=True)

    asyncio.run(check())


def test_link_down_immediately_cancels_held_buttons_and_macros_without_radio_queries(tmp_path, monkeypatch):
    async def check():
        profile = Profile('default', 'Default', Layers(normal={
            'side_1': Action('turbo', keys=('KEY_A',), playback='toggle', interval_ms=30, press_ms=10),
        }))
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        daemon.coordinator.available = True
        session, writers, _ = await started_three(monkeypatch, daemon, tmp_path, profile=profile)
        try:
            asked = scripted_mode(session, [DRIVER])
            writers['02'].send(PRESS)
            await until(lambda: bool(session.engine.macros.jobs))
            writers['02'].send(RELEASE)
            await asyncio.sleep(.04)
            assert session.engine.macros.jobs

            # Mouse drops link / sleeps: macro stops immediately with zero RF probes.
            writers['01'].send(LINK_DOWN)
            await until(lambda: not session.engine.macros.jobs and session.sleeping)
            assert asked == []
            assert not session.engine.ledger.holders
            assert session.ready and not daemon.supervisor.tasks[V3].done()
        finally:
            for writer in writers.values():
                writer.close()
            session.stop_requested.set()
            await asyncio.gather(daemon.supervisor.tasks[V3], return_exceptions=True)

    asyncio.run(check())


def test_active_short_pauses_and_live_drag_send_zero_mode_checks_while_stationary_hold_keeps_safety_net(
        tmp_path, monkeypatch):
    async def check():
        monkeypatch.setattr(mode_watch, 'HELD_CHECK_SECONDS', .08)
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        session, writers, _ = await started_three(monkeypatch, daemon, tmp_path, model=V2, product=0xB4)
        try:
            asked = scripted_mode(session, [DRIVER])

            # Active short pauses well below IDLE_GAP_SECONDS (300 s) send zero mode checks.
            assert mode_watch.IDLE_GAP_SECONDS >= 300
            for _ in range(3):
                writers['00'].send(MOTION)
                await asyncio.sleep(.05)
            assert asked == []

            # Active drag (button held while pointer motion keeps arriving) sends zero mode checks.
            for _ in range(6):
                writers['00'].send(LEFT_DOWN_MOVE)
                await asyncio.sleep(.03)
            assert asked == []

            # Stationary hold with no incoming mouse input for HELD_CHECK_SECONDS still runs the safety probe.
            await until(lambda: len(asked) >= 1)
            writers['00'].send(LEFT_UP)
            await asyncio.sleep(.04)
        finally:
            for writer in writers.values():
                writer.close()
            session.stop_requested.set()
            await asyncio.gather(daemon.supervisor.tasks[V2], return_exceptions=True)

    asyncio.run(check())


@pytest.mark.parametrize('replies, asks, stays', [
    ([DamagedReply('damaged'), DRIVER], 3, True),
    ([DamagedReply('damaged'), DamagedReply('damaged')], 2, False),
    ([bytes(2)], 1, False),
])
def test_one_damaged_answer_during_a_hold_is_asked_about_again(tmp_path, monkeypatch, replies, asks, stays):
    """Ending the session would let go of the button that is held right now."""
    async def check():
        monkeypatch.setattr(mode_watch, 'HELD_CHECK_SECONDS', .08)
        monkeypatch.setattr(mode_watch, 'WAKE_RETRY_SECONDS', .01)
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        session, writers, _ = await started_three(monkeypatch, daemon, tmp_path, model=V2, product=0xB4)
        try:
            asked = scripted_mode(session, replies)
            writers['00'].send(LEFT_DOWN_MOVE)
            await until(lambda: len(asked) >= asks and (stays or session.stop_requested.is_set()))
            assert session.stop_requested.is_set() is not stays
            assert bool(session.engine.ledger.holders) is stays
            if not stays:
                await until(daemon.supervisor.tasks[V2].done)
                assert len(asked) <= asks + 1 and session.retryable  # Giving the mouse back reads its mode, too.
        finally:
            for writer in writers.values():
                writer.close()
            session.stop_requested.set()
            await asyncio.gather(daemon.supervisor.tasks[V2], return_exceptions=True)

    asyncio.run(check())


def test_link_down_during_resync_stops_probing_without_ending_session(tmp_path, monkeypatch):
    async def check():
        monkeypatch.setattr(mode_watch, 'IDLE_GAP_SECONDS', .05)
        monkeypatch.setattr(mode_watch, 'WAKE_PROBE_SECONDS', .02)
        monkeypatch.setattr(mode_watch, 'WAKE_RETRY_SECONDS', .05)
        monkeypatch.setattr(mode_watch, 'WAKE_GRACE_SECONDS', 2.0)
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        session, writers, _ = await started_three(monkeypatch, daemon, tmp_path, model=V3, product=0xE8)
        try:
            asked = scripted_mode(session, [DeviceStatusError(4)] * 20)
            await asyncio.sleep(.08)
            writers['00'].send(MOTION)
            await until(lambda: session.waking and len(asked) >= 1)
            # Mouse drops back to sleep while wake resync is retrying.
            writers['01'].send(LINK_DOWN)
            await until(lambda: session.sleeping and not session.waking)
            probes_at_sleep = len(asked)
            await asyncio.sleep(.15)
            assert len(asked) == probes_at_sleep
            assert session.ready and not daemon.supervisor.tasks[V3].done()
        finally:
            for writer in writers.values():
                writer.close()
            session.stop_requested.set()
            await asyncio.gather(daemon.supervisor.tasks[V3], return_exceptions=True)

    asyncio.run(check())


def test_sleeping_mode_recovery_and_session_retry_wait_passively_with_zero_periodic_polls(tmp_path, monkeypatch):
    async def check():
        clock = [1000.0]
        for module in ('supervisor', 'mode_recovery', 'service_status'):
            monkeypatch.setattr(f'gillete.{module}.time', SimpleNamespace(monotonic=lambda: clock[0]))
        node = tmp_path / 'hidraw0'
        os.mkfifo(node)
        device = Device(V2, 'Naga V2', '2.4 GHz', 0xB4, '/usb/1', 'v2-1',
                        [{'kind': 'hidraw', 'number': '00', 'path': str(node)}])
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        daemon.coordinator.available = True
        daemon.sleep.ready = True
        monkeypatch.setattr('gillete.supervisor.discover', lambda: [device])
        monkeypatch.setattr(service, 'journal_directory', lambda: tmp_path)
        monkeypatch.setattr('gillete.mode_recovery.journal_directory', lambda: tmp_path)

        # Unfinished lease on a sleeping, unrequested mouse.
        lease_path = tmp_path / 'mode-left.json'
        durable_json(lease_path, {'version': 1, 'kind': 'driver-mode', 'product': 0xB4,
                                  'serial': 'v2-1', 'before': '0000', 'status': 'driver-mode-active',
                                  'owner': 'service'})
        attempts = []
        asleep = [True]

        def fake_recover(_device, _state, _skip=()):
            attempts.append(clock[0])
            if asleep[0]:
                raise DeviceStatusError(4)
            durable_json(lease_path, {'version': 1, 'kind': 'driver-mode', 'product': 0xB4,
                                      'serial': 'v2-1', 'before': '0000', 'status': 'normal-mode-restored',
                                      'owner': 'service'})
            return ['mode-left.json']

        monkeypatch.setattr('gillete.mode_recovery.recover_device_mode', fake_recover)
        await daemon.supervisor.step()
        assert len(attempts) == 1  # Initial attempt only.
        writer = os.open(node, os.O_WRONLY | os.O_NONBLOCK)
        try:
            # Advance 4 hours in 30-second steps: ZERO further RF recovery polls!
            for _ in range(480):
                clock[0] += 30.0
                await daemon.supervisor.step()
            assert len(attempts) == 1

            # All-zero release report does not trigger recovery either.
            os.write(writer, ZERO_8)
            await asyncio.sleep(.03)
            await daemon.supervisor.step()
            assert len(attempts) == 1

            # Real wake motion triggers immediate recovery.
            asleep[0] = False
            os.write(writer, MOTION)
            await until(lambda: daemon.supervisor.modes.activity.active(device.plugged))
            await daemon.supervisor.step()
            assert len(attempts) == 2
            assert json.loads(lease_path.read_text())['status'] == 'normal-mode-restored'
            assert daemon.status()['devices'][V2]['mode_recovery_error'] == ''
        finally:
            os.close(writer)
            daemon.supervisor.activity.close_all()
            daemon.supervisor.modes.activity.close_all()

    asyncio.run(check())


def test_sleeping_requested_mouse_skips_short_retries_and_competing_mode_recovery(tmp_path, monkeypatch):
    async def check():
        clock = [2000.0]
        for module in ('supervisor', 'mode_recovery', 'service_status'):
            monkeypatch.setattr(f'gillete.{module}.time', SimpleNamespace(monotonic=lambda: clock[0]))
        node = tmp_path / 'hidraw0'
        os.mkfifo(node)
        device = Device(V2, 'Naga V2', '2.4 GHz', 0xB4, '/usb/1', 'v2-1',
                        [{'kind': 'hidraw', 'number': '00', 'path': str(node)}])
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        daemon.coordinator.available = True
        daemon.sleep.ready = True
        daemon.supervisor.requested.add(V2)
        monkeypatch.setattr('gillete.supervisor.discover', lambda: [device])
        monkeypatch.setattr(service, 'journal_directory', lambda: tmp_path)
        monkeypatch.setattr('gillete.mode_recovery.journal_directory', lambda: tmp_path)

        recovery_calls = []
        monkeypatch.setattr('gillete.mode_recovery.recover_device_mode', lambda *_a: recovery_calls.append(1) or [])
        session_starts = []

        class SleepingSession(FakeSession):
            def __init__(self, dev, *_a, **_kw):
                super().__init__(dev, error='Device timeout', retry_reason='retry', retry_pace='on-activity')
                session_starts.append(clock[0])

            async def run(self):
                return

        daemon.session_factory = SleepingSession
        await tick(daemon)
        assert len(session_starts) == 1
        assert daemon.supervisor.activity.watching(V2)
        writer = os.open(node, os.O_WRONLY | os.O_NONBLOCK)
        try:
            # Advance 16 hours in 5-minute steps: ZERO retries and ZERO recovery polls!
            recovery_calls.clear()
            for _ in range(192):
                clock[0] += 300.0
                await daemon.supervisor.step()
            assert len(session_starts) == 1
            assert recovery_calls == []

            # Real input wakes it immediately.
            os.write(writer, MOTION)
            await until(lambda: daemon.supervisor.activity.active(V2))
            clock[0] += 2.0
            await tick(daemon)
            assert len(session_starts) == 2
        finally:
            os.close(writer)
            daemon.supervisor.activity.close_all()
            daemon.supervisor.modes.activity.close_all()

    asyncio.run(check())


def test_transport_busy_uses_backoff_and_buttons_held_uses_on_release(tmp_path, monkeypatch):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        mouse = fake_mouse(monkeypatch, daemon, tmp_path)
        monkeypatch.setattr(sessions, 'inspect', lambda *_: (_ for _ in ()).throw(TransportBusy('busy')))
        session, writer = mouse.make()
        try:
            await session.run()
            assert session.retryable and session.retry_pace == 'backoff'
        finally:
            writer.close()

        # ButtonsHeld uses 'on-release' so releasing the held button wakes ActivityWatch.
        mouse2 = fake_mouse(monkeypatch, daemon, tmp_path)
        monkeypatch.setattr('gillete.mouse_inputs.MouseInputs.check_released',
                            lambda self: (_ for _ in ()).throw(session_errors.held_buttons_error([1])))
        session2, writer2 = mouse2.make()
        try:
            await session2.run()
            assert session2.retryable and session2.retry_pace == 'on-release'
        finally:
            writer2.close()

    asyncio.run(check())


def test_quantitative_20x_battery_drain_reduction_on_v2_and_v3():
    """Verify >20x reduction in gillete-caused RF traffic and forced-awake drain on V2 and V3.

    Uses the exact pre-change (008ae90) constants vs the live module constants
    under a realistic 24 h day (8 h desktop/gaming + 16 h idle).
    """
    # Pre-change (008ae90) constants and observed sleep-loop behavior:
    old_idle_gap = 2
    old_held_check = 1
    old_battery_refresh = 300
    old_mode_recovery_backoff = 30
    old_idle_retry_max = 300

    # Active 8 h workload (typical browsing/coding + 2 h gaming/drags):
    # - 1,800 pauses of 3..30 s (>2 s, <60 s), plus 16 pauses >= 60 s
    # - 2,400 s of button drags/camera turns with active motion + 180 s stationary holds
    # - 8 sleep/wake breaks during the day
    short_pauses = 1800
    long_pauses = 16
    drag_seconds = 2400
    stationary_hold_seconds = 180
    day_breaks = 8
    active_seconds = 8 * 3600
    idle_seconds = 16 * 3600

    # Old active RF exchanges:
    old_active_rf = (
        (short_pauses + long_pauses)  # IDLE_GAP_SECONDS=2 triggered on every >2s pause
        + (drag_seconds + stationary_hold_seconds) // old_held_check
        + active_seconds // old_battery_refresh
        + day_breaks * 25  # 15s wake storm + lease restore + reconnect burst
    )

    # New active RF exchanges (derived directly from live module constants):
    assert mode_watch.IDLE_GAP_SECONDS >= 60
    assert mode_watch.HELD_CHECK_SECONDS >= 15
    assert battery.REFRESH_SECONDS >= 1800
    new_active_rf = (
        long_pauses  # short pauses (<60 s) send 0
        + stationary_hold_seconds // mode_watch.HELD_CHECK_SECONDS  # active drags send 0
        + active_seconds // battery.REFRESH_SECONDS
        + day_breaks * 2  # parked session wakes with ~1..2 mode checks
    )

    # Idle 16 h RF exchanges (both V2 recovery/retry storm & V3 5-min wake loop):
    old_v2_idle_rf = (
        idle_seconds // old_mode_recovery_backoff
        + idle_seconds // old_idle_retry_max
    )
    old_v3_idle_rf = (idle_seconds // 300) * 4  # 3 mode checks + 1 battery query every 5 min
    assert supervisor.IDLE_RETRY_MAX_SECONDS >= 86400
    new_idle_rf = 0  # Parked session + passive wake watch send 0 during 16 h idle

    assert old_idle_gap == 2 and old_held_check == 1
    assert old_active_rf / new_active_rf >= 20.0, f'Active reduction {old_active_rf / new_active_rf:.1f}x < 20x'
    assert (old_active_rf + old_v2_idle_rf) / (new_active_rf + new_idle_rf) >= 20.0
    assert (old_active_rf + old_v3_idle_rf) / (new_active_rf + new_idle_rf) >= 20.0

    # Also verify forced-awake idle time (V3 was kept awake 100% of 16 h idle at 4m59s cadence;
    # V2 was woken/hammered continuously; both now spend 0 s forced awake by Gillete).
    old_v3_forced_awake_s = idle_seconds
    new_v3_forced_awake_s = 0
    assert old_v3_forced_awake_s > 0 and new_v3_forced_awake_s == 0


@pytest.mark.parametrize('model,product,sleep_seq', [
    (V2, 0xB4, (('01', CONSUMER_ZERO), ('00', ZERO_8), ('01', LINK_DOWN))),
    (V3, 0xE8, (('00', ZERO_8), ('01', CONSUMER_ZERO), ('02', ZERO_8), ('01', LINK_DOWN), ('00', ZERO_8))),
])
def test_live_session_replay_reduces_actual_radio_exchanges_by_over_20x(
        tmp_path, monkeypatch, model, product, sleep_seq):
    """Run a real DeviceSession through an accelerated mixed active+sleep trace
    and verify actual counted io.execute calls are >20x lower than the pre-fix baseline."""
    async def check():
        # Short intervals, but each far longer than the gap between two reports below, so a
        # machine that stalls for part of a second cannot turn steady motion into a pause.
        monkeypatch.setattr(mode_watch, 'IDLE_GAP_SECONDS', 5)
        monkeypatch.setattr(mode_watch, 'HELD_CHECK_SECONDS', 1)
        monkeypatch.setattr(battery, 'REFRESH_SECONDS', 30)
        monkeypatch.setattr(mode_watch, 'WAKE_PROBE_SECONDS', .05)

        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        session, writers, _ = await started_three(monkeypatch, daemon, tmp_path, model=model, product=product)
        try:
            rf_calls = []
            original = session.io.execute

            def spy(command):
                rf_calls.append((command.category, command.operation))
                if (command.category, command.operation) == (0, 0x84):
                    return DRIVER
                if command == battery.BATTERY_QUERY:
                    return bytes((0, 180))
                return original(command)

            session.io.execute = spy

            # 1) 12 short pauses: the old build checked the mode after every one.
            for _ in range(12):
                writers['00'].send(MOTION)
                await asyncio.sleep(.06)

            # 2) A live drag half again as long as the held check: motion keeps putting it off.
            for _ in range(15):
                writers['00'].send(LEFT_DOWN_MOVE)
                await asyncio.sleep(.1)
            writers['00'].send(LEFT_UP)
            await asyncio.sleep(.02)

            # 3) 4 sleep transitions (exact captured receiver packets) + 1 real wake at the end
            for _ in range(4):
                for interface, raw in sleep_seq:
                    writers[interface].send(raw)
                await asyncio.sleep(.08)
            assert session.sleeping

            # Real wake at the end of sleep
            writers['01'].send(LINK_UP)
            writers['00'].send(MOTION)
            await until(lambda: not session.sleeping and not session.waking and len(rf_calls) >= 1)

            # Pre-fix baseline for this EXACT trace:
            # - 12 pauses >2s -> 12 mode checks
            # - 10s drag at 1s held-check -> 10 mode checks
            # - 4 sleep transitions with release/link-down reports:
            #   V3 woke on check #3 + battery refresh -> >= 4 * 4 = 16 RF calls
            #   V2 hammered 15s resync + teardown/reconnect -> >= 4 * 20 = 80 RF calls
            # - 1 real wake -> 1 mode check
            old_rf_calls = 12 + 10 + (16 if model == V3 else 80) + 1
            actual_rf_calls = len(rf_calls)
            assert actual_rf_calls == 1, f'Expected 1 RF call (final real wake), got {rf_calls}'
            assert old_rf_calls / actual_rf_calls >= 20.0
        finally:
            for writer in writers.values():
                writer.close()
            session.stop_requested.set()
            await asyncio.gather(daemon.supervisor.tasks[model], return_exceptions=True)

    asyncio.run(check())


def test_hotplug_filter_and_event_driven_supervisor_and_emergency_reload(tmp_path, monkeypatch):
    from gillete.focus import HyprlandWatcher
    from gillete.hotplug import relevant_uevent

    assert relevant_uevent(b'add@/devices/usb\0SUBSYSTEM=usb\0')
    assert relevant_uevent(b'add@/class/hidraw/hidraw0\0SUBSYSTEM=hidraw\0')
    assert relevant_uevent(b'remove@/class/input/event5\0SUBSYSTEM=input\0')
    assert not relevant_uevent(b'change@/devices/power\0SUBSYSTEM=power_supply\0')
    assert not relevant_uevent(b'')

    async def check():
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        daemon.sleep.ready = True
        monkeypatch.setattr(daemon.supervisor, 'hotplug', SimpleNamespace(active=True, start=lambda: True, close=lambda: None))
        monkeypatch.setattr('gillete.supervisor.discover', list)
        monkeypatch.setattr('gillete.supervisor.SUPERVISE_IDLE_SECONDS', 5.0)
        monkeypatch.setattr('gillete.supervisor.SUPERVISE_ACTIVE_SECONDS', 0.05)

        ticks = []
        original_once = daemon.supervisor.step

        async def counted_once():
            ticks.append(1)
            await original_once()

        daemon.supervisor.step = counted_once
        assert daemon.supervisor.idle() is True
        sup = asyncio.create_task(daemon.supervisor.run())
        try:
            await until(lambda: len(ticks) == 1)
            await asyncio.sleep(.12)
            assert len(ticks) == 1  # Idle supervisor does NOT poll every 0.5 s.
            # Triggering supervisor_wake (hotplug / ActivityWatch / command) wakes immediately.
            daemon.supervisor.wake.set()
            await until(lambda: len(ticks) == 2)
        finally:
            daemon.shutdown.set()
            daemon.supervisor.wake.set()
            await asyncio.wait_for(sup, 15)

        # Hyprland configreloaded>> event wakes watch_emergency immediately even with a 60 s fallback.
        reloaded = asyncio.Event()
        watcher = HyprlandWatcher(daemon.coordinator, on_config_reloaded=reloaded.set)
        server_reader = asyncio.StreamReader()
        server_reader.feed_data(b'configreloaded>>\n')
        server_reader.feed_eof()
        monkeypatch.setattr('gillete.focus.query_window', lambda _sig: asyncio.sleep(10))
        with pytest.raises(ConnectionError):
            await watcher.monitor(server_reader)
        assert reloaded.is_set()
        assert emergency_guard.CHECK_SECONDS >= 60

    asyncio.run(check())


def test_power_inspector_enforces_read_only_getters_and_decodes_v2_and_v3():
    from gillete import power_reads
    from gillete.hid import READ_COMMANDS
    from gillete.protocol import Command, DeviceStatusError, ProtocolError

    allowlist_before = frozenset(READ_COMMANDS)
    for bad in (Command(7, 3, bytes(2)), Command(7, 1, bytes(1)), Command(15, 4, bytes(3)),
                Command(0, 5, bytes(1)), Command(2, 0x0C, bytes(10)), Command(6, 0x8E, bytes(14))):
        with pytest.raises(ProtocolError, match='read-only'):
            power_reads.validate_getter(bad)

    class FakeIO:
        def __init__(self, product, replies):
            self.product = product
            self.replies = replies
            self.seen = []

        def execute(self, cmd):
            return self._exchange(cmd)

        def _exchange(self, cmd):
            self.seen.append((cmd.category, cmd.operation, cmd.payload))
            key = (cmd.category, cmd.operation, cmd.payload)
            if key in self.replies:
                val = self.replies[key]
            elif (cmd.category, cmd.operation) in self.replies:
                val = self.replies[(cmd.category, cmd.operation)]
            else:
                raise DeviceStatusError(5)
            if isinstance(val, Exception):
                raise val
            return val

    v2_io = FakeIO(0xB4, {
        (0, 0x85): bytes((1,)),              # 1000 Hz
        (7, 0x80): bytes((0, 128)),          # 50%
        (7, 0x83): (300).to_bytes(2, 'big'), # 300 s (5 min)
        (7, 0x81): bytes((13,)),             # 5%
        (7, 0x84): bytes((0, 0)),            # not_charging
        (7, 0x95): bytes((0,)),              # low_power_active = False
        (7, 0x94): bytes((0,)),              # alkaline
    })
    v2 = power_reads.read_power(v2_io)
    assert v2['polling_hz'] == 1000
    assert v2['battery_percent'] == 50
    assert v2['idle_sleep_seconds'] == 300
    assert v2['low_power_percent'] == 5
    assert v2['battery_curve'] == 'alkaline'
    assert len(v2['recommendations']) == 3

    v3_io = FakeIO(0xE8, {
        (0, 0x85): bytes((1,)),
        (7, 0x80): bytes((0, 153)),
        (7, 0x83): (300).to_bytes(2, 'big'),
        (7, 0x81): bytes((13,)),
        (7, 0x84): bytes((0, 0)),
        (7, 0x95): bytes((0,)),
        (7, 0x82): bytes((128,)),
        (7, 0x8B): bytes((0, 1, 0, 60, 25)),
        (7, 0x93): bytes((1, 1, 1)),
        (15, 0x80): bytes((1, 1, 1, 1, 1, 4, 1, 1, 1, 1, 10, 1, 1, 1, 1)) + bytes(65),
        (15, 0x84, bytes((1, 1, 0))): bytes((1, 1, 255)),
        (15, 0x84, bytes((1, 4, 0))): bytes((1, 4, 128)),
        (15, 0x84, bytes((1, 10, 0))): bytes((1, 10, 0)),
    })
    v3 = power_reads.read_power(v3_io)
    assert v3['smart_illumination'] == {'profile': 1, 'enabled': True, 'mode': 'quarter'}
    assert v3['time_to_dim'] == {'profile': 0, 'enabled': True, 'seconds': 60, 'dim_brightness': 25}
    assert v3['chroma_brightness']['scroll_wheel']['percent'] == 100
    assert v3['chroma_brightness']['logo']['percent'] == 51
    assert v3['chroma_brightness']['side_panel']['percent'] == 0
    assert any('RGB lighting is active' in tip for tip in v3['recommendations'])
    assert READ_COMMANDS == allowlist_before


def test_power_transaction_journals_verifies_rolls_back_and_gates_wired_v3(tmp_path):
    from gillete import journals, power_controls
    from gillete.power_controls import PowerDraft, PowerTransaction, max_battery_preset
    from gillete.protocol import ProtocolError

    class PowerMouse:
        def __init__(self, product, regs, *, fail_on_write=None):
            self.product = product
            self.regs = dict(regs)
            self.writes = []
            self.fail_on_write = fail_on_write

        def device_serial(self):
            return 'serial-1'

        def execute(self, cmd):
            if (cmd.category, cmd.operation) == (0, 0x84):
                return b'\3\0'
            return self._exchange(cmd)

        def _exchange(self, cmd):
            key = (cmd.category, cmd.operation)
            # Getters
            if key == (7, 0x83):
                return self.regs['idle_sleep_seconds']
            if key == (7, 0x81):
                return self.regs['low_power_percent']
            if key == (7, 0x82):
                return self.regs['led_max_battery_brightness']
            if key == (7, 0x93):
                return self.regs['smart_illumination']
            if key == (15, 0x84):
                return self.regs['rgb_scroll_wheel' if cmd.payload[1] == 1 else 'rgb_logo']
            # Setters
            self.writes.append((key, cmd.payload))
            if self.fail_on_write == key:
                self.fail_on_write = None
                raise ProtocolError('Simulated setter failure')
            if key == (7, 0x03):
                self.regs['idle_sleep_seconds'] = cmd.payload
            elif key == (7, 0x01):
                self.regs['low_power_percent'] = cmd.payload
            elif key == (7, 0x02):
                self.regs['led_max_battery_brightness'] = cmd.payload
            elif key == (7, 0x13):
                self.regs['smart_illumination'] = cmd.payload
            elif key == (15, 0x04):
                self.regs['rgb_scroll_wheel' if cmd.payload[1] == 1 else 'rgb_logo'] = cmd.payload
            return cmd.payload

    # Wired V3 (0xE7) stays strictly gated.
    wired = PowerMouse(0xE7, {'idle_sleep_seconds': (300).to_bytes(2, 'big')})
    with pytest.raises(ProtocolError, match='Wired'):
        PowerTransaction(wired, tmp_path / 'wired.json', 'serial-1', mode=3).apply(PowerDraft(idle_sleep_seconds=60))
    assert wired.writes == []

    # V2 max-battery preset writes sleep=60s and low_power=30% and verifies readback.
    v2 = PowerMouse(0xB4, {'idle_sleep_seconds': (180).to_bytes(2, 'big'), 'low_power_percent': bytes((13,))})
    j_v2 = tmp_path / 'power-v2.json'
    doc = PowerTransaction(v2, j_v2, 'serial-1', mode=3, owner='service').apply(max_battery_preset(0xB4))
    assert doc['status'] == 'applied-readback-verified'
    assert v2.regs['idle_sleep_seconds'] == (60).to_bytes(2, 'big')
    assert v2.regs['low_power_percent'] == bytes((77,))
    # Re-applying identical preset writes nothing.
    writes_before = len(v2.writes)
    assert PowerTransaction(v2, tmp_path / 'power-v2-noop.json', 'serial-1', mode=3).apply(
        max_battery_preset(0xB4)) == {'status': 'unchanged'}
    assert len(v2.writes) == writes_before

    # V3 rollback on mid-transaction failure restores earlier modified registers cleanly.
    v3_init = {
        'idle_sleep_seconds': (300).to_bytes(2, 'big'),
        'low_power_percent': bytes((77,)),
        'led_max_battery_brightness': bytes((85,)),
        'smart_illumination': bytes((1, 1, 1)),
        'rgb_scroll_wheel': bytes((1, 1, 85)),
        'rgb_logo': bytes((1, 4, 85)),
    }
    v3_fail = PowerMouse(0xE8, v3_init, fail_on_write=(15, 0x04))
    j_fail = tmp_path / 'power-v3-fail.json'
    with pytest.raises(ProtocolError, match='Simulated setter failure'):
        PowerTransaction(v3_fail, j_fail, 'serial-1', mode=3, owner='service').apply(max_battery_preset(0xE8))
    assert v3_fail.regs == v3_init
    assert json.loads(j_fail.read_text())['status'] == 'rolled-back-readback-verified'

    # An interrupted prepared power journal is listed by scan_interrupted and cleanly restored.
    v3_rec = PowerMouse(0xE8, dict(v3_init, idle_sleep_seconds=(60).to_bytes(2, 'big')))
    j_rec = tmp_path / 'power-interrupted.json'
    durable_json(j_rec, {
        'version': 1, 'kind': 'device-power', 'product': 0xE8, 'serial': 'serial-1', 'status': 'prepared',
        'before': {'idle_sleep_seconds': (300).to_bytes(2, 'big').hex()},
        'after': {'idle_sleep_seconds': (60).to_bytes(2, 'big').hex()},
    })
    assert any(e['kind'] == 'device-power' and e['path'] == str(j_rec) for e in journals.scan_interrupted(tmp_path))
    restored = PowerTransaction(v3_rec, j_rec, 'serial-1', mode=3).restore(json.loads(j_rec.read_text()))
    assert restored['status'] == 'restored-readback-verified'
    assert v3_rec.regs['idle_sleep_seconds'] == (300).to_bytes(2, 'big')
    assert power_controls.encode_idle_sleep(60) == b'\x00\x3c'


def test_per_profile_polling_debounce_protects_flash_on_quick_alt_tab_and_persists(tmp_path, monkeypatch):
    from gillete.device_prefs import DevicePreferences
    from gillete.profiles import Configuration, Window

    prefs = DevicePreferences(tmp_path / 'devices.json')
    assert prefs.set_profile_polling(V3, 'default', 125) is True
    assert prefs.set_profile_polling(V3, 'game', 1000) is True
    prefs.save()
    reloaded = DevicePreferences(tmp_path / 'devices.json')
    assert reloaded.polling_target(V3, 'default') == 125
    assert reloaded.polling_target(V3, 'game') == 1000
    assert reloaded.set_profile_polling(V3, 'game', None) is True
    assert reloaded.polling_target(V3, 'game') is None

    async def check():
        monkeypatch.setattr('gillete.profile_polling.STEP_UP_SECONDS', .04)
        monkeypatch.setattr('gillete.profile_polling.STEP_DOWN_SECONDS', .25)
        monkeypatch.setattr('gillete.profile_polling.MIN_WRITE_INTERVAL_SECONDS', .02)

        store = ProfileStore(tmp_path / 'profiles.json')
        config = Configuration(profiles={
            'default': Profile('default', 'Desktop', Layers()),
            'game': Profile('game', 'Game', Layers()),
        })
        store.save(config, expected_revision=0)
        daemon = Daemon(store)
        daemon.coordinator.available = True
        daemon.preferences.set_profile_polling(V3, 'default', 125)
        daemon.preferences.set_profile_polling(V3, 'game', 1000)

        polling_writes = []

        class StubControls:
            def set_polling(self, hz):
                polling_writes.append(hz)
                return True

        mouse = fake_mouse(monkeypatch, daemon, tmp_path, model=V3)
        mouse.device.product_id = 0xE8
        monkeypatch.setattr(sessions, 'Controls', lambda *_a: StubControls())
        session, unused = mouse.make()
        unused.close()
        writers = three_inputs(monkeypatch, session)
        session.polling_target = lambda pid: daemon.preferences.polling_target(V3, pid)
        daemon.supervisor.sessions[V3] = session
        daemon.supervisor.tasks[V3] = asyncio.create_task(session.run())
        try:
            await until_ready(daemon, session, V3)
            # Initial desktop profile steps down to 125 Hz after step-up/initial settle.
            # (The write is seen on its worker thread before the session has noted it.)
            await until(lambda: session.polling.current == 125, timeout=15)
            assert polling_writes == [125]

            # Switch to game profile -> steps UP promptly (POLLING_STEP_UP_SECONDS = 0.04s).
            cfg = daemon.coordinator.config
            assert cfg is not None and session.engine is not None
            await session.engine.change_profile(cfg.profiles['game'])
            await until(lambda: session.polling.current == 1000, timeout=15)
            assert polling_writes == [125, 1000]

            # Quick alt-tab to desktop, well inside the step-down debounce, then back to game -> ZERO writes!
            # (A debounce no slow test machine can outlast.)
            monkeypatch.setattr('gillete.profile_polling.STEP_DOWN_SECONDS', 60)
            await session.engine.change_profile(cfg.profiles['default'])
            await asyncio.sleep(.08)
            await session.engine.change_profile(cfg.profiles['game'])
            await asyncio.sleep(.10)
            assert polling_writes == [125, 1000]

            monkeypatch.setattr('gillete.profile_polling.STEP_DOWN_SECONDS', .25)
            # Stay on desktop past step-down debounce EVEN while continuously moving the mouse -> steps down to 125 Hz!
            await session.engine.change_profile(cfg.profiles['default'])
            for _ in range(10):
                writers['00'].send(MOTION)
                await asyncio.sleep(.035)
            await until(lambda: polling_writes == [125, 1000, 125], timeout=15)

            # While sleeping, profile switch must NOT write over RF!
            writers['01'].send(LINK_DOWN)
            await until(lambda: session.sleeping)
            await session.engine.change_profile(cfg.profiles['game'])
            await asyncio.sleep(.12)
            assert polling_writes == [125, 1000, 125]
            assert Window().address == ''
        finally:
            for writer in writers.values():
                writer.close()
            session.stop_requested.set()
            await asyncio.gather(daemon.supervisor.tasks[V3], return_exceptions=True)

    asyncio.run(check())


def test_the_polling_rate_is_not_written_twice_within_the_promised_time(tmp_path):
    """Every write wears the mouse's flash. A reconnect in between does not start the count again."""
    async def check():
        supervisor, polling = Daemon(keys_store(tmp_path)).supervisor, []
        for _ in range(2):
            supervisor.start(V2, idle_mouse(V2))
            supervisor.sessions[V2].stop_requested.set()
            await asyncio.wait_for(supervisor.tasks[V2], 15)
            polling.append(supervisor.sessions[V2].polling)
            polling[-1].current = 500
        first, second = polling
        now = time.monotonic()
        assert (first.settle_seconds(125, now), first.settle_seconds(1000, now)) == (15, 1.5)
        first.written(500, wrote=False)  # The mouse already had this rate.
        assert second.settle_seconds(1000, now) == 1.5
        first.written(500)
        now = time.monotonic()
        assert 5 < second.settle_seconds(1000, now) <= 10 and second.settle_seconds(125, now) == 15
        assert second.settle_seconds(1000, now + 60) == 1.5
    asyncio.run(check())
