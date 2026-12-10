"""Run what CI runs, before a commit leaves this machine.

One entrypoint for the linter and the test suite. The ruff version is read
from requirements-dev.txt, the same file CI installs from, so the local run
and CI cannot drift apart. An installed ruff of exactly that version is used
as is; any other gets the pinned one through `uv tool run`.

Arm it as a pre-commit hook once per clone:

    git config core.hooksPath .githooks
"""

import argparse
from pathlib import Path
import re
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
PIN = re.compile(r'^ruff==(\d+\.\d+\.\d+)\s*$', re.MULTILINE)


def ruff_pin(requirements=None):
    text = (requirements or ROOT / 'requirements-dev.txt').read_text(encoding='utf-8')
    pins = PIN.findall(text)
    if len(pins) != 1:
        raise SystemExit(f'check: expected one ruff==X.Y.Z line in requirements-dev.txt, found {len(pins)}')
    return pins[0]


def installed_ruff_version():
    ruff = shutil.which('ruff')
    if ruff is None:
        return None
    done = subprocess.run([ruff, '--version'], capture_output=True, text=True, check=False)
    words = done.stdout.split()
    return words[1] if done.returncode == 0 and len(words) == 2 else None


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


def run_step(label, command):
    print(f'==> {label}: {" ".join(command)}', flush=True)
    done = subprocess.run(command, cwd=ROOT, check=False)
    if done.returncode != 0:
        raise SystemExit(f'check: FAILED at {label!r} (exit {done.returncode})')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--lint-only', action='store_true', help='Run the linter and skip the test suite.')
    args = parser.parse_args(argv)

    run_step('ruff', ruff_command(ruff_pin(), installed_ruff_version(), shutil.which('uv')))
    if not args.lint_only:
        run_step('tests', [sys.executable, '-m', 'pytest', '-q'])
    print('check: ALL CHECKS PASSED')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
