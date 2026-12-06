"""Gillete. Importing the package never opens devices or starts services."""

from importlib import metadata

# pyproject.toml is the only place the version is written.
try:
    __version__ = metadata.version('gillete')
except metadata.PackageNotFoundError:
    __version__ = 'dev'
