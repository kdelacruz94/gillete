"""One mouse's stored bindings and settings as read, and the getters that read them."""

from dataclasses import dataclass, field

from .bindings import Location
from .compile_onboard import CONTROL_IDS, OnboardPlan, compile_profile
from .model import Profile
from .protocol import Command, ProtocolError
from .stored_native import load_bodies


def profile_slots(io) -> tuple[tuple[int, ...], int]:
    count = io.execute(Command(5, 0x80, b""))[0]
    raw = io.execute(Command(5, 0x81, b""))
    maximum, identifiers = raw[0], tuple(v for v in raw[1:] if v)
    if (not 1 <= maximum <= (1 if io.product == 0xB4 else 5)
            or not 1 <= count <= maximum or len(identifiers) != count
            or len(set(identifiers)) != count or any(v > maximum for v in identifiers)):
        raise ProtocolError("Inconsistent assigned-profile inventory")
    # The single-slot V2 rejects the active-profile getter. It reports one
    # assigned slot, 1; no selectable alternative is implied.
    active = 1 if io.product == 0xB4 and identifiers == (1,) else io.execute(Command(5, 0x84, b""))[0]
    if active not in identifiers:
        raise ProtocolError("Active profile is absent from the assigned inventory")
    return identifiers, active


def inventory(io) -> set[int]:
    first = io.execute(Command(2, 0x84, bytes(22)))
    count = first[0]
    if not 1 <= count <= 79:
        raise ProtocolError("Invalid button inventory size")
    raw = first if len(first) == count + 1 else io.execute(Command(2, 0x84, bytes(count + 1)))
    ids = set(raw[1:])
    if raw[0] != count or len(ids) != count or 0 in ids:
        raise ProtocolError("Inconsistent button inventory")
    return ids


@dataclass
class Snapshot:
    product: int
    model: str
    serial: str
    bank: int
    assigned: tuple[int, ...]
    active: int
    controls: set[int]
    records: dict[Location, bytes]
    settings: dict[str, str]
    metadata: dict[str, str] = field(default_factory=dict)
    native_macros: dict[int, str] = field(default_factory=dict)
    # Why something above is missing although the mouse may have it: the answer did not arrive. Not stored.
    unread: str = ''

    @property
    def baseline(self):
        return {w: raw[3:] for w, raw in self.records.items()}

    def plan(self, profile: Profile) -> OnboardPlan:
        return compile_profile(profile, self.model, self.bank, self.baseline)


def snapshot_document(snapshot):
    return {'product': snapshot.product, 'model': snapshot.model, 'serial': snapshot.serial,
            'bank': snapshot.bank, 'assigned': list(snapshot.assigned), 'active': snapshot.active,
            'controls': sorted(snapshot.controls), 'settings': snapshot.settings, 'metadata': snapshot.metadata,
            'records': [{**where.json(), 'raw': raw.hex()} for where, raw in sorted(snapshot.records.items())],
            **({'native_macros': {str(i): raw for i, raw in snapshot.native_macros.items()}}
               if snapshot.native_macros else {})}


def load_snapshot(document):
    return Snapshot(document['product'], document['model'], document['serial'], document['bank'],
                    tuple(document['assigned']), document['active'], set(document['controls']),
                    {Location(r['bank'], r['control'], r['layer']): bytes.fromhex(r['raw']) for r in document['records']},
                    document['settings'], document.get('metadata', {}),
                    load_bodies(document.get('native_macros', {})))


def read_records(io, model, bank):
    records = {}
    for layer in (0, 1):
        for control in CONTROL_IDS[model].values():
            where = Location(bank, control, layer)
            raw = io.read_binding_record(bank, control, layer)
            if len(raw) != 10 or raw[:2] != bytes((bank, control)) or raw[2] not in (0, 1):
                raise ProtocolError("Unknown binding response; snapshot aborted")
            records[where] = raw
    return records
