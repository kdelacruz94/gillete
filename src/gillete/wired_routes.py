"""The V3 on its cable: which node is which, and the only reads allowed on it."""

import hashlib
from pathlib import Path

from .compile_onboard import CONTROL_IDS
from .descriptors import report_sizes
from .hid import ReadOnlyHID
from .model import MODELS
from .protocol import Command, DeviceUnavailable, ProtocolError
from .recorded_reads import RecordedReads
from .settings import SPECS, validate_value


PRODUCT = 0xE7
LAYOUTS = {
    '00': {'input': {'0': 8}, 'output': {}, 'feature': {}},
    '01': {'input': {str(i): 16 for i in range(1, 6)}, 'output': {}, 'feature': {}},
    '02': {'input': {'0': 8}, 'output': {'0': 1}, 'feature': {}},
    '03': {'input': {}, 'output': {}, 'feature': {'0': 90}},
}
BOOTSTRAP = {'firmware': Command(0, 0x81, bytes(4)),
             'mode': Command(0, 0x84, bytes(2)), 'polling': Command(0, 0x85, bytes(1))}


class RouteIdentityChanged(ProtocolError):
    """A topology/identity change means another device, not a failed read."""


def validate_query(command):
    pair, data = (command.category, command.operation), command.payload
    allowed = {**{(c.category, c.operation): c.payload for c in BOOTSTRAP.values()},
               (0, 0x82): bytes(22), (7, 0x80): bytes(2), (4, 0x85): b'\1' + bytes(6),
               (4, 0x86): b'\1' + bytes(37),
               **{(5, op): b'' for op in (0x80, 0x81, 0x84)}}
    valid = pair in allowed and data == allowed[pair]
    if pair == (2, 0x84):
        valid = 2 <= len(data) <= 80 and not any(data)
    if pair == (2, 0x8C):
        valid = (len(data) == 10 and data[0] <= 5 and data[1] in CONTROL_IDS[MODELS[1]].values()
                 and data[2] in (0, 1) and not any(data[3:]))
    if not valid or command.transaction != 0x1F:
        raise ProtocolError('Only the known read requests are allowed over the cable')


class WiredQueryHID(ReadOnlyHID):
    def __init__(self, path):
        super().__init__(path, PRODUCT)

    def __enter__(self):
        try:
            return super().__enter__()
        except DeviceUnavailable:
            raise
        except ProtocolError as error:
            raise RouteIdentityChanged(str(error)) from error

    def execute(self, command):
        validate_query(command)
        return super().execute(command)


def descriptors(device, sysfs=Path('/sys')):
    """Resolve every HID through the selected USB ancestor, not listing order."""
    if device.product_id != PRODUCT:
        raise ProtocolError('Descriptor capture requires the V3 wired product')
    usb = Path(device.usb_path).resolve(strict=True)
    if ((usb / 'idVendor').read_text().strip(), (usb / 'idProduct').read_text().strip()) != ('1532', '00e7'):
        raise ProtocolError('Wired USB identity changed during discovery')
    address = {name: (usb / name).read_text().strip() for name in ('busnum', 'devnum')}
    if any(not value.isdecimal() or int(value) < 1 for value in address.values()):
        raise ProtocolError('Missing wired USB enumeration identity')
    found = {}
    for node in device.interfaces:
        if node['kind'] != 'hidraw':
            continue
        path = Path(node['path'])
        if path.parent != Path('/dev') or not path.name.startswith('hidraw'):
            raise ProtocolError('Unexpected raw HID node path')
        hid = (sysfs / 'class/hidraw' / path.name / 'device').resolve(strict=True)
        if not hid.is_relative_to(usb):
            raise ProtocolError('HID node moved to another USB device')
        interface = next((p for p in (hid, *hid.parents) if (p / 'bInterfaceNumber').is_file()), None)
        if interface is None or not interface.is_relative_to(usb):
            raise ProtocolError('Missing wired USB interface identity')
        number = (interface / 'bInterfaceNumber').read_text().strip()
        if number != node['number'] or number not in LAYOUTS or number in found:
            raise ProtocolError('Wired HID interfaces are changed, missing or ambiguous')
        with (hid / 'report_descriptor').open('rb') as handle:
            raw = handle.read(4097)
        sizes = report_sizes(raw)
        def driver(owner):
            link = owner / 'driver'
            return link.resolve().name if link.is_symlink() else None
        found[number] = {'node': str(path), 'hid_device': str(hid), 'usb_address': address,
                         'hid_driver': driver(hid), 'usb_driver': driver(interface),
                         'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest(),
                         'raw': raw.hex(), 'reports': sizes, 'matches_reference_sizes': sizes == LAYOUTS[number]}
    if set(found) != set(LAYOUTS):
        raise ProtocolError('Expected one wired HID for each interface 00/01/02/03')
    return dict(sorted(found.items()))


class WiredReads(RecordedReads):
    """Reads the state of the V3 on its cable, and checks it against the 12-button layout."""

    def state(self, model):
        result = super().state(model)
        if not set(CONTROL_IDS[model].values()) <= set(result['controls']):
            raise ProtocolError('Wired control inventory does not include the 12-button layout')
        result['firmware'] = self.execute(BOOTSTRAP['firmware']).hex()
        for name in SPECS:
            validate_value(name, bytes.fromhex(result['settings'][name]), PRODUCT)
        return result
