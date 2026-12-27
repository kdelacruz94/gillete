"""Emergency-stop variants: the chord with every absent modifier set added."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest

from gillete.emergency import EmergencyShortcut
from gillete.profiles import ProfileStore
from gillete.stop_shortcut import StopShortcut
from service_helpers import bound, chords, Desktop, serving



def labels(value):
    return {chord.label for chord in StopShortcut.parse(value).variants}


def test_a_bare_chord_yields_every_missing_modifier_variant():
    expected = {'+'.join((*mods, 'F10')) for mods in (
        ('Ctrl',), ('Alt',), ('Shift',), ('Super',),
        ('Ctrl', 'Alt'), ('Ctrl', 'Shift'), ('Ctrl', 'Super'), ('Alt', 'Shift'), ('Alt', 'Super'), ('Shift', 'Super'),
        ('Ctrl', 'Alt', 'Shift'), ('Ctrl', 'Alt', 'Super'), ('Ctrl', 'Shift', 'Super'), ('Alt', 'Shift', 'Super'),
        ('Ctrl', 'Alt', 'Shift', 'Super'))}
    assert labels('F10') == expected and len(StopShortcut.parse('F10').variants) == 15
    assert labels('Ctrl+Alt+Pause') == {'Ctrl+Alt+Shift+Pause', 'Ctrl+Alt+Super+Pause', 'Ctrl+Alt+Shift+Super+Pause'}


def test_a_chord_with_shift_and_ctrl_yields_only_super_and_alt_variants():
    assert labels('Ctrl+Shift+F8') == {'Ctrl+Alt+Shift+F8', 'Ctrl+Shift+Super+F8', 'Ctrl+Alt+Shift+Super+F8'}
    assert labels('Ctrl+Alt+Shift+Super+F8') == set()


@pytest.mark.parametrize('backend', ['lua', 'legacy'])
def test_variants_are_bound_a_foreign_one_is_skipped_and_remove_keeps_it(tmp_path, backend):
    async def check():
        shortcut = EmergencyShortcut(SimpleNamespace(signature='test'), tmp_path / 'stop.json', shortcut='Ctrl+Shift+F8')
        desktop = Desktop(shortcut, backend=backend)
        foreign = {'key': 'F8', 'modmask': StopShortcut.parse('Ctrl+Shift+Super+F8').mask,
                   'dispatcher': 'exec', 'arg': 'user action'}
        desktop.bindings.append(dict(foreign))
        shortcut.hyprctl = desktop
        await shortcut.install()
        assert shortcut.skipped == ['Ctrl+Shift+Super+F8']
        assert sorted(shortcut.variants) == ['Ctrl+Alt+Shift+F8', 'Ctrl+Alt+Shift+Super+F8']
        assert chords(desktop) == bound(shortcut)  # Every chord bound once; the foreign one is the user's.
        assert await shortcut.verify()
        await shortcut.remove()
        assert desktop.bindings == [foreign] and not shortcut.receipt.exists() and not shortcut.installed
    asyncio.run(check())


def test_a_variant_another_program_binds_at_the_same_moment_is_not_taken_for_ours(tmp_path):
    async def check():
        shortcut = EmergencyShortcut(SimpleNamespace(signature='test'), tmp_path / 'stop.json', shortcut='Ctrl+Shift+F8')
        desktop = Desktop(shortcut)
        contested = StopShortcut.parse('Ctrl+Shift+Super+F8')

        async def hyprctl(*args):
            reply = await desktop(*args)
            if args[0] == 'eval' and args[1].startswith('hl.bind(' + contested.lua.join('""')):
                desktop.bindings.append({'key': 'F8', 'modmask': contested.mask, 'dispatcher': 'exec', 'arg': 'user action'})
            return reply
        shortcut.hyprctl = hyprctl
        await shortcut.install()
        assert shortcut.installed and shortcut.skipped == [contested.label] and contested.label not in shortcut.variants
        assert len(shortcut.variants) == 2
    asyncio.run(check())


def test_verify_reports_a_bind_a_reload_removed(tmp_path):
    async def check():
        shortcut = EmergencyShortcut(SimpleNamespace(signature='test'), tmp_path / 'stop.json')
        desktop = Desktop(shortcut)
        shortcut.hyprctl = desktop
        await shortcut.install()
        assert await shortcut.verify() and shortcut.installed
        desktop.bindings.clear()  # A Hyprland config reload clears every bind.
        assert not await shortcut.verify() and not shortcut.installed
        await shortcut.install()  # The reinstall path keeps install's collision checks.
        assert chords(desktop) == bound(shortcut) and await shortcut.verify()
        desktop.bindings[:] = [{'key': 'Pause', 'modmask': 12, 'dispatcher': 'exec', 'arg': 'user'}]
        assert not await shortcut.verify()  # Another program's bind is never claimed.
        with pytest.raises(RuntimeError, match='already bound'):
            await shortcut.install()
        assert desktop.bindings == [{'key': 'Pause', 'modmask': 12, 'dispatcher': 'exec', 'arg': 'user'}]
    asyncio.run(check())


def test_the_stop_shortcut_runs_a_command_that_stops_the_actions(tmp_path, monkeypatch):
    """Hyprland gives this line to a shell, outside the service and with little in the environment."""
    async def check():
        with TemporaryDirectory(prefix='gillete-stop-') as runtime:  # The path of a socket has to be short.
            store, stopped = ProfileStore(tmp_path / 'profiles.json'), []
            async with serving(store, Path(runtime) / 'gillete/control.sock', monkeypatch) as daemon:
                async def stop_actions():
                    stopped.append(True)
                daemon.stop_actions = stop_actions
                process = await asyncio.create_subprocess_shell(
                    daemon.emergency.shortcut.command, cwd='/', env={'XDG_RUNTIME_DIR': runtime, 'HOME': str(tmp_path)},
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
                said, _ = await asyncio.wait_for(process.communicate(), 60)
                assert process.returncode == 0, said.decode()
        assert stopped == [True]
    asyncio.run(check())
