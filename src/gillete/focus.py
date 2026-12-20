"""Hyprland focus integration and per-mouse profile/cancellation coordination."""

import asyncio
import json
import os
from pathlib import Path

from .engine import Engine
from .hyprland_ipc import hyprctl as hyprland_query
from .profiles import Configuration, PreparedConfig, Window, prepare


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
        await engine.change_profile(active.config.profiles[choice[0]])
        self.selected[identity] = choice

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
    executable = ""
    pid = data.get("pid")
    if type(pid) is int and pid > 0:
        try:
            executable = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            pass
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
        executable = ''
        pid = client.get('pid')
        if type(pid) is int and pid > 0:
            try:
                executable = os.readlink(f'/proc/{pid}/exe')
            except OSError:
                pass
        if client.get('class') or executable:
            windows.append(Window(str(client.get('address', '')), str(client.get('class', '')),
                                  str(client.get('title', '')), executable))
    return windows


class HyprlandWatcher:
    def __init__(self, coordinator: ProfileCoordinator | None, runtime: Path | None = None, signature: str | None = None,
                 *, on_config_reloaded=None, on_keymap_event=None):
        self.coordinator = coordinator
        self.runtime = runtime or Path(os.environ.get('XDG_RUNTIME_DIR') or f'/run/user/{os.getuid()}')
        self.signature = signature if signature is not None else os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
        self.on_config_reloaded = on_config_reloaded
        self.on_keymap_event = on_keymap_event
        self.last_error = ""

    def socket_path(self):
        if self.signature and "/" not in self.signature and self.signature not in {".", ".."}:
            path = self.runtime / "hypr" / self.signature / ".socket2.sock"
            if path.exists():
                return self.selected(path)
        candidates = list((self.runtime / "hypr").glob("*/.socket2.sock"))
        if len(candidates) != 1:
            raise RuntimeError("No unambiguous Hyprland event socket")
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
                    await self.monitor(reader)
                except (OSError, ValueError, RuntimeError, asyncio.TimeoutError) as error:
                    if isinstance(error, (ConnectionRefusedError, FileNotFoundError)):
                        self.signature = ""
                    self.last_error = str(error)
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

        # Hyprland repeats both active-window events whenever the focused
        # window's title changes (a browser tab counting up resends them about
        # 30 times a second). Only a new address or class is a focus move;
        # treating every repeat as one cancelled turbo and HyperShift before
        # they could run.
        focused = {b'activewindowv2>>': None, b'activewindow>>': None}

        async def events():
            while True:
                line = await reader.readline()
                if not line:
                    raise ConnectionError('Hyprland event stream disconnected')
                if line.startswith(b'configreloaded>>'):
                    if self.on_config_reloaded is not None:
                        self.on_config_reloaded()
                    if self.on_keymap_event is not None:
                        self.on_keymap_event()
                    continue
                if line.startswith(b'activelayout>>'):
                    if self.on_keymap_event is not None:
                        self.on_keymap_event()
                    continue
                kind = next((k for k in focused if line.startswith(k)), None)
                moved = False
                if kind is not None:
                    value = line[len(kind):].rstrip(b'\n')
                    identity = value if kind == b'activewindowv2>>' else value.split(b',', 1)[0]
                    if focused[kind] is None and coordinator.available:
                        current = (coordinator.window.address.removeprefix('0x').encode()
                                   if kind == b'activewindowv2>>'
                                   else coordinator.window.app_class.encode())
                        moved = identity != current
                    else:
                        moved = identity != focused[kind]
                    focused[kind] = identity
                if kind is not None or line.startswith((b'windowtitle>>', b'windowtitlev2>>')):
                    await coordinator.focus_event(moved=moved)
                    refresh.set()

        async def queries():
            while True:
                await refresh.wait()
                refresh.clear()
                revision = coordinator.focus_revision
                window = await query_window(self.signature)
                if await coordinator.focus_changed(window, revision=revision):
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
