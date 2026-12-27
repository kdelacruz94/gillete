"""Device-change notices: what counts, and what happens when the kernel drops some."""
import asyncio
import errno
import socket

import pytest

from gillete import hotplug, supervisor
from gillete.hotplug import HotplugWatch
from gillete.profiles import ProfileStore
from gillete.service import Daemon

MOUSE = b'add@/devices/usb1\0ACTION=add\0SUBSYSTEM=usb\0'
POWER = b'change@/devices/power\0SUBSYSTEM=power_supply\0'


class Socket:
    """A netlink socket that replays packets and errors, over a real descriptor the loop can watch."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.reader, self.writer = socket.socketpair()

    def recv(self, _size):
        if not self.answers:
            raise BlockingIOError
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def fileno(self): return self.reader.fileno()
    def setblocking(self, _value): pass
    def bind(self, address): assert address == (0, 1)

    def close(self):
        self.reader.close()
        self.writer.close()


def watching(monkeypatch, *sockets):
    """A started watch over the given sockets, one per opening, and the changes it reports."""
    changes, waiting = [], list(sockets)
    monkeypatch.setattr(hotplug.socket, 'socket', lambda *_: waiting.pop(0))
    watch = HotplugWatch(lambda: changes.append(1))
    assert watch.start() and watch.active
    return watch, changes


def test_only_mouse_related_events_are_reported_and_a_burst_counts_once(monkeypatch):
    async def check():
        watch, changes = watching(monkeypatch, Socket(POWER, b'', POWER))
        watch._readable()
        assert changes == []
        watch.sock.answers = [MOUSE, POWER, MOUSE]
        watch._readable()
        assert changes == [1]
        watch.close()
        watch.close()  # Closing twice is harmless.
        watch._readable()  # As is a callback the loop had already queued.
        assert not watch.active and changes == [1]
    asyncio.run(check())


def test_the_loop_delivers_a_real_packet(monkeypatch):
    async def check():
        source = Socket(MOUSE)
        watch, changes = watching(monkeypatch, source)
        source.writer.send(b'x')
        async with asyncio.timeout(15):
            while not changes:
                await asyncio.sleep(.001)
        watch.close()
    asyncio.run(check())


def test_an_overflow_looks_for_devices_again_and_keeps_listening(monkeypatch, caplog):
    async def check():
        source = Socket(OSError(errno.ENOBUFS, 'No buffer space available'), POWER)
        watch, changes = watching(monkeypatch, source)
        watch._readable()
        assert changes == [1] and watch.active and not source.answers
        watch.close()
    asyncio.run(check())
    assert not caplog.records


def test_a_failed_socket_reports_a_change_and_can_be_opened_again(monkeypatch, caplog):
    async def check():
        broken = [Socket(OSError(errno.EIO, 'Input/output error')) for _ in range(2)]
        watch, changes = watching(monkeypatch, *broken, Socket(MOUSE))
        watch._readable()
        assert changes == [1] and not watch.active
        assert watch.start()
        watch._readable()
        assert watch.start() and watch.start()  # Starting a working watch changes nothing.
        watch._readable()
        assert changes == [1, 1, 1] and watch.active
        watch.close()
    asyncio.run(check())
    assert [record.levelname for record in caplog.records] == ['WARNING']  # Not one line per retry.


@pytest.mark.parametrize('denied', ['socket', 'bind', 'platform'])
def test_a_denied_socket_leaves_the_timed_search_in_charge(monkeypatch, denied):
    async def check():
        def refuse(*_): raise PermissionError('Operation not permitted')
        source = Socket()
        monkeypatch.setattr(source, 'bind', refuse)
        monkeypatch.setattr(hotplug.socket, 'socket', refuse if denied == 'socket' else lambda *_: source)
        if denied == 'platform':
            monkeypatch.delattr(hotplug.socket, 'AF_NETLINK')
        watch = HotplugWatch(lambda: None)
        assert watch.start() is False and not watch.active
        if denied == 'bind':
            assert source.fileno() == -1  # Closed, not leaked.
    asyncio.run(check())


def test_the_supervisor_reopens_a_lost_watch_on_its_next_pass(tmp_path, monkeypatch):
    async def check():
        daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
        daemon.coordinator.available = True
        monkeypatch.setattr(supervisor, 'discover', list)
        first, second = Socket(), Socket()
        waiting = [first, second]
        monkeypatch.setattr(hotplug.socket, 'socket', lambda *_: waiting.pop(0))
        job = asyncio.create_task(daemon.supervisor.run())
        try:
            async with asyncio.timeout(15):
                while daemon.supervisor.hotplug.sock is not first:
                    await asyncio.sleep(.001)
                first.answers.append(OSError(errno.EIO, 'Input/output error'))
                daemon.supervisor.hotplug._readable()
                while daemon.supervisor.hotplug.sock is not second:
                    await asyncio.sleep(.001)
        finally:
            daemon.shutdown.set()
            await job
            daemon.supervisor.close()
        assert not daemon.supervisor.hotplug.active
    asyncio.run(check())
