"""Hardware power and battery-saving card on each mouse's Performance page.

Never polls on a timer and never wakes a sleeping mouse: reads only on explicit
Refresh or Apply, and routes every write through the service's journaled
PowerTransaction.
"""

import asyncio

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QColorDialog, QComboBox, QHBoxLayout, QLineEdit, QSpinBox, QVBoxLayout, QWidget

from .device_prefs import DevicePreferences, preference_path
from .gui_a_parts import card, push, restyle, text
from .gui_hardware import HardwareJob
from .model import MODELS
from .service import request


SMART_DIM_ITEMS = (('Turn LEDs off when idle', 'off'), ('Dim to 25% when idle', 'quarter'),
                   ('Dim to 50% when idle', 'half'), ('Never dim (disabled)', 'disabled'))
BATTERY_CURVE_ITEMS = (('Alkaline', 'alkaline'), ('NiMH rechargeable', 'nimh'), ('Lithium', 'lithium'))
CHROMA_EFFECT_ITEMS = (('Keep current', None), ('Off', 'off'), ('Static', 'static'),
                       ('Breathing', 'breathing'), ('Spectrum cycling', 'spectrum'),
                       ('Reactive', 'reactive'))
POLLING_CHOICES = (('Default (unchanged)', None), ('125 Hz (max battery)', 125),
                   ('500 Hz (balanced)', 500), ('1000 Hz (gaming)', 1000))


class PowerCard:
    """Idle sleep timeout, low-power threshold, V2 battery curve, and V3 RGB lighting."""

    def __init__(self, tab):
        self.tab, self.model = tab, tab.model
        self.is_v3 = self.model == MODELS[1]
        self.view = None
        self.baseline: dict = {}
        self.job = None
        self.tuning_job = None
        self._prefs_cache_token = None
        self._prefs_cache: DevicePreferences | None = None
        self.frame, layout = card('Battery & power saving')
        layout.setSpacing(12)
        self.summary = text(wrap=True)
        layout.addWidget(self.summary)
        self.tip = text('Read or tune hardware sleep timeout'
                        + (', low-power threshold and RGB lighting.' if self.is_v3 else ' and low-power threshold.')
                        + ' Changes are journaled and readback-verified; sleeping mice are never woken.',
                        muted=True, small=True, wrap=True)
        layout.addWidget(self.tip)

        self.controls_box = QWidget()
        controls_outer = QVBoxLayout(self.controls_box)
        controls_outer.setContentsMargins(0, 0, 0, 0)
        controls_outer.setSpacing(8)
        controls = QHBoxLayout()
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
        self.battery_curve_label = None
        self.battery_curve = None
        self.rgb_spin = None
        self.led_max_spin = None
        self.smart_dim = None
        self.chroma_effect = None
        self.chroma_color = None
        self.color_pick_button = None
        if not self.is_v3:
            self.battery_curve_label = text('Battery type')
            controls.addWidget(self.battery_curve_label)
            self.battery_curve = QComboBox()
            for label, value in BATTERY_CURVE_ITEMS:
                self.battery_curve.addItem(label, value)
            self.battery_curve.setAccessibleName('V2 AA battery chemistry discharge curve')
            controls.addWidget(self.battery_curve)
        if self.is_v3:
            controls.addWidget(text('RGB (%)'))
            self.rgb_spin = QSpinBox()
            self.rgb_spin.setRange(0, 100)
            self.rgb_spin.setSingleStep(10)
            self.rgb_spin.setAccessibleName('V3 Pro RGB brightness percentage')
            controls.addWidget(self.rgb_spin)
            controls.addWidget(text('Max on battery (%)'))
            self.led_max_spin = QSpinBox()
            self.led_max_spin.setRange(0, 100)
            self.led_max_spin.setSingleStep(10)
            self.led_max_spin.setAccessibleName('V3 Pro max LED brightness on battery percentage')
            controls.addWidget(self.led_max_spin)
        controls.addStretch(1)
        controls_outer.addLayout(controls)
        if self.is_v3:
            effect_row = QHBoxLayout()
            effect_row.setContentsMargins(0, 0, 0, 0)
            effect_row.setSpacing(10)
            effect_row.addWidget(text('Smart dim'))
            self.smart_dim = QComboBox()
            for label, value in SMART_DIM_ITEMS:
                self.smart_dim.addItem(label, value)
            self.smart_dim.setAccessibleName('V3 Pro smart illumination dimming')
            effect_row.addWidget(self.smart_dim)
            effect_row.addWidget(text('RGB effect'))
            self.chroma_effect = QComboBox()
            for label, value in CHROMA_EFFECT_ITEMS:
                self.chroma_effect.addItem(label, value)
            self.chroma_effect.setAccessibleName('V3 Pro Chroma quick lighting effect')
            self.chroma_effect.currentIndexChanged.connect(lambda _idx: self.set_enabled(self.job is None))
            effect_row.addWidget(self.chroma_effect)
            effect_row.addWidget(text('Color'))
            self.chroma_color = QLineEdit('#00ff00')
            self.chroma_color.setMaxLength(7)
            self.chroma_color.setFixedWidth(84)
            self.chroma_color.setPlaceholderText('#00ff00')
            self.chroma_color.setAccessibleName('V3 Pro RGB effect hex color')
            effect_row.addWidget(self.chroma_color)
            self.color_pick_button = push('Pick…', self.pick_chroma_color, small=True)
            self.color_pick_button.setAccessibleName('Choose RGB color')
            effect_row.addWidget(self.color_pick_button)
            effect_row.addStretch(1)
            controls_outer.addLayout(effect_row)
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

        layout.addWidget(text('Per-profile polling & sensitivity', heading=True))
        layout.addWidget(text('Tune receiver polling rate and instant software pointer speed per profile. '
                              'Polling writes are debounced to protect flash; sensitivity applies instantly with zero flash writes.',
                              muted=True, small=True, wrap=True))
        prof_row = QHBoxLayout()
        prof_row.setSpacing(8)
        prof_row.addWidget(text('Profile'))
        self.profile_picker = QComboBox()
        self.profile_picker.setAccessibleName('Profile to tune')
        self.profile_picker.currentIndexChanged.connect(self.load_profile_tuning)
        prof_row.addWidget(self.profile_picker)
        prof_row.addWidget(text('Polling'))
        self.profile_polling_box = QComboBox()
        self.profile_polling_box.setAccessibleName('Per-profile polling rate')
        for label, hz in POLLING_CHOICES:
            self.profile_polling_box.addItem(label, hz)
        prof_row.addWidget(self.profile_polling_box)
        prof_row.addWidget(text('Speed (%)'))
        self.profile_sensitivity_spin = QSpinBox()
        self.profile_sensitivity_spin.setRange(25, 300)
        self.profile_sensitivity_spin.setSingleStep(5)
        self.profile_sensitivity_spin.setValue(100)
        self.profile_sensitivity_spin.setSuffix('%')
        self.profile_sensitivity_spin.setAccessibleName('Per-profile pointer sensitivity percentage')
        prof_row.addWidget(self.profile_sensitivity_spin)
        self.profile_apply_button = push('Save profile tuning', self.apply_profile_tuning, small=True)
        prof_row.addWidget(self.profile_apply_button)
        prof_row.addStretch(1)
        layout.addLayout(prof_row)
        self.profile_summary = text(muted=True, small=True, wrap=True)
        layout.addWidget(self.profile_summary)
        self.sync_profiles()
        self.show_view(None)

    def pick_chroma_color(self):
        if self.chroma_color is None:
            return
        initial = QColor(self.chroma_color.text().strip() or '#00ff00')
        chosen = QColorDialog.getColor(initial if initial.isValid() else QColor('#00ff00'),
                                       self.frame, 'Choose RGB color')
        if chosen.isValid():
            self.chroma_color.setText(chosen.name())

    def sleeping(self):
        status = self.tab.window.service.last
        state = status['devices'][self.model] if status else None
        return bool(state and state.get('active') and state.get('sleeping'))

    def connected(self):
        status = self.tab.window.service.last
        state = status['devices'][self.model] if status else None
        return bool(state and state.get('active') and not state.get('sleeping'))

    def is_wired_v3(self):
        if self.view is not None and self.view.get('product') == 0xE7:
            return True
        status = self.tab.window.service.last
        state = status['devices'][self.model] if status else None
        transport = state.get('transport') if isinstance(state, dict) else None
        return isinstance(transport, dict) and transport.get('product') == 0xE7

    def status_changed(self):
        self.sync_profiles()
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

    def _preferences(self, *, force: bool = False) -> DevicePreferences:
        path = preference_path(self.tab.window.store.path)
        try:
            st = path.stat()
            token = (st.st_ino, st.st_mtime_ns, st.st_size)
        except OSError:
            token = 'missing'
        if not force and self._prefs_cache is not None and self._prefs_cache_token == token:
            return self._prefs_cache
        prefs = DevicePreferences(path)
        prefs.load()
        self._prefs_cache = prefs
        self._prefs_cache_token = token
        return prefs

    def sync_profiles(self):
        profiles = self.tab.window.config.profiles
        selected = self.profile_picker.currentData() or self.tab.profile_id()
        current_ids = [self.profile_picker.itemData(i) for i in range(self.profile_picker.count())]
        wanted_ids = list(profiles)
        if current_ids != wanted_ids or any(
                self.profile_picker.itemText(i) != profiles[pid].name for i, pid in enumerate(wanted_ids)):
            self.profile_picker.blockSignals(True)
            self.profile_picker.clear()
            for pid, profile in profiles.items():
                self.profile_picker.addItem(profile.name, pid)
            idx = self.profile_picker.findData(selected)
            self.profile_picker.setCurrentIndex(max(0, idx))
            self.profile_picker.blockSignals(False)
            self.load_profile_tuning()
        else:
            self.update_profile_summary()

    def load_profile_tuning(self):
        pid = self.profile_picker.currentData()
        prefs = self._preferences()
        hz = prefs.polling_target(self.model, pid) if pid else None
        pct = prefs.sensitivity_target(self.model, pid) if pid else 100
        self.profile_polling_box.setCurrentIndex(max(0, self.profile_polling_box.findData(hz)))
        self.profile_sensitivity_spin.setValue(pct)
        self.update_profile_summary()

    def update_profile_summary(self):
        profiles = self.tab.window.config.profiles
        prefs = self._preferences()
        polling = prefs.profile_polling(self.model)
        sens = prefs.profile_sensitivity(self.model)
        parts = []
        for pid in sorted(set(polling) | set(sens)):
            name = profiles[pid].name if pid in profiles else pid
            bits = []
            if pid in polling:
                bits.append(f'{polling[pid]} Hz')
            if pid in sens:
                bits.append(f'{sens[pid]}% speed')
            parts.append(f'{name}: {", ".join(bits)}')
        self.profile_summary.setText('Active overrides: ' + ' · '.join(parts) if parts
                                     else 'No per-profile polling or speed overrides set yet.')

    def apply_profile_tuning(self):
        pid = self.profile_picker.currentData()
        if not pid or self.tuning_job is not None:
            return
        hz = self.profile_polling_box.currentData()
        pct = self.profile_sensitivity_spin.value()
        sens_value = None if pct == 100 else pct
        store = self.tab.window.store
        if self.tab.window.service.last is not None:
            model = self.model
            def run_rpc():
                async def both():
                    await request('polling-profile', model=model,
                                  settings={'profile': pid, 'polling': hz}, config_path=store.path)
                    return await request('sensitivity-profile', model=model,
                                         settings={'profile': pid, 'sensitivity': sens_value}, config_path=store.path)
                return asyncio.run(both())
            self.tuning_job = HardwareJob(run_rpc, self.frame)
            self.tuning_job.succeeded.connect(self._tuning_saved)
            self.tuning_job.failed.connect(self._tuning_failed)
            self.tuning_job.finished.connect(self._tuning_finished)
            self.profile_apply_button.setEnabled(False)
            self.message.setText('Saving profile tuning…')
            self.tuning_job.start()
            return
        try:
            prefs = self._preferences(force=True)
            prefs.set_profile_polling(self.model, pid, hz)
            prefs.set_profile_sensitivity(self.model, pid, sens_value)
            prefs.save()
            self._prefs_cache_token = None
            self.message.setText('')
            self.update_profile_summary()
        except (OSError, ValueError) as error:
            self.message.setText(str(error))

    def _tuning_saved(self, result):
        self._prefs_cache_token = None
        warning = result.get('warning') if isinstance(result, dict) else ''
        self.message.setText(warning or '')
        self.update_profile_summary()

    def _tuning_failed(self, error):
        self.message.setText(f'Could not save profile tuning: {error}')

    def _tuning_finished(self):
        if self.tuning_job is not None:
            self.tuning_job.deleteLater()
            self.tuning_job = None
        self.profile_apply_button.setEnabled(True)

    def update_idle_summary(self):
        if self.sleeping():
            self.summary.setText('This mouse is asleep. Move it to wake it before reading or changing power settings.')
        elif self.connected():
            self.summary.setText('Click Read power settings to inspect sleep timeout'
                                 + (', low-power mode and RGB lighting.' if self.is_v3 else ' and low-power mode.'))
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
        if not self.connected() or self.view is None or self.is_wired_v3():
            return
        payload = {}
        if 'idle_sleep_seconds' in self.baseline:
            minutes = self.sleep_min.value()
            if minutes != self.baseline['idle_sleep_seconds']:
                payload['idle_sleep_seconds'] = minutes * 60
        if 'low_power_percent' in self.baseline:
            if self.low_power.value() != self.baseline['low_power_percent']:
                payload['low_power_percent'] = self.low_power.value()
        if not self.is_v3 and self.battery_curve is not None and 'battery_curve' in self.baseline:
            if self.battery_curve.currentData() != self.baseline['battery_curve']:
                payload['battery_curve'] = self.battery_curve.currentData()
        if self.is_v3:
            if self.rgb_spin is not None and 'rgb_brightness' in self.baseline:
                if self.rgb_spin.value() != self.baseline['rgb_brightness']:
                    payload['rgb_brightness'] = self.rgb_spin.value()
            if self.led_max_spin is not None and 'led_max_battery_brightness' in self.baseline:
                if self.led_max_spin.value() != self.baseline['led_max_battery_brightness']:
                    payload['led_max_battery_brightness'] = self.led_max_spin.value()
            if self.smart_dim is not None and 'smart_illumination' in self.baseline:
                if self.smart_dim.currentData() != self.baseline['smart_illumination']:
                    payload['smart_illumination'] = self.smart_dim.currentData()
            if self.chroma_effect is not None and self.chroma_effect.currentData() is not None:
                payload['chroma_effect'] = self.chroma_effect.currentData()
                if self.chroma_color is not None and self.chroma_effect.currentData() in ('static', 'breathing', 'reactive'):
                    payload['chroma_color'] = self.chroma_color.text().strip() or '#00ff00'
        if not payload:
            self.message.setText('No power settings changed.')
            return
        self.send('power-apply', payload, 'Saving hardware power settings…')

    def apply_max_battery(self):
        if not self.connected() or self.is_wired_v3():
            return
        self.send('power-apply', {'preset': 'max-battery'}, 'Applying max-battery preset…')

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
        wired = self.is_wired_v3()
        writable = enabled and connected and self.view is not None and not wired
        self.read_button.setEnabled(enabled and connected)
        self.preset_button.setEnabled(enabled and connected and not wired)
        self.apply_button.setEnabled(writable)
        for key, widget in (
                ('idle_sleep_seconds', self.sleep_min),
                ('low_power_percent', self.low_power),
                ('battery_curve', self.battery_curve),
                ('rgb_brightness', self.rgb_spin),
                ('led_max_battery_brightness', self.led_max_spin),
                ('smart_illumination', self.smart_dim)):
            if widget is not None:
                widget.setEnabled(writable and key in self.baseline)
        if self.chroma_effect is not None:
            self.chroma_effect.setEnabled(writable)
        color_on = bool(writable and self.chroma_effect is not None
                        and self.chroma_effect.currentData() in ('static', 'breathing', 'reactive'))
        if self.chroma_color is not None:
            self.chroma_color.setEnabled(color_on)
        if self.color_pick_button is not None:
            self.color_pick_button.setEnabled(color_on)

    def show_view(self, view):
        self.view = view
        self.baseline = {}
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
            mins = max(1, min(15, round(sleep_s / 60)))
            self.sleep_min.setValue(mins)
            self.baseline['idle_sleep_seconds'] = mins
            parts.append(f'sleep {sleep_s // 60} min' if sleep_s % 60 == 0 else f'sleep {sleep_s} s')
        if isinstance(low_pct, int):
            clamped_low = max(5, min(100, low_pct))
            self.low_power.setValue(clamped_low)
            self.baseline['low_power_percent'] = clamped_low
            parts.append(f'low-power {low_pct}%')
        if isinstance(polling, int):
            parts.append(f'{polling} Hz')
        if not self.is_v3 and self.battery_curve is not None:
            curve = view.get('battery_curve')
            idx = self.battery_curve.findData(curve)
            supported = idx >= 0
            if self.battery_curve_label is not None:
                self.battery_curve_label.setVisible(supported)
            self.battery_curve.setVisible(supported)
            if supported:
                self.battery_curve.setCurrentIndex(idx)
                self.baseline['battery_curve'] = curve
                parts.append(f'battery {curve}')
        if self.is_v3:
            rgb = view.get('chroma_brightness') or {}
            levels = [info['percent'] for info in rgb.values() if isinstance(info, dict) and 'percent' in info]
            if levels and self.rgb_spin is not None:
                lvl = max(levels)
                self.rgb_spin.setValue(lvl)
                self.baseline['rgb_brightness'] = lvl
                parts.append(f'RGB {lvl}%')
            led_max = view.get('led_max_battery_brightness')
            if isinstance(led_max, dict) and isinstance(led_max.get('percent'), int) and self.led_max_spin is not None:
                self.led_max_spin.setValue(led_max['percent'])
                self.baseline['led_max_battery_brightness'] = led_max['percent']
            effects = view.get('chroma_effects') or {}
            first_effect = next((info for info in effects.values() if isinstance(info, dict) and info.get('effect')), None)
            if first_effect is not None:
                color = (first_effect.get('colors') or [''])[0]
                parts.append(f"effect {first_effect['effect']}" + (f' {color}' if color else ''))
                if color and self.chroma_color is not None:
                    self.chroma_color.setText(color)
            if self.chroma_effect is not None:
                self.chroma_effect.setCurrentIndex(0)
            si = view.get('smart_illumination')
            if isinstance(si, dict) and self.smart_dim is not None:
                key = si['mode'] if si.get('enabled') else 'disabled'
                idx = self.smart_dim.findData(key)
                if idx >= 0:
                    self.smart_dim.setCurrentIndex(idx)
                    self.baseline['smart_illumination'] = key
        if self.is_wired_v3():
            parts.append('read-only on USB cable')
        overrides = view.get('profile_polling') or {}
        if overrides:
            parts.append('profile polling: ' + ', '.join(f'{k}={v} Hz' for k, v in sorted(overrides.items())))
        self.summary.setText('Now: ' + ' · '.join(parts) if parts else 'Power settings read.')
        self.set_enabled(self.job is None)
