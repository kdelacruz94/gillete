"""Changing what the service owns, from the editor and the command line.

A running service makes the change itself, so what it holds in memory and what is on disk stay the
same. Without one the file is changed here, while the service's lock keeps one from starting.
"""

from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import os

from .control_client import request, ServiceNotRunning, socket_path
from .device_prefs import DevicePreferences, preference_path
from .model import ConfigurationError, MODELS


@dataclass(frozen=True)
class Selection:
    model: str
    profile: str | None  # None: the window rules choose it.
    status: dict | None  # None: no service runs, and the choice was saved for the next one.


@contextmanager
def offline_lock(path):
    directory = path.parent
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = directory.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError('Service directory must be private to this desktop user')
    descriptor = os.open(directory / 'service.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try: fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError('The service is starting, stopping or unreachable; try again when it has settled') from error
        yield
    finally:
        os.close(descriptor)


async def select(store, model, identifier, *, path=None):
    if model not in MODELS or identifier is not None and (not isinstance(identifier, str) or not identifier):
        raise ConfigurationError('Choose a mouse and a profile, or Automatic')
    path = path or socket_path()
    try:
        # The explicit command keeps a profile whose actual ID is "automatic"
        # distinct from choosing Automatic. A lost reply never permits a local
        # fallback: the live mutation may already have taken effect.
        status = await request('select-profile', model=model, profile=identifier, path=path, config_path=store.path)
        try:
            if (status['running'] is not True or status['config_path'] != str(store.path.resolve())
                    or status['devices'][model]['mode'] != ('automatic' if identifier is None else 'pinned')):
                raise ValueError('Unexpected selection acknowledgement')
        except (KeyError, TypeError, ValueError) as error:
            raise RuntimeError('The service did not acknowledge profile selection; refresh its status before retrying') from error
        return Selection(model, identifier, status)
    except (FileNotFoundError, ConnectionRefusedError):
        pass
    except RuntimeError as error:
        if str(error) == 'Unknown service command':
            raise RuntimeError('Restart the running Gillete service to update profile-selection support') from error
        raise
    # The daemon holds this lock from before listening until all device cleanup
    # finishes. Keep it through the local revision-checked save, so a concurrent
    # daemon start cannot race an unvalidated offline pin into a live session.
    with offline_lock(path):
        config = store.read_for_pin()
        if identifier is None:
            config.pinned.pop(model, None)
        else:
            if identifier not in config.profiles:
                raise ConfigurationError('The selected profile no longer exists; reload profiles')
            config.pinned[model] = identifier
        store.save(config, expected_revision=config.revision)
    return Selection(model, identifier, None)


async def change_preferences(store, requests, change, *, path=None):
    """Change devices.json. Returns the service's answer, or None when it was changed here.

    requests are the service's (command, model, settings) for it; change(preferences) does the same
    to the file. Without a cached status a window can't tell whether a service runs, so always ask.
    """
    path = path or socket_path()
    try:
        answer = {}
        for number, (command, model, settings) in enumerate(requests):
            try:
                answer = await request(command, model=model, settings=settings, path=path, config_path=store.path)
            except (OSError, RuntimeError) as error:
                if number and not isinstance(error, ServiceNotRunning):
                    raise RuntimeError(f'{error} (the other change was saved)') from error
                raise
        return answer
    except ServiceNotRunning:
        pass
    with offline_lock(path):
        preferences = DevicePreferences(preference_path(store.path))
        change(preferences)
        preferences.save()
    return None
