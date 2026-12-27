"""Settings of a mouse that is taken over: from the request, through its running session, to the mouse and back."""

import asyncio
from contextlib import asynccontextmanager
import json

import pytest

from gillete.battery import BATTERY_QUERY
from gillete.device_controls import Controls
from gillete.model import MODELS
from gillete.service import Daemon
from gillete.settings import Stages
from fake_hardware import FakeHardwareIO
from service_helpers import keys_store, started_three

V2, V3 = MODELS
STAGES = bytes.fromhex('010202' + '0003200320' + '0000' + '0106400640' + '0000') + bytes(21)


class LiveMouse(FakeHardwareIO):
    """The settings registers, and those for DPI, polling and the mode."""

    def __init__(self, product):
        super().__init__(product, serial='test')
        self.state |= {(4, 0x85): bytes.fromhex('01064006400000'), (4, 0x86): STAGES, (0, 0xB9): b'\3',
                       (7, 0x83): (300).to_bytes(2, 'big'), (7, 0x81): b'\x33',  # 300 s and 20%.
                       (5, 0x80): b'\1', (5, 0x81): b'\1\1', (5, 0x84): b'\1'}

    def _exchange(self, command):
        written = {(4, 5): (4, 0x85), (4, 6): (4, 0x86), (0, 5): (0, 0x85)}.get((command.category, command.operation))
        if (command.category, command.operation) == (0, 4):
            self.mode = command.payload[0]
            return command.payload
        if written is None:
            return super()._exchange(command)
        self.writes.append((command.category, command.operation, command.payload))
        self.state[written] = command.payload
        return command.payload


@asynccontextmanager
async def taken_over(monkeypatch, tmp_path, model=V3, product=0xE8):
    """A real daemon and session, on a mouse in memory; ask(command, **settings) is what the editor does."""
    daemon = Daemon(keys_store(tmp_path))
    daemon.coordinator.available = True
    session, writers, _ = await started_three(monkeypatch, daemon, tmp_path, model=model, product=product)
    mouse = LiveMouse(product)
    monkeypatch.setattr(session.io, 'execute', mouse.execute)
    monkeypatch.setattr(session.io, '_exchange', mouse._exchange)
    session.lease.document['product'] = product  # started_three changes the product after the start.
    session.controls = Controls(session.io, session.snapshot, tmp_path)  # Its stand-in has none.
    session.sensor_target = daemon.create_session(model, session.device).sensor_target

    async def ask(command, **settings):
        return await daemon.command({'command': command, 'model': model, 'settings': settings})
    try:
        yield ask, mouse, session
    finally:
        for writer in writers.values():
            writer.close()
        session.stop_requested.set()
        await asyncio.gather(daemon.supervisor.tasks[model], return_exceptions=True)
    assert mouse.mode == 0 and not session.error


def test_dpi_stages_and_polling_reach_the_mouse(tmp_path, monkeypatch):
    async def check():
        async with taken_over(monkeypatch, tmp_path) as (ask, mouse, session):
            before = await ask('settings-read')
            assert before['dpi'] == [1600, 1600] and before['polling'] == 500
            assert before['stages'] == {'active': 2, 'values': [[800, 800], [1600, 1600]]}
            after = await ask('settings-apply', reviewed=before['settings'],
                              draft={'dpi': [2000, 2000], 'stages': [[800, 800], [2000, 2000]], 'polling': 1000})
            assert after['dpi'] == after['stages']['values'][1] == [2000, 2000] and after['polling'] == 1000
            assert Stages.decode(mouse.state[4, 0x86], 0xE8).values == ((800, 800), (2000, 2000))
            assert mouse.state[0, 0x85] == b'\1' and session.polling.current == 1000
            assert V3 in session.polling_writes  # The per-profile rate waits after this write.
            with pytest.raises(ValueError, match='changed'):  # Reviewed before the change above.
                await ask('settings-apply', reviewed=before['settings'], draft={'polling': 125})
            assert mouse.state[0, 0x85] == b'\1' and session.polling.current == 1000
    asyncio.run(check())


@pytest.mark.parametrize('model, product', [(V2, 0xB4), (V3, 0xE8)])
@pytest.mark.parametrize('dialog', [False, True])
def test_another_polling_rate_alone_does_not_replace_the_saved_dpi(tmp_path, monkeypatch, model, product, dialog):
    saved, path = json.dumps({'version': 1, 'mice': {model: {'dpi': [1800, 1800], 'keep_dpi': True}}}), tmp_path / 'devices.json'
    path.write_text(saved[:20])  # Still being written, so the mouse was left at its own 1600.

    async def check():
        async with taken_over(monkeypatch, tmp_path, model, product) as (ask, _, _):
            before = await ask('settings-read')
            assert before['dpi'] == [1600, 1600] and before['saved_dpi'] is None
            draft: dict = {'polling': 1000}
            if dialog:  # It sends all it shows.
                draft |= {'dpi': before['dpi'], 'stages': before['stages']['values'], 'active': before['stages']['active']}
            after = await ask('settings-apply', reviewed=before['settings'], draft=draft)
            assert after['polling'] == 1000 and after['dpi'] == [1600, 1600]
            await ask('settings-apply', reviewed=after['settings'], draft={'polling': 1000})  # Nothing left to write.
            path.write_text(saved)
            assert (await ask('settings-read'))['saved_dpi'] == [1800, 1800] and path.read_text() == saved
            # Picking the stage that is active already changes nothing on the mouse, but is a choice.
            await ask('settings-apply', reviewed=after['settings'], draft={'active': 2, 'dpi': [1600, 1600]})
            assert json.loads(path.read_text())['mice'][model]['dpi'] == [1600, 1600]
    asyncio.run(check())


def test_power_and_lighting_reach_the_mouse(tmp_path, monkeypatch):
    async def check():
        async with taken_over(monkeypatch, tmp_path) as (ask, mouse, session):
            before = await ask('power-read')
            assert (before['idle_sleep_seconds'], before['polling_hz'], before['battery_percent']) == (300, 500, 80)
            assert session.polling.current == 500 and session.battery.percent == 80 and not session.polling_writes
            after = await ask('power-apply', idle_sleep_seconds=120, chroma_effect='static', chroma_color='#22cc88', polling=125)
            assert after['outcome'] == 'applied-readback-verified'
            assert after['idle_sleep_seconds'] == 120 and after['chroma_effects']['logo']['colors'] == ['#22cc88']
            assert mouse.state[7, 0x83] == (120).to_bytes(2, 'big') and mouse.state[0, 0x85] == b'\x08'
            assert session.polling.current == 125 and V3 in session.polling_writes
            writes = len(mouse.writes)
            assert (await ask('power-apply', idle_sleep_seconds=120, polling=125))['outcome'] == 'unchanged'
            assert len(mouse.writes) == writes
    asyncio.run(check())


@pytest.mark.parametrize('model, product', [(V2, 0xB4), (V3, 0xE8)])
def test_the_battery_preset_reaches_either_mouse(tmp_path, monkeypatch, model, product):
    async def check():
        async with taken_over(monkeypatch, tmp_path, model, product) as (ask, mouse, _):
            after = await ask('power-apply', preset='max-battery')
            assert after['outcome'] == 'applied-readback-verified'
            assert after['idle_sleep_seconds'] == 60 and after['low_power_percent'] == 30
            assert mouse.state[7, 0x83] == (60).to_bytes(2, 'big')
    asyncio.run(check())


def test_scroll_and_sensor_settings_reach_the_mouse(tmp_path, monkeypatch):
    async def check():
        async with taken_over(monkeypatch, tmp_path) as (ask, mouse, _):
            before = await ask('extras-read')
            assert before['wheel_mode'] == 'tactile' and 'idle_sleep_seconds' not in before
            after = await ask('extras-apply', wheel_mode='free_spin', scroll_acceleration=True)
            assert after['outcome'] == 'applied-readback-verified' and after['wheel_mode'] == 'free_spin'
            assert mouse.state[2, 0xB0] == b'\1\1' and mouse.state[2, 0x96] == b'\1\1'
            assert mouse.state[7, 0x83] == (300).to_bytes(2, 'big')  # Nothing else.
    asyncio.run(check())


def test_the_v2_gets_its_sensor_settings_again_after_it_was_switched_off(tmp_path, monkeypatch):
    def saved():
        return json.loads((tmp_path / 'devices.json').read_text())['mice'][V2].get('sensor')

    async def check():
        async with taken_over(monkeypatch, tmp_path, V2, 0xB4) as (ask, mouse, session):
            async def switched_off():
                mouse.switched_off_and_on()
                mouse.mode = 3
                await session.restore_sensor()
                return await ask('extras-read')
            after = await ask('extras-apply', lift_off_steps=20, landing_steps=5)
            separate = after['lift_off_distance']
            assert after['smart_tracking'] is True and (separate['lift'], separate['landing']) == (20, 5)
            assert saved() == {'smart_tracking': True, 'lift_off_distance': 'separate', 'lift_off_steps': 20, 'landing_steps': 5}
            again = await switched_off()
            assert again['smart_tracking'] is True and again['lift_off_distance'] == separate
            writes = len(mouse.writes)
            await session.restore_sensor()  # It only slept.
            assert len(mouse.writes) == writes
            chosen, mouse.state[0x0B, 0x8B] = mouse.state[0x0B, 0x8B], b'\0\4\1\2'  # In Synapse, say.
            await session.restore_sensor()
            assert len(mouse.writes) == writes
            mouse.state[0x0B, 0x8B] = chosen
            after = await ask('extras-apply', lift_off_distance='low')
            assert 'notice' not in after and saved() == {'smart_tracking': True}
            assert (await switched_off())['smart_tracking'] is True
            after = await ask('extras-apply', smart_tracking=False)
            assert after['smart_tracking'] is True and 'switch the mouse off and on' in after['notice'] and saved() is None
            await ask('extras-apply', lift_off_distance='high')
            assert saved() is None  # That Smart Tracking is still on is nobody's choice.
            assert (await switched_off())['smart_tracking'] is False
    asyncio.run(check())


def test_the_v3_gets_its_sensor_settings_again_too_but_not_on_the_cable(tmp_path, monkeypatch):
    async def check():
        async with taken_over(monkeypatch, tmp_path) as (ask, mouse, session):
            separate = (await ask('extras-apply', lift_off_steps=20, landing_steps=5))['lift_off_distance']
            mouse.switched_off_and_on()
            mouse.mode, mouse.state[0x0B, 0x8B] = 3, b'\0\4\1\1'  # Whether it keeps the separate distances is not known.
            session.device.product_id, writes = 0xE7, len(mouse.writes)
            await session.restore_sensor()
            assert len(mouse.writes) == writes
            session.device.product_id = 0xE8
            await session.restore_sensor()
            again = await ask('extras-read')
            assert again['smart_tracking'] is True and again['lift_off_distance'] == separate
            after = await ask('extras-apply', smart_tracking=False, lift_off_distance='low')
            assert after['smart_tracking'] is False and 'notice' not in after and not session.sensor_target()
    asyncio.run(check())


def test_a_setting_that_cannot_be_confirmed_is_put_back_and_the_mouse_stays_taken_over(tmp_path, monkeypatch):
    async def check():
        async with taken_over(monkeypatch, tmp_path) as (ask, mouse, session):
            mouse.mismatch_setters.add((2, 0x16))
            with pytest.raises(ValueError, match='readback mismatch'):
                await ask('extras-apply', wheel_mode='free_spin', scroll_acceleration=True)
            assert mouse.state[2, 0xB0] == b'\1\0' and session.ready
            assert (await ask('extras-apply', wheel_mode='free_spin'))['wheel_mode'] == 'free_spin'
            assert mouse.execute(BATTERY_QUERY)
    asyncio.run(check())
