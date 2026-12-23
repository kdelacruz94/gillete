"""Native editor; service startup is opt-in and mouse-memory writes are explicit."""

from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QComboBox, QHBoxLayout, QHeaderView, QLabel, QMenu, QMessageBox, QPushButton, QSizePolicy,
    QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from .examples import example_profiles
from .gui_a_parts import mouse_mark, Toast
from .gui_a_style import palette, scaled, sheet
from .gui_action_dialog import ActionDialog
from .gui_controls import ControlSelector
from .gui_editor_window import EditorWindow, OpenEdit
from .gui_profile_actions import ProfileActions
from .gui_review import review_table
from .gui_rules import RulesTable
from .gui_widgets import ask_menu, button, ComboBox, plain, run_dialog, ScrollArea, Table
from .hypershift import availability, resolve_action
from .mapping_view import (LAYER_NAMES, MODEL_NAMES, editing_action, explicit_action, rows as mapping_rows,
                           scoped_profile, view as mapping_view)
from .model import CONTROL_NAMES, Layers, MODEL_CONTROLS, MODELS
from .profiles import ProfileStore
from .shortcuts import describe
from .stored_actions import from_snapshot


SAVED = 'Saved locally. Mouse memory is unchanged.'


def overridden(view):
    """True when a mapping's effective value comes from the mouse's own override."""
    return 'This mouse’s override' in view.source


class MainWindow(ProfileActions, EditorWindow):
    def __init__(self, store: ProfileStore):
        super().__init__(store)
        self.make_panels(self.current)
        self.setWindowTitle('Gillete · Classic editor')
        self.setPalette(palette())
        self.setStyleSheet(sheet())
        self.setWindowIcon(QIcon(mouse_mark()))
        self.resize(1120, 780)
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        self.status = QLabel("Profile editor • Local profiles and mouse memory are saved separately")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.status)
        selectors = QHBoxLayout()
        self.model = ComboBox()
        self.model.setAccessibleName('Mouse to edit')
        for model, name in MODEL_NAMES.items():
            self.model.addItem(name, model)
        selectors.addWidget(self.model)
        self.profile = ComboBox()
        self.profile.setAccessibleName('Profile to edit')
        self.profile.setMinimumContentsLength(12)
        self.profile.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        selectors.addWidget(self.profile, 1)
        self.scope = ComboBox()
        self.scope.setAccessibleName('Mapping scope')
        self.scope.addItem("Shared mappings", "common")
        self.scope.addItem("This mouse's overrides", "device")
        selectors.addWidget(self.scope)
        layout.addLayout(selectors)
        toolbar = QHBoxLayout()
        for text, callback in [("New", self.new_profile), ("Duplicate", self.duplicate), ("Rename", self.rename),
                               ("Delete", self.delete), ("Import", self.import_profile), ("Export", self.export_profile),
                               ("Shortcut examples…", self.add_examples)]:
            button(text, callback, toolbar).setProperty("small", True)
        layout.addLayout(toolbar)
        button('Standalone mappings…', self.edit_standalone, toolbar).setProperty('small', True)
        selection = QHBoxLayout()
        button("Pin selected profile", self.pin, selection)
        button("Automatic", self.automatic, selection)
        button("Set as default", self.set_default, selection)
        self.mode_label = QLabel()
        self.mode_label.setWordWrap(True)
        self.mode_label.setTextFormat(Qt.TextFormat.PlainText)
        self.mode_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        selection.addWidget(self.mode_label, 1)
        layout.addLayout(selection)
        self.tabs = tabs = QTabWidget()
        layout.addWidget(tabs, 1)
        self.mapping = Table(0, 3)
        self.mapping_rows = []
        self.mapping.setHorizontalHeaderLabels(["Button", LAYER_NAMES[False], LAYER_NAMES[True]])
        self.mapping.setEditTriggers(Table.EditTrigger.NoEditTriggers)
        self.mapping.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        review_table(self.mapping, 'Button assignments')
        self.mapping.cellActivated.connect(self.edit_mapping)
        self.mapping.menu_requested.connect(self.mapping_menu)
        mapping_page = QWidget()
        mapping_page_layout = QVBoxLayout(mapping_page)
        self.mapping_scope = QLabel()
        self.mapping_scope.setWordWrap(True)
        self.mapping_scope.setTextFormat(Qt.TextFormat.PlainText)
        mapping_page_layout.addWidget(self.mapping_scope)
        self.other_mouse = QPushButton('Show V3-only assignments on the Naga V3 Pro')
        self.other_mouse.clicked.connect(lambda: self.model.setCurrentIndex(self.model.findData(MODELS[1])))
        mapping_page_layout.addWidget(self.other_mouse)
        self.shift_status = QLabel()
        self.shift_status.setWordWrap(True)
        self.shift_status.setTextFormat(Qt.TextFormat.PlainText)
        mapping_page_layout.addWidget(self.shift_status)
        mapping_layout = QHBoxLayout()
        mapping_page_layout.addLayout(mapping_layout, 1)
        self.control_selector = ControlSelector(self)
        self.control_selector.edit_requested.connect(self.edit_selected_control)
        self.mapping.currentCellChanged.connect(self.mapping_selected)
        self.control_scroll = ScrollArea(self.control_selector, 'Mouse buttons')
        self.control_scroll.setMinimumWidth(scaled(330))
        self.control_scroll.setMaximumWidth(scaled(400))
        self.control_selector.reveal_requested.connect(self.control_scroll.ensureWidgetVisible)
        mapping_layout.addWidget(self.control_scroll)
        mapping_layout.addWidget(self.mapping, 1)
        tabs.addTab(mapping_page, "Buttons && macros")
        rules_page = QWidget()
        rules_layout = QVBoxLayout(rules_page)
        guidance = QLabel("Use * for any text or ? for one character. The highest priority enabled rule wins.")
        guidance.setWordWrap(True)
        rules_layout.addWidget(guidance)
        self.rules = RulesTable(lambda: self.config.profiles)
        save_keys = QShortcut(QKeySequence.StandardKey.Save, rules_page)
        save_keys.activated.connect(self.save_rules)
        rules_layout.addWidget(self.rules)
        rule_tools = QHBoxLayout()
        button("Add rule", self.add_rule, rule_tools)
        self.application_button = button('Running program…', self.choose_application, rule_tools)
        button("Remove rule", self.remove_rule, rule_tools)
        button("Save rules", self.save_rules, rule_tools)
        button('Preview rules…', self.preview_rules, rule_tools)
        rules_layout.addLayout(rule_tools)
        tabs.addTab(rules_page, "Program profiles")
        tabs.addTab(self.diagnostics, "Devices && diagnostics")
        self.hardware.snapshot_changed.connect(lambda _snapshot: self.refresh())
        tabs.addTab(self.hardware, "Mouse memory && settings")
        self.hypershift.changed.connect(self.hold_changed)
        self.before_hold = None
        self.service.updated.connect(self.service_status)
        tabs.addTab(self.service, 'Software control')
        tabs.addTab(ScrollArea(self.startup, 'Startup page'), 'Startup')
        self.toast = Toast(root)
        self.profile.currentIndexChanged.connect(self.refresh)
        self.model.currentIndexChanged.connect(self.refresh)
        self.scope.currentIndexChanged.connect(self.refresh)
        self.load_profiles()
        self.rules.load(self.config.rules)
        self.refresh_devices()
        self.install_tray()

    def service_status(self, state):
        self.diagnostics.set_service_state(state, self.service.last_error)
        active = [MODEL_NAMES[model] for model in MODELS if state and state['devices'][model]['active']]
        text = (
            ('Software control: ' + ', '.join(active))
            if active
            else 'Software control is inactive'
            if state
            else 'Background service is not reachable'
        )
        self.status.setText(text + ' • Local profiles and mouse memory are saved separately')
        if self.tray:
            names = self.service.profile_names
            details = (
                [f"{MODEL_NAMES[m]}: {names.get(d['profile'], d['profile'])} ({d['mode']})"
                 for m, d in state['devices'].items() if d['active']]
                if state
                else []
            )
            self.tray.setToolTip('Gillete — ' + ('; '.join(details) if details else text))

    def current(self):
        return self.config.profiles[self.profile.currentData()]

    @property
    def profile_actions(self):
        return self

    @property
    def editor_window(self):
        return self

    @property
    def chosen(self):
        return self.profile.currentData()

    def choose(self, identifier):
        self.load_profiles(identifier)

    def show_profiles(self):
        self.load_profiles()

    def show_rule_owner(self, identifier):  # Every rule is in the one table here.
        self.tabs.setCurrentIndex(1)

    def profile_made(self, identifier, model):
        self.model.setCurrentIndex(self.model.findData(model))
        self.scope.setCurrentIndex(self.scope.findData('device'))
        self.load_profiles(identifier)
        self.tabs.setCurrentIndex(0)

    def edit_standalone(self, model=None, identifier=None):
        # The review can target a different mouse from the toolbar selection.
        return super().edit_standalone(model or self.model.currentData(), identifier or self.chosen)

    def load_profiles(self, selected=None):
        self.service.profile_names = {p.id: p.name for p in self.config.profiles.values()}
        selected, deleted = selected or self.profile.currentData(), ''
        if selected not in self.config.profiles:  # None yet, or it was deleted.
            deleted, selected = self.profile.currentText(), self.config.defaults[self.model.currentData()]
        self.profile.blockSignals(True)
        self.profile.clear()
        for profile in self.config.profiles.values():
            self.profile.addItem(profile.name, profile.id)
        index = self.profile.findData(selected)
        self.profile.setCurrentIndex(max(index, 0))
        self.profile.blockSignals(False)
        self.rules.refresh_profiles()
        self.refresh()
        if deleted:
            self.say(f'“{deleted}” was deleted. This window shows “{self.current().name}” now.')

    def refresh(self):
        if not self.profile.currentData():
            return
        self.end_preview()
        model = self.model.currentData()
        profile = self.current()
        snapshot = self.hardware.snapshot
        stored_models = {snapshot.model: from_snapshot(snapshot)[0]} if snapshot and snapshot.bank == snapshot.active else {}
        stored = stored_models.get(model)
        self.shift_status.setText(availability(profile, model, stored, shared=self.shares_hypershift()).message)
        self.control_selector.refresh(model, profile, stored, snapshot, self.config.profiles)
        row = self.mapping.currentRow()
        selected_column = max(1, self.mapping.currentColumn())
        selected = self.mapping_rows[row][1] if 0 <= row < len(self.mapping_rows) else 'side_1'
        self.mapping.blockSignals(True)
        self.mapping_rows = mapping_rows(profile, model)
        self.mapping.setRowCount(len(self.mapping_rows))
        for row, (row_model, control) in enumerate(self.mapping_rows):
            foreign = row_model != model
            name = CONTROL_NAMES[control] + (' · V3 only' if foreign else '')
            self.mapping.setItem(row, 0, QTableWidgetItem(name))
            row_stored = stored_models.get(row_model)
            for column, shifted in ((1, False), (2, True)):
                assignment = mapping_view(profile, row_model, control, shifted, row_stored, snapshot, self.config.profiles)
                text = assignment.text
                if foreign:
                    alternatives = profile.standalone.get(row_model, Layers())
                    alternative = (alternatives.shifted if shifted else alternatives.normal).get(control)
                    if alternative is not None:
                        text += '\nStandalone: ' + describe(alternative, self.config.profiles)
                item = QTableWidgetItem(text)
                hint = ('Available on the Naga V3 Pro only. Double-click to view that mouse.' if foreign else
                        'Double-click to edit the selected scope. Right-click to remove an explicit assignment.')
                item.setToolTip(plain(f'{assignment.text}\n{hint}'))
                self.mapping.setItem(row, column, item)
            if foreign:
                for column in range(3):
                    cell = self.mapping.item(row, column)
                    if cell is not None:
                        font = cell.font()
                        font.setItalic(True)
                        cell.setFont(font)
        selected_row = next((i for i, (_, control) in enumerate(self.mapping_rows) if control == selected), 0)
        self.mapping.resizeRowsToContents()  # Now: the next line scrolls to the row.
        self.mapping.setCurrentCell(selected_row, selected_column)
        self.mapping.blockSignals(False)
        self.mapping_selected(selected_row, selected_column, -1, -1)
        if model in self.hypershift.held:
            self.hold_changed(model, True)
        shared = self.scope.currentData() == 'common'
        self.mapping_scope.setText('Editing shared mappings. Each cell shows the effective action and its source. '
                                  'A mouse-specific override takes priority over a shared edit.' if shared else
                                  f'Editing {MODEL_NAMES[model]} overrides. Shared mappings apply where no override is assigned.')
        self.other_mouse.setVisible(any(m != model for m, _ in self.mapping_rows))
        pinned = self.config.pinned.get(model)
        self.mode_label.setText("Pinned: " + self.config.profiles[pinned].name if pinned else "Automatic (saved preference)")

    def hold_changed(self, model, held):
        if model != self.model.currentData():
            return
        if not held:
            self.end_preview()
        elif self.before_hold is None:
            self.before_hold = self.mapping.currentColumn(), self.control_selector.layer.currentIndex()
            header = self.mapping.horizontalHeaderItem(2)
            if header is not None:
                header.setText('HyperShift · held')
            self.preview_column(2, 1)

    def end_preview(self):
        if self.before_hold is not None:
            header = self.mapping.horizontalHeaderItem(2)
            if header is not None:
                header.setText('HyperShift')
            self.preview_column(*self.before_hold)
            self.before_hold = None

    def preview_column(self, column, layer):
        # No selection callbacks, scrolling the control panel or opening an editor.
        with QSignalBlocker(self.mapping):
            self.mapping.setCurrentCell(self.mapping.currentRow(), column)
        self.control_selector.layer.setCurrentIndex(layer)

    def edit_selected_control(self, control, shifted):
        row = MODEL_CONTROLS[self.model.currentData()].index(control)
        column = 2 if shifted else 1
        self.mapping.setCurrentCell(row, column)
        target_item = self.mapping.item(row, column)
        if target_item is not None:
            self.mapping.scrollToItem(target_item)
        self.edit_mapping(row, column)

    def mapping_selected(self, row, column, _old_row, _old_column):
        if 0 <= row < len(self.mapping_rows):
            model, control = self.mapping_rows[row]
            if model != self.model.currentData():
                self.control_selector.show_unavailable(CONTROL_NAMES[control] + ' is available on the Naga V3 Pro only.')
                return
            self.control_selector.select(control)
            if column in (1, 2):
                self.control_selector.layer.setCurrentIndex(column - 1)

    def edit_mapping(self, row, column):
        if column not in (1, 2) or not 0 <= row < len(self.mapping_rows):
            return
        model = self.model.currentData()
        row_model, control = self.mapping_rows[row]
        if row_model != model:
            self.model.setCurrentIndex(self.model.findData(row_model))
            return
        profile = self.current()
        scope = self.scope.currentData()
        snapshot = self.hardware.snapshot
        stored = self.stored(model)
        normal = resolve_action(scoped_profile(profile, scope), model, control, stored=stored)
        if column == 2 and normal is not None and normal.kind == 'hypershift':
            QMessageBox.information(self, 'HyperShift activation button',
                                    'This button activates HyperShift and stays available on both layers. '
                                    'Edit its Standard assignment to change the trigger.')
            return
        action = editing_action(profile, model, control, column == 2, scope)
        dialog = ActionDialog(action, self.config.profiles, self, model=model, control=control, snapshot=snapshot)
        name = 'Shared mapping' if scope == 'common' else MODEL_NAMES[model] + ' override'
        dialog.setWindowTitle(name + ' — ' + CONTROL_NAMES[control] + ' · ' + LAYER_NAMES[column == 2])
        edit, warned = OpenEdit(self, profile.id), False

        def current():
            return mapping_view(edit.profile, model, control, column == 2, stored, profiles=self.config.profiles)

        def hides(view):
            """Whether this mouse has an override, which a shared edit does not reach."""
            # Behind a HyperShift trigger an override would not reach this mouse
            # either, so a shared edit there is deliberately for the other mice.
            return scope == 'common' and overridden(view) and 'trigger stays active' not in view.source

        def show_current():
            view = current()
            text = f'{name}. Currently on {MODEL_NAMES[model]}: {view.description} ({view.source}).'
            if scope == 'common' and overridden(view):
                text += '\nThis mouse’s override takes priority over this shared value.'
            note.setText(text)
        note = QLabel(dialog)
        show_current()
        note.setTextFormat(Qt.TextFormat.PlainText)
        note.setWordWrap(True)
        dialog_layout = dialog.layout()
        if isinstance(dialog_layout, QVBoxLayout):
            dialog_layout.insertWidget(0, note)

        def save(action):
            nonlocal warned
            where, warned = scope, hides(current())
            if warned:
                # A shared save here would change nothing on this mouse and could
                # silently change every mouse without an override (2026-11-28).
                reached = [other for other in MODELS if other != model and control in MODEL_CONTROLS[other]
                           and not overridden(mapping_view(edit.profile, other, control, column == 2, None))]
                where = self.choose_hidden_shared_scope(model, control, column == 2, reached)
                if where is None:
                    return False
            try:
                edit.save(*self.mapping_edit(model, control, column == 2, action, where))
            except ValueError:
                show_current()
                raise
            return True
        dialog.commit = save
        run_dialog(dialog)
        if edit.saved:
            edit.profile = self.config.profiles[profile.id]
            # An override made elsewhere while the dialog was open.
            hidden = f' The {MODEL_NAMES[model]} has its own override, so it does not reach it.' if hides(current()) and not warned else ''
            self.say(SAVED + hidden, undo=self.undo)

    def choose_hidden_shared_scope(self, model, control, shifted, reached):
        """Ask where a shared edit hidden by this mouse's override should go."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle('This mouse’s override wins')
        box.setText(f'The {MODEL_NAMES[model]} has its own override for '
                    f'{CONTROL_NAMES[control]} ({LAYER_NAMES[shifted]}), so a shared change won’t reach it.')
        box.setInformativeText(
            'Saved as shared, it would apply to: ' + ', '.join(MODEL_NAMES[m] for m in reached) + '.'
            if reached else 'Saved as shared, it would apply to no other mouse right now.')
        device = box.addButton('Save to this mouse’s override', QMessageBox.ButtonRole.AcceptRole)
        shared = box.addButton('Save as shared anyway', QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(device)
        box.exec()
        return {device: 'device', shared: 'common'}.get(box.clickedButton())

    def change_mapping(self, control, shifted, action, scope=None):
        """Assign (or with None remove) one control of the profile shown."""
        change, read, models = self.mapping_edit(self.model.currentData(), control, shifted, action,
                                                 scope or self.scope.currentData())
        self.change_profile(self.chosen, change, SAVED, seen=(read, read(self.current())), models=models)

    @staticmethod
    def mapping_edit(model, control, shifted, action, scope):
        """How to assign one control: the change, what it replaces, and the mice it touches."""
        if control not in MODEL_CONTROLS[model]:
            raise ValueError('Select the mouse that has this physical control before editing it')

        def read(profile):
            return explicit_action(profile, model, control, shifted, scope)

        def change(profile):
            layers = profile.common if scope == 'common' else profile.overrides.setdefault(model, Layers())
            target = layers.shifted if shifted else layers.normal
            if action is None:
                target.pop(control, None)
            else:
                target[control] = action
            if scope == 'device' and not layers.normal and not layers.shifted:
                profile.overrides.pop(model, None)
        return change, read, MODELS if scope == 'common' else (model,)

    def mapping_menu(self, row, column, position):
        if column == 0:
            return
        model = self.model.currentData()
        row_model, control = self.mapping_rows[row]
        if row_model != model:
            menu = QMenu(self)
            show = menu.addAction('Show this assignment on the Naga V3 Pro')
            if ask_menu(menu, position) == show:
                self.model.setCurrentIndex(self.model.findData(row_model))
            return
        profile = self.current()
        layer = profile.common if self.scope.currentData() == "common" else profile.overrides.get(model)
        if layer is None:
            return
        target = layer.shifted if column == 2 else layer.normal
        if control not in target:
            return
        menu = QMenu(self)
        what = 'Remove shared assignment' if self.scope.currentData() == 'common' else 'Remove this mouse’s override'
        reset = menu.addAction(f'{what} · {CONTROL_NAMES[control]} · {LAYER_NAMES[column == 2]}')
        if ask_menu(menu, position) == reset:
            self.change_mapping(control, column == 2, None)

    def pin(self):
        self.select_pin(self.model.currentData(), self.current().id)

    def automatic(self):
        self.select_pin(self.model.currentData(), None)

    def set_default(self):
        self.make_default(self.model.currentData(), self.chosen)

    def add_examples(self):
        def add(config):
            for profile in example_profiles():
                config.profiles.setdefault(profile.id, profile)
        self.save(add, 'Added the example profiles')

    def refresh_devices(self):
        self.diagnostics.refresh_devices()
