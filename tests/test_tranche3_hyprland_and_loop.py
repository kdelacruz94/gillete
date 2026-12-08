import asyncio
from pathlib import Path
from types import SimpleNamespace

from gillete.emergency import EmergencyShortcut
from gillete.focus import HyprlandWatcher, ProfileCoordinator
from gillete.profiles import Configuration, Window
from gillete.stop_shortcut import StopShortcut


def test_stop_shortcut_ignores_submap_bindings():
    chord = StopShortcut.parse('Ctrl+Alt+Escape')
    assert chord.matches({'modmask': chord.mask, 'key': 'Escape', 'submap': ''})
    assert not chord.matches({'modmask': chord.mask, 'key': 'Escape', 'submap': 'resize'})


def test_emergency_shortcut_install_recognizes_own_lua_bind_without_receipt(tmp_path):
    async def check():
        focus = SimpleNamespace(signature='sig')
        shortcut = EmergencyShortcut(focus, receipt=tmp_path / 'missing.json', shortcut='Ctrl+Alt+Escape')
        own_bind = {'modmask': shortcut.shortcut.mask, 'key': 'Escape', 'description': shortcut.description, 'submap': ''}
        calls = []

        async def hyprctl(*args):
            calls.append(args)
            if args == ('-j', 'binds'):
                import json
                return json.dumps([own_bind])
            return 'ok'

        shortcut.hyprctl = hyprctl
        await shortcut.install()
        assert shortcut.installed and shortcut.backend == 'lua'
        # Variants may have been bound, but the base chord was recognized rather than colliding.
        assert shortcut.binding == own_bind
    asyncio.run(check())


def test_emergency_shortcut_remove_uses_owns_when_metadata_differs(tmp_path):
    async def check():
        focus = SimpleNamespace(signature='sig')
        shortcut = EmergencyShortcut(focus, receipt=tmp_path / 'emergency.json', shortcut='Ctrl+Alt+Escape')
        shortcut.installed = True
        shortcut.backend = 'lua'
        shortcut.binding = {'modmask': shortcut.shortcut.mask, 'key': 'Escape', 'description': shortcut.description, 'locked': False}
        live_bind = {'modmask': shortcut.shortcut.mask, 'key': 'Escape', 'description': shortcut.description, 'locked': True}
        unbound = []

        async def hyprctl(*args):
            if args == ('-j', 'binds'):
                import json
                return json.dumps([] if unbound else [live_bind])
            if args[0] == 'eval' and 'hl.unbind' in args[1]:
                unbound.append(args[1])
            return 'ok'

        shortcut.hyprctl = hyprctl
        await shortcut.remove()
        assert unbound and not shortcut.installed
    asyncio.run(check())


def test_hyprland_watcher_clears_stale_signature_on_connection_refused(tmp_path, monkeypatch):
    async def check():
        hypr = tmp_path / 'hypr'
        (hypr / 'dead').mkdir(parents=True)
        (hypr / 'dead' / '.socket2.sock').write_text('')
        (hypr / 'live').mkdir(parents=True)
        (hypr / 'live' / '.socket2.sock').write_text('')
        coordinator = ProfileCoordinator(Configuration())
        watcher = HyprlandWatcher(coordinator, runtime=tmp_path, signature='dead')
        seen = []

        async def fake_open(path, **_kw):
            seen.append(path)
            if 'dead' in path:
                (hypr / 'dead' / '.socket2.sock').unlink()
                raise ConnectionRefusedError('dead socket')
            raise asyncio.CancelledError

        real_sleep = asyncio.sleep
        monkeypatch.setattr(asyncio, 'open_unix_connection', fake_open)
        monkeypatch.setattr(asyncio, 'sleep', lambda _t: real_sleep(0))
        try:
            await watcher.run()
        except asyncio.CancelledError:
            pass
        assert len(seen) == 2 and 'dead' in seen[0] and 'live' in seen[1]
        assert watcher.signature == 'live'
    asyncio.run(check())


def test_hyprland_watcher_does_not_cancel_on_first_repeat_of_already_focused_window(monkeypatch):
    async def check():
        coordinator = ProfileCoordinator(Configuration())
        await coordinator.focus_changed(Window('0xabc', 'vivaldi-stable', 'Tab 1'))
        events = []
        orig_focus_event = coordinator.focus_event

        async def spy_focus_event(*, moved):
            events.append(moved)
            await orig_focus_event(moved=moved)

        coordinator.focus_event = spy_focus_event
        watcher = HyprlandWatcher(coordinator, signature='sig')
        import gillete.focus as focus_mod

        async def fake_query(_sig):
            return Window('0xabc', 'vivaldi-stable', 'Tab 2')

        monkeypatch.setattr(focus_mod, 'query_window', fake_query)
        reader = asyncio.StreamReader()
        reader.feed_data(b'activewindowv2>>abc\nactivewindow>>vivaldi-stable,Tab 2\n')
        reader.feed_eof()
        try:
            await watcher.monitor(reader)
        except ConnectionError:
            pass
        assert events == [False, False]
    asyncio.run(check())


def test_systemd_unit_does_not_set_no_new_privileges():
    unit = Path(__file__).resolve().parents[1] / 'packaging/gillete.service'
    active_lines = [line.strip() for line in unit.read_text().splitlines() if line.strip() and not line.strip().startswith('#')]
    assert not any(line.startswith('NoNewPrivileges=') for line in active_lines)
