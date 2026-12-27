"""Atomic writes and locks, and the macro library that relies on both."""
import fcntl
import json
import os
import time

import pytest

from gillete import durable, journals, macro_library
from gillete.durable import durable_json, encoded, file_lock, journal_lock, read_journal, write_atomic
from gillete.macro_library import MacroLibrary
from gillete.model import Action, ConfigurationError, sequence
from gillete.profiles import Configuration, ProfileStore
from gillete.protocol import ProtocolError

MACRO = sequence(('KEY_A',), ('KEY_B',))


def macro_named(name):
    return macro_library.NamedMacro('one', name, MACRO)


def test_an_interrupted_write_keeps_the_old_file_and_leaves_nothing_behind(tmp_path, monkeypatch):
    path = tmp_path / 'new' / 'file.json'
    durable_json(path, {'version': 1})
    assert path.read_bytes() == encoded({'version': 1}) and path.stat().st_mode & 0o777 == 0o600

    def full(*_):
        raise OSError(28, 'No space left on device')
    monkeypatch.setattr(durable.os, 'fsync', full)
    with pytest.raises(OSError, match='No space'):
        write_atomic(path, b'half')
    assert json.loads(path.read_text()) == {'version': 1}
    assert [entry.name for entry in path.parent.iterdir()] == ['file.json']


def test_a_written_file_survives_a_power_cut(tmp_path, monkeypatch):
    """The bytes reach the disk before the new name does, and the new name before the write is reported done."""
    order, fsync, replace = [], os.fsync, os.replace

    def synced(descriptor):
        target = os.readlink(f'/proc/self/fd/{descriptor}')
        order.append('directory' if target == str(tmp_path) else 'contents')
        fsync(descriptor)

    def renamed(old, new):
        order.append('rename')
        replace(old, new)
    monkeypatch.setattr(durable.os, 'fsync', synced)
    monkeypatch.setattr(durable.os, 'replace', renamed)
    write_atomic(tmp_path / 'file.json', b'{}')
    assert order == ['contents', 'rename', 'directory']


def held(path):
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(descriptor, fcntl.LOCK_EX)
    return descriptor


def test_a_lock_waits_only_as_long_as_it_was_told(tmp_path):
    path = tmp_path / 'file.lock'
    other = held(path)
    started = time.monotonic()
    with pytest.raises(BlockingIOError), file_lock(path):
        pytest.fail('Entered while another program held the lock')
    with pytest.raises(TimeoutError, match='busy elsewhere'), file_lock(path, timeout=.1, busy='busy elsewhere'):
        pytest.fail('Entered while another program held the lock')
    assert time.monotonic() - started >= .1
    os.close(other)
    with file_lock(path, timeout=.1), pytest.raises(BlockingIOError), journal_lock(tmp_path / 'file.json'):
        pytest.fail('One journal was locked twice')
    with journal_lock(tmp_path / 'file.json'):
        pass  # Released on the way out.


def test_both_stores_say_who_is_in_the_way_instead_of_hanging(tmp_path, monkeypatch):
    monkeypatch.setattr(macro_library, 'LOCK_SECONDS', .05)
    library = MacroLibrary(tmp_path / 'macros.json')
    other = held(tmp_path / 'macros.json.lock')
    with pytest.raises(TimeoutError, match='macro library is being saved by another program'):
        library.add('Greeting', MACRO)
    os.close(other)
    store = ProfileStore(tmp_path / 'profiles.json')
    other = held(tmp_path / 'profiles.lock')
    with pytest.raises(TimeoutError, match='Profiles are being saved by another program'):
        store.save(Configuration(), expected_revision=0, lock_timeout=.05)
    os.close(other)
    assert not library.read() and not store.path.exists()


@pytest.mark.parametrize('name', ['Plain name', 'Größe · 日本語 · 🎯'])
def test_every_library_that_can_be_saved_can_be_read_back(tmp_path, monkeypatch, name):
    # The limit applies to the bytes on disk, where one character can take twelve.
    library = MacroLibrary(tmp_path / 'macros.json')
    library.save({'one': macro_named(name)})
    size = library.path.stat().st_size
    monkeypatch.setattr(macro_library, 'MAX_BYTES', size)
    library.save({'one': macro_named(name)})
    assert library.read()['one'].name == name
    monkeypatch.setattr(macro_library, 'MAX_BYTES', size - 1)
    with pytest.raises(ConfigurationError, match='size limit'):
        library.save({'one': macro_named(name)})


def test_the_library_keeps_only_macros(tmp_path):
    with pytest.raises(ConfigurationError, match='store macro actions'):
        MacroLibrary(tmp_path / 'macros.json').add('Not a macro', Action('disabled'))


def test_a_linked_file_is_written_through_its_link(tmp_path):
    kept, link = tmp_path / 'dotfiles/profiles.json', tmp_path / 'config/profiles.json'
    kept.parent.mkdir()
    link.parent.mkdir()
    link.symlink_to('../dotfiles/profiles.json')
    for version in (1, 2):  # Also when the file it points to does not exist yet.
        durable_json(link, {'version': version})
        assert link.is_symlink() and json.loads(kept.read_text()) == {'version': version}
    assert [entry.name for entry in link.parent.iterdir()] == ['profiles.json']


@pytest.mark.parametrize('status', [[], {}, None, 5])
def test_a_journal_whose_status_is_not_text_is_passed_over(tmp_path, status):
    for name, kind in (('mode-1', 'driver-mode'), ('power-1', 'device-power')):
        (tmp_path / f'{name}.json').write_text(json.dumps({'version': 1, 'kind': kind, 'owner': 'service', 'status': status}))
        assert journals.prune(tmp_path, kind, keep=0) == []
    assert journals.scan_interrupted(tmp_path) == []
    with pytest.raises(ProtocolError, match='Unsupported recovery journal'):
        read_journal(tmp_path / 'mode-1.json')


def test_a_journal_nested_too_deeply_to_read_is_passed_over(tmp_path):
    path = tmp_path / 'mode-1.json'
    path.write_text('[' * 200_000)
    assert journals.read(path) is None
