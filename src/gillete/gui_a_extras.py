"""Hardware HyperScroll Pro and optical sensor calibration card on Performance."""

from .gui_a_parts import labelled
from .gui_a_settings_card import Field, SettingsCard, SettingSpin, check, combo, inside, reported, row
from .hardware_extras import SCROLL_LEVELS
from .model import MODELS

WHEEL_MODE_ITEMS = (
    ('Tactile', 'tactile'),
    ('Free-spin', 'free_spin'),
    ('Precision tactile', 'precision_tactile'),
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


def level_box(setting):
    levels = SCROLL_LEVELS[setting]
    return SettingSpin(levels[0], levels[-1])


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
        self.lift_off = combo(LIFT_OFF_ITEMS)
        labelled(sensor, 'Lift-off distance', self.lift_off, 'Optical sensor lift-off distance')
        sensor.addStretch(1)
        controls.addLayout(sensor)
        self.fields += [
            Field('smart_tracking', self.smart_tracking, reported('smart_tracking', bool),
                  lambda on: f"Smart Tracking {'on' if on else 'off'}"),
            Field('lift_off_distance', self.lift_off, inside('lift_off_distance', 'distance'),
                  lambda distance: f'lift-off {distance}'.replace('_', ' ')),
        ]

    def build_scroll(self, controls):
        wheel = row()
        self.wheel_mode = combo(WHEEL_MODE_ITEMS)
        labelled(wheel, 'Wheel mode', self.wheel_mode, 'V3 HyperScroll wheel mode')
        self.smart_reel_auto = check('Smart-Reel auto', 'V3 Smart-Reel automatic free-spin')
        wheel.addWidget(self.smart_reel_auto)
        self.smart_reel_level = level_box('smart_reel_level')
        labelled(wheel, 'Threshold', self.smart_reel_level, 'V3 Smart-Reel threshold level')
        wheel.addStretch(1)
        controls.addLayout(wheel)

        feel = row()
        self.scroll_stage = combo(SCROLL_STAGE_ITEMS)
        self.scroll_stage_label = labelled(feel, 'Scroll preset', self.scroll_stage, 'V3 HyperScroll haptic preset')
        self.scroll_accel = check('Scroll acceleration', 'V3 scroll acceleration')
        feel.addWidget(self.scroll_accel)
        self.scroll_accel_level = level_box('scroll_accel_level')
        labelled(feel, 'Level', self.scroll_accel_level, 'V3 scroll acceleration level')
        self.browsing_mode = check('Browsing mode', 'V3 haptic browsing mode')
        feel.addWidget(self.browsing_mode)
        feel.addStretch(1)
        controls.addLayout(feel)
        self.fields += [
            Field('wheel_mode', self.wheel_mode, reported('wheel_mode', str),
                  lambda mode: f"wheel {mode.replace('_', ' ')}"),
            Field('smart_reel_auto', self.smart_reel_auto, reported('smart_reel_auto', bool),
                  lambda on: 'Smart-Reel auto on' if on else ''),
            Field('smart_reel_level', self.smart_reel_level, reported('smart_reel_level', int)),
            Field('scroll_stage', self.scroll_stage, inside('scroll_stage', 'name'),
                  lambda name: f"preset {str(name).replace('_', ' ')}", label=self.scroll_stage_label),
            Field('scroll_acceleration', self.scroll_accel, reported('scroll_acceleration', bool),
                  lambda on: 'scroll accel on' if on else ''),
            Field('scroll_accel_level', self.scroll_accel_level, reported('scroll_accel_level', int)),
            Field('scroll_browsing_mode', self.browsing_mode, reported('scroll_browsing_mode', bool)),
        ]
