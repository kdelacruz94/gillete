"""Read-only Naga V3 wired descriptor and configuration-route validation.

No input capture, mode change, setting write or software activation. Candidate
routes remain local to this diagnostic; success does not modify CONFIG_INTERFACE.
"""

import argparse
import json
import os
from pathlib import Path

from .. import wired_routes as routes
from ..devices import discover
from ..model import MODELS
from ..durable import durable_json
from ..protocol import ProtocolError
from ..settings import validate_value


def check_route(io, attempt):
    probe = routes.WiredReads(io, attempt, max_requests=256, seconds=120)
    probe.phase = 'route'
    try:
        values = {}
        for name, command in routes.BOOTSTRAP.items():
            raw = probe.execute(command)
            if len(raw) != len(command.payload):
                raise ProtocolError('Wired getter returned an unexpected payload length')
            values[name] = raw.hex()
            if name == 'mode' and raw != bytes(2):
                attempt.update(status='normal-mode-required', bootstrap=values)
                return
            if name == 'polling':
                validate_value('polling', raw, routes.PRODUCT)
        attempt['bootstrap'] = values
    except (OSError, ProtocolError) as error:
        attempt.update(status='route-failed', error=str(error))
        return
    # Only a failed bootstrap tries the other route. Once these getters work,
    # an inventory/readback failure is its own result, not an interface sweep.
    try:
        probe.phase = 'before'
        attempt['before'] = probe.state(MODELS[1])
    except (OSError, ProtocolError) as error:
        attempt.update(status='read-preflight-failed', error=str(error))
        return
    try:
        probe.phase = 'after'
        attempt['after'] = probe.state(MODELS[1])
        attempt['state_unchanged'] = attempt['before'] == attempt['after']
        attempt['status'] = 'read-only-state-verified' if attempt['state_unchanged'] else 'state-difference-observed'
    except (OSError, ProtocolError) as error:
        attempt.update(status='verification-unavailable', error=str(error))


def query_routes(document, open_hid=None, verify=lambda: None):
    open_hid = open_hid or routes.WiredQueryHID
    if any(not value['matches_reference_sizes'] for value in document['descriptors'].values()):
        document['status'] = 'descriptor-difference; query skipped'
        return
    for number in ('00', '03'):
        node = document['descriptors'][number]
        attempt = {'interface': number, 'node': node['node'], 'queries': [], 'state_unchanged': None,
                   'basis': 'Linux-fork index-0 candidate' if number == '00' else 'descriptor feature-report candidate'}
        document['routes'].append(attempt)
        try:
            verify()
            with open_hid(node['node']) as io:
                verify()
                if io.product != routes.PRODUCT:
                    raise routes.RouteIdentityChanged('Query route belongs to a different product')
                check_route(io, attempt)
                verify()
        except routes.RouteIdentityChanged as error:
            attempt.update(status='identity-changed', error=str(error))
        except (OSError, ProtocolError) as error:
            attempt.update(status='route-failed', error=str(error))
        document['status'] = attempt['status']
        if attempt['status'] != 'route-failed':
            if attempt['status'] == 'read-only-state-verified':
                document['read_only_route'] = number
            return


def run(output, *, query=False, sysfs=Path('/sys')):
    devices = discover(sysfs)
    wired = [d for d in devices if d.product_id == routes.PRODUCT]
    if len(wired) != 1:
        raise ProtocolError('Connect exactly one V3 Pro USB cable transport')
    # The receiver may remain attached during read-only discovery. Record it,
    # but choose the cable by PID and USB ancestor, never a shared serial.
    device = wired[0]
    document = {'version': 1, 'kind': 'v3-wired-read-only-probe', 'product': routes.PRODUCT,
                'read_only': True, 'status': 'prepared', 'usb_path': device.usb_path,
                'receiver_present': any(d.product_id == 0xE8 for d in devices),
                'descriptors': {}, 'routes': [], 'read_only_route': None,
                'writes_enabled': False, 'software_activation_enabled': False,
                'limits_per_route': {'requests': 256, 'seconds': 120}}
    output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with output.open('x') as handle:
        os.fchmod(handle.fileno(), 0o600)
        json.dump(document, handle)
    try:
        document['descriptors'] = routes.descriptors(device, sysfs)
        document['status'] = 'descriptors-captured'
        if query:
            def verify():
                try:
                    if routes.descriptors(device, sysfs) != document['descriptors']:
                        raise ProtocolError('Descriptor or driver association changed')
                except (OSError, ProtocolError) as error:
                    raise routes.RouteIdentityChanged('Wired USB/HID identity changed during route inspection') from error
            query_routes(document, verify=verify)
    except (OSError, ProtocolError) as error:
        document.update(status='inspection-failed', error=str(error))
    finally:
        durable_json(output, document)
    return document


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='New private JSON report path')
    parser.add_argument('--query-routes', action='store_true', help='Also submit bounded getters on candidate interfaces 00 then 03')
    args = parser.parse_args(argv)
    try:
        document = run(args.output, query=args.query_routes)
    except (OSError, ValueError) as error:
        parser.exit(1, f'{error}\n')
    print('V3 wired inspection: ' + document['status'])
    for number, entry in document['descriptors'].items():
        print(f'Interface {number}: {entry["bytes"]} descriptor bytes; known report sizes: {entry["matches_reference_sizes"]}')
    for attempt in document['routes']:
        print(f'Query route {attempt["interface"]}: {attempt["status"]}' + (f' — {attempt["error"]}' if attempt.get('error') else ''))
    if document.get('error'):
        print(document['error'])
    print('Writes and software activation remain unverified and disabled for the wired transport.')
    return 0 if document['status'] in ('descriptors-captured', 'read-only-state-verified') else 1


if __name__ == '__main__':
    raise SystemExit(main())
