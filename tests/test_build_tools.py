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
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib

import pytest

import gillete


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
    built_at = datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=datetime.timezone.utc)
    manifest = build_arch.build_manifest('c' * 40, '9.9.9', '7', built_at, runtime, {'b.whl': 'e' * 64})
    assert sorted(manifest['runtime_dependencies']) == named == sorted(queried)
    assert all(manifest['runtime_dependencies'][name] for name in named)
    assert manifest['build_date'] == '2026-01-02'
    assert manifest['commit'] == 'c' * 40 and manifest['pkgver'] == '9.9.9' and manifest['pkgrel'] == '7' and manifest['artifacts'] == {'b.whl': 'e' * 64}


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
    built_at = datetime.datetime(2026, 1, 2, tzinfo=datetime.timezone.utc)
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
    with pytest.raises(SystemExit, match='made from commit a{40}, not HEAD'):
        check_package.verified_artifacts(tmp_path, 'c' * 40, '9.9.9', '5')


def test_package_check_refuses_a_replaced_or_missing_file_and_a_missing_manifest(tmp_path):
    _, wheel, package = built(tmp_path)
    wheel.write_bytes(b'another wheel')
    with pytest.raises(SystemExit, match='-py3-none-any.whl is not the file that was built'):
        check_package.verified_artifacts(tmp_path, 'c' * 40, '9.9.9', '5')
    built(tmp_path)
    package.unlink()
    with pytest.raises(SystemExit, match='any.pkg.tar.zst from the build manifest is missing'):
        check_package.verified_artifacts(tmp_path, 'c' * 40, '9.9.9', '5')
    (tmp_path / 'build-manifest.json').unlink()
    with pytest.raises(SystemExit, match='run tools/build_arch.py first'):
        check_package.verified_artifacts(tmp_path, 'c' * 40, '9.9.9', '5')


def pkginfo(*depends):
    return '\n'.join(['pkgname = gillete', *(f'depend = {name}' for name in depends), 'depend = pyside6'])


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
