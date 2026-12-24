"""Run the lint, type and test steps of CI, before a commit leaves this machine.

CI also builds the source archive and the wheel; tools/build_arch.py does that
here. The ruff and ty versions are read from requirements-dev.txt, the same file
CI installs from, so the local run and CI cannot drift apart. An installed one of
exactly that version is used as is; any other gets the pinned one through
`uv tool run`.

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


def pinned(tool, requirements=None):
    """The version of ruff or ty that requirements-dev.txt asks for."""
    text = (requirements or ROOT / 'requirements-dev.txt').read_text(encoding='utf-8')
    pins = re.findall(rf'^{tool}==(\d+\.\d+\.\d+)\s*\\?$', text, re.MULTILINE)
    if len(pins) != 1:
        raise SystemExit(f'check: expected one {tool}==X.Y.Z line in requirements-dev.txt, found {len(pins)}')
    return pins[0]


def installed(tool):
    path = shutil.which(tool)
    if path is None:
        return None
    done = subprocess.run([path, '--version'], capture_output=True, text=True, check=False)
    words = done.stdout.split()
    return words[1] if done.returncode == 0 and len(words) >= 2 else None


def check_command(tool, pin, found, uv, *options):
    """How to run the pinned version: the installed one if that is it, or else through uv."""
    if found == pin:
        return [tool, 'check', *options]
    if uv is None:
        raise SystemExit(
            f'check: {tool} {pin} is required (found: {found or "none"}) and uv is not installed to fetch it. '
            'Install uv, or run: python -m pip install -r requirements-dev.txt'
        )
    return [uv, 'tool', 'run', f'{tool}@{pin}', 'check', *options]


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
            failed = subprocess.run(cmd, cwd=snapshot, env=env, check=False).returncode
        if failed:
            return failed  # The step that failed has said so.
        if subprocess.check_output(git, cwd=ROOT) != tree:
            raise SystemExit('check: staged tree changed during verification. Run the gate again.')
        return 0

    uv = shutil.which('uv')
    for tool, options in (('ruff', ()), ('ty', ('--python', sys.executable))):
        run_step(tool, check_command(tool, pinned(tool), installed(tool), uv, *options))
    if not args.lint_only:
        run_step('tests', [sys.executable, '-m', 'pytest', '-q'])
    print('check: ALL CHECKS PASSED')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
