import pytest

from gillete import cli, service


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
