"""Tray icon and menu shared by the editor windows.

A window using this mixin provides ``store``, ``config``, ``service`` (a
ServicePanel), ``hardware`` (a HardwarePanel), ``diagnostics`` (a DiagnosticsPanel),
``saved_profiles()``, ``say(message, error=...)`` and ``has_active_jobs()``,
and optionally ``discovered``, its latest device list.
"""

import asyncio
from dataclasses import dataclass
import html
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QTimer
from PySide6.QtGui import QAction, QActionGroup, QIcon
from PySide6.QtWidgets import QApplication, QMainWindow, QMenu, QMessageBox, QSystemTrayIcon

from .battery import view as battery_view
from .gui_jobs import HardwareJob
from .gui_widgets import empty_menu, literal, plain
from .mapping_view import MODEL_NAMES
from .model import MODELS
from .profile_status import mouse_state
from .control_client import ChangeSaved, may_have_changed, request as service_request


TRAY_WAIT_MS, TRAY_CHECK_MS = 20_000, 500


@dataclass
class TrayMouse:
    """One mouse's part of the open menu."""
    menu: QMenu
    pinned: str | None
    awake: list[QAction]  # Only for a mouse that is awake and on its receiver.
    detail: QAction
    enable: QAction
    disable: QAction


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
        tray_mice: dict[str, TrayMouse]
        tray_names: dict[str, str]
        tray_start: QAction
        tray_stop: QAction
        _tray_job: HardwareJob | None

        def say(self, message, *, undo=None, error=False): ...
        def has_active_jobs(self) -> bool: ...
        def saved_profiles(self) -> Any: ...
else:
    _TrayHost = object


class TrayMenu(_TrayHost):
    def install_tray(self):
        self.tray = None
        self._tray_job = None
        self.tray_menu = QMenu(self)
        self.tray_mice = {}
        self.tray_menu.aboutToShow.connect(self.populate_tray_menu)
        # With the window hidden the last answer can be half a minute old. The menu asks for a new one.
        self.service.updated.connect(lambda _status: self.refresh_tray_menu())
        self.find_tray()

    def find_tray(self) -> bool:
        """Show the tray icon if the desktop has a tray by now."""
        if self.tray is None and QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(QIcon.fromTheme("input-mouse", self.windowIcon()), self)
            self.tray.setToolTip("Gillete — profile editor (service not active)")
            self.tray.setContextMenu(self.tray_menu)
            self.tray.activated.connect(self._tray_activated)
            self.tray.show()
            app = QApplication.instance()
            if isinstance(app, QApplication):
                app.setQuitOnLastWindowClosed(False)
        return self.tray is not None

    def start_in_tray(self, waited=0):
        """Stay in the background. At login the bar with the tray may start later than this program;
        without one after a while, show the window, which could not be reached otherwise."""
        if self.isVisible() or self.find_tray():
            return
        if waited >= TRAY_WAIT_MS:
            self.show()
        else:
            QTimer.singleShot(TRAY_CHECK_MS, self, lambda: self.start_in_tray(waited + TRAY_CHECK_MS))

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
        return mouse_state(self.service.last, model, self.diagnostics.devices if discovered is None else discovered,
                           self.service.trouble)

    def populate_tray_menu(self):
        menu = self.tray_menu
        self.tray_mice = {}
        empty_menu(menu)
        menu.addAction('Open Gillete', self.open_from_tray)
        try:
            config = self.saved_profiles()
        except (ValueError, OSError) as error:
            menu.addAction('Cannot read profiles: ' + str(error)).setEnabled(False)
            config = self.config
        menu.addSeparator()
        for model in MODELS:
            pinned = config.pinned.get(model)
            submenu = menu.addMenu('')
            group = QActionGroup(submenu)
            group.setExclusive(True)
            for label, identifier in [('Automatic', None), *[(p.name, p.id) for p in config.profiles.values()]]:
                action = submenu.addAction(literal(label))
                action.setData(identifier or 'automatic')
                action.setCheckable(True)
                action.setChecked(identifier == pinned)
                group.addAction(action)
                action.triggered.connect(lambda _checked=False, m=model, p=identifier: self.select_pin(m, p))
            submenu.addSeparator()
            awake = []
            if model == MODELS[1]:
                wheel_menu = submenu.addMenu('Wheel mode')
                awake.append(wheel_menu.menuAction())
                for wlabel, wmode in (('Tactile', 'tactile'), ('Free-spin', 'free_spin'), ('Smart-Reel', 'smart_reel')):
                    waction = wheel_menu.addAction(wlabel)
                    waction.triggered.connect(
                        lambda _checked=False, m=model, mode=wmode:
                        self._tray_rpc('extras-apply', m, {'wheel_mode': mode}, 'Wheel mode')
                    )
            preset_action = submenu.addAction('Apply max-battery preset')
            preset_action.triggered.connect(
                lambda _checked=False, m=model:
                self._tray_rpc('power-apply', m, {'preset': 'max-battery'}, 'Max-battery preset')
            )
            awake += preset_action, submenu.addSeparator()
            detail = submenu.addAction('')
            detail.setEnabled(False)
            enable, disable = (submenu.addAction(text, lambda m=model, c=command: self.service.send(c, m))
                               for text, command in (('Enable software control', 'enable'),
                                                     ('Disable software control', 'disable')))
            self.tray_mice[model] = TrayMouse(submenu, pinned, awake, detail, enable, disable)
        menu.addSeparator()
        self.tray_start = menu.addAction('Start background service', self.service.start_service)
        self.tray_stop = menu.addAction('Stop all software actions', self.service.stop_actions)
        menu.addAction('Quit editor', self.request_quit)
        self.tray_names = {profile.id: profile.name for profile in config.profiles.values()}
        self.refresh_tray_menu()
        if self.service.timer.isActive():
            self.service.poll()

    def refresh_tray_menu(self):
        """Put what the service last said into the menu, which may be open. Its entries stay where they are."""
        if not self.tray_mice:
            return
        for model, mouse in self.tray_mice.items():
            name, names = MODEL_NAMES[model], self.tray_names
            mode = 'Pinned: ' + names[mouse.pinned] if mouse.pinned else 'Automatic'
            summary = self.tray_state(model)
            # The pin is only a preference: say when the mouse is not being remapped.
            suffix = '' if summary.level == 'active' else ' (error)' if summary.level == 'error' else ' (inactive)'
            state = self.service.last['devices'][model] if self.service.last else None
            level = battery_view(model, state)
            if level.label:
                name += f' · {level.label}'
            active_id = state['profile'] if state else None
            active_name = names.get(active_id, active_id or '')
            if not mouse.pinned and state and state['active'] and active_name:
                mode += ' · ' + active_name
            mouse.menu.setTitle(literal(f'{name} — {mode}{suffix}'))
            mouse.menu.setToolTip(plain(summary.headline))
            mouse.detail.setText(literal('Active: ' + active_name if state and state['active'] else summary.headline))
            awake_wireless = (
                bool(state and state.get('active') and not state.get('sleeping'))
                and isinstance(state.get('transport'), dict)
                and state['transport'].get('product') in (0xB4, 0xE8)
            )
            for action in mouse.awake:
                action.setVisible(awake_wireless)
            enabled = bool(state and (state['requested'] or state['active']))
            mouse.enable.setVisible(not enabled)
            mouse.enable.setEnabled(state is not None)
            mouse.disable.setVisible(enabled)
        self.tray_start.setVisible(self.service.last is None)
        self.tray_stop.setEnabled(self.service.last is not None)

    def select_pin(self, model, identifier):
        # A missing cached status is not proof the daemon is absent. The worker
        # requests live validation or interlocks a genuinely offline save.
        self.service.send('pin', model, profile=identifier)

    def notify(self, message, *, error=False):
        """Say something that may not concern the page on screen, also when the window is hidden in the tray."""
        self.say(message, error=error)
        if self.tray is not None and (not self.isVisible() or self.isMinimized()):
            icon = QSystemTrayIcon.MessageIcon
            # Qt hands the text to the desktop as it is, and the desktop reads it as markup.
            self.tray.showMessage('Gillete', html.escape(message, quote=False), icon.Warning if error else icon.Information)

    def _tray_rpc(self, command: str, model: str, settings: dict, what: str):
        """Change a setting on a mouse from the tray menu, and say how that ended."""
        what = f'{what} on the {MODEL_NAMES[model]}'
        if self._tray_job is not None:
            self.notify(f'{what} was not changed: the previous change from the tray is still running.', error=True)
            return
        store_path = self.store.path
        job = HardwareJob(
            lambda: asyncio.run(service_request(command, model=model, settings=settings, config_path=store_path)),
            self,
        )

        def changed(view):
            self.mouse_changed(model, command, view)
            self.notify(f'{what} changed.')

        def failed(error):
            outcome = 'was not changed: '
            if may_have_changed(job.failure):
                self.mouse_changed(model, command, None)
                outcome = 'changed. ' if isinstance(job.failure, ChangeSaved) else 'may not have changed: '
            self.notify(f'{what} {outcome}{error}', error=True)

        def done():
            job.deleteLater()
            self._tray_job = None
        job.succeeded.connect(changed)
        job.failed.connect(failed)
        job.finished.connect(done)
        self._tray_job = job
        job.start()

    def mouse_changed(self, model, command, view):
        """The tray changed a setting of this mouse; a window that shows it has to follow. `view` is None when it is not known."""

    def confirm_quit(self):
        """Whether quitting may go ahead; a window with unsaved work asks first."""
        return True

    def request_quit(self):
        dialog = QApplication.activeModalWidget()
        if dialog is not None:
            # Quitting under an open dialog would lose what was entered there, without a question.
            dialog.raise_()
            dialog.activateWindow()
            if not isinstance(dialog, QMessageBox):
                QMessageBox.information(dialog, 'Finish this first', 'Save or cancel what is open here, then quit.')
        elif self.has_active_jobs() or self._tray_job is not None:
            QMessageBox.information(self, "Mouse operation in progress", "Wait for the current mouse operation to finish before quitting.")
        elif self.confirm_quit():
            app = QApplication.instance()
            if app is not None:
                app.quit()
