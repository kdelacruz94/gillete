"""The Hyprland focus watcher, the emergency shortcut it carries, and the unit file."""

import asyncio
from configparser import ConfigParser
from pathlib import Path
import socket
from types import SimpleNamespace

import pytest

from gillete import focus
from gillete.emergency import EmergencyShortcut
from gillete.focus import HyprlandWatcher, ProfileCoordinator
from gillete.profiles import Configuration, Window
from service_helpers import until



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


class Hyprland:
    """The event socket of one running Hyprland."""
    def __init__(self, signature):
        self.path, self.clients = Path('hypr', signature, '.socket2.sock'), []
        self.path.parent.mkdir(parents=True)

    async def start(self):
        self.server = await asyncio.start_unix_server(lambda _reader, writer: self.clients.append(writer), self.path)
        return self

    def crash(self):
        """It leaves the file of its socket behind."""
        self.server.close()
        for writer in self.clients:
            writer.transport.abort()
        self.path.unlink(missing_ok=True)  # Some versions of Python do this when a server closes.
        with socket.socket(socket.AF_UNIX) as left:
            left.bind(str(self.path))


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    """Follow the Hyprlands started in this directory, and try again soon after a failure."""
    monkeypatch.chdir(tmp_path)  # The path of a socket has to be short.
    pause = asyncio.sleep
    monkeypatch.setattr(asyncio, 'sleep', lambda seconds: pause(min(seconds, .01)))

    async def query(signature):
        return Window('0x1', signature)
    monkeypatch.setattr(focus, 'query_window', query)


@pytest.mark.parametrize('inherited', ['old', ''])
def test_a_hyprland_that_crashed_does_not_hide_the_one_that_replaced_it(desktop, caplog, inherited):
    async def check():
        caplog.set_level('INFO', 'gillete.focus')
        coordinator, lost, reloaded = ProfileCoordinator(Configuration()), [], []
        watcher = HyprlandWatcher(coordinator, Path(), inherited, on_lost=lambda: lost.append(coordinator.available),
                                  on_config_reloaded=lambda: reloaded.append(watcher.signature))
        old = await Hyprland('old').start()
        following = asyncio.create_task(watcher.run())
        await until(lambda: coordinator.available)
        assert coordinator.window.app_class == coordinator.signature == 'old'
        old.crash()
        await until(lambda: len(lost) > 5)
        assert lost[:2] == [True, False] and not coordinator.available and watcher.last_error == 'Hyprland is not running'
        new = await Hyprland('new').start()
        await until(lambda: coordinator.available)
        assert coordinator.window.app_class == coordinator.signature == 'new' and not watcher.last_error
        assert old.path.exists() and reloaded == ['old', 'new']  # Its binds and keymaps are looked for in the new one.
        assert [record.getMessage() for record in caplog.records] == [
            'Hyprland cannot be followed, so no mouse is remapped: Hyprland event stream disconnected',
            'Hyprland cannot be followed, so no mouse is remapped: Hyprland is not running', 'Hyprland is followed again']
        following.cancel()
        await asyncio.gather(following, return_exceptions=True)
        new.crash()
    asyncio.run(check())


def test_which_hyprland_is_followed_is_never_a_guess(desktop):
    async def check():
        one, two = [await Hyprland(name).start() for name in ('one', 'two')]
        assert HyprlandWatcher(None, Path(), 'two').socket_path() == two.path
        for unknown in ('', 'gone', '..'):
            with pytest.raises(RuntimeError, match='More than one Hyprland is running for this user'):
                HyprlandWatcher(None, Path(), unknown).socket_path()
        one.crash()
        assert HyprlandWatcher(None, Path(), 'one').socket_path() == two.path
        two.crash()
        with pytest.raises(RuntimeError, match='Hyprland is not running'):
            HyprlandWatcher(None, Path(), 'two').socket_path()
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


def test_systemd_unit_gives_up_on_a_service_that_keeps_failing():
    """Five starts in five minutes. Without these, or in [Service], systemd would restart it for ever."""
    unit = ConfigParser(interpolation=None, strict=False)
    unit.optionxform = lambda optionstr: optionstr
    unit.read(Path(__file__).resolve().parents[1] / 'packaging/gillete.service')
    assert unit['Service']['Restart'] == 'on-failure'
    limits = {name: int(unit['Unit'][name]) for name in ('StartLimitIntervalSec', 'StartLimitBurst')}
    assert limits == {'StartLimitIntervalSec': 300, 'StartLimitBurst': 5}
    assert int(unit['Service']['RestartSec'].rstrip('s')) * limits['StartLimitBurst'] < limits['StartLimitIntervalSec']
