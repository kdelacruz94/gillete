"""Portable profile graphs and rule-aware copying, without service activation."""

from copy import deepcopy
from dataclasses import asdict, dataclass, replace
import json
import shlex
import unicodedata
from uuid import uuid4

from .device_prefs import preference_path
from .hypershift import pulse_playback_issue
from .macro_library import library_path
from .mapping_view import MODEL_NAMES
from .model import ACTION_KINDS, Action, ConfigurationError, MAX_PROFILE_NAME, MODELS, PROFILE_TARGETS, Profile, object_fields
from .durable import durable_json, journal_directory
from .profiles import Configuration, ProfileStore, Rule, encode_text, read_capped_bytes
from .shortcuts import describe, macro_events

# Imported actions of every other kind type keys, scroll, run macros, launch
# programs or change mouse settings, so an import saves them disabled unless
# the user enables them. A new kind counts as one of those.
INPUT_KINDS = ACTION_KINDS - {'passthrough', 'disabled', 'hypershift', 'profile'}
# Control, format (such as bidirectional overrides), surrogate, private and line separator characters.
UNSEEN = {'Cc', 'Cf', 'Cs', 'Co', 'Zl', 'Zp'}
# In the review of an import. A command can be megabytes long, and a table that lays one out stands still.
FIRST_EVENTS, LAST_EVENTS = 200, 100  # Of a very long macro.
START_SHOWN, END_SHOWN = 3000, 1000
SYSTEM_KEYS = frozenset({'KEY_POWER', 'KEY_SLEEP', 'KEY_SUSPEND', 'KEY_SYSRQ', 'KEY_WAKEUP'})


def references(profile):
    return {action.target for layer in (profile.common, *profile.overrides.values())
            for action in (*layer.normal.values(), *layer.shifted.values())
            if action.kind == 'profile' and action.target not in PROFILE_TARGETS}


def fresh_id(occupied):
    for _ in range(128):
        identifier = uuid4().hex
        if identifier not in occupied:
            return identifier
    raise ConfigurationError('Could not allocate a new profile ID')


def available_name(name, suffix, used, *, force=False):
    if not force and name not in used:
        return name
    for number in range(1, 2002):
        tail = suffix + (f' {number}' if number > 1 else '')
        candidate = name[:MAX_PROFILE_NAME - len(tail)] + tail
        if candidate not in used:
            return candidate
    raise ConfigurationError('Could not choose a distinct profile name')


def rewrite(profile, identifiers, name):
    result = Profile.parse(profile.json())
    result.id, result.name = identifiers[profile.id], name
    for layer in (result.common, *result.overrides.values()):
        for bindings in (layer.normal, layer.shifted):
            for control, action in bindings.items():
                if action.kind == 'profile' and action.target in identifiers:
                    bindings[control] = replace(action, target=identifiers[action.target])
    return result


def duplicate(config, identifier):
    config.validate()
    original = config.profiles[identifier]
    result = deepcopy(config)
    new_id = fresh_id(set(config.profiles))
    name = available_name(original.name, ' copy', {p.name for p in config.profiles.values()}, force=True)
    result.profiles[new_id] = rewrite(original, {identifier: new_id}, name)
    copied_rules = [replace(rule, profile=new_id, enabled=False) for rule in config.rules if rule.profile == identifier]
    result.rules.extend(copied_rules)
    result.validate()
    return result, new_id, copied_rules


def export_document(config, root):
    config.validate()
    if root not in config.profiles:
        raise ConfigurationError('Choose an existing profile to export')
    included, pending = set(), [root]
    while pending:
        identifier = pending.pop()
        if identifier in included:
            continue
        included.add(identifier)
        pending.extend(references(config.profiles[identifier]) - included)
    ordered = [root, *(identifier for identifier in config.profiles if identifier in included and identifier != root)]
    return {'version': 2, 'root': root, 'profiles': [config.profiles[identifier].json() for identifier in ordered],
            'rules': [asdict(rule) for rule in config.rules if rule.profile in included]}


def refuse_own_file(path, store_path):
    """An export or a backup never replaces a file Gillete works with, whatever the file dialog asked about it."""
    chosen = path.resolve()
    if chosen in {own.resolve() for own in (store_path, library_path(store_path), preference_path(store_path))}:
        raise ConfigurationError(f'Gillete itself uses {path}. Choose another name.')
    if chosen.is_relative_to(journal_directory().resolve()):
        raise ConfigurationError(f'{path} is in the folder of the recovery records. Choose another folder.')


def write_export(path, document):
    # An interrupted export must not truncate an earlier usable backup.
    if len((json.dumps(document, indent=2) + '\n').encode()) > ProfileStore.MAX_BYTES:
        raise ConfigurationError('Export exceeds the profile-file size limit')
    durable_json(path, document)


@dataclass
class Bundle:
    root: str
    profiles: dict[str, Profile]
    rules: tuple[Rule, ...] = ()
    legacy: bool = False


def parse_bundle(data):
    if not isinstance(data, dict) or type(data.get('version')) is not int:
        raise ConfigurationError('Unsupported profile file')
    if data['version'] == 1:
        fields = object_fields(data, {'version', 'profile'}, 'legacy profile file')
        profile = Profile.parse(fields.get('profile'))
        return Bundle(profile.id, {profile.id: profile}, legacy=True)
    if data['version'] != 2:
        raise ConfigurationError('Unsupported profile version')
    fields = object_fields(data, {'version', 'root', 'profiles', 'rules'}, 'profile bundle')
    profiles, rules = fields.get('profiles'), fields.get('rules', [])
    if (not isinstance(profiles, list) or not 1 <= len(profiles) <= 1000
            or not isinstance(rules, list) or len(rules) > 1000):
        raise ConfigurationError('Invalid profile/rule count in bundle')
    parsed = [Profile.parse(value) for value in profiles]
    if len({p.id for p in parsed}) != len(parsed):
        raise ConfigurationError('Duplicate profile IDs in bundle')
    root = fields.get('root')
    if not isinstance(root, str) or root not in {p.id for p in parsed}:
        raise ConfigurationError('Bundle root is not an included profile')
    try:
        parsed_rules = [Rule(**object_fields(rule, set(Rule.__dataclass_fields__), 'rule')) for rule in rules]
    except TypeError as error:
        raise ConfigurationError('Malformed program rule in bundle') from error
    # Bundles must be closed graphs. A matching local ID must never hide a
    # missing exported dependency and silently bind an unrelated local profile.
    config = Configuration({p.id: p for p in parsed}, {model: root for model in MODELS}, rules=parsed_rules)
    config.validate()
    return Bundle(root, config.profiles, tuple(parsed_rules))


def read_bundle(path):
    try:
        raw = read_capped_bytes(path, ProfileStore.MAX_BYTES)
    except ConfigurationError as error:
        if 'size limit' in str(error):
            raise ConfigurationError('Profile file is too large') from error
        raise
    try:
        data = json.loads(raw)
        encode_text(json.dumps(data, ensure_ascii=False))  # Refused now, not after the review.
        return parse_bundle(data)
    except RecursionError as error:
        raise ConfigurationError('Profile file is nested too deeply') from error
    except (UnicodeError, ValueError, TypeError) as error:
        raise ConfigurationError(f'Cannot load profile file: {error}') from error


@dataclass(frozen=True)
class ImportedAction:
    """One imported button action that emits input or changes mouse settings."""
    profile: str  # Imported profile name.
    layer: str
    control: str
    label: str
    highlighted: bool
    location: tuple  # (profile ID, section, model or None, 'normal' or 'shifted', control).
    issue: str = ''


def highlighted(action):
    return action.kind in {'launch', 'macro'} or (action.kind in {'keys', 'turbo'} and bool(SYSTEM_KEYS & set(action.keys)))


def visible(text):
    """Text from a file somebody else made, with what would hide or reorder its characters spelled out."""
    return ''.join(f'\\u{ord(char):04x}' if unicodedata.category(char) in UNSEEN else char for char in text)


def shortened(text):
    """The start and the end of a very long text, and how much is missing between them."""
    if len(text) <= START_SHOWN + END_SHOWN:
        return text
    hidden = len(text) - START_SHOWN - END_SHOWN
    return f'{text[:START_SHOWN]} … {hidden} of {len(text)} characters not shown here … {text[-END_SHOWN:]}'


def action_label(action):
    """All that the action does, for somebody who decides whether to allow it."""
    text = describe(action)
    if action.kind == 'launch' and not action.desktop_id:
        text = 'Launch ' + shlex.join(action.argv)
    elif action.kind == 'macro':
        events = macro_events(action.steps)
        if len(events) > FIRST_EVENTS + LAST_EVENTS:
            hidden = f'… {len(events) - FIRST_EVENTS - LAST_EVENTS} of {len(events)} steps not shown here …'
            events = [*events[:FIRST_EVENTS], hidden, *events[-LAST_EVENTS:]]
        text += ': ' + ', '.join(events)
    text = shortened(visible(text))
    settings = action.kind == 'device' or (action.kind == 'dpi' and action.target != 'clutch')
    return text + (' (changes mouse settings)' if settings else '')


def layer_sections(profile):
    """Every layer of a profile with its location and display name."""
    yield ('common', None), 'Both mice', profile.common
    for model, layers in profile.overrides.items():
        yield ('overrides', model), MODEL_NAMES.get(model, model), layers
    for model, layers in profile.standalone.items():
        yield ('standalone', model), MODEL_NAMES.get(model, model) + ' without Gillete', layers


def imported_actions(profiles):
    """List input-emitting actions of the imported profiles, highlighted rows first."""
    found = []
    for profile in profiles:
        for (section, model), name, layers in layer_sections(profile):
            for layer in ('normal', 'shifted'):
                for control, action in getattr(layers, layer).items():
                    if action.kind in INPUT_KINDS:
                        found.append(ImportedAction(profile.name, name + (' · HyperShift' if layer == 'shifted' else ''),
                                                    control, action_label(action),
                                                    highlighted(action), (profile.id, section, model, layer, control),
                                                    pulse_playback_issue(control, action)))
    return tuple(sorted(found, key=lambda entry: not entry.highlighted))


@dataclass
class ImportPlan:
    base: Configuration
    root: str
    profiles: tuple[tuple[str, str, str], ...]  # Original name, imported name, new ID.
    rules: tuple[Rule, ...]
    existing_links: tuple[str, ...]
    actions: tuple[ImportedAction, ...] = ()

    @property
    def activation_issue(self):
        return next((f'{visible(entry.profile)} · {entry.layer} · {entry.issue}' for entry in self.actions if entry.issue), '')

    def configuration(self, *, activate_rules=False, allow_actions=False):
        """The configuration to save; imported input actions stay disabled unless allowed."""
        if allow_actions and self.activation_issue:
            raise ConfigurationError(self.activation_issue)
        result = deepcopy(self.base)
        result.rules.extend(replace(rule, enabled=rule.enabled and activate_rules) for rule in self.rules)
        if not allow_actions:
            for entry in self.actions:
                identifier, section, model, layer, control = entry.location
                profile = result.profiles[identifier]
                layers = profile.common if section == 'common' else getattr(profile, section)[model]
                getattr(layers, layer)[control] = Action('disabled')
        result.validate()
        return result


def plan_import(config, bundle):
    config.validate()
    if len(config.profiles) + len(bundle.profiles) > 1000:
        raise ConfigurationError('Import would exceed the profile limit')
    external = set().union(*(references(p) for p in bundle.profiles.values())) - bundle.profiles.keys()
    if external and (not bundle.legacy or not external <= config.profiles.keys()):
        raise ConfigurationError('This legacy export references profiles that are not included or available locally. '
                                 'Export it again as a bundle from a library containing its linked profiles.')
    occupied = set(config.profiles) | set(bundle.profiles)
    identifiers = {}
    for identifier in bundle.profiles:
        new_id = fresh_id(occupied) if identifier in config.profiles else identifier
        identifiers[identifier] = new_id
        occupied.add(new_id)
    result = deepcopy(config)
    used_names = {p.name for p in config.profiles.values()}
    choices = []
    for old_id, profile in bundle.profiles.items():
        # As the review shows it: a name that hides or reorders characters could pass for another in every list.
        name = available_name(visible(profile.name)[:MAX_PROFILE_NAME], ' imported', used_names, force=old_id in config.profiles)
        used_names.add(name)
        rewritten = rewrite(profile, identifiers, name)
        result.profiles[rewritten.id] = rewritten
        choices.append((profile.name, name, rewritten.id))
    plan = ImportPlan(result, identifiers[bundle.root], tuple(choices),
                      tuple(replace(rule, profile=identifiers[rule.profile]) for rule in bundle.rules),
                      tuple(config.profiles[identifier].name for identifier in sorted(external)),
                      imported_actions(result.profiles[identifier] for _, _, identifier in choices))
    plan.configuration()
    if not plan.activation_issue:
        plan.configuration(allow_actions=True)
    return plan
