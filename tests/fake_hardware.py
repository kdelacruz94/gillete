"""A mouse in memory that answers the settings commands."""

from gillete.hid import READ_COMMANDS
from gillete.protocol import Command, DeviceStatusError, ProtocolError


class FakeHardwareIO:
    """In-memory Razer command responder covering Class 0x00, 0x02, 0x07, 0x0B, 0x0F, 0x15."""

    def __init__(self, product: int, serial: str = 'SN-TEST-0001', mode: int = 3):
        self.product = product
        self.serial = serial
        self.mode = mode
        self.wheel_in_between = False
        self.wheel_drops = 0  # How many changes of the wheel mode it acknowledges without doing them.
        self.mismatch_setters: set[tuple[int, int]] = set()
        self.fail_getters: set[tuple[int, int]] = set()
        self.writes: list[tuple[int, int, bytes]] = []
        self.state: dict[tuple, bytes] = {
            (0, 0x85): bytes((2,)),                      # 500 Hz
            (7, 0x80): bytes((0, 0xCC)),                 # 80% battery
            (7, 0x81): bytes((0x4D,)),                   # ~30% low power
            (7, 0x82): bytes((0x80,)),                   # 50% LED max battery
            (7, 0x83): (60).to_bytes(2, 'big'),          # 60s sleep
            (7, 0x84): bytes((0, 0)),                    # not charging
            (7, 0x8B): bytes((1, 1, 0, 60, 0x20)),       # time to dim
            (7, 0x93): bytes((1, 1, 2)),                 # smart dim off
            (7, 0x94): bytes((0,)),                      # alkaline curve
            (7, 0x95): bytes((0,)),                      # low power inactive
            (15, 0x80): bytes((1, 0, 0, 0, 0, 4, 0, 0, 0, 0, 5, 0, 0, 0, 0)) + bytes(65),
            (15, 0x84, 1): bytes((1, 1, 0)),
            (15, 0x84, 4): bytes((1, 4, 0)),
            (15, 0x84, 5): bytes((1, 5, 85)),            # 34% side keypad backlight
            # As the V3 answers: the stored effects are those of profile 1, but the reply has a 0 there.
            (15, 0x82, 1): bytes((0, 1, 1, 0, 0, 1, 0x00, 0xFF, 0x00)) + bytes(71),
            (15, 0x82, 4): bytes((0, 4, 1, 0, 0, 1, 0x00, 0xFF, 0x00)) + bytes(71),
            (15, 0x82, 5): bytes((0, 5, 1, 0, 0, 1, 0x00, 0xFF, 0x00)) + bytes(71),
            (2, 0xB0): bytes((1, 0)),                    # tactile
            (2, 0x96): bytes((1, 0)),                    # scroll accel off
            (2, 0x97): bytes((1, 0)),                    # Smart-Reel auto off (variable-length reply)
            (2, 0xA2): bytes((1, 2)),                    # scroll accel level 2
            (2, 0xA3): bytes((1, 2)),                    # Smart-Reel sensitivity 2
            (0x15, 0x80): bytes((1, 1)),                 # standard preset
            (0x15, 0x87): bytes((1, 1, 5, 0x81, 0x82, 0x83, 0x84, 0x85, 0)),
            (0x15, 0x88): bytes((0,)),                   # browsing mode off
            (0x15, 0x8B): bytes((1, 7)),                 # all three wheel modes in use
            (0x0B, 0x83): bytes((0, 4, 1)),              # Smart Tracking on
            (0x0B, 0x8B): bytes((0, 4, 1, 1)),           # Lift-off symmetric medium (mode=1, height=1)
            (0x0B, 0x85): bytes((0, 4, 1)) + bytes(7),   # Steps of separate lift-off and landing distances
        }

    def device_serial(self) -> str:
        return self.serial

    def execute(self, command: Command) -> bytes:
        if (command.category, command.operation) == (0, 0x84):
            return bytes((self.mode, 0))
        if (command.category, command.operation) not in READ_COMMANDS:
            raise ProtocolError('This transport permits read-only device queries')  # As the real one does.
        return self._exchange(command)

    def _exchange(self, command: Command) -> bytes:
        cat, op, payload = command.category, command.operation, command.payload
        if (cat, op) in self.fail_getters:
            raise DeviceStatusError(3)
        if (cat, op) == (0, 0x84):
            return bytes((self.mode, 0))
        if (cat, op) == (15, 0x84):
            return self.state[(15, 0x84, payload[1])]
        if (cat, op) == (15, 0x82):
            return self.state[(15, 0x82, payload[1])]
        if (cat, op) == (2, 0xB0) and self.wheel_in_between:
            self.wheel_in_between = False
            return bytes((1, 1))
        if (cat, op) == (0x0B, 0x85) and self.product == 0xB4:  # The V2 shows the steps only while it uses them.
            lift, steps = self.state[(0x0B, 0x8B)], self.state[(0x0B, 0x85)]
            return lift + (steps[3:5] if lift[2] == 4 else bytes(2)) + bytes(4)
        if (cat, op) in self.state:
            return self.state[(cat, op)]
        # Setters
        self.writes.append((cat, op, payload))
        if (cat, op) in self.mismatch_setters:
            return payload  # Accept wire ACK without mutating state -> triggers readback mismatch
        setter_map = {
            (7, 0x03): (7, 0x83),
            (7, 0x01): (7, 0x81),
            (7, 0x14): (7, 0x94),
            (7, 0x02): (7, 0x82),
            (7, 0x13): (7, 0x93),
            (2, 0x30): (2, 0xB0),
            (2, 0x16): (2, 0x96),
            (2, 0x17): (2, 0x97),
            (2, 0x22): (2, 0xA2),
            (2, 0x23): (2, 0xA3),
            (0x15, 0x00): (0x15, 0x80),
            (0x15, 0x08): (0x15, 0x88),
            (0x0B, 0x03): (0x0B, 0x83),
            (0x0B, 0x0B): (0x0B, 0x8B),
        }
        if (cat, op) in ((2, 0x22), (2, 0x23)) and payload[1] > 4:
            raise DeviceStatusError(3)  # As the V3 does.
        if (cat, op) == (2, 0x17):
            self.state[(2, 0x97)] = payload[:2]
            return payload[:2]
        if (cat, op) == (15, 0x04):
            self.state[(15, 0x84, payload[1])] = payload
            return payload
        if (cat, op) == (15, 0x02):
            if payload[0] == 1:  # Written to profile 0 it shows for a while, but is not stored.
                self.state[(15, 0x82, payload[1])] = bytes(1) + payload[1:] + bytes(max(0, 80 - len(payload)))
            return payload
        if (cat, op) == (0x15, 0x08) and not self.state[(0x15, 0x80)][1]:
            return payload  # A wheel without haptic stages has no browsing mode either.
        if cat == 0x0B and self.sensor(op, payload):
            return payload
        if (cat, op) == (0x15, 0x0B):
            self.state[(0x15, 0x8B)] = payload
            mode = self.state[(2, 0xB0)][1]
            while not payload[1] >> mode & 1:  # It leaves a mode that is not in use any more by itself.
                mode = (mode + 1) % 3
            self.state[(2, 0xB0)] = bytes((1, mode))
            return payload
        if (cat, op) == (2, 0x30):
            if not self.state[(0x15, 0x8B)][1] >> payload[1] & 1:
                return payload  # A mode that is not in use is acknowledged, and that is all.
            if self.wheel_drops:
                self.wheel_drops -= 1
                return payload
            # As the V3 does: from precision tactile to tactile it first reports free spin.
            self.wheel_in_between = (self.state[(2, 0xB0)][1], payload[1]) == (2, 0)
        if (cat, op) == (0x0B, 0x05):  # The reply has one byte more in front of the steps.
            self.state[(0x0B, 0x85)] = payload[:2] + b'\1' + payload[2:] + bytes(5)
            return payload
        if (cat, op) in setter_map:
            self.state[setter_map[(cat, op)]] = payload
            return payload
        raise ProtocolError(f'Unexpected command ({cat:#x}, {op:#x})')

    def sensor(self, op, payload):
        """What the mice were seen to do on 2026-12-26 with Smart Tracking and the lift-off distance.

        Returns whether the command is confirmed and nothing else.
        """
        v2, tracking = self.product == 0xB4, self.state[(0x0B, 0x83)][2]
        if op == 0x03 and not payload[2]:
            if v2:
                return True
            self.state[(0x0B, 0x8B)] = bytes((0, 4, 1, 2))
        if (op == 0x0B and payload[2] == 2 and not v2
                or op == 0x05 and not (tracking and self.state[(0x0B, 0x8B)][2] == 4)):
            raise DeviceStatusError(3)
        return False

    def switched_off_and_on(self):
        """The V2 keeps the lift-off setting over this, separate steps included, but not Smart Tracking."""
        self.mode = 0
        self.state[(0x0B, 0x83)] = bytes((0, 4, 0))
