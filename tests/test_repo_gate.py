"""What must hold for the repository itself, not for the program.

This repository is public. A tracked file that names a real home directory
publishes a login name and a machine layout, and a workflow action referenced
by a tag runs whatever that tag points at on the day. Both are refused here,
so CI holds them and no reviewer has to remember to look.

The pre-commit hook can inherit Git's own repository, a desktop display
override and restrictive file permissions. Exercise that context in a child.
"""

import importlib.util
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest

import conftest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / '.github' / 'workflows'

# A home directory with a real-looking login. Placeholders stay legal.
HOME_PATH = re.compile(r'(?:/home/|[A-Za-z]:[\\/]+Users[\\/]+)([A-Za-z0-9_.-]+)')
PLACEHOLDER_LOGINS = {'user', 'username', 'you', 'me', 'example', 'alice', 'bob'}


def load_tool(name):
    spec = importlib.util.spec_from_file_location(f'gillete_tool_{name}', ROOT / 'tools' / f'{name}.py')
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = load_tool('check')


def tracked_files():
    """Tracked paths, or a skip outside a Git checkout (the sdist carries no history)."""
    try:
        done = subprocess.run(
            ['git', '-C', str(ROOT), 'ls-files', '-z'], capture_output=True, check=False,
        )
    except OSError:
        pytest.skip('git is not installed')
    if done.returncode != 0:
        pytest.skip('not a Git checkout')
    return [ROOT / name for name in done.stdout.decode('utf-8').split('\0') if name]


def home_paths_in(text):
    return [
        match.group(0) for match in HOME_PATH.finditer(text)
        if match.group(1).lower() not in PLACEHOLDER_LOGINS
    ]


def test_no_tracked_file_names_a_real_home_directory():
    offenders = []
    for path in tracked_files():
        if path == Path(__file__).resolve() or not path.is_file():
            continue
        try:
            text = path.read_text(encoding='utf-8')
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            if home_paths_in(line):
                # The path itself is the leak, so the message names only the place.
                offenders.append(f'{path.relative_to(ROOT)}:{number}')
    assert offenders == [], 'a tracked file names a real home directory; use a placeholder such as /home/user'


def test_the_home_directory_check_catches_real_logins_and_passes_placeholders():
    assert home_paths_in('see /home/' + 'realperson/Projects/gillete')
    assert home_paths_in('open C:\\Users\\' + 'RealPerson\\Documents')
    assert home_paths_in('/home/user/.config and C:/Users/you/AppData') == []
    assert home_paths_in('the home directory, $HOME and ~/.config') == []


def test_every_workflow_action_is_pinned_to_a_commit():
    if not WORKFLOWS.is_dir():
        pytest.skip('the sdist carries no workflows')
    references = []
    for workflow in sorted(WORKFLOWS.glob('*.yml')):
        references += [line.split('uses:', 1)[1].split('#', 1)[0].strip()
                       for line in workflow.read_text(encoding='utf-8').splitlines()
                       if line.strip().startswith(('uses:', '- uses:'))]
    assert references
    for reference in references:
        assert re.search(r'@[0-9a-f]{40}$', reference), f'{reference} is not pinned to a commit'


@pytest.mark.parametrize('tool', ['ruff', 'ty'])
def test_the_local_gate_and_ci_take_a_tool_from_the_same_pin(tool):
    assert re.fullmatch(r'\d+\.\d+\.\d+', check.pinned(tool))
    if WORKFLOWS.is_dir():
        workflow = (WORKFLOWS / 'test.yml').read_text(encoding='utf-8')
        assert 'pip install -r requirements-dev.txt' in workflow and f'{tool} check' in workflow
        assert f'{tool}==' not in workflow and f'{tool}@' not in workflow


def test_the_local_gate_uses_an_installed_tool_only_at_the_pinned_version():
    options = '--python', '/bin/py'
    assert check.check_command('ty', '1.5.0', '1.5.0', None, *options) == ['ty', 'check', *options]
    for found in ('1.4.0', None):
        assert check.check_command('ty', '1.5.0', found, '/usr/bin/uv', *options) == [
            '/usr/bin/uv', 'tool', 'run', 'ty@1.5.0', 'check', *options]
    with pytest.raises(SystemExit, match=r'ruff 1\.2\.3 is required \(found: 1\.2\.2\)'):
        check.check_command('ruff', '1.2.3', '1.2.2', None)


@pytest.mark.parametrize('output, code, version', [('ruff 1.2.3\n', 0, '1.2.3'), ('ty 1.2.3 (abc 2026-12-01)\n', 0, '1.2.3'),
                                                   ('ruff 1.2.3\n', 1, None), ('', 0, None)])
def test_the_version_of_an_installed_tool_is_read(monkeypatch, output, code, version):
    monkeypatch.setattr(check.shutil, 'which', lambda _name: None)
    assert check.installed('ruff') is None
    monkeypatch.setattr(check.shutil, 'which', lambda _name: '/bin/tool')
    monkeypatch.setattr(check.subprocess, 'run', lambda command, **_: subprocess.CompletedProcess(command, code, output))
    assert check.installed('ruff') == version


@pytest.mark.parametrize('tool', ['ruff', 'ty'])
def test_a_missing_or_doubled_pin_is_refused(tmp_path, tool):
    requirements = tmp_path / 'requirements-dev.txt'
    for body in ('pytest==9.2.0\n', f'{tool}==1.0.0\n{tool}==1.0.1\n', f'{tool}>=1.0\n'):
        requirements.write_text(body, encoding='utf-8')
        with pytest.raises(SystemExit):
            check.pinned(tool, requirements)


@pytest.mark.parametrize('failing', [None, 'ruff', 'ty', 'tests'])
def test_the_gate_runs_lint_types_and_tests_and_stops_at_the_first_failure(monkeypatch, capsys, failing):
    steps = []

    def run(command, **_):
        step = 'tests' if 'pytest' in command else 'ty' if any(word.startswith('ty') for word in command) else 'ruff'
        steps.append(step)
        return subprocess.CompletedProcess(command, 1 if step == failing else 0)
    monkeypatch.setattr(check, 'installed', lambda _tool: None)
    monkeypatch.setattr(check.shutil, 'which', lambda _name: '/usr/bin/uv')
    monkeypatch.setattr(check.subprocess, 'run', run)
    everything = ['ruff', 'ty', 'tests']
    if failing:
        with pytest.raises(SystemExit, match=f"FAILED at '{failing}'"):
            check.main([])
        assert steps == everything[:everything.index(failing) + 1]
        assert 'ALL CHECKS PASSED' not in capsys.readouterr().out
        return
    assert check.main([]) == 0 and steps == everything
    steps.clear()
    assert check.main(['--lint-only']) == 0 and steps == ['ruff', 'ty']


def test_the_suite_uses_plain_offscreen_qt_and_no_inherited_git_variables():
    assert conftest.inherited_git_variables(os.environ) == []
    assert os.environ['QT_QPA_PLATFORM'] == 'offscreen' and 'QT_QPA_PLATFORMTHEME' not in os.environ


def test_the_suite_is_isolated_from_the_launching_shell(tmp_path):
    # What Git exports to a pre-commit hook, pointed at a decoy.
    hook = {
        **os.environ,
        'GIT_DIR': str(tmp_path / 'decoy.git'),
        'GIT_INDEX_FILE': str(tmp_path / 'decoy.index'),
        'GIT_WORK_TREE': str(tmp_path),
        'QT_QPA_PLATFORM': 'wayland',
        'QT_QPA_PLATFORMTHEME': 'qt6ct',
    }
    inner = f'{Path(__file__).name}::test_the_suite_uses_plain_offscreen_qt_and_no_inherited_git_variables'
    # Verify the deliberately insecure directory even under a private umask.
    permissions = ('test_profile_selection.py::'
                   'test_offline_missing_profile_or_insecure_runtime_directory_cannot_mutate_preferences')
    done = subprocess.run(
        [sys.executable, '-m', 'pytest', '-q', '-p', 'no:cacheprovider', inner, permissions],
        cwd=Path(__file__).parent, env=hook, umask=0o077, capture_output=True, text=True, check=False,
    )
    assert done.returncode == 0, done.stdout[-2000:]


def test_hook_checks_only_the_selected_index(tmp_path):
    repo = tmp_path
    # Use Git's alternate index just as a path-limited commit does.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_INDEX_FILE"] = str(repo / ".git" / "selected")
    git = ["git", "-c", "core.hooksPath=.githooks"]
    subprocess.run([*git, "init", "--template=", "-q"], cwd=repo, env=env, check=True)
    (repo / ".githooks").mkdir()
    shutil.copy(ROOT / ".githooks/pre-commit", repo / ".githooks/pre-commit")
    scripts = repo / "tools"
    scripts.mkdir()
    # The staged entry point is a small probe, so this cannot recurse into the suite.
    entry = scripts / "check.py"
    entry.write_text(
        'from pathlib import Path\n'
        'import os\n'
        "assert 'GIT_INDEX_FILE' not in os.environ\n"
        "assert Path(__file__).resolve().parents[1].joinpath('input').read_text() == 'good', 'wrong candidate'\n"
        "print('candidate verified')\n", encoding="utf-8")
    subprocess.run([*git, "add", "."], cwd=repo, env=env, check=True)
    shutil.copy(ROOT / "tools/check.py", entry)
    for staged, disk, expected in (("bad", "good", "wrong candidate"), ("good", "bad", "candidate verified")):
        target = repo / "input"
        target.write_text(staged, encoding="utf-8")
        subprocess.run([*git, "add", "input"], cwd=repo, env=env, check=True)
        target.write_text(disk, encoding="utf-8")
        run = subprocess.run([*git, "hook", "run", "pre-commit"], cwd=repo, env=env,
                             capture_output=True, text=True, check=False)
        output = run.stdout + run.stderr
        assert expected in output, output[-1500:]
        assert (run.returncode == 0) == (staged == "good")
        assert "CalledProcessError" not in output  # The failed step has said enough.
        assert target.read_text(encoding="utf-8") == disk
