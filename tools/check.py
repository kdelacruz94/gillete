"""Run what CI runs, before a commit leaves this machine.

One entrypoint for the linter and the test suite. The ruff version is read
from requirements-dev.txt, the same file CI installs from, so the local run
and CI cannot drift apart. An installed ruff of exactly that version is used
as is; any other gets the pinned one through `uv tool run`.

Arm it as a pre-commit hook once per clone:

    git config core.hooksPath .githooks
"""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
PIN = re.compile(r'^ruff==(\d+\.\d+\.\d+)\s*$', re.MULTILINE)
TY_PIN = re.compile(r'^ty==(\d+\.\d+\.\d+)\s*$', re.MULTILINE)


def ruff_pin(requirements=None):
    text = (requirements or ROOT / 'requirements-dev.txt').read_text(encoding='utf-8')
    pins = PIN.findall(text)
    if len(pins) != 1:
        raise SystemExit(f'check: expected one ruff==X.Y.Z line in requirements-dev.txt, found {len(pins)}')
    return pins[0]


def ty_pin(requirements=None):
    text = (requirements or ROOT / 'requirements-dev.txt').read_text(encoding='utf-8')
    pins = TY_PIN.findall(text)
    if len(pins) != 1:
        raise SystemExit(f'check: expected one ty==X.Y.Z line in requirements-dev.txt, found {len(pins)}')
    return pins[0]


def installed_ruff_version():
    ruff = shutil.which('ruff')
    if ruff is None:
        return None
    done = subprocess.run([ruff, '--version'], capture_output=True, text=True, check=False)
    words = done.stdout.split()
    return words[1] if done.returncode == 0 and len(words) == 2 else None


def installed_ty_version():
    ty = shutil.which('ty')
    if ty is None:
        return None
    done = subprocess.run([ty, '--version'], capture_output=True, text=True, check=False)
    words = done.stdout.split()
    return words[1] if done.returncode == 0 and len(words) >= 2 else None


def ruff_command(pin, installed, uv):
    if installed == pin:
        return ['ruff', 'check']
    if uv is None:
        found = 'none' if installed is None else installed
        raise SystemExit(
            f'check: ruff {pin} is required (found: {found}) and uv is not installed to fetch it. '
            'Install uv, or run: python -m pip install -r requirements-dev.txt'
        )
    return [uv, 'tool', 'run', f'ruff@{pin}', 'check']


def ty_command(pin, installed, uv, python=None):
    target_python = python or sys.executable
    if installed == pin:
        return ['ty', 'check', '--python', target_python]
    if uv is None:
        found = 'none' if installed is None else installed
        raise SystemExit(
            f'check: ty {pin} is required (found: {found}) and uv is not installed to fetch it. '
            'Install uv, or run: python -m pip install -r requirements-dev.txt'
        )
    return [uv, 'tool', 'run', f'ty@{pin}', 'check', '--python', target_python]


def run_step(label, command):
    print(f'==> {label}: {" ".join(command)}', flush=True)
    done = subprocess.run(command, cwd=ROOT, check=False)
    if done.returncode != 0:
        raise SystemExit(f'check: FAILED at {label!r} (exit {done.returncode})')


def checkout_tree(tree: bytes, dest: Path, env: dict[str, str]) -> None:
    """Give tests their own tracked files and index, without the caller's refs."""
    packed = subprocess.check_output(['git', 'pack-objects', '--stdout', '--revs'], cwd=ROOT, input=tree)
    fmt = 'sha256' if len(tree.strip()) == 64 else 'sha1'

    def git(*args: str, data: bytes | None = None) -> None:
        subprocess.run(['git', *args], cwd=dest, env=env, input=data, check=True)

    git('init', '-q', '--template=', f'--object-format={fmt}')
    git('unpack-objects', '-q', data=packed)
    git('read-tree', tree.decode('ascii').strip())
    git('-c', 'core.autocrlf=false', 'checkout-index', '--all')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--lint-only', action='store_true', help='Run the linter and skip the test suite.')
    parser.add_argument('--staged', action='store_true', help='Run the checks on the selected Git index.')
    args = parser.parse_args(argv)

    if args.staged:
        # Only the export should inherit Git's temporary index for commit --only.
        git = ['git', 'write-tree']
        tree = subprocess.check_output(git, cwd=ROOT)
        env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
        with tempfile.TemporaryDirectory(prefix='gillete-index-') as tmp:
            snapshot = Path(tmp).resolve()
            checkout_tree(tree, snapshot, env)
            cmd = [sys.executable, '-B', 'tools/check.py']
            if args.lint_only:
                cmd.append('--lint-only')
            subprocess.run(cmd, cwd=snapshot, env=env, check=True)
        if subprocess.check_output(git, cwd=ROOT) != tree:
            raise SystemExit('check: staged tree changed during verification. Run the gate again.')
        return 0

    uv = shutil.which('uv')
    run_step('ruff', ruff_command(ruff_pin(), installed_ruff_version(), uv))
    run_step('ty', ty_command(ty_pin(), installed_ty_version(), uv))
    if not args.lint_only:
        run_step('tests', [sys.executable, '-m', 'pytest', '-q'])
    print('check: ALL CHECKS PASSED')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
