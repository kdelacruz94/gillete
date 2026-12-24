"""A complete copy of what a mouse stores, and the checks that nothing else changed since.

Native macro saves and undos (`native_state` adds what those need) compare with it
before and after they write. So do the hands-on probes in `lab`.
"""

from copy import deepcopy

from .compile_onboard import CONTROL_IDS
from .devices import PRODUCTS
from .mouse_snapshot import inventory, profile_slots, read_records
from .protocol import Command, ProtocolError
from .settings import SPECS, decode_dpi, query, validate_value


RECEIVERS = (0xB4, 0xE8)


def selector_zero(raw, product):
    if len(raw) != 7 or raw[0] != 0:
        raise ProtocolError('DPI query did not echo selector zero')
    return decode_dpi(b'\1' + raw[1:], product)


def zero_query():
    return Command(4, 0x85, bytes(7))


def saved_values(io):
    return {name: io.execute(query(name)).hex() for name in SPECS}


def guard(io, before):
    """Refuse to go on if this is no longer the same mouse, in normal mode, with the same slots."""
    if io.product != before['product'] or io.device_serial() != before['serial']:
        raise ProtocolError('This belongs to a different mouse')
    io.require_normal_mode()
    if io.execute(Command(0, 0x81, bytes(2))).hex() != before['firmware']:
        raise ProtocolError('The mouse has another firmware than when this was prepared')
    assigned, active = profile_slots(io)
    if list(assigned) != before['assigned'] or active != before['active']:
        raise ProtocolError('The onboard profiles or the selected one changed meanwhile')


def capture(io):
    """Read everything: identity, slots, every known button in every assigned slot, and the settings."""
    if io.product not in RECEIVERS:
        raise ProtocolError('This needs the mouse on its receiver')
    model = PRODUCTS[io.product][0]
    io.require_normal_mode()
    serial = io.device_serial()
    firmware = io.execute(Command(0, 0x81, bytes(2))).hex()
    assigned, active = profile_slots(io)
    controls = inventory(io)
    if not set(CONTROL_IDS[model].values()) <= controls:
        raise ProtocolError('Mouse control inventory does not match this layout')
    records = {}
    for bank in (0, *assigned):
        records.update(read_records(io, model, bank))
    before = {'product': io.product, 'serial': serial, 'firmware': firmware,
              'assigned': list(assigned), 'active': active, 'controls': sorted(controls),
              'records': [{**where.json(), 'raw': raw.hex()} for where, raw in sorted(records.items())],
              'settings': saved_values(io), 'selector_zero': io.execute(zero_query()).hex()}
    validate_state(before)
    guard(io, before)
    return before


def validate_state(state):
    """Validate recovery bytes and identity before admitting any setter."""
    try:
        product = state['product']
        if type(product) is not int or product not in RECEIVERS:
            raise ValueError('Unsupported receiver')
        serial = state['serial']
        if (not isinstance(serial, str) or not 1 <= len(serial) <= 22
                or set(serial) == {'0'} or any(not 32 <= ord(c) < 127 for c in serial)):
            raise ValueError('Invalid hardware identity')
        if len(bytes.fromhex(state['firmware'])) != 2:
            raise ValueError('Invalid firmware version')
        assigned, active = state['assigned'], state['active']
        maximum = 1 if product == 0xB4 else 5
        if (not isinstance(assigned, list) or not 1 <= len(assigned) <= maximum
                or any(type(v) is not int or not 1 <= v <= maximum for v in assigned)
                or len(set(assigned)) != len(assigned) or type(active) is not int or active not in assigned):
            raise ValueError('Invalid assigned profiles')
        expected = set(CONTROL_IDS[PRODUCTS[product][0]].values())
        controls = state['controls']
        if (not isinstance(controls, list) or not 1 <= len(controls) <= 79
                or any(type(v) is not int or not 1 <= v <= 255 for v in controls)
                or len(set(controls)) != len(controls) or not expected <= set(controls)):
            raise ValueError('Invalid control inventory')
        wanted = {(bank, control, layer) for bank in (0, *assigned) for control in expected for layer in (0, 1)}
        records = state['records']
        if not isinstance(records, list) or len(records) != len(wanted):
            raise ValueError('Incomplete original bindings')
        found = set()
        for record in records:
            where = tuple(record[name] for name in ('bank', 'control', 'layer'))
            raw = bytes.fromhex(record['raw'])
            if (any(type(v) is not int for v in where) or where not in wanted or where in found
                    or len(raw) != 10 or raw[:2] != bytes(where[:2]) or raw[2] not in (0, 1)):
                raise ValueError('Invalid original binding')
            found.add(where)
        if set(state['settings']) != set(SPECS):
            raise ValueError('Incomplete original settings')
        for name, value in state['settings'].items():
            validate_value(name, bytes.fromhex(value), product)
        selector_zero(bytes.fromhex(state['selector_zero']), product)
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise ProtocolError('Invalid saved mouse state: ' + str(error)) from error


def stable_state(state, *, include_zero=True):
    """The part of a captured state that must be equal for two of them to count as the same."""
    result = deepcopy(state)
    # Reply byte 2 is metadata, not part of a saved button function. Retain it
    # in evidence, but do not confuse a changed reply flag with a new mapping.
    result['records'] = sorted((r['bank'], r['control'], r['layer'], r['raw'][6:]) for r in result['records'])
    if not include_zero:
        result.pop('selector_zero')
    return result
