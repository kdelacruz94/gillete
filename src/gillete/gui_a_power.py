"""Hardware power and battery-saving card on each mouse's Performance page.

Never polls on a timer and never wakes a sleeping mouse: reads only on explicit
Refresh or Apply, and routes every write through the service's journaled
PowerTransaction.
"""

import asyncio

from PySide6.QtWidgets import QComboBox, QHBoxLayout, QSpinBox, QWidget

from .gui_a_parts import card, push, restyle, text
from .gui_hardware import HardwareJob
from .model import MODELS
from .service import request


SMART_DIM_ITEMS = (('Off (dim to off)', 'off'), ('Quarter (25%)', 'quarter'),
                   ('Half (50%)', 'half'), ('Disabled', 'disabled'))


class PowerCard:
    """Idle sleep timeout, low-power threshold, and V3 RGB brightness."""

    def __init__(self, tab):
        self.tab, self.model = tab, tab.model
        self.is_v3 = self.model == MODELS[1]
        self.view = None
        self.job = None
        self.frame, layout = card('Battery & power saving')
        layout.setSpacing(12)
        self.summary = text(wrap=True)
        layout.addWidget(self.summary)
        self.tip = text('Read or tune hardware sleep timeout, low-power threshold'
                        + (' and RGB brightness.' if self.is_v3 else '.')
                        + ' Changes are journaled and readback-verified; sleeping mice are never woken.',
                        muted=True, small=True, wrap=True)
        layout.addWidget(self.tip)

        self.controls_box = QWidget()
        controls = QHBoxLayout(self.controls_box)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(10)
        controls.addWidget(text('Sleep (min)'))
        self.sleep_min = QSpinBox()
        self.sleep_min.setRange(1, 15)
        self.sleep_min.setAccessibleName('Hardware idle sleep timeout in minutes')
        controls.addWidget(self.sleep_min)
        controls.addWidget(text('Low power (%)'))
        self.low_power = QSpinBox()
        self.low_power.setRange(5, 100)
        self.low_power.setSingleStep(5)
        self.low_power.setAccessibleName('Hardware low-power mode battery percentage')
        controls.addWidget(self.low_power)
        self.rgb_spin = None
        self.smart_dim = None
        if self.is_v3:
            controls.addWidget(text('RGB (%)'))
            self.rgb_spin = QSpinBox()
            self.rgb_spin.setRange(0, 100)
            self.rgb_spin.setSingleStep(10)
            self.rgb_spin.setAccessibleName('V3 Pro RGB brightness percentage')
            controls.addWidget(self.rgb_spin)
            controls.addWidget(text('Smart dim'))
            self.smart_dim = QComboBox()
            for label, value in SMART_DIM_ITEMS:
                self.smart_dim.addItem(label, value)
            self.smart_dim.setAccessibleName('V3 Pro smart illumination dimming')
            controls.addWidget(self.smart_dim)
        controls.addStretch(1)
        layout.addWidget(self.controls_box)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.read_button = push('Read power settings', self.refresh, small=True)
        self.apply_button = push('Apply power settings', self.apply_current, primary=True, small=True)
        self.preset_button = push('Max battery preset', self.apply_max_battery, small=True)
        actions.addWidget(self.read_button)
        actions.addWidget(self.apply_button)
        actions.addWidget(self.preset_button)
        actions.addStretch(1)
        layout.addLayout(actions)

        self.message = text(wrap=True)
        self.message.setProperty('warning', True)
        layout.addWidget(self.message)
        self.show_view(None)

    def sleeping(self):
        status = self.tab.window.service.last
        state = status['devices'][self.model] if status else None
        return bool(state and state.get('active') and state.get('sleeping'))

    def connected(self):
        status = self.tab.window.service.last
        state = status['devices'][self.model] if status else None
        return bool(state and state.get('active') and not state.get('sleeping'))

    def status_changed(self):
        if not self.connected():
            if self.view is not None:
                self.show_view(None)
            elif self.job is None:
                self.update_idle_summary()
                self.set_enabled(True)
        else:
            if self.view is None and self.job is None:
                self.update_idle_summary()
            self.set_enabled(self.job is None)

    def update_idle_summary(self):
        if self.sleeping():
            self.summary.setText('This mouse is asleep. Move it to wake it before reading or changing power settings.')
        elif self.connected():
            self.summary.setText('Click Read power settings to inspect sleep timeout, low-power mode'
                                 + (' and RGB brightness.' if self.is_v3 else '.'))
        else:
            self.summary.setText('Enable software control on Status to inspect or tune hardware power settings.')

    def send(self, command, settings=None, message='Reading power settings…'):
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
        self.send('power-read')

    def apply_current(self):
        if not self.connected() or self.view is None:
            return
        payload = {'idle_sleep_seconds': self.sleep_min.value() * 60,
                   'low_power_percent': self.low_power.value()}
        if self.is_v3 and self.rgb_spin is not None and self.smart_dim is not None:
            payload['rgb_brightness'] = self.rgb_spin.value()
            payload['led_max_battery_brightness'] = self.rgb_spin.value()
            payload['smart_illumination'] = self.smart_dim.currentData()
        self.send('power-apply', payload, 'Saving hardware power settings…')

    def apply_max_battery(self):
        if not self.connected():
            return
        self.send('power-apply', {'preset': 'max-battery'}, 'Applying max-battery preset…')

    def received(self, view):
        self.message.setText('')
        self.show_view(view)

    def failed(self, error):
        self.message.setText(error)

    def finished(self):
        self.job.deleteLater()
        self.job = None
        self.set_enabled(True)

    def set_enabled(self, enabled):
        connected = self.connected()
        writable = enabled and connected and self.view is not None and self.view.get('product') != 0xE7
        self.read_button.setEnabled(enabled and connected)
        self.preset_button.setEnabled(enabled and connected)
        self.apply_button.setEnabled(writable)
        for widget in (self.sleep_min, self.low_power, self.rgb_spin, self.smart_dim):
            if widget is not None:
                widget.setEnabled(writable)

    def show_view(self, view):
        self.view = view
        restyle(self.summary, metric=view is not None)
        self.controls_box.setVisible(view is not None)
        if view is None:
            self.update_idle_summary()
            self.set_enabled(self.job is None)
            return
        sleep_s = view.get('idle_sleep_seconds')
        low_pct = view.get('low_power_percent')
        polling = view.get('polling_hz')
        parts = []
        if isinstance(sleep_s, int):
            self.sleep_min.setValue(max(1, min(15, round(sleep_s / 60))))
            parts.append(f'sleep {sleep_s // 60} min')
        if isinstance(low_pct, int):
            self.low_power.setValue(max(5, min(100, low_pct)))
            parts.append(f'low-power {low_pct}%')
        if isinstance(polling, int):
            parts.append(f'{polling} Hz')
        if self.is_v3:
            rgb = view.get('chroma_brightness') or {}
            levels = [info['percent'] for info in rgb.values() if isinstance(info, dict) and 'percent' in info]
            if levels and self.rgb_spin is not None:
                self.rgb_spin.setValue(max(levels))
                parts.append(f'RGB {max(levels)}%')
            si = view.get('smart_illumination')
            if isinstance(si, dict) and self.smart_dim is not None:
                key = si['mode'] if si.get('enabled') else 'disabled'
                idx = self.smart_dim.findData(key)
                if idx >= 0:
                    self.smart_dim.setCurrentIndex(idx)
        overrides = view.get('profile_polling') or {}
        if overrides:
            parts.append('profile polling: ' + ', '.join(f'{k}={v} Hz' for k, v in sorted(overrides.items())))
        self.summary.setText('Now: ' + ' · '.join(parts) if parts else 'Power settings read.')
        self.set_enabled(self.job is None)
