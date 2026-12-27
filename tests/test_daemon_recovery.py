"""How the service gets back to work after a failure: retries, releases, leases and journals."""

import asyncio
import errno
import logging
import os
import time
from types import SimpleNamespace
from typing import Any

from evdev import ecodes
import pytest

from gillete import journals, service
from gillete.device_session import DeviceSession
from gillete.session_errors import retryable_session_error
from gillete.devices import Device
from gillete.driver_mode import ModeLease, UNFINISHED
from gillete.engine import Engine
from gillete.focus import ProfileCoordinator
from gillete.keyboard_map import KeyboardLost, KeyboardMap
from gillete.macros import KeyLedger, RecordingOutput, ReleaseFailed
from gillete.model import Action, Layers, MODELS, Profile
from gillete.durable import durable_json
from gillete.profiles import Configuration, ProfileStore, Window
from gillete.protocol import DeviceStatusError, DeviceUnavailable, ProtocolError
from gillete.reports import decode
from session_helpers import FakeSession


def test_retry_backoff_caps_and_deduplicates_logs(tmp_path, monkeypatch, caplog):
    async def check():
        daemon = service.Daemon(ProfileStore(tmp_path / 'profiles.json'))
        daemon.coordinator.available = True
        daemon.sleep.ready = True
        daemon.seat.active = True
        daemon.supervisor.requested.add(MODELS[0])
        device = Device(MODELS[0], 'Naga V2', '2.4 GHz', 0xB4, '/usb/1', 'v2-1')
        monkeypatch.setattr('gillete.supervisor.discover', lambda: [device])
        monkeypatch.setattr(service, 'journal_directory', lambda: tmp_path)
        monkeypatch.setattr('gillete.mode_recovery.journal_directory', lambda: tmp_path)

        class FailingSession(FakeSession):
            def __init__(self, *_a, **_kw):
                super().__init__(device, error='Device timeout', retry_reason='retry')

            async def run(self):
                return

        daemon.session_factory = FailingSession
        delays = []
        with caplog.at_level(logging.INFO, logger='gillete'):
            for _ in range(5):
                daemon.supervisor.retries[MODELS[0]].at = 0
                await daemon.supervisor.step()
                await asyncio.sleep(0)
                await daemon.supervisor.step()
                delays.append(daemon.status()['devices'][MODELS[0]]['retry_in_ms'])
        assert delays[0] <= 5000
        assert 5000 < delays[1] <= 10000
        assert 10000 < delays[2] <= 20000
        assert 20000 < delays[3] <= 30000
        assert 20000 < delays[4] <= 30000
        retry_logs = [r.message for r in caplog.records if 'session will retry' in r.message]
        assert len(retry_logs) == 1
        daemon.supervisor.retry_now(MODELS[0])
        assert daemon.supervisor.retries[MODELS[0]].count == 0
    asyncio.run(check())


def test_engine_owner_separates_normal_macro_and_hypershift_keys():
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
        engine = Engine(MODELS[1], profile, KeyLedger(RecordingOutput()))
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
                raise ReleaseFailed([ecodes.KEY_A], OSError('uinput broken'))

        class GoodEngine:
            model = MODELS[1]

            async def change_profile(self, _profile):
                pass

            async def cancel(self, **_kw):
                cancelled.append(True)

        bad: Any = BadEngine()
        good: Any = GoodEngine()
        await coordinator.attach('bad', bad)
        await coordinator.attach('good', good)
        await coordinator.focus_event(moved=True)
        assert cancelled == [True]
        (identity, _reason, error), = reported
        assert identity == 'bad' and error == 'Could not release KEY_A: uinput broken'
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
        daemon.sleep.ready = True
        daemon.seat.active = True

        async def noop():
            pass

        daemon.emergency.install = noop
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
        daemon.supervisor.sessions[MODELS[0]] = old_session
        daemon.supervisor.tasks[MODELS[0]] = failed_task
        await daemon.command({'command': 'enable', 'model': MODELS[0]})
        assert MODELS[0] in daemon.supervisor.requested
        assert daemon.supervisor.retries[MODELS[0]].at == 0
        assert MODELS[0] not in daemon.supervisor.tasks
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


@pytest.mark.parametrize('kind', journals.SERVICE_NAMES)
def test_the_cleanup_never_deletes_a_journal_that_still_has_something_to_restore(tmp_path, kind):
    """Older than all of the finished ones, of which there are more than are kept."""
    unfinished = UNFINISHED if kind == 'driver-mode' else sorted(journals.INTERRUPTED)
    name = journals.SERVICE_NAMES[kind]

    def journal(label, status, age):
        path = tmp_path / f'{name}-{label}.json'
        document = {'version': 1, 'kind': kind, 'status': status, 'owner': 'service', 'product': 0xE8}
        durable_json(path, document)
        path.with_suffix('.lock').touch()
        for file in (path, path.with_suffix('.lock')):
            os.utime(file, (time.time() - age, time.time() - age))
        return path, document
    owed = [journal(status, status, 90_000 + age)[0] for age, status in enumerate(unfinished)]
    damaged = tmp_path / f'{name}-damaged.json'
    damaged.write_text('{"version": 1, "status": "prepa')
    os.utime(damaged, (0, 0))
    before = {path: path.read_bytes() for path in [*owed, damaged]}
    status = 'normal-mode-restored' if kind == 'driver-mode' else 'applied-readback-verified'
    done = [journal(f'{number:02}', status, 1000 - number) for number in range(journals.KEEP + 5)]
    journals.finished(*done[-1])  # What every journal does when it ends.
    assert {path: path.read_bytes() for path in before} == before
    assert all(path.with_suffix('.lock').exists() for path in owed)
    assert [entry['path'] for entry in journals.scan_interrupted(tmp_path)] == sorted(map(str, owed))
    assert [path for path, _document in done if path.exists()] == [path for path, _document in done[-journals.KEEP:]]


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
            raise ProtocolError('Mode recovery identity or original mode is invalid')

    io = FlakyDevice()
    lease = ModeLease(io, tmp_path / 'mode-1.json')
    lease.restore = lambda: (_ for _ in ()).throw(DeviceUnavailable('gone'))
    with pytest.raises(ProtocolError) as caught:
        lease.enter()
    assert not isinstance(caught.value, DeviceUnavailable)
    assert 'rollback failed' in str(caught.value)


@pytest.mark.parametrize('lost', [DeviceUnavailable('No matching completed reply'), DeviceStatusError(1), DeviceStatusError(4)])
def test_a_mouse_that_goes_quiet_while_it_is_taken_over_is_tried_again(tmp_path, lost):
    """Its receiver answers for it, in more than one way. None of them may give the mouse up."""
    class Quiet:
        product, mode, sent = 0xE8, b'\0\0', 0

        def device_serial(self):
            if self.sent:
                raise lost
            return 'serial-1'

        def execute(self, _command):
            return self.mode

        def _exchange(self, _command):
            self.sent += 1
            raise lost
    lease = ModeLease(Quiet(), tmp_path / 'mode-1.json')
    with pytest.raises(ProtocolError) as caught:
        lease.enter()
    assert retryable_session_error(caught.value) and lease.owed


def test_a_mouse_that_restarts_while_it_is_taken_over_is_tried_again(tmp_path):
    class Restarted:
        product = 0xE8

        def device_serial(self):
            return 'serial-1'

        def execute(self, _command):
            return b'\0\0'

        def _exchange(self, _command):
            """It took the command, and then started again in normal mode."""
    lease = ModeLease(Restarted(), tmp_path / 'mode-1.json')
    with pytest.raises(ProtocolError, match='readback mismatch') as caught:
        lease.enter()
    assert retryable_session_error(caught.value) and not lease.owed
