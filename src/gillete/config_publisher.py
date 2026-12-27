"""Puts profile changes into effect: edits of the file, and profiles chosen on the mouse.

A candidate is read, checked against every running mouse, and only then
published. A rejected one stops nothing: the last good configuration stays.
"""

import asyncio
from collections.abc import Callable
import hashlib
import logging
import time

from .inotify_watch import DirectoryWatch
from .model import ConfigurationError
from .profiles import Configuration, ConflictError, parse_prepared, prepare, read_capped_bytes
from .session_errors import SessionInterrupted, describe
from .wakeups import woken


# An unchanged stat token skips reading the profile file, but the file is
# still read and hashed this often in case a rewrite kept the same token.
RECHECK_SECONDS = 10
WATCH_SECONDS = 2.0
# Fallback recheck interval when Linux inotify is watching the directory.
INOTIFY_FALLBACK_SECONDS = 30.0
# A pin waits at most this long for another program's lock on the profile file.
SAVE_LOCK_SECONDS = 2
MISSING = 'missing'  # The digest of no file.


logger = logging.getLogger(__name__)


def read_profile_file(store):
    """Worker thread: the capped bytes and their SHA-256, or None if missing."""
    try:
        data = read_capped_bytes(store.path, store.MAX_BYTES)
    except FileNotFoundError:
        return None, MISSING
    return data, hashlib.sha256(data).hexdigest()


def first_load(store):
    """(prepared, digest, error) at startup.

    An unreadable or invalid file does not stop the service: it starts inert
    (status and focus work; enable and pin are refused) until the first valid
    publication applies the saved chord and startup choices.
    """
    try:
        data, digest = read_profile_file(store)
        prepared = parse_prepared(data, store.path) if data is not None else prepare(Configuration())
    except Exception as error:
        return None, None, 'Profile file could not be loaded: ' + describe(error)
    return prepared, digest, ''


class ConfigPublisher:
    def __init__(self, store, coordinator, supervisor, *, digest, error, on_first: Callable):
        self.store, self.coordinator, self.supervisor = store, coordinator, supervisor
        self.on_first = on_first
        self.error = error
        # Serializes every read-through-publication of the configuration
        # (file reloads and profile pins), so the later one is in effect.
        # Sessions take the same lock to attach.
        self.lock = coordinator.publication
        self.token = None
        # Only identify bytes that were successfully published. In particular,
        # a repeated parse failure must not look like a return to a good file.
        self.digest = digest
        self.checked_at = 0.0
        self.clock = time.monotonic
        self.changed = asyncio.Event()
        self.watcher = DirectoryWatch(store.path, self.changed.set)

    def require_loaded(self) -> Configuration:
        if self.coordinator.prepared is None:
            raise ValueError(self.error or 'No profile configuration is loaded')
        return self.coordinator.prepared.config

    def validate(self, config):
        """Raises when a running mouse cannot do what the profiles ask for."""
        for session in self.supervisor.sessions.values():
            try:
                session.validate_profiles(config)
            except SessionInterrupted:
                pass  # Not known without reading the mouse again: publish() makes this session start over.

    async def publish(self, prepared):
        """Commit a validated candidate, on the loop, with the publication lock held.

        A session whose device check has not seen this candidate (one that
        reached preflight after validate ran) is checked now. One that rejects
        it is stopped fail-closed, and detached first, so it never runs the
        candidate; the other sessions do. One that has to read its mouse again
        for the answer is stopped the same way, and reconnects.
        """
        rejected = []
        for session in list(self.supervisor.sessions.values()):
            if session.engine is None or session.checked is prepared:
                continue
            try:
                session.validate_profiles(prepared)
            except Exception as error:
                rejected.append((session, error))
        for session, error in rejected:
            await self.supervisor.stop_session(session, session.device.identity,
                                               'The new profile configuration cannot run on this mouse: ', error)
        failures = await self.coordinator.reload(prepared)
        # A mouse that could not switch (for example an output release
        # error) is stopped fail-closed; the other keeps the new configuration.
        for identity, error in failures.items():
            await self.supervisor.stop_identity(identity, 'Could not apply the new profile configuration: ', error)

    # Profiles chosen on the mouse or in the editor.

    def prepare_pin(self, model, identifier, *, current=None):
        """Worker thread: read the profile file, apply the pin and prepare it."""
        config = self.store.read_for_pin()
        if identifier is None or identifier == ':automatic':
            config.pinned.pop(model, None)
        elif identifier in (':next', ':prev'):
            order = list(config.profiles)
            if not order:
                raise ValueError('No profiles configured')
            active = current if current in config.profiles else config.pinned.get(model, config.defaults[model])
            index = order.index(active) if active in order else 0
            step = 1 if identifier == ':next' else -1
            config.pinned[model] = order[(index + step) % len(order)]
        else:
            if identifier not in config.profiles:
                raise ValueError('Unknown profile')
            config.pinned[model] = identifier
        return prepare(config)

    async def pin(self, model, identifier):
        self.require_loaded()
        # The publication lock is held until the save and the publication
        # have settled, whether they succeeded or failed.
        async with self.lock:
            try:
                await self.save_pin(model, identifier)
            except ConflictError:
                # An editor saved between the read and the save. The choice holds for what it saved, too.
                await self.save_pin(model, identifier)

    async def save_pin(self, model, identifier):
        session = self.supervisor.sessions.get(model)
        current = (session.engine.profile.id
                   if session is not None and session.engine is not None else None)
        prepared = await asyncio.to_thread(self.prepare_pin, model, identifier, current=current)
        # Only the device-dependent check runs on the loop.
        self.validate(prepared)
        config = prepared.config
        save = asyncio.create_task(asyncio.to_thread(
            self.store.save, config, expected_revision=config.revision, lock_timeout=SAVE_LOCK_SECONDS))
        try:
            encoded = await asyncio.shield(save)
        except asyncio.CancelledError:
            # A saved file is still published, so it and the running
            # configuration agree.
            try:
                encoded = await save
            except Exception:
                raise asyncio.CancelledError from None
            await self.publish_saved(prepared, encoded)
            raise
        await self.publish_saved(prepared, encoded)

    async def publish_saved(self, prepared, encoded):
        await self.publish(prepared)
        # The watcher re-reads the new file once and finds it is what was
        # just published, so it does not parse it again.
        self.token, self.digest = None, hashlib.sha256(encoded).hexdigest()
        self.error = ''

    # Edits of the file.

    async def read_changed(self):
        """Return the candidate configuration and its digest, or None if unchanged."""
        now = self.clock()
        try:
            stat = self.store.path.stat()
            token = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        except FileNotFoundError:
            token = MISSING
        if token == self.token and now - self.checked_at < RECHECK_SECONDS:
            return None
        # Record the attempt first: a file that cannot be read or parsed is
        # not retried until it changes or the next forced check.
        self.token, self.checked_at = token, now
        if token != MISSING and stat.st_size > self.store.MAX_BYTES:
            raise ConfigurationError('Configuration exceeds size limit')
        data, digest = await asyncio.to_thread(read_profile_file, self.store)
        if digest == self.digest:
            self.error = ''
            return None
        if data is None:
            if self.coordinator.prepared is not None:
                # Moved or deleted, perhaps only for now. Starting over from the default is for a new start.
                raise ConfigurationError('The profiles file is missing. Put it back or save a change in the editor. '
                                         'A restart of the service begins with the default profile')
            return await asyncio.to_thread(prepare, Configuration()), digest
        return await asyncio.to_thread(parse_prepared, data, self.store.path), digest

    async def reload(self):
        async with self.lock:
            try:
                candidate = await self.read_changed()
                if candidate is None:
                    return
                prepared, digest = candidate
                self.validate(prepared)
                first = self.coordinator.prepared is None
                await self.publish(prepared)
                if first:
                    self.on_first(prepared)
                self.digest = digest
                self.error = ''
            except Exception as error:
                # A rejected change stops nothing: the mice keep the last good
                # configuration until a valid file is published. Any failure is
                # reported this way, so the watch task never dies.
                message = 'Latest profile change was not applied: ' + describe(error)
                if self.error != message:
                    self.error = message
                    logger.exception('Latest profile change was not applied')

    async def watch(self, shutdown: asyncio.Event):
        try:
            while not shutdown.is_set():
                self.watcher.start()  # Before reading, so no change falls in between.
                await self.reload()
                await woken(self.changed, INOTIFY_FALLBACK_SECONDS if self.watcher.active else WATCH_SECONDS, shutdown)
        finally:
            self.watcher.stop()
