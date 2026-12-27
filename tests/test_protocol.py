import pytest

from gillete.protocol import Command, DeviceStatusError, ProtocolError, V2_CONTROLS, checksum


def reply(command, payload=None, status=2):
    b = bytearray(command.encode())
    b[0] = status
    if payload is not None:
        b[5] = len(payload)
        b[8:8+len(payload)] = payload
    b[88] = checksum(b)
    return bytes(b)


def binding(control, layer=0):
    """A read of one control's function."""
    return Command(2, 0x8C, bytes((1, control, layer)) + bytes(7))


def test_known_binding_request_bytes():
    request = Command(2, 0x0C, bytes((1, 0x40, 1)) + bytes.fromhex("0c010100000000")).encode()
    assert len(request) == 90
    assert request[:18] == bytes.fromhex("001f0000000a020c0140010c010100000000")
    assert request[88] == 0x48
    assert request[89] == 0


def test_reject_corrupt_stale_truncated_and_error_replies():
    command = binding(0x40)
    frame = reply(command)
    with pytest.raises(ProtocolError):
        command.decode(frame[:-1])
    corrupt = bytearray(frame)
    corrupt[10] ^= 1
    with pytest.raises(ProtocolError):
        command.decode(bytes(corrupt))
    stale = reply(binding(0x41))
    assert not command.matches(stale)
    with pytest.raises(ProtocolError):
        command.decode(stale)
    with pytest.raises(DeviceStatusError) as error:
        command.decode(reply(command, status=4))
    assert error.value.status == 4


def test_the_v2_controls_are_the_ones_its_receiver_lists():
    assert len(set(V2_CONTROLS.values())) == len(V2_CONTROLS) == 21
    assert (V2_CONTROLS['wheel_up'], V2_CONTROLS['wheel_down']) == (9, 10)


def test_profile_queries_with_zero_declared_size_are_command_specific():
    for operation, payload in ((0x80, b'\x01'), (0x81, b'\x05\x01\0\0\0\0'), (0x84, b'\x01')):
        command = Command(5, operation, b'')
        frame = bytearray(reply(command, payload))
        frame[5] = 0
        frame[88] = checksum(frame)
        assert command.decode(bytes(frame)) == payload
    command = Command(5, 0x81, b'')
    assert command.decode(reply(command, b'\x01\x01')) == b'\x01\x01'
    assert command.decode(reply(command, b'\x05\x01')) == b'\x05\x01'
    with pytest.raises(ProtocolError):
        command.decode(reply(command, b'\x01\x01\x00'))
    with pytest.raises(ProtocolError):
        Command(0, 0x85, b'\0').decode(reply(Command(0, 0x85, b'')))
