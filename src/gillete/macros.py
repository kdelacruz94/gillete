"""Cancellable jobs with shared output ownership; no input devices at import time."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Protocol

from evdev import ecodes

from .model import Action, Step, key_code


class Output(Protocol):
    def key(self, code: int, value: int) -> None: ...
    def relative(self, code: int, value: int) -> None: ...


def key_label(code: int) -> str:
    name = ecodes.KEY.get(code) or ecodes.BTN.get(code) or str(code)
    return name[0] if isinstance(name, (list, tuple)) else name


class ReleaseFailed(RuntimeError):
    """Generated keys are still down because their key-up could not be written."""

    def __init__(self, codes, cause: BaseException):
        self.codes = tuple(codes)
        self.cause = cause
        names = ', '.join(key_label(code) for code in self.codes)
        super().__init__(f'Could not release {names}: {str(cause) or type(cause).__name__}')


class KeyLedger:
    def __init__(self, output: Output):
        self.output: Output = output
        self.owners: dict[str, list[int]] = {}
        self.holders: dict[int, set[str]] = defaultdict(set)

    def down(self, owner: str, code: int):
        if code in self.owners.get(owner, ()):
            return
        first = not self.holders[code]
        # Own the key before writing it: a key-down whose EV_KEY write or SYN
        # fails may still have reached the kernel, so it must be released
        # later. A key-up for a down that never arrived is harmless.
        self.owners.setdefault(owner, []).append(code)
        self.holders[code].add(owner)
        if first:
            self.output.key(code, 1)

    def up(self, owner: str, code: int):
        if code not in self.owners.get(owner, ()):
            return
        if self.holders[code] == {owner}:
            self.output.key(code, 0)
        self.owners[owner].remove(code)
        self.holders[code].remove(owner)
        if not self.holders[code]:
            del self.holders[code]
        if not self.owners[owner]:
            del self.owners[owner]

    def release(self, owner: str):
        """Release every key the owner holds; a failed key-up stays owned."""
        failed, cause = [], None
        for code in list(reversed(self.owners.get(owner, []))):
            try:
                self.up(owner, code)
            except Exception as error:
                failed.append(code)
                cause = cause or error
        if failed:
            assert cause is not None
            raise ReleaseFailed(failed, cause)

    def release_all(self):
        failed, cause = [], None
        for owner in list(self.owners):
            try:
                self.release(owner)
            except ReleaseFailed as error:
                failed.extend(error.codes)
                cause = cause or error.cause
        if failed:
            assert cause is not None
            raise ReleaseFailed(sorted(set(failed)), cause)


def pause_after(action: Action) -> int:
    """Milliseconds between two rounds of a repeated action."""
    if action.kind == 'turbo':
        return action.interval_ms - action.press_ms
    if action.interval_ms or any(step.kind == 'wait' and step.milliseconds for step in action.steps):
        return action.interval_ms
    return 1  # Without any wait it would flood the desktop with events and take a whole core.


class MacroRunner:
    def __init__(self, ledger: KeyLedger):
        self.ledger = ledger
        self.jobs: dict[str, asyncio.Task] = {}
        self.errors: list[str] = []
        # Called with (owner, error) when a job raises; must not raise.
        self.on_error = None
        # Owners whose job ended while their final key-up failed. Their keys
        # stay in the ledger until a later cancel releases them.
        self.orphans: set[str] = set()

    def running(self, owner: str) -> bool:
        return owner in self.jobs and not self.jobs[owner].done()

    async def start(self, owner: str, action: Action):
        if action.kind not in {"macro", "turbo", "scroll"} or (action.kind == "scroll" and action.playback == "once"):
            raise ValueError("Not a repeatable macro/turbo/scroll action")
        await self.cancel(owner)
        task = asyncio.create_task(self._run(owner, action), name=f"gillete:{owner}")
        self.jobs[owner] = task
        task.add_done_callback(lambda done: self._finished(owner, done))

    def _finished(self, owner: str, task: asyncio.Task):
        if self.jobs.get(owner) is task:
            self.jobs.pop(owner, None)
        if owner in self.ledger.owners:
            self.orphans.add(owner)
        if not task.cancelled() and (error := task.exception()) is not None:
            self.errors.append(f"{owner}: {error}")
            self.errors[:] = self.errors[-100:]
            if self.on_error is not None:
                self.on_error(owner, error)

    async def cancel(self, owner: str):
        task = self.jobs.pop(owner, None)
        if task is not None:
            caller = asyncio.current_task()
            requests = caller.cancelling() if caller else 0
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                # The job's own end, unless the caller is being cancelled too.
                if not task.done() or caller is not None and caller.cancelling() > requests:
                    raise
            except Exception:  # noqa: S110 - _finished records it; still release this job's keys
                pass
        try:
            self.ledger.release(owner)
        except ReleaseFailed:
            self.orphans.add(owner)
            raise
        self.orphans.discard(owner)

    async def cancel_all(self):
        """Stop every job and release every key a macro or turbo still holds.

        Orphaned owners (a job that ended while its key-up failed) are retried
        too. Physical press owners are never touched here.
        """
        # Signal every job first; awaiting one must not leave siblings running.
        owners = list(self.jobs)
        owners.extend(sorted(self.orphans - set(owners)))
        for task in list(self.jobs.values()):
            task.cancel()
        failed, cause = [], None
        for owner in owners:
            try:
                await self.cancel(owner)
            except ReleaseFailed as error:
                failed.extend(error.codes)
                cause = cause or error.cause
        if failed:
            assert cause is not None
            raise ReleaseFailed(failed, cause)

    async def _step(self, owner: str, step: Step):
        if step.kind == "down":
            self.ledger.down(owner, key_code(step.key))
        elif step.kind == "up":
            self.ledger.up(owner, key_code(step.key))
        elif step.kind == "relative":
            self.ledger.output.relative(ecodes.ecodes[step.axis], step.value)
        elif step.kind == "wait":
            await asyncio.sleep(step.milliseconds / 1000)
        # Also yield for zero-delay sequences so cancellation never starves.
        await asyncio.sleep(0)

    async def _run(self, owner: str, action: Action):
        completed, pause = 0, pause_after(action) / 1000
        try:
            while True:
                if action.kind == "turbo":
                    for key in action.keys:
                        self.ledger.down(owner, key_code(key))
                    await asyncio.sleep(action.press_ms / 1000)
                    self.ledger.release(owner)
                elif action.kind == "scroll":
                    self.ledger.output.relative(ecodes.ecodes[action.axis], action.value)
                else:
                    for step in action.steps:
                        await self._step(owner, step)
                completed += 1
                if action.playback == "once" or (action.playback == "count" and completed >= action.count):
                    break
                await asyncio.sleep(pause)
        finally:
            self.ledger.release(owner)


class RecordingOutput:
    """Deterministic output sink for tests and preview; emits no real input."""
    def __init__(self):
        self.events: list[tuple[str, int, int]] = []

    def key(self, code: int, value: int):
        self.events.append(("key", code, value))

    def relative(self, code: int, value: int):
        self.events.append(("relative", code, value))
