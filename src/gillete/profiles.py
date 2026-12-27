"""Profile selection and atomic, revision-checked local persistence."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
import hashlib
import json
import os
from pathlib import Path
import stat
from types import MappingProxyType
from typing import Any

from .durable import file_lock, write_atomic
from .model import ConfigurationError, MODELS, PROFILE_TARGETS, Profile, SCHEMA_VERSION, integer, object_fields
from .stop_shortcut import DEFAULT as DEFAULT_STOP, StopShortcut


# How long a save waits for another program's save of the same file.
LOCK_SECONDS = 10.0
MAX_PATTERN = 4096
MAX_PRIORITY = 10_000


def literal_pattern(value):
    """Match an application ID or title literally in a wildcard rule."""
    escapes = {'[': '[[]', '*': '[*]', '?': '[?]'}
    return ''.join(escapes.get(char, char) for char in value)


@dataclass(frozen=True)
class Window:
    address: str = ""
    app_class: str = ""
    title: str = ""
    executable: str = ""


@dataclass(frozen=True)
class Rule:
    profile: str
    app_class: str = ""
    title: str = ""
    executable: str = ""
    model: str = ""
    priority: int = 0
    enabled: bool = True

    def __post_init__(self):
        for name in ("profile", "app_class", "title", "executable", "model"):
            value = getattr(self, name)
            if not isinstance(value, str):
                raise ConfigurationError(f"Invalid rule {name}")
            if len(value) > MAX_PATTERN:
                raise ConfigurationError(f"The {name.replace('_', ' ')} of a rule can have at most {MAX_PATTERN} characters")
        if not self.profile or not any((self.app_class, self.title, self.executable)):
            raise ConfigurationError("Rules need a profile and at least one window condition")
        if self.model and self.model not in MODELS:
            raise ConfigurationError("Unknown rule device")
        integer(self.priority, "Rule priority", -MAX_PRIORITY, MAX_PRIORITY)
        if type(self.enabled) is not bool:
            raise ConfigurationError('Rule enabled state must be true or false')

    def matches(self, model: str, window: Window) -> bool:
        if not self.enabled or not window.address or (self.model and self.model != model):
            return False
        return all(not pattern or fnmatchcase(getattr(window, name), pattern)
                   for name, pattern in (("app_class", self.app_class),
                                         ("title", self.title), ("executable", self.executable)))


@dataclass(frozen=True)
class ProfileDecision:
    profile_id: str
    source: str
    rule_index: int | None = None


@dataclass
class Configuration:
    FIELDS = frozenset({"version", "revision", "profiles", "defaults", "pinned", "rules",
                        "startup_models", "emergency_shortcut"})
    profiles: dict[str, Profile] = field(default_factory=lambda: {"default": Profile("default", "Default")})
    defaults: dict[str, str] = field(default_factory=lambda: dict.fromkeys(MODELS, "default"))
    pinned: dict[str, str] = field(default_factory=dict)
    rules: list[Rule] = field(default_factory=list)
    revision: int = 0
    startup_models: list[str] = field(default_factory=list)
    emergency_shortcut: str = DEFAULT_STOP
    # Which file this was read from or saved as; '' for one made here. See ProfileStore.save.
    digest: str = field(default='', compare=False, repr=False)

    def validate(self):
        integer(self.revision, "Revision", 0, 2**53 - 1)
        StopShortcut.parse(self.emergency_shortcut)
        if (not isinstance(self.startup_models, list)
                or any(not isinstance(m, str) or m not in MODELS for m in self.startup_models)
                or len(set(self.startup_models)) != len(self.startup_models)):
            raise ConfigurationError("Invalid startup mouse selection")
        if not 1 <= len(self.profiles) <= 1000 or len(self.rules) > 1000:
            raise ConfigurationError("Invalid profile or rule count")
        if set(self.defaults) != set(MODELS) or set(self.pinned) - set(MODELS):
            raise ConfigurationError("Every mouse model needs a default profile")
        references = [*self.defaults.values(), *self.pinned.values(), *(r.profile for r in self.rules)]
        for identifier, profile in self.profiles.items():
            # GUI edits mutate profiles; validate their current values as well
            # as values originally admitted by the import constructor.
            Profile.parse(profile.json())
            if identifier != profile.id:
                raise ConfigurationError("Profile identity mismatch")
            for layer in [profile.common, *profile.overrides.values()]:
                references.extend(a.target for a in [*layer.normal.values(), *layer.shifted.values()]
                                  if a.kind == "profile" and a.target not in PROFILE_TARGETS)
        if any(not isinstance(ref, str) or ref not in self.profiles for ref in references):
            raise ConfigurationError("A rule, pin, default, or action refers to a missing profile")

    def decision(self, model: str, window: Window, *, automatic=False) -> ProfileDecision:
        """Explain the same choice used by the service; automatic previews ignore pins."""
        if model not in MODELS:
            raise ConfigurationError("Unknown model")
        if not automatic and model in self.pinned:
            return ProfileDecision(self.pinned[model], 'pinned')
        for index, rule in sorted(enumerate(self.rules), key=lambda pair: pair[1].priority, reverse=True):
            if rule.matches(model, window):
                return ProfileDecision(rule.profile, 'rule', index)
        return ProfileDecision(self.defaults[model], 'default')

    def select(self, model: str, window: Window) -> Profile:
        return self.profiles[self.decision(model, window).profile_id]

    def json(self) -> dict:
        from dataclasses import asdict
        self.validate()
        return {"version": SCHEMA_VERSION, "revision": self.revision,
                "profiles": [p.json() for p in self.profiles.values()],
                "defaults": self.defaults, "pinned": self.pinned,
                "rules": [asdict(r) for r in self.rules], "startup_models": self.startup_models,
                "emergency_shortcut": StopShortcut.parse(self.emergency_shortcut).label}

    @classmethod
    def parse(cls, data: Any) -> Configuration:
        # The version decides which fields are allowed, so check it first: a
        # newer file must say so instead of failing on its new fields.
        if isinstance(data, dict) and type(data.get("version")) is int and data["version"] > SCHEMA_VERSION:
            raise ConfigurationError(f"This profile file was written by a newer Gillete (version {data['version']}); "
                                     f"this build reads version {SCHEMA_VERSION}")
        fields = object_fields(data, cls.FIELDS, "configuration")
        if type(fields.get("version")) is not int or not 1 <= fields["version"] <= SCHEMA_VERSION:
            raise ConfigurationError("Unsupported configuration version")
        profiles, rules = fields.get("profiles"), fields.get("rules", [])
        if not isinstance(profiles, list) or not isinstance(rules, list):
            raise ConfigurationError("Profiles/rules must be arrays")
        if not 1 <= len(profiles) <= 1000 or len(rules) > 1000:
            raise ConfigurationError("Too many profiles/rules or no profiles")
        parsed = [Profile.parse(p) for p in profiles]
        if len({p.id for p in parsed}) != len(parsed):
            raise ConfigurationError("Duplicate profile ID")
        defaults, pinned = fields.get("defaults", {}), fields.get("pinned", {})
        if not isinstance(defaults, dict) or not isinstance(pinned, dict):
            raise ConfigurationError("Defaults/pins must be objects")
        try:
            parsed_rules = [Rule(**object_fields(r, set(Rule.__dataclass_fields__), "rule")) for r in rules]
        except TypeError as error:
            raise ConfigurationError(f"Malformed rule: {error}") from error
        result = cls({p.id: p for p in parsed}, defaults, pinned,
                     parsed_rules,
                     fields.get("revision", 0), fields.get("startup_models", []),
                     StopShortcut.parse(fields.get('emergency_shortcut', DEFAULT_STOP)).label)
        result.validate()
        return result


class ConflictError(ConfigurationError):
    pass


def profile_token(profile: Profile) -> str:
    """SHA-256 of a profile's canonical JSON: equal tokens mean equal profiles."""
    canonical = json.dumps(profile.json(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True)
class PreparedConfig:
    """A structurally validated configuration and a token for each profile.

    Built off the event loop by prepare(). Its existence is the structural
    validation result: whoever publishes or checks it on the loop does only
    the device-dependent work, and compares tokens instead of serialising
    profiles.
    """
    config: Configuration
    tokens: Mapping[str, str]

    def token(self, identifier: str) -> str | None:
        return self.tokens.get(identifier)


def prepare(config: Configuration, *, validated: bool = False) -> PreparedConfig:
    """Validate (unless Configuration.parse just did) and fingerprint a configuration."""
    if not validated:
        config.validate()
    return PreparedConfig(config, MappingProxyType(
        {identifier: profile_token(profile) for identifier, profile in config.profiles.items()}))


def parse_prepared(data: bytes, source: Path | str = "profile file") -> PreparedConfig:
    return prepare(parse_bytes(data, source), validated=True)


def default_path() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")) / "gillete/profiles.json"


MAX_BYTES = 4 * 1024 * 1024


def read_capped_bytes(path: Path, limit: int = MAX_BYTES) -> bytes:
    """Read a profile file, refusing non-regular or oversized files before reading it all."""
    descriptor = os.open(Path(path), os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode):
            raise ConfigurationError("Profile file must be a regular file")
        if info.st_size > limit:
            raise ConfigurationError("Configuration exceeds size limit")
        with os.fdopen(descriptor, "rb", closefd=False) as file:
            data = file.read(limit + 1)
    finally:
        os.close(descriptor)
    if len(data) > limit:
        raise ConfigurationError("Configuration exceeds size limit")
    return data


def encode_text(text: str) -> bytes:
    """JSON can spell half of a character, which no file or window can show."""
    try:
        return text.encode()
    except UnicodeEncodeError as error:
        raise ConfigurationError('A name or another text has a character that is not valid Unicode') from error


def parse_bytes(data: bytes, source: Path | str = "profile file") -> Configuration:
    try:
        return Configuration.parse(json.loads(data))
    except RecursionError as e:
        raise ConfigurationError("Profile file is nested too deeply") from e
    except (TypeError, ValueError, KeyError) as e:
        raise ConfigurationError(f"Cannot load {source}: {e}") from e


class ProfileStore:
    MAX_BYTES = MAX_BYTES

    def __init__(self, path: Path | None = None):
        self.path = path if path is not None else default_path()

    def read_saved(self) -> Configuration | None:
        """The saved configuration, or None without a file: nothing was saved yet, or it was removed."""
        try:
            data = read_capped_bytes(self.path, self.MAX_BYTES)
        except FileNotFoundError:
            return None
        config = parse_bytes(data, self.path)
        config.digest = hashlib.sha256(data).hexdigest()
        return config

    def read(self) -> Configuration:
        """The saved configuration, or the one Gillete starts with."""
        return self.read_saved() or Configuration()

    def read_for_pin(self) -> Configuration:
        """The saved configuration. A pin never starts a new file: that would replace profiles that
        are only missing for now, or that an open editor still holds."""
        config = self.read_saved()
        if config is None:
            raise ConfigurationError('There is no profiles file to save the choice in. Save a change in the editor '
                                     'first, or put the file back')
        return config

    def save(self, config: Configuration, *, expected_revision: int, lock_timeout: float = LOCK_SECONDS) -> bytes:
        """Write the configuration atomically and return the bytes written.

        lock_timeout bounds the wait for another writer. Raises ConflictError when the file on
        disk is not the one this edit started from: another revision, or changed by something that
        does not count revisions, such as a text editor or a synchronized folder.
        """
        config.validate()
        # One lock for the file, whether it is reached through a link or not.
        with file_lock(self.path.resolve().with_suffix(".lock"), timeout=lock_timeout,
                       busy="Profiles are being saved by another program; try again"):
            saved = self.read()
            if saved.revision != expected_revision or saved.digest and config.digest != saved.digest:
                raise ConflictError("Profiles changed elsewhere. Reload before saving.")
            data = config.json()
            data["revision"] = expected_revision + 1
            encoded = encode_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            if len(encoded) > self.MAX_BYTES:
                raise ConfigurationError("Configuration exceeds size limit")
            write_atomic(self.path, encoded)
            config.revision, config.digest = data["revision"], hashlib.sha256(encoded).hexdigest()
            return encoded
