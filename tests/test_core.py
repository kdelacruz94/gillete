import asyncio
from copy import deepcopy
from dataclasses import replace

from evdev import ecodes as E
import pytest

from gillete.engine import Engine
from gillete.examples import example_profiles
from gillete.macros import KeyLedger, MacroRunner, RecordingOutput, pause_after
from gillete.model import Action, ConfigurationError, Layers, MODELS, Profile, Step, sequence
from gillete.profiles import Configuration, ConflictError, ProfileStore, Rule, Window
from gillete.recorder import Recorder
from narrowing import present
from session_helpers import FakeSession


def run(coro):
    return asyncio.run(coro)


async def settle(runner):
    if runner.jobs:
        await asyncio.wait_for(asyncio.gather(*list(runner.jobs.values())), timeout=15)


@pytest.mark.parametrize("index,expected", [
    (0, [(E.KEY_LEFTALT, 1), (E.KEY_H, 1), (E.KEY_H, 0), (E.KEY_LEFTALT, 0),
         (E.KEY_O, 1), (E.KEY_O, 0), (E.KEY_A, 1), (E.KEY_A, 0)]),
    (1, [(E.KEY_LEFTCTRL, 1), (E.KEY_K, 1), (E.KEY_K, 0), (E.KEY_LEFTCTRL, 0),
         (E.KEY_M, 1), (E.KEY_M, 0)]),
    (2, [(E.KEY_LEFTCTRL, 1), (E.KEY_B, 1), (E.KEY_B, 0), (E.KEY_LEFTCTRL, 0),
         (E.KEY_LEFTALT, 1), (E.KEY_S, 1), (E.KEY_S, 0), (E.KEY_LEFTALT, 0)]),
])
def test_user_sequences_release_modifiers_between_chords(index, expected):
    async def check():
        output = RecordingOutput()
        runner = MacroRunner(KeyLedger(output))
        action = example_profiles()[index].common.normal["side_1"]
        await runner.start("test", action)
        await settle(runner)
        assert [(c, v) for _, c, v in output.events] == expected
        assert not runner.ledger.owners
    run(check())


def test_cancel_during_long_delay_releases_chord_without_executing_tail():
    async def check():
        output = RecordingOutput()
        runner = MacroRunner(KeyLedger(output))
        action = Action("macro", steps=(Step("down", key="KEY_LEFTCTRL"),
                        Step("wait", milliseconds=60000), Step("up", key="KEY_LEFTCTRL"),
                        Step("down", key="KEY_A"), Step("up", key="KEY_A")))
        await runner.start("job", action)
        await asyncio.sleep(0.01)
        await asyncio.wait_for(runner.cancel_all(), 15)
        assert output.events == [("key", E.KEY_LEFTCTRL, 1), ("key", E.KEY_LEFTCTRL, 0)]
        assert not runner.jobs and not runner.ledger.owners
    run(check())


def test_cancel_one_macro_does_not_release_another_actions_modifier():
    async def check():
        output = RecordingOutput()
        ledger = KeyLedger(output)
        ledger.down("held", E.KEY_LEFTCTRL)
        runner = MacroRunner(ledger)
        await runner.start("macro", sequence(("KEY_LEFTCTRL", "KEY_K"), press_ms=500))
        await asyncio.sleep(0.01)
        await runner.cancel("macro")
        assert ("key", E.KEY_LEFTCTRL, 0) not in output.events
        assert ("key", E.KEY_K, 0) in output.events
        ledger.release("held")
        assert output.events[-1] == ("key", E.KEY_LEFTCTRL, 0)
    run(check())


def test_wow_toggle_runs_after_release_and_second_press_stops():
    async def check():
        output = RecordingOutput()
        engine = Engine(MODELS[0], example_profiles()[3], KeyLedger(output))
        await engine.press("side_1")
        await engine.release("side_1")
        await asyncio.sleep(0.24)
        assert sum(v == 1 for _, _, v in output.events) >= 2
        await engine.press("side_1")
        count = len(output.events)
        await asyncio.sleep(0.15)
        assert len(output.events) == count
        assert not engine.macros.jobs and not engine.ledger.holders
    run(check())


@pytest.mark.parametrize('playback, rounds', [('once', 1), ('count', 2)])
def test_a_second_press_starts_a_macro_that_still_plays_from_the_beginning(playback, rounds):
    async def check():
        output = RecordingOutput()
        steps = (Step('down', key='KEY_A'), Step('wait', milliseconds=30), Step('up', key='KEY_A'),
                 Step('down', key='KEY_B'), Step('up', key='KEY_B'))
        action = Action('macro', steps=steps, playback=playback, count=rounds)
        engine = Engine(MODELS[0], Profile('p', 'P', Layers(normal={'side_1': action})), KeyLedger(output))
        for _ in range(2):  # The second one while the first still waits with A down.
            await engine.press('side_1')
            await engine.release('side_1')
            await asyncio.sleep(0)
        await settle(engine.macros)
        whole = [(E.KEY_A, 1), (E.KEY_A, 0), (E.KEY_B, 1), (E.KEY_B, 0)]
        assert [(code, value) for _, code, value in output.events] == whole[:2] + whole * rounds
        assert not engine.macros.jobs and not engine.ledger.holders
    run(check())


def test_cancel_disarms_held_turbo_until_release_and_fresh_press():
    async def check():
        output = RecordingOutput()
        profile = example_profiles()[3]
        profile.common.normal["side_1"] = replace(profile.common.normal["side_1"], playback="held")
        engine = Engine(MODELS[0], profile, KeyLedger(output))
        await engine.press("side_1")
        await asyncio.sleep(0.01)
        await engine.cancel()
        count = len(output.events)
        await engine.press("side_1")
        await asyncio.sleep(0.01)
        assert len(output.events) == count
        await engine.release("side_1")
        await engine.press("side_1")
        await asyncio.sleep(0.01)
        assert len(output.events) > count
        await engine.disconnect()
        assert not engine.ledger.holders
    run(check())


def test_hypershift_preserves_pressed_mapping_through_shift_release():
    async def check():
        output = RecordingOutput()
        p = Profile("p", "Test", Layers(
            {"dpi_up": Action("hypershift", playback="held"), "side_1": Action("keys", keys=("KEY_1",))},
            {"side_1": Action("keys", keys=("KEY_LEFTCTRL", "KEY_K"))}))
        engine = Engine(MODELS[0], p, KeyLedger(output))
        await engine.press("dpi_up")
        await engine.press("side_1")
        await engine.release("dpi_up")
        assert not engine.shifted
        await engine.release("side_1")
        assert output.events == [("key", E.KEY_LEFTCTRL, 1), ("key", E.KEY_K, 1),
                                 ("key", E.KEY_K, 0), ("key", E.KEY_LEFTCTRL, 0)]
    run(check())


def test_device_overrides_do_not_relocate_ring_finger():
    profile = example_profiles()[0]
    assert profile.resolve(MODELS[1], "ring_finger").kind == "hypershift"
    assert profile.resolve(MODELS[0], "dpi_up").kind == "hypershift"
    with pytest.raises(ConfigurationError):
        profile.resolve(MODELS[0], "ring_finger")
    assert profile.resolve(MODELS[0], "side_1", shifted=True) == profile.common.normal["side_1"]


@pytest.mark.parametrize('latched', [False, True])
def test_a_toggled_layer_that_a_window_change_turns_off_says_so(latched):
    async def check():
        told, profile = [], Profile('p', 'P', Layers(normal={'side_1': Action('hypershift', playback='toggle')}))
        engine = Engine(MODELS[0], profile, KeyLedger(RecordingOutput()))
        engine.on_shift_toggled = told.append
        if latched:
            await engine.press('side_1')
            await engine.release('side_1')
        await engine.cancel()  # What the service does when another window gets the focus.
        assert not engine.shifted and told == ([True, False] if latched else [])
        await engine.cancel()
        assert len(told) == (2 if latched else 0)
    run(check())


def test_profile_switch_cancels_toggle_and_releases_outputs():
    async def check():
        output = RecordingOutput()
        engine = Engine(MODELS[0], example_profiles()[3], KeyLedger(output))
        await engine.press("side_1")
        await engine.release("side_1")
        await asyncio.sleep(0.01)
        await engine.change_profile(Profile("new", "New"))
        count = len(output.events)
        await asyncio.sleep(0.12)
        assert len(output.events) == count and not engine.ledger.holders
    run(check())


def test_keys_held_by_a_button_are_released_when_the_profile_changes():
    """The focus can move to another window while the button is down. Its release comes too late for them."""
    async def check():
        output = RecordingOutput()
        held = Profile('held', 'Held', Layers(normal={'side_1': Action('keys', keys=('KEY_LEFTSHIFT', 'KEY_W'))}))
        engine = Engine(MODELS[0], held, KeyLedger(output))
        await engine.press('side_1')
        assert output.events == [('key', E.KEY_LEFTSHIFT, 1), ('key', E.KEY_W, 1)]
        await engine.change_profile(Profile('new', 'New'))
        assert output.events[2:] == [('key', E.KEY_W, 0), ('key', E.KEY_LEFTSHIFT, 0)] and not engine.ledger.holders
        await engine.release('side_1')
        assert len(output.events) == 4 and not engine.ledger.owners
    run(check())


def test_finite_repeat_and_held_cancel_before_first_scheduled_step():
    async def check():
        output = RecordingOutput()
        runner = MacroRunner(KeyLedger(output))
        action = replace(sequence(("KEY_A",), press_ms=1), playback="count", count=3, interval_ms=1)
        await runner.start("finite", action)
        await settle(runner)
        assert output.events == [("key", E.KEY_A, v) for _ in range(3) for v in (1, 0)]
        before = list(output.events)
        await runner.start("never", action)
        await runner.cancel("never")
        assert output.events == before and not runner.ledger.owners
    run(check())


def test_profile_rules_pins_and_default_roundtrip(tmp_path):
    store = ProfileStore(tmp_path / "profiles.json")
    config = store.read()
    config.profiles.update({p.id: p for p in example_profiles()})
    config.rules = [Rule("vscode-example", app_class="code"),
                    Rule("herdr-example", app_class="code", title="*Herdr*", priority=10)]
    assert config.select(MODELS[0], Window("0x1", "code", "Herdr project")).id == "herdr-example"
    assert config.select(MODELS[0], Window("0x2", "unknown")).id == "default"
    config.pinned[MODELS[0]] = "excel-example"
    store.save(config, expected_revision=0)
    reloaded = store.read()
    assert reloaded.select(MODELS[0], Window("0x1", "code")).id == "excel-example"
    assert reloaded.select(MODELS[1], Window("0x1", "code")).id == "vscode-example"
    assert store.path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(ConflictError):
        store.save(config, expected_revision=0)


def test_corrupt_configuration_is_not_replaced_with_defaults(tmp_path):
    store = ProfileStore(tmp_path / "profiles.json")
    store.path.write_text('{"profiles": invalid}')
    with pytest.raises(ConfigurationError):
        store.read()
    with pytest.raises(ConfigurationError):
        store.save(Configuration(), expected_revision=0)
    assert store.path.read_text() == '{"profiles": invalid}'


def test_import_validates_macro_balance_profile_references_and_unknown_versions():
    with pytest.raises(ConfigurationError):
        Action("macro", steps=(Step("down", key="KEY_A"),))
    with pytest.raises(ConfigurationError):
        Action("macro", steps=(Step("up", key="KEY_A"),))
    config = Configuration().json()
    config["version"] = 2
    with pytest.raises(ConfigurationError):
        Configuration.parse(config)
    config["version"] = 1
    config["pinned"][MODELS[0]] = "missing"
    with pytest.raises(ConfigurationError):
        Configuration.parse(config)


def test_recorder_timing_and_ignore_preexisting_keys_and_pointer_motion():
    recorder = Recorder()
    recorder.feed(E.EV_KEY, E.KEY_LEFTCTRL, 0, 0)  # Already held before recording.
    recorder.feed(E.EV_KEY, E.KEY_LEFTALT, 1, 1)
    recorder.feed(E.EV_REL, E.REL_X, 20, 1.01)
    recorder.feed(E.EV_KEY, E.KEY_H, 1, 1.05)
    recorder.feed(E.EV_KEY, E.KEY_H, 2, 1.06)  # OS repeat does not duplicate downs.
    recorder.feed(E.EV_KEY, E.KEY_H, 0, 1.10)
    action = recorder.finish()  # Auto-balance Ctrl/etc when stopping during a hold.
    assert [s.key for s in action.steps if s.kind == "down"] == ["KEY_LEFTALT", "KEY_H"]
    assert [s.milliseconds for s in action.steps if s.kind == "wait"] == [50, 50]
    assert action.steps[-1] == Step("up", key="KEY_LEFTALT")
    assert all(s.kind != "relative" for s in action.steps)


def test_launch_uses_argument_vector_not_shell_or_window_strings():
    async def check():
        seen = []
        async def launch(action):
            seen.append(action.argv)
        action = Action("launch", argv=("/usr/bin/echo", "$(touch /tmp/never-execute)"))
        engine = Engine(MODELS[0], Profile("p", "P", Layers({"side_1": action})),
                        KeyLedger(RecordingOutput()), launch=launch)
        await engine.press("side_1")
        assert seen == [action.argv]
    run(check())


NESTED = {"nested": [[[{"deeper": [1, 2, 3]}]]]}
STRAY = {"target": NESTED, "value": 1e308, "axis": [1, 2], "argv": [1, {}],
         "steps": [{"kind": "wait", "milliseconds": 1}] * 20_000, "desktop_id": ["not", "text"]}


@pytest.mark.parametrize("name", sorted(STRAY))
def test_unused_action_fields_are_reset_before_parsing(name):
    action = Action.parse({"kind": "keys", "keys": ["KEY_A"], name: STRAY[name]})
    assert action == Action("keys", keys=("KEY_A",))


def test_profiles_are_copied_and_resolved_without_new_actions():
    # Checking what every button does runs beside the pointer, for every profile a button can reach.
    macro = Action('macro', steps=(Step('wait', milliseconds=1),))
    profile = Profile('p', 'P', Layers({'side_1': macro}))
    copy = deepcopy(profile)
    assert copy == profile and copy.common.normal is not profile.common.normal and copy.common.normal['side_1'] is macro
    assert profile.resolve(MODELS[0], 'side_2') is profile.resolve(MODELS[1], 'side_3', True)


def test_all_stray_action_fields_at_once_parse_to_a_clean_keys_action():
    action = Action.parse({"kind": "keys", "keys": ["KEY_A"], **STRAY})
    assert action == Action("keys", keys=("KEY_A",))
    assert action.json() == Action("keys", keys=("KEY_A",)).json()


def test_used_action_fields_are_still_validated():
    with pytest.raises(ConfigurationError):
        Action.parse({"kind": "launch", "argv": [1, {}]})
    with pytest.raises(ConfigurationError):
        Action.parse({"kind": "dpi", "target": NESTED})
    with pytest.raises(ConfigurationError):
        Action.parse({"kind": "scroll", "value": 1e308})
    with pytest.raises(ConfigurationError):
        Action.parse({"kind": ["keys"], "keys": ["KEY_A"]})


def test_macro_step_stray_fields_parse_to_a_clean_step():
    steps = [{"kind": "down", "key": "KEY_B", "milliseconds": [1], "axis": NESTED, "value": 1e308},
             {"kind": "wait", "milliseconds": 5, "key": {"x": 1}, "axis": "REL_X", "value": 3},
             {"kind": "relative", "axis": "REL_X", "value": 2, "key": "KEY_C", "milliseconds": 9},
             {"kind": "up", "key": "KEY_B", "milliseconds": 4, "value": 7}]
    action = Action.parse({"kind": "macro", "steps": steps})
    assert action.steps == (Step("down", key="KEY_B"), Step("wait", milliseconds=5),
                            Step("relative", axis="REL_X", value=2), Step("up", key="KEY_B"))


def test_legacy_file_with_stray_fields_loads_and_round_trips_without_them(tmp_path):
    from pathlib import Path
    import json
    import shutil
    from gillete.model import ACTION_FIELD_KINDS, STEP_FIELD_KINDS
    store = ProfileStore(tmp_path / "profiles.json")
    shutil.copy(Path(__file__).parent / "fixtures/legacy_stray_fields.json", store.path)
    config = store.read()
    profile = config.profiles["default"]
    assert profile.common.normal["side_1"] == Action("keys", keys=("KEY_A",))
    assert profile.common.normal["side_2"] == Action("launch", argv=("/usr/bin/true",))
    assert profile.common.normal["side_3"] == Action("scroll", axis="REL_WHEEL", value=-1)
    assert profile.common.normal["side_5"] == Action("dpi", target="up")
    assert profile.common.normal["side_7"] == Action("disabled")
    assert profile.common.shifted["side_1"].target == "" and profile.common.shifted["side_1"].value == 1
    assert profile.overrides[MODELS[1]].normal["ring_finger"] == Action("device", target="wheel_mode_cycle")
    store.save(config, expected_revision=4)
    saved = json.loads(store.path.read_text())
    defaults, step_defaults = Action().json(), Step("wait").__dict__
    def actions(layers):
        for layer in layers:
            yield from layer.values()
    profile_data = saved["profiles"][0]
    layers = [profile_data["common"]["normal"], profile_data["common"]["shifted"],
              *(v[name] for v in profile_data["overrides"].values() for name in ("normal", "shifted"))]
    for action in actions(layers):
        for name, users in ACTION_FIELD_KINDS.items():
            if action["kind"] not in users:
                assert action[name] == defaults[name], (action["kind"], name)
        for step in action["steps"]:
            for name, users in STEP_FIELD_KINDS.items():
                if step["kind"] not in users:
                    assert step[name] == step_defaults[name], (step["kind"], name)
    assert store.read().json() == config.json()


class FlakyOutput(RecordingOutput):
    """Recording output whose key-up writes can be made to fail."""
    def __init__(self):
        super().__init__()
        self.fail_up = False

    def key(self, code, value):
        if value == 0 and self.fail_up:
            raise OSError('uinput write failed')
        super().key(code, value)


async def orphaned_ctrl_macro(tmp_path):
    """A once macro whose final Left Ctrl key-up fails; returns the daemon setup."""
    from gillete.service import Daemon
    profile = Profile('default', 'Default', Layers(normal={'side_1': Action('macro', playback='once', steps=(
        Step('down', key='KEY_LEFTCTRL'), Step('wait', milliseconds=20), Step('up', key='KEY_LEFTCTRL')))}))
    daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
    present(daemon.coordinator.config).profiles['default'] = profile
    output = FlakyOutput()
    engine = Engine(MODELS[0], profile, KeyLedger(output))
    await daemon.coordinator.attach('test', engine)
    session = FakeSession(ready=True)
    daemon.supervisor.sessions[MODELS[0]] = session
    await engine.press('side_1')
    await engine.release('side_1')
    output.fail_up = True
    await asyncio.wait_for(asyncio.gather(*engine.macros.jobs.values(), return_exceptions=True), 15)
    await asyncio.sleep(0)
    assert not engine.macros.jobs and engine.macros.orphans
    assert set(engine.ledger.holders) == {E.KEY_LEFTCTRL}
    return daemon, engine, output, session


def test_stop_all_releases_a_key_whose_final_macro_key_up_failed(tmp_path):
    async def check():
        daemon, engine, output, session = await orphaned_ctrl_macro(tmp_path)
        output.fail_up = False
        await daemon.command({'command': 'stop-actions'})
        assert output.events[-1] == ('key', E.KEY_LEFTCTRL, 0)
        assert not engine.ledger.owners and not engine.ledger.holders and not engine.macros.orphans
        assert not session.stop_requested.is_set() and not session.action_error
        daemon.supervisor.sessions.clear()
        await daemon.coordinator.detach('test')
    run(check())


def test_stop_all_reports_keys_it_still_cannot_release_and_stops_that_session(tmp_path):
    async def check():
        daemon, engine, output, session = await orphaned_ctrl_macro(tmp_path)
        with pytest.raises(RuntimeError, match=f'{MODELS[0]}: Could not release KEY_LEFTCTRL'):
            await daemon.command({'command': 'stop-actions'})
        assert 'KEY_LEFTCTRL' in session.action_error and session.stop_requested.is_set()
        assert set(engine.ledger.holders) == {E.KEY_LEFTCTRL}
        output.fail_up = False
        daemon.supervisor.sessions.clear()
        await daemon.coordinator.detach('test')
        assert not engine.ledger.owners
    run(check())


def test_ledger_is_empty_after_a_successful_stop_all(tmp_path):
    async def check():
        daemon, engine, output, _session = await orphaned_ctrl_macro(tmp_path)
        output.fail_up = False
        engine.profile.common.normal['side_2'] = Action('keys', keys=('KEY_B',))
        engine.profile.common.normal['side_3'] = Action('turbo', keys=('KEY_1',), playback='toggle',
                                                         press_ms=500, interval_ms=1000)
        await engine.press('side_2')
        await engine.press('side_3')
        await engine.release('side_3')
        engine.ledger.down('leaked press owner', E.KEY_C)
        await asyncio.sleep(0)
        assert engine.macros.jobs and len(engine.ledger.owners) == 4
        await daemon.command({'command': 'stop-actions'})
        assert not engine.ledger.owners and not engine.ledger.holders
        assert not engine.macros.jobs and not engine.macros.orphans
        daemon.supervisor.sessions.clear()
        await daemon.coordinator.detach('test')
    run(check())


def test_key_down_whose_write_fails_is_still_owned_and_released():
    class Broken(RecordingOutput):
        def key(self, code, value):
            if value:
                raise OSError('write failed')
            super().key(code, value)
    output = Broken()
    ledger = KeyLedger(output)
    with pytest.raises(OSError, match='write failed'):
        ledger.down('owner', E.KEY_A)
    assert ledger.owners == {'owner': [E.KEY_A]}
    ledger.release('owner')
    assert output.events == [('key', E.KEY_A, 0)] and not ledger.owners and not ledger.holders


def test_a_toggle_started_on_one_layer_stops_on_the_other_when_both_do_the_same():
    turbo = Action('turbo', keys=('KEY_A',), playback='toggle', interval_ms=40, press_ms=10)
    other = Action('turbo', keys=('KEY_B',), playback='toggle', interval_ms=40, press_ms=10)
    profile = Profile('default', 'D', Layers(
        normal={'side_1': turbo, 'side_2': Action('hypershift', playback='held'), 'side_3': turbo}, shifted={'side_3': other}))

    async def check():
        engine = Engine(MODELS[0], profile, KeyLedger(RecordingOutput()))

        async def tap(control):
            await engine.press(control)
            await engine.release(control)
        await tap('side_1')
        await engine.press('side_2')
        await tap('side_1')  # Nothing of its own under HyperShift: this is the same toggle.
        assert not engine.macros.jobs
        await tap('side_1')
        await engine.release('side_2')
        await tap('side_1')
        assert not engine.macros.jobs
        await tap('side_3')
        await engine.press('side_2')
        await tap('side_3')  # Its own HyperShift action runs beside the other one.
        assert len(engine.macros.jobs) == 2
        await engine.disconnect()
        assert not engine.macros.jobs
    run(check())


def test_a_repeated_macro_without_any_wait_leaves_time_for_everything_else():
    action = Action('macro', steps=(Step('down', key='KEY_A'), Step('up', key='KEY_A')), playback='toggle', interval_ms=0)
    assert pause_after(action) == 1
    timed = Action('macro', steps=(*action.steps, Step('wait', milliseconds=5)), playback='toggle', interval_ms=0)
    assert pause_after(timed) == 0  # As it is stored on the mouse.
    assert pause_after(Action('turbo', keys=('KEY_A',), playback='held', interval_ms=40, press_ms=10)) == 30

    async def check():
        output = RecordingOutput()
        runner = MacroRunner(KeyLedger(output))
        await runner.start('job', action)
        await asyncio.sleep(.05)
        await runner.cancel_all()
        assert 2 <= len(output.events) <= 2 * 60  # It was thousands.
    run(check())


@pytest.mark.parametrize('ticks', range(1, 7))
def test_a_cancel_that_lands_while_a_macro_is_being_stopped_is_not_lost(ticks):
    async def check():
        runner = MacroRunner(KeyLedger(RecordingOutput()))
        turbo = Action('turbo', keys=('KEY_A',), playback='held')

        async def forever():
            while True:
                await runner.cancel('job')
                await asyncio.sleep(60)
        await runner.start('job', turbo)
        await asyncio.sleep(.01)
        task = asyncio.create_task(forever())
        for _ in range(ticks):
            await asyncio.sleep(0)
        task.cancel()
        _, running = await asyncio.wait([task], timeout=5)
        assert not running and not runner.ledger.holders
    run(check())


@pytest.mark.parametrize('identifier', [':automatic', ':next', ':prev', ':', ''])
def test_a_profile_cannot_have_the_id_of_a_selector(identifier):
    """A pin on it would clear the pin, or choose the profile after the current one."""
    with pytest.raises(ConfigurationError, match='profile ID'):
        Profile(identifier, 'Imported')
