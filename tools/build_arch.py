"""Build local wheels and an Arch package without modifying system packages.

Requires git, uv, pacman and makepkg. The builder refuses a working tree with
uncommitted or untracked files and builds from an export of HEAD, so every
artifact comes from one commit and nothing is written into the checkout except
dist/. The build tools are pinned with hashes in requirements-build.txt: uv
builds the sdist and wheel under those constraints, and makepkg runs with a venv
of the same pins first on PATH. SOURCE_DATE_EPOCH is the commit time. The
staged copy, never the checkout, gets src/gillete/_build.py naming the pkgrel
and commit, which `gillete --version` and the service status report.

dist/build-manifest.json records the commit, pkgver and pkgrel, the exact file
name and SHA-256 of the sdist, wheel and package, the build date and this host's
installed version of every runtime dependency the recipe names, so the runtime
a release was built against can be recreated later and tools/check_package.py
can tell that it is checking this build. Nothing is installed or
enabled. makepkg operates outside the project's src directory.
"""

import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
from tempfile import TemporaryDirectory
import tomllib


BUILD_PYTHON = '/usr/bin/python'
BUILD_REQUIREMENTS = 'requirements-build.txt'


def git(root, *arguments):
    return subprocess.run(['git', '-C', str(root), *arguments], check=True, text=True,
                          stdout=subprocess.PIPE).stdout


def require_clean_tree(root):
    """Stop before building anything if the checkout differs from HEAD."""
    changes = git(root, 'status', '--porcelain', '--untracked-files=all')
    if changes.strip():
        raise SystemExit('Refusing to build: the working tree has uncommitted or untracked files. '
                         'Commit or remove them first.\n' + changes)


def project_version(root):
    """pyproject.toml is the only place the version is written."""
    return tomllib.loads((root / 'pyproject.toml').read_text())['project']['version']


def recipe_value(recipe, name):
    match = re.search(rf'^{name}=(\S+)$', recipe, re.MULTILINE)
    if not match:
        raise RuntimeError(f'The build recipe has no {name}')
    return match.group(1)


def runtime_dependencies(recipe):
    """The package names in the recipe's depends array, without version bounds."""
    match = re.search(r'^depends=\(([^)]*)\)', recipe, re.MULTILINE)
    if not match:
        raise RuntimeError('The build recipe has no depends array')
    names = []
    for entry in match.group(1).split():
        name = re.split(r'[<>=]', entry.strip('\'"'), maxsplit=1)[0]
        if name not in names:
            names.append(name)
    return names


def pacman_version(name):
    result = subprocess.run(['pacman', '-Q', name], text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, check=False)
    if result.returncode:
        return None
    return result.stdout.split()[1]


def installed_versions(names, query=pacman_version):
    versions = {}
    for name in names:
        version = query(name)
        if version is None:
            raise SystemExit(f'Refusing to build: runtime dependency {name} is not installed here, '
                             'so the build manifest cannot record the runtime the build was made against.')
        versions[name] = version
    return versions


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def build_manifest(commit, version, pkgrel, built_at, runtime, artifacts):
    """artifacts maps each built file's name in dist/ to its SHA-256."""
    return {
        'commit': commit,
        'pkgver': version,
        'pkgrel': pkgrel,
        'artifacts': dict(sorted(artifacts.items())),
        'build_date': built_at.date().isoformat(),
        'built_at': built_at.isoformat(timespec='seconds'),
        'runtime_dependencies': runtime,
    }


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


def stage_recipe(recipe, digest, python_version, version):
    """Fill the version, pin the source checksum and bound python to the build interpreter.

    The package installs into that minor version's site-packages, so any other
    Python minor version cannot import it; pacman then refuses the upgrade loudly
    instead of the daemon failing at the next login.
    """
    major, minor = python_version
    recipe = fill(recipe, 'pkgver=@VERSION@', f'pkgver={version}')
    recipe = fill(recipe, "sha256sums=('SKIP')", f"sha256sums=('{digest}')")
    recipe = fill(recipe, '@PYTHON@', f'{major}.{minor}')
    return fill(recipe, '@PYTHON_NEXT@', f'{major}.{minor + 1}')


def write_build_stamp(checkout, pkgrel, commit):
    """Stamp the staged copy only: gillete.build_identity() reports it, and it is never committed."""
    (checkout / 'src/gillete/_build.py').write_text(
        '"""Written by tools/build_arch.py into the staged copy it builds from."""\n\n'
        f'PKGREL = {pkgrel!r}\nCOMMIT = {commit!r}\n')


def keep_other_release(destination, version, pkgrel, commit):
    """Stop before a package of the same name from another commit is replaced: it may be what is installed,
    and what a rollback needs."""
    present = sorted(destination.glob(f'gillete-{version}-{pkgrel}-*.pkg.tar.*'))
    if not present:
        return
    try:
        built_from = json.loads((destination / 'build-manifest.json').read_text())
        reason = 'was built from another commit' if built_from.get('pkgrel') == pkgrel else 'is not the one build-manifest.json describes'
    except (OSError, ValueError):
        built_from = {}
        reason = 'is there without a readable build-manifest.json, so nothing says which commit it was built from'
    if (built_from.get('commit'), built_from.get('pkgrel')) != (commit, pkgrel):
        raise SystemExit(f'Refusing to build: {present[0]} {reason}. '
                         'Raise pkgrel in PKGBUILD for a new release, or move that package away first.')


def export_head(root, target):
    """Write the committed tree, and nothing else from the checkout, to target."""
    archive = subprocess.run(['git', '-C', str(root), 'archive', '--format=tar', 'HEAD'],
                             check=True, stdout=subprocess.PIPE).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as contents:
        contents.extractall(target, filter='data')


def build_tools(requirements, target):
    """A venv holding exactly the hash-pinned build tools; returns its bin directory."""
    subprocess.run(['uv', 'venv', '--python', BUILD_PYTHON, str(target)], check=True)
    subprocess.run(['uv', 'pip', 'install', '--python', str(target / 'bin/python'),
                    '--require-hashes', '-r', str(requirements)], check=True)
    return target / 'bin'


def main():
    root = Path(__file__).resolve().parents[1]
    require_clean_tree(root)
    recipe = (root / 'PKGBUILD').read_text()
    version = project_version(root)
    pkgrel = recipe_value(recipe, 'pkgrel')
    runtime = installed_versions(runtime_dependencies(recipe))
    commit = git(root, 'rev-parse', 'HEAD').strip()
    environment = {**os.environ, 'SOURCE_DATE_EPOCH': git(root, 'log', '-1', '--format=%ct', 'HEAD').strip()}
    built_at = datetime.datetime.now(datetime.UTC)
    destination = root / 'dist'
    destination.mkdir(exist_ok=True)
    keep_other_release(destination, version, pkgrel, commit)
    manifest = destination / 'build-manifest.json'
    artifacts = {}
    with TemporaryDirectory(prefix='gillete-arch-build-') as temporary:
        stage = Path(temporary)
        checkout = stage / 'checkout'
        export_head(root, checkout)
        write_build_stamp(checkout, pkgrel, commit)
        requirements = checkout / BUILD_REQUIREMENTS
        subprocess.run(['uv', 'build', '--sdist', '--wheel', '--python', BUILD_PYTHON,
                        '--build-constraints', str(requirements), '--require-hashes',
                        '--out-dir', str(stage)], cwd=checkout, env=environment, check=True)
        archives = list(stage.glob('gillete-*.tar.gz'))
        if len(archives) != 1:
            raise RuntimeError('Expected one generated source archive')
        digest = sha256(archives[0])
        (stage / 'PKGBUILD').write_text(stage_recipe(recipe, digest, interpreter_version(), version))
        tools = build_tools(requirements, stage / 'build-tools')
        # Whatever makepkg.conf says, the package is built and put here, in one format and with no signature
        # file beside it. A shared build folder may hold the sources of an earlier build, which makepkg would use.
        subprocess.run(['makepkg', '--nodeps', '--nosign'], cwd=stage, check=True,
                       env={**environment, 'PATH': f'{tools}{os.pathsep}{environment["PATH"]}',
                            'BUILDDIR': str(stage), 'PKGDEST': str(stage), 'PKGEXT': '.pkg.tar.zst'})
        packages = list(stage.glob('gillete-*.pkg.tar.zst'))
        if not packages:
            raise RuntimeError('makepkg did not produce a package')
        # Until here a build that fails leaves dist/ as it was. While the files are replaced
        # there is no manifest, so the package check cannot pass on a mix of old and new ones.
        manifest.unlink(missing_ok=True)
        for artifact in [*archives, *stage.glob('gillete-*.whl'), *packages]:
            target = destination / artifact.name
            shutil.copy2(artifact, target)
            artifacts[target.name] = sha256(target)
            print(target, flush=True)
    manifest.write_text(json.dumps(build_manifest(commit, version, pkgrel, built_at, runtime, artifacts),
                                   indent=2) + '\n')
    print(manifest, flush=True)


if __name__ == '__main__':
    main()
