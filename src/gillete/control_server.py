"""The service's private control socket: one JSON line in, one JSON line out.

Only the owning user is answered. `watch-hypershift` is the one request that
keeps its connection, for the editor's live view of held HyperShift buttons.
"""

import asyncio
from collections.abc import Awaitable, Callable
import json
import logging
import os
import socket
import struct

from .protocol import RecoveryRequired
from .session_errors import ChangeSaved


logger = logging.getLogger(__name__)
# A refused request, a mouse that does not answer, a file that cannot be used.
EXPECTED = (ValueError, OSError, RuntimeError)
MAX_REQUEST_BYTES = 16384
CLIENT_SECONDS = 3


class HoldFeed:
    """Sends which mice hold HyperShift, on connection and on every change."""

    def __init__(self, held: Callable[[], list[str]], shutdown: asyncio.Event):
        self.held, self.shutdown = held, shutdown
        self.watchers: set[asyncio.Event] = set()

    def changed(self):
        # Called from input handling. Each viewer reads the latest state on
        # its own task, so a slow editor can never hold up a button release.
        for watcher in self.watchers:
            watcher.set()

    async def serve(self, reader, writer):
        """Until either end closes."""
        changed = asyncio.Event()
        self.watchers.add(changed)
        closed = asyncio.create_task(reader.read(1))
        closed.add_done_callback(lambda _: changed.set())
        previous = None
        try:
            while not self.shutdown.is_set() and not closed.done():
                changed.clear()
                held = self.held()
                if held != previous:
                    writer.write((json.dumps({'ok': True, 'result': held}) + '\n').encode())
                    await asyncio.wait_for(writer.drain(), CLIENT_SECONDS)
                    previous = held
                await changed.wait()
        except OSError:
            pass  # The viewer went away.
        finally:
            self.watchers.discard(changed)
            closed.cancel()
            await asyncio.gather(closed, return_exceptions=True)


def refuse_other_users(writer):
    raw = writer.get_extra_info('socket').getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    _pid, uid, _gid = struct.unpack('3i', raw)
    if uid != os.getuid():
        raise PermissionError('Service accepts only its owning user')


class ControlServer:
    def __init__(self, check: Callable[[object], None], command: Callable[[dict], Awaitable], holds: HoldFeed):
        self.check, self.command, self.holds = check, command, holds

    async def start(self, path):
        server = await asyncio.start_unix_server(self.client, str(path), limit=MAX_REQUEST_BYTES + 1)
        os.chmod(path, 0o600)
        return server

    async def client(self, reader, writer):
        try:
            try:
                # Read before refusing: closing on unread bytes resets the connection and loses the reason.
                line = await asyncio.wait_for(reader.readline(), CLIENT_SECONDS)
                refuse_other_users(writer)
                if len(line) > MAX_REQUEST_BYTES:
                    raise ValueError('Service request is too large')
                data = json.loads(line)
                if isinstance(data, dict) and data.get('command') == 'watch-hypershift':
                    self.check(data)
                    await self.holds.serve(reader, writer)
                    return
                result = {'ok': True, 'result': await self.command(data)}
            except Exception as error:
                if not isinstance(error, EXPECTED):
                    # The client sees one line; what went wrong inside belongs in the service's log.
                    logger.error('A service request failed unexpectedly', exc_info=error)
                result = {'ok': False, 'error': str(error) or type(error).__name__}
                if isinstance(error, ChangeSaved):
                    result['saved'] = True
                elif isinstance(error, RecoveryRequired):
                    result['unknown'] = True
            try:
                writer.write((json.dumps(result) + '\n').encode())
                await asyncio.wait_for(writer.drain(), CLIENT_SECONDS)
            except OSError:
                pass  # The client went away, or stopped reading; its command already ran.
        finally:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), CLIENT_SECONDS)
            except OSError:
                # What a stalled client never read would keep the connection, and with it the service, open.
                writer.transport.abort()
