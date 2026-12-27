"""Hardware power and battery-saving card on each mouse's Performance page."""

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QColorDialog, QLineEdit

from .gui_a_parts import labelled, push
from .gui_a_settings_card import Field, SettingsCard, SettingSpin, combo, inside, reported, row
from .gui_a_style import scaled
from .gui_a_tuning import ProfileTuning
from .model import MODELS
from .power_controls import max_battery_preset

SMART_DIM_ITEMS = (('Turn LEDs off when idle', 'off'), ('Dim to 25% when idle', 'quarter'),
                   ('Dim to 50% when idle', 'half'), ('Never dim (disabled)', 'disabled'))
BATTERY_CURVE_ITEMS = (('Alkaline', 'alkaline'), ('NiMH rechargeable', 'nimh'), ('Lithium', 'lithium'))
CHROMA_EFFECT_ITEMS = (('Keep current', None), ('Off', 'off'), ('Static', 'static'),
                       ('Breathing', 'breathing'), ('Spectrum cycling', 'spectrum'),
                       ('Reactive', 'reactive'))
COLOR_EFFECTS = ('static', 'breathing', 'reactive')
DEFAULT_COLOR = '#00ff00'


def sleep_time(seconds):
    return f'{seconds} s' if seconds % 60 else f'{seconds // 60} min'


def sleep_minutes(view):
    seconds = view.get('idle_sleep_seconds')
    if not isinstance(seconds, int):
        return None
    return seconds // 60 if seconds % 60 == 0 and 1 <= seconds // 60 <= 15 else sleep_time(seconds)


def low_power(view):
    percent = view.get('low_power_percent')
    if not isinstance(percent, int):
        return None
    return percent if 5 <= percent <= 100 else f'{percent}%'


def rgb_level(view):
    """The mouse keeps one level per zone, and Gillete sets them all alike; another program may not have."""
    zones = (view.get('chroma_brightness') or {}).values()
    levels = sorted(zone['percent'] for zone in zones if isinstance(zone, dict) and 'percent' in zone)
    if not levels:
        return None
    return levels[0] if levels[0] == levels[-1] else f'{levels[0]} to {levels[-1]}%'


def smart_dim_choice(view):
    state = view.get('smart_illumination')
    if not isinstance(state, dict):
        return None
    return state['mode'] if state.get('enabled') else 'disabled'


def current_effect(view):
    """The first zone's effect and its first color; each may be empty."""
    zones = (view.get('chroma_effects') or {}).values()
    zone = next((zone for zone in zones if isinstance(zone, dict) and zone.get('effect')), {})
    return zone.get('effect', ''), (zone.get('colors') or [''])[0]


class PowerCard(SettingsCard):
    """Idle sleep timeout, low-power threshold, V2 battery curve, and V3 RGB lighting."""

    title = 'Battery and power saving'
    read_label, apply_label = 'Read power settings', 'Apply power settings'
    read_command, apply_command = 'power-read', 'power-apply'
    topic = 'power settings'

    def __init__(self, tab):
        self.is_v3 = tab.model == MODELS[1]
        wanted = ', low-power threshold and RGB lighting.' if self.is_v3 else ' and low-power threshold.'
        self.tip = 'Read or tune hardware sleep timeout' + wanted
        self.invitation = 'Choose “Read power settings” to see the sleep timeout' + wanted
        super().__init__(tab)
        self.preset_button = push('Max battery preset', self.apply_max_battery, small=True)
        self.actions.insertWidget(2, self.preset_button)
        self.tuning = ProfileTuning(self.tab, self.frame)
        self.layout.addLayout(self.tuning.layout)
        self.show_view(None)

    def build(self, controls):
        first = row()
        self.sleep_min = SettingSpin(1, 15)
        labelled(first, 'Sleep (min)', self.sleep_min, 'Hardware idle sleep timeout in minutes')
        self.low_power = SettingSpin(5, 100, step=5)
        labelled(first, 'Low power (%)', self.low_power, 'Hardware low-power mode battery percentage')
        self.fields += [
            Field('idle_sleep_seconds', self.sleep_min, sleep_minutes, to_setting=lambda minutes: minutes * 60),
            Field('low_power_percent', self.low_power, low_power),
        ]
        if self.is_v3:
            self.build_lighting(controls, first)
        else:
            self.battery_curve = combo(BATTERY_CURVE_ITEMS)
            self.battery_curve_label = labelled(first, 'Battery type', self.battery_curve,
                                                'V2 AA battery chemistry discharge curve')
            self.fields.append(Field('battery_curve', self.battery_curve, reported('battery_curve', str),
                                     label=self.battery_curve_label))
        first.addStretch(1)
        controls.insertLayout(0, first)

    def build_lighting(self, controls, first):
        self.rgb_spin = SettingSpin(0, 100, step=10)
        labelled(first, 'RGB (%)', self.rgb_spin, 'V3 Pro RGB brightness percentage')
        self.led_max_spin = SettingSpin(0, 100, step=10)
        labelled(first, 'Max on battery (%)', self.led_max_spin, 'V3 Pro max LED brightness on battery percentage')
        effects = row()
        self.smart_dim = combo(SMART_DIM_ITEMS)
        labelled(effects, 'Smart dim', self.smart_dim, 'V3 Pro smart illumination dimming')
        self.chroma_effect = combo(CHROMA_EFFECT_ITEMS)
        self.chroma_effect.currentIndexChanged.connect(lambda _index: self.set_enabled(self.job is None))
        labelled(effects, 'RGB effect', self.chroma_effect, 'V3 Pro Chroma quick lighting effect')
        self.chroma_color = QLineEdit(DEFAULT_COLOR)
        self.chroma_color.setMaxLength(7)
        self.chroma_color.setFixedWidth(scaled(100))
        self.chroma_color.setPlaceholderText(DEFAULT_COLOR)
        labelled(effects, 'Color', self.chroma_color, 'V3 Pro RGB effect hex color')
        self.color_pick_button = push('Pick…', self.pick_chroma_color, small=True)
        self.color_pick_button.setAccessibleName('Choose RGB color')
        effects.addWidget(self.color_pick_button)
        effects.addStretch(1)
        controls.addLayout(effects)
        self.fields += [
            Field('rgb_brightness', self.rgb_spin, rgb_level),
            Field('led_max_battery_brightness', self.led_max_spin, inside('led_max_battery_brightness', 'percent')),
            Field('smart_illumination', self.smart_dim, smart_dim_choice),
        ]

    def pick_chroma_color(self):
        initial = QColor(self.chroma_color.text().strip() or DEFAULT_COLOR)
        chosen = QColorDialog.getColor(initial if initial.isValid() else QColor(DEFAULT_COLOR),
                                       self.frame, 'Choose RGB color')
        if chosen.isValid():
            self.chroma_color.setText(chosen.name())

    def status_changed(self):
        self.tuning.sync_profiles()
        super().status_changed()

    def edited(self):
        edits = super().edited()
        effect = self.chroma_effect.currentData() if self.is_v3 else None
        if effect is not None:  # An explicit choice, not a comparison: "Keep current" sends nothing.
            edits['chroma_effect'] = effect
            if effect in COLOR_EFFECTS:
                edits['chroma_color'] = self.chroma_color.text().strip() or DEFAULT_COLOR
        return edits

    def put_back(self, edits):
        rest = super().put_back(edits)
        if effect := rest.pop('chroma_effect', None):
            self.chroma_effect.setCurrentIndex(self.chroma_effect.findData(effect))
            self.chroma_color.setText(rest.pop('chroma_color', self.chroma_color.text()))
        return rest

    def changes(self):
        edited = self.edited()
        return super().changes() | {name: edited[name] for name in ('chroma_effect', 'chroma_color') if name in edited}

    def apply_max_battery(self):
        if self.connected() and not self.read_only():
            # The answer shows the mouse afresh. Edits the preset does not replace come back on top of it.
            preset = max_battery_preset(0xE8 if self.is_v3 else 0xB4)
            edited = self.kept | self.edited()
            self.sent = {name: value for name, value in edited.items() if getattr(preset, name, None) is not None}
            self.kept = {name: value for name, value in edited.items() if name not in self.sent}
            self.send('power-apply', {'preset': 'max-battery'}, 'Applying max-battery preset…')

    def set_enabled(self, enabled):
        super().set_enabled(enabled)
        self.preset_button.setEnabled(enabled and self.connected() and not self.read_only())
        if self.is_v3:
            writable = self.writable(enabled)
            self.chroma_effect.setEnabled(writable)
            colored = writable and self.chroma_effect.currentData() in COLOR_EFFECTS
            self.chroma_color.setEnabled(colored)
            self.color_pick_button.setEnabled(colored)

    def show_view(self, view):
        if self.is_v3:
            self.chroma_effect.setCurrentIndex(0)
            _, color = current_effect(view or {})
            if color:
                self.chroma_color.setText(color)
        super().show_view(view)

    def extra_notes(self, view):
        seconds, notes = view.get('idle_sleep_seconds'), []
        if isinstance(seconds, int):
            notes.append('sleep ' + sleep_time(seconds))
        if isinstance(view.get('low_power_percent'), int):
            notes.append(f"low-power {view['low_power_percent']}%")
        if 'battery_curve' in self.baseline:
            notes.append(f"battery {self.baseline['battery_curve']}")
        level = rgb_level(view)
        if self.is_v3 and level is not None:
            notes.append(f'RGB {level}%' if isinstance(level, int) else f'RGB {level}, not the same in every zone')
        effect, color = current_effect(view)
        if self.is_v3 and effect:
            notes.append(f'effect {effect} {color}'.rstrip())
        return notes
