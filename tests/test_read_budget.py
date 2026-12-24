"""The limit on how much one long look at the mouse may ask, and how it is cancelled."""

from types import SimpleNamespace

import pytest

from gillete.protocol import Command, ProtocolError
from gillete.read_budget import ReadBudget

ASK = {'a value': lambda reads: reads.execute(Command(0, 0x84, bytes(2))), 'the serial number': lambda reads: reads.device_serial()}


@pytest.fixture
def mouse():
    asked = []
    return SimpleNamespace(product=0xE8, asked=asked, execute=lambda command: asked.append(command) or bytes(2),
                           device_serial=lambda: asked.append('serial') or 'test')


@pytest.mark.parametrize('what', ASK)
def test_every_question_counts_and_none_is_asked_beyond_the_limit(mouse, what):
    reads = ReadBudget(mouse)
    reads.remaining = 1
    ASK[what](reads)
    with pytest.raises(ProtocolError, match='too many requests or too long'):
        ASK[what](reads)
    assert len(mouse.asked) == 1


@pytest.mark.parametrize('what', ASK)
def test_nothing_is_asked_after_a_cancel_or_the_deadline(mouse, what):
    with pytest.raises(InterruptedError):
        ASK[what](ReadBudget(mouse, stopped=lambda: True))
    late = ReadBudget(mouse)
    late.deadline = 0
    with pytest.raises(ProtocolError, match='too long'):
        ASK[what](late)
    assert not mouse.asked
