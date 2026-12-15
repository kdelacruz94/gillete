from evdev import ecodes
import pytest
from gillete.mapping_labels import macro_summary
from gillete.model import Action, ConfigurationError, Step, key_code
from gillete.shortcuts import friendly_key, parse_chord, parse_key


@pytest.mark.parametrize('name',['BTN_SIDE','BTN_EXTRA','BTN_BACK','BTN_FORWARD','BTN_TASK','BTN_0','BTN_A','KEY_LEFTCTRL','KEY_PAGEUP'])
def test_editable_button_labels_preserve_event_identity(name):
    assert key_code(parse_key(friendly_key(name))) == key_code(name)


def test_every_accepted_linux_key_label_round_trips():
    for name in ecodes.ecodes:
        try:
            code = key_code(name)
        except ValueError:
            continue
        assert key_code(parse_key(friendly_key(name))) == code, name


def test_chord_rejects_two_names_for_one_button_but_preserves_distinct_names():
    assert ecodes.BTN_A == ecodes.BTN_SOUTH != ecodes.BTN_EAST
    with pytest.raises(ConfigurationError, match="distinct"):
        parse_chord("BTN_A+BTN_SOUTH")
    assert parse_chord("BTN_A+BTN_EAST") == ("BTN_A", "BTN_EAST")


@pytest.mark.parametrize("kind", ["keys", "turbo"])
def test_saved_actions_validate_event_codes_even_without_the_shortcut_parser(kind):
    saved = {"kind": kind, "playback": "held", "keys": ["BTN_SOUTH", "BTN_A"]}
    with pytest.raises(ConfigurationError, match="distinct"):
        Action.parse(saved)
    saved["keys"] = ["BTN_SOUTH", "BTN_EAST"]
    assert Action.parse(saved).keys == tuple(saved["keys"])


def test_macro_cannot_hold_the_same_code_twice_through_different_names():
    steps = (Step("down", "BTN_A"), Step("down", "BTN_SOUTH"),
             Step("up", "BTN_SOUTH"), Step("up", "BTN_A"))
    with pytest.raises(ConfigurationError, match="Duplicate key-down"):
        Action("macro", steps=steps)


def test_macro_releases_by_code_and_allows_later_reuse():
    steps = (Step("down", "BTN_A"), Step("up", "BTN_SOUTH"),
             Step("down", "BTN_SOUTH"), Step("up", "BTN_A"))
    assert Action("macro", steps=steps).steps == steps
    with pytest.raises(ConfigurationError, match="Unmatched key-up"):
        Action("macro", steps=(Step("down", "BTN_A"), Step("up", "BTN_EAST")))


def test_macro_summary_keeps_chords_after_an_alias_release():
    action = Action("macro", steps=(Step("down", "BTN_A"), Step("up", "BTN_SOUTH"),
                                     Step("down", "KEY_K"), Step("up", "KEY_K")))
    assert macro_summary(action) == "4 steps · once · BTN_A, K"
