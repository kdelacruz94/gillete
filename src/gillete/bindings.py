"""Where a stored binding lives, and which stored functions name a native macro."""

from __future__ import annotations

from dataclasses import dataclass


MACRO_FAMILIES = (3, 4, 5, 15)  # Stored function families that name a native macro ID.
MACRO_PRODUCTS = (0xE8,)  # Gillete creates and deletes native macros only on the V3 receiver.


def macro_references(functions) -> set[int]:
    """Native macro IDs that seven-byte stored functions point at.

    Zero and IDs above the 15-bit catalog range can never name a stored macro.
    """
    return {identifier for function in functions
            if len(function) == 7 and function[0] in MACRO_FAMILIES
            and 1 <= (identifier := int.from_bytes(function[2:4], "big")) <= 0x7FFF}


@dataclass(frozen=True, order=True)
class Location:
    bank: int
    control: int
    layer: int

    def json(self) -> dict:
        return {"bank": self.bank, "control": self.control, "layer": self.layer}
