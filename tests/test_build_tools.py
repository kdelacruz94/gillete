"""The release tools in tools/: recipe staging, the build's refusals and records, and
the package check's assertions.

Nothing here runs the real uv, makepkg or pacman, and nothing is installed.
"""

import datetime
import importlib
import importlib.metadata
import importlib.util
import json
import os
from functools import partial
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib

import pytest

import gillete
from gillete import devices


ROOT = Path(__file__).resolve().parents[1]


def load_tool(name):
    spec = importlib.util.spec_from_file_location(f'gillete_tool_{name}', ROOT / 'tools' / f'{name}.py')
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_arch = load_tool('build_arch')
check_package = load_tool('check_package')


def test_isolated_package_tests_cannot_inherit_a_live_systemd_opt_in(tmp_path, monkeypatch):
    monkeypatch.setenv('GILLETE_SYSTEMD_TESTS', '1')
    monkeypatch.setenv('DBUS_SESSION_BUS_ADDRESS', 'unix:path=/unused')
    monkeypatch.setenv('XDG_RUNTIME_DIR', '/unused')
    env = check_package.package_environment(tmp_path, tmp_path / 'site-packages')
    leaked = {'GILLETE_SYSTEMD_TESTS', 'DBUS_SESSION_BUS_ADDRESS'}.intersection(env)
    assert not leaked
    assert Path(env['XDG_RUNTIME_DIR']) == tmp_path / 'runtime'
    assert os.environ['GILLETE_SYSTEMD_TESTS'] == '1'


def depends_of(recipe):
    line = next(line for line in recipe.splitlines() if line.startswith('depends=('))
    return line.removeprefix('depends=(').removesuffix(')').replace("'", '').split()


def dependency_name(entry):
    return re.split(r'[<>=]', entry, maxsplit=1)[0]


def test_staged_recipe_bounds_python_to_the_build_interpreter_minor_version():
    recipe = (ROOT / 'PKGBUILD').read_text()
    staged = build_arch.stage_recipe(recipe, 'ab' * 32, (3, 14), '9.9.9')
    assert depends_of(staged)[:2] == ['python>=3.14', 'python<3.15']
    assert "sha256sums=('" + 'ab' * 32 + "')" in staged
    assert '@PYTHON' not in staged
    staged = build_arch.stage_recipe(recipe, 'cd' * 32, (3, 9), '9.9.9')
    assert depends_of(staged)[:2] == ['python>=3.9', 'python<3.10']


def test_staging_refuses_a_recipe_without_its_python_markers():
    recipe = (ROOT / 'PKGBUILD').read_text().replace("'python<@PYTHON_NEXT@' ", '')
    with pytest.raises(RuntimeError, match='@PYTHON_NEXT@'):
        build_arch.stage_recipe(recipe, 'ab' * 32, (3, 14), '9.9.9')


def test_the_recipe_takes_its_version_from_pyproject_and_never_names_the_wheel_by_hand():
    recipe = (ROOT / 'PKGBUILD').read_text()
    assert re.search(r'^pkgver=@VERSION@$', recipe, re.MULTILINE)
    assert 'dist/$pkgname-$pkgver-py3-none-any.whl' in recipe
    staged = build_arch.stage_recipe(recipe, 'ab' * 32, (3, 14), '9.9.9')
    assert re.search(r'^pkgver=9\.9\.9$', staged, re.MULTILINE)
    assert '@VERSION@' not in staged
    assert build_arch.project_version(ROOT) == tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']['version']


def test_source_distribution_includes_the_executable_hook_used_by_test_repo_gate():
    hook = '.githooks/pre-commit'
    assert f'include {hook}' in (ROOT / 'MANIFEST.in').read_text().splitlines()
    assert os.access(ROOT / hook, os.X_OK)


def test_the_version_is_written_only_in_pyproject():
    version = build_arch.project_version(ROOT)
    literal = re.compile(rf'(?<![\w.]){re.escape(version)}(?![\w.])')
    shipped = [ROOT / 'PKGBUILD', ROOT / 'MANIFEST.in', *(ROOT / 'src/gillete').rglob('*.py'),
               *(ROOT / 'tools').glob('*.py'), *(ROOT / 'tests').glob('*.py'),
               *(p for p in (ROOT / 'packaging').rglob('*') if p.is_file() and '__pycache__' not in p.parts)]
    assert [str(path.relative_to(ROOT)) for path in shipped if literal.search(path.read_text())] == []


def test_the_package_version_comes_from_installed_metadata_or_reads_dev(monkeypatch):
    def missing(name):
        raise importlib.metadata.PackageNotFoundError(name)

    try:
        monkeypatch.setattr(importlib.metadata, 'version', lambda name: '7.8.9' if name == 'gillete' else missing(name))
        assert importlib.reload(gillete).__version__ == '7.8.9'
        monkeypatch.setattr(importlib.metadata, 'version', missing)
        assert importlib.reload(gillete).__version__ == 'dev'
    finally:
        monkeypatch.undo()
        importlib.reload(gillete)


def test_manifest_records_every_runtime_dependency_the_recipe_names():
    recipe = (ROOT / 'PKGBUILD').read_text()
    named = sorted({dependency_name(entry) for entry in depends_of(recipe)})
    queried = []

    def query(name):
        queried.append(name)
        return f'1.{len(queried)}-1'

    runtime = build_arch.installed_versions(build_arch.runtime_dependencies(recipe), query=query)
    built_at = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.UTC)
    manifest = build_arch.build_manifest('c' * 40, '9.9.9', '7', built_at, runtime, {'b.whl': 'e' * 64})
    assert sorted(manifest['runtime_dependencies']) == named == sorted(queried)
    assert all(manifest['runtime_dependencies'][name] for name in named)
    assert manifest['build_date'] == '2026-01-02'
    assert (
        manifest['commit'] == 'c' * 40
        and manifest['pkgver'] == '9.9.9'
        and manifest['pkgrel'] == '7'
        and manifest['artifacts'] == {'b.whl': 'e' * 64}
    )


def test_build_refuses_a_host_without_a_runtime_dependency_it_would_record():
    with pytest.raises(SystemExit, match='hyprland is not installed'):
        build_arch.installed_versions(['python', 'hyprland'], query=lambda name: None if name == 'hyprland' else '1-1')


def git(repo, *arguments, env):
    subprocess.run(['git', '-C', str(repo), *arguments], check=True, env=env,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def test_build_refuses_a_dirty_tree_before_building_anything(tmp_path):
    repo = tmp_path / 'checkout'
    (repo / 'tools').mkdir(parents=True)
    for name in ('tools/build_arch.py', 'PKGBUILD', 'pyproject.toml'):
        shutil.copy2(ROOT / name, repo / name)
    calls = tmp_path / 'calls'
    tools = tmp_path / 'bin'
    tools.mkdir()
    for name in ('uv', 'makepkg', 'pacman'):
        (tools / name).write_text(f'#!/bin/sh\necho {name} >> "{calls}"\n')
        (tools / name).chmod(0o755)
    env = {**os.environ, 'PATH': f'{tools}{os.pathsep}{os.environ["PATH"]}', 'GIT_CONFIG_GLOBAL': os.devnull,
           'GIT_CONFIG_NOSYSTEM': '1', 'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@example.invalid',
           'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@example.invalid'}
    git(repo, 'init', '-q', env=env)
    git(repo, 'add', '.', env=env)
    git(repo, 'commit', '-q', '-m', 'release', env=env)
    build_arch.require_clean_tree(repo)
    for dirty in (lambda: (repo / 'pyproject.toml').write_text('# edited\n'),
                  lambda: (repo / 'tools/extra.py').write_text('')):
        git(repo, 'checkout', '--', '.', env=env)
        dirty()
        result = subprocess.run([sys.executable, str(repo / 'tools/build_arch.py')], cwd=repo, env=env,
                                text=True, capture_output=True)
        assert result.returncode != 0
        assert 'Refusing to build' in result.stderr
        assert not calls.exists() and not (repo / 'dist').exists()


def built(dist, *, commit='c' * 40, pkgver='9.9.9', pkgrel='5'):
    """A dist/ holding one build's three files and the manifest build_arch writes for them."""
    dist.mkdir(exist_ok=True)
    artifacts = {}
    for name in (f'gillete-{pkgver}.tar.gz', f'gillete-{pkgver}-py3-none-any.whl',
                 f'gillete-{pkgver}-{pkgrel}-any.pkg.tar.zst'):
        (dist / name).write_bytes(name.encode())
        artifacts[name] = build_arch.sha256(dist / name)
    built_at = datetime.datetime(2026, 1, 2, tzinfo=datetime.UTC)
    manifest = build_arch.build_manifest(commit, pkgver, pkgrel, built_at, {}, artifacts)
    (dist / 'build-manifest.json').write_text(json.dumps(manifest))
    return [dist / name for name in artifacts]


def test_package_check_takes_exactly_the_files_the_build_from_head_recorded(tmp_path):
    dist = tmp_path / 'dist'
    source, wheel, package = built(dist)
    built(dist, pkgrel='4')  # An older build's files stay in dist/ ...
    built(dist)              # ... but the manifest names this one.
    assert check_package.verified_artifacts(dist, 'c' * 40, '9.9.9', '5') == (source, wheel, package)


def test_package_check_refuses_a_bumped_pkgrel_that_was_not_rebuilt(tmp_path):
    built(tmp_path, pkgrel='5')
    with pytest.raises(SystemExit, match=r'dist/gillete-9\.9\.9-6-any\.pkg\.tar\.zst is missing'):
        check_package.verified_artifacts(tmp_path, 'c' * 40, '9.9.9', '6')


def test_package_check_refuses_a_build_from_an_older_commit(tmp_path):
    built(tmp_path, commit='a' * 40)
    with pytest.raises(SystemExit, match=r'made from commit a{40}, not HEAD'):
        check_package.verified_artifacts(tmp_path, 'c' * 40, '9.9.9', '5')


def test_package_check_refuses_a_replaced_or_missing_file_and_a_missing_manifest(tmp_path):
    _, wheel, package = built(tmp_path)
    wheel.write_bytes(b'another wheel')
    with pytest.raises(SystemExit, match=r'-py3-none-any\.whl is not the file that was built'):
        check_package.verified_artifacts(tmp_path, 'c' * 40, '9.9.9', '5')
    built(tmp_path)
    package.unlink()
    with pytest.raises(SystemExit, match=r'any\.pkg\.tar\.zst from the build manifest is missing'):
        check_package.verified_artifacts(tmp_path, 'c' * 40, '9.9.9', '5')
    (tmp_path / 'build-manifest.json').unlink()
    with pytest.raises(SystemExit, match=r'run tools/build_arch\.py first'):
        check_package.verified_artifacts(tmp_path, 'c' * 40, '9.9.9', '5')


def pkginfo(*depends):
    return '\n'.join(['pkgname = gillete', *(f'depend = {name}' for name in depends), 'depend = pyside6'])


@pytest.mark.parametrize('name, problem', [
    ('/usr/bin/gillete', 'outside its folder'), ('gillete-1/../../x', 'outside its folder'),
    ('gillete-1/evidence/capture.json', 'private file'), ('evidence/capture.json', 'private file'),
    ('gillete-1/.claude/settings.local.json', 'private file')])
def test_the_package_check_refuses_unsafe_and_private_files(name, problem):
    fine = ['gillete-1/src/gillete/service.py', 'usr/bin/gillete', '.PKGINFO', 'gillete-1/docs/evidence.md']
    check_package.require_safe_names('source archive', fine)
    with pytest.raises(SystemExit, match=problem):
        check_package.require_safe_names('source archive', [*fine, name])


def test_package_check_requires_both_python_bounds_for_the_installed_site_packages():
    site = Path('usr/lib/python3.14/site-packages')
    check_package.check_python_bound(pkginfo('python>=3.14', 'python<3.15'), site)
    for depends in ((), ('python',), ('python>=3.14',), ('python<3.15',), ('python>=3.13', 'python<3.14')):
        with pytest.raises(SystemExit, match='bounded python dependency'):
            check_package.check_python_bound(pkginfo(*depends), site)


def test_the_build_stamp_is_written_to_the_staged_copy_and_names_pkgrel_and_commit(tmp_path):
    (tmp_path / 'src/gillete').mkdir(parents=True)
    build_arch.write_build_stamp(tmp_path, '4', 'c' * 40)
    spec = importlib.util.spec_from_file_location('staged_build_stamp', tmp_path / 'src/gillete/_build.py')
    assert spec is not None and spec.loader is not None
    stamp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(stamp)
    assert (stamp.PKGREL, stamp.COMMIT) == ('4', 'c' * 40)


def test_an_artifact_missing_a_committed_module_or_image_is_refused():
    committed = ['src/gillete/cli.py', 'src/gillete/lab/control_pad.py', 'src/gillete/images/tick.png']
    shipped = ['gillete/cli.py', 'gillete/lab/control_pad.py', 'gillete/images/tick.png', 'gillete-1.dist-info/METADATA']
    check_package.require_committed_files('wheel', shipped, committed)
    with pytest.raises(SystemExit, match=r'The wheel lacks committed files: gillete/lab/control_pad\.py$'):
        check_package.require_committed_files('wheel', shipped[:1] + shipped[2:], committed)


def test_a_build_never_replaces_a_package_of_another_commit(tmp_path):
    dist = tmp_path / 'dist'
    dist.mkdir()
    check = partial(build_arch.keep_other_release, dist, '9.9.9')
    check('5', 'c' * 40)  # Nothing is there yet.
    *_, package = built(dist)
    check('5', 'c' * 40)  # The same build again.
    check('6', 'd' * 40)  # A new release.
    with pytest.raises(SystemExit, match=r'was built from another commit\. Raise pkgrel'):
        check('5', 'd' * 40)
    (dist / package.name.replace('-5-', '-6-')).write_bytes(b'an older build')  # The manifest is about release 5.
    with pytest.raises(SystemExit, match=r'-6-any\.pkg\.tar\.zst is not the one build-manifest\.json describes\. Raise pkgrel'):
        check('6', 'c' * 40)
    (dist / 'build-manifest.json').unlink()
    with pytest.raises(SystemExit, match=r'nothing says which commit it was built from\. Raise pkgrel'):
        check('5', 'c' * 40)
    assert package.read_bytes() == package.name.encode()


def test_the_build_uses_only_the_hash_pinned_tools(tmp_path, monkeypatch):
    """uv and makepkg are stood in for: this is about the commands they are given."""
    ran, failing = [], []

    def run(command, **options):
        ran.append((command, options))
        if set(failing) & set(command):
            raise subprocess.CalledProcessError(2, command)
        if command[:2] == ['uv', 'build']:
            (Path(command[command.index('--out-dir') + 1]) / 'gillete-9.tar.gz').write_bytes(b'source')
        if command[0] == 'makepkg':
            (options['cwd'] / 'gillete-9-1-any.pkg.tar.zst').write_bytes(b'package')
        return subprocess.CompletedProcess(command, 0, stdout='')
    root = tmp_path / 'checkout'
    (root / 'tools').mkdir(parents=True)
    for name in ('PKGBUILD', 'pyproject.toml', 'requirements-build.txt'):
        shutil.copy(ROOT / name, root / name)
    monkeypatch.setattr(build_arch, '__file__', str(root / 'tools/build_arch.py'))
    monkeypatch.setattr(build_arch, 'git', lambda _root, *arguments: '' if 'status' in arguments else '1700000000\n')
    monkeypatch.setattr(build_arch, 'export_head', lambda _root, target: shutil.copytree(
        root, target, ignore=lambda *_: ['dist']) and (target / 'src/gillete').mkdir(parents=True))
    monkeypatch.setattr(build_arch, 'installed_versions', lambda names: dict.fromkeys(names, '1'))
    monkeypatch.setattr(build_arch, 'interpreter_version', lambda: (3, 14))
    monkeypatch.setattr(build_arch.subprocess, 'run', run)
    manifest = root / 'dist/build-manifest.json'
    build_arch.main()
    first = manifest.read_bytes()
    failing[:] = ['install']  # The download of the build tools fails: what is in dist/ is still one whole build.
    with pytest.raises(subprocess.CalledProcessError):
        build_arch.main()
    assert manifest.read_bytes() == first
    failing.clear()
    ran.clear()
    build_arch.main()  # The same commit can be built again after that.
    commands = {tuple(command[:3]) if command[0] == 'uv' else (command[0],): (command, options) for command, options in ran}
    build, _ = commands['uv', 'build', '--sdist']
    constraints = Path(build[build.index('--build-constraints') + 1])
    assert '--require-hashes' in build and constraints.name == 'requirements-build.txt'
    install, _ = commands['uv', 'pip', 'install']
    assert '--require-hashes' in install and install[install.index('-r') + 1] == str(constraints)
    command, options = commands['makepkg',]
    # Someone's own makepkg.conf may name another folder or format, or sign every package.
    assert '--nosign' in command and options['env']['PKGEXT'] == '.pkg.tar.zst'
    assert options['env']['PKGDEST'] == options['env']['BUILDDIR'] == str(options['cwd'])
    assert options['env']['PATH'].split(os.pathsep)[0].endswith('build-tools/bin')
    assert options['env']['SOURCE_DATE_EPOCH'] == '1700000000'


@pytest.mark.parametrize('tool, arguments', [('compare_saved_layout', ()), ('diagnose_fkeys', ('--help',)), ('keycheck_window', ()),
                                             ('layout_a_screens', ('--help',)), ('remapper_handoff', ())])
def test_a_tool_that_no_other_test_runs_still_starts(tool, arguments):
    started = subprocess.run([sys.executable, ROOT / 'tools' / f'{tool}.py', *arguments], capture_output=True, text=True, timeout=50)
    assert 'usage: ' in (started.stdout + started.stderr).lower() and 'Traceback' not in started.stderr


def test_the_shipped_files_say_what_the_docs_promise():
    """What pacman installs next to the program. Nothing else in the suite reads these."""
    rules = [line for line in (ROOT / 'packaging/70-gillete.rules').read_text(encoding='utf-8').splitlines()
             if line and not line.startswith('#')]
    # The logged-in user gets the three supported mice, the input group the virtual keyboard, and nobody anything else.
    assert rules == [*(f'SUBSYSTEM=="hidraw", ATTRS{{idVendor}}=="1532", ATTRS{{idProduct}}=="{product:04x}", TAG+="uaccess"'
                       for product in sorted(devices.PRODUCTS)),
                     'KERNEL=="uinput", SUBSYSTEM=="misc", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"']
    entry = (ROOT / 'packaging/org.gillete.Gillete.desktop').read_text(encoding='utf-8').splitlines()
    assert 'Exec=/usr/bin/gillete gui' in entry and 'Terminal=false' in entry
    unit = (ROOT / 'packaging/gillete.service').read_text(encoding='utf-8').splitlines()
    # mixed: a stop signals only the daemon, which gives the mice back before anything it started is ended.
    for line in ('ExecStart=/usr/bin/gillete daemon', 'Restart=on-failure', 'KillMode=mixed', 'UMask=0077',
                 'WantedBy=graphical-session.target'):
        assert line in unit
    recipe = (ROOT / 'PKGBUILD').read_text(encoding='utf-8')
    # Without qt6-wayland the window does not open on Hyprland, and no Python import says so.
    assert {'qt6-wayland', 'python-evdev', 'pyside6', 'hyprland'} <= set(build_arch.runtime_dependencies(recipe))
    for name in ('70-gillete.rules', 'org.gillete.Gillete.desktop', 'gillete.service'):
        assert f'install -Dm644 packaging/{name} ' in recipe


def test_the_readme_names_every_package_the_build_and_its_check_need():
    # The builder refuses to start without the runtime dependencies, and the check runs the tests.
    line = next(line for line in (ROOT / 'README.md').read_text(encoding='utf-8').splitlines()
                if line.startswith('sudo pacman -S --needed '))
    named = set(line.removeprefix('sudo pacman -S --needed ').split())
    needed = set(build_arch.runtime_dependencies((ROOT / 'PKGBUILD').read_text(encoding='utf-8')))
    assert needed <= named
    assert {'git', 'uv', 'base-devel', 'python-pytest'} <= named
