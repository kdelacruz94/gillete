"""Tray icon and menu shared by the editor windows.

A window using this mixin provides ``store``, ``config``, ``service`` (a
ServicePanel), ``hardware`` (a HardwarePanel) and ``diagnostics`` (a
DiagnosticsPanel), and optionally ``discovered``, its latest device list.
"""

import asyncio
from typing import TYPE_CHECKING, Any

from PySide6.QtGui import QActionGroup, QIcon
from PySide6.QtWidgets import QApplication, QMainWindow, QMenu, QMessageBox, QSystemTrayIcon

from .battery import view as battery_view
from .gui_hardware import HardwareJob
from .model import MODELS
from .profile_status import mouse_state
from .service import request as service_request


if TYPE_CHECKING:
    class _TrayHost(QMainWindow):
        store: Any
        config: Any
        service: Any
        hardware: Any
        diagnostics: Any
        discovered: Any
        tray: QSystemTrayIcon | None
        tray_menu: QMenu
        _tray_job: HardwareJob | None
else:
    _TrayHost = object


class TrayMenu(_TrayHost):
    def install_tray(self):
        self.tray = None
        self._tray_job = None
        self.tray_menu = QMenu(self)
        self.tray_menu.aboutToShow.connect(self.populate_tray_menu)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(QIcon.fromTheme("input-mouse", self.windowIcon()), self)
            self.tray.setToolTip("Gillete — profile editor (service not active)")
            self.tray.setContextMenu(self.tray_menu)
            self.tray.activated.connect(self._tray_activated)
            self.tray.show()
            app = QApplication.instance()
            if isinstance(app, QApplication):
                app.setQuitOnLastWindowClosed(False)

    def _tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self.open_from_tray()

    def open_from_tray(self):
        if self.isMaximized():
            self.showMaximized()
        else:
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def tray_state(self, model):
        discovered = getattr(self, 'discovered', None)
        return mouse_state(self.service.last, model, self.diagnostics.devices if discovered is None else discovered)

    def populate_tray_menu(self):
        if self.service.timer.isActive():
            self.service.poll()
        menu = self.tray_menu
        menu.clear()
        menu.addAction('Open Gillete', self.open_from_tray)
        try:
            config = self.store.read()
        except (ValueError, OSError) as error:
            menu.addAction('Cannot read profiles: ' + str(error)).setEnabled(False)
            config = self.config
        menu.addSeparator()
        for model, name in zip(MODELS, ('Naga V2 HyperSpeed', 'Naga V3 Pro')):
            pinned = config.pinned.get(model)
            mode = 'Pinned: ' + config.profiles[pinned].name if pinned else 'Automatic'
            summary = self.tray_state(model)
            # The pin is only a preference: say when the mouse is not being remapped.
            suffix = '' if summary.level == 'active' else ' (error)' if summary.level == 'error' else ' (inactive)'
            state = self.service.last['devices'][model] if self.service.last else None
            level = battery_view(model, state)
            if level.label:
                name += f' · {level.label}'
            active_id = state['profile'] if state else None
            active_name = (config.profiles[active_id].name if active_id in config.profiles
                           else (active_id or ''))
            if not pinned and state and state['active'] and active_name:
                mode += ' · ' + active_name
            submenu = menu.addMenu(f'{name} — {mode}{suffix}'.replace('&', '&&'))
            submenu.setToolTip(summary.headline)
            group = QActionGroup(submenu)
            group.setExclusive(True)
            for label, identifier in [('Automatic', None), *[(p.name, p.id) for p in config.profiles.values()]]:
                action = submenu.addAction(label.replace('&', '&&'))
                action.setData(identifier or 'automatic')
                action.setCheckable(True)
                action.setChecked(identifier == pinned)
                group.addAction(action)
                action.triggered.connect(lambda _checked=False, m=model, p=identifier: self.select_pin(m, p))
            submenu.addSeparator()
            awake_wireless = (
                bool(state and state.get('active') and not state.get('sleeping'))
                and isinstance(state.get('transport'), dict)
                and state['transport'].get('product') in (0xB4, 0xE8)
            )
            if awake_wireless:
                if model == MODELS[1]:
                    wheel_menu = submenu.addMenu('Wheel mode')
                    for wlabel, wmode in (('Tactile', 'tactile'), ('Free-spin', 'free_spin'), ('Smart-Reel', 'smart_reel')):
                        waction = wheel_menu.addAction(wlabel)
                        waction.triggered.connect(
                            lambda _checked=False, m=model, mode=wmode:
                            self._tray_rpc('extras-apply', m, {'wheel_mode': mode})
                        )
                preset_action = submenu.addAction('Apply max-battery preset')
                preset_action.triggered.connect(
                    lambda _checked=False, m=model:
                    self._tray_rpc('power-apply', m, {'preset': 'max-battery'})
                )
                submenu.addSeparator()
            detail = 'Active: ' + active_name if state and state['active'] else summary.headline
            submenu.addAction(detail.replace('&', '&&')).setEnabled(False)
            enabled = state and (state['requested'] or state['active'])
            command = 'disable' if enabled else 'enable'
            control = submenu.addAction('Disable software control' if enabled else 'Enable software control')
            control.setEnabled(state is not None)
            control.triggered.connect(lambda _checked=False, m=model, c=command: self.service.send(c, m))
        menu.addSeparator()
        if self.service.last is None:
            menu.addAction('Start background service', self.service.start_service)
        stop = menu.addAction('Stop all software actions', self.service.stop_actions)
        stop.setEnabled(self.service.last is not None)
        menu.addAction('Quit editor', self.request_quit)

    def select_pin(self, model, identifier):
        # A missing cached status is not proof the daemon is absent. The worker
        # requests live validation or interlocks a genuinely offline save.
        self.service.send('pin', model, profile=identifier)

    def _tray_rpc(self, command: str, model: str, settings: dict):
        if getattr(self, '_tray_job', None) is not None:
            return
        store_path = self.store.path
        job = HardwareJob(
            lambda: asyncio.run(service_request(command, model=model, settings=settings, config_path=store_path)),
            self,
        )
        def done():
            job.deleteLater()
            self._tray_job = None
        job.finished.connect(done)
        self._tray_job = job
        job.start()

    def confirm_quit(self):
        """Whether quitting may go ahead; a window with unsaved work asks first."""
        return True

    def request_quit(self):
        active_check = getattr(self, 'has_active_jobs', None)
        busy = active_check() if callable(active_check) else self.hardware.busy
        if busy or getattr(self, '_tray_job', None) is not None:
            QMessageBox.information(self, "Mouse operation in progress", "Wait for the current mouse operation to finish before quitting.")
        elif self.confirm_quit():
            app = QApplication.instance()
            if app is not None:
                app.quit()
