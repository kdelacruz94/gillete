"""Opening a mouse's input nodes: only the right mouse, only when free, and always closed again."""
import errno
import os
from pathlib import Path
import struct
from types import SimpleNamespace
from typing import Any

import pytest

from gillete import hid, mouse_inputs
from gillete.mouse_inputs import MouseInputs
from gillete.protocol import DeviceUnavailable, ProtocolError
from gillete.session_errors import ButtonsHeld, retryable_session_error

V3 = 0xE8


class Source:
    """An evdev node; `trouble` maps an operation to the error it raises."""
    opened: list = []

    def __init__(self, path, *, vendor=0x1532, product=V3, held=(), trouble=None):
        self.path, self.held, self.trouble = path, held, trouble or {}
        self.info = SimpleNamespace(vendor=vendor, product=product)
        self.grabbed = self.closed = False

    def operation(self, name):
        if name in self.trouble:
            raise self.trouble[name]

    def active_keys(self):
        self.operation('active_keys')
        return list(self.held)

    def grab(self):
        self.operation('grab')
        self.grabbed = True

    def close(self):
        self.closed = True
        self.operation('close')


@pytest.fixture
def nodes(tmp_path, monkeypatch):
    """A mouse with three raw nodes and two input nodes; tests change what each one answers."""
    sources, identity = {}, {'value': (3, 0x1532, V3)}
    interfaces = []
    for number in ('00', '01', '02', '03'):
        path = tmp_path / f'hidraw{number}'
        path.touch()
        interfaces.append({'kind': 'hidraw', 'path': str(path), 'number': number})
    for name in ('event1', 'event2'):
        sources[name] = Source(name)
        interfaces.append({'kind': 'input', 'path': name, 'number': '00'})
    monkeypatch.setattr(mouse_inputs, 'InputDevice', lambda path: sources[path])

    def raw_info(_fd, request, buffer, _mutate):
        assert request == mouse_inputs.HIDIOCGRAWINFO
        struct.pack_into('IHH', buffer, 0, *identity['value'])
        return 0
    monkeypatch.setattr(mouse_inputs.fcntl, 'ioctl', raw_info)
    inputs = MouseInputs(SimpleNamespace(product_id=V3, interfaces=interfaces))
    yield SimpleNamespace(inputs=inputs, sources=sources, identity=identity, interfaces=interfaces)
    inputs.close()


def open_files():
    return len(os.listdir('/proc/self/fd'))


def test_the_three_input_interfaces_are_opened_grabbed_and_released_together(nodes):
    before = open_files()
    nodes.inputs.check_released()
    assert all(source.closed and not source.grabbed for source in nodes.sources.values())
    nodes.inputs.open()
    # Interface 03 carries settings, not input: the session never listens on it.
    assert sorted(nodes.inputs.fds.values()) == ['00', '01', '02']
    assert all(source.grabbed for source in nodes.sources.values())
    nodes.sources['event2'].held = (30,)
    assert nodes.inputs.held_keys() == {30}
    assert nodes.inputs.close() == [] and open_files() == before
    assert not nodes.inputs.fds and not nodes.inputs.evdev


@pytest.mark.parametrize('check', ['check_released', 'open'])
def test_a_held_button_stops_the_start_and_is_named(nodes, check):
    nodes.sources['event2'].held = (0x110,)
    with pytest.raises(ButtonsHeld, match=r'held: .*(?i:left)'):
        getattr(nodes.inputs, check)()
    assert not nodes.sources['event2'].grabbed


def test_another_mouse_behind_the_same_node_is_never_grabbed(nodes):
    nodes.sources['event1'].info.product = 0xB4
    with pytest.raises(DeviceUnavailable, match='Input identity changed'):  # The mouse moved: it is looked for again.
        nodes.inputs.open()
    assert not nodes.sources['event1'].grabbed


def test_another_raw_device_behind_the_same_node_is_refused(nodes):
    nodes.identity['value'] = (3, 0x1532, 0xB4)
    with pytest.raises(DeviceUnavailable, match='Raw input identity changed'):
        nodes.inputs.open()


def test_a_mouse_another_remapper_owns_says_so_and_a_missing_one_can_be_retried(nodes):
    nodes.sources['event1'].trouble['grab'] = OSError(errno.EBUSY, 'busy')
    with pytest.raises(ProtocolError, match='Another application owns a mouse interface'):
        nodes.inputs.open()
    nodes.inputs.close()
    nodes.sources['event1'].trouble['grab'] = OSError(errno.ENODEV, 'gone')
    with pytest.raises(DeviceUnavailable, match='transport unavailable'):
        nodes.inputs.open()
    nodes.inputs.close()
    nodes.sources['event1'].trouble['grab'] = PermissionError(errno.EACCES, 'denied')
    with pytest.raises(PermissionError):  # Not a disconnect: retrying would hide it.
        nodes.inputs.open()


def test_half_enumerated_and_doubled_interfaces_are_told_apart(nodes):
    missing = nodes.interfaces.pop(1)
    with pytest.raises(DeviceUnavailable, match='incomplete'):
        nodes.inputs.open()
    nodes.inputs.close()
    nodes.interfaces += [missing, missing]
    with pytest.raises(ProtocolError, match='ambiguous'):
        nodes.inputs.open()


def test_one_node_that_fails_to_close_does_not_keep_the_others_open(nodes):
    nodes.inputs.open()
    lost = next(iter(nodes.inputs.fds))
    os.close(lost)
    nodes.sources['event1'].trouble['close'] = OSError(errno.ENODEV, 'gone')
    failures = nodes.inputs.close()
    assert [(what, error.errno) for what, error in failures] == [
        ('Input close failed', errno.EBADF), ('Input release failed', errno.ENODEV)]
    assert nodes.sources['event2'].closed and not nodes.inputs.fds


# ---- The settings node ----------------------------------------------------------------------

@pytest.fixture
def hidraw(tmp_path, monkeypatch):
    """Let the transport open an ordinary file as /dev/hidraw7, with a sysfs tree to check it against."""
    node = tmp_path / 'node'
    node.touch()
    usb = tmp_path / 'sys/usb/1-2'
    interface = usb / '1-2:1.3'
    device = interface / '0003:1532:00E8.0007'
    device.mkdir(parents=True)
    (interface / 'bInterfaceNumber').write_text('03\n')
    real_open = os.open
    answers: dict[str, Any] = {'info': (3, 0x1532, V3), 'locked': False}
    monkeypatch.setattr(hid.os, 'open', lambda path, flags: real_open(node, flags))

    def ioctl(_fd, _request, buffer, _mutate):
        struct.pack_into('IHH', buffer, 0, *answers['info'])
        return 0

    def flock(_fd, _flags):
        if answers['locked']:
            raise BlockingIOError(errno.EAGAIN, 'locked')
    monkeypatch.setattr(hid.fcntl, 'ioctl', ioctl)
    monkeypatch.setattr(hid.fcntl, 'flock', flock)
    status = os.stat(node)
    link = tmp_path / f'char/{os.major(status.st_rdev)}:{os.minor(status.st_rdev)}'
    link.mkdir(parents=True)
    (link / 'device').symlink_to(device)
    real_path = Path
    monkeypatch.setattr(hid, 'Path', lambda value: tmp_path / 'char' if value == '/sys/dev/char' else real_path(value))
    return SimpleNamespace(usb=usb, interface=interface, link=link, answers=answers)


def opened(hidraw, **expected):
    return hid.ReadOnlyHID('/dev/hidraw7', V3, **{'expected_usb_path': str(hidraw.usb), 'expected_interface': '03', **expected})


def test_the_settings_node_must_be_the_expected_mouse_port_and_interface(hidraw, tmp_path):
    before = open_files()
    with opened(hidraw) as transport:
        assert transport.fd is not None
    other = tmp_path / 'sys/usb/1-9'
    other.mkdir()
    for expected, message in (
            ({'expected_usb_path': str(other)}, 'USB route changed'),
            ({'expected_usb_path': str(tmp_path / 'unplugged')}, 'transport unavailable'),
            ({'expected_interface': '00'}, 'interface changed')):
        with pytest.raises(DeviceUnavailable, match=message), opened(hidraw, **expected):
            pytest.fail('Opened the wrong device')
    (hidraw.link / 'device').unlink()
    with pytest.raises(DeviceUnavailable), opened(hidraw):
        pytest.fail('Opened a device that is gone')
    assert open_files() == before  # Every refusal closed its node.


@pytest.mark.parametrize('gone', ['before', 'after'])
def test_a_mouse_unplugged_while_its_interface_is_checked_is_waited_for(hidraw, monkeypatch, gone):
    """Not taken for another device, which would give it up."""
    number, look = hidraw.interface / 'bInterfaceNumber', Path.is_file

    def looked(path):
        if path == number and gone == 'before':
            number.unlink()
        found = look(path)
        if path == number and gone == 'after':
            number.unlink()
        return found
    monkeypatch.setattr(Path, 'is_file', looked)
    before = open_files()
    with pytest.raises(DeviceUnavailable) as failed, opened(hidraw):
        pytest.fail('Opened a device that is gone')
    assert retryable_session_error(failed.value) and open_files() == before


def test_a_changed_identity_or_a_busy_transport_is_refused_before_any_command(hidraw):
    hidraw.answers['info'] = (3, 0x1532, 0xB4)
    with pytest.raises(ProtocolError, match='identity changed'), opened(hidraw):
        pytest.fail('Opened another product')
    hidraw.answers.update(info=(3, 0x1532, V3), locked=True)
    with pytest.raises(hid.TransportBusy, match='busy with another Gillete operation'), opened(hidraw):
        pytest.fail('Shared a locked transport')


@pytest.mark.parametrize('path, product', [('/dev/hidraw7', 0xFF), ('/tmp/hidraw7', V3), ('/dev/sda', V3),
                                           ('/dev/../dev/hidraw7', V3)])
def test_only_a_discovered_hidraw_node_of_a_supported_mouse_is_opened(monkeypatch, path, product):
    monkeypatch.setattr(hid.os, 'open', lambda *_: pytest.fail('Opened it'))
    with pytest.raises(ProtocolError), hid.ReadOnlyHID(path, product):
        pass


def test_requests_outside_the_stored_binding_range_never_reach_the_mouse(monkeypatch):
    transport = hid.BindingHID('/dev/hidraw7', 0xB4)
    monkeypatch.setattr(transport, '_exchange', lambda _command: pytest.fail('Sent it'))
    for bank, control, layer, function in ((2, 1, 0, bytes(7)), (0, 1, 0, bytes(7)), (1, 0, 0, bytes(7)),
                                           (1, 256, 0, bytes(7)), (1, 1, 2, bytes(7)), (1, 1, 0, bytes(6))):
        with pytest.raises(ProtocolError, match='Invalid stored binding request'):
            transport.write_binding(bank, control, layer, function)
    for bank, control, layer in ((2, 1, 0), (-1, 1, 0), (0, 0, 0), (0, 1, 2)):
        with pytest.raises(ProtocolError, match='Invalid binding read'):
            transport.read_binding(bank, control, layer)


@pytest.mark.parametrize('raw', [bytes(22), b'0' * 22, b'\xff\xfe' + bytes(20)])
def test_a_mouse_without_a_usable_serial_is_not_programmed(monkeypatch, raw):
    transport = hid.BindingHID('/dev/hidraw7', V3)
    monkeypatch.setattr(transport, 'execute', lambda _command: raw)
    with pytest.raises(ProtocolError, match='unique hardware serial'):
        transport.device_serial()
    with pytest.raises(ProtocolError, match='requires normal mode'):
        monkeypatch.setattr(transport, 'execute', lambda _command: b'\3\0')
        transport.require_normal_mode()
