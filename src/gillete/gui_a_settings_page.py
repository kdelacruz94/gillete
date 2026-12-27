"""Settings page: startup, notifications and the emergency stop."""

from __future__ import annotations

import asyncio
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QBoxLayout, QCheckBox, QVBoxLayout, QWidget)

from .device_prefs import DevicePreferences, preference_path
from .gui_a_pages import page_layout
from .gui_a_parts import card, text
from .gui_jobs import HardwareJob
from .gui_widgets import FocusReturn, report, ScrollArea
from .profile_selection import change_preferences


class SettingsPage(QWidget):
    editor_window: Any

    def __init__(self, window):
        super().__init__()
        self.editor_window = window
        self.job = None
        inner = QWidget()
        layout = page_layout(inner, 'Settings')
        self.columns = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.columns.setSpacing(14)
        for title, panel in (('Background service', window.service), ('Startup and emergency stop', window.startup)):
            section, body = card(title)
            body.addWidget(panel)
            self.columns.addWidget(section, 1, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(self.columns)
        cross, cross_body = card(
            'Cross-mouse behavior and notifications',
            'Share HyperShift across both Naga mice, and show a notification when something about them changes or stops.',
        )
        self.focus = FocusReturn(cross)
        self.inter_device_hs = QCheckBox('Inter-Device HyperShift (holding HyperShift on one mouse shifts both mice)')
        prefs = DevicePreferences(preference_path(window.store.path))
        self.inter_device_hs.setChecked(prefs.inter_device_hypershift())
        self.inter_device_hs.clicked.connect(lambda: self.toggle(
            self.inter_device_hs, 'inter-device-hypershift', DevicePreferences.set_inter_device_hypershift))
        cross_body.addWidget(self.inter_device_hs)
        self.osd_notifications = QCheckBox('Desktop notifications (profile, DPI or HyperShift change, low battery, remapping stopped)')
        self.osd_notifications.setChecked(prefs.notifications())
        self.osd_notifications.clicked.connect(lambda: self.toggle(
            self.osd_notifications, 'notifications', DevicePreferences.set_notifications))
        cross_body.addWidget(self.osd_notifications)
        self.cross_note = text(muted=True, small=True, wrap=True)
        cross_body.addWidget(self.cross_note)
        layout.addWidget(cross)
        layout.addStretch(1)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(ScrollArea(inner, 'Settings page'))

    def sync_state(self, state):
        if not isinstance(state, dict) or self.job is not None:
            return
        if 'inter_device_hypershift' in state:
            self.inter_device_hs.setChecked(bool(state['inter_device_hypershift']))
        if 'notifications' in state:
            self.osd_notifications.setChecked(bool(state['notifications']))

    def toggle(self, box, command, change):
        """Save one of the switches; the box goes back when that fails."""
        enabled, store = box.isChecked(), self.editor_window.store
        self.job = HardwareJob(lambda: asyncio.run(change_preferences(
            store, ((command, None, {'enabled': enabled}),), lambda prefs: change(prefs, enabled))), self)

        def saved(answer):
            report(self.cross_note, 'Saved. Takes effect when the service starts.' if answer is None else
                   answer.get('warning') or 'Saved and active in the running service.')
            self.editor_window.follow_shared_layer()

        def failed(error):
            box.setChecked(not enabled)
            report(self.cross_note, f'Could not save this setting: {error}', error=True)

        def finished():
            if self.job is not None:
                self.job.deleteLater()
                self.job = None
            self.inter_device_hs.setEnabled(True)
            self.osd_notifications.setEnabled(True)
            self.focus.back()
        self.job.succeeded.connect(saved)
        self.job.failed.connect(failed)
        self.job.finished.connect(finished)
        # One at a time: both switches wait for the answer.
        with self.focus.leaving():
            self.inter_device_hs.setEnabled(False)
            self.osd_notifications.setEnabled(False)
        self.cross_note.setText('Saving setting…')
        self.job.start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        direction = QBoxLayout.Direction
        widths = [
            widget.minimumSizeHint().width()
            for i in range(2)
            if (item := self.columns.itemAt(i)) is not None and (widget := item.widget()) is not None
        ]
        minimum = max(widths, default=0)
        self.columns.setDirection(direction.TopToBottom if self.width() < max(1040, minimum * 2 + 96)
                                  else direction.LeftToRight)
