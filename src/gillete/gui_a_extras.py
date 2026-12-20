"""Hardware HyperScroll Pro and optical sensor calibration card on Performance.

Never polls on a timer and never wakes a sleeping mouse: reads only on explicit
Read or Apply, and routes every write through the service's journaled
ExtrasTransaction. Wired V3 (0xE7) remains read-only until validated.
"""

import asyncio

from PySide6.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QSpinBox, QVBoxLayout, QWidget

from .gui_a_parts import card, push, restyle, text
from .gui_hardware import HardwareJob
from .model import MODELS
from .service import request


WHEEL_MODE_ITEMS = (
    ('Tactile', 'tactile'),
    ('Free-spin', 'free_spin'),
    ('Smart-Reel', 'smart_reel'),
)
SCROLL_STAGE_ITEMS = (
    ('Standard', 'standard'),
    ('Distinct', 'distinct'),
    ('Ultra-fine', 'ultra_fine'),
    ('Adaptive', 'adaptive'),
    ('Smooth scroll', 'smooth_scroll'),
    ('Custom', 'custom'),
)
LIFT_OFF_ITEMS = (
    ('Low (1 mm)', 'low'),
    ('Medium (2 mm)', 'medium'),
    ('High (3 mm)', 'high'),
    ('Asymmetric (land 1 / lift 2)', 'asymmetric_1_2'),
    ('Asymmetric (land 1 / lift 3)', 'asymmetric_1_3'),
    ('Asymmetric (land 2 / lift 3)', 'asymmetric_2_3'),
)


class HardwareExtrasCard:
    """V3 HyperScroll Pro controls and V2/V3 optical sensor calibration."""

    def __init__(self, tab):
        self.tab, self.model = tab, tab.model
        self.is_v3 = self.model == MODELS[1]
        self.view = None
        self.baseline: dict = {}
        self.job = None
        title = 'HyperScroll Pro & optical sensor' if self.is_v3 else 'Optical sensor calibration'
        self.frame, layout = card(title)
        layout.setSpacing(12)
        self.summary = text(wrap=True)
        layout.addWidget(self.summary)
        self.tip = text(
            ('Inspect or tune V3 HyperScroll Pro wheel modes, Smart-Reel, scroll acceleration, '
             'Smart Tracking and lift-off distance.' if self.is_v3 else
             'Inspect or tune optical Smart Tracking and lift-off distance.')
            + ' Changes are journaled and readback-verified; sleeping mice are never woken.',
            muted=True, small=True, wrap=True,
        )
        layout.addWidget(self.tip)

        self.controls_box = QWidget()
        outer = QVBoxLayout(self.controls_box)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)

        self.wheel_mode = None
        self.smart_reel_auto = None
        self.smart_reel_level = None
        self.scroll_stage_label = None
        self.scroll_stage = None
        self.scroll_accel = None
        self.scroll_accel_level = None
        self.browsing_mode = None
        if self.is_v3:
            scroll_row = QHBoxLayout()
            scroll_row.setContentsMargins(0, 0, 0, 0)
            scroll_row.setSpacing(10)
            scroll_row.addWidget(text('Wheel mode'))
            self.wheel_mode = QComboBox()
            for label, value in WHEEL_MODE_ITEMS:
                self.wheel_mode.addItem(label, value)
            self.wheel_mode.setAccessibleName('V3 HyperScroll wheel mode')
            scroll_row.addWidget(self.wheel_mode)
            self.smart_reel_auto = QCheckBox('Smart-Reel auto')
            self.smart_reel_auto.setAccessibleName('V3 Smart-Reel automatic free-spin')
            scroll_row.addWidget(self.smart_reel_auto)
            scroll_row.addWidget(text('Threshold'))
            self.smart_reel_level = QSpinBox()
            self.smart_reel_level.setRange(1, 5)
            self.smart_reel_level.setAccessibleName('V3 Smart-Reel threshold level')
            scroll_row.addWidget(self.smart_reel_level)
            scroll_row.addStretch(1)
            outer.addLayout(scroll_row)

            scroll_row2 = QHBoxLayout()
            scroll_row2.setContentsMargins(0, 0, 0, 0)
            scroll_row2.setSpacing(10)
            self.scroll_stage_label = text('Scroll preset')
            scroll_row2.addWidget(self.scroll_stage_label)
            self.scroll_stage = QComboBox()
            for label, value in SCROLL_STAGE_ITEMS:
                self.scroll_stage.addItem(label, value)
            self.scroll_stage.setAccessibleName('V3 HyperScroll haptic preset')
            scroll_row2.addWidget(self.scroll_stage)
            self.scroll_accel = QCheckBox('Scroll acceleration')
            self.scroll_accel.setAccessibleName('V3 scroll acceleration')
            scroll_row2.addWidget(self.scroll_accel)
            scroll_row2.addWidget(text('Level'))
            self.scroll_accel_level = QSpinBox()
            self.scroll_accel_level.setRange(1, 5)
            self.scroll_accel_level.setAccessibleName('V3 scroll acceleration level')
            scroll_row2.addWidget(self.scroll_accel_level)
            self.browsing_mode = QCheckBox('Browsing mode')
            self.browsing_mode.setAccessibleName('V3 haptic browsing mode')
            scroll_row2.addWidget(self.browsing_mode)
            scroll_row2.addStretch(1)
            outer.addLayout(scroll_row2)

        sensor_row = QHBoxLayout()
        sensor_row.setContentsMargins(0, 0, 0, 0)
        sensor_row.setSpacing(10)
        self.smart_tracking = QCheckBox('Smart Tracking')
        self.smart_tracking.setAccessibleName('Optical sensor Smart Tracking')
        sensor_row.addWidget(self.smart_tracking)
        sensor_row.addWidget(text('Lift-off distance'))
        self.lift_off = QComboBox()
        for label, value in LIFT_OFF_ITEMS:
            self.lift_off.addItem(label, value)
        self.lift_off.setAccessibleName('Optical sensor lift-off distance')
        sensor_row.addWidget(self.lift_off)
        sensor_row.addStretch(1)
        outer.addLayout(sensor_row)
        layout.addWidget(self.controls_box)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        read_label = 'Read scroll & sensor' if self.is_v3 else 'Read sensor'
        self.read_button = push(read_label, self.refresh, small=True)
        self.apply_button = push('Apply changes', self.apply_current, primary=True, small=True)
        actions.addWidget(self.read_button)
        actions.addWidget(self.apply_button)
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
            self.summary.setText('This mouse is asleep. Move it to wake it before reading scroll or sensor settings.')
        elif self.connected():
            self.summary.setText('Click Read scroll & sensor to inspect HyperScroll Pro and optical calibration.'
                                 if self.is_v3 else 'Click Read sensor to inspect optical sensor calibration.')
        else:
            self.summary.setText('Enable software control on Status to inspect or tune scroll and sensor settings.')

    def send(self, command, settings=None, message='Reading scroll and sensor settings…'):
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
        self.send('extras-read')

    def apply_current(self):
        if not self.connected() or self.view is None or not self.view.get('writable', True):
            return
        payload = {}
        if self.is_v3:
            if 'wheel_mode' in self.baseline and self.wheel_mode is not None:
                val = self.wheel_mode.currentData()
                if val != self.baseline['wheel_mode']:
                    payload['wheel_mode'] = val
            if 'smart_reel_auto' in self.baseline and self.smart_reel_auto is not None:
                val = self.smart_reel_auto.isChecked()
                if val != self.baseline['smart_reel_auto']:
                    payload['smart_reel_auto'] = val
            if 'smart_reel_level' in self.baseline and self.smart_reel_level is not None:
                val = self.smart_reel_level.value()
                if val != self.baseline['smart_reel_level']:
                    payload['smart_reel_level'] = val
            if 'scroll_stage' in self.baseline and self.scroll_stage is not None:
                val = self.scroll_stage.currentData()
                if val != self.baseline['scroll_stage']:
                    payload['scroll_stage'] = val
            if 'scroll_acceleration' in self.baseline and self.scroll_accel is not None:
                val = self.scroll_accel.isChecked()
                if val != self.baseline['scroll_acceleration']:
                    payload['scroll_acceleration'] = val
            if 'scroll_accel_level' in self.baseline and self.scroll_accel_level is not None:
                val = self.scroll_accel_level.value()
                if val != self.baseline['scroll_accel_level']:
                    payload['scroll_accel_level'] = val
            if 'scroll_browsing_mode' in self.baseline and self.browsing_mode is not None:
                val = self.browsing_mode.isChecked()
                if val != self.baseline['scroll_browsing_mode']:
                    payload['scroll_browsing_mode'] = val
        if 'smart_tracking' in self.baseline:
            val = self.smart_tracking.isChecked()
            if val != self.baseline['smart_tracking']:
                payload['smart_tracking'] = val
        if 'lift_off_distance' in self.baseline:
            val = self.lift_off.currentData()
            if val != self.baseline['lift_off_distance']:
                payload['lift_off_distance'] = val
        if not payload:
            self.message.setText('No scroll or sensor settings changed.')
            return
        self.send('extras-apply', payload, 'Saving scroll and sensor settings…')

    def received(self, view):
        self.message.setText('')
        self.show_view(view)

    def failed(self, error):
        self.message.setText(error)

    def finished(self):
        if self.job is not None:
            self.job.deleteLater()
            self.job = None
        self.set_enabled(True)

    def set_enabled(self, enabled):
        connected = self.connected()
        view = self.view
        writable = enabled and connected and view is not None and bool(view.get('writable', view.get('product') != 0xE7))
        self.read_button.setEnabled(enabled and connected)
        self.apply_button.setEnabled(writable)
        for key, widget in (
                ('wheel_mode', self.wheel_mode),
                ('smart_reel_auto', self.smart_reel_auto),
                ('smart_reel_level', self.smart_reel_level),
                ('scroll_stage', self.scroll_stage),
                ('scroll_acceleration', self.scroll_accel),
                ('scroll_accel_level', self.scroll_accel_level),
                ('scroll_browsing_mode', self.browsing_mode),
                ('smart_tracking', self.smart_tracking),
                ('lift_off_distance', self.lift_off)):
            if widget is not None:
                widget.setEnabled(writable and key in self.baseline)

    def show_view(self, view):
        self.view = view
        self.baseline = {}
        restyle(self.summary, metric=view is not None)
        self.controls_box.setVisible(view is not None)
        if view is None:
            self.update_idle_summary()
            self.set_enabled(self.job is None)
            return
        parts = []
        if self.is_v3:
            wm = view.get('wheel_mode')
            if isinstance(wm, str) and self.wheel_mode is not None:
                idx = self.wheel_mode.findData(wm)
                if idx >= 0:
                    self.wheel_mode.setCurrentIndex(idx)
                    self.baseline['wheel_mode'] = wm
                parts.append(f'wheel {wm.replace("_", " ")}')
            if isinstance(view.get('smart_reel_auto'), bool) and self.smart_reel_auto is not None:
                self.smart_reel_auto.setChecked(view['smart_reel_auto'])
                self.baseline['smart_reel_auto'] = view['smart_reel_auto']
                if view['smart_reel_auto']:
                    parts.append('Smart-Reel auto on')
            if isinstance(view.get('smart_reel_level'), int) and self.smart_reel_level is not None:
                lvl = view['smart_reel_level']
                if 1 <= lvl <= 5:
                    self.smart_reel_level.setValue(lvl)
                    self.baseline['smart_reel_level'] = lvl
            st = view.get('scroll_stage')
            has_stage = isinstance(st, dict) and self.scroll_stage is not None and self.scroll_stage.findData(st.get('name')) >= 0
            if self.scroll_stage_label is not None and self.scroll_stage is not None:
                self.scroll_stage_label.setVisible(has_stage)
                self.scroll_stage.setVisible(has_stage)
            if has_stage:
                self.scroll_stage.setCurrentIndex(self.scroll_stage.findData(st.get('name')))
                self.baseline['scroll_stage'] = st.get('name')
                parts.append(f"preset {str(st.get('name', '')).replace('_', ' ')}")
            if isinstance(view.get('scroll_acceleration'), bool) and self.scroll_accel is not None:
                self.scroll_accel.setChecked(view['scroll_acceleration'])
                self.baseline['scroll_acceleration'] = view['scroll_acceleration']
                if view['scroll_acceleration']:
                    parts.append('scroll accel on')
            if isinstance(view.get('scroll_accel_level'), int) and self.scroll_accel_level is not None:
                lvl = view['scroll_accel_level']
                if 1 <= lvl <= 5:
                    self.scroll_accel_level.setValue(lvl)
                    self.baseline['scroll_accel_level'] = lvl
            if isinstance(view.get('scroll_browsing_mode'), bool) and self.browsing_mode is not None:
                self.browsing_mode.setChecked(view['scroll_browsing_mode'])
                self.baseline['scroll_browsing_mode'] = view['scroll_browsing_mode']
        if isinstance(view.get('smart_tracking'), bool):
            self.smart_tracking.setChecked(view['smart_tracking'])
            self.baseline['smart_tracking'] = view['smart_tracking']
            parts.append('Smart Tracking ' + ('on' if view['smart_tracking'] else 'off'))
        lod = view.get('lift_off_distance')
        if isinstance(lod, dict):
            dist = lod.get('distance')
            idx = self.lift_off.findData(dist)
            if idx >= 0:
                self.lift_off.setCurrentIndex(idx)
                self.baseline['lift_off_distance'] = dist
            parts.append(f"lift-off {dist}")
        if not view.get('writable', True):
            parts.append('read-only on USB cable')
        self.summary.setText('Now: ' + ' · '.join(parts) if parts else 'Scroll and sensor settings read.')
        self.set_enabled(self.job is None)
