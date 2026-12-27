"""A mouse that goes away while the service changes it by itself.

The service puts a saved DPI back at a start and after a sleep, and sets a
profile's polling rate. Nobody asked for those writes, and the next session
makes them again. A DPI button is pressed again. So a lost link must neither
take the mouse away for good nor leave a journal that asks to be restored.
"""

import asyncio
import json
import threading
from types import SimpleNamespace

import pytest

import gillete.device_session as sessions
from gillete import hardware, profile_polling, recovery
from gillete.bindings import Location
from gillete.device_controls import Controls
from gillete.journaled_write import by_itself
from gillete.journals import KEEP, SUPERSEDED, scan_interrupted
from gillete.model import MODELS
from gillete.protocol import DeviceStatusError, DeviceUnavailable, ProtocolError, RecoveryRequired, WriteInterrupted
from gillete.service import Daemon
from mouse_helpers import saved_mouse
from service_helpers import Awake, fake_mouse, keys_store, MOTION, SettingsMouse, until


V2 = MODELS[0]
DPI, STAGES, POLLING = (4, 5), (4, 6), (0, 5)


class Mouse(SettingsMouse):
    """Loses its link right after it took the write `lose_at`, or answers it with another value."""
    lose_at: tuple[int, int] | None = None
    gone = stuck = False

    def __enter__(self): return self
    def __exit__(self, *_): return None

    def check(self):
        if self.gone:
            raise DeviceStatusError(4)

    def device_serial(self):
        self.check()
        return super().device_serial()

    def require_normal_mode(self):
        assert self.execute(SimpleNamespace(category=0, operation=0x84)) == bytes(2)

    def execute(self, command):
        self.check()
        fixed = {(5, 0x80): b'\1', (5, 0x81): b'\1\1', (7, 0x80): b'\0\xff', (0, 0xB9): b'\3'}
        return fixed.get((command.category, command.operation)) or super().execute(command)

    def _exchange(self, command):
        self.check()
        key = command.category, command.operation
        if key == (0, 4):
            self.values[(0, 0x84)] = command.payload
        elif key in self.GETTERS:
            super()._exchange(command)
            if self.stuck:
                self.values[(4, 0x85)] = b'\1\0\x64\0\x64\0\0'  # 100 x 100, whatever it is told.
            if key == self.lose_at:
                self.gone, self.lose_at = True, None
                self.check()
        return self.execute(command) if command.operation >= 0x80 else None


def journals(directory):
    return [json.loads(path.read_text()) for path in sorted(directory.glob('settings-*.json'))]


@pytest.mark.parametrize('lose_at', [DPI, STAGES])
def test_a_link_lost_while_the_saved_dpi_is_put_back_at_a_start(tmp_path, monkeypatch, lose_at):
    async def check():
        daemon = Daemon(keys_store(tmp_path))
        daemon.coordinator.available = True
        mouse = Mouse()
        mouse.values[(0, 0x84)] = bytes(2)
        mouse.lose_at = lose_at
        fake = fake_mouse(monkeypatch, daemon, tmp_path)
        monkeypatch.setattr(sessions, 'transport', lambda *_: mouse)
        monkeypatch.setattr(sessions, 'Controls', Controls)

        async def run(until_done):
            session, writer = fake.make()
            session.dpi_target = lambda: (800, 800)
            task = asyncio.create_task(session.run())
            try:
                await until_done(session, task)
            finally:
                session.stop_requested.set()
                await asyncio.wait_for(task, 15)
                writer.close()
            return session

        async def ended(_session, task):
            await until(task.done)

        async def ready(session, _task):
            await until(lambda: session.ready)
        first = await run(ended)
        assert 'went away while it was being changed' in first.error
        assert first.retryable
        state = tmp_path / 'state'
        assert [document['status'] for document in journals(state)] == [SUPERSEDED]
        assert not [entry for entry in scan_interrupted(state) if entry['kind'] == 'device-settings']
        # The mouse is back: the next session finishes the job.
        mouse.gone, mouse.values[(0, 0x84)] = False, bytes(2)
        second = await run(ready)
        assert not second.error and not second.action_error
        assert mouse.dpi() == (800, 800) and mouse.stages().active == 2
        assert not [entry for entry in scan_interrupted(state) if entry['kind'] == 'device-settings']
    asyncio.run(check())


async def collected(mouse):
    """The session has ended, and the supervisor has decided what becomes of the mouse."""
    await until(mouse.task.done)
    async with mouse.daemon.supervisor.books:
        await mouse.daemon.supervisor.collect(V2, mouse.task)
    return V2 in mouse.daemon.supervisor.requested


def with_settings(mouse, tmp_path):
    """Real settings registers behind the session's fake transport, and the real Controls on top."""
    registers, io = Mouse(), mouse.io
    execute, exchange, serial = io.execute, io._exchange, io.device_serial
    known = {*Mouse.GETTERS, *Mouse.GETTERS.values()}

    def through(inner, own):
        def call(command):
            registers.check()
            return (own if (command.category, command.operation) in known else inner)(command)
        return call

    def device_serial():
        registers.check()
        return serial()
    io.execute, io._exchange = through(execute, registers.execute), through(exchange, registers._exchange)
    io.device_serial = device_serial
    mouse.daemon.supervisor.requested.add(V2)
    (tmp_path / 'journals').mkdir()
    return registers, Controls(io, SimpleNamespace(serial='test', active=1), tmp_path / 'journals')


@pytest.mark.parametrize('stuck', [False, True])
def test_a_link_lost_while_the_saved_dpi_is_put_back_after_a_sleep(tmp_path, monkeypatch, stuck):
    """A mouse that does answer, but keeps another DPI, still needs a person."""
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            registers, mouse.session.controls = with_settings(mouse, tmp_path)
            mouse.session.dpi_target = lambda: (800, 800)
            await mouse.sleep()
            registers.stuck, registers.lose_at = stuck, None if stuck else DPI
            mouse.writers['00'].send(MOTION)
            assert await collected(mouse) is not stuck
            status, = (document['status'] for document in journals(tmp_path / 'journals'))
            assert status == ('restore-required' if stuck else SUPERSEDED)
            assert len(scan_interrupted(tmp_path / 'journals')) == stuck
            assert ('recovery required' if stuck else 'went away') in mouse.session.error
    asyncio.run(check())


@pytest.mark.parametrize('lose_at', [STAGES, DPI])
def test_a_link_lost_while_a_button_changes_the_dpi_does_not_give_the_mouse_up(monkeypatch, tmp_path, lose_at):
    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            registers, mouse.session.controls = with_settings(mouse, tmp_path)
            registers.lose_at = lose_at
            await mouse.session.enqueue('dpi', 'up')
            assert await collected(mouse) and mouse.session.retryable
            assert 'went away while it was being changed' in mouse.session.error
            assert [document['status'] for document in journals(tmp_path / 'journals')] == [SUPERSEDED]
            assert not scan_interrupted(tmp_path / 'journals')
    asyncio.run(check())


def test_a_receiver_pulled_out_during_a_polling_write_is_not_given_up(tmp_path, monkeypatch):
    """The reader notices first and cancels the write, which then fails in its worker thread."""
    for name in ('STEP_UP_SECONDS', 'STEP_DOWN_SECONDS'):
        monkeypatch.setattr(profile_polling, name, .01)

    async def check():
        async with Awake(monkeypatch, tmp_path) as mouse:
            session = mouse.session
            registers, controls = with_settings(mouse, tmp_path)
            session.controls.set_polling = controls.set_polling  # The running worker holds this object.
            writing, unplugged, exchange = threading.Event(), threading.Event(), mouse.io._exchange

            def slow(command):
                if (command.category, command.operation) == POLLING and not writing.is_set():
                    writing.set()
                    assert unplugged.wait(15)
                    registers.gone = True
                return exchange(command)
            mouse.io._exchange = slow
            session.polling.current, session.polling_target = 1000, lambda _profile: 125
            session.polling.changed.set()
            await until(writing.is_set)
            session.fail(DeviceUnavailable('Mouse input disconnected'))
            await until(lambda: not session.ready)
            unplugged.set()
            assert await collected(mouse)
            assert session.error.startswith('Mouse input disconnected')
            assert [document['status'] for document in journals(tmp_path / 'journals')] == [SUPERSEDED]
            assert session.polling_writes  # The next session waits before it wears the flash again.
    asyncio.run(check())


def test_a_mouse_that_restarted_in_normal_mode_during_the_write_is_changed_again_later(tmp_path):
    """It answers, so the rollback reaches it, but it is not in driver mode any more."""
    mouse = Mouse()

    class Restarted(Mouse):
        def _exchange(self, command):
            mouse.values[(0, 0x84)] = bytes(2)
            raise DeviceUnavailable('No matching completed reply')
    mouse.__class__ = Restarted
    controls = Controls(mouse, SimpleNamespace(serial='test', active=1), tmp_path)
    with pytest.raises(WriteInterrupted, match='input mode changed'):
        by_itself(controls.set_dpi, (800, 800))
    assert not scan_interrupted(tmp_path)
    # Someone who asked for the same change is told about the journal instead.
    mouse.values[(0, 0x84)] = b'\3\0'
    with pytest.raises(RecoveryRequired) as failed:
        controls.set_dpi((800, 800))
    entry, = scan_interrupted(tmp_path)
    assert entry['path'] == str(failed.value.journal) and entry['status'] == 'restore-required'


def test_journals_of_interrupted_changes_are_cleaned_up_like_finished_ones(tmp_path):
    mouse = Mouse()
    controls = Controls(mouse, SimpleNamespace(serial='test', active=1), tmp_path)
    for attempt in range(KEEP + 3):
        mouse.gone, mouse.lose_at = False, DPI
        with pytest.raises(WriteInterrupted):
            by_itself(controls.set_dpi, (800 + attempt, 800))
    assert [document['status'] for document in journals(tmp_path)] == [SUPERSEDED] * KEEP


def test_a_journal_that_cannot_be_closed_stays_listed(tmp_path, monkeypatch):
    mouse = Mouse()
    mouse.lose_at = DPI
    controls = Controls(mouse, SimpleNamespace(serial='test', active=1), tmp_path)

    def full(*_):
        raise OSError(28, 'No space left on device')
    monkeypatch.setattr('gillete.journaled_write.read_journal', full)
    with pytest.raises(WriteInterrupted):
        by_itself(controls.set_dpi, (800, 800))
    assert len(scan_interrupted(tmp_path)) == 1


def test_saving_to_the_mouse_and_restoring_a_journal_wait_until_the_service_released_it(monkeypatch, tmp_path):
    """A session between two tries has no lock on the mouse, and goes on with the bindings it read before."""
    mouse, device, profile = saved_mouse(monkeypatch)
    snapshot, asked = hardware.inspect(device), []

    def busy(model):
        asked.append(model)
        raise ProtocolError('Disable software control for this mouse')
    journal = tmp_path / 'save.json'
    with monkeypatch.context() as held:
        held.setattr(hardware, 'require_idle', busy)
        with pytest.raises(ProtocolError, match='Disable software control'):
            hardware.apply(device, snapshot, profile, journal)
        assert not mouse.writes and not journal.exists()
    hardware.apply(device, snapshot, profile, journal)
    saved = mouse.values[Location(1, 0x4b, 0)]
    with monkeypatch.context() as held:
        held.setattr(recovery, 'require_idle', busy)
        with pytest.raises(ProtocolError, match='Disable software control'):
            recovery.restore(device, journal)
        assert mouse.values[Location(1, 0x4b, 0)] == saved
    recovery.restore(device, journal)
    assert mouse.values[Location(1, 0x4b, 0)] != saved and asked == [device.model] * 2
