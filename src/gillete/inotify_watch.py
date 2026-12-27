"""Zero-dependency Linux inotify directory watcher for instant config reloads."""

from __future__ import annotations

import asyncio
import ctypes
from functools import lru_cache
import os
from pathlib import Path
import struct

IN_NONBLOCK = 0o0004000
IN_CLOEXEC = 0o2000000
IN_CLOSE_WRITE = 0x00000008
IN_MOVED_TO = 0x00000080
IN_CREATE = 0x00000100
IN_DELETE = 0x00000200
IN_DELETE_SELF = 0x00000400
IN_MOVE_SELF = 0x00000800
IN_IGNORED = 0x00008000
WATCH_MASK = IN_CLOSE_WRITE | IN_MOVED_TO | IN_CREATE | IN_DELETE | IN_DELETE_SELF | IN_MOVE_SELF
EVENT = struct.Struct('iIII')  # watch, mask, cookie, length of the name that follows


@lru_cache(maxsize=1)
def _load_libc():
    libc = ctypes.CDLL(None, use_errno=True)  # The one Python runs on; looking it up by name starts a compiler.
    libc.inotify_init1.argtypes = [ctypes.c_int]
    libc.inotify_init1.restype = ctypes.c_int
    libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
    libc.inotify_add_watch.restype = ctypes.c_int
    return libc


def directory_gone(data: bytes) -> bool:
    """Whether these events say that the watched directory itself was removed or renamed."""
    offset, gone = 0, False
    while offset + EVENT.size <= len(data):
        _watch, mask, _cookie, length = EVENT.unpack_from(data, offset)
        gone |= bool(mask & (IN_DELETE_SELF | IN_MOVE_SELF | IN_IGNORED))
        offset += EVENT.size + length
    return gone


class DirectoryWatch:
    """Reports changes in the directory of one file, and of the file it links to if it is a symlink."""

    def __init__(self, target_path: Path, on_change):
        self.target = Path(target_path)
        self.directories: set[Path] = set()  # Those watched now.
        self.on_change = on_change
        self.fd: int | None = None
        self.loop = None

    @property
    def active(self) -> bool:
        return self.fd is not None

    def wanted(self) -> set[Path]:
        linked = Path(os.path.realpath(self.target)).parent
        return {self.target.parent, *([linked] if self.target.is_symlink() and linked.is_dir() else [])}

    def start(self, loop=None) -> bool:
        if self.fd is not None:
            return True
        directories = self.wanted()
        if not self.target.parent.is_dir():
            return False
        try:
            libc = _load_libc()
            fd = libc.inotify_init1(IN_NONBLOCK | IN_CLOEXEC)
            if fd < 0:
                return False
            for directory in directories:
                if libc.inotify_add_watch(fd, os.fsencode(directory), WATCH_MASK) < 0:
                    os.close(fd)
                    return False
        except OSError:
            return False
        self.fd, self.directories = fd, directories
        self.loop = loop or asyncio.get_running_loop()
        self.loop.add_reader(fd, self._ready)
        return True

    def _ready(self):
        if self.fd is None:
            return
        gone = False
        try:
            while data := os.read(self.fd, 4096):
                gone |= directory_gone(data)
        except BlockingIOError:
            pass
        except OSError:
            self.stop()
            return
        if gone or self.wanted() != self.directories:
            self.stop()  # The caller starts it again, on whatever is at that path now.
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
