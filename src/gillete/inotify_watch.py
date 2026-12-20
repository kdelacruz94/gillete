"""Zero-dependency Linux inotify directory watcher for instant config reloads."""

from __future__ import annotations

import asyncio
import ctypes
import ctypes.util
import os
from pathlib import Path

IN_NONBLOCK = 0o0004000
IN_CLOEXEC = 0o2000000
IN_CLOSE_WRITE = 0x00000008
IN_MOVED_TO = 0x00000080
IN_CREATE = 0x00000100
IN_DELETE = 0x00000200
IN_DELETE_SELF = 0x00000400
WATCH_MASK = IN_CLOSE_WRITE | IN_MOVED_TO | IN_CREATE | IN_DELETE | IN_DELETE_SELF


def _load_libc():
    name = ctypes.util.find_library('c') or 'libc.so.6'
    libc = ctypes.CDLL(name, use_errno=True)
    libc.inotify_init1.argtypes = [ctypes.c_int]
    libc.inotify_init1.restype = ctypes.c_int
    libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
    libc.inotify_add_watch.restype = ctypes.c_int
    return libc


class DirectoryWatch:
    """Async event-driven watcher for a single file's parent directory via inotify."""

    def __init__(self, target_path: Path, on_change):
        self.directory = Path(target_path).parent
        self.on_change = on_change
        self.fd: int | None = None
        self.loop = None

    @property
    def active(self) -> bool:
        return self.fd is not None

    def start(self, loop=None) -> bool:
        if self.fd is not None:
            return True
        if not self.directory.is_dir():
            return False
        try:
            libc = _load_libc()
            fd = libc.inotify_init1(IN_NONBLOCK | IN_CLOEXEC)
            if fd < 0:
                return False
            wd = libc.inotify_add_watch(fd, os.fsencode(self.directory), WATCH_MASK)
            if wd < 0:
                os.close(fd)
                return False
        except OSError:
            return False
        self.fd = fd
        self.loop = loop or asyncio.get_running_loop()
        self.loop.add_reader(fd, self._ready)
        return True

    def _ready(self):
        if self.fd is None:
            return
        try:
            while True:
                data = os.read(self.fd, 4096)
                if not data:
                    break
        except BlockingIOError:
            pass
        except OSError:
            self.stop()
            return
        self.on_change()

    def stop(self):
        if self.fd is None:
            return
        try:
            if self.loop is not None:
                self.loop.remove_reader(self.fd)
        except (OSError, RuntimeError):
            pass
        try:
            os.close(self.fd)
        except OSError:
            pass
        self.fd = None
        self.loop = None
