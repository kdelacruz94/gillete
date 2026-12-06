"""Profile file reading: size cap, nesting depth and the shared parser."""

import json

import pytest

from gillete import profiles
from gillete.model import ConfigurationError
from gillete.profiles import Configuration, ProfileStore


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
