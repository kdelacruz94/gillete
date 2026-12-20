"""Native service controls; opening this panel never enables a mouse."""

import asyncio
from dataclasses import dataclass
import json
import subprocess
import sys

from PySide6.QtCore import QEvent, QObject, QProcess, QTimer, Qt, Signal
from PySide6.QtNetwork import QLocalSocket
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QTextEdit, QVBoxLayout, QWidget

from .battery import view as battery_view
from .gui_hardware import HardwareJob
from .model import MODELS
from .profiles import default_path
from .service import request, socket_path
from .profile_selection import Selection, select as select_profile


SERVICE_UNIT = 'gillete.service'


class HyperShiftMonitor(QObject):
    """Watch only while the editor is visible, including when opened mid-hold."""
    changed = Signal(str, bool)

    def __init__(self, window):
        super().__init__(window)
        self.held = set()
        self.socket = QLocalSocket(self)
        self.socket.setReadBufferSize(4096)
        self.socket.connected.connect(self.subscribe)
        self.socket.readyRead.connect(self.read_state)
        self.socket.disconnected.connect(self.clear)
        window.installEventFilter(self)
        window.service.updated.connect(self.service_updated)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Show:
            self.watch()
        elif event.type() == QEvent.Type.Hide:
            self.stop()
        return False

    def service_updated(self, status):
        # The regular status poll can reconnect us after a service restart.
        # Never replay its older snapshot over a newer press or release.
        parent = self.parent()
        if status is None:
            self.stop()
        elif isinstance(parent, QWidget) and parent.isVisible() and 'hypershift_held' in status['devices'][MODELS[0]]:
            self.watch()

    def watch(self):
        if self.socket.state() == QLocalSocket.LocalSocketState.UnconnectedState:
            self.socket.connectToServer(str(socket_path()))

    def subscribe(self):
        store = getattr(self.parent(), 'store', None)
        if store is None:
            return
        request = {'command': 'watch-hypershift', 'config_path': str(store.path.resolve())}
        self.socket.write((json.dumps(request) + '\n').encode())

    def read_state(self):
        latest = None
        while self.socket.canReadLine():
            try:
                reply = json.loads(bytes(self.socket.readLine().data()))
                models = reply.get('result') if isinstance(reply, dict) and reply.get('ok') else None
                if not isinstance(models, list) or any(model not in MODELS for model in models):
                    return self.stop()
                latest = set(models)
            except (ValueError, RecursionError):
                return self.stop()
        if self.socket.bytesAvailable() >= self.socket.readBufferSize():
            return self.stop()
        if latest is not None:
            self.update_held(latest)

    def update_held(self, models):
        changed = self.held ^ models
        self.held = models
        for model in changed:
            self.changed.emit(model, model in models)

    def clear(self):
        self.update_held(set())

    def stop(self):
        self.socket.abort()
        self.clear()


def user_systemctl(*arguments):
    """Run `systemctl --user`; returns (exit status, message), with status None if it could not run."""
    try:
        result = subprocess.run(['systemctl', '--user', *arguments], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, str(error)
    return result.returncode, result.stderr.strip() or result.stdout.strip()


@dataclass(frozen=True)
class ServiceStart:
    ok: bool
    message: str


STARTING = 'Starting service… Saved startup mouse choices will apply.'


def start_service_process(path):
    """Start the daemon for this profile file. Runs systemctl, so call it off the GUI thread.

    On the default profile file the installed user unit runs the daemon, so
    systemd restarts it after a crash and stops it in order at logout. An
    alternate --config, or no installed unit, keeps the detached spawn.
    """
    if path.resolve() == default_path().resolve() and user_systemctl('cat', SERVICE_UNIT)[0] == 0:
        status, message = user_systemctl('start', SERVICE_UNIT)
        if status == 0:
            return ServiceStart(True, STARTING)
        return ServiceStart(False, f'Could not start {SERVICE_UNIT}'
                            + (f' (systemctl exit status {status})' if status is not None else '')
                            + (f': {message}' if message else '.'))
    ok, _ = QProcess.startDetached(sys.executable, ['-m', 'gillete.cli', '--config', str(path), 'daemon'])
    return ServiceStart(True, STARTING) if ok else ServiceStart(False, 'Could not start the service.')


class ServicePanel(QWidget):
    updated = Signal(object)
    command_finished = Signal(str, object)
    command_failed = Signal(str, str)  # A request that raised or that the service refused.

    POLL_VISIBLE_MS = 1000
    POLL_HIDDEN_MS = 30_000

    def __init__(self, store, parent=None):
        super().__init__(parent)
        self.store = store
        self.job = None
        self.stop_jobs = []
        self.last = None
        self.last_error = ''
        self.pending = []
        layout = QVBoxLayout(self)
        self.profile_names = {}
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        label = QLabel('Runs program profiles, macros and repeat actions while the editor is closed. '
                       'Pause other remappers before enabling a mouse. Live remapping is still being validated.')
        label.setWordWrap(True)
        layout.addWidget(label)
        tools = QHBoxLayout()
        self.start_button = QPushButton('Start service')
        self.start_button.setProperty('primary', True)
        self.start_button.clicked.connect(self.start_service)
        tools.addWidget(self.start_button)
        self.stop_button = stop = QPushButton('Stop actions')
        stop.setToolTip('Stop all software actions immediately, keeping the service running.')
        stop.clicked.connect(self.stop_actions)
        tools.addWidget(stop)
        self.quit_button = quit_button = QPushButton('Stop service')
        quit_button.setToolTip('Stop remapping on both mice until the service starts again.')
        for button in (stop, quit_button):
            button.setEnabled(False)
        self.updated.connect(self.update_buttons)
        quit_button.clicked.connect(lambda: self.send('shutdown'))
        tools.addWidget(quit_button)
        layout.addLayout(tools)
        self.labels, self.enable, self.disable = {}, {}, {}
        for model, name in zip(MODELS, ('Naga V2 HyperSpeed', 'Naga V3 Pro')):
            row = QHBoxLayout()
            self.labels[model] = QLabel(name + ' — disabled')
            self.labels[model].setWordWrap(True)
            self.labels[model].setTextFormat(Qt.TextFormat.PlainText)
            row.addWidget(self.labels[model], 1)
            for text, target, action in (('Enable', self.enable, 'enable'),
                                         ('Disable', self.disable, 'disable')):
                target[model] = QPushButton(text)
                target[model].setAccessibleName(f'{text} software control for {name}')
                target[model].setEnabled(False)
                target[model].clicked.connect(lambda _checked=False, m=model, a=action: self.send(a, m))
                row.addWidget(target[model])
            layout.addLayout(row)
        self.info = QTextEdit()
        self.info.setReadOnly(True)
        self.info.setAccessibleName('Service details and errors')
        self.info.setPlaceholderText('Start the service to check focus, suspend and emergency stop status.')
        layout.addWidget(self.info)
        self.timer = QTimer(self)
        self.timer.setInterval(self.POLL_VISIBLE_MS)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        self._window_visible = True

    def set_window_visible(self, visible: bool):
        """Poll every second while shown; back off to 30 s while hidden in the tray."""
        visible = bool(visible)
        was_visible = self._window_visible
        self._window_visible = visible
        target = self.POLL_VISIBLE_MS if visible else self.POLL_HIDDEN_MS
        if self.timer.interval() != target:
            self.timer.setInterval(target)
        if visible and not was_visible and self.timer.isActive():
            self.poll()

    def update_buttons(self, status):
        self.stop_button.setEnabled(status is not None)
        self.quit_button.setEnabled(status is not None)
        if status is None:
            for label in self.labels.values():
                label.setToolTip('')

    def start_service(self):
        # Repeated desktop/manual launches reuse the current daemon. Only an
        # absent socket starts a process; timeouts and config conflicts do not.
        self.send('ensure-service')

    def spawn_service(self):
        """Synchronous start, for callers already off the GUI thread; the panel's own path is ensure-service."""
        self.service_started(start_service_process(self.store.path))

    def service_started(self, result):
        self.info.setPlainText(result.message)
        if not result.ok:
            self.command_failed.emit('ensure-service', result.message)

    def poll(self):
        self.send('status', quiet=True)

    def send(self, command, model=None, quiet=False, profile=None):
        if self.job is not None:
            if not quiet:
                item = (command, model, quiet, profile)
                if item not in self.pending:
                    self.pending.append(item)
            return
        async def run():
            if command == 'pin':
                return await select_profile(self.store, model, None if profile is None else profile)
            try:
                return await request('status' if command == 'ensure-service' else command,
                                     model=model, profile=profile, config_path=self.store.path)
            except (FileNotFoundError, ConnectionRefusedError):
                if command == 'ensure-service':
                    # No daemon: start one here, on the job's thread, so systemctl never blocks the window.
                    return start_service_process(self.store.path)
                raise
        self.job = HardwareJob(lambda: asyncio.run(run()), self)
        self.job.succeeded.connect(lambda data: self.succeeded(command, data))
        self.job.failed.connect(lambda error: self.failed(error, quiet, command))
        self.job.finished.connect(self.finished)
        self.job.start()

    def finished(self):
        if self.job is not None:
            self.job.deleteLater()
            self.job = None
        if self.pending:
            command, model, quiet, profile = self.pending.pop(0)
            self.send(command, model, quiet, profile)

    def succeeded(self, command, data):
        if command == 'ensure-service' and isinstance(data, ServiceStart):
            self.service_started(data)
            return
        if command == 'pin' and isinstance(data, Selection):
            if data.status is not None:
                self.status(data.status)
            else:
                self.last = None
                self.last_error = ''
                self.start_button.setEnabled(True)
                for model in MODELS:
                    self.enable[model].setEnabled(False)
                    self.disable[model].setEnabled(False)
                    self.labels[model].setText(model.replace('_', ' ').title() + ' — service not running')
                self.updated.emit(None)
                self.info.setPlainText('Profile preference saved locally. The background service is not running; software control was not activated.')
            self.command_finished.emit(command, data.status)
            return
        if command == 'shutdown':
            self.last = None
            self.last_error = ''
            self.start_button.setEnabled(True)
            for model in MODELS:
                self.enable[model].setEnabled(False)
                self.disable[model].setEnabled(False)
                self.labels[model].setText(model.replace('_', ' ').title() + ' — service stopping')
            self.info.setPlainText('Background service stopping…')
            self.updated.emit(None)
            self.command_finished.emit(command, None)
            return
        self.status(data)
        self.command_finished.emit(command, data)

    def stop_actions(self):
        """Send stop-actions at once on its own request, never queued behind another one."""
        job = HardwareJob(lambda: asyncio.run(request('stop-actions', config_path=self.store.path)), self)
        job.succeeded.connect(self.stop_succeeded)
        job.failed.connect(lambda error: self.failed(error, False, 'stop-actions'))
        job.finished.connect(lambda: self.stop_finished(job))
        self.stop_jobs.append(job)
        job.start()

    def stop_succeeded(self, data):
        self.status(data)
        self.command_finished.emit('stop-actions', data)

    def stop_finished(self, job):
        if job in self.stop_jobs:
            self.stop_jobs.remove(job)
        job.deleteLater()

    def failed(self, error, quiet, command=''):
        self.last_error = error
        if quiet:
            if self.last is not None:
                self.info.setPlainText('Lost contact with the background service. ' + error)
            self.last = None
            self.start_button.setEnabled(True)
            for model in MODELS:
                self.enable[model].setEnabled(False)
                self.disable[model].setEnabled(False)
                self.labels[model].setText(model.replace('_', ' ').title() + ' — service status unavailable')
            self.updated.emit(None)
        else:
            self.info.setPlainText(error)
            self.command_failed.emit(command, error)

    def status(self, data):
        self.last = data
        self.last_error = ''
        self.start_button.setEnabled(False)
        lines = ['Focus monitoring: ' + ('refreshing active window' if data.get('focus_pending') and data['focus_available'] else
                                        'ready' if data['focus_available'] else data['focus_error'] or 'unavailable'),
                 'Suspend monitoring: ' + ('ready' if data['suspend_monitor'] else 'unavailable')]
        if data.get('emergency_shortcut'):
            lines.append('Active emergency stop: ' + data['emergency_shortcut'])
        elif data.get('emergency_shortcut_configured'):
            lines.append('Emergency stop when enabling: ' + data['emergency_shortcut_configured'])
        if data.get('emergency_shortcut_restart_required'):
            lines.append('Saved emergency shortcut: ' + data['emergency_shortcut_saved']
                         + ' — stop and restart the background service to apply.')
        for model, name in zip(MODELS, ('Naga V2 HyperSpeed', 'Naga V3 Pro')):
            state = data['devices'][model]
            retry = state.get('retry_in_ms', 0)
            phase = ('waking up' if state['active'] and state.get('waking') else
                     'asleep' if state['active'] and state.get('sleeping') else
                     'active' if state['active'] else
                     'reconnects when the mouse is used' if state['requested'] and state.get('retry_on_input') else
                     f'retrying in {(retry + 999) // 1000}s' if state['requested'] and retry else
                     'waiting to reconnect' if state['requested'] and state['error'] else
                     'starting' if state['requested'] else
                     'waiting for desktop' if model in data.get('startup_pending', []) else 'disabled')
            profile = self.profile_names.get(state['profile'], state['profile'])
            level = battery_view(model, state)
            self.labels[model].setToolTip(level.detail)
            self.labels[model].setText(f"{name} · {phase}" + (f" · {level.label}" if level.label else '')
                                       + f"\n{state['mode'].title()}"
                                       + (f" · {profile}" if profile else ''))
            self.enable[model].setEnabled(not state['requested'])
            self.disable[model].setEnabled(state['requested'] or state['active'])
            if state['error']:
                lines.append(f"{name}: {state['error']}")
            if state.get('action_error'):
                lines.append(f"{name}: {state['action_error']}")
        if data['configuration_error']:
            lines.append('Configuration: ' + data['configuration_error'])
        if data.get('preference_warning'):
            lines.append(data['preference_warning'])
        details = '\n'.join(lines)
        if self.info.toPlainText() != details:
            self.info.setPlainText(details)
        self.updated.emit(data)

    def shutdown_ui(self):
        self.timer.stop()
        self.pending.clear()
        if self.job is not None:
            self.job.wait()
        for job in list(self.stop_jobs):
            job.wait()
