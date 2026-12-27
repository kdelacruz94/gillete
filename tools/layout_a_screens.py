"""Render screenshots of the layout A window offscreen, with no mouse or service.

    python tools/layout_a_screens.py --profiles profiles.json --images DIR --out DIR

The profiles file is copied into a temporary store, the background service is
replaced by a canned status, and device discovery returns two receivers. The
pictures come from --images: the folder the editor saves them in after downloading
them, ~/.cache/gillete/devices.
"""

import argparse
import os
from pathlib import Path
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--profiles', required=True, type=Path)
    parser.add_argument('--images', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    from gillete.device_images import DeviceImages, FILES
    if missing := [FILES[key] for key in DeviceImages(override=args.images, cache=args.images).missing()]:
        parser.error(f'{args.images} has no {", ".join(missing)}, or not in the proportions the editor makes. Open the '
                     'editor once to download the pictures to ~/.cache/gillete/devices, and give that folder.')
    with tempfile.TemporaryDirectory(prefix='gillete-shots-') as folder:
        take(args, Path(folder))


def take(args, temp):
    """Open the editor with everything it writes in `temp`, and save the pictures."""
    for name in ('run', 'config', 'cache'):
        (temp / name).mkdir(mode=0o700)
    # QT_FONT_DPI=78 turns the offscreen default (12 pt) into the wireframe's 13 px text.
    os.environ.update(QT_QPA_PLATFORM='offscreen', QT_FONT_DPI='78', XDG_RUNTIME_DIR=str(temp / 'run'),
                      XDG_CONFIG_HOME=str(temp / 'config'), XDG_CACHE_HOME=str(temp / 'cache'),
                      GILLETE_DEVICE_IMAGES=str(args.images))
    store_path = temp / 'config/gillete/profiles.json'
    store_path.parent.mkdir(parents=True)
    shutil.copy(args.profiles, store_path)
    args.out.mkdir(parents=True, exist_ok=True)

    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QPainter
    from PySide6.QtWidgets import QApplication
    from gillete import gui_diagnostics, gui_hardware
    from gillete.device_images import DeviceImages
    from gillete.devices import Device
    from gillete.gui_action_dialog import ActionDialog
    from gillete.model import MODELS
    from gillete.profiles import ProfileStore

    devices = [Device(MODELS[0], 'Naga V2 HyperSpeed', '2.4 GHz', 0xB4, '/fake/v2', ''),
               Device(MODELS[1], 'Naga V3 Pro', '2.4 GHz', 0xE8, '/fake/v3', '')]
    def fake_discover(sysfs: Path = Path('/sys'), dev_root: Path = Path('/dev')) -> list[Device]:
        return list(devices)

    gui_diagnostics.discover = fake_discover  # ty: ignore[invalid-assignment]
    gui_hardware.discover = fake_discover  # ty: ignore[invalid-assignment]
    app = QApplication(sys.argv[:1])
    from gillete.gui_a import LayoutAWindow

    def status(focus):
        device = lambda profile: {'requested': True, 'active': True, 'profile': profile, 'error': '',
                                  'mode': 'automatic', 'retry_in_ms': 0, 'action_error': '', 'transport': None}
        return {'running': True, 'focus_available': True, 'focus_pending': False, 'focus': focus,
                'focus_error': '', 'suspend_monitor': True, 'configuration_error': '', 'startup_pending': [],
                'emergency_shortcut': 'Ctrl+Alt+Escape', 'emergency_shortcut_configured': 'Ctrl+Alt+Escape',
                'emergency_shortcut_restart_required': False,
                'devices': {MODELS[0]: device('default'), MODELS[1]: device('default')}}

    window = LayoutAWindow(ProfileStore(store_path), download=False)
    window.service.timer.stop()
    window.service.send = lambda *a, **k: None
    window.service.status(status({'address': '0x1', 'app_class': 'firefox', 'title': 'Mozilla Firefox',
                                  'executable': '/usr/lib/firefox/firefox'}))
    window.move(0, 0)
    window.show()

    def settle():
        for _ in range(5):
            app.processEvents()

    def shot(name, widget=None):
        settle()
        (widget or window).grab().save(str(args.out / f'{name}.png'))
        print('saved', name)

    v2, v3 = window.mice[MODELS[0]], window.mice[MODELS[1]]
    shot('A-customize-side')
    v2.customize.set_view('top')
    shot('A-customize-top')
    v2.customize.stage.set_hover('wheel_up')
    shot('A-hover-top')
    v2.customize.stage.set_hover(None)
    v2.customize.set_view('side')
    v2.customize.stage.set_hover('side_2')
    shot('A-hover-side')
    v2.customize.stage.set_hover(None)
    v2.select_profile('wow')
    v2.customize.set_layer(True)
    shot('A-hypershift')
    v2.customize.toggle_list()
    shot('A-button-list')
    v2.customize.toggle_list()
    v2.customize.set_layer(False)
    v2.select_profile('default')

    def capture(dialog):
        dialog.show()
        settle()
        base = window.grab()
        painter = QPainter(base)
        offset = dialog.geometry().topLeft() - window.geometry().topLeft()
        painter.drawPixmap(QPoint(offset.x(), offset.y()), dialog.grab())
        painter.end()
        base.save(str(args.out / 'A-editor.png'))
        print('saved A-editor', dialog.geometry(), window.geometry())
        dialog.hide()
        return 0
    ActionDialog.exec = capture
    settle()
    v2.customize.stage.picked.emit('side_1')
    window.show_tab(MODELS[1])
    v3.customize.set_view('top')
    shot('A-v3-top')
    v3.customize.set_view('side')
    v3.customize.set_layer(True)
    shot('A-v3-side-hypershift')
    v3.customize.set_layer(False)
    for sub in ('perf', 'mem', 'status'):
        v3.show_sub(sub)
        shot(f'A-v3-{sub}')
    v3.show_sub('cust')
    window.show_tab('profiles')
    window.profiles_page.selected = 'wow'
    window.profiles_page.refresh()
    shot('A-profiles')
    window.profiles_page.map_layer.select('hs', emit=True)
    window.profiles_page.map_mouse.select(MODELS[1], emit=True)
    shot('A-profiles-v3-hs')
    window.show_tab('macros')
    shot('A-macros')
    window.show_tab('settings')
    shot('A-settings')
    window.close()
    empty = temp / 'no-pictures'
    empty.mkdir()
    bare = LayoutAWindow(ProfileStore(store_path), images=DeviceImages(override=empty, cache=empty), download=False)
    bare.service.timer.stop()
    bare.service.send = lambda *a, **k: None
    bare.service.status(status({'address': '', 'app_class': '', 'title': '', 'executable': ''}))
    bare.move(0, 0)
    bare.show()
    settle()
    bare.grab().save(str(args.out / 'A-no-pictures.png'))
    print('saved A-no-pictures')
    bare.close()


if __name__ == '__main__':
    main()
