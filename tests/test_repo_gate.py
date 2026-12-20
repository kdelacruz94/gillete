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
        for line in workflow.read_text(encoding='utf-8').splitlines():
            if line.strip().startswith(('uses:', '- uses:')):
                references.append(line.split('uses:', 1)[1].split('#', 1)[0].strip())
    assert references
    for reference in references:
        assert re.search(r'@[0-9a-f]{40}$', reference), f'{reference} is not pinned to a commit'


def test_the_local_gate_and_ci_take_ruff_from_the_same_pin():
    pin = check.ruff_pin()
    assert re.fullmatch(r'\d+\.\d+\.\d+', pin)
    if WORKFLOWS.is_dir():
        workflow = (WORKFLOWS / 'test.yml').read_text(encoding='utf-8')
        assert 'pip install -r requirements-dev.txt' in workflow
        assert 'ruff==' not in workflow and 'ruff@' not in workflow


def test_the_local_gate_uses_an_installed_ruff_only_at_the_pinned_version():
    assert check.ruff_command('1.2.3', '1.2.3', None) == ['ruff', 'check']
    assert check.ruff_command('1.2.3', '1.2.2', '/usr/bin/uv') == ['/usr/bin/uv', 'tool', 'run', 'ruff@1.2.3', 'check']
    assert check.ruff_command('1.2.3', None, '/usr/bin/uv') == ['/usr/bin/uv', 'tool', 'run', 'ruff@1.2.3', 'check']
    with pytest.raises(SystemExit) as refused:
        check.ruff_command('1.2.3', '1.2.2', None)
    assert 'ruff 1.2.3 is required' in str(refused.value)


def test_a_missing_or_doubled_ruff_pin_is_refused(tmp_path):
    for body in ('pytest==9.2.0\n', 'ruff==1.0.0\nruff==1.0.1\n', 'ruff>=1.0\n'):
        requirements = tmp_path / 'requirements-dev.txt'
        requirements.write_text(body, encoding='utf-8')
        with pytest.raises(SystemExit):
            check.ruff_pin(requirements)


def test_the_local_gate_and_ci_take_ty_from_the_same_pin():
    pin = check.ty_pin()
    assert re.fullmatch(r'\d+\.\d+\.\d+', pin)
    if WORKFLOWS.is_dir():
        workflow = (WORKFLOWS / 'test.yml').read_text(encoding='utf-8')
        assert 'pip install -r requirements-dev.txt' in workflow
        assert 'ty==' not in workflow and 'ty@' not in workflow
        assert 'ty check' in workflow


def test_the_local_gate_uses_an_installed_ty_only_at_the_pinned_version():
    assert check.ty_command('1.5.0', '1.5.0', None, '/bin/py') == ['ty', 'check', '--python', '/bin/py']
    assert check.ty_command('1.5.0', '1.4.0', '/usr/bin/uv', '/bin/py') == [
        '/usr/bin/uv', 'tool', 'run', 'ty@1.5.0', 'check', '--python', '/bin/py'
    ]
    assert check.ty_command('1.5.0', None, '/usr/bin/uv', '/bin/py') == [
        '/usr/bin/uv', 'tool', 'run', 'ty@1.5.0', 'check', '--python', '/bin/py'
    ]
    with pytest.raises(SystemExit) as refused:
        check.ty_command('1.5.0', '1.4.0', None, '/bin/py')
    assert 'ty 1.5.0 is required' in str(refused.value)


def test_the_suite_uses_offscreen_qt_and_no_inherited_git_variables():
    assert conftest.inherited_git_variables(os.environ) == []
    assert os.environ['QT_QPA_PLATFORM'] == 'offscreen'


def test_the_suite_is_isolated_from_the_launching_shell(tmp_path):
    # What Git exports to a pre-commit hook, pointed at a decoy.
    hook = {
        **os.environ,
        'GIT_DIR': str(tmp_path / 'decoy.git'),
        'GIT_INDEX_FILE': str(tmp_path / 'decoy.index'),
        'GIT_WORK_TREE': str(tmp_path),
        'QT_QPA_PLATFORM': 'wayland',
    }
    inner = f'{Path(__file__).name}::test_the_suite_uses_offscreen_qt_and_no_inherited_git_variables'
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
        assert target.read_text(encoding="utf-8") == disk
