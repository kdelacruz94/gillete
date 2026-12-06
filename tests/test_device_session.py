"""Session failures reach the journal; window details never do."""

import ast
import asyncio
import logging
from pathlib import Path
import re

import gillete.device_session as sessions
from gillete.model import MODELS
from gillete.profiles import ProfileStore
from gillete.service import Daemon

from test_service import fake_mouse


def test_an_unexpected_session_error_is_logged_with_its_traceback_and_model(tmp_path, monkeypatch, caplog):
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        daemon.coordinator.available = True
        mouse = fake_mouse(monkeypatch, daemon, tmp_path)
        def unreadable(*_args):
            raise KeyError('report 0x84')  # A device read failing in a way nobody planned for.
        monkeypatch.setattr(sessions, 'inspect', unreadable)
        session, writer = mouse.make()
        try:
            with caplog.at_level(logging.INFO, logger='gillete'):
                await asyncio.wait_for(session.run(), 2)
        finally:
            writer.close()
        errors = [record for record in caplog.records if record.levelno == logging.ERROR]
        assert len(errors) == 1 and MODELS[0] in errors[0].getMessage()
        assert errors[0].exc_info[0] is KeyError
        assert 'Traceback' in caplog.text and 'report 0x84' in caplog.text
        assert not session.retryable
    asyncio.run(check())


LOGGING_METHODS = {'debug', 'info', 'warning', 'error', 'exception', 'critical', 'log'}


def test_no_logging_call_formats_a_window_title_class_or_argv():
    root = Path(__file__).resolve().parent.parent / 'src' / 'gillete'
    calls, offenders = 0, []
    for path in sorted(root.rglob('*.py')):
        source = path.read_text()
        for node in ast.walk(ast.parse(source)):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in LOGGING_METHODS and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in {'logger', 'logging', 'log'}):
                calls += 1
                text = ast.get_source_segment(source, node)
                if re.search(r'title|app_class|argv|window', text, re.IGNORECASE):
                    offenders.append(f'{path.name}:{node.lineno}: {text}')
    assert calls >= 10  # The daemon does log; the check is not vacuous.
    assert not offenders
