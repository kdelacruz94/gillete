"""What Status > Connection checks says about a mouse, its permissions and the service."""
from pathlib import Path

import pytest

from gillete import devices as discovery
from gillete.devices import Device, PRODUCTS
from gillete.diagnostics import feature_validation, findings, label, transport_identity
from gillete.profiles import ProfileStore
from gillete.service import Daemon
from session_helpers import FakeSession


def mouse(product=0xB4, port='/usb/1-2'):
    model, name, route = PRODUCTS[product]
    nodes = [{'kind': 'hidraw', 'number': f'{i:02}', 'path': f'/dev/hidraw{i}', 'readable': True, 'writable': True}
             for i in range(4 if product in (0xE7, 0xE8) else 3)]
    nodes.extend({'kind': 'input', 'number': f'{i:02}', 'path': f'/dev/input/event{i}', 'readable': True, 'writable': False}
                 for i in range(3))
    return Device(model, name, route, product, port, 'private-unit-serial', nodes)


def checks(device, **kwargs):
    return {row.name: row for row in findings(device, [device], **kwargs)}


def test_read_only_configuration_permission_is_not_mistaken_for_a_usable_feature_route():
    device = mouse()
    device.interfaces[0]['writable'] = False
    rows = checks(device, uinput_access=True)
    assert rows['Mouse configuration'].status == 'Access missing'
    assert rows['Software input'].status == 'Accessible'
    assert rows['Generated input'].status == 'Accessible'
    assert rows['Input ownership'].status == 'Not tested'
    assert 'Permission guidance' in rows
    assert 'private-unit-serial' not in str(rows) + label(device)


@pytest.mark.parametrize('problem,expected', [('missing-raw', 'Incomplete'), ('missing-events', 'Incomplete'),
                                          ('duplicate', 'Ambiguous'), ('permission', 'Access missing'), ('unknown', 'Unknown')])
def test_input_discovery_distinguishes_enumeration_ambiguity_and_access(problem, expected):
    device = mouse(0xE8)
    if problem == 'missing-raw': device.interfaces.pop(0)
    elif problem == 'missing-events': device.interfaces = device.interfaces[:4]
    elif problem == 'duplicate': device.interfaces.append(dict(device.interfaces[0]))
    elif problem == 'permission': device.interfaces[-1]['readable'] = False
    else: device.interfaces[-1].pop('readable')
    assert checks(device)['Software input'].status == expected


def test_accessible_wired_reads_do_not_enable_unverified_onboard_writes():
    device = mouse(0xE7)
    rows = checks(device, uinput_access=True)
    assert rows['Mouse configuration'].status == 'Accessible'
    assert rows['Software input'].status == 'Accessible'
    features = feature_validation(0xE7)
    assert [row.status for row in features] == ['Live test passed', 'Live reads passed', 'Not offered', 'Not offered']


def test_service_status_reports_exact_transport_without_serial_or_window(tmp_path):
    daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
    device = mouse(0xE8)
    daemon.supervisor.requested.add(device.model)
    daemon.supervisor.sessions[device.model] = FakeSession(device, ready=True)
    state = daemon.status()['devices'][device.model]
    assert state['transport'] == transport_identity(device)
    assert state['transport'] == {'product': 0xE8, 'usb_path': '/usb/1-2', 'transport': '2.4 GHz'}
    assert 'private-unit-serial' not in str(state)


def test_active_receiver_is_not_reported_as_ownership_of_the_wired_mouse(tmp_path):
    receiver, cable = mouse(0xE8), mouse(0xE7, '/usb/1-3')
    daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
    daemon.supervisor.requested.add(receiver.model)
    daemon.supervisor.sessions[receiver.model] = FakeSession(receiver, ready=True)
    state = daemon.status()
    own = {r.name: r for r in findings(receiver, [receiver, cable], service=state)}
    other = {r.name: r for r in findings(cable, [receiver, cable], service=state)}
    assert own['Transport selection'].status == 'Multiple connected'
    assert own['Software session'].status == 'Active' and own['Input ownership'].status == 'Held by Gillete'
    assert other['Software session'].status == 'Other transport' and other['Input ownership'].status == 'Not tested here'
    assert '00e8' in other['Software session'].detail


def test_one_connected_mouse_needs_nothing_unplugged():
    row = checks(mouse())['Transport selection']
    assert row.status == 'One connected' and 'Disconnect' not in row.detail
    twice = {r.name: r for r in findings(mouse(), [mouse(), mouse(port='/usb/1-3')])}['Transport selection']
    assert 'Disconnect the extra receiver/cable or mouse' in twice.detail


def test_the_stop_shortcut_is_reported_with_its_keys_or_with_why_it_is_missing(tmp_path):
    daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
    state = daemon.status()
    row = checks(mouse(), service=state)['Emergency shortcut']
    assert row.status == 'Not installed' and f'The service checks {state["emergency_shortcut_configured"]}' in row.detail
    row = checks(mouse(), service={**state, 'emergency_error': 'Already bound to another command'})['Emergency shortcut']
    assert (row.status, row.detail) == ('Not installed', 'Already bound to another command')
    row = checks(mouse(), service={**state, 'emergency_shortcut': 'Ctrl+Alt+Shift+F12'})['Emergency shortcut']
    assert (row.status, row.detail) == ('Installed', 'Ctrl+Alt+Shift+F12')


def test_old_service_status_cannot_prove_ownership_of_a_specific_unit(tmp_path):
    device = mouse()
    data = Daemon(ProfileStore(tmp_path / 'profiles.json')).status()
    data['devices'][device.model].update(active=True, requested=True)
    data['devices'][device.model].pop('transport')
    rows = checks(device, service=data)
    assert rows['Software session'].status == 'Active for model'
    assert rows['Input ownership'].status == 'Exact transport unknown'


def test_current_service_failures_and_backoff_are_visible_without_classifying_error_text(tmp_path):
    device = mouse()
    data = Daemon(ProfileStore(tmp_path / 'profiles.json')).status()
    data['devices'][device.model].update(requested=True, retry_in_ms=4200, error='Another application owns a mouse interface')
    rows = checks(device, service=data)
    assert rows['Software session'].status == 'Retry in 5s'
    assert rows['Input ownership'].status == 'Not tested'
    assert rows['Last service error for this model'].detail == data['devices'][device.model]['error']
    assert rows['Desktop monitoring'].status == 'Waiting'
    unavailable = checks(device, service=None, service_error='Service uses a different profile file')
    assert unavailable['Background service'].detail == 'Service uses a different profile file'


def test_connected_monitor_with_pending_focus_is_not_reported_ready(tmp_path):
    device = mouse()
    daemon = Daemon(ProfileStore(tmp_path / 'profiles.json'))
    data = daemon.status()
    data.update(focus_available=True, focus_pending=True, suspend_monitor=True)
    rows = checks(device, service=data)
    assert rows['Desktop monitoring'].status == 'Waiting'
    assert 'current focus details' in rows['Desktop monitoring'].detail
    data['focus_pending'] = False
    assert checks(device, service=data)['Desktop monitoring'].status == 'Ready'


def test_feature_validation_agrees_with_the_readme_about_what_each_mouse_can_do():
    """The tab went stale once: it still called settings untested that were in daily use."""
    root = Path(__file__).parents[1]
    table = [[cell.strip() for cell in line.strip('|').split('|')]
             for line in (root / 'README.md').read_text().splitlines() if line.startswith('| ')]
    readme = {row[0]: dict(zip((0xB4, 0xE8, 0xE7), row[1:], strict=True)) for row in table if len(row) == 4}
    rows = {product: {row.name: row for row in feature_validation(product)} for product in (0xB4, 0xE8, 0xE7)}
    for row, titles in {'Remapping, macros, profiles': ('Remapping',),
                        'DPI, polling, power, sensor settings': ('DPI and polling rate', 'Changing settings'),
                        'Saving assignments to the mouse': ('Saved mappings', 'Saving to the mouse'),
                        'Saving macros to the mouse': ('Macros saved on the mouse', 'Saving to the mouse')}.items():
        for product, says in readme[row].items():
            finding = next(rows[product][title] for title in titles if title in rows[product])
            assert (finding.status == 'Not offered') == says.startswith(('no', 'shown')), (row, hex(product))
    assert {finding.status for found in rows.values() for finding in found.values()} == {
        'Live test passed', 'Live reads passed', 'In daily use', 'Partly tried', 'Not offered', 'One slot', 'Read only'}


def test_sysfs_discovery_says_which_nodes_a_new_mouse_does_not_have_yet(tmp_path, monkeypatch):
    usb = tmp_path / 'sys/devices/pci/usb1/1-2'
    usb.mkdir(parents=True)
    (usb / 'idVendor').write_text('1532\n')
    (usb / 'idProduct').write_text('00b4\n')
    listed = tmp_path / 'sys/bus/usb/devices'
    listed.mkdir(parents=True)
    (listed / '1-2').symlink_to(usb)
    for kinds, missing in (((), ('hidraw', 'input')), (('hidraw/hidraw0',), ('input',)), (('input/event3',), ())):
        for name in kinds:
            node = tmp_path / 'sys/class' / name
            node.mkdir(parents=True)
            (node / 'device').symlink_to(usb)
        mouse, = discovery.discover(tmp_path / 'sys', tmp_path / 'dev')
        assert mouse.missing == missing


def test_sysfs_discovery_reports_nearest_hid_driver_without_opening_input(tmp_path, monkeypatch):
    sysfs, dev = tmp_path / 'sys', tmp_path / 'dev'
    usb = sysfs / 'bus/usb/devices/1-2'
    hid = usb / '1-2:1.0/0003:1532:00B4.0001'
    input_device = hid / 'input/input0'
    input_device.mkdir(parents=True)
    (usb / 'idVendor').write_text('1532')
    (usb / 'idProduct').write_text('00b4')
    (usb / 'serial').write_text('private-unit-serial')
    (usb / 'devnum').write_text('7\n')
    (hid.parent / 'bInterfaceNumber').write_text('00')
    (hid / 'driver').symlink_to(sysfs / 'bus/hid/drivers/razermouse')
    (hid.parent / 'driver').symlink_to(sysfs / 'bus/usb/drivers/usbhid')
    for kind, name, target in [('hidraw', 'hidraw0', hid), ('input', 'event0', input_device)]:
        entry = sysfs / 'class' / kind / name
        entry.mkdir(parents=True)
        (entry / 'device').symlink_to(target)
    monkeypatch.setattr(discovery.os, 'access', lambda *_: True)
    found = discovery.discover(sysfs, dev)
    assert len(found) == 1 and len(found[0].interfaces) == 2
    assert {n['driver'] for n in found[0].interfaces} == {'razermouse'}
    assert {n['number'] for n in found[0].interfaces} == {'00'}
    first = found[0].plugged
    assert first == discovery.discover(sysfs, dev)[0].plugged
    (usb / 'devnum').write_text('8\n')  # Out and in again, on the same port.
    assert first != discovery.discover(sysfs, dev)[0].plugged
