"""A Performance card for settings kept in the mouse: read them, change some, apply only those.

Never polls on a timer and never wakes a sleeping mouse: it reads only on an explicit Read or
Apply, and every write goes through the service's journaled transactions. A card lists its
settings as Fields; showing, comparing and enabling them is the same for all of them and lives here.

A card compares with what the mouse had when it was read. Whatever else in the editor changes such
a setting has to say so with `changed_elsewhere`, and a card that does not know any more what the
mouse has shows nothing until the next read.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from PySide6.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QVBoxLayout, QWidget

from .control_client import ChangeSaved, may_have_changed, request
from .gui_a_parts import card, push, text
from .gui_jobs import HardwareJob
from .gui_widgets import announce, ComboBox, FocusReturn, report, restyle, SpinBox

WIRED_V3 = 0xE7


class SettingSpin(SpinBox):
    """A number box that also shows what the mouse has when that is not one of its numbers, such as "90 s".

    It is one below the lowest number then, so choosing any number is a change, and stepping down goes back to it.
    """

    def __init__(self, minimum, maximum, step=1):
        super().__init__()
        self.lowest = minimum
        self.setRange(minimum, maximum)
        self.setSingleStep(step)

    def show_number(self, number):
        self.setSpecialValueText('')
        self.setMinimum(self.lowest)
        self.setValue(number)

    def show_other(self, what):
        self.setMinimum(self.lowest - 1)
        self.setSpecialValueText(what)
        self.setValue(self.lowest - 1)

    def stepBy(self, steps):
        before = self.value()
        super().stepBy(steps)
        if min(before, self.value()) < self.lowest < max(before, self.value()):
            self.setValue(self.lowest)


@dataclass
class Field:
    """One setting. `read` turns the service's answer into the widget's value, None if not reported.

    For a number box it is a text when the mouse has something that is not one of the box's numbers.
    """

    setting: str
    widget: QWidget
    read: Callable[[dict], Any]
    note: Callable[[Any], str] = lambda value: ''
    to_setting: Callable[[Any], Any] = lambda value: value
    # Hidden together with the widget when the mouse does not have this setting.
    label: QWidget | None = None


def value_of(widget):
    if isinstance(widget, QCheckBox):
        return widget.isChecked()
    return widget.currentData() if isinstance(widget, QComboBox) else widget.value()


def display(widget, value):
    """Show a reported value; False when this widget has no way to represent it."""
    if isinstance(widget, QCheckBox):
        if not isinstance(value, bool):
            return False
        widget.setChecked(value)
    elif isinstance(widget, QComboBox):
        index = widget.findData(value) if value is not None else -1
        if index < 0:
            return False
        widget.setCurrentIndex(index)
    elif isinstance(value, str):
        widget.show_other(value)
    else:
        if type(value) is not int or not widget.lowest <= value <= widget.maximum():
            return False
        widget.show_number(value)
    return True


def reported(key, kind=object):
    """Read a plain value of one type straight from the answer."""
    return lambda view: view.get(key) if isinstance(view.get(key), kind) else None


def inside(key, name):
    """Read one entry of a grouped value, such as lift_off_distance → distance."""
    return lambda view: view[key].get(name) if isinstance(view.get(key), dict) else None


def row(spacing=10):
    layout = QHBoxLayout()
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(spacing)
    return layout


def combo(items):
    box = ComboBox()
    for label, value in items:
        box.addItem(label, value)
    return box


def check(caption, accessible_name):
    box = QCheckBox(caption)
    box.setAccessibleName(accessible_name)
    return box


class SettingsCard:
    """Subclasses set the texts and commands below, and build their controls in `build`."""

    title = ''
    tip = ''
    read_label = 'Read settings'
    apply_label = 'Apply changes'
    read_command = ''
    apply_command = ''
    topic = 'settings'  # As in "No scroll or sensor settings changed."
    invitation = ''     # Shown when connected but not read yet.

    def __init__(self, tab):
        self.tab, self.model = tab, tab.model
        self.view = None
        # What the mouse reported for each setting it has, as its widget shows it.
        self.baseline: dict = {}
        # What was changed but not applied when the mouse went away or a preset was chosen, to put back
        # on the next answer that has the setting.
        self.kept: dict = {}
        self.discarded = False  # The reading under way was asked for with changes on the card.
        # The edits the running request puts on the mouse.
        self.sent: dict = {}
        self.overtaken = False  # Something else changed the mouse while this card waited for an answer.
        self.job = None
        self.fields: list[Field] = []
        self.frame, self.layout = card(self.title)
        self.focus = FocusReturn(self.frame)
        self.layout.setSpacing(12)
        self.summary = text(wrap=True)
        self.layout.addWidget(self.summary)
        self.layout.addWidget(text(f'{self.tip} Changes are journaled and readback-verified; sleeping mice are never '
                                   f'woken. Choose “{self.read_label}” again after changing something on the mouse itself.',
                                   muted=True, small=True, wrap=True))
        self.controls_box = QWidget()
        controls = QVBoxLayout(self.controls_box)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(8)
        self.build(controls)
        self.layout.addWidget(self.controls_box)
        self.actions = row(8)
        self.read_button = push(self.read_label, self.refresh, small=True)
        self.apply_button = push(self.apply_label, self.apply_current, primary=True, small=True)
        self.actions.addWidget(self.read_button)
        self.actions.addWidget(self.apply_button)
        self.actions.addStretch(1)
        self.layout.addLayout(self.actions)
        self.message = text(wrap=True)
        self.message.setProperty('warning', True)
        self.layout.addWidget(self.message)

    def build(self, controls):
        raise NotImplementedError

    # ---- Whether the mouse can be asked ----

    def state(self):
        status = self.tab.editor_window.service.last
        return (status['devices'][self.model] if status else None) or {}

    def sleeping(self):
        return bool(self.state().get('active') and self.state().get('sleeping'))

    def connected(self):
        return bool(self.state().get('active') and not self.state().get('sleeping'))

    def read_only(self):
        """A V3 on its cable can be read, but writing over the cable is not validated."""
        view, transport = self.view or {}, self.state().get('transport')
        return (view.get('writable') is False or view.get('product') == WIRED_V3
                or isinstance(transport, dict) and transport.get('product') == WIRED_V3)

    def status_changed(self):
        if self.view is not None and not self.connected():
            self.forget()
            return
        if self.view is None and self.job is None:
            self.update_idle_summary()
        self.set_enabled(self.job is None)

    def update_idle_summary(self):
        if self.sleeping():
            self.summary.setText(f'This mouse is asleep. Move it to wake it before reading or changing {self.topic}.')
        elif self.connected():
            self.summary.setText(self.invitation)
        else:
            self.summary.setText(f'Enable software control on Status to inspect or tune {self.topic}.')

    # ---- Asking the service ----

    def send(self, command, settings=None, message=None):
        if self.job is not None:
            return
        store, model = self.tab.editor_window.service.store, self.model
        self.job = HardwareJob(lambda: asyncio.run(request(command, model=model, settings=settings,
                                                           config_path=store.path)),
                               self.frame, changes=command != self.read_command)
        self.job.succeeded.connect(self.received)
        self.job.failed.connect(self.failed)
        self.job.finished.connect(self.finished)
        self.message.setText(message or f'Reading {self.topic}…')
        with self.focus.leaving():
            self.set_enabled(False)
        self.job.start()

    def refresh(self):
        if self.connected():
            if self.view is not None:
                self.discarded = self.unsaved()
                self.kept = {}  # Choosing to read again discards the changes, also those that are not on the screen.
            self.send(self.read_command)
        else:
            self.show_view(None)

    def edited(self):
        """The values that differ from the mouse, by setting, as the widgets show them."""
        return {field.setting: value_of(field.widget) for field in self.fields
                if field.setting in self.baseline and value_of(field.widget) != self.baseline[field.setting]}

    def put_back(self, edits):
        """Show edits again that are not on the mouse. Returns those of settings it did not report."""
        for field in self.fields:
            if field.setting in edits and field.setting in self.baseline:
                display(field.widget, edits[field.setting])
        return {name: value for name, value in edits.items() if name not in self.baseline}

    def unsaved(self):
        return bool(self.kept or self.edited())

    def changes(self):
        """What to send for the edited values: an untouched setting is never rewritten."""
        edited = self.edited()
        return {field.setting: field.to_setting(edited[field.setting]) for field in self.fields if field.setting in edited}

    def apply_current(self):
        if not self.connected() or self.view is None or self.read_only():
            return
        settings = self.changes()
        if settings:
            self.sent = self.edited()
            self.send(self.apply_command, settings, f'Saving {self.topic}…')
        else:
            report(self.message, f'No {self.topic} changed since the last read.')

    def received(self, view):
        self.message.setText('')
        # The mouse may have been reported asleep while it was being changed: what it has now is not unsaved.
        kept = {name: value for name, value in self.kept.items() if name not in self.sent}
        self.show_view(view)
        self.kept = self.put_back(kept)
        if self.edited():
            self.message.setText(f'The {self.topic} you changed before are not applied yet. '
                                 f'Choose “{self.apply_label}”, or “{self.read_label}” to discard them.')
        elif self.kept:
            self.message.setText('The mouse did not report everything you changed before. That is shown again when it does; '
                                 f'“{self.read_label}” discards it.')
        elif self.discarded:
            self.message.setText('Your changes that were not applied are gone: this is what the mouse has.')
        self.message.setText(' '.join(filter(None, (view.get('notice'), self.message.text()))))
        self.discarded = False
        announce(self.frame, ' '.join(filter(None, (self.summary.text(), self.message.text()))))

    def failed(self, error):
        # What was not put on the mouse is still on the screen, or comes back when that shows the mouse again.
        self.discarded = False
        failure = self.job.failure if self.job is not None and self.job.changes else None
        if self.overtaken or failure is not None and may_have_changed(failure):
            self.forget()
        shown = self.edited() if self.view is not None else {}
        saved = self.sent if isinstance(failure, ChangeSaved) else {}
        self.kept = {name: value for name, value in (self.sent | self.kept).items() if name not in shown and name not in saved}
        report(self.message, error, error=True)

    def forget(self):
        """What the mouse has now is not known. What was changed here comes back with the next read."""
        if self.view is not None:
            self.kept |= self.edited()
            self.show_view(None)

    def changed_elsewhere(self, view):
        """Something else in the editor changed this mouse. `view` is what it has now, None when that is not known."""
        if self.job is not None:
            self.overtaken = True  # The answer on its way is newer, if it comes.
            return
        if self.view is None:
            return
        self.forget()
        if view is not None:
            self.received(view)

    def finished(self):
        if self.job is not None:
            self.job.deleteLater()
            self.job = None
        self.sent, self.overtaken = {}, False
        self.set_enabled(True)
        self.focus.back()

    # ---- Showing the answer ----

    def writable(self, enabled):
        return enabled and self.connected() and self.view is not None and not self.read_only()

    def set_enabled(self, enabled):
        self.read_button.setEnabled(enabled and self.connected())
        self.apply_button.setEnabled(self.writable(enabled))
        for field in self.fields:
            field.widget.setEnabled(self.writable(enabled) and field.setting in self.baseline)

    def show_view(self, view):
        self.view = view
        self.baseline = {}
        restyle(self.summary, metric=view is not None)
        self.controls_box.setVisible(view is not None)
        if view is None:
            self.update_idle_summary()
        else:
            notes = [note for field in self.fields if (note := self.show_field(field, view))]
            notes += self.extra_notes(view)
            if self.read_only():
                notes.append('read-only on USB cable')
            self.summary.setText('Now: ' + ' · '.join(notes) if notes else f'No {self.topic} were reported.')
        self.set_enabled(self.job is None)

    def show_field(self, field, view):
        value = field.read(view)
        shown = display(field.widget, value)
        if shown:
            self.baseline[field.setting] = value_of(field.widget)
        if field.label is not None:
            field.label.setVisible(shown)
            field.widget.setVisible(shown)
        return field.note(value) if value is not None else ''

    def extra_notes(self, view):
        """Facts from the answer that no field shows."""
        return []
