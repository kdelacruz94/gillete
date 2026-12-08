import os
from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QMessageBox

from gillete.device_images import DeviceImages
from gillete.devices import Device
from gillete.diagnostics import findings
from gillete.gui_hardware import HardwarePanel
from gillete.gui_service import ServicePanel
from gillete.model import MODELS, Profile
from gillete.profiles import ProfileStore


def _app():
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    return QApplication.instance() or QApplication([])


def test_device_images_fetch_missing_respects_cancel_and_keeps_loaded_cache(tmp_path):
    _app()
    calls = []

    def fetch(url):
        calls.append(url)
        images.cancel.set()
        raise RuntimeError('should be suppressed by cancel')

    images = DeviceImages(fetch=fetch, override=tmp_path / 'none', cache=tmp_path / 'cache')
    images.loaded[MODELS[0], 'side'] = QImage()
    result = images.fetch_missing()
    assert result == []
    assert len(calls) == 1
    assert (MODELS[0], 'side') in images.loaded


def test_diagnostics_differentiates_uinput_and_hidraw_permission_guidance():
    v2 = Device(MODELS[0], 'Naga V2', '2.4 GHz', 0xB4, '/sys/usb/1', 'v2-1')
    v2.interfaces = [
        {'kind': 'hidraw', 'number': '00', 'path': '/dev/null'},
        {'kind': 'hidraw', 'number': '01', 'path': '/dev/null'},
        {'kind': 'hidraw', 'number': '02', 'path': '/dev/null'},
        {'kind': 'input', 'number': '00', 'path': '/dev/null'},
    ]
    rows = findings(v2, [v2], uinput_access=False)
    guidance = next(r.detail for r in rows if r.name == 'Permission guidance')
    assert 'input group' in guidance
    assert 'udev rule' not in guidance


def test_hardware_panel_clears_info_on_model_switch_and_preserves_snapshot_on_local_file_error(tmp_path, monkeypatch):
    _app()
    v2 = Device(MODELS[0], 'Naga V2', '2.4 GHz', 0xB4, '/sys/usb/1', 'v2-1')
    v3 = Device(MODELS[1], 'Naga V3 Pro', '2.4 GHz', 0xE8, '/sys/usb/2', 'v3-1')
    monkeypatch.setattr('gillete.gui_hardware.discover', lambda: [v2, v3])
    panel = HardwarePanel(lambda: Profile('default', 'Default'))
    panel.bind(MODELS[0])
    panel.info.setPlainText('V2 data')
    panel.snapshot = SimpleNamespace(model=MODELS[0], bank=1, active=1, product=0xB4)
    # Local restore error must not wipe snapshot or print udev guidance.
    monkeypatch.setattr('gillete.gui_hardware.QFileDialog.getOpenFileName', lambda *_a, **_kw: (str(tmp_path / 'missing.json'), ''))
    monkeypatch.setattr(QMessageBox, 'warning', lambda *_a, **_kw: QMessageBox.StandardButton.Ok)
    panel.restore_mouse()
    assert panel.snapshot is not None
    assert 'udev rule' not in panel.info.toPlainText()
    # Switching to V3 must clear V2 info text.
    panel.bind(MODELS[1])
    assert panel.snapshot is None
    assert panel.info.toPlainText() == ''


def test_service_panel_deduplicates_pending_and_clears_state_on_shutdown(tmp_path):
    _app()
    panel = ServicePanel(ProfileStore(tmp_path / 'profiles.json'))
    panel.job = object()
    panel.send('enable', MODELS[1])
    panel.send('enable', MODELS[1])
    assert len(panel.pending) == 1
    panel.job = None
    panel.last = {'running': True, 'devices': {}}
    panel.start_button.setEnabled(False)
    panel.succeeded('shutdown', {'running': True})
    assert panel.last is None
    assert panel.start_button.isEnabled()
