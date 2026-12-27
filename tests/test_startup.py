import json
import os
import sys

import pytest

from gillete.durable import file_lock
from gillete.model import ConfigurationError, MODELS
from gillete.profiles import Configuration, ProfileStore
from gillete.startup import AutostartEntry, desktop_argument


def test_existing_profiles_default_to_disabled_and_startup_choices_roundtrip(tmp_path):
    data = Configuration().json()
    del data['startup_models']
    assert Configuration.parse(data).startup_models == []
    store = ProfileStore(tmp_path / 'profiles.json')
    config = store.read()
    config.startup_models = [MODELS[1]]
    store.save(config, expected_revision=0)
    assert store.read().startup_models == [MODELS[1]]
    for invalid in (True, 'v3', ['unknown'], [MODELS[0], MODELS[0]], [None], [{}]):
        data['startup_models'] = invalid
        with pytest.raises(ConfigurationError, match='startup'):
            Configuration.parse(data)


def test_desktop_startup_is_explicit_reversible_and_preserves_other_entries(tmp_path):
    path = tmp_path / 'autostart/gillete.desktop'
    entry = AutostartEntry(tmp_path / 'profiles.json', path=path)
    assert not entry.enabled() and not path.exists()
    entry.set_enabled(True)
    assert entry.enabled() and path.read_bytes() == entry.contents
    assert path.stat().st_mode & 0o777 == 0o600
    entry.set_enabled(True)
    entry.set_enabled(False)
    assert not path.exists() and not list(path.parent.glob('.gillete-*'))
    path.write_text('User-created entry\n')
    for enabled in (True, False):
        with pytest.raises(ValueError, match='existing startup'):
            entry.set_enabled(enabled)
        assert path.read_text() == 'User-created entry\n'
    path.unlink()
    target = tmp_path / 'original.desktop'
    target.write_bytes(entry.contents)
    path.symlink_to(target)
    with pytest.raises(ValueError, match='symlink'):
        entry.set_enabled(False)
    assert path.is_symlink() and target.read_bytes() == entry.contents


def test_desktop_exec_quoting_through_real_gio_launcher(tmp_path):
    # GLib executes the generated Desktop Entry syntax, not a duplicate parser.
    gi = pytest.importorskip('gi')
    gi.require_version('GioUnix', '2.0')
    from gi.repository import GioUnix
    script = tmp_path / 'record args.py'
    output = tmp_path / 'args.json'
    script.write_text('import json,sys\nfrom pathlib import Path\nPath(sys.argv[1]).write_text(json.dumps(sys.argv[2:]))\n')
    args = ['space name', 'quote"here', 'back\\slash', '`id`', '$(id)', '%f', 'one;two', "single'quote"]
    path = tmp_path / 'test.desktop'
    path.write_text('[Desktop Entry]\nType=Application\nName=Arg test\nExec=' +
                    ' '.join(desktop_argument(s) for s in [sys.executable, str(script), str(output), *args]) + '\n')
    app = GioUnix.DesktopAppInfo.new_from_filename(str(path))
    assert app is not None
    pids = []
    # DO_NOT_REAP_CHILD gives this test a deterministic process handle to wait on.
    from gi.repository import GLib
    assert app.launch_uris_as_manager([], None, GLib.SpawnFlags.DO_NOT_REAP_CHILD,
                                     None, None, lambda _app, pid: pids.append(pid))
    assert len(pids) == 1
    _, status = os.waitpid(pids[0], 0)
    assert status == 0
    assert json.loads(output.read_text()) == args


@pytest.mark.parametrize('value', ['', 'line\nname', 'tab\tname', 'nul\0name'])
def test_desktop_argument_rejects_invalid_paths(value):
    with pytest.raises(ValueError, match='cannot be empty or contain control characters'):
        desktop_argument(value)


def test_a_linked_profile_file_starts_with_the_files_beside_the_link(tmp_path):
    """Its macros and device settings are there, not in the dotfiles folder it points to."""
    dotfiles, home = tmp_path / 'dotfiles', tmp_path / 'gillete'
    dotfiles.mkdir()
    home.mkdir()
    (dotfiles / 'profiles.json').touch()
    (home / 'profiles.json').symlink_to(dotfiles / 'profiles.json')
    entry = AutostartEntry(home / 'profiles.json', path=tmp_path / 'entry.desktop')
    assert str(home / 'profiles.json') in entry.contents.decode() and str(dotfiles) not in entry.contents.decode()
    # A linked folder has the same files either way. Entries made so far name the real one.
    linked = tmp_path / 'linked'
    linked.symlink_to(home)
    assert AutostartEntry(linked / 'profiles.json', path=tmp_path / 'entry.desktop').contents == entry.contents


def test_a_linked_profile_file_has_one_lock(tmp_path):
    link = tmp_path / 'link' / 'profiles.json'
    link.parent.mkdir()
    link.symlink_to(tmp_path / 'profiles.json')
    ProfileStore(link).save(Configuration(), expected_revision=0)
    with file_lock(tmp_path / 'profiles.lock'):
        for path in (link, tmp_path / 'profiles.json'):
            with pytest.raises(TimeoutError, match='another program'):
                ProfileStore(path).save(Configuration(), expected_revision=1, lock_timeout=0)
    assert not (link.parent / 'profiles.lock').exists()


@pytest.mark.parametrize('profile, python', [('a\tb', '/usr/bin/python'), ('a', '/opt/a=b/python')])
def test_a_path_the_launcher_cannot_hold_is_refused_only_when_it_is_switched_on(tmp_path, profile, python):
    entry = AutostartEntry(tmp_path / profile / 'profiles.json', path=tmp_path / 'autostart/entry.desktop', executable=python)
    assert not entry.enabled()
    entry.set_enabled(False)
    with pytest.raises(ValueError, match=r'control characters|containing ='):
        entry.set_enabled(True)
    assert not entry.path.parent.exists()
