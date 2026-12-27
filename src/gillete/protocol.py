"""Razer 90-byte report framing and V2 binding requests, with no I/O side effects.

Wire facts and model limits are documented in docs/feasibility.md. V3 command
compatibility is deliberately not inferred from its USB identity.
"""

from dataclasses import dataclass
from functools import reduce
from operator import xor


class ProtocolError(ValueError):
    pass


class DeviceUnavailable(ProtocolError):
    """A device disappeared or did not answer; a later session may retry.

    This never authorizes resending a setter. Transactions still require their
    existing readback, rollback and identity checks after an uncertain result.
    """


class UnexpectedInput(ProtocolError):
    """An input report the driver-mode decoder does not map.

    The session ends and restores normal mode, but a later session may start
    again: the report says nothing about the mouse's identity.
    """


class RecoveryRequired(ProtocolError):
    """A failed mouse write could not be rolled back; its journal holds the originals.

    Never retried on its own: the session ends and the person restores it.
    """
    def __init__(self, message, journal=None):
        super().__init__(message)
        self.journal = journal


class WriteInterrupted(ProtocolError):
    """The mouse went away during a change that leaves nothing to restore; see journaled_write.by_itself."""


class JournalUnfinished(ProtocolError):
    """The mouse is verified to be in normal mode, but its journal could not be told.

    Nothing is owed to the mouse. The next session, or the daemon, finishes the journal.
    """


class DeviceStatusError(ProtocolError):
    def __init__(self, status: int):
        self.status = status
        super().__init__({1: "Device busy", 3: "Command rejected", 4: "Device timeout",
                          5: "Unsupported command"}.get(status, f"Unknown status {status}"))


class DamagedReply(ProtocolError):
    """Every reply to a command was damaged, so its outcome is unknown.

    The command is never sent again by itself. A new session, which first reads
    what state the mouse is in, may follow.
    """


class ModeNotHeld(ProtocolError):
    """The mouse is not in the mode it was just set to: it slept or restarted in between."""


def unreachable_error(error) -> bool:
    """The mouse did not answer: asleep, switched off, out of range or busy."""
    return isinstance(error, DeviceUnavailable) or isinstance(error, DeviceStatusError) and error.status in (1, 4)


def unanswered(error) -> bool:
    """No usable answer came, which says nothing about the mouse: a later read may well work."""
    return unreachable_error(error) or isinstance(error, DamagedReply)


def checksum(report: bytes | bytearray) -> int:
    if len(report) != 90:
        raise ProtocolError("A report must contain exactly 90 bytes")
    return reduce(xor, report[2:88], 0)


@dataclass(frozen=True)
class Command:
    category: int
    operation: int
    payload: bytes
    transaction: int = 0x1F

    def __post_init__(self):
        if any(type(v) is not int or not 0 <= v <= 255
               for v in (self.category, self.operation, self.transaction)):
            raise ProtocolError("Command fields must be bytes")
        if not isinstance(self.payload, bytes) or len(self.payload) > 80:
            raise ProtocolError("Payload must be at most 80 bytes")

    def encode(self) -> bytes:
        report = bytearray(90)
        report[1] = self.transaction
        report[5:8] = bytes((len(self.payload), self.category, self.operation))
        report[8:8 + len(self.payload)] = self.payload
        report[88] = checksum(report)
        return bytes(report)

    def validate_frame(self, report: bytes):
        if len(report) != 90 or report[88] != checksum(report):
            raise ProtocolError("Invalid report length or checksum")
        if any(report[i] for i in (2, 3, 4, 89)) or report[5] > 80:
            raise ProtocolError("Invalid reserved fields or payload size")

    def matches(self, report: bytes) -> bool:
        self.validate_frame(report)
        if (report[1], report[6], report[7]) != (self.transaction, self.category, self.operation):
            return False
        if self.category == 2 and self.operation == 0x8C and report[0] == 2:
            return report[5] == 10 and report[8:10] == self.payload[:2]
        if self.category == 0x0F and self.operation in (0x82, 0x84) and report[0] == 2:
            # Lighting is read region by region, one right after the other: a late reply is about the region before.
            return report[9] == self.payload[1]
        return True

    def decode(self, report: bytes) -> bytes:
        if not self.matches(report):
            raise ProtocolError("Reply belongs to another command or binding")
        if report[0] != 2:
            raise DeviceStatusError(report[0])
        # These profile queries declare zero bytes even when their argument
        # area contains the result. Limit the exception to the documented
        # count/list/active commands; never relax generic framing checks.
        profile_sizes = {0x80: 1, 0x81: 6, 0x84: 1}
        if self.category == 5 and self.operation in profile_sizes and not self.payload:
            size = profile_sizes[self.operation]
            if self.operation == 0x81:
                if not 1 <= report[8] <= 5:
                    raise ProtocolError("Unknown maximum onboard profile ID")
                size = report[8] + 1
                if 2 <= report[5] <= size:
                    size = report[5]
            if report[5] not in (0, size):
                raise ProtocolError("Unexpected profile response payload size")
            return bytes(report[8:8 + size])
        # Chroma region/effect queries (0F:80, 0F:82) and Smart-Reel auto-switch
        # (02:17 SET / 02:97 GET) submit an 80-byte buffer while firmware sets
        # report[5] to the actual returned payload length (at most 80 bytes).
        if ((self.category, self.operation) in {(15, 0x80), (15, 0x82), (2, 0x17), (2, 0x97)}
                and len(self.payload) == 80 and report[5] <= 80):
            return bytes(report[8:8 + report[5]])
        if report[5] != len(self.payload):
            raise ProtocolError("Unexpected response payload size")
        return bytes(report[8:8 + report[5]])


# Verified inventory in the upstream V2 receiver investigation; not V3 IDs.
V2_CONTROLS = {
    "left_click": 1, "right_click": 2, "wheel_click": 3,
    "wheel_up": 9, "wheel_down": 10, "wheel_tilt_left": 0x34,
    "wheel_tilt_right": 0x35, "dpi_up": 0x0B, "dpi_down": 0x0C,
    **{f"side_{i}": 0x3F + i for i in range(1, 13)},
}
