"""Validate the artifacts of the last build without installing on the host.

dist/build-manifest.json (written by tools/build_arch.py) names the exact
sdist, wheel and package of that build with their SHA-256. The check refuses
to run unless the build was made from HEAD with the recipe's pkgver and pkgrel
and every file is the one built, then runs the whole test suite from the
shipped sdist and smoke-tests the package and the wheel.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import tomllib
import zipfile


def run(command, **kwargs):
    return subprocess.run(command, check=True, text=True, **kwargs)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def verified_artifacts(dist, head, version, pkgrel):
    """The (sdist, wheel, package) the last build recorded, checked against HEAD and the recipe."""
    try:
        manifest = json.loads((dist / 'build-manifest.json').read_text())
    except FileNotFoundError:
        raise SystemExit('dist/build-manifest.json is missing: run tools/build_arch.py first.') from None
    if (manifest.get('pkgver'), manifest.get('pkgrel')) != (version, pkgrel):
        raise SystemExit(f'dist/gillete-{version}-{pkgrel}-any.pkg.tar.zst is missing: the last build was '
                         f'{manifest.get("pkgver")}-{manifest.get("pkgrel")}. Run tools/build_arch.py.')
    if manifest.get('commit') != head:
        raise SystemExit(f'The last build was made from commit {manifest.get("commit")}, not HEAD ({head}). '
                         'Run tools/build_arch.py.')
    artifacts = manifest.get('artifacts') or {}
    for name, digest in artifacts.items():
        if Path(name).name != name or not (dist / name).is_file():
            raise SystemExit(f'dist/{name} from the build manifest is missing.')
        if sha256(dist / name) != digest:
            raise SystemExit(f'dist/{name} is not the file that was built (its SHA-256 differs from the manifest).')
    chosen = []
    for kind, matches in (('source archive', lambda name: name.endswith('.tar.gz')),
                          ('wheel', lambda name: name.endswith('.whl')),
                          ('package', lambda name: '.pkg.tar.' in name)):
        names = [name for name in artifacts if matches(name)]
        if len(names) != 1:
            raise SystemExit(f'The build manifest lists {len(names)} {kind} files; expected exactly one.')
        chosen.append(dist / names[0])
    return tuple(chosen)


def require_committed_files(artifact, shipped, committed):
    """Refuse an artifact without every committed file under src/ (paths from the repository root)."""
    missing = sorted({path.removeprefix('src/') for path in committed} - set(shipped))
    if missing:
        raise SystemExit(f'The {artifact} lacks committed files: {", ".join(missing)}')


def require_safe_names(artifact, names):
    """Refuse an artifact that unpacks outside its folder, or that holds private recordings or settings."""
    for name in names:
        parts = Path(name).parts
        if Path(name).is_absolute() or '..' in parts:
            raise SystemExit(f'The {artifact} would unpack outside its folder: {name}')
        if 'evidence' in parts or any('.local' in part for part in parts):
            raise SystemExit(f'The {artifact} has a private file: {name}')


def check_python_bound(pkginfo, site):
    """Require depends that confine python to the minor version whose site-packages holds Gillete."""
    major, minor = site.parent.name.removeprefix('python').split('.')
    expected = {f'python>={major}.{minor}', f'python<{major}.{int(minor) + 1}'}
    depends = {line.partition(' = ')[2] for line in pkginfo.splitlines() if line.startswith('depend = ')}
    missing = sorted(expected - depends)
    if missing:
        raise SystemExit(f'.PKGINFO lacks the bounded python dependency: {", ".join(missing)}')


def package_environment(stage, site):
    """Keep the live systemd lifecycle test in the desktop suite, outside this isolated runtime."""
    runtime = stage / 'runtime'
    runtime.mkdir(mode=0o700)
    (stage / 'home').mkdir()
    environment = {**os.environ, 'PYTHONPATH': str(site), 'QT_QPA_PLATFORM': 'offscreen',
                   'XDG_RUNTIME_DIR': str(runtime), 'HOME': str(stage / 'home'),
                   'XDG_CONFIG_HOME': str(stage / 'config'), 'XDG_STATE_HOME': str(stage / 'state'),
                   'XDG_CACHE_HOME': str(stage / 'cache'), 'GILLETE_DOWNLOAD_IMAGES': '0'}
    for name in ('DBUS_SESSION_BUS_ADDRESS', 'HYPRLAND_INSTANCE_SIGNATURE', 'WAYLAND_DISPLAY', 'DISPLAY',
                 'GILLETE_DEVICE_IMAGES', 'GILLETE_LAYOUT', 'GILLETE_SYSTEMD_TESTS'):
        environment.pop(name, None)
    return environment


def main():
    root = Path(__file__).resolve().parents[1]
    version = tomllib.loads((root / 'pyproject.toml').read_text())['project']['version']
    match = re.search(r'^pkgrel=(\S+)$', (root / 'PKGBUILD').read_text(), re.MULTILINE)
    assert match is not None
    pkgrel = match.group(1)
    head = run(['git', '-C', str(root), 'rev-parse', 'HEAD'], stdout=subprocess.PIPE).stdout.strip()
    committed = run(['git', '-C', str(root), 'ls-tree', '-r', '--name-only', 'HEAD', 'src/gillete'],
                    stdout=subprocess.PIPE).stdout.splitlines()
    source, wheel, package = verified_artifacts(root / 'dist', head, version, pkgrel)
    with tarfile.open(source) as archive:
        names = archive.getnames()
        assert f'gillete-{version}/tests/conftest.py' in names
        assert f'gillete-{version}/tests/fixtures/naga_v3_descriptors.json' in names
        assert f'gillete-{version}/tests/fixtures/naga_v3_wired_controls.json' in names
        require_safe_names('source archive', names)
    with zipfile.ZipFile(wheel) as archive:
        require_safe_names('wheel', archive.namelist())
        require_committed_files('wheel', archive.namelist(), committed)
    with TemporaryDirectory(prefix='gillete-package-check-') as temporary:
        stage = Path(temporary)
        names = run(['bsdtar', '-tf', str(package)], stdout=subprocess.PIPE).stdout.splitlines()
        require_safe_names('package', names)
        assert not any(name.startswith('etc/') for name in names)
        run(['bsdtar', '-xf', str(package), '-C', str(stage)])
        executable = stage / 'usr/bin/gillete'
        assert executable.read_text().splitlines()[0] == '#!/usr/bin/python'
        assert os.access(executable, os.X_OK)
        for filename in ('usr/lib/systemd/user/gillete.service',
                         'usr/lib/udev/rules.d/70-gillete.rules',
                         'usr/share/gillete/noctalia/gillete-battery/plugin.toml',
                         'usr/share/gillete/noctalia/gillete-battery/widget.luau',
                         'usr/share/applications/org.gillete.Gillete.desktop'):
            assert (stage / filename).is_file()
        sites = list(stage.glob('usr/lib/python*/site-packages'))
        assert len(sites) == 1
        installed = (str(path.relative_to(sites[0])) for path in sites[0].rglob('*'))
        require_committed_files('package', installed, committed)
        check_python_bound((stage / '.PKGINFO').read_text(), sites[0])
        environment = package_environment(stage, sites[0])
        run(['bsdtar', '-xf', str(source), '-C', str(stage)])
        source_root = stage / f'gillete-{version}'
        # The whole suite, from the shipped source with its own imports, rather
        # than accidentally relying on checkout-only data. No test needs the
        # git checkout today; one that does is deselected here with its reason.
        run([sys.executable, '-I', '-c',
             ('import sys; from pathlib import Path; sys.path.insert(0, str(Path("src").resolve())); '
              'import gillete; assert Path(gillete.__file__).is_relative_to(Path.cwd()); '
              'import pytest; raise SystemExit(pytest.main(["-q", "-p", "no:cacheprovider", "tests"]))')],
            cwd=source_root, env=environment)
        run([str(executable), '--config', str(stage / 'profiles.json'), 'validate'], env=environment)
        reported = run([str(executable), '--version'], env=environment, stdout=subprocess.PIPE).stdout.strip()
        expected_version = f"{version}-{pkgrel} ({head})"
        assert reported == expected_version, f'Expected {expected_version!r}, got {reported!r}'
        gui_smoke = '''
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import gillete
assert Path(gillete.__file__).is_relative_to(Path(sys.argv[1]))
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from gillete.gui_app import start
from gillete.gui_persistence import PersistenceDialog
from gillete.profiles import ProfileStore
from gillete.applications import desktop_api
desktop_api()
app = QApplication([])
QTimer.singleShot(400, app.quit)
raise SystemExit(start(ProfileStore(Path(sys.argv[2]))))
'''
        run(['/usr/bin/python', '-I', '-c', gui_smoke, str(sites[0]), str(stage / 'profiles.json')], env=environment)
        venv = stage / 'wheel-env'
        run(['uv', 'venv', '--python', '/usr/bin/python', '--system-site-packages', str(venv)])
        interpreter = venv / 'bin/python'
        run(['uv', 'pip', 'install', '--python', str(interpreter), '--no-deps', str(wheel)])
        run([str(interpreter), '-I', '-c',
             ('import gillete,sys; from pathlib import Path; assert Path(gillete.__file__).is_relative_to(Path(sys.prefix)); '
              'from gillete.cli import main; raise SystemExit(main(["--config", sys.argv[1], "validate"]))'),
             str(stage / 'wheel-profiles.json')], env=environment)
        for module in ('lab.firmware_probe', 'lab.dpi_probe', 'lab.wired_probe', 'lab.guided_service', 'lab.control_pad',
                       'lab.wired_capture', 'lab.wired_acceptance', 'lab.wired_binding_probe', 'lab.wired_binding_replug'):
            run([str(interpreter), '-I', '-m', 'gillete.' + module, '--help'], env=environment, stdout=subprocess.PIPE)
    print(
        'PASS: source fixtures/tests, Arch paths/launcher, isolated native GUI, wheel install and CLI; no host installation or remapping.'
    )


if __name__ == '__main__':
    main()
