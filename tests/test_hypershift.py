import asyncio
from dataclasses import replace

from evdev import ecodes as E

from gillete.engine import Engine
from gillete.hypershift import availability
from gillete.macros import KeyLedger, RecordingOutput
from gillete.mapping_labels import hypershift_line
from gillete.model import Action, Layers, MODEL_CONTROLS, MODELS, Profile, sequence
from gillete.reports import Frame
from gillete.runtime import Router
from gillete.stored_actions import unresolved


def saved_defaults(model):
    return {(control, shifted): Action('disabled')
            for control in MODEL_CONTROLS[model] for shifted in (False, True)}


def test_missing_trigger_is_distinct_from_unread_or_unresolved_mouse_memory():
    profile = Profile('p', 'P', Layers(shifted={'side_1': Action('keys', keys=('KEY_F23',))}))
    assert not availability(profile, MODELS[0]).issues
    assert 'unverified' in availability(profile, MODELS[0]).message
    stored = saved_defaults(MODELS[0])
    checked = availability(profile, MODELS[0], stored)
    assert checked.issues and 'unreachable' in checked.message
    del stored['dpi_up', False]
    assert not availability(profile, MODELS[0], stored).issues
    stored['dpi_up', False] = Action('hypershift', playback='held')
    checked = availability(profile, MODELS[0], stored)
    assert not checked.issues and checked.triggers[0].inherited
    assert 'stored at last read' in checked.message
    profile.overrides[MODELS[0]] = Layers(normal={'dpi_up': Action('disabled')})
    assert availability(profile, MODELS[0], stored).issues


def test_a_toggle_is_not_said_to_be_held():
    hold, toggle = Action('hypershift', playback='held'), Action('hypershift', playback='toggle')
    for normal, model, said in (
            ({'side_12': hold}, 0, 'while Side 12 is held'),
            ({'side_12': toggle}, 0, 'after Side 12 turned HyperShift on'),
            ({'wheel_up': toggle, 'side_12': toggle}, 0, 'after Wheel up or Side 12 turned HyperShift on'),
            ({'side_12': hold, 'dpi_up': toggle}, 0, 'while Side 12 is held or after DPI up turned HyperShift on'),
            ({'ring_finger': hold}, 1, 'while Ring finger is held (unlock it first)')):
        line = hypershift_line(Profile('p', 'P', Layers(normal=normal)), MODELS[model], saved_defaults(MODELS[model]))
        assert line == 'Showing what buttons do ' + said


def test_a_trigger_on_another_mouse_makes_the_layer_reachable_and_is_named():
    profile = Profile('p', 'P', Layers(shifted={'side_1': Action('keys', keys=('KEY_F23',))}))
    stored = saved_defaults(MODELS[0])
    checked = availability(profile, MODELS[0], stored, shared=True)
    assert not checked.issues and 'other mouse' in checked.message
    assert hypershift_line(profile, MODELS[0], stored, shared=True).endswith('is active on the other mouse')
    assert 'can’t be reached' in hypershift_line(profile, MODELS[0], stored)
    # It excuses nothing else, and the mouse's own trigger is still the one that is named.
    profile.common.normal.update(wheel_up=Action('hypershift', playback='held'), dpi_up=Action('hypershift', playback='held'))
    checked = availability(profile, MODELS[0], stored, shared=True)
    assert len(checked.issues) == 1 and 'each scroll event' in checked.issues[0]
    assert checked.message.startswith('HyperShift trigger: DPI up')


def test_shared_profiles_respect_model_specific_controls_and_trigger_overrides():
    profile = Profile('p', 'P', Layers(normal={'ring_finger': Action('hypershift', playback='held')},
                                      shifted={'side_1': Action('keys', keys=('KEY_1',))}))
    assert availability(profile, MODELS[0], saved_defaults(MODELS[0])).issues
    assert not availability(profile, MODELS[1], saved_defaults(MODELS[1])).issues
    profile.overrides[MODELS[0]] = Layers(normal={'dpi_up': Action('hypershift', playback='toggle')})
    assert not availability(profile, MODELS[0], saved_defaults(MODELS[0])).issues
    only_v3 = Profile('v3', 'V3', Layers(shifted={'ring_finger': Action('keys', keys=('KEY_A',))}))
    assert not availability(only_v3, MODELS[0], saved_defaults(MODELS[0])).issues
    assert availability(only_v3, MODELS[1], saved_defaults(MODELS[1])).issues


def test_wheel_pulses_refuse_held_macros_and_turbo_on_either_layer_and_respect_overrides():
    profile = Profile('p', 'P', Layers(normal={'side_1': Action('hypershift', playback='held')}))
    profile.common.normal['wheel_up'] = replace(sequence(('KEY_A',)), playback='held')
    profile.common.shifted['wheel_down'] = Action('turbo', keys=('KEY_B',), playback='held')
    issues = availability(profile, MODELS[0]).issues
    assert len(issues) == 2
    assert 'Wheel up' in issues[0] and 'macro' in issues[0]
    assert 'Wheel down' in issues[1] and 'turbo' in issues[1]
    profile.overrides[MODELS[0]] = Layers(normal={'wheel_up': sequence(('KEY_C',))},
                                         shifted={'wheel_down': Action('turbo', keys=('KEY_D',), playback='toggle')})
    assert not availability(profile, MODELS[0]).issues
    assert availability(profile, MODELS[1]).issues == issues


def test_held_scroll_cannot_activate_layer_but_software_toggle_can_and_cancel_resets_it():
    async def check():
        profile = Profile('p', 'P', Layers(normal={'wheel_up': Action('hypershift', playback='held')},
                                          shifted={'side_1': Action('keys', keys=('KEY_F23',))}))
        stored = saved_defaults(MODELS[1])
        assert 'each scroll event' in availability(profile, MODELS[1], stored).message
        profile.common.normal['wheel_up'] = Action('hypershift', playback='toggle')
        assert not availability(profile, MODELS[1], stored).issues
        output = RecordingOutput()
        engine = Engine(MODELS[1], profile, KeyLedger(output), stored=stored)
        router = Router(engine)
        pulse = Frame('pointer', pulses=(('wheel_up', 1),))
        await router.feed(pulse)
        await router.feed(Frame('side', frozenset({'side_1'})))
        assert engine.shifted and output.events == [('key', E.KEY_F23, 1)]
        await router.feed(pulse)
        assert not engine.shifted
        await router.feed(Frame('side'))
        assert output.events[-1] == ('key', E.KEY_F23, 0)
        await router.feed(pulse)
        assert engine.shifted
        await engine.cancel()
        assert not engine.shifted and not engine.ledger.holders
        await router.close()
    asyncio.run(check())


def test_inherited_trigger_remains_usable_under_another_shift_without_overwriting_stored_actions():
    async def check():
        profile = Profile('p', 'P', Layers(normal={'top_front': Action('hypershift', playback='held')},
                            shifted={'ring_finger': Action('keys', keys=('KEY_X',)),
                                     'side_12': Action('keys', keys=('KEY_F23',))}))
        stored = saved_defaults(MODELS[1])
        stored['ring_finger', False] = Action('hypershift', playback='held')
        del stored['ring_finger', True]  # Opaque shifted descriptor is never executed for a trigger.
        assert not unresolved(profile, MODELS[1], stored)
        output = RecordingOutput()
        engine = Engine(MODELS[1], profile, KeyLedger(output), stored=stored)
        router = Router(engine)
        for controls in ({'top_front'}, {'top_front', 'ring_finger'}, {'ring_finger'}):
            await router.feed(Frame('vendor', frozenset(controls)))
        await router.feed(Frame('side', frozenset({'side_12'})))
        await router.feed(Frame('vendor'))
        assert not engine.shifted
        await router.feed(Frame('side'))
        assert output.events == [('key', E.KEY_F23, 1), ('key', E.KEY_F23, 0)]
        assert ('ring_finger', True) not in stored
        assert profile.common.shifted['ring_finger'].keys == ('KEY_X',)
        await router.close()
    asyncio.run(check())


def test_held_hypershift_stays_on_when_a_shifted_button_changes_the_window():
    """Holding it and pressing a button that switches workspaces worked once per hold."""
    async def check():
        def profile(name, **normal):
            return Profile(name, name, Layers(normal=normal, shifted={'dpi_up': Action('keys', keys=('KEY_RIGHT',))}))
        trigger, held, output = Action('hypershift', playback='held'), [], RecordingOutput()
        stored = saved_defaults(MODELS[1]) | {('ring_finger', False): trigger}
        engine = Engine(MODELS[1], profile('a', ring_finger=trigger), KeyLedger(output), stored=stored)
        engine.on_hold_changed = lambda: held.append(engine.shifted)
        await engine.press('ring_finger')
        for change in (engine.cancel, engine.cancel, lambda: engine.change_profile(profile('stored'))):
            await engine.press('dpi_up')
            await change()  # Before the button is up again.
            await engine.release('dpi_up')
            assert engine.shifted
        assert output.events == [('key', E.KEY_RIGHT, 1), ('key', E.KEY_RIGHT, 0)] * 3 and held == [True]
        await engine.release('ring_finger')
        assert not engine.shifted and held == [True, False]

        await engine.press('ring_finger')
        await engine.change_profile(profile('other', ring_finger=Action('keys', keys=('KEY_X',))))
        assert not engine.shifted and held[2:] == [True, False]
        await engine.press('ring_finger')  # Still the same hold.
        assert len(output.events) == 6
        await engine.release('ring_finger')
        await engine.press('ring_finger')
        assert output.events[6:] == [('key', E.KEY_X, 1)]
        await engine.release('ring_finger')

        await engine.change_profile(profile('a', ring_finger=trigger))
        await engine.press('ring_finger')
        await engine.disconnect()
        assert not engine.shifted and not engine.shift_holders and not engine.ledger.holders
    asyncio.run(check())
