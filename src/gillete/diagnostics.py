"""Device readiness and validation evidence without opening any device node.

Permission bits and service reports are observations, not a trial input grab.
Historical feature tests never certify a newly connected unit or its mappings.
"""

from dataclasses import dataclass
from pathlib import Path

from .hid import READ_CONFIG_INTERFACE


@dataclass(frozen=True)
class Finding:
    name: str
    status: str
    detail: str


def transport_identity(device):
    """A session's route, excluding its hardware serial and active window."""
    return {'product': device.product_id, 'usb_path': device.usb_path, 'transport': device.transport}


def device_key(device):
    return device.product_id, device.usb_path


def label(device):
    return f'{device.name} — {device.transport} — USB {Path(device.usb_path).name}'


def access(nodes, *, write=False):
    names = ('readable', 'writable') if write else ('readable',)
    if any(node.get(name) is False for node in nodes for name in names):
        return 'Access missing'
    if any(node.get(name) is not True for node in nodes for name in names):
        return 'Unknown'
    return 'Accessible'


def findings(device, devices, *, uinput_access=None, service=None, service_error=''):
    rows = [Finding('Connection', 'Detected',
                    f'{device.name}; {device.transport}; USB 1532:{device.product_id:04x}; '
                    f'port {Path(device.usb_path).name}. Detection does not establish that a wireless mouse is awake.')]
    matches = [d for d in devices if d.model == device.model]
    rows.append(Finding('Transport selection', 'One connected' if len(matches) == 1 else 'Multiple connected',
                        'Only one transport for this model is listed.' if len(matches) == 1 else
                        'New software activations wait for exactly one transport for this model. '
                        'Disconnect the extra receiver/cable or mouse before enabling.'))
    config_interface = READ_CONFIG_INTERFACE.get(device.product_id)
    config_nodes = [n for n in device.interfaces if n['kind'] == 'hidraw' and n['number'] == config_interface]
    if config_interface is None:
        rows.append(Finding('Mouse configuration', 'Unavailable',
                            'This transport is not validated for ordinary mouse reads, saves or software activation. '
                            'A separate read-only wired diagnostic is available for development.'))
    elif len(config_nodes) != 1:
        rows.append(Finding('Mouse configuration', 'Missing' if not config_nodes else 'Ambiguous',
                            f'Expected one hidraw node on interface {config_interface}. Refresh after reconnecting.'))
    else:
        rows.append(Finding('Mouse configuration', access(config_nodes, write=True),
                            f"Interface {config_interface}: {config_nodes[0]['path']}. Read and write access are required "
                            'even for feature-query requests.'))
    raw = [n for n in device.interfaces if n['kind'] == 'hidraw' and n['number'] in ('00', '01', '02')]
    events = [n for n in device.interfaces if n['kind'] == 'input']
    numbers = [n['number'] for n in raw]
    if len(set(numbers)) != len(numbers):
        rows.append(Finding('Software input', 'Ambiguous', 'Multiple raw input nodes have the same interface number.'))
    elif set(numbers) != {'00', '01', '02'} or not events:
        rows.append(Finding('Software input', 'Incomplete',
                            'Raw input interfaces 00/01/02 and evdev input nodes must finish enumerating. Refresh after reconnecting.'))
    else:
        rows.append(Finding('Software input', access([*raw, *events]),
                            'Read access is required for the three raw input interfaces and all evdev nodes. '
                            'Readable nodes may still be owned by another remapper.'))
    rows.append(
        Finding(
            'Generated input',
            'Accessible' if uinput_access is True else 'Access missing' if uinput_access is False else 'Unknown',
            '/dev/uinput must be writable for software mappings. No virtual keyboard or mouse was created by this check.',
        )
    )
    missing_access = {row.name for row in rows if row.status == 'Access missing'}
    if missing_access:
        hints = []
        if 'Mouse configuration' in missing_access:
            hints.append('Use the scoped Gillete udev rule with an active desktop session, then refresh.')
        if 'Software input' in missing_access:
            hints.append('Add your user to the input group (for /dev/input/event*) and log back in.')
        if 'Generated input' in missing_access:
            hints.append('The udev rule of the Gillete package lets the input group write /dev/uinput: install it, '
                         'join that group and restart the computer.')
        hints.append('A disconnected node can also lose access. Run the editor as your normal user.')
        rows.append(Finding('Permission guidance', 'Action needed', ' '.join(hints)))

    if not service:
        rows.extend(
            (
                Finding(
                    'Background service',
                    'Not reachable' if service_error else 'Not checked',
                    service_error or 'No current service status is available.',
                ),
                Finding(
                    'Input ownership',
                    'Not tested',
                    'Diagnostics never attempts an exclusive input grab. Enable software control only '
                    'after suspending another remapper for this mouse.',
                ),
            )
        )
        return rows

    rows.append(
        Finding(
            'Desktop monitoring',
            'Ready'
            if service.get('focus_available')
            and not service.get('focus_pending')
            and service.get('suspend_monitor')
            and not service.get('suspended')
            else 'Waiting',
            'Focus and suspend monitoring are available.'
            if service.get('focus_available')
            and not service.get('focus_pending')
            and service.get('suspend_monitor')
            and not service.get('suspended')
            else 'Software activation waits for current focus details, focus and suspend monitoring and an awake desktop. '
            + (service.get('focus_error') or ''),
        )
    )
    state = service.get('devices', {}).get(device.model, {})
    route = state.get('transport')
    same = route is not None and (route.get('product'), route.get('usb_path')) == device_key(device)
    other = route is not None and not same
    if same:
        phase = 'Stopping' if not state.get('requested') else 'Active' if state.get('active') else 'Starting'
        ownership = ('Held by Gillete' if state.get('active') else 'Session changing')
        detail = 'The service reports this exact USB transport. Use Software control to disable it before direct mouse-memory operations.'
    elif other:
        phase, ownership = 'Other transport', 'Not tested here'
        detail = (f"The service reports USB 1532:{route['product']:04x} on port {Path(route['usb_path']).name}; "
                  'this selected transport is not its session.')
    elif state.get('active'):
        phase, ownership = 'Active for model', 'Exact transport unknown'
        detail = 'The running service did not report its USB route. Restart it before relying on transport-specific ownership information.'
    elif state.get('requested'):
        retry = state.get('retry_in_ms', 0)
        phase, ownership = ('Retry when the mouse is used' if state.get('retry_on_input') else
                            f'Retry in {(retry + 999) // 1000}s' if retry else 'Waiting to start'), 'Not tested'
        detail = 'Software control is requested; the service has not reported an active transport.'
    else:
        phase, ownership = 'Disabled', 'Not tested'
        detail = 'Software control is disabled for this model. Other remappers may still own its input nodes.'
    rows.append(Finding('Software session', phase, detail))
    rows.append(Finding('Input ownership', ownership,
                        'Based on the existing service report; no ownership probe was performed. '
                        'Permission checks alone cannot identify an exclusive grab by another application.'))
    if state.get('error'):
        rows.append(Finding('Last service error for this model', 'Reported', state['error']))
    if same and state.get('action_error'):
        rows.append(Finding('Action error', 'Reported', state['action_error']))
    if service.get('configuration_error'):
        rows.append(Finding('Profile configuration', 'Error', service['configuration_error']))
    rows.append(Finding('Emergency shortcut', 'Installed' if service.get('emergency_shortcut') else 'Not installed',
                        service.get('emergency_shortcut') or service.get('emergency_error') or
                        ('The service checks ' + service.get('emergency_shortcut_configured', 'the configured shortcut')
                         + ' before enabling a mouse.')))
    return rows


def feature_validation(product):
    """What was tried on the two development mice. It says nothing about the mouse that is connected now."""
    if product not in (0xB4, 0xE8):
        return [
            Finding('Remapping', 'Live test passed',
                    'All 25 controls in both layers, 50 pairs, with the saved state unchanged afterwards. It needs '
                    'firmware 1.1 and the hid-generic driver.'),
            Finding('Reading settings and saved mappings', 'Live reads passed',
                    'Firmware, inventory, mappings and settings read the same twice.'),
            Finding('Changing settings', 'Not offered', 'No setting was ever written over the cable.'),
            Finding('Saving to the mouse', 'Not offered',
                    'One saved key worked and was restored. After a cable cycle it read back, but the key press was '
                    'never seen, so saving over the cable stays off.')]
    v2 = product == 0xB4
    count = 21 if v2 else 25
    return [
        Finding('Remapping', 'Live test passed',
                f'All {count} controls in both layers, {count * 2} pairs, with real presses and the keys that arrived. '
                'In daily use since 28 November 2026.'),
        Finding('Profiles, macros and HyperShift', 'In daily use',
                'Program profiles, pins, held HyperShift, macros, repeats that stop on a focus change, the emergency '
                'stop and startup at login were each tried in November 2026.'),
        Finding('Sleep, suspend and reconnecting', 'Partly tried',
                'Suspending the computer was tried in November 2026. What brings the buttons back after the mouse '
                'itself slept, and what holds a suspend until the mouse is released, changed since and has only run '
                'with simulated mice.'),
        Finding('DPI and polling rate', 'Partly tried',
                'Every change is read back from the mouse, so one that did not take is reported. '
                + ('Whether the DPI comes back after switching the V2 off and on is not confirmed.' if v2 else
                   '1200 DPI survived switching the V3 off and on and a receiver replug.')),
        Finding('Power and sensor settings' if v2 else 'Power, lighting, wheel and sensor settings', 'Partly tried',
                'Every change is read back from the mouse, so one that did not take is reported. What each value does '
                'to the battery or the sensor was not measured.'),
        Finding('Saved mappings', 'Partly tried',
                'Keys saved on side 12 survived switching the mouse off and on. Other kinds of assignment and a '
                'receiver replug were not tried.'),
        Finding('Macros saved on the mouse', 'Not offered' if v2 else 'Partly tried',
                'Synapse does not store macros on this mouse either. Use software macros.' if v2 else
                'Key sequences played once and counted single keys worked with firmware 1.1, also after switching the '
                'mouse off and on. Held, toggled and repeated macros on the mouse were not tried and are not offered. '
                'Deleting unused ones was only simulated.'),
        Finding('Onboard slots', 'One slot' if v2 else 'Read only',
                'This mouse stores one set of assignments.' if v2 else
                'The assigned slots can be read. Setting up another slot, or switching slots from here, is not offered.'),
        Finding('Polling above 1000 Hz', 'Not offered', 'It was not tried on this mouse.'),
    ]
