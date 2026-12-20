"""Gillete. Importing the package never opens devices or starts services."""

from importlib import metadata

# pyproject.toml is the only place the version is written.
try:
    __version__ = metadata.version('gillete')
except metadata.PackageNotFoundError:
    __version__ = 'dev'


def build_identity():
    """Name the running build: '<version>-<pkgrel> (<commit>)' for a package that
    tools/build_arch.py stamped, '<version> (dev)' for anything else, such as a checkout."""
    try:
        from ._build import COMMIT, PKGREL  # ty: ignore[import-not-found]
    except ImportError:
        return f'{__version__} (dev)'
    return f'{__version__}-{PKGREL} ({COMMIT})'
