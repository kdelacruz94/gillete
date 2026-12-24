"""Problems carry their priority in the journal."""

import logging
import os
import subprocess
import sys

from gillete.service_log import FORMAT, JournalFormatter, to_journal


def test_every_line_of_a_record_has_its_priority():
    formatter = JournalFormatter(FORMAT)
    lines = {level: formatter.format(logging.LogRecord('gillete.x', level, '', 1, 'one\ntwo', (), None)).splitlines()
             for level in (logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR, logging.CRITICAL)}
    assert lines[logging.WARNING] == ['<4>WARNING gillete.x: one', '<4>two']
    assert [found[0][:3] for found in lines.values()] == ['<7>', '<6>', '<4>', '<3>', '<2>']


def test_only_the_stream_systemd_connected_is_the_journal(tmp_path):
    with (tmp_path / 'log').open('w') as stream:
        found = os.fstat(stream.fileno())
        assert to_journal(stream, {'JOURNAL_STREAM': f'{found.st_dev}:{found.st_ino}'})
        assert not to_journal(stream, {'JOURNAL_STREAM': '1:2'}) and not to_journal(stream, {})
    assert not to_journal(stream, {})  # Closed.


def test_a_terminal_gets_plain_lines():
    script = 'import logging; from gillete.service_log import start_logging; start_logging(); logging.warning("x")'
    environment = {name: value for name, value in os.environ.items() if name != 'JOURNAL_STREAM'}
    result = subprocess.run([sys.executable, '-c', script], env=environment, capture_output=True, text=True, timeout=30, check=True)
    assert result.stderr == 'WARNING root: x\n'
