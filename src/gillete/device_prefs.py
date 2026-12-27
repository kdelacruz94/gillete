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
from .durable import durable_json
from .profiles import read_capped_bytes
from .settings import DPI_MAX, POLLING


logger = logging.getLogger(__name__)

FILE_NAME = 'devices.json'
VERSION = 1
# More than the longest document this module writes: four maps (two for each
# mouse) of MAX_TUNED identifiers of 256 characters, each up to 12 bytes long
# once escaped.
MAX_BYTES = 4 * 1024 * 1024
MAX_TUNED = 200
# The largest DPI either supported mouse accepts; each mouse's own limit is
# checked when the DPI is written to it.
DPI_LIMIT = max(DPI_MAX.values())


def preference_path(profile_path: Path):
    """Keep the original location for profiles.json, isolate alternate stores."""
    name = FILE_NAME if profile_path.name == 'profiles.json' else f'{profile_path.name}.{FILE_NAME}'
    return profile_path.with_name(name)


def default_entry():
    return {'dpi': None, 'keep_dpi': True, 'profile_polling': {}, 'profile_sensitivity': {}}


def valid_pair(value):
    return (isinstance(value, (list, tuple)) and len(value) == 2
            and all(type(v) is int and 100 <= v <= DPI_LIMIT for v in value))


def valid_profile_id(value):
    return isinstance(value, str) and 1 <= len(value) <= 256


def valid_profile_polling(value):
    if not isinstance(value, dict) or len(value) > MAX_TUNED:
        return None
    return {profile_id: hz for profile_id, hz in value.items()
            if valid_profile_id(profile_id) and type(hz) is int and hz in POLLING}


def valid_profile_sensitivity(value):
    if not isinstance(value, dict) or len(value) > MAX_TUNED:
        return None
    return {profile_id: pct for profile_id, pct in value.items()
            if valid_profile_id(profile_id) and type(pct) is int and 25 <= pct <= 300}


class DevicePreferences:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.entries = None
        self.options = {'inter_device_hypershift': False, 'notifications': True}

    def read_document(self):
        try:
            raw = read_capped_bytes(self.path, MAX_BYTES)
        except FileNotFoundError:
            return {}, {}
        data = json.loads(raw)
        if (not isinstance(data, dict) or not {'version', 'mice'} <= set(data)
                or set(data) - {'version', 'mice', 'options'}
                or type(data['version']) is not int or data['version'] != VERSION
                or not isinstance(data['mice'], dict)
                or ('options' in data and not isinstance(data['options'], dict))):
            raise ValueError('unrecognized contents')
        return data['mice'], data.get('options', {})

    def read_mice(self):
        return self.read_document()[0]

    def load(self):
        """Read the file once; a missing or damaged file means the defaults."""
        if self.entries is not None:
            return self.entries
        self.entries = {model: default_entry() for model in MODELS}
        self.options = {'inter_device_hypershift': False, 'notifications': True}
        try:
            mice, options = self.read_document()
            if type(options.get('inter_device_hypershift')) is bool:
                self.options['inter_device_hypershift'] = options['inter_device_hypershift']
            if type(options.get('notifications')) is bool:
                self.options['notifications'] = options['notifications']
            for model, entry in mice.items():
                if model not in MODELS or not isinstance(entry, dict):
                    continue
                if valid_pair(entry.get('dpi')):
                    self.entries[model]['dpi'] = tuple(entry['dpi'])
                if type(entry.get('keep_dpi')) is bool:
                    self.entries[model]['keep_dpi'] = entry['keep_dpi']
                polling_map = valid_profile_polling(entry.get('profile_polling'))
                if polling_map is not None:
                    self.entries[model]['profile_polling'] = polling_map
                sens_map = valid_profile_sensitivity(entry.get('profile_sensitivity'))
                if sens_map is not None:
                    self.entries[model]['profile_sensitivity'] = sens_map
        except (OSError, ValueError, RecursionError) as error:
            logger.warning('Device preferences in %s were not read (%s); using defaults', self.path, error)
        return self.entries

    def entry(self, model):
        raw = self.load()[model]
        return {'dpi': raw['dpi'], 'keep_dpi': raw['keep_dpi']}

    def profile_polling(self, model) -> dict[str, int]:
        return dict(self.load()[model]['profile_polling'])

    def polling_target(self, model, profile_id: str) -> int | None:
        return self.load()[model]['profile_polling'].get(profile_id)

    def set_profile_polling(self, model, profile_id: str, hz: int | None) -> bool:
        if not isinstance(profile_id, str) or not 1 <= len(profile_id) <= 256:
            raise ValueError('Invalid profile ID')
        mapping = self.load()[model]['profile_polling']
        if hz is None:
            return mapping.pop(profile_id, None) is not None
        if type(hz) is not int or hz not in POLLING:
            raise ValueError('Supported receiver polling rates are 125, 500 and 1000 Hz')
        if mapping.get(profile_id) == hz:
            return False
        if len(mapping) >= MAX_TUNED and profile_id not in mapping:
            raise ValueError(f'At most {MAX_TUNED} profiles can have a polling rate of their own on each mouse')
        mapping[profile_id] = hz
        return True

    def profile_sensitivity(self, model) -> dict[str, int]:
        return dict(self.load()[model]['profile_sensitivity'])

    def sensitivity_target(self, model, profile_id: str) -> int:
        return self.load()[model]['profile_sensitivity'].get(profile_id, 100)

    def set_profile_sensitivity(self, model, profile_id: str, percent: int | None) -> bool:
        if not isinstance(profile_id, str) or not 1 <= len(profile_id) <= 256:
            raise ValueError('Invalid profile ID')
        mapping = self.load()[model]['profile_sensitivity']
        if percent is None or percent == 100:
            return mapping.pop(profile_id, None) is not None
        if type(percent) is not int or not 25 <= percent <= 300:
            raise ValueError('Per-profile sensitivity must be an integer between 25 and 300 percent')
        if mapping.get(profile_id) == percent:
            return False
        if len(mapping) >= MAX_TUNED and profile_id not in mapping:
            raise ValueError(f'At most {MAX_TUNED} profiles can have a speed of their own on each mouse')
        mapping[profile_id] = percent
        return True

    def inter_device_hypershift(self) -> bool:
        self.load()
        return bool(self.options.get('inter_device_hypershift', False))

    def set_inter_device_hypershift(self, enabled: bool) -> bool:
        self.load()
        target = bool(enabled)
        if self.options.get('inter_device_hypershift', False) == target:
            return False
        self.options['inter_device_hypershift'] = target
        return True

    def notifications(self) -> bool:
        self.load()
        return bool(self.options.get('notifications', True))

    def set_notifications(self, enabled: bool) -> bool:
        self.load()
        target = bool(enabled)
        if self.options.get('notifications', True) == target:
            return False
        self.options['notifications'] = target
        return True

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
        doc = {'version': VERSION,
               'mice': {model: {'dpi': list(entry['dpi']) if entry['dpi'] else None,
                                'keep_dpi': entry['keep_dpi'],
                                **({'profile_polling': dict(sorted(entry['profile_polling'].items()))}
                                   if entry['profile_polling'] else {}),
                                **({'profile_sensitivity': dict(sorted(entry['profile_sensitivity'].items()))}
                                   if entry['profile_sensitivity'] else {})}
                        for model, entry in self.load().items()}}
        opts = {}
        if self.options.get('inter_device_hypershift'):
            opts['inter_device_hypershift'] = True
        if not self.options.get('notifications', True):
            opts['notifications'] = False
        if opts:
            doc['options'] = opts
        return doc

    def save(self, document=None, *, writer=durable_json):
        """Check the destination again in the worker, even if load used defaults."""
        try:
            self.read_mice()
        except (ValueError, RecursionError) as error:
            raise OSError(f'Refusing to replace {self.path}: {error}') from error
        writer(self.path, self.document() if document is None else document)
