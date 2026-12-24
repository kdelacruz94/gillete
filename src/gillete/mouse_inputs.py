"""The kernel nodes one mouse sends its input on: opened, checked, grabbed and closed together."""

import errno
import fcntl
import os
import struct

from evdev import InputDevice

from .hid import device_io
from .protocol import DeviceUnavailable, ProtocolError
from .session_errors import held_buttons_error


RAZER = 0x1532
HIDIOCGRAWINFO = 0x80084803
RAW_INTERFACES = ('00', '01', '02')


class MouseInputs:
    def __init__(self, device):
        self.device = device
        self.fds: dict[int, str] = {}  # Raw report descriptors by USB interface number.
        self.evdev: list[InputDevice] = []

    def check_released(self):
        """Before any radio exchange: a held button fails the start at once.

        open checks again at the grab. Checking first keeps a retry that waits
        for a release from re-reading the mouse and reinstalling the virtual
        keyboard each time.
        """
        for node in self.device.interfaces:
            if node['kind'] != 'input':
                continue
            with device_io():
                source = InputDevice(node['path'])
            try:
                with device_io():
                    held = source.active_keys()
            finally:
                source.close()
            if held:
                raise held_buttons_error(held)

    def open(self):
        for node in self.device.interfaces:
            if node['kind'] == 'input':
                self.grab(node['path'])
            elif node['kind'] == 'hidraw' and node['number'] in RAW_INTERFACES:
                self.open_raw(node['path'], node['number'])
        if len(self.fds) > 3 or len(set(self.fds.values())) != len(self.fds):
            raise ProtocolError('Mouse input interfaces are ambiguous')
        if set(self.fds.values()) != set(RAW_INTERFACES) or not self.evdev:
            raise DeviceUnavailable('Mouse input interfaces are incomplete; waiting for enumeration')

    def grab(self, path):
        with device_io():
            source = InputDevice(path)
        self.evdev.append(source)
        if source.info.vendor != RAZER or source.info.product != self.device.product_id:
            raise DeviceUnavailable('Input identity changed while it was opened; looking for the mouse again')
        with device_io():
            held = source.active_keys()
        if held:
            raise held_buttons_error(held)
        try:
            with device_io():
                source.grab()
        except OSError as error:
            if error.errno == errno.EBUSY:
                raise ProtocolError('Another application owns a mouse interface; suspend its remapping first') from error
            raise

    def open_raw(self, path, number):
        with device_io():
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
        self.fds[fd] = number
        info = bytearray(8)
        with device_io():
            fcntl.ioctl(fd, HIDIOCGRAWINFO, info, True)
        if struct.unpack('IHH', info) != (3, RAZER, self.device.product_id):
            raise DeviceUnavailable('Raw input identity changed while it was opened; looking for the mouse again')

    def held_keys(self) -> set[int]:
        held = set()
        for source in self.evdev:
            with device_io():
                held.update(source.active_keys())
        return held

    def close(self) -> list[tuple[str, OSError]]:
        """Close everything, which also releases the grabs; returns what failed."""
        failures = []
        for fd in self.fds:
            try:
                os.close(fd)
            except OSError as error:
                failures.append(('Input close failed', error))
        for source in self.evdev:
            try:
                source.close()
            except OSError as error:
                failures.append(('Input release failed', error))
        self.fds.clear()
        self.evdev.clear()
        return failures
