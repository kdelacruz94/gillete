import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from gillete import cli, control_client, service
from gillete.model import MODELS, Profile
from gillete.profiles import Configuration, ProfileStore
from gillete import recovery


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    directory = tmp_path / 'state/gillete/onboard'
    directory.mkdir(parents=True)
    return directory


def test_recover_list_prints_interrupted_journals_using_the_service_owned_leases(state, monkeypatch, capsys):
    from mouse_helpers import interrupted_fixture
    owned, expected = interrupted_fixture(state)
    requests = []
    async def status(command, **kwargs):
        requests.append(command)
        return {'owned_leases': [str(owned)]}
    monkeypatch.setattr(control_client, 'request', status)
    assert cli.main(['recover', '--list']) == 0
    output = capsys.readouterr().out
    assert requests == ['status']
    assert all(path in output for path in expected) and str(owned) not in output
    assert output.count('Next step:') == len(expected)


def test_recover_list_without_a_running_service_lists_every_orphaned_lease(state, monkeypatch, capsys):
    from mouse_helpers import interrupted_fixture
    owned, _ = interrupted_fixture(state)
    async def not_running(command, **kwargs):
        raise FileNotFoundError('No service socket')
    monkeypatch.setattr(control_client, 'request', not_running)
    assert cli.main(['recover', '--list']) == 0
    assert str(owned) in capsys.readouterr().out


@pytest.mark.parametrize('argv', [['recover', '--list', 'journal.json'], ['recover', '--list', '--product', 'e8'],
                                  ['recover', 'journal.json'], ['recover', '--product', 'e8']])
def test_recover_list_is_exclusive_with_restoring_and_restoring_needs_both_arguments(state, monkeypatch, argv):
    monkeypatch.setattr(cli, 'list_interrupted', lambda: pytest.fail('Listed despite invalid arguments'))
    monkeypatch.setattr(cli, 'discover', lambda: pytest.fail('Opened discovery despite invalid arguments'))
    with pytest.raises(SystemExit) as raised:
        cli.main(argv)
    assert raised.value.code == 2


def test_control_status_reaches_the_service_on_its_private_socket(state, tmp_path, monkeypatch, capsys):
    from service_helpers import serving
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(tmp_path / 'run'))
    store = ProfileStore()
    assert store.path.is_relative_to(tmp_path)

    async def check():
        async with serving(store, service.socket_path(), monkeypatch):
            # main runs its own event loop, so it gets a thread of its own.
            return await asyncio.to_thread(cli.main, ['control', 'status'])
    assert asyncio.run(check()) == 0
    status = json.loads(capsys.readouterr().out)
    assert status['running'] is True and status['config_path'] == str(store.path.resolve())
    assert set(status['devices']) == set(MODELS)


def receivers(monkeypatch, *products):
    devices = [SimpleNamespace(model=MODELS[product != 0xB4], product_id=product, usb_path=f'1-{n}')
               for n, product in enumerate(products)]
    monkeypatch.setattr(cli, 'discover', lambda: devices)
    restored = []
    def restore(device, journal):
        restored.append((device, journal))
        return {'status': 'restored-readback-verified'}
    monkeypatch.setattr(recovery, 'restore', restore)
    return devices, restored


def test_recover_restores_the_one_matching_mouse_from_the_named_journal(state, monkeypatch, capsys):
    devices, restored = receivers(monkeypatch, 0xB4, 0xE8)
    journal = state / 'journal.json'
    assert cli.main(['recover', '--product', 'e8', str(journal)]) == 0
    assert restored == [(devices[1], Path(journal))]
    assert capsys.readouterr().out == 'restored-readback-verified\n'
    monkeypatch.setattr(recovery, 'restore', lambda *_args: {'status': 'restored-readback-verified', 'changed_since': ['dpi', 'polling']})
    assert cli.main(['recover', '--product', 'e8', str(journal)]) == 0
    assert capsys.readouterr().out.splitlines()[1] == (
        'Left as they are, because they were changed after that write: dpi, polling. '
        'The same command once more puts these back, too.')


@pytest.mark.parametrize('products', [(0xB4,), (0xE8, 0xE8)])
def test_recover_restores_nothing_unless_exactly_one_mouse_matches(state, monkeypatch, capsys, products):
    _, restored = receivers(monkeypatch, *products)
    assert cli.main(['recover', '--product', 'e8', str(state / 'journal.json')]) == 1
    assert restored == [] and 'Connect exactly one receiver' in capsys.readouterr().err


@pytest.mark.parametrize('traced', [False, True])
def test_the_service_command_logs_and_traces_only_when_asked(tmp_path, monkeypatch, traced):
    from gillete import service_log
    steps = []

    class Stand:
        def __init__(self, store, *, trace_controls):
            steps.append((store.path, trace_controls))

        async def run(self):
            steps.append('runs')
    monkeypatch.setattr(service, 'Daemon', Stand)
    monkeypatch.setattr(service_log, 'start_logging', lambda: steps.append('logs'))
    path = tmp_path / 'profiles.json'
    assert cli.main(['--config', str(path), 'daemon', *['--trace-controls'] * traced]) == 0
    assert steps == ['logs', (path, traced), 'runs']


# ---- Commands that ask the running service ---------------------------------------------------

V2, V3 = MODELS


@pytest.fixture
def service_says(state, monkeypatch):
    """Answer the CLI's requests; `answers` holds a value or an error per command."""
    asked, profiles, answers = [], [], {}

    async def request(command, *, model=None, profile=None, settings=None, config_path=None):
        asked.append((command, model, settings))
        profiles.append(profile)
        answer = answers[command]
        answer = answer.get(model, answer) if isinstance(answer, dict) else answer
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(control_client, 'request', request)
    return SimpleNamespace(asked=asked, profiles=profiles, answers=answers)


def test_a_power_change_sends_only_the_given_settings_and_prints_the_result(service_says, capsys):
    service_says.answers['power-apply'] = {'idle_sleep_seconds': 600, 'outcome': 'applied'}
    assert cli.main(['power', 'set', '--model', 'v3', '--sleep-seconds', '600']) == 0
    assert service_says.asked == [('power-apply', V3, {'idle_sleep_seconds': 600})]
    out = capsys.readouterr().out
    assert 'Naga V3 Pro:' in out and '600 s (10.0 min)' in out and 'applied' in out
    assert cli.main(['power', 'set', '--model', 'v3', '--sleep-seconds', '600', '--json']) == 0
    assert json.loads(capsys.readouterr().out) == {V3: {'idle_sleep_seconds': 600, 'outcome': 'applied'}}


def test_an_on_off_switch_reaches_the_service_as_true_or_false(service_says, capsys):
    service_says.answers['extras-apply'] = {'smart_tracking': False}
    assert cli.main(['extras', 'set', '--model', 'v2', '--smart-tracking', 'off', '--lift-off', 'low']) == 0
    assert service_says.asked == [('extras-apply', V2, {'smart_tracking': False, 'lift_off_distance': 'low'})]
    assert 'Smart Tracking:' in capsys.readouterr().out


@pytest.mark.parametrize('argv, message', [
    (['power', 'set', '--model', 'v3'], 'at least one setting to change'),
    (['power', 'set', '--model', 'v3', '--color', '#00ff00'], '--color requires --effect'),
    (['extras', 'set', '--model', 'v3'], 'at least one scroll or sensor setting'),
    (['control', 'notifications'], 'requires --state on or --state off')])
def test_an_incomplete_command_is_explained_and_asks_the_service_nothing(service_says, capsys, argv, message):
    assert cli.main(argv) == 1
    assert message in capsys.readouterr().err and service_says.asked == []


@pytest.mark.parametrize('percent', ['fast', '-5', '50.5'])
def test_a_percentage_that_is_not_a_number_is_a_usage_error(service_says, capsys, percent):
    with pytest.raises(SystemExit) as raised:
        cli.main(['power', 'sensitivity', '--model', 'v3', '--profile', 'game', f'--percent={percent}'])
    assert raised.value.code == 2 and "neither a whole percentage nor 'off'" in capsys.readouterr().err


def test_one_sleeping_mouse_does_not_hide_the_other_and_two_are_an_error(service_says, capsys):
    service_says.answers['power-read'] = {V2: RuntimeError('This mouse is asleep'), V3: {'polling_hz': 1000}}
    assert cli.main(['power']) == 0
    out = capsys.readouterr().out
    assert 'This mouse is asleep' in out and '1000 Hz' in out
    service_says.answers['power-read'] = RuntimeError('This mouse is asleep')
    assert cli.main(['power']) == 1
    service_says.answers['extras-read'] = {'smart_tracking': True}
    assert cli.main(['extras', '--model', 'v2', '--json']) == 0
    assert service_says.asked[-1] == ('extras-read', V2, None)


def test_profile_rules_are_set_cleared_and_listed_with_any_warning(service_says, capsys):
    ProfileStore().save(Configuration(profiles={'game': Profile('game', 'game'), 'work': Profile('work', 'work')},
                                      defaults=dict.fromkeys(MODELS, 'game')), expected_revision=0)
    service_says.answers['polling-profile'] = {'profile_polling': {'work': 125, 'game': 1000}, 'warning': 'Not saved'}
    assert cli.main(['power', 'polling', '--model', 'v3', '--profile', 'game', '--hz', '1000']) == 0
    assert service_says.asked[-1] == ('polling-profile', V3, {'profile': 'game', 'polling': 1000})
    assert capsys.readouterr().out == ('Naga V3 Pro profile polling: game=1000 Hz, work=125 Hz\n'
                                       '  Warning: Not saved\n')
    service_says.answers['sensitivity-profile'] = {'profile_sensitivity': {}, 'warning': ''}
    assert cli.main(['power', 'sensitivity', '--model', 'v2', '--profile', 'game', '--percent', 'off']) == 0
    assert service_says.asked[-1] == ('sensitivity-profile', V2, {'profile': 'game', 'sensitivity': None})
    assert 'profile sensitivity: none' in capsys.readouterr().out
    assert cli.main(['power', 'sensitivity', '--model', 'v2', '--profile', 'game', '--percent', '60', '--json']) == 0
    assert service_says.asked[-1][2] == {'profile': 'game', 'sensitivity': 60}


def test_a_name_from_somebody_elses_file_cannot_send_control_sequences_to_the_terminal(service_says, capsys):
    name = 'Game\x1b[2J\u202e'
    ProfileStore().save(Configuration(profiles={'game': Profile('game', name)},
                                      defaults=dict.fromkeys(MODELS, 'game')), expected_revision=0)
    service_says.answers['power-read'] = {V3: {'profile_sensitivity': {'game': 60, 'old\x1b': 70}}}
    assert cli.main(['power', '--model', 'v3']) == 0
    out = capsys.readouterr().out
    assert 'Game\\u001b[2J\\u202e=60%' in out and 'old\\u001b (deleted)=70%' in out and '\x1b' not in out
    service_says.answers['power-read'] = RuntimeError(f'“{name}” is refused\nTry again')
    service_says.answers['sensitivity-profile'] = ValueError(f'“{name}” is refused\nTry again')
    assert cli.main(['power', 'sensitivity', '--model', 'v3', '--profile', name, '--percent', '60']) == 1
    assert capsys.readouterr().err == 'gillete: “Game\\u001b[2J\\u202e” is refused\nTry again\n'


def test_a_profile_is_named_as_the_editor_shows_it(service_says, capsys):
    """The editor gives a profile a random ID, which nobody can be expected to know."""
    profiles = {'6f1c': Profile('6f1c', 'My game'), 'a1': Profile('a1', 'Twin'), 'b2': Profile('b2', 'Twin')}
    ProfileStore().save(Configuration(profiles=profiles, defaults=dict.fromkeys(MODELS, 'a1')), expected_revision=0)
    service_says.answers['polling-profile'] = {'profile_polling': {'6f1c': 1000, 'a1': 500, 'gone': 125}}
    polling = ['power', 'polling', '--model', 'v3', '--hz', '1000', '--profile']
    for given in ('My game', '6f1c'):
        assert cli.main([*polling, given]) == 0
        assert service_says.asked[-1] == ('polling-profile', V3, {'profile': '6f1c', 'polling': 1000})
        assert capsys.readouterr().out == 'Naga V3 Pro profile polling: My game=1000 Hz, Twin (a1)=500 Hz, gone (deleted)=125 Hz\n'
    service_says.answers['power-read'] = {V3: {'profile_sensitivity': {'6f1c': 60}}}
    assert cli.main(['power', '--model', 'v3']) == 0
    assert 'My game=60%' in capsys.readouterr().out
    asked = len(service_says.asked)
    assert cli.main([*polling, 'Twin']) == 1
    assert '2 profiles have this name. Give the ID of one: a1, b2' in capsys.readouterr().err
    assert len(service_says.asked) == asked


def test_a_pin_takes_a_profile_s_name_too(service_says):
    ProfileStore().save(Configuration(profiles={'6f1c': Profile('6f1c', 'My game')}, defaults=dict.fromkeys(MODELS, '6f1c')),
                        expected_revision=0)
    service_says.answers['pin'] = {'devices': {}}
    for given, sent in (('My game', '6f1c'), ('6f1c', '6f1c'), ('automatic', 'automatic'), ('nobody', 'nobody')):
        assert cli.main(['control', 'pin', '--model', 'v2', '--profile', given]) == 0
        assert service_says.profiles[-1] == sent
    ProfileStore().path.write_text('{')  # The service goes on with the profiles it has, and still takes a pin.
    assert cli.main(['control', 'pin', '--model', 'v2', '--profile', '6f1c']) == 0


def test_control_switches_and_actions_reach_the_service(service_says, capsys):
    service_says.answers.update({'notifications': {'notifications': False}, 'enable': {'devices': {V3: 'on'}, 'running': True}})
    assert cli.main(['control', 'notifications', '--state', 'off']) == 0
    assert cli.main(['control', 'enable', '--model', 'v3']) == 0
    assert service_says.asked == [('notifications', None, {'enabled': False}), ('enable', V3, None)]
    assert '"on"' in capsys.readouterr().out


def test_without_a_service_every_command_says_how_to_start_it(state, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(tmp_path / 'empty'))
    assert cli.main(['control', 'status']) == 1
    error = capsys.readouterr().err
    assert 'service is not running' in error and 'Errno' not in error


# ---- Commands that work without it -----------------------------------------------------------

def test_validate_devices_example_and_battery_print_their_answers(service_says, monkeypatch, capsys):
    assert cli.main(['validate']) == 0
    assert capsys.readouterr().out.startswith('Valid configuration:')
    monkeypatch.setattr(cli, 'discover', lambda: [SimpleNamespace(json=lambda: {'product': 'e8'})])
    assert cli.main(['devices']) == 0
    assert json.loads(capsys.readouterr().out) == [{'product': 'e8'}]
    assert cli.main(['example', cli.EXAMPLES[0]]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown['simulated'] is True and shown['events']
    service_says.answers['status'] = {'devices': {model: {} for model in MODELS}}
    assert cli.main(['battery', '--json']) == 0
    assert set(json.loads(capsys.readouterr().out)) == set(MODELS)


def test_a_damaged_profile_file_is_an_error_message_not_a_traceback(state, tmp_path, capsys):
    path = tmp_path / 'profiles.json'
    path.write_text('{"version": 1, "profiles": ')
    assert cli.main(['--config', str(path), 'validate']) == 1
    assert capsys.readouterr().err.startswith('gillete: ')
