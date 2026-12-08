import asyncio
import errno
import logging
from types import SimpleNamespace

import pytest

from gillete import journals, service
from gillete.device_session import DeviceSession, SessionInterrupted, retryable_session_error
from gillete.devices import Device
from gillete.driver_mode import ModeLease
from gillete.engine import Engine
from gillete.focus import ProfileCoordinator
from gillete.keyboard_map import KeyboardLost, KeyboardMap
from gillete.macros import KeyLedger, ReleaseFailed
from gillete.model import Action, Layers, MODELS, Profile
from gillete.onboard import durable_json
from gillete.profiles import Configuration, ProfileStore, Window
from gillete.protocol import DeviceUnavailable, ProtocolError
from gillete.reports import decode


def test_retry_backoff_caps_and_deduplicates_logs(tmp_path, monkeypatch, caplog):
    async def check():
        daemon = service.Daemon(ProfileStore(tmp_path / 'profiles.json'))
        daemon.coordinator.available = True
        daemon.sleep_monitor_ready = True
        daemon.seat_active = True
        daemon.requested.add(MODELS[0])
        device = Device(MODELS[0], 'Naga V2', '2.4 GHz', 0xB4, '/usb/1', 'v2-1')
        monkeypatch.setattr(service, 'discover', lambda: [device])
        monkeypatch.setattr(service, 'journal_directory', lambda: tmp_path)

        class FailingSession:
            def __init__(self, *_a, **_kw):
                self.ready = False
                self.error = 'Device timeout'
                self.retryable = True
                self.retry_reason = 'retry'
                self.seat_sensitive = False
                self.quiet_retry_error = ''
                self.stop_requested = asyncio.Event()
                self.device = device
                self.engine = None
                self.lease = None

            async def run(self):
                return

        daemon.session_factory = FailingSession
        delays = []
        with caplog.at_level(logging.INFO, logger='gillete.service'):
            for _ in range(5):
                daemon.retry_at[MODELS[0]] = 0
                await daemon.supervise_once()
                await asyncio.sleep(0)
                await daemon.supervise_once()
                delays.append(daemon.status()['devices'][MODELS[0]]['retry_in_ms'])
        assert delays[0] <= 5000
        assert 5000 < delays[1] <= 10000
        assert 10000 < delays[2] <= 20000
        assert 20000 < delays[3] <= 30000
        assert 20000 < delays[4] <= 30000
        retry_logs = [r.message for r in caplog.records if 'session will retry' in r.message]
        assert len(retry_logs) == 1
        daemon.reset_retry(MODELS[0])
        assert MODELS[0] not in daemon.retry_counts
    asyncio.run(check())


def test_engine_owner_separates_normal_macro_and_hypershift_keys():
    class FakeOutput:
        def __init__(self):
            self.events = []

        def key(self, code, value):
            self.events.append((code, value))

    async def check():
        profile = Profile(
            id='p',
            name='P',
            common=Layers(
                normal={
                    'ring_finger': Action('hypershift', playback='held'),
                    'side_1': Action('turbo', keys=('KEY_B',), playback='toggle', interval_ms=50, press_ms=10),
                },
                shifted={
                    'side_1': Action('keys', keys=('KEY_A',)),
                },
            ),
        )
        out = FakeOutput()
        engine = Engine(MODELS[1], profile, KeyLedger(out))
        await engine.press('side_1')
        await engine.release('side_1')
        await asyncio.sleep(0.02)
        await engine.press('ring_finger')
        await engine.press('side_1')
        macro_owner = engine.owner('side_1', shifted=False, kind='macro')
        shift_owner = engine.owner('side_1', shifted=True, kind='press')
        assert macro_owner != shift_owner
        assert engine.macros.running(macro_owner)
        assert shift_owner in engine.ledger.owners
        await engine.release('side_1')
        # Releasing shifted keys must not cancel or disturb the running normal macro.
        assert engine.macros.running(macro_owner)
        assert shift_owner not in engine.ledger.owners
        await engine.cancel(preserve_pointer=False)
    asyncio.run(check())


def test_focus_change_isolates_per_engine_release_failures():
    async def check():
        coordinator = ProfileCoordinator(Configuration())
        reported = []
        cancelled = []

        async def on_error(identity, reason, error):
            reported.append((identity, reason, str(error)))

        coordinator.on_engine_error = on_error

        class BadEngine:
            model = MODELS[0]

            async def change_profile(self, _profile):
                pass

            async def cancel(self, **_kw):
                raise ReleaseFailed('uinput broken')

        class GoodEngine:
            model = MODELS[1]

            async def change_profile(self, _profile):
                pass

            async def cancel(self, **_kw):
                cancelled.append(True)

        await coordinator.attach('bad', BadEngine())
        await coordinator.attach('good', GoodEngine())
        await coordinator.focus_event(moved=True)
        assert cancelled == [True]
        assert len(reported) == 1 and reported[0][0] == 'bad'
        cancelled.clear()
        reported.clear()
        assert await coordinator.focus_changed(Window('0x2', 'app'))
        assert cancelled == [True]
        assert len(reported) == 1 and reported[0][0] == 'bad'
    asyncio.run(check())


def test_disable_then_immediate_enable_does_not_drop_new_request(tmp_path, monkeypatch):
    async def check():
        daemon = service.Daemon(ProfileStore(tmp_path / 'profiles.json'))
        daemon.coordinator.available = True
        daemon.sleep_monitor_ready = True
        daemon.seat_active = True

        async def noop():
            pass

        daemon.install_emergency = noop
        failed_task = asyncio.create_task(asyncio.sleep(0))
        await failed_task
        old_session = SimpleNamespace(
            ready=False,
            error='Permanent old error',
            retryable=False,
            retry_reason='',
            seat_sensitive=False,
            stop_requested=asyncio.Event(),
            engine=None,
            lease=None,
        )
        daemon.sessions[MODELS[0]] = old_session
        daemon.tasks[MODELS[0]] = failed_task
        await daemon.command({'command': 'enable', 'model': MODELS[0]})
        assert MODELS[0] in daemon.requested
        assert daemon.retry_at[MODELS[0]] == 0
        assert MODELS[0] not in daemon.tasks
    asyncio.run(check())


def test_cleanup_error_preserves_seat_sensitive_on_vt_switch(tmp_path):
    device = Device(MODELS[0], 'Test', '2.4 GHz', 0xB4, '/test', 'test')
    session = DeviceSession(device, ProfileCoordinator(Configuration()), tmp_path, None)
    session.cleanup_error('Mode recovery retained at /x', PermissionError(errno.EACCES, 'Permission denied'), allow_retry=True)
    assert session.seat_sensitive is True
    assert session.retryable is False


def test_keyboard_map_install_raises_keyboard_lost_on_mid_compile_change():
    async def check():
        km = KeyboardMap('gillete-virtual-input-00b4-' + '0' * 32, signature='test')
        calls = 0

        async def keyboard():
            nonlocal calls
            calls += 1
            return {'address': '0x1', 'rules': '', 'model': '', 'layout': 'us', 'variant': '', 'options': ''} if calls == 1 else None

        async def global_source():
            return ''

        km.keyboard = keyboard
        km.global_source = global_source
        with pytest.raises(KeyboardLost, match='changed during keymap preparation'):
            await km.install()
    asyncio.run(check())


def test_journals_prune_keep_zero_deletes_all_other_finished(tmp_path):
    kept = tmp_path / 'mode-new.json'
    old1 = tmp_path / 'mode-old1.json'
    old2 = tmp_path / 'mode-old2.json'
    doc = {'version': 1, 'kind': 'driver-mode', 'status': 'normal-mode-restored', 'owner': 'service'}
    for p in (kept, old1, old2):
        durable_json(p, doc)
    removed = journals.prune(tmp_path, 'driver-mode', keep=0, finished_now=kept)
    assert set(removed) == {old1, old2}
    assert kept.exists()


def test_unrecognized_keyboard_usage_is_retryable_unexpected_input():
    with pytest.raises(ProtocolError) as caught:
        decode(MODELS[1], '02', bytes((0, 0, 0x04)) + bytes(5))
    assert retryable_session_error(caught.value)


def test_mode_lease_enter_preserves_non_retryable_primary_error_when_rollback_times_out(tmp_path):
    class FlakyDevice:
        product = 0xE8

        def device_serial(self):
            return 'serial-1'

        def execute(self, _cmd):
            return b'\0\0'

        def _exchange(self, _cmd):
            raise ProtocolError('Device mode readback mismatch')

    io = FlakyDevice()
    lease = ModeLease(io, tmp_path / 'mode-1.json')
    lease.restore = lambda: (_ for _ in ()).throw(DeviceUnavailable('gone'))
    with pytest.raises(ProtocolError) as caught:
        lease.enter()
    assert not isinstance(caught.value, DeviceUnavailable)
    assert 'rollback failed' in str(caught.value)
