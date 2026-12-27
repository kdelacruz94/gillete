"""User-requested onboard inspection, preview and journaled programming.

Opening the editor does not call this module. All operations rediscover the
physical transport and verify serial identity; a preview is never authority to
overwrite changes made later by another app.
"""

from pathlib import Path

from .battery import BATTERY_QUERY
from . import stored_native
from .compile_onboard import CONTROL_IDS
from .devices import Device, discover
from .hid import BindingHID, CONFIG_INTERFACE
from .model import Profile
from .mouse_snapshot import Snapshot, inventory, profile_slots, read_records
from .bindings import macro_references
from .durable import durable_json
from .memory_access import require_idle
from .onboard import Programmer
from .protocol import Command, DeviceUnavailable, ProtocolError, unanswered, unreachable_error
from .settings import SettingsDraft, SettingsTransaction, SPECS, plan as settings_plan, query as settings_query
from .wired_backend import inspect_device


def transport(device: Device) -> BindingHID:
    # Rediscovery avoids trusting a stale /dev/hidraw number after hotplug.
    matches = [d for d in discover() if d.usb_path == device.usb_path and d.product_id == device.product_id]
    if not matches:
        raise DeviceUnavailable("Mouse disconnected or moved; refresh connected devices")
    if len(matches) != 1:
        raise ProtocolError('Mouse transport identity is ambiguous')
    if device.product_id not in CONFIG_INTERFACE:
        raise ProtocolError("This transport's configuration interface still needs validation")
    nodes = [i for i in matches[0].interfaces if i["kind"] == "hidraw"
             and i["number"] == CONFIG_INTERFACE[device.product_id]]
    if not nodes:
        raise DeviceUnavailable('Mouse configuration interface is not available yet')
    if len(nodes) != 1:
        raise ProtocolError("Configuration interface is missing or ambiguous")
    return BindingHID(nodes[0]["path"], device.product_id, expected_usb_path=device.usb_path,
                      expected_interface=CONFIG_INTERFACE[device.product_id])


def read_optional(io, queries) -> tuple[dict[str, str], str]:
    """Values this mouse may not have, and why one is missing if it may have it after all."""
    values, unread = {}, ''
    for name, command in queries:
        try:
            values[name] = io.execute(command).hex()
        except (OSError, ProtocolError) as error:
            if unreachable_error(error):
                raise
            values[name + '_error'] = str(error)
            if unanswered(error):
                unread = str(error)
    return values, unread


def inspect(device: Device, bank: int | None = None) -> Snapshot:
    if device.product_id == 0xE7:
        return inspect_device(device, bank)
    with transport(device) as io:
        io.require_normal_mode()
        serial = io.device_serial()
        assigned, active = profile_slots(io)
        bank = active if bank is None else bank
        if bank not in assigned:
            raise ProtocolError("Only assigned onboard slots can be edited")
        controls = inventory(io)
        if not set(CONTROL_IDS[device.model].values()) <= controls:
            raise ProtocolError("The mouse inventory does not match this layout")
        records = read_records(io, device.model, bank)
        settings, unread = read_optional(io, [(name, settings_query(name)) for name in SPECS])
        metadata_queries = [('battery', BATTERY_QUERY), ('firmware', Command(0, 0x81, bytes(2)))]
        if device.product_id in (0xE7, 0xE8):
            metadata_queries.append(('wheel_mode', Command(2, 0xB0, b'\1\0')))
        metadata, also_unread = read_optional(io, metadata_queries)
        snapshot = Snapshot(io.product, device.model, serial, bank, assigned, active, controls, records, settings, metadata,
                            unread=unread or also_unread)
        try:
            snapshot.native_macros = stored_native.read(io, snapshot)
        except (OSError, ValueError) as error:
            # Missing bodies never become executable defaults. Explicit host
            # overrides remain possible even when this optional read fails.
            metadata['native_macro_error'] = str(error)
            if unanswered(error):
                snapshot.unread = str(error)
        return snapshot


def apply(device: Device, snapshot: Snapshot, profile: Profile, journal: Path) -> dict:
    if device.product_id == 0xE7:
        raise ProtocolError('Wired onboard assignment writes still need hardware validation')
    plan = snapshot.plan(profile)
    if not plan.writable:
        raise ProtocolError("Onboard save is blocked: " + "; ".join(plan.issues))
    require_idle(device.model)  # A session between two tries would go on with the bindings it read before.
    with transport(device) as io:
        io.require_normal_mode()
        if io.product != snapshot.product or io.device_serial() != snapshot.serial or device.model != snapshot.model:
            raise ProtocolError("The mouse differs from the preview")
        assigned, active = profile_slots(io)
        if (assigned, active) != (snapshot.assigned, snapshot.active):
            raise ProtocolError("Onboard profile selection changed; prepare a new preview")
        if inventory(io) != snapshot.controls or read_records(io, snapshot.model, snapshot.bank) != snapshot.records:
            raise ProtocolError("Mouse bindings changed after inspection; prepare a new preview")
        return Programmer(io, journal, snapshot.serial, snapshot.controls).apply(plan.targets)


def apply_settings(device: Device, snapshot: Snapshot, draft: SettingsDraft, journal: Path) -> dict:
    if device.product_id == 0xE7:
        raise ProtocolError('Wired DPI and polling writes still need hardware validation')
    proposed = settings_plan(snapshot, draft)
    if snapshot.bank != snapshot.active:
        raise ProtocolError('Inspect the active onboard slot before editing device settings')
    with transport(device) as io:
        if io.product != snapshot.product or device.model != snapshot.model:
            raise ProtocolError('The mouse differs from the settings preview')
        return SettingsTransaction(io, journal, snapshot.serial, snapshot.active).apply(proposed)


def backup(snapshot: Snapshot, path: Path):
    """Save both layers of the inspected slot, including undecoded functions."""
    if macro_references(raw[3:] for raw in snapshot.records.values()):
        raise ProtocolError('This slot references native macro data. Assignment-only backups cannot restore '
                            'that data; keep the full native profile recovery journal and exported Linux profile.')
    durable_json(path, {'version': 1, 'product': snapshot.product, 'serial': snapshot.serial,
                       'status': 'slot-backup', 'power_cycle_verified': False,
                       'entries': [{**where.json(), 'before': raw[3:].hex(), 'after': raw[3:].hex(),
                                    'reply_flag_before': raw[2]} for where, raw in sorted(snapshot.records.items())]})
