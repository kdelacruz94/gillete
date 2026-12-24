"""What native macro saves need beyond `mouse_state`: the macro commands, and every button
of every slot, so that no macro still in use somewhere is taken for a free one."""

from . import mouse_state
from .bindings import MACRO_FAMILIES, Location
from .hid import BindingHID
from .macro_reads import validate_request
from .protocol import ProtocolError


class MacroHID(BindingHID):
    """The settings node with the macro commands."""

    @classmethod
    def over(cls, selected):
        """The node hardware.transport found, with its check that this is still that USB port."""
        return cls(selected.path, selected.product, expected_usb_path=selected.expected_usb_path,
                   expected_interface=selected.expected_interface)

    def execute(self, command):
        if command.category == 6:
            validate_request(command)
            return self._exchange(command)
        return super().execute(command)


def snapshot(io):
    """`mouse_state.capture`, plus every button of every slot, assigned or not."""
    state = mouse_state.capture(io)
    if state['product'] != 0xE8 or state['assigned'] != [1] or state['active'] != 1:
        raise ProtocolError('Native macros need the V3 on its receiver, with only slot 1 in use')
    # Include even unassigned banks and unknown controls when checking references.
    state['all_records'] = [{**Location(bank, control, layer).json(),
                             'raw': io.read_binding_record(bank, control, layer).hex()}
                            for bank in range(6) for control in state['controls'] for layer in (0, 1)]
    validate_snapshot(state)
    mouse_state.guard(io, state)
    return state


def validate_snapshot(state):
    mouse_state.validate_state(state)
    if state['product'] != 0xE8 or state['assigned'] != [1] or state['active'] != 1:
        raise ProtocolError('Native macros need the V3 on its receiver, with only slot 1 in use')
    wanted = {(b, c, l) for b in range(6) for c in state['controls'] for l in (0, 1)}
    seen = {}
    try:
        for entry in state['all_records']:
            key = tuple(entry[n] for n in ('bank', 'control', 'layer'))
            raw = bytes.fromhex(entry['raw'])
            if (any(type(v) is not int for v in key) or key not in wanted or key in seen
                    or len(raw) != 10 or raw[:2] != bytes(key[:2]) or raw[2] not in (0, 1)):
                raise ValueError('Invalid complete binding record')
            seen[key] = raw.hex()
        if set(seen) != wanted or any(seen[tuple(e[n] for n in ('bank', 'control', 'layer'))] != e['raw']
                                     for e in state['records']):
            raise ValueError('Incomplete or inconsistent binding snapshot')
    except (KeyError, TypeError, ValueError) as error:
        raise ProtocolError('Invalid macro snapshot') from error


def normalized(state):
    """The part of a snapshot that must be equal for two of them to count as the same."""
    result = mouse_state.stable_state(state)
    result['all_records'] = sorted((r['bank'], r['control'], r['layer'], r['raw'][6:])
                                   for r in state['all_records'])
    return result


def references(state, identifier):
    """Whether any stored button plays this macro."""
    for entry in state['all_records']:
        function = bytes.fromhex(entry['raw'])[3:]
        if function[0] in MACRO_FAMILIES and int.from_bytes(function[2:4], 'big') == identifier:
            return True
    return False
