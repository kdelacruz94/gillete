"""Per-mouse settings Gillete keeps on the computer: the DPI to put back.

While no session owns a mouse (just switched on, still waking, Gillete not
running) its own DPI buttons change the DPI stored on it. When "keep DPI" is
on, the service remembers the last DPI set through Gillete (the editor or a
mapped DPI button) and sets it again whenever a session starts.

Kept in its own file next to profiles.json, so the profile file's schema is
unchanged and an older Gillete simply ignores this one.
"""

import json
import logging
from pathlib import Path

from .model import MODELS
from .onboard import durable_json
from .profiles import read_capped_bytes
from .settings import DPI_MAX


logger = logging.getLogger(__name__)

FILE_NAME = 'devices.json'
VERSION = 1
MAX_BYTES = 64 * 1024
# The largest DPI either supported mouse accepts; each mouse's own limit is
# checked when the DPI is written to it.
DPI_LIMIT = max(DPI_MAX.values())


def preference_path(profile_path: Path):
    """Keep the original location for profiles.json, isolate alternate stores."""
    name = FILE_NAME if profile_path.name == 'profiles.json' else f'{profile_path.name}.{FILE_NAME}'
    return profile_path.with_name(name)


def default_entry():
    return {'dpi': None, 'keep_dpi': True}


def valid_pair(value):
    return (isinstance(value, (list, tuple)) and len(value) == 2
            and all(type(v) is int and 100 <= v <= DPI_LIMIT for v in value))


class DevicePreferences:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.entries = None

    def read_mice(self):
        try:
            raw = read_capped_bytes(self.path, MAX_BYTES)
        except FileNotFoundError:
            return {}
        data = json.loads(raw)
        if (not isinstance(data, dict) or set(data) != {'version', 'mice'}
                or type(data['version']) is not int or data['version'] != VERSION
                or not isinstance(data['mice'], dict)):
            raise ValueError('unrecognized contents')
        return data['mice']

    def load(self):
        """Read the file once; a missing or damaged file means the defaults."""
        if self.entries is not None:
            return self.entries
        self.entries = {model: default_entry() for model in MODELS}
        try:
            for model, entry in self.read_mice().items():
                if model not in MODELS or not isinstance(entry, dict):
                    continue
                if valid_pair(entry.get('dpi')):
                    self.entries[model]['dpi'] = tuple(entry['dpi'])
                if type(entry.get('keep_dpi')) is bool:
                    self.entries[model]['keep_dpi'] = entry['keep_dpi']
        except (OSError, ValueError, RecursionError) as error:
            logger.warning('Device preferences in %s were not read (%s); using defaults', self.path, error)
        return self.entries

    def entry(self, model):
        return dict(self.load()[model])

    def restore_target(self, model):
        """The DPI to set when this mouse's session starts, or None."""
        entry = self.load()[model]
        return entry['dpi'] if entry['keep_dpi'] and entry['dpi'] is not None else None

    def remember(self, model, pair):
        """Record a DPI Gillete set; returns whether the file needs saving."""
        entry = self.load()[model]
        pair = tuple(pair)
        if not valid_pair(pair) or not entry['keep_dpi'] or entry['dpi'] == pair:
            return False
        entry['dpi'] = pair
        return True

    def set_keep(self, model, keep, pair=None):
        entry = self.load()[model]
        entry['keep_dpi'] = bool(keep)
        if keep and pair is not None and valid_pair(pair):
            entry['dpi'] = tuple(pair)

    def document(self):
        return {'version': VERSION,
                'mice': {model: {'dpi': list(entry['dpi']) if entry['dpi'] else None, 'keep_dpi': entry['keep_dpi']}
                         for model, entry in self.load().items()}}

    def save(self, document=None, *, writer=durable_json):
        """Check the destination again in the worker, even if load used defaults."""
        try:
            self.read_mice()
        except (ValueError, RecursionError) as error:
            raise OSError(f'Refusing to replace {self.path}: {error}') from error
        writer(self.path, self.document() if document is None else document)
