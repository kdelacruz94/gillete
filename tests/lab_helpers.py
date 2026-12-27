"""What the hands-on tools of gillete.lab watch and report, without a mouse or a desktop."""

import asyncio

from evdev import ecodes as E

from gillete.control_trace import ControlTrace
from gillete.engine import Engine
from gillete.lab import control_validation as coverage
from gillete.macros import KeyLedger, RecordingOutput
from gillete.model import MODELS
from gillete.reports import Frame
from gillete.runtime import Router
from mouse_helpers import snapshot

NONCE = 'a' * 32


class Clock:
    def __init__(self): self.t = 10.
    def __call__(self): return self.t
    def advance(self, seconds=.01): self.t += seconds


class DesktopOutput(RecordingOutput):
    def __init__(self, clock):
        super().__init__()
        self.clock = clock
        self.modifiers, self.desktop = set(), []

    def key(self, code, value):
        super().key(code, value)
        self.clock.advance(.001)
        names = {E.KEY_LEFTSHIFT: 'Shift', E.KEY_LEFTCTRL: 'Ctrl', E.KEY_LEFTALT: 'Alt',
                 **{E.ecodes[f'KEY_F{i}']: f'F{i}' for i in range(13, 25)}}
        key = names[code]
        if key in ('Shift', 'Ctrl', 'Alt'):
            if value: self.modifiers.add(key)
            else: self.modifiers.discard(key)
        self.desktop.append({'key': key, 'direction': 'down' if value else 'up',
            't': self.clock(), 'modifiers': sorted(self.modifiers), 'repeat': False})


def packet(trace, engine, clock, model=MODELS[0]):
    return {'version': 1, 'model': model, 'nonce': NONCE, 't': clock(),
            'focused': True, 'active': True, 'focus_pending': False, 'trace': trace.document(engine)}


async def observe_step(step, engine, router, output, trace, clock, model):
    initial = packet(trace, engine, clock, model)
    trial = coverage.Trial(step, initial, now=clock())
    output.desktop.clear()
    held = {step['trigger']} if step['shifted'] else set()
    if step['shifted'] and step['trigger'] not in router.held:
        clock.advance()
        await router.feed(Frame('mouse', frozenset(held)))
    clock.advance()
    await router.feed(Frame('mouse', frozenset(held | {step['control']})))
    clock.advance()
    await router.feed(Frame('mouse', frozenset(held)))
    if step['release_trigger']:
        clock.advance()
        await router.feed(Frame('mouse'))
    for event in output.desktop: trial.key(event)
    clock.advance(.2)
    current = packet(trace, engine, clock, model)
    assert trial.update(current, now=clock()) == 'passed', trial.error
    return trial.receipt(), initial, current


def complete_report(model=MODELS[0]):
    async def check():
        clock = Clock()
        config, _ = coverage.build(snapshot(model))
        output = DesktopOutput(clock)
        engine = Engine(model, config.profiles['validation'], KeyLedger(output))
        trace = ControlTrace(clock=clock)
        router = Router(engine, trace=trace)
        results = []
        for step in coverage.recipe(model)['steps']:
            if engine.profile.id != step['profile']:
                await engine.change_profile(config.profiles[step['profile']])
            result, _, _ = await observe_step(step, engine, router, output, trace, clock, model)
            results.append(result)
        assert not engine.ledger.holders and not router.held
        return {'version': 1, 'model': model, 'nonce': NONCE, 'status': 'complete',
                'passed': results, 'failed_attempts': []}
    return asyncio.run(check())


class Child:
    def __init__(self, pid):
        self.pid = pid
        self.returncode: int | None = None
        self.terminated = False
        self.title = self.nonce = ''  # What its command line named, once it was started.
    async def wait(self):
        if self.returncode is None:
            raise AssertionError('Mock child should already have stopped')
        return self.returncode
    def terminate(self):
        self.terminated, self.returncode = True, 0
