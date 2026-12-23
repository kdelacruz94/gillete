"""Profile file: schema version guard, size cap, nesting depth and the shared parser."""

from copy import deepcopy
import json

import pytest

from gillete import profiles
from gillete.model import Action, ConfigurationError, Layers, Profile, SCHEMA_VERSION, Step
from gillete.profiles import Configuration, ConflictError, ProfileStore, Rule


# Field names each stored object accepts, by schema version. When a stored
# field is added, renamed or removed, bump SCHEMA_VERSION in model.py and add
# a new entry here; never edit an existing entry.
FIELD_SNAPSHOTS = {
    1: {
        'Configuration': {'version', 'revision', 'profiles', 'defaults', 'pinned', 'rules',
                          'startup_models', 'emergency_shortcut'},
        'Rule': {'profile', 'app_class', 'title', 'executable', 'model', 'priority', 'enabled'},
        'Profile': {'id', 'name', 'common', 'overrides', 'standalone'},
        'Layers': {'normal', 'shifted'},
        'Action': {'kind', 'keys', 'steps', 'playback', 'count', 'interval_ms', 'press_ms', 'target',
                   'argv', 'axis', 'value', 'desktop_id'},
        'Step': {'kind', 'key', 'milliseconds', 'axis', 'value'},
    },
}


def allowed_fields(classes):
    """The field names each stored object's parser accepts."""
    return {name: set(getattr(cls, 'FIELDS', None) or cls.__dataclass_fields__) for name, cls in classes.items()}


STORED = {'Configuration': Configuration, 'Rule': Rule, 'Profile': Profile, 'Layers': Layers,
          'Action': Action, 'Step': Step}


def schema_drift(fields, version):
    """A message naming the changed objects, or None when the snapshot matches."""
    expected = FIELD_SNAPSHOTS.get(version)
    if expected is None:
        return f'No field snapshot for schema version {version}: add one to FIELD_SNAPSHOTS.'
    changed = sorted(name for name in expected.keys() | fields.keys() if expected.get(name) != fields.get(name))
    if not changed:
        return None
    return (f'Stored fields changed in {", ".join(changed)}. Bump SCHEMA_VERSION in model.py '
            f'(now {version}) and add the new field lists to FIELD_SNAPSHOTS.')


def test_stored_fields_match_the_snapshot_for_this_schema_version():
    message = schema_drift(allowed_fields(STORED), SCHEMA_VERSION)
    assert message is None, message


def test_snapshot_check_fails_when_a_field_is_added_to_action():
    from dataclasses import field, make_dataclass
    grown = make_dataclass('Action', [('new_option', str, field(default=''))], bases=(Action,), frozen=True)
    message = schema_drift(allowed_fields({**STORED, 'Action': grown}), SCHEMA_VERSION)
    assert message is not None and 'Action' in message and 'Bump SCHEMA_VERSION' in message


def test_snapshot_check_fails_for_a_version_without_a_snapshot():
    assert 'No field snapshot' in schema_drift(allowed_fields(STORED), SCHEMA_VERSION + 1)


def test_newer_file_with_a_new_top_level_field_names_the_newer_gillete():
    data = Configuration().json()
    data['version'] = SCHEMA_VERSION + 1
    data['future_option'] = True
    with pytest.raises(ConfigurationError) as error:
        Configuration.parse(data)
    message = str(error.value)
    assert f'written by a newer Gillete (version {SCHEMA_VERSION + 1})' in message
    assert f'this build reads version {SCHEMA_VERSION}' in message
    assert 'Invalid configuration fields' not in message


def test_store_reports_a_newer_file_and_leaves_it_alone(tmp_path):
    store = ProfileStore(tmp_path / 'profiles.json')
    data = Configuration().json()
    data.update(version=SCHEMA_VERSION + 1, future_option=True)
    store.path.write_text(json.dumps(data))
    with pytest.raises(ConfigurationError, match='newer Gillete'):
        store.read()
    with pytest.raises(ConfigurationError):
        store.save(Configuration(), expected_revision=0)
    assert json.loads(store.path.read_text()) == data


def test_version_one_stays_readable_and_bad_versions_are_refused():
    data = Configuration().json()
    data['version'] = 1
    assert Configuration.parse(data).json() == Configuration().json()
    for version in (0, -1, '1', 1.0, None):
        data['version'] = version
        with pytest.raises(ConfigurationError, match='Unsupported configuration version'):
            Configuration.parse(data)
    data['version'] = 1
    data['future_option'] = True
    with pytest.raises(ConfigurationError, match='Invalid configuration fields'):
        Configuration.parse(data)


def test_two_profiles_with_one_id_are_refused_rather_than_one_of_them_lost():
    data = Configuration().json()
    data['profiles'].append(data['profiles'][0] | {'name': 'Another'})
    with pytest.raises(ConfigurationError, match='Duplicate profile ID'):
        Configuration.parse(data)


def test_store_rejects_an_oversized_file_before_parsing_it(tmp_path, monkeypatch):
    store = ProfileStore(tmp_path / 'profiles.json')
    store.path.write_bytes(b' ' * (5 * 1024 * 1024))
    parsed = []
    monkeypatch.setattr(profiles, 'parse_bytes', lambda *args: parsed.append(args))
    with pytest.raises(ConfigurationError, match='size limit'):
        store.read()
    assert not parsed


def test_deeply_nested_json_is_a_configuration_error_not_a_crash(tmp_path):
    store = ProfileStore(tmp_path / 'profiles.json')
    store.path.write_bytes(b'[' * 200_000 + b']' * 200_000)
    with pytest.raises(ConfigurationError, match='nested too deeply') as raised:
        store.read()
    assert isinstance(raised.value.__cause__, RecursionError)


def test_store_read_and_parse_bytes_agree_and_a_missing_file_is_the_default(tmp_path):
    store = ProfileStore(tmp_path / 'profiles.json')
    assert store.read().json() == Configuration().json()
    encoded = store.save(Configuration(), expected_revision=0)
    assert encoded == store.path.read_bytes()
    assert profiles.parse_bytes(encoded).json() == store.read().json()
    assert json.loads(encoded)['revision'] == 1


def test_a_profile_changed_to_something_invalid_is_not_saved(tmp_path):
    store = ProfileStore(tmp_path / 'profiles.json')
    config = store.read()
    config.profiles['default'].name = 'x' * 257  # Past the check in the constructor.
    with pytest.raises(ConfigurationError):
        store.save(config, expected_revision=0)
    config = store.read()
    config.profiles['other'] = config.profiles['default']
    with pytest.raises(ConfigurationError, match='identity'):
        store.save(config, expected_revision=0)
    assert not store.path.exists()


@pytest.mark.parametrize('profiles, rules, accepted', [(0, 0, False), (1, 0, True), (1000, 1000, True), (1001, 0, False), (1, 1001, False)])
def test_the_number_of_profiles_and_rules_is_limited(profiles, rules, accepted):
    document = Configuration(rules=[Rule('default', app_class='a')]).json()
    document['rules'] *= rules
    document['profiles'] = [Profile('default' if i == 0 else f'p{i}', 'P').json() for i in range(profiles)]
    if accepted:
        assert len(Configuration.parse(document).rules) == rules
    else:
        with pytest.raises(ConfigurationError, match='Too many'):
            Configuration.parse(document)


@pytest.mark.parametrize('linked', [False, True])
def test_a_file_changed_without_counting_its_revision_is_not_overwritten(tmp_path, linked):
    """By hand, or by a folder that is synchronized: the revision can be any number, also the same."""
    store = ProfileStore(tmp_path / 'profiles.json')
    if linked:
        (tmp_path / 'dotfiles').mkdir()
        store.path.symlink_to(tmp_path / 'dotfiles/gillete.json')
    first = store.read()
    store.save(first, expected_revision=0)
    opened, own = store.read(), store.read()
    text = json.loads(store.path.read_text())
    text['profiles'][0]['name'] = 'By hand'
    store.path.write_text(json.dumps(text))
    for config in (opened, first, deepcopy(own)):
        with pytest.raises(ConflictError):
            store.save(config, expected_revision=1)
    assert store.read().profiles['default'].name == 'By hand'
    now = store.read()
    store.save(now, expected_revision=1)
    store.save(now, expected_revision=2)  # Its own save is no change.
    assert store.read().revision == 3 and store.read() == now
    assert 'digest' not in json.loads(store.path.read_text())


@pytest.mark.parametrize('revision', [0, None])
def test_a_file_put_in_place_after_the_window_opened_without_one_is_not_overwritten(tmp_path, revision):
    """Written by hand, it may have the revision that a configuration without a file has."""
    store = ProfileStore(tmp_path / 'profiles.json')
    opened = store.read()
    by_hand = deepcopy(opened)
    by_hand.profiles['default'].name = 'By hand'
    document = by_hand.json()
    document['revision'] = revision
    if revision is None:
        del document['revision']
    store.path.write_text(json.dumps(document))
    assert store.read().revision == opened.revision == 0
    with pytest.raises(ConflictError):
        store.save(opened, expected_revision=0)
    now = store.read()
    now.profiles['default'].name = 'Edited'
    store.save(now, expected_revision=0)
    assert store.read().profiles['default'].name == 'Edited'


def test_text_that_is_not_valid_unicode_is_refused_with_a_plain_message(tmp_path):
    store = ProfileStore(tmp_path / 'profiles.json')
    config = store.read()
    config.profiles['default'].name = 'half \ud800'
    with pytest.raises(ConfigurationError, match='not valid Unicode'):
        store.save(config, expected_revision=0)
    assert not store.path.exists()
