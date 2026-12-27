"""devices.json that cannot be read when the service starts: missing, damaged or only half-written.

What it holds must come back once it can be read, together with what was set meanwhile.
"""

import asyncio
import json

import pytest

from gillete.device_prefs import DevicePreferences, MAX_TUNED
from gillete.model import MODELS
from gillete.profiles import ProfileStore
from gillete.service import Daemon


V2, V3 = MODELS
SAVED = {'version': 1, 'options': {'notifications': False},
         'mice': {V2: {'dpi': [1800, 1800], 'keep_dpi': True, 'profile_polling': {'default': 500, 'game': 1000}},
                  V3: {'dpi': [2400, 2400], 'keep_dpi': False, 'profile_sensitivity': {'game': 50}}}}
WHOLE = json.dumps(SAVED)
HALF = WHOLE[:len(WHOLE) // 2]


def on_disk(path):
    return json.loads(path.read_text())


def started(tmp_path, contents):
    """The service, started while the file has these contents."""
    path = tmp_path / 'devices.json'
    if contents is not None:
        path.write_text(contents)
    return Daemon(ProfileStore(tmp_path / 'profiles.json')), path


async def press_dpi_button(daemon, model, dpi):
    daemon.remember_dpi(model, (dpi, dpi))
    await asyncio.gather(*daemon.background)


@pytest.mark.parametrize('contents', [HALF, '', None])
def test_a_file_that_was_completed_after_the_start_keeps_everything_but_the_new_dpi(tmp_path, contents):
    async def check():
        daemon, path = started(tmp_path, contents)
        path.write_text(WHOLE)
        await press_dpi_button(daemon, V2, 800)
        expected = json.loads(WHOLE)
        expected['mice'][V2]['dpi'] = [800, 800]
        assert on_disk(path) == expected and not daemon.settings.warning
        assert daemon.preferences.polling_target(V2, 'game') == 1000 and not daemon.preferences.notifications()
    asyncio.run(check())


def test_the_saved_values_count_as_soon_as_the_file_is_complete(tmp_path):
    daemon, path = started(tmp_path, HALF)
    assert daemon.preferences.restore_target(V2) is None
    path.write_text(WHOLE)
    assert daemon.preferences.restore_target(V2) == (1800, 1800)
    assert daemon.preferences.sensitivity_target(V3, 'game') == 50


def test_a_file_that_is_completed_just_before_the_save_is_not_replaced_by_defaults(tmp_path):
    """The snapshot is made on the event loop and written by a worker, a moment later."""
    preferences = DevicePreferences(tmp_path / 'devices.json')
    preferences.path.write_text(HALF)
    assert preferences.remember(V2, (800, 800))
    snapshot = preferences.snapshot()
    preferences.path.write_text(WHOLE)
    assert preferences.restore_target(V2) == (800, 800)  # Read in between, for another command.
    preferences.save(*snapshot)
    expected = json.loads(WHOLE)
    expected['mice'][V2]['dpi'] = [800, 800]
    assert on_disk(preferences.path) == expected


def test_what_was_set_while_the_file_was_damaged_is_saved_once_it_is_repaired(tmp_path):
    async def check():
        daemon, path = started(tmp_path, HALF)
        await press_dpi_button(daemon, V2, 800)
        await daemon.settings.set_profile_polling(V2, {'profile': 'default', 'polling': 125})
        assert path.read_text() == HALF and 'Refusing to replace' in daemon.settings.warning  # Not even with a copy.
        path.write_text(WHOLE)
        await press_dpi_button(daemon, V2, 900)
        expected = json.loads(WHOLE)
        expected['mice'][V2] |= {'dpi': [900, 900], 'profile_polling': {'default': 125, 'game': 1000}}
        assert on_disk(path) == expected and not daemon.settings.warning
    asyncio.run(check())


def test_changes_are_made_again_by_the_rules_of_the_file(tmp_path):
    preferences = DevicePreferences(tmp_path / 'devices.json')
    preferences.path.write_text(HALF)
    preferences.remember(V3, (800, 800))
    preferences.set_profile_polling(V2, 'one more', 125)
    preferences.set_profile_polling(V2, 'p1', None)
    preferences.set_profile_polling(V2, 'p2', 125)
    full = json.loads(WHOLE)
    full['mice'][V2]['profile_polling'] = {f'p{number}': 500 for number in range(MAX_TUNED)}
    preferences.path.write_text(json.dumps(full))
    preferences.save()
    # The V3 does not keep its DPI, and a list that is one too long would not be read again at all.
    expected = {f'p{number}': 500 for number in range(MAX_TUNED)} | {'p2': 125}
    del expected['p1']
    assert on_disk(preferences.path)['mice'][V3]['dpi'] == [2400, 2400]
    assert DevicePreferences(preferences.path).profile_polling(V2) == expected


def test_keeping_the_dpi_again_counts_after_a_change_that_was_not_kept(tmp_path):
    preferences = DevicePreferences(tmp_path / 'devices.json')
    preferences.path.write_text(HALF)
    preferences.remember(V3, (800, 800))
    preferences.set_keep(V3, True, (900, 900))
    preferences.path.write_text(WHOLE)
    assert preferences.restore_target(V3) == (900, 900)
