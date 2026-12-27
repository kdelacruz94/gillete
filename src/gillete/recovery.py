"""Restore a mouse from any recovery journal Gillete writes.

The one place that knows every journal kind. It sits above the modules that
write them, so none of those needs to know about the others.
"""

from pathlib import Path

from .device_controls import ButtonSetting
from .devices import Device
from .driver_mode import ModeLease
from .durable import read_journal
from . import hardware
from .hardware_extras import ExtrasTransaction
from .memory_access import require_idle
from .mouse_snapshot import inventory
from .native_profile_review import restore_review
from .onboard import Programmer
from .power_controls import PowerTransaction
from .protocol import ProtocolError
from .settings import SettingsTransaction
from .wired_backend import restore_mode


def restore(device: Device, journal: Path, dependencies=None) -> dict:
    """Restore any supported journal; `dependencies` are a parent's validated
    macro fingerprints for a plain binding journal that carries none."""
    document = read_journal(journal)
    require_idle(device.model)  # As in hardware.apply.
    if device.product_id == 0xE7:
        return restore_mode(device, journal)
    if document.get('kind') == 'native-macro-profile-transaction':
        return restore_review(device, journal)
    with hardware.transport(device) as io:
        serial = io.device_serial()
        if document.get("product") != io.product or document.get("serial") != serial:
            raise ProtocolError("This recovery journal belongs to a different mouse")
        if document.get("kind") == "driver-mode":
            lease = ModeLease(io, journal)
            lease.restore()
            assert lease.document is not None
            return lease.document
        if document.get('kind') == 'device-setting':
            return ButtonSetting.recorded(io, journal, serial, document).restore(document)
        if document.get('kind') == 'device-settings':
            return SettingsTransaction(io, journal, serial, document.get('active_profile')).restore(document)
        if document.get('kind') == 'device-power':
            return PowerTransaction(io, journal, serial).restore(document)
        if document.get('kind') == 'device-extras':
            return ExtrasTransaction(io, journal, serial).restore(document)
        if document.get("kind") is not None:
            raise ProtocolError("Unknown recovery journal kind")
        return Programmer(io, journal, serial, inventory(io)).restore(dependencies)
