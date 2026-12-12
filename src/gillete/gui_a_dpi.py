"""The DPI card on a mouse's Performance page, live through the running service.

It reads the mouse only when the page is shown, on Refresh and after a change:
never on a timer, so having the window open costs the mouse no radio traffic.
"""

import asyncio
from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QDialog, QHBoxLayout, QPushButton, QSpinBox, QWidget

from .gui_a_parts import card, push, restyle, text
from .gui_hardware import HardwareJob
from .gui_settings import SettingsDialog
from .service import request


def draft_json(draft):
    """A SettingsDraft as the service request carries it."""
    listed = lambda pair: None if pair is None else list(pair)
    return {'dpi': listed(draft.dpi),
            'stages': None if draft.stages is None else [list(pair) for pair in draft.stages],
            'active': draft.active, 'polling': draft.polling}


def dpi_label(pair):
    x, y = pair
    return f'{x} DPI' if x == y else f'{x} × {y} DPI'


class DpiCard:
    """Current DPI, its stages, an exact value and whether to keep it."""

    def __init__(self, tab):
        self.tab, self.model = tab, tab.model
        self.view = None
        self.job = None
        self.was_connected = False
        self.frame, layout = card('DPI', 'Changes apply to the mouse right away. Gillete reads the mouse only '
                                         'when this page opens or you choose Refresh.')
        self.summary = text(wrap=True)
        layout.addWidget(self.summary)
        self.stages_row = QWidget()
        self.stages_layout = QHBoxLayout(self.stages_row)
        self.stages_layout.setContentsMargins(0, 0, 0, 0)
        self.stages_layout.setSpacing(6)
        self.stage_buttons = []
        layout.addWidget(self.stages_row)
        exact = QHBoxLayout()
        exact.setSpacing(8)
        exact.addWidget(text('Exact DPI'))
        self.exact = QSpinBox()
        self.exact.setRange(100, 30000)
        self.exact.setSingleStep(50)
        self.exact.setAccessibleName('Exact DPI')
        exact.addWidget(self.exact)
        self.set_button = push('Set', self.set_exact, small=True)
        exact.addWidget(self.set_button)
        exact.addStretch(1)
        layout.addLayout(exact)
        self.keep = QCheckBox('Put this DPI back whenever the mouse reconnects')
        self.keep.setToolTip('While Gillete is not in control (the mouse just switched on or is still waking), '
                             'the mouse’s own DPI buttons change its DPI. Gillete sets it back when it reconnects.')
        self.keep.clicked.connect(self.keep_clicked)
        layout.addWidget(self.keep)
        self.keep_note = text(muted=True, small=True, wrap=True)
        layout.addWidget(self.keep_note)
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.refresh_button = push('Refresh', self.refresh, small=True)
        actions.addWidget(self.refresh_button)
        self.advanced = push('Stages and polling…', self.edit_stages, small=True)
        actions.addWidget(self.advanced)
        actions.addStretch(1)
        layout.addLayout(actions)
        self.message = text(muted=True, small=True, wrap=True)
        layout.addWidget(self.message)
        self.show_view(None)

    # ---- service ------------------------------------------------------------------------------
    def status_changed(self, visible):
        """Read once when the mouse connects while the page shows; forget the read when it goes."""
        connected = self.connected()
        if connected and not self.was_connected and visible:
            self.refresh()
        elif not connected and self.was_connected:
            self.show_view(None)
        self.was_connected = connected

    def connected(self):
        status = self.tab.window.service.last
        state = status['devices'][self.model] if status else None
        return bool(state and state.get('active'))

    def send(self, command, settings=None, message='Reading the mouse…'):
        if self.job is not None:
            return
        store = self.tab.window.service.store
        model = self.model
        self.job = HardwareJob(lambda: asyncio.run(request(command, model=model, settings=settings,
                                                           config_path=store.path)), self.frame)
        self.job.succeeded.connect(self.received)
        self.job.failed.connect(self.failed)
        self.job.finished.connect(self.finished)
        self.message.setText(message)
        self.set_enabled(False)
        self.job.start()

    def refresh(self):
        if not self.connected():
            self.show_view(None)
            return
        self.send('settings-read')

    def received(self, view):
        self.message.setText('')
        if 'dpi' in view:
            self.show_view(view)
        elif self.view is not None:
            self.view.update(keep_dpi=view.get('keep_dpi'), saved_dpi=view.get('saved_dpi'),
                             warning=view.get('warning'))
            self.show_view(self.view)

    def failed(self, error):
        # A click changes a checkable button before the service replies.
        # Leave only the last confirmed selection checked on failure.
        if self.view is not None:
            self.show_view(self.view)
        self.message.setText(error)

    def finished(self):
        self.job.deleteLater()
        self.job = None
        self.set_enabled(True)

    def apply(self, draft, message):
        if self.view is None:
            return
        self.send('settings-apply', {'reviewed': self.view['settings'], 'draft': draft}, message)

    # ---- actions ------------------------------------------------------------------------------
    def choose_stage(self, index, pair):
        self.apply({'active': index, 'dpi': list(pair)}, f'Selecting stage {index} ({dpi_label(pair)})…')

    def set_exact(self):
        value = self.exact.value()
        self.apply({'dpi': [value, value]}, f'Setting {value} DPI…')

    def keep_clicked(self, checked):
        self.send('dpi-keep', {'keep': bool(checked)}, 'Saving…')

    def edit_stages(self):
        if self.view is None:
            return
        snapshot = SimpleNamespace(model=self.model, product=self.view['product'], settings=self.view['settings'])
        dialog = SettingsDialog(snapshot, self.frame)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.draft is not None:
            self.apply(draft_json(dialog.draft), 'Saving DPI stages and polling…')

    # ---- display ------------------------------------------------------------------------------
    def set_enabled(self, enabled):
        live = enabled and self.view is not None and self.view.get('writable', True)
        for widget in (*self.stage_buttons, self.exact, self.set_button, self.advanced):
            widget.setEnabled(live)
        self.keep.setEnabled(enabled and self.view is not None)
        self.refresh_button.setEnabled(enabled)

    def show_view(self, view):
        self.view = view
        for button in self.stage_buttons:
            self.stages_layout.removeWidget(button)
            button.deleteLater()
        self.stage_buttons = []
        if view is None:
            self.summary.setText('Gillete isn’t controlling this mouse right now, so its DPI can’t be read here. '
                                 'Move the mouse to wake it, or take it over on the Status tab, then choose Refresh.')
            self.stages_row.setVisible(False)
            self.keep_note.setText('')
            self.set_enabled(self.job is None)
            return
        current, stages = tuple(view['dpi']), view['stages']
        polling = f" · polling {view['polling']} Hz" if view.get('polling') else ''
        active = stages['active']
        at_stage = tuple(stages['values'][active - 1]) == current
        stage = (f" · stage {active} of {len(stages['values'])}" if at_stage
                 else f' · custom DPI, stepping from stage {active}')
        self.summary.setText(f'Now: {dpi_label(current)}{stage}{polling}')
        for index, pair in enumerate(stages['values'], 1):
            button = QPushButton(dpi_label(pair).replace(' DPI', ''))
            button.setCheckable(True)
            button.setChecked(at_stage and index == active)
            button.setProperty('seg', True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setToolTip(f'Stage {index}: {dpi_label(pair)}')
            button.clicked.connect(lambda _checked=False, i=index, p=tuple(pair): self.choose_stage(i, p))
            restyle(button)
            self.stages_layout.addWidget(button)
            self.stage_buttons.append(button)
        self.stages_row.setVisible(True)
        self.exact.setMaximum(view.get('dpi_max', 30000))
        self.exact.setValue(current[0])
        self.keep.setChecked(bool(view.get('keep_dpi')))
        saved = view.get('saved_dpi')
        if not view.get('keep_dpi'):
            note = 'Off: after a reconnect the mouse keeps whatever DPI it has.'
        elif saved:
            note = f'Gillete puts back {dpi_label(saved)}: the last DPI set here or with a mapped DPI button.'
        else:
            note = 'Gillete puts back the next DPI you set here or with a mapped DPI button.'
        self.keep_note.setText(note)
        if view.get('warning'):
            self.message.setText(view['warning'])
        elif not view.get('writable', True):
            self.message.setText('On the USB-C cable the DPI can be read but not yet changed here.')
        self.set_enabled(self.job is None)
