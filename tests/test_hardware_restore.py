"""recovery.restore: the identity check and which restorer receives a journal."""

import json
from types import SimpleNamespace

import pytest

from gillete.model import MODELS
from gillete.protocol import ProtocolError
from gillete import hardware, recovery


class Receiver:
    product = 0xE8

    def __init__(self):
        self.serial, self.opened = 'test-mouse', 0

    def __enter__(self):
        self.opened += 1
        return self

    def __exit__(self, *_):
        pass

    def device_serial(self):
        return self.serial

    def require_normal_mode(self):
        pass


@pytest.fixture
def world(tmp_path, monkeypatch):
    io, received = Receiver(), []
    device = SimpleNamespace(model=MODELS[1], product_id=0xE8, usb_path='1-2')

    def transport(found):
        assert found is device
        return io

    class Lease:
        def __init__(self, transport_io, journal):
            self.io, self.journal = transport_io, journal

        def restore(self):
            received.append(('driver-mode', self.io, self.journal))
            self.document = {'status': 'normal-mode-restored'}

    class Settings:
        def __init__(self, transport_io, journal, serial, active):
            self.args = (transport_io, journal, serial, active)

        def restore(self, document):
            received.append(('device-settings', *self.args, document['kind']))
            return {'status': 'restored-readback-verified'}

    class Button:
        args: tuple = ()

        @classmethod
        def recorded(cls, transport_io, journal, serial, document):
            button = cls()
            button.args = (transport_io, journal, serial)
            return button

        def restore(self, document):
            received.append(('device-setting', *self.args, document['kind']))
            return {'status': 'restored-readback-verified'}

    def programmer(*_args):
        received.append(('button-bindings',))
        raise AssertionError('A typed journal reached the binding restorer')

    monkeypatch.setattr(hardware, 'transport', transport)
    monkeypatch.setattr(recovery, 'ModeLease', Lease)
    monkeypatch.setattr(recovery, 'SettingsTransaction', Settings)
    monkeypatch.setattr(recovery, 'ButtonSetting', Button)
    monkeypatch.setattr(recovery, 'Programmer', programmer)

    def journal(kind, **fields):
        path = tmp_path / f'{kind}.json'
        path.write_text(json.dumps({'version': 1, 'kind': kind, 'product': 0xE8, 'serial': 'test-mouse',
                                    'status': 'prepared', **fields}))
        return path
    return SimpleNamespace(io=io, device=device, received=received, journal=journal)


@pytest.mark.parametrize('field, value', [('serial', 'another-test-mouse'), ('product', 0xB4)])
def test_restore_refuses_a_journal_for_another_mouse_before_dispatching(world, field, value):
    path = world.journal('driver-mode', **{field: value})
    written = path.read_bytes()
    with pytest.raises(ProtocolError, match='belongs to a different mouse'):
        recovery.restore(world.device, path)
    assert world.io.opened == 1 and world.received == [] and path.read_bytes() == written


def test_restore_hands_a_driver_mode_journal_to_the_mode_lease(world):
    path = world.journal('driver-mode')
    assert recovery.restore(world.device, path) == {'status': 'normal-mode-restored'}
    assert world.received == [('driver-mode', world.io, path)]


@pytest.mark.parametrize('kind', ['device-settings', 'device-setting'])
def test_restore_hands_a_settings_journal_to_its_settings_restorer(world, kind):
    path = world.journal(kind, active_profile=2)
    assert recovery.restore(world.device, path) == {'status': 'restored-readback-verified'}
    expected = ((kind, world.io, path, 'test-mouse', 2, kind) if kind == 'device-settings'
                else (kind, world.io, path, 'test-mouse', kind))
    assert world.received == [expected]
