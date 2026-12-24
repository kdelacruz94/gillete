"""Errors from the hardware layer and from files on disk keep their meaning."""

from contextlib import contextmanager
import errno
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from gillete import (
    compile_onboard,
    device_controls,
    driver_mode,
    hid,
    journaled_write,
    profile_transfer,
    profiles,
    stored_actions,
    wired_routes,
)
from gillete.model import Action, ConfigurationError, MODELS
from gillete.durable import durable_json
from gillete.onboard import Programmer
from gillete.protocol import DeviceUnavailable, ProtocolError
from gillete.durable import journal_directory, read_journal


def test_hid_device_io_maps_xhci_usb_errnos_to_device_unavailable():
    for code in (errno.EPROTO, errno.EILSEQ, errno.EOVERFLOW):
        with pytest.raises(DeviceUnavailable):
            with hid.device_io():
                raise OSError(code, 'usb glitch')


def test_wired_query_hid_preserves_device_unavailable_instead_of_route_identity_changed(monkeypatch):
    def busy(_self):
        raise hid.TransportBusy('Mouse is busy')

    monkeypatch.setattr(hid.ReadOnlyHID, '__enter__', busy)
    with pytest.raises(DeviceUnavailable):
        with wired_routes.WiredQueryHID('/dev/hidraw0'):
            pass


def test_recover_leases_skips_corrupt_mode_journal(tmp_path):
    (tmp_path / 'mode-000-corrupt.json').write_text('{not valid json')
    active = tmp_path / 'mode-999-active.json'
    durable_json(active, {
        'version': 1, 'kind': 'driver-mode', 'product': 0xE8, 'serial': 's1', 'before': '0000',
        'status': 'driver-mode-active', 'owner': 'service',
    })

    class FakeIO:
        product = 0xE8
        current = b'\x03\0'

        def device_serial(self):
            return 's1'

        def execute(self, _cmd):
            return self.current

        def _exchange(self, cmd):
            self.current = cmd.payload

    io = FakeIO()

    @contextmanager
    def open_transport():
        yield io

    examined = driver_mode.recover_leases(tmp_path, 0xE8, open_transport)
    assert examined == [active.name]
    assert io.current == b'\0\0'
    assert json.loads(active.read_text())['status'] == 'normal-mode-restored'


def test_stored_actions_decode_handles_modifier_plus_modifier_and_describe_deduplicates():
    # Ctrl mask (0x01) + Left Shift usage (0xE1) used to raise uncaught SoftwareOnly.
    assert stored_actions.decode(bytes.fromhex('020201e1000000'), MODELS[1]) is None
    # Same-modifier mask + usage should render "Ctrl", not "Ctrl+Ctrl".
    assert compile_onboard.describe_function(bytes.fromhex('020201e0000000')) == 'Ctrl'


def test_programmer_restore_rejects_non_binding_journal_and_asymmetric_flags(tmp_path):
    class FakeIO:
        product = 0xE8

        def device_serial(self):
            return 's1'

        def require_normal_mode(self):
            pass

        def read_binding(self, bank, control, layer):
            raise AssertionError('Must not read hardware on invalid journal')

        def write_binding(self, bank, control, layer, function):
            raise AssertionError('Must not write hardware on invalid journal')

    io = FakeIO()
    mode_journal = tmp_path / 'mode.json'
    durable_json(mode_journal, {
        'version': 1, 'kind': 'driver-mode', 'product': 0xE8, 'serial': 's1', 'before': '0000',
        'status': 'driver-mode-active',
    })
    with pytest.raises(ProtocolError, match='format'):
        Programmer(io, mode_journal, 's1', {1}).restore()
    assert json.loads(mode_journal.read_text())['status'] == 'driver-mode-active'

    asym_journal = tmp_path / 'asym.json'
    durable_json(asym_journal, {
        'version': 1, 'product': 0xE8, 'serial': 's1', 'status': 'prepared',
        'entries': [
            {'bank': 1, 'control': 1, 'layer': 0, 'before': '00' * 7, 'reply_flag_before': 1},
            {'bank': 1, 'control': 1, 'layer': 1, 'before': '00' * 7, 'reply_flag_before': 0},
        ],
    })
    with pytest.raises(ProtocolError, match='companion'):
        Programmer(io, asym_journal, 's1', {1}).restore()


def test_read_journal_rejects_boolean_version_and_malformed_json(tmp_path):
    p = tmp_path / 'bool.json'
    p.write_text('{"version": true, "kind": "driver-mode"}')
    with pytest.raises(ProtocolError, match='Unsupported'):
        read_journal(p)
    bad = tmp_path / 'bad.json'
    bad.write_text('{broken')
    with pytest.raises(ProtocolError, match='Malformed'):
        read_journal(bad)


def test_device_controls_post_rollback_disk_error_preserves_original_error(tmp_path, monkeypatch):
    class FakeIO:
        product = 0xE8
        value = b'\1\0'

        def device_serial(self):
            return 's1'

        def execute(self, cmd):
            return b'\3\0' if (cmd.category, cmd.operation) == (0, 0x84) else self.value

        def _exchange(self, cmd):
            if cmd.payload == b'\1\1':
                raise ProtocolError('write ack lost')
            self.value = cmd.payload

    io = FakeIO()
    snap = SimpleNamespace(serial='s1', active=1, assigned=(1,), bank=1)
    controls = device_controls.Controls(io, snap, tmp_path)
    calls = 0
    real_durable = journaled_write.durable_json

    def fail_second(path, doc):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError('disk full')
        return real_durable(path, doc)

    monkeypatch.setattr(journaled_write, 'durable_json', fail_second)
    with pytest.raises(ProtocolError, match='write ack lost'):
        controls.write_setting('wheel_mode', b'\1\0', b'\1\1')


def test_empty_xdg_env_vars_fall_back_to_home(monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', '')
    monkeypatch.setenv('XDG_STATE_HOME', '')
    assert profiles.default_path() == Path.home() / '.config/gillete/profiles.json'
    assert journal_directory() == Path.home() / '.local/state/gillete/onboard'


def test_read_bundle_and_configuration_parse_normalize_errors(tmp_path):
    bad = tmp_path / 'bad.json'
    bad.write_text('{not json')
    with pytest.raises(ConfigurationError):
        profile_transfer.read_bundle(bad)
    with pytest.raises(ConfigurationError):
        profiles.Configuration.parse({
            'schema_version': 1,
            'profiles': [{'id': 'default', 'name': 'Default', 'common': {'normal': {}, 'shifted': {}}}],
            'defaults': {MODELS[0]: 'default', MODELS[1]: 'default'},
            'rules': [{'app_class': 'code'}],
        })


def test_stray_keys_on_disabled_action_dropped_on_parse():
    action = Action.parse({'kind': 'disabled', 'keys': ['KEY_A'], 'interval_ms': 50})
    assert action == Action('disabled')


def test_snapshot_device_admits_wired_e7_read_config_interface(monkeypatch):
    device = SimpleNamespace(
        product_id=0xE7,
        model=MODELS[1],
        identity='wired-1',
        interfaces=[{'kind': 'hidraw', 'number': '00', 'path': '/dev/hidraw0'}],
    )
    monkeypatch.setattr(hid, 'inspect_device', lambda _path, _pid: {'serial': 'w1'})

    class FakeHID:
        def __init__(self, _path, _pid):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            pass

        def execute(self, cmd):
            if (cmd.category, cmd.operation) == (2, 0x84):
                return bytes((1, 1))
            return cmd.payload[:3] + bytes(7)

    monkeypatch.setattr(hid, 'ReadOnlyHID', FakeHID)
    result = hid.snapshot_device(device)
    assert result['serial'] == 'w1' and len(result['assignments']) == 12
