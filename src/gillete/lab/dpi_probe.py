"""Explicit reversible selector-zero DPI experiment, separate from the service.

Readback independence is only one prerequisite for per-program hardware DPI.
This experiment does not establish sensor behavior, power-cycle persistence or
driver-mode support, and never enables a production capability automatically.
"""

import argparse
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import signal
import time

from .. import mouse_state as state
from ..devices import PRODUCTS, discover
from ..durable import read_journal
from ..hardware import transport
from ..durable import durable_json
from ..protocol import Command, ProtocolError
from ..read_budget import ReadBudget
from ..settings import DPI_MAX, SPECS, decode_dpi, describe


KIND = 'temporary-dpi-experiment'


def target_value(before, purpose='readback', requested_dpi=None):
    old = state.selector_zero(bytes.fromhex(before['selector_zero']), before['product'])
    saved = decode_dpi(bytes.fromhex(before['settings']['dpi']), before['product'])
    if purpose == 'sensor-power-cycle':
        if requested_dpi is not None and (type(requested_dpi) is not int or not 100 <= requested_dpi < min(old)):
            raise ProtocolError('Requested sensor DPI must be an integer from 100 below both original axes')
        pair = ([requested_dpi] * 2 if requested_dpi is not None else
                [max(100, (value // 200) * 100) for value in old])
        if any(value in (old[i], saved[i]) for i, value in enumerate(pair)):
            raise ProtocolError('Cannot prepare a distinct half-sensitivity value at this DPI')
        return (b'\0' + b''.join(v.to_bytes(2, 'big') for v in pair)
                + bytes.fromhex(before['selector_zero'])[5:]).hex()
    if purpose != 'readback':
        raise ProtocolError('Unknown DPI experiment purpose')
    if requested_dpi is not None:
        raise ProtocolError('A requested DPI is only valid for the user-paced sensor experiment')
    # Each axis differs from both original getters by a small bounded amount.
    pair = [next(value + delta for delta in (100, -100, 200, -200)
                 if 100 <= value + delta <= DPI_MAX[before['product']] and value + delta != saved[i])
            for i, value in enumerate(old)]
    return (b'\0' + b''.join(v.to_bytes(2, 'big') for v in pair)
            + bytes.fromhex(before['selector_zero'])[5:]).hex()


def validate_document(document):
    if (type(document.get('version')) is not int or document['version'] != 1
            or document.get('kind') != KIND or document.get('temporary_dpi_supported') is not False):
        raise ProtocolError('Not a temporary-DPI experiment journal')
    state.validate_state(document.get('before'))
    if document.get('target') != target_value(document['before'], document.get('purpose', 'readback'),
                                             document.get('requested_dpi')):
        raise ProtocolError('DPI target differs from the bounded prepared experiment')


def prepare_document(io, *, purpose='readback', requested_dpi=None):
    before = state.capture(io)
    return {'version': 1, 'kind': KIND, 'status': 'prepared-read-only', 'before': before,
            'purpose': purpose, 'requested_dpi': requested_dpi, 'target': target_value(before, purpose, requested_dpi),
            'selector_readback_independent': False,
            'original_state_restored': False, 'temporary_dpi_supported': False}


def restore_original(io, document):
    """Repair changed saved values, then selector zero; never rewrite bindings.

    A candidate selector can alias saved storage. Repair saved storage again if
    restoring selector zero affects it, then require both getters to match. Do
    not loop or repeatedly resend an uncertain setter.
    """
    validate_document(document)
    document['original_state_restored'] = False
    before = document['before']
    state.guard(io, before)

    def repair_saved():
        current = state.saved_values(io)
        changes = {name for name in SPECS if current[name] != before['settings'][name]}
        if 'stages' in changes:
            changes.add('dpi')  # A table setter may change the scalar as well.
        for name, (category, setter, _, _) in SPECS.items():
            if name in changes:
                state.guard(io, before)
                io._exchange(Command(category, setter, bytes.fromhex(before['settings'][name])))
        if state.saved_values(io) != before['settings']:
            raise ProtocolError('Saved settings restoration did not verify; recovery journal retained')

    repair_saved()
    if io.execute(state.zero_query()).hex() != before['selector_zero']:
        state.guard(io, before)
        io._exchange(Command(4, 5, bytes.fromhex(before['selector_zero'])))
    repair_saved()
    after = state.capture(io)
    document['after_restore'] = after
    if state.stable_state(after) != state.stable_state(before):
        raise ProtocolError('Original DPI/settings/binding state did not verify; recovery journal retained')
    document['original_state_restored'] = True


def exercise(io, prepared, path, *, hold_seconds=3, stopped=lambda: False, wait=time.sleep):
    if type(hold_seconds) is not int or not 0 <= hold_seconds <= 10:
        raise ProtocolError('DPI experiment duration must be 0–10 seconds')
    validate_document(prepared)
    if prepared.get('purpose', 'readback') != 'readback':
        raise ProtocolError('Use the user-paced sensor experiment for this preparation')
    if path.exists():
        raise ProtocolError('This experiment has already started; use its recovery journal')
    document = deepcopy(prepared)
    before = document['before']
    reads = ReadBudget(io, stopped)
    if state.stable_state(state.capture(reads)) != state.stable_state(before):
        raise ProtocolError('Mouse changed since preparation; prepare a fresh DPI experiment')
    document.update(status='armed', selector_readback_independent=False, original_state_restored=False)
    durable_json(path, document)  # Complete originals on disk before the first SET.
    fatal = None
    try:
        reads.checkpoint()
        state.guard(reads, before)
        reads.checkpoint()
        io._exchange(Command(4, 5, bytes.fromhex(document['target'])))
        # Check the coupled settings immediately, before holding the value or
        # spending time enumerating bindings. No ACK is accepted as readback.
        current = {'selector_zero': reads.execute(state.zero_query()).hex(), 'settings': state.saved_values(reads)}
        document['immediate'] = current
        if current['selector_zero'] != document['target']:
            raise ProtocolError('Selector-zero DPI did not match the proposed value')
        if current['settings'] != before['settings']:
            raise ProtocolError('Selector-zero DPI changed saved-settings readback')
        for _ in range(hold_seconds * 10):
            reads.checkpoint()
            wait(.1)
        observed = state.capture(reads)
        document['observed'] = observed
        if (observed['selector_zero'] != document['target']
                or state.stable_state(observed, include_zero=False) != state.stable_state(before, include_zero=False)):
            raise ProtocolError('DPI or protected mouse state changed during the experiment')
        document['selector_readback_independent'] = True
    except BaseException as error:
        document['experiment_error'] = str(error) or type(error).__name__
        if not isinstance(error, Exception):
            fatal = error
    finally:
        # Cleanup deliberately bypasses the experiment's cancellation/budget.
        # Never abort restoration because the test duration or query budget ran out.
        try:
            restore_original(io, document)
        except BaseException as error:
            document['recovery_error'] = str(error) or type(error).__name__
            if not isinstance(error, Exception):
                fatal = error
        document['status'] = ('recovery-required' if not document['original_state_restored'] else
                              'test-failed-restored' if document.get('experiment_error') else 'readback-roundtrip-restored')
        durable_json(path, document)
    if fatal:
        raise fatal
    return document


def observation(directory):
    """What the user noticed, once it is written to observation.json in the run directory."""
    response = directory / 'observation.json'
    if not response.exists():
        return None
    if response.stat().st_size > 4096:
        raise ProtocolError('Observation is too large')
    return json.loads(response.read_text())


def connected(product):
    if product not in state.RECEIVERS:
        raise ProtocolError('Choose receiver product 00b4 or 00e8')
    matches = [device for device in discover() if device.model == PRODUCTS[product][0]]
    if len(matches) != 1 or matches[0].product_id != product:
        raise ProtocolError('Connect exactly one transport for the selected model, using its receiver')
    return matches[0]


def prepare(product, directory):
    if directory.exists():
        raise ProtocolError('Choose a new DPI experiment directory')
    with transport(connected(product)) as io:
        document = prepare_document(ReadBudget(io))
    directory.mkdir(parents=True, mode=0o700)
    durable_json(directory / 'prepared.json', document)
    return document


@contextmanager
def cancellation():
    stopped = False
    def stop(*_):
        nonlocal stopped
        stopped = True
    previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield lambda: stopped
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def run(directory, hold_seconds):
    prepared = read_journal(directory / 'prepared.json')
    validate_document(prepared)
    if prepared.get('status') != 'prepared-read-only':
        raise ProtocolError('Run requires a fresh read-only preparation')
    # Claim once, independently of journal creation; concurrent/repeated runs
    # cannot overwrite a prior journal, even if preflight fails.
    run_directory = directory / 'run'
    run_directory.mkdir(mode=0o700)
    with cancellation() as stopped, transport(connected(prepared['before']['product'])) as io:
        return exercise(io, prepared, run_directory / 'journal.json', hold_seconds=hold_seconds, stopped=stopped)


def recover(path):
    document = read_journal(path)
    validate_document(document)
    if document.get('status') not in {'armed', 'recovery-required', 'test-failed-restored',
                                      'readback-roundtrip-restored', 'original-state-restored',
                                      'sensor-observation-restored', 'awaiting-user-observation',
                                      'receiver-replug-restored', 'awaiting-receiver-replug',
                                      'driver-dpi-restored', 'awaiting-driver-observation'}:
        raise ProtocolError('Recovery requires a journal from an attempted experiment')
    document['original_state_restored'] = False
    # Cancellation requests are deferred until restoration has completed.
    with cancellation(), transport(connected(document['before']['product'])) as io:
        try:
            restore_original(io, document)
        except BaseException as error:
            document.update(status='recovery-required', recovery_error=str(error) or type(error).__name__)
            durable_json(path, document)
            raise
        document['status'] = 'original-state-restored'
        document.pop('recovery_error', None)
        durable_json(path, document)
    return document


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    first = commands.add_parser('prepare', help='Read-only snapshot and exact proposed DPI change')
    first.add_argument('--product', required=True, type=lambda v: int(v, 16), choices=state.RECEIVERS)
    first.add_argument('--directory', required=True, type=Path)
    trial = commands.add_parser('run', help='Explicitly change DPI, check independence, then restore')
    trial.add_argument('--directory', required=True, type=Path)
    trial.add_argument('--hold-seconds', type=int, choices=range(11), default=3)
    recovery = commands.add_parser('recover', help='Explicitly restore original settings from a retained journal')
    recovery.add_argument('--journal', required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == 'prepare':
            document = prepare(args.product, args.directory)
            before = document['before']
            old = state.selector_zero(bytes.fromhex(before['selector_zero']), before['product'])
            target = state.selector_zero(bytes.fromhex(document['target']), before['product'])
            print(f'PREPARED — read only. Selector-zero DPI: {old[0]} × {old[1]} → {target[0]} × {target[1]}.')
            print('Run will submit 04:05 with selector 0, then restore the original value. '
                  'If saved settings change, restoration may write their original DPI/stages/polling values.')
            for name in SPECS:
                print(f"Original saved {name}: {describe(name, bytes.fromhex(before['settings'][name]), before['product'])}")
            print('Exact originals and candidate bytes are in the private prepared.json; no settings changed.')
            return 0
        document = run(args.directory, args.hold_seconds) if args.command == 'run' else recover(args.journal)
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, f'{error}\n')
    print('DPI experiment: ' + document['status'])
    for key in ('experiment_error', 'recovery_error'):
        if document.get(key):
            print(document[key])
    print('Readback does not prove sensor behavior, power-cycle persistence or driver-mode support.')
    return 0 if document['original_state_restored'] and (args.command == 'recover' or not document.get('experiment_error')) else 1


if __name__ == '__main__':
    raise SystemExit(main())
