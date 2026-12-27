"""Per-mouse settings Gillete keeps on the computer: the DPI and the sensor settings to put back.

While no session owns a mouse (just switched on, still waking, Gillete not
running) its own DPI buttons change the DPI stored on it. When "keep DPI" is
on, the service remembers the last DPI set through Gillete (the editor or a
mapped DPI button) and sets it again whenever a session starts.

Both mice turn Smart Tracking off when they are switched off, and the separate lift-off and landing
distances need that. What was chosen in Gillete is remembered and set again as well.

Kept in its own file next to profiles.json, so the profile file's schema is
unchanged and an older Gillete simply ignores this one.
"""

import json
import logging
from pathlib import Path
from typing import Any

from .model import MODELS
from .durable import durable_json
from .hardware_extras import LANDING_STEPS, LIFT_STEPS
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
    return {'dpi': None, 'keep_dpi': True, 'sensor': {}, 'profile_polling': {}, 'profile_sensitivity': {}}


def default_options():
    return {'inter_device_hypershift': False, 'notifications': True}


def valid_pair(value):
    return (isinstance(value, (list, tuple)) and len(value) == 2
            and all(type(v) is int and 100 <= v <= DPI_LIMIT for v in value))


def valid_sensor(value):
    """Whether these are settings that sensor_to_restore gives."""
    if not isinstance(value, dict) or value.get('smart_tracking') is not True:
        return value == {}
    lift, landing = value.get('lift_off_steps'), value.get('landing_steps')
    return value.keys() == {'smart_tracking'} or (
        value.keys() == {'smart_tracking', 'lift_off_distance', 'lift_off_steps', 'landing_steps'}
        and value['lift_off_distance'] == 'separate' and type(lift) is int and type(landing) is int
        and lift in LIFT_STEPS and landing in LANDING_STEPS and landing < lift)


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
        self.entries: dict[str, dict[str, Any]] = {model: default_entry() for model in MODELS}
        self.options = default_options()
        # Until the file was read once, because it is missing, damaged or still being written, the defaults
        # above count. What is set meanwhile is kept here as well, and is made again on what the file holds.
        self.unread = True
        self.changes: dict[tuple[str, ...], Any] = {}
        self.tried: object = ()  # What the file looked like at the last try; nothing looks like this.

    def read_document(self):
        data = json.loads(read_capped_bytes(self.path, MAX_BYTES))
        if (not isinstance(data, dict) or not {'version', 'mice'} <= set(data)
                or set(data) - {'version', 'mice', 'options'}
                or type(data['version']) is not int or data['version'] != VERSION
                or not isinstance(data['mice'], dict)
                or ('options' in data and not isinstance(data['options'], dict))):
            raise ValueError('unrecognized contents')
        return data['mice'], data.get('options', {})

    def read(self):
        """Take over what the file holds. When it cannot be read, everything stays as it is."""
        mice, options = self.read_document()
        self.entries, self.options = {model: default_entry() for model in MODELS}, default_options()
        for name in self.options:
            if type(options.get(name)) is bool:
                self.options[name] = options[name]
        for model, entry in mice.items():
            if model not in MODELS or not isinstance(entry, dict):
                continue
            if valid_pair(entry.get('dpi')):
                self.entries[model]['dpi'] = tuple(entry['dpi'])
            if type(entry.get('keep_dpi')) is bool:
                self.entries[model]['keep_dpi'] = entry['keep_dpi']
            if valid_sensor(entry.get('sensor')):
                self.entries[model]['sensor'] = entry['sensor']
            polling_map = valid_profile_polling(entry.get('profile_polling'))
            if polling_map is not None:
                self.entries[model]['profile_polling'] = polling_map
            sens_map = valid_profile_sensitivity(entry.get('profile_sensitivity'))
            if sens_map is not None:
                self.entries[model]['profile_sensitivity'] = sens_map
        self.unread = False

    def appearance(self):
        try:
            stat = self.path.stat()
        except OSError:
            return None
        return stat.st_ino, stat.st_ctime_ns, stat.st_size

    def load(self):
        """The preferences of each mouse. A file that could not be read is tried again once it has changed."""
        if self.unread and (appearance := self.appearance()) != self.tried:
            self.tried = appearance
            try:
                self.read()
            except FileNotFoundError:
                pass  # Nothing was saved yet, or the file is being replaced.
            except (OSError, ValueError, RecursionError) as error:
                logger.warning('Device preferences in %s were not read (%s); using defaults', self.path, error)
            else:
                self.make_again(self.changes)
                self.changes = {}
        return self.entries

    def put(self, value, *place):
        """Set one value: an option, or something of a mouse or of a profile on it. None removes a profile's."""
        if self.unread:
            self.changes.pop(place, None)  # The order counts.
            self.changes[place] = value
        *outer, name = place
        target: Any = {'options': self.options, **self.entries}
        for step in outer:
            target = target[step]
        if value is None:
            target.pop(name, None)
        else:
            target[name] = value

    def make_again(self, changes):
        """Changes that were made while the file could not be read, on top of what it holds."""
        for place, value in changes.items():
            model, name = place[:2]
            if name == 'dpi' and not self.entries[model]['keep_dpi']:
                continue  # As in remember().
            if len(place) == 3 and place[2] not in self.entries[model][name] and len(self.entries[model][name]) >= MAX_TUNED:
                continue  # One more, and none of them would be read again.
            self.put(value, *place)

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
        changed = mapping.get(profile_id) != hz
        if hz is None:
            self.put(None, model, 'profile_polling', profile_id)
            return changed
        if type(hz) is not int or hz not in POLLING:
            raise ValueError('Supported receiver polling rates are 125, 500 and 1000 Hz')
        if not changed:
            return False
        if len(mapping) >= MAX_TUNED and profile_id not in mapping:
            raise ValueError(f'At most {MAX_TUNED} profiles can have a polling rate of their own on each mouse')
        self.put(hz, model, 'profile_polling', profile_id)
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
            changed = profile_id in mapping
            self.put(None, model, 'profile_sensitivity', profile_id)
            return changed
        if type(percent) is not int or not 25 <= percent <= 300:
            raise ValueError('Per-profile sensitivity must be an integer between 25 and 300 percent')
        if mapping.get(profile_id) == percent:
            return False
        if len(mapping) >= MAX_TUNED and profile_id not in mapping:
            raise ValueError(f'At most {MAX_TUNED} profiles can have a speed of their own on each mouse')
        self.put(percent, model, 'profile_sensitivity', profile_id)
        return True

    def inter_device_hypershift(self) -> bool:
        self.load()
        return bool(self.options.get('inter_device_hypershift', False))

    def set_inter_device_hypershift(self, enabled: bool) -> bool:
        self.load()
        target = bool(enabled)
        if self.options.get('inter_device_hypershift', False) == target:
            return False
        self.put(target, 'options', 'inter_device_hypershift')
        return True

    def notifications(self) -> bool:
        self.load()
        return bool(self.options.get('notifications', True))

    def set_notifications(self, enabled: bool) -> bool:
        self.load()
        target = bool(enabled)
        if self.options.get('notifications', True) == target:
            return False
        self.put(target, 'options', 'notifications')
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
        self.put(pair, model, 'dpi')
        return True

    def set_keep(self, model, keep, pair=None):
        self.load()
        self.put(bool(keep), model, 'keep_dpi')
        if keep and pair is not None and valid_pair(pair):
            self.put(tuple(pair), model, 'dpi')

    def sensor_target(self, model) -> dict:
        """The sensor settings to make again after this mouse was switched off, or none."""
        return dict(self.load()[model]['sensor'])

    def remember_sensor(self, model, settings) -> bool:
        if not valid_sensor(settings) or self.load()[model]['sensor'] == settings:
            return False
        self.put(dict(settings), model, 'sensor')
        return True

    def document(self):
        doc = {'version': VERSION,
               'mice': {model: {'dpi': list(entry['dpi']) if entry['dpi'] else None,
                                'keep_dpi': entry['keep_dpi'],
                                **({'sensor': dict(entry['sensor'])} if entry['sensor'] else {}),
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

    def snapshot(self):
        """What to save, and, as long as the file was not read, the changes that led to it."""
        document = self.document()
        return document, dict(self.changes) if self.unread else None

    def save(self, document=None, changes=None, *, writer=durable_json):
        """Write a snapshot, in the worker. The file is read once more before that.

        One that cannot be read is never replaced. One that can be, but could not when the snapshot was made,
        holds what the snapshot has only defaults for: it keeps that, and gets the changes.
        """
        if document is None:
            document, changes = self.snapshot()
        saved = DevicePreferences(self.path)
        try:
            saved.read()
        except FileNotFoundError:
            pass
        except (ValueError, RecursionError) as error:
            raise OSError(f'Refusing to replace {self.path}: {error}') from error
        else:
            if changes is not None:
                saved.make_again(changes)
                document = saved.document()
        writer(self.path, document)
