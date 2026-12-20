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
    source, wheel, package = verified_artifacts(root / 'dist', head, version, pkgrel)
    with tarfile.open(source) as archive:
        names = archive.getnames()
        assert f'gillete-{version}/tests/conftest.py' in names
        assert f'gillete-{version}/tests/fixtures/naga_v3_descriptors.json' in names
        assert f'gillete-{version}/tests/fixtures/naga_v3_wired_controls.json' in names
        assert all(not Path(name).is_absolute() and '..' not in Path(name).parts for name in names)
        assert not any('/evidence/' in name or '.local' in name for name in names)
    with zipfile.ZipFile(wheel) as archive:
        assert not any('evidence/' in name or '.local' in name for name in archive.namelist())
        for module in ('battery', 'hotplug', 'hyprland_ipc', 'inotify_watch', 'notifications',
                       'power_controls', 'power_reads', 'hardware_extras',
                       'macro_library', 'gui_presets', 'gui_a_power', 'gui_a_extras',
                       'settings', 'gui_settings', 'gui_controls', 'gui_applications', 'keyboard_map',
                       'startup', 'gui_startup', 'gui_instance', 'function_keymap', 'stop_shortcut', 'sleep_watcher'):
            assert f'gillete/{module}.py' in archive.namelist()
        for module in ('applications', 'gui_launch', 'gui_standalone', 'macro_reads', 'macro_inspection', 'firmware_probe', 'polling_reads',
                       'validation_plan', 'guided_service', 'validation_pad', 'mapping_view', 'dpi_probe', 'dpi_sensor_probe',
                       'dpi_replug_probe', 'dpi_driver_probe', 'native_macro', 'macro_memory',
                       'native_macro_probe', 'native_macro_observer', 'native_macro_plan', 'native_profile_transaction',
                       'native_profile_probe',
                       'native_profile_review', 'gui_native_profile',
                       'native_profile_support',
                       'native_macro_library',
                       'native_sequence_probe', 'native_sequence_pad',
                       'native_profile_undo', 'stored_native', 'memory_access',
                       'native_history', 'native_cleanup', 'gui_native_library',
                       'descriptors', 'wired_probe', 'wired_capture', 'wired_acceptance', 'wired_transport', 'wired_backend', 'wired_binding_probe', 'wired_binding_replug', 'diagnostics', 'gui_diagnostics',
                       'profile_transfer', 'gui_profile_transfer', 'profile_activation', 'profile_selection',
                       'profile_from_mouse', 'gui_profile_from_mouse', 'gui_rule_preview',
                       'control_trace', 'control_validation', 'control_pad',
                       'persistence', 'gui_persistence', 'device_action_support'):
            assert f'gillete/{module}.py' in archive.namelist()
    with TemporaryDirectory(prefix='gillete-package-check-') as temporary:
        stage = Path(temporary)
        names = run(['bsdtar', '-tf', str(package)], stdout=subprocess.PIPE).stdout.splitlines()
        assert all(not Path(name).is_absolute() and '..' not in Path(name).parts for name in names)
        assert not any('evidence/' in name or name.startswith('etc/') for name in names)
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
        check_python_bound((stage / '.PKGINFO').read_text(), sites[0])
        environment = package_environment(stage, sites[0])
        run(['bsdtar', '-xf', str(source), '-C', str(stage)])
        source_root = stage / f'gillete-{version}'
        # Exercise the public byte fixtures from the shipped source, with its
        # own imports, rather than accidentally relying on checkout-only data.
        # The whole suite, from the shipped source with its own imports, rather
        # than accidentally relying on checkout-only data. No test needs the
        # git checkout today; one that does is deselected here with its reason.
        run([sys.executable, '-I', '-c',
             'import sys; from pathlib import Path; sys.path.insert(0, str(Path("src").resolve())); '
             'import gillete; assert Path(gillete.__file__).is_relative_to(Path.cwd()); '
             'import pytest; raise SystemExit(pytest.main(["-q", "-p", "no:cacheprovider", "tests"]))'],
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
from gillete.gui import start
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
             'import gillete,sys; from pathlib import Path; assert Path(gillete.__file__).is_relative_to(Path(sys.prefix)); '
             'from gillete.cli import main; raise SystemExit(main(["--config", sys.argv[1], "validate"]))',
             str(stage / 'wheel-profiles.json')], env=environment)
        run([str(interpreter), '-I', '-m', 'gillete.firmware_probe', '--help'],
            env=environment, stdout=subprocess.PIPE)
        run([str(interpreter), '-I', '-m', 'gillete.guided_service', '--help'],
            env=environment, stdout=subprocess.PIPE)
        run([str(interpreter), '-I', '-m', 'gillete.control_pad', '--help'],
            env=environment, stdout=subprocess.PIPE)
        run([str(interpreter), '-I', '-m', 'gillete.dpi_probe', '--help'],
            env=environment, stdout=subprocess.PIPE)
        run([str(interpreter), '-I', '-m', 'gillete.wired_probe', '--help'],
            env=environment, stdout=subprocess.PIPE)
        run([str(interpreter), '-I', '-m', 'gillete.wired_capture', '--help'],
            env=environment, stdout=subprocess.PIPE)
        run([str(interpreter), '-I', '-m', 'gillete.wired_acceptance', '--help'],
            env=environment, stdout=subprocess.PIPE)
        run([str(interpreter), '-I', '-m', 'gillete.wired_binding_probe', '--help'],
            env=environment, stdout=subprocess.PIPE)
        run([str(interpreter), '-I', '-m', 'gillete.wired_binding_replug', '--help'],
            env=environment, stdout=subprocess.PIPE)
    print('PASS: source fixtures/tests, Arch paths/launcher, isolated native GUI, wheel install and CLI; no host installation or remapping.')


if __name__ == '__main__':
    main()
