"""Zero-fork Hyprland IPC queries over .socket.sock with safe hyprctl fallback."""

from __future__ import annotations

import asyncio
from pathlib import Path

from .durable import runtime_directory

MAX_REPLY_BYTES = 2 * 1024 * 1024


def command_socket(signature: str, runtime: Path | None = None) -> Path | None:
    """Return Hyprland's .socket.sock path for signature if valid and present."""
    if not signature or '/' in signature or signature in {'.', '..'}:
        return None
    base = runtime or runtime_directory()
    path = base / 'hypr' / signature / '.socket.sock'
    return path if path.exists() else None


def _ipc_request(args: tuple[str, ...]) -> str | None:
    """Translate read-only hyprctl JSON arguments into a direct .socket.sock command."""
    if len(args) == 2 and args[0] == '-j' and args[1] in {'activewindow', 'clients', 'devices', 'binds'}:
        return f'j/{args[1]}'
    if len(args) == 3 and args[0] == '-j' and args[1] == 'getoption' and args[2] and '\n' not in args[2]:
        return f'j/getoption {args[2]}'
    return None


async def query_socket(path: Path, command: str, *, timeout: float = 2.0) -> str:
    """Send one command over Hyprland's command Unix socket and return the reply."""
    reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(str(path)), timeout=timeout)
    try:
        writer.write(command.encode('utf-8'))
        await asyncio.wait_for(writer.drain(), timeout=timeout)
        chunks = []
        total = 0
        while True:
            chunk = await asyncio.wait_for(reader.read(65536), timeout=timeout)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_REPLY_BYTES:
                raise RuntimeError('Hyprland IPC reply exceeded size limit')
            chunks.append(chunk)
        return b''.join(chunks).decode('utf-8', errors='replace')
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass


async def hyprctl(signature: str, *args: str, timeout: float = 3.0, error_prefix: str = 'Hyprland',
                  runtime: Path | None = None) -> str:
    """Run a Hyprland query directly over .socket.sock when available, else hyprctl."""
    ipc = _ipc_request(args)
    if ipc is not None:
        sock = command_socket(signature, runtime)
        if sock is not None:
            try:
                return await query_socket(sock, ipc, timeout=timeout)
            except TimeoutError as error:
                raise RuntimeError(f'{error_prefix}: Hyprland did not answer in {timeout:g} seconds') from error
            except OSError as error:
                raise RuntimeError(f'{error_prefix}: {error}') from error
    process = await asyncio.create_subprocess_exec(
        'hyprctl', '-i', signature, *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, problem = await asyncio.wait_for(process.communicate(), timeout)
    except BaseException as error:
        if process.returncode is None:
            process.kill()
        await process.wait()
        if isinstance(error, TimeoutError):
            raise RuntimeError(f'{error_prefix}: Hyprland did not answer in {timeout:g} seconds') from error
        raise
    if process.returncode:
        raise RuntimeError(f'{error_prefix}: ' + problem.decode(errors='replace').strip())
    return out.decode()
