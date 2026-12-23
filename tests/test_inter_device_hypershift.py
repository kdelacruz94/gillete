"""Inter-Device HyperShift: the trigger on one mouse switches the layer of the other, which may have none."""
import asyncio

from evdev import ecodes as E
import pytest

from gillete.model import Action, Layers, MODELS, Profile
from gillete.profiles import Configuration, ProfileStore
from gillete.service import Daemon
from service_helpers import attached_session, fake_mouse, keys, PRESS, RELEASE, until, until_ready

V2, V3 = MODELS
TRIGGER = Action('hypershift', playback='held')


def shifted_profile(identifier='default', name='Game'):
    """side_1 does something else on HyperShift, which only the V3 has a button for."""
    return Profile(identifier, name,
                   Layers(normal={'side_1': Action('keys', keys=('KEY_A',))},
                          shifted={'side_1': Action('keys', keys=('KEY_B',))}),
                   {V3: Layers(normal={'ring_finger': TRIGGER})})


def both_mice(tmp_path, monkeypatch, profiles, *, shared=True):
    """A daemon with a running V2 (a real session on faked hardware) and a V3 that is ready."""
    store = ProfileStore(tmp_path / 'profiles.json')
    store.save(Configuration(profiles={profile.id: profile for profile in profiles}), expected_revision=0)
    daemon = Daemon(store)
    daemon.sleep.ready = daemon.coordinator.available = True
    daemon.preferences.set_inter_device_hypershift(shared)
    mouse = fake_mouse(monkeypatch, daemon, tmp_path)
    daemon.session_factory = mouse.factory
    session = daemon.supervisor.sessions[V2] = daemon.create_session(V2, mouse.device)
    other = attached_session(daemon, V3, tmp_path)
    other.ready = True
    daemon.supervisor.tasks[V2] = asyncio.create_task(session.run())
    return daemon, session, other, mouse.made[0][1]


def switch(daemon, enabled):
    return daemon.command({'command': 'inter-device-hypershift', 'settings': {'enabled': enabled}})


async def end(daemon, session):
    session.stop_requested.set()
    await asyncio.wait_for(daemon.supervisor.tasks[V2], 15)


def test_a_mouse_without_a_trigger_runs_its_layer_from_the_other_mouse(tmp_path, monkeypatch):
    async def check():
        daemon, session, other, writer = both_mice(tmp_path, monkeypatch, [shifted_profile()])
        await until_ready(daemon, session)
        await other.engine.press('ring_finger')
        writer.send(PRESS)
        await until(lambda: session.output.events)
        writer.send(RELEASE)
        await other.engine.release('ring_finger')
        await until(lambda: keys(session) == [1, 0])
        writer.send(PRESS)
        await until(lambda: keys(session) == [1, 0, 1])
        shifted, _, normal = [code for kind, code, _ in session.output.events if kind == 'key']
        assert (shifted, normal) == (E.KEY_B, E.KEY_A)
        await end(daemon, session)
    asyncio.run(check())


def test_the_same_profile_is_refused_while_the_mice_do_not_share_the_layer(tmp_path, monkeypatch):
    async def check():
        daemon, session, _, _ = both_mice(tmp_path, monkeypatch, [shifted_profile()], shared=False)
        await asyncio.wait_for(daemon.supervisor.tasks[V2], 15)
        assert 'Assign HyperShift to a button' in session.error and not session.ready
    asyncio.run(check())


@pytest.mark.parametrize('how', ['pin', 'reload'])
def test_a_profile_with_the_other_mouses_trigger_can_be_put_into_effect_live(tmp_path, monkeypatch, how):
    async def check():
        daemon, session, _, _ = both_mice(tmp_path, monkeypatch, [Profile('default', 'Default'), shifted_profile('game')])
        await until_ready(daemon, session)
        if how == 'pin':
            await daemon.command({'command': 'pin', 'model': V2, 'profile': 'game'})
        else:
            config = daemon.config.store.read()
            config.defaults[V2] = 'game'
            daemon.config.store.save(config, expected_revision=config.revision)
            await daemon.config.reload()
        assert session.ready and session.engine.profile.id == 'game' and not daemon.config.error
        await end(daemon, session)
    asyncio.run(check())


def test_sharing_the_layer_cannot_be_turned_off_while_a_running_mouse_needs_it(tmp_path, monkeypatch):
    """Otherwise the next edit or start would refuse the mouse for a reason nobody just touched."""
    async def check():
        daemon, session, _, _ = both_mice(tmp_path, monkeypatch, [shifted_profile()])
        await until_ready(daemon, session)
        with pytest.raises(ValueError, match='“Game” has HyperShift assignments on the Naga V2 HyperSpeed, but no'):
            await switch(daemon, False)
        assert daemon.preferences.inter_device_hypershift() and session.ready
        assert (await switch(daemon, True))['inter_device_hypershift'] is True  # Asking for what is so is fine.
        config = daemon.config.store.read()
        config.profiles['default'].overrides[V2] = Layers(normal={'dpi_up': TRIGGER})
        daemon.config.store.save(config, expected_revision=config.revision)
        await daemon.config.reload()
        assert (await switch(daemon, False))['inter_device_hypershift'] is False
        assert session.ready and not daemon.config.error
        await end(daemon, session)
    asyncio.run(check())
