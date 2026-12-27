import pytest

from gillete.protocol import UnexpectedInput
from gillete.raw_keyboard import keyboard_usages


def test_boot_and_composite_f24_press_and_release():
    assert keyboard_usages(bytes.fromhex("0000730000000000"), numbered=False) == {0x73}
    assert keyboard_usages(bytes(8), numbered=False) == set()
    assert keyboard_usages(bytes([1, 0, 0x73]) + bytes(13), numbered=True) == {0x73}
    assert keyboard_usages(bytes([1]) + bytes(15), numbered=True) == set()


def test_composite_other_reports_are_not_misclassified_as_keyboard():
    assert keyboard_usages(bytes([4, 0x73]) + bytes(14), numbered=True) is None
    assert keyboard_usages(bytes([5, 0x73]) + bytes(14), numbered=True) is None


def test_modifiers_and_rollover():
    assert keyboard_usages(bytes.fromhex("0300040000000000"), numbered=False) == {0xE0, 0xE1, 4}
    assert keyboard_usages(bytes.fromhex("0200010101010101"), numbered=False) is None  # More keys than it has room for.
    assert keyboard_usages(bytes([1, 0]) + b"\1" * 14, numbered=True) is None
    for raw, numbered in ((bytes.fromhex("0000020202020202"), False), (bytes(7), False), (bytes([1, 0]), True)):
        with pytest.raises(UnexpectedInput):
            keyboard_usages(raw, numbered=numbered)
