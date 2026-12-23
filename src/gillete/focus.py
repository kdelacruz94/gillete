"""Hyprland focus integration and per-mouse profile/cancellation coordination."""

import asyncio
from collections.abc import Callable
import json
import logging
import os
from pathlib import Path
import socket

from .durable import runtime_directory
from .engine import Engine
from .hyprland_ipc import hyprctl as hyprland_query
from .profiles import Configuration, PreparedConfig, Window, prepare


logger = logging.getLogger(__name__)


class ProfileCoordinator:
    def __init__(self, config: Configuration | PreparedConfig | None):
        # None: the daemon started without a usable configuration. Focus is
        # still tracked; nothing attaches until a configuration is published.
        self.prepared = (config if config is None or isinstance(config, PreparedConfig)
                         else prepare(config))
        self.window = Window()
        self.engines: dict[str, Engine] = {}
        # (profile id, profile token) each engine runs. An unchanged pair
        # means the engine keeps its profile and nothing is cancelled.
        self.selected: dict[str, tuple[str, str | None]] = {}
        self.available = False
        self.focus_pending = False
        # The Hyprland instance the focus watcher connected to; sessions configure it.
        self.signature = ""
        # Every focus or title event bumps focus_revision. move_revision is
        # the focus_revision of the latest focus move (or loss of monitoring).
        # A query result is discarded only when a move happened after it was
        # requested; title events alone must not starve a real focus change.
        self.focus_revision = 0
        self.move_revision = 0
        self.lock = asyncio.Lock()
        # Held for a whole read-through-publication (a reload or a pin) and by
        # a session while it attaches, so no session attaches against a
        # configuration that is about to be replaced.
        self.publication = asyncio.Lock()
        # Input is admitted only while the emergency stop is confirmed bound.
        # The daemon owns that check; a coordinator on its own has no
        # shortcut, so it admits input. confirm_emergency, when set, is
        # awaited by each session immediately before its readers start.
        self.emergency_ready = True
        self.confirm_emergency = None
        self.on_engine_error = None
        # Called with (model, configuration, profile id) once a mouse runs another profile than before.
        self.on_switched: Callable[[str, Configuration, str], None] | None = None

    @property
    def config(self) -> Configuration | None:
        return None if self.prepared is None else self.prepared.config

    def selection(self, model: str, window: Window, prepared: PreparedConfig | None = None) -> tuple[str, str | None]:
        active = prepared or self.prepared
        if active is None:
            raise RuntimeError('No profile configuration is loaded')
        identifier = active.config.decision(model, window).profile_id
        return identifier, active.token(identifier)

    async def switch(self, identity: str, engine: Engine, choice: tuple[str, str | None],
                     prepared: PreparedConfig | None = None):
        active = prepared or self.prepared
        if active is None:
            raise RuntimeError('No profile configuration is loaded')
        before = self.selected.get(identity)
        await engine.change_profile(active.config.profiles[choice[0]])
        self.selected[identity] = choice
        if self.on_switched is not None and before is not None and before[0] != choice[0]:
            self.on_switched(engine.model, active.config, choice[0])

    async def attach(self, identity: str, engine: Engine):
        async with self.lock:
            if identity in self.engines:
                raise ValueError("A mouse with this identity is already attached")
            await self.switch(identity, engine, self.selection(engine.model, self.window))
            self.engines[identity] = engine

    async def detach(self, identity: str):
        async with self.lock:
            engine = self.engines.pop(identity, None)
            self.selected.pop(identity, None)
            if engine:
                await engine.disconnect()

    async def focus_event(self, *, moved):
        # Invalidate an outstanding query before waiting for an input/config
        # handler's lock. New button commands are blocked immediately; the
        # event reader keeps consuming changes while hyprctl is outstanding.
        self.focus_revision += 1
        if moved:
            self.move_revision = self.focus_revision
            self.focus_pending = True
        failures = []
        async with self.lock:
            if moved:
                for identity, engine in list(self.engines.items()):
                    try:
                        await engine.cancel()
                    except Exception as error:
                        failures.append((identity, error))
        await self._report_failures('Focus change release failed: ', failures)

    async def _report_failures(self, reason: str, failures: list[tuple[str, Exception]]):
        if self.on_engine_error is None:
            return
        for identity, error in failures:
            await self.on_engine_error(identity, reason, error)

    async def focus_changed(self, window: Window, *, revision=None):
        failures = []
        async with self.lock:
            if revision is not None and revision < self.move_revision:
                return False
            moved = self.window.address != window.address or self.window.app_class != window.app_class
            boundary = moved or self.focus_pending
            if boundary:
                self.focus_pending = True
            for identity, engine in list(self.engines.items()):
                choice = self.selection(engine.model, window)
                try:
                    if choice != self.selected.get(identity):
                        self.focus_pending = True
                        await self.switch(identity, engine, choice)
                    elif boundary:
                        # A pin controls selection, not permission to keep a game
                        # turbo running after the user leaves its window.
                        await engine.cancel()
                except Exception as error:
                    failures.append((identity, error))
            # Cancellation yields. A focus move may have invalidated this
            # result while another engine was releasing its outputs. A title
            # event alone still publishes the window; the watcher queries
            # again for the newer title.
            if revision is not None and revision < self.move_revision:
                published = False
            else:
                self.window = window
                self.available = True
                self.focus_pending = False
                published = True
        await self._report_failures('Focus change release failed: ', failures)
        return published

    async def unavailable(self):
        self.focus_revision += 1
        self.move_revision = self.focus_revision
        self.available = False
        self.focus_pending = True
        failures = []
        async with self.lock:
            self.window = Window()
            for identity, engine in list(self.engines.items()):
                try:
                    await self.switch(identity, engine, self.selection(engine.model, self.window))
                except Exception as error:
                    failures.append((identity, error))
        await self._report_failures('Focus loss release failed: ', failures)

    async def reload(self, prepared: PreparedConfig) -> dict[str, Exception]:
        """Publish a configuration prepared (and validated) off the loop.

        A mouse whose selected profile token is unchanged keeps running it,
        even across a new configuration revision, so nothing is cancelled.
        The configuration is published only after every engine has switched.
        An engine that fails to switch keeps its old profile and is returned
        (identity -> error); the caller stops its session. The others run the
        new configuration.
        """
        if not isinstance(prepared, PreparedConfig):
            raise TypeError('ProfileCoordinator.reload needs a PreparedConfig')
        failures = {}
        async with self.lock:
            for identity, engine in list(self.engines.items()):
                choice = self.selection(engine.model, self.window, prepared)
                if choice != self.selected.get(identity):
                    try:
                        await self.switch(identity, engine, choice, prepared)
                    except Exception as error:
                        failures[identity] = error
            self.prepared = prepared
        return failures


def executable_of(pid) -> str:
    """The program a process runs, or '' when that is not known."""
    if type(pid) is not int or pid <= 0:
        return ''
    try:
        # A program that was updated while open still counts as the same one.
        return os.readlink(f'/proc/{pid}/exe').removesuffix(' (deleted)')
    except OSError:
        return ''


async def query_window(signature: str) -> Window:
    try:
        output = await hyprland_query(signature, "-j", "activewindow", timeout=2.0,
                                      error_prefix="Hyprland focus query failed")
    except RuntimeError:
        raise RuntimeError("Hyprland focus query failed") from None
    if len(output) > 1024 * 1024:
        raise RuntimeError("Hyprland focus query failed")
    data = json.loads(output)
    if not isinstance(data, dict) or any(not isinstance(data.get(name, ''), str) for name in ('address', 'class', 'title')):
        raise ValueError('Invalid Hyprland active-window response')
    executable = executable_of(data.get("pid"))
    return Window(str(data.get("address", "")), str(data.get("class", "")),
                  str(data.get("title", "")), executable)


async def query_windows() -> list[Window]:
    watcher = HyprlandWatcher(None)
    watcher.socket_path()  # Require an unambiguous current desktop session.
    try:
        output = await hyprland_query(watcher.signature, '-j', 'clients', timeout=3.0,
                                      error_prefix='Could not list running applications in Hyprland')
    except RuntimeError:
        raise RuntimeError('Could not list running applications in Hyprland') from None
    if len(output) > 1024 * 1024:
        raise RuntimeError('Could not list running applications in Hyprland')
    clients = json.loads(output)
    if not isinstance(clients, list) or len(clients) > 4096:
        raise RuntimeError('Invalid application list from Hyprland')
    windows = []
    for client in clients:
        executable = executable_of(client.get('pid'))
        if client.get('class') or executable:
            windows.append(Window(str(client.get('address', '')), str(client.get('class', '')),
                                  str(client.get('title', '')), executable))
    return windows


class FocusedWindow:
    """Tells a real focus move from Hyprland repeating itself.

    Hyprland repeats both active-window events whenever the focused window's title changes (a
    browser tab counting up resends them about 30 times a second). Only a new address or class is
    a focus move; treating every repeat as one cancelled turbo and HyperShift before they could run.
    """

    def __init__(self, coordinator):
        self.coordinator = coordinator
        self.seen = {b'activewindowv2>>': None, b'activewindow>>': None}

    def moved(self, line):
        """True or False for an active-window event, None for any other line."""
        kind = next((k for k in self.seen if line.startswith(k)), None)
        if kind is None:
            return None
        value = line[len(kind):].rstrip(b'\n')
        by_address = kind == b'activewindowv2>>'
        identity = value if by_address else value.split(b',', 1)[0]
        previous = self.seen[kind]
        if previous is None and self.coordinator.available:
            window = self.coordinator.window
            previous = (window.address.removeprefix('0x') if by_address else window.app_class).encode()
        self.seen[kind] = identity
        return identity != previous


def accepts(path: Path) -> bool:
    """Whether a Hyprland listens there. One that crashed can leave its socket file behind."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
        probe.setblocking(False)
        try:
            probe.connect(str(path))
        except BlockingIOError:
            pass  # Its queue is full.
        except OSError:
            return False
    return True


class HyprlandWatcher:
    def __init__(self, coordinator: ProfileCoordinator | None, runtime: Path | None = None, signature: str | None = None,
                 *, on_config_reloaded=None, on_keymap_event=None, on_lost=None):
        self.coordinator = coordinator
        self.runtime = runtime or runtime_directory()
        self.signature = signature if signature is not None else os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
        self.on_config_reloaded = on_config_reloaded
        self.on_keymap_event = on_keymap_event
        self.on_lost = on_lost
        self.last_error = ""

    def socket_path(self):
        if self.signature and "/" not in self.signature and self.signature not in {".", ".."}:
            path = self.runtime / "hypr" / self.signature / ".socket2.sock"
            if accepts(path):
                return self.selected(path)
        candidates = [path for path in (self.runtime / "hypr").glob("*/.socket2.sock") if accepts(path)]
        if len(candidates) != 1:
            raise RuntimeError("More than one Hyprland is running for this user" if candidates else "Hyprland is not running")
        self.signature = candidates[0].parent.name
        return self.selected(candidates[0])

    def selected(self, path):
        # Publish the choice so virtual keyboards follow the instance focus comes
        # from, even when the daemon's environment lacks or misnames it.
        if self.coordinator is not None:
            self.coordinator.signature = self.signature
        return path

    async def run(self):
        coordinator = self.coordinator
        assert coordinator is not None
        try:
            while True:
                writer = None
                try:
                    reader, writer = await asyncio.open_unix_connection(str(self.socket_path()), limit=131072)
                    self.reloaded()  # It may be another Hyprland, without the stop shortcut and the keymaps.
                    await self.monitor(reader)
                except (TimeoutError, OSError, ValueError, RuntimeError) as error:
                    message = str(error) or type(error).__name__
                    if message != self.last_error:
                        self.last_error = message
                        logger.warning('Hyprland cannot be followed, so no mouse is remapped: %s', message)
                    if self.on_lost is not None:
                        self.on_lost()
                    await coordinator.unavailable()
                    await asyncio.sleep(1)
                finally:
                    if writer:
                        writer.close()
                        try:
                            await writer.wait_closed()
                        except OSError:
                            pass  # A reset socket must not prevent reconnection.
        finally:
            await coordinator.unavailable()

    def reloaded(self):
        """Hyprland may have dropped the binds and the virtual keymaps."""
        if self.on_config_reloaded is not None:
            self.on_config_reloaded()
        if self.on_keymap_event is not None:
            self.on_keymap_event()

    async def monitor(self, reader):
        """Keep consuming events independently of the single window query.

        Active-window events cancel before querying. Title notifications still
        refresh matching without canceling an otherwise unchanged profile.
        An Event coalesces refresh work; revisions prevent stale publication.
        A result made stale only by title events still publishes the window
        identity and asks for one more query to pick up the newer title.
        """
        coordinator = self.coordinator
        assert coordinator is not None
        refresh = asyncio.Event()
        refresh.set()  # Subscribe before the initial query.

        focused = FocusedWindow(coordinator)

        async def events():
            while line := await reader.readline():
                if line.startswith(b'configreloaded>>'):
                    self.reloaded()
                    continue
                if line.startswith(b'activelayout>>'):
                    if self.on_keymap_event is not None:
                        self.on_keymap_event()
                    continue
                moved = focused.moved(line)
                if moved is not None or line.startswith((b'windowtitle>>', b'windowtitlev2>>')):
                    await coordinator.focus_event(moved=bool(moved))
                    refresh.set()
            raise ConnectionError('Hyprland event stream disconnected')

        async def queries():
            while True:
                await refresh.wait()
                refresh.clear()
                revision = coordinator.focus_revision
                window = await query_window(self.signature)
                if await coordinator.focus_changed(window, revision=revision):
                    if self.last_error:
                        logger.info('Hyprland is followed again')
                    self.last_error = ''
                    if revision != coordinator.focus_revision:
                        refresh.set()

        jobs = [asyncio.create_task(events()), asyncio.create_task(queries())]
        try:
            done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
            for job in done:
                job.result()
        finally:
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
