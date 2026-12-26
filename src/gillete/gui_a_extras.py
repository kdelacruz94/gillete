"""Hardware HyperScroll Pro and optical sensor calibration card on Performance."""

from .gui_a_parts import labelled, text
from .gui_a_settings_card import Field, SettingsCard, SettingSpin, check, combo, inside, reported, row
from .hardware_extras import DEFAULT_LANDING, DEFAULT_LIFT, LANDING_STEPS, LIFT_STEPS, SCROLL_LEVELS
from .model import MODELS

WHEEL_MODE_ITEMS = (
    ('Tactile', 'tactile'),
    ('Free-spin', 'free_spin'),
    ('Precision tactile', 'precision_tactile'),
)
WHEEL_BUTTON_ITEMS = (
    ('All three modes', 'tactile,free_spin,precision_tactile'),
    ('Tactile and free-spin', 'tactile,free_spin'),
    ('Tactile and precision tactile', 'tactile,precision_tactile'),
    ('Free-spin and precision tactile', 'free_spin,precision_tactile'),
    ('Only tactile', 'tactile'),
    ('Only free-spin', 'free_spin'),
    ('Only precision tactile', 'precision_tactile'),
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
)
V2_LIFT_OFF_ITEMS = (
    *LIFT_OFF_ITEMS,
    ('Asymmetric (land 1 / lift 2)', 'asymmetric_1_2'),
    ('Asymmetric (land 1 / lift 3)', 'asymmetric_1_3'),
    ('Asymmetric (land 2 / lift 3)', 'asymmetric_2_3'),
)
V3_LIFT_OFF_ITEMS = (*LIFT_OFF_ITEMS, ('Separate lift-off and landing', 'separate'))


def separate_step(name, start):
    """Read one of the separate distances. While the mouse uses a single one, it is the one to start with."""
    def read(view):
        lift = view.get('lift_off_distance')
        return (lift.get(name) if lift.get('distance') == 'separate' else start) if isinstance(lift, dict) else None
    return read


def level_box():
    return SettingSpin(SCROLL_LEVELS[0], SCROLL_LEVELS[-1])


class HardwareExtrasCard(SettingsCard):
    """V3 HyperScroll Pro controls and V2/V3 optical sensor calibration."""

    apply_label = 'Apply changes'
    read_command, apply_command = 'extras-read', 'extras-apply'
    topic = 'scroll and sensor settings'

    def __init__(self, tab):
        self.is_v3 = tab.model == MODELS[1]
        if self.is_v3:
            self.title = 'HyperScroll Pro and optical sensor'
            self.tip = ('Inspect or tune V3 HyperScroll Pro wheel modes, Smart-Reel, scroll acceleration, '
                        'Smart Tracking and lift-off distance.')
            self.read_label = 'Read scroll and sensor'
        else:
            self.title = 'Optical sensor calibration'
            self.tip = 'Inspect or tune optical Smart Tracking and lift-off distance.'
            self.read_label = 'Read sensor'
            self.topic = 'sensor settings'
        self.invitation = f'Choose “{self.read_label}” to see what this mouse is using now.'
        super().__init__(tab)
        self.show_view(None)

    def build(self, controls):
        if self.is_v3:
            self.build_scroll(controls)
        sensor = row()
        self.smart_tracking = check('Smart Tracking', 'Optical sensor Smart Tracking')
        sensor.addWidget(self.smart_tracking)
        self.lift_off = combo(V3_LIFT_OFF_ITEMS if self.is_v3 else V2_LIFT_OFF_ITEMS)
        labelled(sensor, 'Lift-off distance', self.lift_off, 'Optical sensor lift-off distance')
        sensor.addStretch(1)
        controls.addLayout(sensor)
        if self.is_v3:
            self.build_separate(controls)
        self.fields += [
            Field('smart_tracking', self.smart_tracking, reported('smart_tracking', bool),
                  lambda on: f"Smart Tracking {'on' if on else 'off'}"),
            Field('lift_off_distance', self.lift_off, inside('lift_off_distance', 'distance'),
                  lambda distance: '' if distance == 'separate' else f'lift-off {distance}'.replace('_', ' ')),
        ]

    def build_separate(self, controls):
        steps = row()
        self.lift_steps = SettingSpin(LIFT_STEPS[0], LIFT_STEPS[-1])
        labelled(steps, 'Lift-off at', self.lift_steps, 'V3 separate lift-off distance')
        self.landing_steps = SettingSpin(LANDING_STEPS[0], LANDING_STEPS[-1])
        labelled(steps, 'Landing at', self.landing_steps, 'V3 separate landing distance')
        steps.addWidget(text('Landing has to be the lower one. Separate distances turn Smart Tracking on.',
                             muted=True, small=True))
        steps.addStretch(1)
        controls.addLayout(steps)
        self.lift_off.currentIndexChanged.connect(lambda _index: self.set_enabled(self.job is None))
        self.fields += [
            Field('lift_off_steps', self.lift_steps, separate_step('lift', DEFAULT_LIFT)),
            Field('landing_steps', self.landing_steps, separate_step('landing', DEFAULT_LANDING)),
        ]

    def edited(self):
        edits = super().edited()
        if self.is_v3 and self.lift_off.currentData() != 'separate':
            edits = {name: value for name, value in edits.items() if name not in ('lift_off_steps', 'landing_steps')}
        return edits

    def set_enabled(self, enabled):
        super().set_enabled(enabled)
        if self.is_v3 and self.lift_off.currentData() != 'separate':
            self.lift_steps.setEnabled(False)
            self.landing_steps.setEnabled(False)

    def extra_notes(self, view):
        lift = view.get('lift_off_distance')
        return [f"lift-off {lift['lift']}, landing {lift['landing']}"] if isinstance(lift, dict) and 'lift' in lift else []

    def build_scroll(self, controls):
        wheel = row()
        self.wheel_mode = combo(WHEEL_MODE_ITEMS)
        labelled(wheel, 'Wheel mode', self.wheel_mode, 'V3 HyperScroll wheel mode')
        self.wheel_button_modes = combo(WHEEL_BUTTON_ITEMS)
        self.wheel_button_modes_label = labelled(wheel, 'Wheel button uses', self.wheel_button_modes,
                                                 'V3 wheel modes that the button behind the wheel steps through')
        wheel.addStretch(1)
        controls.addLayout(wheel)

        wheel = row()
        self.smart_reel_auto = check('Smart-Reel auto', 'V3 Smart-Reel automatic free-spin')
        wheel.addWidget(self.smart_reel_auto)
        self.smart_reel_level = level_box()
        labelled(wheel, 'Threshold', self.smart_reel_level, 'V3 Smart-Reel threshold level')
        wheel.addStretch(1)
        controls.addLayout(wheel)

        feel = row()
        self.scroll_stage = combo(SCROLL_STAGE_ITEMS)
        self.scroll_stage_label = labelled(feel, 'Scroll preset', self.scroll_stage, 'V3 HyperScroll haptic preset')
        self.scroll_accel = check('Scroll acceleration', 'V3 scroll acceleration')
        feel.addWidget(self.scroll_accel)
        self.scroll_accel_level = level_box()
        labelled(feel, 'Level', self.scroll_accel_level, 'V3 scroll acceleration level')
        self.browsing_mode = check('Browsing mode', 'V3 haptic browsing mode')
        feel.addWidget(self.browsing_mode)
        feel.addStretch(1)
        controls.addLayout(feel)
        self.fields += [
            Field('wheel_mode', self.wheel_mode, reported('wheel_mode', str),
                  lambda mode: f"wheel {mode.replace('_', ' ')}"),
            Field('wheel_button_modes', self.wheel_button_modes, reported('wheel_button_modes', str),
                  lambda modes: '' if modes == WHEEL_BUTTON_ITEMS[0][1] else
                  f"wheel button {modes.replace(',', ' and ').replace('_', ' ')}", label=self.wheel_button_modes_label),
            Field('smart_reel_auto', self.smart_reel_auto, reported('smart_reel_auto', bool),
                  lambda on: 'Smart-Reel auto on' if on else ''),
            Field('smart_reel_level', self.smart_reel_level, reported('smart_reel_level', int)),
            Field('scroll_stage', self.scroll_stage, inside('scroll_stage', 'name'),
                  lambda name: f"preset {str(name).replace('_', ' ')}", label=self.scroll_stage_label),
            Field('scroll_acceleration', self.scroll_accel, reported('scroll_acceleration', bool),
                  lambda on: 'scroll accel on' if on else ''),
            Field('scroll_accel_level', self.scroll_accel_level, reported('scroll_accel_level', int)),
            Field('scroll_browsing_mode', self.browsing_mode, reported('scroll_browsing_mode', bool), label=self.browsing_mode),
        ]
