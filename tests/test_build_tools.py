"""The release tools in tools/: recipe staging and the package check's assertions.

Nothing here runs uv, makepkg or pacman, and nothing is installed.
"""

import importlib.util
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


def load_tool(name):
    spec = importlib.util.spec_from_file_location(f'gillete_tool_{name}', ROOT / 'tools' / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


build_arch = load_tool('build_arch')
check_package = load_tool('check_package')


def depends_of(recipe):
    line = next(line for line in recipe.splitlines() if line.startswith('depends=('))
    return line.removeprefix('depends=(').removesuffix(')').replace("'", '').split()


def test_staged_recipe_bounds_python_to_the_build_interpreter_minor_version():
    recipe = (ROOT / 'PKGBUILD').read_text()
    staged = build_arch.stage_recipe(recipe, 'ab' * 32, (3, 14))
    assert depends_of(staged)[:2] == ['python>=3.14', 'python<3.15']
    assert "sha256sums=('" + 'ab' * 32 + "')" in staged
    assert '@PYTHON' not in staged
    assert depends_of(build_arch.stage_recipe(recipe, 'cd' * 32, (3, 9)))[:2] == ['python>=3.9', 'python<3.10']


def test_staging_refuses_a_recipe_without_its_python_markers():
    recipe = (ROOT / 'PKGBUILD').read_text().replace("'python<@PYTHON_NEXT@' ", '')
    with pytest.raises(RuntimeError, match='@PYTHON_NEXT@'):
        build_arch.stage_recipe(recipe, 'ab' * 32, (3, 14))


def pkginfo(*depends):
    return '\n'.join(['pkgname = gillete', *(f'depend = {name}' for name in depends), 'depend = pyside6'])


def test_package_check_requires_both_python_bounds_for_the_installed_site_packages():
    site = Path('usr/lib/python3.14/site-packages')
    check_package.check_python_bound(pkginfo('python>=3.14', 'python<3.15'), site)
    for depends in ((), ('python',), ('python>=3.14',), ('python<3.15',), ('python>=3.13', 'python<3.14')):
        with pytest.raises(SystemExit, match='bounded python dependency'):
            check_package.check_python_bound(pkginfo(*depends), site)
