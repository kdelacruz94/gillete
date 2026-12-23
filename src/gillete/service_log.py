"""The service's log: stderr, which journald keeps when systemd runs it."""

import logging
import os
import sys


FORMAT = '%(levelname)s %(name)s: %(message)s'
PRIORITIES = ((logging.CRITICAL, 2), (logging.ERROR, 3), (logging.WARNING, 4), (logging.INFO, 6))


class JournalFormatter(logging.Formatter):
    """Marks every line with its priority, so that `journalctl -p warning` finds the problems."""

    def format(self, record):
        priority = next((number for level, number in PRIORITIES if record.levelno >= level), 7)
        return '\n'.join(f'<{priority}>{line}' for line in super().format(record).splitlines())


def to_journal(stream, environment=os.environ) -> bool:
    """Whether the stream is the one systemd connected to the journal (see systemd.exec, JOURNAL_STREAM)."""
    try:
        found = os.fstat(stream.fileno())
    except (OSError, ValueError):
        return False
    return environment.get('JOURNAL_STREAM') == f'{found.st_dev}:{found.st_ino}'


def start_logging():
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter((JournalFormatter if to_journal(sys.stderr) else logging.Formatter)(FORMAT))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
