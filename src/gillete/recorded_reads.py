"""Bounded reads that leave a record: the V3 on its cable is read with these, and so are the read-only probes."""

import time

from .mouse_snapshot import inventory, profile_slots, read_records
from .protocol import Command, DeviceStatusError, ProtocolError
from .settings import SPECS, query


class RecordedReads:
    """Runs reads within a request and time limit, and notes each one with its answer in a report."""

    def __init__(self, io, document, *, max_requests=512, seconds=40):
        self.io, self.product, self.document = io, io.product, document
        self.max_requests, self.reserve = max_requests, 0
        self.deadline = time.monotonic() + seconds
        self.phase = 'before'

    def execute(self, command):
        if len(self.document['queries']) >= self.max_requests - self.reserve or time.monotonic() >= self.deadline:
            raise ProtocolError('Reading the mouse took too many requests or too long')
        entry = {'phase': self.phase, 'category': command.category, 'operation': command.operation,
                 'request': command.payload.hex()}
        self.document['queries'].append(entry)
        try:
            response = self.io.execute(command)
            entry['response'] = response.hex()
            return response
        except (OSError, ProtocolError) as error:
            entry['error'] = str(error)
            if isinstance(error, DeviceStatusError):
                entry['device_status'] = error.status
            raise

    def read_binding_record(self, bank, control, layer):
        return self.execute(Command(2, 0x8C, bytes((bank, control, layer)) + bytes(7)))

    def state(self, model):
        mode = self.execute(Command(0, 0x84, bytes(2)))
        if mode != bytes(2):
            raise ProtocolError('The mouse must be in its normal mode; it was not changed')
        serial = self.execute(Command(0, 0x82, bytes(22))).split(b'\0', 1)[0]
        if not serial or set(serial) == {48} or any(not 32 <= value < 127 for value in serial):
            raise ProtocolError('Device did not supply a unique hardware identity')
        assigned, active = profile_slots(self)
        controls = inventory(self)
        records = {}
        for bank in (0, active):
            records.update(read_records(self, model, bank))
        settings = {name: self.execute(query(name)).hex() for name in SPECS}
        return {'serial': serial.decode('ascii'), 'mode': mode.hex(), 'assigned': list(assigned),
                'active': active, 'controls': sorted(controls), 'settings': settings,
                'records': [{**where.json(), 'raw': raw.hex()} for where, raw in sorted(records.items())]}
