import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from gillete import cli, hardware, service
from gillete.model import MODELS
from gillete.profiles import ProfileStore


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'state'))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    directory = tmp_path / 'state/gillete/onboard'
    directory.mkdir(parents=True)
    return directory


def test_recover_list_prints_interrupted_journals_using_the_service_owned_leases(state, monkeypatch, capsys):
    from test_onboard import interrupted_fixture
    owned, expected = interrupted_fixture(state)
    requests = []
    async def status(command, **kwargs):
        requests.append(command)
        return {'owned_leases': [str(owned)]}
    monkeypatch.setattr(service, 'request', status)
    assert cli.main(['recover', '--list']) == 0
    output = capsys.readouterr().out
    assert requests == ['status']
    assert all(path in output for path in expected) and str(owned) not in output
    assert output.count('Next step:') == len(expected)


def test_recover_list_without_a_running_service_lists_every_orphaned_lease(state, monkeypatch, capsys):
    from test_onboard import interrupted_fixture
    owned, _ = interrupted_fixture(state)
    async def not_running(command, **kwargs):
        raise FileNotFoundError('No service socket')
    monkeypatch.setattr(service, 'request', not_running)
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
    from test_service import serving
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
    monkeypatch.setattr(hardware, 'restore', restore)
    return devices, restored


def test_recover_restores_the_one_matching_mouse_from_the_named_journal(state, monkeypatch, capsys):
    devices, restored = receivers(monkeypatch, 0xB4, 0xE8)
    journal = state / 'journal.json'
    assert cli.main(['recover', '--product', 'e8', str(journal)]) == 0
    assert restored == [(devices[1], Path(journal))]
    assert capsys.readouterr().out == 'restored-readback-verified\n'


@pytest.mark.parametrize('products', [(0xB4,), (0xE8, 0xE8)])
def test_recover_restores_nothing_unless_exactly_one_mouse_matches(state, monkeypatch, capsys, products):
    _, restored = receivers(monkeypatch, *products)
    assert cli.main(['recover', '--product', 'e8', str(state / 'journal.json')]) == 1
    assert restored == [] and 'Connect exactly one receiver' in capsys.readouterr().err
