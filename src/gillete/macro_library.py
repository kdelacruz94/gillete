"""Reusable named macro library stored beside profiles.json.

Kept in its own versioned JSON file so profiles.json keeps schema version 1
and older Gillete builds remain fully compatible.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import json
import os
from pathlib import Path
from uuid import uuid4

from .model import Action, ConfigurationError
from .onboard import durable_json
from .profiles import read_capped_bytes

FILE_NAME = 'macros.json'
VERSION = 1
MAX_BYTES = 2 * 1024 * 1024
MAX_MACROS = 500
MAX_NAME_LEN = 256


def library_path(profile_path: Path) -> Path:
    """Keep the default name beside profiles.json, isolate alternate stores."""
    name = FILE_NAME if profile_path.name == 'profiles.json' else f'{profile_path.name}.{FILE_NAME}'
    return profile_path.with_name(name)


@dataclass(frozen=True)
class NamedMacro:
    id: str
    name: str
    action: Action

    def __post_init__(self):
        if not isinstance(self.id, str) or not self.id or len(self.id) > 128:
            raise ConfigurationError('Invalid macro library ID')
        if not isinstance(self.name, str) or not self.name.strip():
            raise ConfigurationError('Macro name must not be empty')
        if len(self.name) > MAX_NAME_LEN:
            raise ConfigurationError(f'Macro name must be {MAX_NAME_LEN} characters or fewer')
        if not isinstance(self.action, Action) or self.action.kind != 'macro':
            raise ConfigurationError('Macro library entries must store macro actions')

    def json(self) -> dict:
        return {'id': self.id, 'name': self.name.strip(), 'action': self.action.json()}

    @classmethod
    def parse(cls, data) -> NamedMacro:
        if not isinstance(data, dict) or set(data) != {'id', 'name', 'action'}:
            raise ConfigurationError('Malformed macro library entry')
        return cls(data['id'], data['name'], Action.parse(data['action']))


class MacroLibrary:
    """Persistent store of named, reusable macros."""

    def __init__(self, path: Path):
        self.path = Path(path)

    @contextmanager
    def _lock(self):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock_path = self.path.with_name(self.path.name + '.lock')
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def read(self) -> dict[str, NamedMacro]:
        try:
            raw = read_capped_bytes(self.path, MAX_BYTES)
        except FileNotFoundError:
            return {}
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError) as error:
            raise ConfigurationError(f'Cannot read macro library: {error}') from error
        if (not isinstance(data, dict) or set(data) != {'version', 'macros'}
                or type(data['version']) is not int or data['version'] != VERSION
                or not isinstance(data['macros'], list) or len(data['macros']) > MAX_MACROS):
            raise ConfigurationError('Unrecognized macro library format')
        entries: dict[str, NamedMacro] = {}
        for item in data['macros']:
            entry = NamedMacro.parse(item)
            if entry.id in entries:
                raise ConfigurationError('Duplicate macro library ID')
            entries[entry.id] = entry
        return entries

    def save(self, macros: dict[str, NamedMacro]):
        if len(macros) > MAX_MACROS:
            raise ConfigurationError(f'Macro library limit is {MAX_MACROS} entries')
        payload = {'version': VERSION, 'macros': [entry.json() for entry in macros.values()]}
        encoded = (json.dumps(payload, indent=2, ensure_ascii=False) + '\n').encode()
        if len(encoded) > MAX_BYTES:
            raise ConfigurationError('Macro library exceeds size limit')
        durable_json(self.path, payload)

    def add(self, name: str, action: Action) -> NamedMacro:
        with self._lock():
            macros = self.read()
            entry = NamedMacro(uuid4().hex, name.strip(), action)
            macros[entry.id] = entry
            self.save(macros)
            return entry

    def update(self, macro_id: str, *, name: str | None = None, action: Action | None = None) -> NamedMacro:
        with self._lock():
            macros = self.read()
            if macro_id not in macros:
                raise ConfigurationError('Macro not found in library')
            current = macros[macro_id]
            updated = NamedMacro(macro_id, (current.name if name is None else name).strip(),
                                 current.action if action is None else action)
            macros[macro_id] = updated
            self.save(macros)
            return updated

    def duplicate(self, macro_id: str) -> NamedMacro:
        with self._lock():
            macros = self.read()
            if macro_id not in macros:
                raise ConfigurationError('Macro not found in library')
            source = macros[macro_id]
            used = {m.name for m in macros.values()}
            suffix = ' copy'
            base = source.name[:MAX_NAME_LEN - len(suffix)].rstrip() or 'Macro'
            candidate = f'{base}{suffix}'
            index = 2
            while candidate in used:
                suffix = f' copy {index}'
                base = source.name[:MAX_NAME_LEN - len(suffix)].rstrip() or 'Macro'
                candidate = f'{base}{suffix}'
                index += 1
            entry = NamedMacro(uuid4().hex, candidate, source.action)
            macros[entry.id] = entry
            self.save(macros)
            return entry

    def delete(self, macro_id: str) -> bool:
        with self._lock():
            macros = self.read()
            if macro_id not in macros:
                return False
            del macros[macro_id]
            self.save(macros)
            return True
