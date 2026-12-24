"""Waiting for a notice, for the loops that do their work again after each one."""

import asyncio


async def woken(wake: asyncio.Event, timeout: float, stop: asyncio.Event | None = None) -> bool:
    """Wait for a notice, or until the time is up or `stop` is set. True if there was one.

    The notice is taken here, before the caller starts its work: one that arrives
    while the work is still running starts the next round at once. (Clearing the
    event at the start of a round would lose it.)
    """
    if not wake.is_set():
        waiters = [asyncio.create_task(event.wait()) for event in (wake, stop) if event is not None]
        try:
            await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in waiters:
                waiter.cancel()
            await asyncio.gather(*waiters, return_exceptions=True)
    noticed = wake.is_set()
    wake.clear()
    return noticed
