"""The command line's build report: `gillete --version` and the service status name the same build."""

import asyncio
import datetime
import os
import sys
import types

import pytest

import gillete
from gillete.cli import main
from gillete.profiles import ProfileStore
from gillete.service import Daemon


def stamp(monkeypatch, pkgrel, commit):
    module = types.ModuleType('gillete._build')
    vars(module).update(PKGREL=pkgrel, COMMIT=commit)
    monkeypatch.setitem(sys.modules, 'gillete._build', module)


def printed_version(capsys):
    with pytest.raises(SystemExit) as exit:
        main(['--version'])
    assert exit.value.code == 0
    return capsys.readouterr().out.strip()


def daemon_status(tmp_path):
    async def status():
        return Daemon(ProfileStore(tmp_path / 'profiles.json')).status()
    return asyncio.run(status())


def test_version_and_status_name_the_same_build_and_tell_stamps_apart(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(gillete, '__version__', '9.9.9')
    identities = []
    for pkgrel, commit in (('4', 'a' * 40), ('5', 'a' * 40), ('4', 'b' * 40)):
        stamp(monkeypatch, pkgrel, commit)
        identity = gillete.build_identity()
        assert identity == f'9.9.9-{pkgrel} ({commit})'
        assert printed_version(capsys) == identity
        assert daemon_status(tmp_path)['build'] == identity
        identities.append(identity)
    assert len(set(identities)) == 3


@pytest.mark.parametrize('columns', ['20', '40', '200'])
def test_the_version_stays_on_one_line_in_a_narrow_terminal(monkeypatch, capsys, columns):
    """A bug report and a script both read it as one line."""
    monkeypatch.setenv('COLUMNS', columns)
    stamp(monkeypatch, '22', 'a' * 40)
    assert printed_version(capsys) == gillete.build_identity() and 'a' * 40 in gillete.build_identity()


def test_a_build_without_a_stamp_reports_dev(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(gillete, '__version__', '9.9.9')
    # A None entry makes the import fail as if the stamp file were absent.
    monkeypatch.setitem(sys.modules, 'gillete._build', None)
    assert gillete.build_identity() == '9.9.9 (dev)'
    assert printed_version(capsys) == '9.9.9 (dev)'
    assert daemon_status(tmp_path)['build'] == '9.9.9 (dev)'


def test_status_names_the_service_process_and_when_it_started(tmp_path):
    before = datetime.datetime.now(datetime.UTC).replace(microsecond=0)
    status = daemon_status(tmp_path)
    assert type(status['pid']) is int and status['pid'] == os.getpid()
    started = datetime.datetime.fromisoformat(status['started_at'])
    assert started.tzinfo is not None and before <= started <= datetime.datetime.now(datetime.UTC)
