"""The DPI card on a mouse's Performance page, live through the running service.

It reads the mouse only when the page is shown, on Refresh and after a change:
never on a timer, so having the window open costs the mouse no radio traffic.
"""

import asyncio
from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QPushButton, QWidget

from .gui_a_parts import labelled, card, push, text
from .gui_jobs import HardwareJob
from .gui_settings import SettingsDialog
from .gui_widgets import announce, FocusReturn, report, restyle, run_dialog, SpinBox, tab_before
from .control_client import ChangeSaved, may_have_changed, request
from .mapping_view import MODEL_NAMES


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
        self.due = False  # The mouse connected and was not read since.
        self.disconnected_during_request = False
        self.unsaved = None  # Stages and polling that were entered and not saved, for the next time.
        self.refused = False  # The message says why a request failed.
        self.on_saved = None  # What to do once the mouse has what the running request changes.
        self.shown_exact = None  # What the exact value was set to here; another one was typed and not applied.
        self.frame, layout = card('Pointer sensitivity')
        self.focus = FocusReturn(self.frame)
        layout.setSpacing(13)
        self.summary = text(wrap=True)
        layout.addWidget(self.summary)
        self.tip = text(muted=True, small=True, wrap=True)
        layout.addWidget(self.tip)
        self.stages_row = QWidget()
        self.stages_layout = QHBoxLayout(self.stages_row)
        self.stages_layout.setContentsMargins(0, 0, 0, 0)
        self.stages_layout.setSpacing(6)
        self.stage_buttons = []
        layout.addWidget(self.stages_row)
        self.exact_row = QWidget()
        exact = QHBoxLayout(self.exact_row)
        exact.setContentsMargins(0, 0, 0, 0)
        exact.setSpacing(8)
        self.exact = SpinBox()
        self.exact.setRange(100, 30000)
        self.exact.setSingleStep(50)
        labelled(exact, 'Exact DPI', self.exact, 'Exact DPI')
        self.set_button = push('Apply DPI', self.set_exact, primary=True)
        exact.addWidget(self.set_button)
        exact.addStretch(1)
        layout.addWidget(self.exact_row)
        self.keep = QCheckBox('Restore this DPI on reconnect')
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
        self.message = text(wrap=True)
        self.message.setProperty('warning', True)
        layout.addWidget(self.message)
        self.show_view(None)

    # ---- service ------------------------------------------------------------------------------
    def status_changed(self, visible):
        """Read once each time the mouse connects, as soon as the page shows; forget the read when it goes."""
        connected = self.connected()
        if connected and not self.was_connected:
            self.due = True
        elif not connected and self.was_connected:
            self.disconnected_during_request = self.job is not None
            self.show_view(None)
        self.was_connected = connected
        if self.job is not None:
            return
        if connected and visible and self.due:
            self.refresh()
        elif self.view is None:
            self.update_idle_summary()

    def sleeping(self):
        status = self.tab.editor_window.service.last
        state = status['devices'][self.model] if status else None
        return bool(state and state.get('active') and state.get('sleeping'))

    def connected(self):
        status = self.tab.editor_window.service.last
        state = status['devices'][self.model] if status else None
        return bool(state and state.get('active') and not state.get('sleeping'))

    def update_idle_summary(self):
        if self.sleeping():
            self.summary.setText('This mouse is asleep. Move it to wake it and load its current DPI and polling.')
        elif self.connected():
            self.summary.setText('The DPI and polling of this mouse were not read yet.')
        else:
            self.summary.setText('Gillete isn’t controlling this mouse. Use the direct settings below or '
                                 'enable software control on Status.')

    def send(self, command, settings=None, message='Reading the mouse…', *, saved=None):
        if self.job is not None:
            return
        store = self.tab.editor_window.service.store
        model = self.model
        self.job = HardwareJob(lambda: asyncio.run(request(command, model=model, settings=settings,
                                                           config_path=store.path)),
                               self.frame, changes=command != 'settings-read')
        self.disconnected_during_request = False
        self.on_saved = saved
        self.job.succeeded.connect(self.received)
        self.job.failed.connect(self.failed)
        self.job.finished.connect(self.finished)
        self.refused = False
        self.message.setText(message)
        with self.focus.leaving():
            self.set_enabled(False)
        self.job.start()

    def refresh(self):
        if not self.connected():
            self.show_view(None)
            return
        if self.job is None:
            self.due = False
        if self.view is None:
            self.update_idle_summary()
        self.send('settings-read')

    def received(self, view):
        if self.on_saved is not None:
            self.on_saved()
        if self.disconnected_during_request:
            return
        self.message.setText('')
        if 'dpi' in view:
            self.show_view(view)
        elif self.view is not None:
            self.view.update(keep_dpi=view.get('keep_dpi'), saved_dpi=view.get('saved_dpi'),
                             warning=view.get('warning'))
            self.show_view(self.view)
        announce(self.frame, ' '.join(filter(None, (self.summary.text(), self.message.text()))))

    def failed(self, error):
        failure = self.job.failure if self.job is not None and self.job.changes else None
        saved = isinstance(failure, ChangeSaved)
        if saved and self.on_saved is not None:
            self.on_saved()
        if self.disconnected_during_request:
            if failure is not None:
                then = '' if saved else ' ' + self.still_entered()
                self.tab.editor_window.say(f'The {MODEL_NAMES[self.model]} disconnected while its settings were being changed. '
                                    f'{error.rstrip(".")}.{then}', error=True)
            return
        self.refused = True
        if failure is not None and may_have_changed(failure):
            # What this card shows may be out of date now. Read it again with the next status.
            self.show_view(None)
            self.due = True
        elif self.view is not None:
            # A click changes a checkable button before the service replies.
            # Leave only the last confirmed selection checked on failure.
            self.show_view(self.view)
        report(self.message, error, error=True)

    def still_entered(self):
        """What to do about values that were entered and did not reach the mouse."""
        if self.unsaved is not None:
            return f'Choose “{self.advanced.text()}” once it is back to try again with what you entered.'
        if self.exact_typed():
            return f'Choose “{self.set_button.text()}” once it is back to try again.'
        return 'Try again once it is back.'

    def finished(self):
        if self.job is not None:
            self.job.deleteLater()
            self.job = None
        self.on_saved = None
        self.set_enabled(True)
        self.focus.back()
        if self.disconnected_during_request and self.frame.isVisible() and self.connected():
            self.refresh()

    def apply(self, draft, message):
        """Set the pointer speed. Once the mouse has it, a value that was only typed no longer counts."""
        if self.view is None:
            return
        self.send('settings-apply', {'reviewed': self.view['settings'], 'draft': draft}, message, saved=self.speed_chosen)

    def speed_chosen(self):
        self.shown_exact = self.exact.value()

    def exact_typed(self):
        """Whether an exact value was entered and not applied."""
        return self.shown_exact is not None and self.exact.value() != self.shown_exact

    # ---- actions ------------------------------------------------------------------------------
    def choose_stage(self, index):
        if self.view is None:
            return
        pair = self.view['stages']['values'][index - 1]
        self.apply({'active': index, 'dpi': list(pair)}, f'Selecting stage {index} ({dpi_label(pair)})…')

    def set_exact(self):
        value = self.exact.value()
        self.apply({'dpi': [value, value]}, f'Setting {value} DPI…')

    def keep_clicked(self, checked):
        self.send('dpi-keep', {'keep': bool(checked)}, 'Saving…')

    def edit_stages(self):
        if self.view is None:
            return
        # The mouse can go, and come back with other settings, while the dialog is open. The service
        # compares these with the mouse, so it never writes over settings the user has not seen.
        reviewed = self.view['settings']
        dialog = SettingsDialog(SimpleNamespace(model=self.model, product=self.view['product'], settings=reviewed),
                                self.frame, draft=self.unsaved)
        again, self.unsaved = self.unsaved is not None, None
        if not run_dialog(dialog):
            if again and self.view is not None:
                self.message.setText(self.notice())  # They were given up.
            return
        self.unsaved = dialog.draft  # Until the mouse has them.
        if self.view is None or self.job is not None:
            self.tab.editor_window.say('The DPI stages and polling were not changed: the mouse disconnected while you were '
                                f'editing them. Choose “{self.advanced.text()}” to try again with what you entered.', error=True)
            return
        self.send('settings-apply', {'reviewed': reviewed, 'draft': draft_json(dialog.draft)},
                  'Saving DPI stages and polling…', saved=self.stages_saved)

    def stages_saved(self):
        self.unsaved = None

    # ---- display ------------------------------------------------------------------------------
    def set_enabled(self, enabled):
        live = enabled and self.view is not None and self.view.get('writable', True)
        for widget in (*self.stage_buttons, self.exact, self.set_button, self.advanced):
            widget.setEnabled(live)
        self.keep.setEnabled(enabled and self.view is not None)
        self.refresh_button.setEnabled(enabled)

    def show_view(self, view):
        self.view = view
        restyle(self.summary, metric=view is not None)
        self.tip.setVisible(view is not None)
        self.exact_row.setVisible(view is not None)
        for widget in (self.keep, self.keep_note, self.advanced):
            widget.setVisible(view is not None)
        if view is None:
            self.update_idle_summary()
            if not self.refused:  # Why something failed stays when the mouse falls asleep right after.
                self.message.clear()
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
        self.tip.setText('Select a DPI stage to apply it immediately. Refresh to see what has changed on the mouse since, '
                         'such as the polling rate of another profile.'
                         if view.get('writable', True) else 'This connection supports reading DPI and polling only.')
        self.show_stages(stages['values'], active if at_stage else None)
        self.exact.setMaximum(view.get('dpi_max', 30000))
        if not self.exact_typed() or self.exact.value() == current[0]:
            self.exact.setValue(current[0])
            self.shown_exact = self.exact.value()
        self.set_button.setToolTip('Sets both axes. Use Stages and polling for separate X and Y values.')
        self.keep.setChecked(bool(view.get('keep_dpi')))
        saved = view.get('saved_dpi')
        if not view.get('keep_dpi'):
            note = 'Off: after a reconnect the mouse keeps whatever DPI it has.'
        elif saved:
            note = f'Gillete puts back {dpi_label(saved)}: the last DPI set here or with a mapped DPI button.'
        else:
            note = 'Gillete puts back the next DPI you set here or with a mapped DPI button.'
        self.keep_note.setText(note)
        self.message.setText(self.notice())
        self.set_enabled(self.job is None)

    def notice(self):
        """What to know about the settings shown, such as that something entered is not on the mouse yet."""
        view = self.view or {}
        notes = [view.get('warning') or '']
        if not view.get('writable', True):
            notes = notes if notes[0] else ['On the USB-C cable the DPI can be read but not yet changed here.']
        elif self.unsaved is not None:
            notes.append(f'The stages and polling you entered are not applied yet. Choose “{self.advanced.text()}” to see them.')
        elif self.exact_typed():
            notes.append(f'The exact DPI you entered is not applied yet. Choose “{self.set_button.text()}” to apply it.')
        return ' '.join(filter(None, notes))

    def show_stages(self, values, active):
        """One button per stage. The buttons stay, so the one that was just pressed keeps the keyboard focus."""
        if len(self.stage_buttons) != len(values):
            for button in self.stage_buttons:
                self.stages_layout.removeWidget(button)
                button.deleteLater()
            self.stage_buttons = [self.stage_button(index) for index in range(1, len(values) + 1)]
            tab_before(self.exact, self.stage_buttons)
        for index, (button, pair) in enumerate(zip(self.stage_buttons, values, strict=True), 1):
            button.setText(dpi_label(pair).replace(' DPI', ''))
            button.setChecked(index == active)
            button.setToolTip(f'Stage {index}: {dpi_label(pair)}')
            button.setAccessibleName(button.toolTip())
        self.stages_row.setVisible(True)

    def stage_button(self, index):
        button = QPushButton()
        button.setCheckable(True)
        button.setProperty('seg', True)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.clicked.connect(lambda: self.choose_stage(index))
        self.stages_layout.addWidget(button, 1)
        return button
