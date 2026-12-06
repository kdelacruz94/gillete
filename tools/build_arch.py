"""Build local wheels and an Arch package without modifying system packages.

Requires uv and makepkg. Python build dependencies live in uv's isolated cache;
the resulting package retains its normal pacman runtime dependencies. Nothing
is installed or enabled. makepkg operates outside the project's src directory.
"""

import hashlib
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory


BUILD_PYTHON = '/usr/bin/python'


def interpreter_version(python=BUILD_PYTHON):
    """Return the (major, minor) version of the interpreter the package is built for."""
    output = subprocess.run([python, '-c', 'import sys; print(*sys.version_info[:2])'],
                            check=True, text=True, stdout=subprocess.PIPE).stdout
    major, minor = output.split()
    return int(major), int(minor)


def fill(recipe, marker, value):
    if recipe.count(marker) != 1:
        raise RuntimeError(f'Cannot fill {marker} in the build recipe')
    return recipe.replace(marker, value)


def stage_recipe(recipe, digest, python_version):
    """Pin the source checksum and bound python to the build interpreter's minor version.

    The package installs into that minor version's site-packages, so any other
    Python minor version cannot import it; pacman then refuses the upgrade loudly
    instead of the daemon failing at the next login.
    """
    major, minor = python_version
    recipe = fill(recipe, "sha256sums=('SKIP')", f"sha256sums=('{digest}')")
    recipe = fill(recipe, '@PYTHON@', f'{major}.{minor}')
    return fill(recipe, '@PYTHON_NEXT@', f'{major}.{minor + 1}')


def main():
    root = Path(__file__).resolve().parents[1]
    destination = root / 'dist'
    destination.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix='gillete-arch-build-') as temporary:
        stage = Path(temporary)
        subprocess.run(['uv', 'build', '--sdist', '--wheel', '--python', BUILD_PYTHON,
                        '--out-dir', str(stage)], cwd=root, check=True)
        archives = list(stage.glob('gillete-*.tar.gz'))
        if len(archives) != 1:
            raise RuntimeError('Expected one generated source archive')
        digest = hashlib.sha256(archives[0].read_bytes()).hexdigest()
        recipe = (root / 'PKGBUILD').read_text()
        (stage / 'PKGBUILD').write_text(stage_recipe(recipe, digest, interpreter_version()))
        subprocess.run(['uv', 'run', '--isolated', '--no-project', '--python', BUILD_PYTHON,
                        '--with', 'build', '--with', 'installer', '--with', 'setuptools', '--with', 'wheel',
                        'makepkg', '--nodeps'], cwd=stage, check=True)
        packages = list(stage.glob('gillete-*.pkg.tar.*'))
        if not packages:
            raise RuntimeError('makepkg did not produce a package')
        for artifact in [*archives, *stage.glob('gillete-*.whl'), *packages]:
            target = destination / artifact.name
            shutil.copy2(artifact, target)
            print(target, flush=True)


if __name__ == '__main__':
    main()
