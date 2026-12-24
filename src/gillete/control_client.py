"""Client side of the service's private control socket: where it is and one request."""

import asyncio
import json
from pathlib import Path

from .durable import runtime_directory

ANSWER_SECONDS = 30


class ServiceNotRunning(ConnectionRefusedError):
    """Nothing listens on the socket. Callers that can start the service catch this one."""


class ChangeSaved(RuntimeError):
    """The mouse has the change, but the service could not finish what follows it, such as reading it back."""


class ChangeUnknown(RuntimeError):
    """The change failed halfway and could not be taken back, so the mouse may have some of it."""


def may_have_changed(error):
    """Whether a change that ended with this error may be on the mouse. A refusal says that it is not; no answer says nothing."""
    return isinstance(error, (ChangeSaved, ChangeUnknown)) or not isinstance(error, (RuntimeError, ServiceNotRunning))


def socket_path():
    return runtime_directory() / 'gillete/control.sock'


async def connect(path):
    try:
        return await asyncio.open_unix_connection(str(path), limit=1024 * 1024)
    except (FileNotFoundError, ConnectionRefusedError) as error:
        raise ServiceNotRunning('The Gillete service is not running. Start it from the editor, or with '
                                '“systemctl --user start gillete”.') from error


async def answer(reader):
    try:
        line = await asyncio.wait_for(reader.readline(), ANSWER_SECONDS)
    except TimeoutError as error:
        raise TimeoutError(f'The Gillete service did not answer within {ANSWER_SECONDS} seconds.') from error
    if not line.endswith(b'\n'):
        raise ConnectionError('The Gillete service stopped before it answered.')
    return json.loads(line)


async def request(command, *, model=None, profile=None, path=None, config_path=None, settings=None):
    """Send one command and return its result. Raises OSError without an answer, RuntimeError if refused."""
    data = {'command': command, 'model': model, 'profile': profile, 'settings': settings,
            'config_path': None if config_path is None else str(Path(config_path).resolve())}
    reader, writer = await connect(path or socket_path())
    try:
        writer.write((json.dumps({name: value for name, value in data.items() if value is not None}) + '\n').encode())
        await writer.drain()
        reply = await answer(reader)
        if not reply.get('ok'):
            failure = ChangeSaved if reply.get('saved') else ChangeUnknown if reply.get('unknown') else RuntimeError
            raise failure(reply.get('error', 'Service request failed'))
        return reply['result']
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass  # The other end is gone already; the answer or the error above is what matters.
