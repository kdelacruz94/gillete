"""Questions to Hyprland, over its command socket as in production."""

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import json
import os
import subprocess
import sys
import time

import pytest

from gillete import focus
from gillete.hyprland_ipc import hyprctl


@asynccontextmanager
async def desktop(tmp_path, answers):
    """A Hyprland instance 'test' whose command socket gives these answers; None: it never does."""
    folder = tmp_path / 'hypr/test'
    folder.mkdir(parents=True)
    asked = []

    async def answer(reader, writer):
        asked.append((await reader.read(4096)).decode())
        reply = answers.get(asked[-1])
        if reply is None:
            await asyncio.sleep(60)
        writer.write(reply.encode())
        writer.close()
    server = await asyncio.start_unix_server(answer, folder / '.socket.sock')
    try:
        yield asked
    finally:
        server.close()


def test_questions_go_to_the_command_socket_in_its_own_language(tmp_path):
    async def check():
        async with desktop(tmp_path, {'j/binds': '[]', 'j/getoption input:kb_file': '{"str": ""}'}) as asked:
            assert await hyprctl('test', '-j', 'binds', runtime=tmp_path) == '[]'
            assert await hyprctl('test', '-j', 'getoption', 'input:kb_file', runtime=tmp_path) == '{"str": ""}'
            assert asked == ['j/binds', 'j/getoption input:kb_file']
    asyncio.run(check())


def test_a_desktop_that_does_not_answer_is_named_in_the_error(tmp_path, monkeypatch):
    async def check():
        async with desktop(tmp_path, {}):
            with pytest.raises(RuntimeError, match=r'^Emergency shortcut: Hyprland did not answer in 0\.05 seconds$'):
                await hyprctl('test', '-j', 'binds', timeout=.05, error_prefix='Emergency shortcut', runtime=tmp_path)
        program = tmp_path / 'hyprctl'  # The program, for what the socket is not used for.
        program.write_text('#!/bin/sh\nexec sleep 60\n')
        program.chmod(0o700)
        monkeypatch.setenv('PATH', str(tmp_path), prepend=os.pathsep)
        with pytest.raises(RuntimeError, match=r'^Virtual keyboard setup: Hyprland did not answer in 0\.05 seconds$'):
            await hyprctl('test', 'keyword', 'x', 'y', timeout=.05, error_prefix='Virtual keyboard setup', runtime=tmp_path)
    asyncio.run(check())


def test_the_running_programs_are_read_from_the_desktop(tmp_path, monkeypatch):
    clients = [{'address': '0x1', 'class': 'firefox', 'title': 'Mail', 'pid': os.getpid()},
               {'address': '0x2', 'class': '', 'title': 'no class', 'pid': os.getpid()},
               {'address': '0x3', 'class': '', 'title': 'nothing to match', 'pid': -1}]
    window = {'address': '0x1', 'class': 'firefox', 'title': 'Mail', 'pid': os.getpid()}
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(tmp_path))
    monkeypatch.setenv('HYPRLAND_INSTANCE_SIGNATURE', 'test')
    program = os.path.realpath(sys.executable)

    async def check():
        async with desktop(tmp_path, {'j/clients': json.dumps(clients), 'j/activewindow': json.dumps(window)}):
            (tmp_path / 'hypr/test/.socket2.sock').touch()
            monkeypatch.setattr(focus.HyprlandWatcher, 'socket_path', lambda self: setattr(self, 'signature', 'test'))
            found = await focus.query_windows()
            assert [(w.address, w.app_class, w.title, w.executable) for w in found] == [
                ('0x1', 'firefox', 'Mail', program), ('0x2', '', 'no class', program)]
            assert await focus.query_window('test') == found[0]
    asyncio.run(check())


def test_a_program_that_was_updated_while_open_keeps_its_name(tmp_path):
    program = tmp_path / 'program'
    program.write_bytes(Path('/bin/sleep').read_bytes())
    program.chmod(0o700)
    process = subprocess.Popen([program, '60'])
    try:
        deadline = time.monotonic() + 15
        while os.readlink(f'/proc/{process.pid}/exe') != str(program) and time.monotonic() < deadline:
            time.sleep(.001)  # Until the child has become that program.
        assert focus.executable_of(process.pid) == str(program)
        program.unlink()
        assert os.readlink(f'/proc/{process.pid}/exe').endswith(' (deleted)')
        assert focus.executable_of(process.pid) == str(program)
        assert focus.executable_of(-1) == focus.executable_of('1') == ''
    finally:
        process.kill()
        process.wait()
