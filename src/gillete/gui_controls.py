"""Native control selector for the shared 12-button Naga layouts."""

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import (QButtonGroup, QGridLayout, QGroupBox,
                              QLabel, QPushButton, QVBoxLayout, QWidget)

from .model import CONTROL_NAMES, MODEL_CONTROLS, MODELS
from .gui_a_style import scaled
from .gui_widgets import ComboBox, plain
from .mapping_view import view


class ControlSelector(QWidget):
    edit_requested = Signal(str, bool)
    reveal_requested = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMaximumWidth(scaled(380))  # No minimum: with one, Qt would let the buttons get too narrow for their text.
        self.buttons = {}
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(QLabel('Click a control to edit its assignment.'))
        self.layer = ComboBox()
        self.layer.setAccessibleName('Layer to edit')
        self.layer.addItem('Edit Standard layer', False)
        self.layer.addItem('Edit HyperShift layer', True)
        self.layer.installEventFilter(self)
        layout.addWidget(self.layer)
        top = QGroupBox('Top, wheel and extra controls')
        grid = QGridLayout(top)
        for control, row, column, row_span, column_span in (
                ('left_click', 0, 0, 2, 1),
                ('wheel_up', 0, 1, 1, 1),
                ('right_click', 0, 2, 2, 1),
                ('wheel_click', 1, 1, 1, 1),
                ('wheel_tilt_left', 2, 0, 1, 1),
                ('wheel_down', 2, 1, 1, 1),
                ('wheel_tilt_right', 2, 2, 1, 1),
                ('dpi_up', 3, 0, 1, 1),
                ('dpi_down', 4, 0, 1, 1),
                ('top_front', 3, 1, 1, 1),
                ('top_rear', 4, 1, 1, 1),
                ('ring_finger', 3, 2, 2, 1),
                ('profile_button', 5, 0, 1, 3)):
            button = self.add_control(control, CONTROL_NAMES[control])
            grid.addWidget(button, row, column, row_span, column_span)
        layout.addWidget(top)
        side = QGroupBox('12-button side plate')
        grid = QGridLayout(side)
        for i in range(12):
            grid.addWidget(self.add_control(f'side_{i + 1}', str(i + 1)), i // 3, i % 3)
        layout.addWidget(side)
        self.assignment = QLabel()
        self.assignment.setTextFormat(Qt.TextFormat.PlainText)
        self.assignment.setWordWrap(True)
        layout.addWidget(self.assignment)
        layout.addStretch()
        self.current_model = MODELS[0]
        self.profile = self.profiles = None
        self.stored = None
        self.snapshot = None
        self.selected = None
        self.layer.currentIndexChanged.connect(self.update_assignment)

    def add_control(self, control, label):
        button = QPushButton(label)
        button.setMinimumHeight(32)
        button.setCheckable(True)
        button.setAccessibleName(CONTROL_NAMES[control])
        button.installEventFilter(self)
        self.group.addButton(button)
        self.buttons[control] = button
        button.clicked.connect(lambda _checked=False, c=control: self.activate(c))
        return button

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.FocusIn:
            self.reveal_requested.emit(watched)
        return super().eventFilter(watched, event)

    def activate(self, control):
        self.select(control)
        self.edit_requested.emit(control, self.layer.currentData())

    def select(self, control):
        if control in MODEL_CONTROLS[self.current_model]:
            self.selected = control
            self.buttons[control].setChecked(True)
            self.update_assignment()
            self.reveal_requested.emit(self.buttons[control])

    def show_unavailable(self, text):
        self.selected = None
        self.group.setExclusive(False)
        for button in self.buttons.values():
            button.setChecked(False)
        self.group.setExclusive(True)
        self.assignment.setText(text)

    def refresh(self, model, profile, stored=None, snapshot=None, profiles=None):
        self.current_model, self.profile, self.profiles = model, profile, profiles
        self.stored = stored
        self.snapshot = snapshot
        for control, button in self.buttons.items():
            supported = control in MODEL_CONTROLS[model]
            button.setVisible(supported)
            if supported:
                button.setToolTip(plain(f'{CONTROL_NAMES[control]}\n'
                                        f'Standard: {self.describe_assignment(control, False)}\n'
                                        f'HyperShift: {self.describe_assignment(control, True)}'))
        if self.selected not in MODEL_CONTROLS[model]:
            self.selected = 'side_1'
        self.select(self.selected)

    def describe_assignment(self, control, shifted):
        return view(self.profile, self.current_model, control, shifted, self.stored, self.snapshot, self.profiles).text

    def update_assignment(self):
        if self.profile is not None and self.selected in MODEL_CONTROLS[self.current_model]:
            name = CONTROL_NAMES[self.selected]
            description = self.describe_assignment(self.selected, self.layer.currentData())
            self.assignment.setText(f'{name}: {description}')
