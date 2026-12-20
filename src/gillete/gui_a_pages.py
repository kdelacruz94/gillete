"""Profiles, Macros and Settings pages of the layout A window."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractItemView, QBoxLayout, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame, QGridLayout,
                               QHBoxLayout, QHeaderView, QInputDialog, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                               QScrollArea, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .device_prefs import DevicePreferences, preference_path
from .gui_a_parts import Choice, ElidedLabel, LayerChoice, card, push, restyle, text
from .gui_applications import ApplicationPicker
from .gui_hardware import HardwareJob
from .gui_profile_transfer import ImportPreview
from .gui_photo import PhotoStage
from .gui_rule_preview import RulePreviewDialog
from .hypershift import resolve_action
from .mapping_labels import hypershift_line, macro_summary, macro_uses, set_override
from .mapping_view import MODEL_NAMES
from .model import Action, ConfigurationError, MODELS, Profile
from .photo_layout import NAMES, Options, SHORT_MODEL, UNDERSIDE, groups
from .profile_transfer import duplicate as duplicate_profile, export_document, plan_import, read_bundle, write_export
from .profiles import Rule
from .service import request as service_request


def scrolled(widget):
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setWidget(widget)
    return scroll


def page_layout(widget, title):
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(24, 20, 24, 20)
    layout.setSpacing(12)
    layout.addWidget(text(title, title=True))
    return layout


def search_shortcuts(field):
    def focus():
        field.setFocus(Qt.FocusReason.ShortcutFocusReason)
        field.selectAll()

    find = QShortcut(QKeySequence.StandardKey.Find, field)
    find.activated.connect(focus)
    clear = QShortcut(QKeySequence('Esc'), field)
    clear.setContext(Qt.ShortcutContext.WidgetShortcut)
    clear.activated.connect(field.clear)


def in_use_marker(profile, using):
    """A profile row's text and tooltip, with a dot for each mouse using it now."""
    models = [m for m in MODELS if using.get(m) == profile.id]
    dots = ' '.join('● ' + SHORT_MODEL[m][-2:] for m in models)
    return (profile.name + (f'    {dots}' if dots else ''),
            'In use now on ' + ', '.join(MODEL_NAMES[m] for m in models) if models else '')


def used_when(config, identifier):
    rules = [rule for rule in config.rules if rule.profile == identifier and rule.enabled]
    defaults = [SHORT_MODEL[m] for m in MODELS if config.defaults[m] == identifier]
    if rules:
        rule = rules[0]
        what = (f'the window title is {rule.title}' if rule.title else f'the app is {rule.app_class}'
                if rule.app_class else f'the program is {rule.executable}')
        return f'used when {what}' + (f' (+{len(rules) - 1} more)' if len(rules) > 1 else '')
    if defaults:
        return 'used when no rule matches' + ('' if len(defaults) == 2 else ' on the ' + defaults[0])
    return 'no rules yet'


class RulesTable(QTableWidget):
    """Show the selected profile's rules and any drafts whose owner was removed."""
    COLUMNS = ('Profile', 'App class', 'Window title', 'Program', 'Mouse', 'Priority', 'On')

    def __init__(self, page):
        super().__init__(0, len(self.COLUMNS))
        self.page = page
        self.setHorizontalHeaderLabels(self.COLUMNS)
        self.setAccessibleName('Program rules')
        self.invalid_cell = None
        for column, hint in enumerate(('Profile used on a match', 'Application ID, such as firefox',
                                       'Use * for any text and ? for one character', 'Executable path or pattern',
                                       'Apply to both mice or just one', 'Higher values win, from -10000 to 10000',
                                       'Enable this rule')):
            header_item = self.horizontalHeaderItem(column)
            if header_item is not None:
                header_item.setToolTip(hint)
        self.setColumnHidden(0, True)
        header = self.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for column, width in ((4, 112), (5, 88), (6, 46)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            self.setColumnWidth(column, width)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(max(34, self.fontMetrics().height() + 12))
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)

    def fit(self):
        rows = len(self.visible_rows())
        self.setVisible(rows > 0)
        self.setFixedHeight(self.horizontalHeader().height() + 6 + self.verticalHeader().defaultSectionSize() * min(max(rows, 1), 5))

    def add_rule(self, rule=None, profile=None):
        config = self.page.window.config
        row = self.rowCount()
        self.blockSignals(True)  # No change notices for a half-built row.
        self.insertRow(row)
        choice = QComboBox()
        choice.setAccessibleName('Rule profile')
        for item in config.profiles.values():
            choice.addItem(item.name, item.id)
        choice.setCurrentIndex(max(choice.findData(rule.profile if rule else profile), 0))
        self.setCellWidget(row, 0, choice)
        for column, field in ((1, 'app_class'), (2, 'title'), (3, 'executable')):
            self.setItem(row, column, QTableWidgetItem(getattr(rule, field) if rule else ''))
        mouse = QComboBox()
        mouse.setAccessibleName('Rule mouse')
        mouse.addItem('Both', '')
        for model in MODELS:
            mouse.addItem(SHORT_MODEL[model], model)
        mouse.setCurrentIndex(max(mouse.findData(rule.model if rule else ''), 0))
        self.setCellWidget(row, 4, mouse)
        self.setItem(row, 5, QTableWidgetItem(str(rule.priority if rule else 0)))
        enabled = QCheckBox()
        enabled.setAccessibleName('Use this window rule')
        enabled.setChecked(rule.enabled if rule else True)
        self.setCellWidget(row, 6, enabled)
        self.blockSignals(False)
        for signal in (choice.currentIndexChanged, mouse.currentIndexChanged, enabled.toggled):
            signal.connect(lambda *_: self.page.update_dirty())
        choice.activated.connect(lambda _: self.page.show_profile())
        self.page.update_dirty()
        return row

    def load(self, rules):
        self.setRowCount(0)
        for rule in rules:
            self.add_rule(rule)
        self.page.update_dirty()

    def _combo(self, row: int, column: int) -> QComboBox:
        return cast(QComboBox, self.cellWidget(row, column))

    def _checkbox(self, row: int, column: int) -> QCheckBox:
        return cast(QCheckBox, self.cellWidget(row, column))

    def _cell_text(self, row: int, column: int) -> str:
        item = self.item(row, column)
        return item.text() if item is not None else ''

    def show_only(self, identifier):
        missing = False
        for row in range(self.rowCount()):
            owner = self._combo(row, 0).currentData()
            orphan = owner not in self.page.window.config.profiles
            missing |= orphan
            self.setRowHidden(row, owner != identifier and not orphan)
        # After a deletion elsewhere the user can reassign or remove the draft.
        self.setColumnHidden(0, not missing)

    def visible_rows(self):
        return [row for row in range(self.rowCount()) if not self.isRowHidden(row)]

    def rules(self):
        self.invalid_cell = None
        result = []
        for row in range(self.rowCount()):
            choice = self._combo(row, 0)
            try:
                result.append(Rule(choice.currentData(), self._cell_text(row, 1),
                                   self._cell_text(row, 2), self._cell_text(row, 3),
                                   self._combo(row, 4).currentData(), int(self._cell_text(row, 5)),
                                   self._checkbox(row, 6).isChecked()))
            except ValueError as error:
                column = 1 if not any(self._cell_text(row, i) for i in (1, 2, 3)) else 5
                self.invalid_cell = row, column
                if column == 5 and ('priority' in str(error).lower() or 'invalid literal' in str(error)):
                    error = ConfigurationError('Enter a whole number from -10000 to 10000 for priority.')
                owner = choice.currentText() or str(choice.currentData() or '')
                raise ConfigurationError(f'{owner} · Rule {row + 1}: {error}') from error
        return result


class ProfilesPage(QWidget):
    window: Any

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.selected = None
        self.loaded_rules = list(window.config.rules)  # The rules the table was last loaded with or saved.
        self.map_model = MODELS[0]
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        inner = QWidget()
        layout = page_layout(inner, 'Profiles')
        row = QHBoxLayout()
        row.setSpacing(20)
        row.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addLayout(row, 1)
        outer.addWidget(scrolled(inner))
        # left: the list
        left, left_layout = card()
        self.left = left
        left.setFixedWidth(218)
        left_layout.setContentsMargins(8, 8, 8, 8)
        self.search = QLineEdit()
        self.search.setPlaceholderText('Find a profile')
        self.search.setAccessibleName('Find a profile')
        self.search.setClearButtonEnabled(True)
        search_shortcuts(self.search)
        self.search.textChanged.connect(self.filter_profiles)
        left_layout.addWidget(self.search)
        self.list = QListWidget()
        self.list.setAccessibleName('Profiles')
        self.list.setObjectName('plist')
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.currentItemChanged.connect(self.list_changed)
        self.search.returnPressed.connect(lambda: self.list.setFocus() if not self.list.isHidden() else None)
        left_layout.addWidget(self.list)
        self.no_profiles = text('No profiles match.', muted=True, small=True)
        left_layout.addWidget(self.no_profiles)
        left_layout.addWidget(push('+ New profile', self.new_profile, link=True, small=True))
        transfer = QHBoxLayout()
        transfer.addWidget(push('Import…', self.import_profile, link=True, small=True))
        self.export_button = push('Export…', self.export_profile, link=True, small=True)
        transfer.addWidget(self.export_button)
        transfer.addStretch(1)
        left_layout.addLayout(transfer)
        left_layout.addWidget(text('●  In use on this mouse', muted=True, small=True))
        row.addWidget(left, 0, Qt.AlignmentFlag.AlignTop)
        # right: rules and the map
        self.details = QWidget()
        right = QVBoxLayout(self.details)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(14)
        row.addWidget(self.details, 1)
        rules, rules_layout = card()
        heading = QHBoxLayout()
        self.heading = ElidedLabel()
        self.heading.setProperty('muted', False)
        self.heading.setProperty('heading', True)
        heading.addWidget(self.heading, 1)
        for label, callback in (('Rename', self.rename), ('Duplicate', self.duplicate), ('Delete', self.delete)):
            heading.addWidget(push(label, callback, link=True, small=True))
        rules_layout.addLayout(heading)
        rules_layout.addWidget(text('Match all filled fields in a row. Use * for any text or ? for one character. '
                                    'The highest priority wins. A pin overrides the rules.', muted=True, small=True, wrap=True))
        self.rules = RulesTable(self)
        self.rules.itemChanged.connect(lambda _item: self.update_dirty())
        rules_layout.addWidget(self.rules)
        self.no_rules = text('No window rules for this profile.', muted=True, small=True)
        rules_layout.addWidget(self.no_rules)
        tools = QHBoxLayout()
        tools.setSpacing(10)
        tools.addWidget(push('+ Add rule', self.add_rule, link=True, small=True))
        self.application_button = push('+ Running program…', self.choose_application, link=True, small=True)
        tools.addWidget(self.application_button)
        self.remove_button = push('Remove rule', self.remove_rule, link=True, small=True)
        self.rules.currentCellChanged.connect(self.update_remove)
        tools.addWidget(self.remove_button)
        tools.addWidget(push('Preview…', self.preview_rules, link=True, small=True))
        tools.addStretch(1)
        self.unsaved = text('Unsaved', small=True)
        self.unsaved.setProperty('hsline', True)
        self.unsaved.setToolTip('The window rules have changes that are not saved yet.')
        self.unsaved.hide()
        tools.addWidget(self.unsaved)
        self.save_button = push('Save rules', self.save_rules, primary=True, small=True)
        self.save_button.setToolTip('Save rules for all profiles  ·  Ctrl+S')
        self.save_keys = QShortcut(QKeySequence.StandardKey.Save, self)
        self.save_keys.activated.connect(self.save_button.click)
        tools.addWidget(self.save_button)
        rules_layout.addLayout(tools)
        fallback = QHBoxLayout()
        fallback.setSpacing(10)
        fallback.addWidget(text('Default profiles', muted=True, small=True))
        self.defaults = {}
        for model in MODELS:
            fallback.addWidget(text(SHORT_MODEL[model], small=True))
            combo = QComboBox()
            combo.setAccessibleName(SHORT_MODEL[model] + ' default profile')
            combo.setToolTip('Used when no rule matches. Changes save immediately.')
            combo.setMinimumContentsLength(9)
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.currentIndexChanged.connect(lambda _i, m=model: self.default_changed(m))
            fallback.addWidget(combo)
            self.defaults[model] = combo
        fallback.addStretch(1)
        rules_layout.addLayout(fallback)
        right.addWidget(rules)
        # the read-only map
        preview, preview_layout = card()
        top = QHBoxLayout()
        self.map_title = ElidedLabel()
        self.map_title.setProperty('muted', False)
        self.map_title.setProperty('heading', True)
        preview_layout.addWidget(self.map_title)
        top.addWidget(push('Edit buttons', self.open_buttons, link=True, small=True))
        top.addStretch(1)
        self.map_mouse = Choice([(m, SHORT_MODEL[m]) for m in MODELS], kind='seg')
        self.map_mouse.changed.connect(self.set_map_model)
        top.addWidget(self.map_mouse)
        self.map_layer = LayerChoice()
        self.map_layer.changed.connect(lambda key: self.set_map_layer(key == 'hs'))
        top.addWidget(self.map_layer)
        preview_layout.addLayout(top)
        self.pic = QFrame()
        self.pic.setObjectName('pic')
        pic_layout = self.pic_layout = QHBoxLayout(self.pic)
        pic_layout.setContentsMargins(6, 6, 6, 6)
        pic_layout.setSpacing(16)
        pic_layout.addStretch(1)
        self.side = PhotoStage(small=True)
        self.top = PhotoStage(small=True)
        for stage in (self.side, self.top):
            stage.picked.connect(self.jump)
        pic_layout.addWidget(self.side, 0, Qt.AlignmentFlag.AlignVCenter)
        column = QVBoxLayout()
        column.addWidget(self.top, 0, Qt.AlignmentFlag.AlignHCenter)
        self.underside = push('', lambda: self.jump(UNDERSIDE[self.map_model]), small=True)
        self.underside.setProperty('chip', True)
        column.addWidget(self.underside, 0, Qt.AlignmentFlag.AlignHCenter)
        pic_layout.addLayout(column)
        pic_layout.addStretch(1)
        preview_layout.addWidget(self.pic)
        self.missing = text('Pictures are unavailable. Choose Edit buttons to use the list.', muted=True, wrap=True)
        preview_layout.addWidget(self.missing)
        self.legend = text('Italic actions come from mouse memory. An equal sign means the Standard action is inherited.', muted=True, small=True, wrap=True)
        preview_layout.addWidget(self.legend)
        self.hs_line = text(wrap=True)
        self.hs_line.setProperty('hsline', True)
        preview_layout.addWidget(self.hs_line)
        right.addWidget(preview)
        right.addStretch(1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        direction = QBoxLayout.Direction
        self.left.setFixedWidth(190 if self.width() < 1100 else 218)
        self.pic_layout.setDirection(direction.TopToBottom if self.width() < 1260 else direction.LeftToRight)

    def open_buttons(self):
        tab = self.window.mice[self.map_model]
        self.window.show_tab(self.map_model)
        tab.user_picked = True
        tab.select_profile(self.selected)
        tab.show_sub('cust')
        tab.customize.set_layer(self.map_shifted)
        tab.show_button_list()

    def filter_profiles(self):
        query = self.search.text().strip().casefold()
        first = None
        for index in range(self.list.count()):
            item = self.list.item(index)
            name = self.window.config.profiles[item.data(Qt.ItemDataRole.UserRole)].name
            item.setHidden(query not in name.casefold())
            if first is None and not item.isHidden():
                first = item
        self.no_profiles.setVisible(first is None)
        self.list.setVisible(first is not None)
        self.details.setVisible(first is not None)
        self.export_button.setEnabled(first is not None)
        if first is not None and (self.list.currentItem() is None or self.list.currentItem().isHidden()):
            self.list.setCurrentItem(first)

    # ---- list --------------------------------------------------------------------------------
    def refresh(self):
        config = self.window.config
        if self.selected not in config.profiles:
            self.selected = config.defaults[MODELS[0]]
        using = self.window.in_use()
        self.list.blockSignals(True)
        self.list.clear()
        for profile in config.profiles.values():
            label, tooltip = in_use_marker(profile, using)
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, profile.id)
            item.setToolTip(self.profile_tooltip(label, tooltip))
            self.list.addItem(item)
            if profile.id == self.selected:
                self.list.setCurrentItem(item)
        self.list.blockSignals(False)
        self.list.setFixedHeight(min(320, max(116, 12 + self.list.sizeHintForRow(0) * max(1, self.list.count()))))
        self.filter_profiles()
        for model, combo in self.defaults.items():
            combo.blockSignals(True)
            combo.clear()
            for profile in config.profiles.values():
                combo.addItem(profile.name, profile.id)
            combo.setCurrentIndex(max(0, combo.findData(config.defaults[model])))
            combo.blockSignals(False)
        self.refresh_rule_profiles()
        self.show_profile()

    def profile_tooltip(self, label, tooltip):
        if self.list.fontMetrics().horizontalAdvance(label) > self.left.width() - 46:
            return label + ('\n' + tooltip if tooltip else '')
        return tooltip

    def update_in_use(self):
        """Mark the profiles the mice use now, changing only the rows' text and tooltips."""
        using, profiles = self.window.in_use(), self.window.config.profiles
        for row in range(self.list.count()):
            item = self.list.item(row)
            profile = profiles.get(item.data(Qt.ItemDataRole.UserRole))
            if profile is None:
                continue
            label, tooltip = in_use_marker(profile, using)
            if item.text() != label:
                item.setText(label)
            tooltip = self.profile_tooltip(label, tooltip)
            if item.toolTip() != tooltip:
                item.setToolTip(tooltip)

    def refresh_rule_profiles(self):
        # Keep unsaved rule edits while profile names change.
        for row in range(self.rules.rowCount()):
            choice = self.rules._combo(row, 0)
            identifier = choice.currentData()
            choice.blockSignals(True)
            try:
                choice.clear()
                for profile in self.window.config.profiles.values():
                    choice.addItem(profile.name, profile.id)
                if identifier not in self.window.config.profiles:
                    choice.addItem('Missing profile', identifier)
                choice.setCurrentIndex(choice.findData(identifier))
            finally:
                choice.blockSignals(False)

    def list_changed(self, current, _previous):
        if current is not None:
            self.selected = current.data(Qt.ItemDataRole.UserRole)
            self.show_profile()

    def show_profile(self):
        config = self.window.config
        profile = config.profiles.get(self.selected)
        if profile is None:
            return
        self.heading.setText(f'{profile.name} · {used_when(config, profile.id)}')
        self.heading.setToolTip(self.heading.text())
        self.rules.show_only(profile.id)
        self.rules.fit()
        self.no_rules.setVisible(not self.rules.visible_rows())
        self.map_title.setText(f'Button assignments · {profile.name}')
        self.map_title.setToolTip(self.map_title.text())
        self.refresh_map()
        self.update_dirty()

    # ---- map ---------------------------------------------------------------------------------
    def set_map_model(self, model):
        self.map_model = model
        self.refresh_map()

    @property
    def map_shifted(self):
        return self.map_layer.shifted

    def set_map_layer(self, shifted):
        self.map_layer.choose(shifted)
        self.refresh_map()

    def refresh_map(self):
        profile = self.window.config.profiles.get(self.selected)
        model, images = self.map_model, self.window.images
        self.map_layer.set_held(model in self.window.hypershift.held)
        pictures = profile is not None and images.available(model)
        self.pic.setVisible(pictures)
        self.missing.setVisible(not pictures)
        self.legend.setVisible(pictures)
        self.hs_line.setVisible(pictures and self.map_shifted)
        if not pictures:
            return
        labels = {control: pair[int(self.map_shifted)] for control, pair in self.window.labels(profile, model).items()}
        self.side.set_content(model, 'side', images.image(model, 'side'), labels,
                              Options(iw=320, lw=100, g=6, lh=18, tw=124, gv=16, hot=17), shifted=self.map_shifted)
        self.top.set_content(model, 'top', images.image(model, 'top'), labels,
                             Options(ih=280, lw=165, g=12, lh=18, hot=11, all_right=True, pad_v=4),
                             shifted=self.map_shifted)
        underside = UNDERSIDE.get(model)
        self.underside.setVisible(underside is not None)
        if underside:
            self.underside.setText(f'Underside · {NAMES[underside]}: {labels[underside].value}')
        restyle(self.pic, hs=self.map_shifted)
        self.hs_line.setVisible(self.map_shifted)
        self.hs_line.setText(self.map_layer.hold_hint() if self.map_layer.held else
                             hypershift_line(profile, model, self.window.stored(model)))

    def jump(self, control):
        self.window.jump_to(self.map_model, control, self.map_shifted, self.selected)

    # ---- profile actions (the classic window's logic) ----------------------------------------
    def current(self):
        return self.window.config.profiles[self.selected]

    def new_profile(self):
        name, ok = QInputDialog.getText(self, 'New profile', 'Name')
        if ok and name.strip():
            profile = Profile(uuid4().hex, name.strip())
            self.window.config.profiles[profile.id] = profile
            if self.window.save_config():
                self.search.clear()
                self.selected = profile.id
            self.window.refresh()

    def rename(self):
        identifier = self.selected
        if identifier not in self.window.config.profiles:
            return
        name, ok = QInputDialog.getText(self, 'Rename profile', 'Name', text=self.window.config.profiles[identifier].name)
        if ok and name.strip():
            profile = self.window.config.profiles.get(identifier)
            if profile is None:
                return
            profile.name = name.strip()
            if self.window.save_config():
                self.search.clear()
            self.window.refresh()

    def duplicate(self):
        try:
            config, identifier, rules = duplicate_profile(self.window.config, self.selected)
            self.window.config = config
            if not self.window.save_config():
                return
            for rule in rules:
                self.rules.add_rule(rule)
            self.search.clear()
            self.selected = identifier
            self.window.refresh()
            self.window.toast.show_message(f'Profile copied; {len(rules)} window rules copied, turned off.')
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, 'Cannot duplicate profile', str(error))

    def delete(self):
        identifier = self.selected
        if identifier not in self.window.config.profiles:
            return
        # An unfinished row may not parse as a Rule yet. Check its owner
        # directly and keep drafts for the other profiles intact.
        if any(self.rules._combo(row, 0).currentData() == identifier for row in range(self.rules.rowCount())):
            QMessageBox.information(self, 'Profile is in use',
                                    'Remove this profile’s window rules and save the rules before deleting it.')
            return
        name = self.window.config.profiles[identifier].name
        buttons = QMessageBox.StandardButton
        if QMessageBox.question(self, 'Delete profile', f'Delete {name}?',
                                buttons.Yes | buttons.No, buttons.No) != buttons.Yes:
            return
        config = self.window.config
        if identifier not in config.profiles:
            return
        removed = config.profiles.pop(identifier)
        try:
            config.validate()
        except ValueError as error:
            config.profiles[identifier] = removed
            QMessageBox.information(self, 'Profile is in use', str(error))
            return
        if not self.window.save_config():
            if identifier not in self.window.config.profiles:
                self.window.config.profiles[identifier] = removed
        self.window.refresh()

    def export_profile(self):
        name, _ = QFileDialog.getSaveFileName(self, 'Export profile and linked profiles', self.current().name + '.json',
                                              'JSON (*.json)')
        if name:
            try:
                document = export_document(self.window.config, self.selected)
                write_export(Path(name), document)
                self.window.toast.show_message(f'Exported {len(document["profiles"])} profiles and '
                                               f'{len(document["rules"])} window rules.')
            except (ValueError, OSError) as error:
                QMessageBox.warning(self, 'Export failed', str(error))

    def import_profile(self):
        name, _ = QFileDialog.getOpenFileName(self, 'Import profile', '', 'JSON (*.json)')
        if not name:
            return
        try:
            plan = plan_import(self.window.config, read_bundle(Path(name)))
            preview = ImportPreview(plan, self)
            if preview.exec() != QDialog.DialogCode.Accepted:
                return
            config = plan.configuration(activate_rules=preview.activate.isChecked(),
                                        allow_actions=preview.allow_actions.isChecked())
            imported = config.rules[len(self.window.config.rules):]
            self.window.config = config
            if not self.window.save_config():
                return
            for rule in imported:
                self.rules.add_rule(rule)
            self.search.clear()
            self.selected = plan.root
            self.window.refresh()
            self.window.toast.show_message(f'Imported {len(plan.profiles)} profiles and {len(imported)} window rules.')
        except (ValueError, TypeError, KeyError, OSError, AttributeError) as error:
            QMessageBox.warning(self, 'Import failed', str(error))

    def default_changed(self, model):
        identifier = self.defaults[model].currentData()
        if identifier and identifier != self.window.config.defaults[model]:
            self.window.config.defaults[model] = identifier
            self.window.save_config()
            self.window.refresh()

    # ---- rules -------------------------------------------------------------------------------
    def add_rule(self, rule=None):
        rule = rule if isinstance(rule, Rule) else None
        row = self.rules.add_rule(rule, profile=self.selected)
        self.show_profile()
        self.rules.setCurrentCell(row, 1)
        self.rules.setFocus()

    def remove_rule(self):
        row = self.rules.currentRow()
        if row >= 0 and not self.rules.isRowHidden(row):
            self.rules.removeRow(row)
            self.show_profile()

    def draft_rules(self):
        """The rule table as rules, or None while a row is not valid."""
        try:
            return self.rules.rules()
        except ValueError:
            return None

    def rules_dirty(self):
        """Whether the rule table differs from the saved rules; a draft that is not valid counts as a change."""
        draft = self.draft_rules()
        return draft is None or draft != self.loaded_rules

    def update_remove(self):
        row = self.rules.currentRow()
        self.remove_button.setEnabled(row >= 0 and not self.rules.isRowHidden(row))

    def update_dirty(self):
        dirty = self.rules_dirty()
        self.unsaved.setVisible(dirty)
        self.save_button.setEnabled(dirty)
        self.update_remove()

    def reveal_invalid(self):
        if self.rules.invalid_cell is None:
            return
        row, column = self.rules.invalid_cell
        owner = self.rules._combo(row, 0).currentData()
        if owner in self.window.config.profiles:
            self.selected = owner
        self.search.clear()
        self.window.show_tab('profiles')
        self.rules.setCurrentCell(row, column)
        cell_item = self.rules.item(row, column)
        if cell_item is not None:
            self.rules.scrollToItem(cell_item)
        self.rules.setFocus()

    def save_rules(self):
        """Save the rule table; False when it was not saved."""
        try:
            draft = self.rules.rules()
        except ValueError as error:
            self.reveal_invalid()
            QMessageBox.warning(self, 'Invalid rule', str(error))
            return False
        # The draft stays in the table and loaded_rules stays as loaded until a save succeeds,
        # so a conflict can still tell the draft from the rules it started from.
        self.window.config.rules = draft
        if not self.window.save_config(rules=True):
            return False
        self.window.toast.show_message('Window rules saved.')
        self.window.refresh()
        return True

    def preview_rules(self):
        from copy import deepcopy
        try:
            config = deepcopy(self.window.config)
            config.rules = self.rules.rules()
            config.validate()
        except ValueError as error:
            self.reveal_invalid()
            QMessageBox.warning(self, 'Invalid rule', str(error))
            return
        dialog = RulePreviewDialog(config, self)

        def load_windows():
            if not self.window.load_applications(dialog.set_windows, dialog.windows_failed):
                dialog.windows_failed('Another application list is still loading; retry shortly')
        dialog.load_windows_requested.connect(load_windows)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def choose_application(self):
        self.window.load_applications(self.applications_loaded,
                                      lambda error: QMessageBox.warning(self, 'Cannot list applications', error))

    def applications_loaded(self, windows):
        dialog = ApplicationPicker(windows, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.add_rule(dialog.rule(self.selected))
            self.window.toast.show_message('Window rule added. Choose Save rules to use it.')


class MacrosPage(QWidget):
    """Reusable named macro library plus every button currently playing a macro."""
    window: Any

    def __init__(self, window):
        super().__init__()
        self.window = window
        self.uses = []
        self.library_entries = {}
        layout = page_layout(self, 'Macros')
        setup, body = card('Assign a macro', 'Play a sequence of keys and pauses with one button. '
                           'This changes only the selected mouse and layer.')
        fields = QGridLayout()
        self.mouse, self.profile, self.layer, self.button = (QComboBox() for _ in range(4))
        for column, (caption, picker) in enumerate((('Mouse', self.mouse), ('Profile', self.profile),
                                                   ('Layer', self.layer), ('Button', self.button))):
            label = text(caption, muted=True, small=True)
            label.setBuddy(picker)
            picker.setAccessibleName(caption)
            picker.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            fields.addWidget(label, 0, column)
            fields.addWidget(picker, 1, column)
            fields.setColumnStretch(column, 2 if picker is self.layer else 3)
        for model in MODELS:
            self.mouse.addItem(MODEL_NAMES[model], model)
        self.layer.addItem('Standard', False)
        self.layer.addItem('HyperShift', True)
        self.assign = push('Edit sequence…', self.edit_sequence, primary=True)
        fields.addWidget(self.assign, 1, 4)
        body.addLayout(fields)
        self.current = text(muted=True, small=True, wrap=True)
        body.addWidget(self.current)
        self.mouse.currentIndexChanged.connect(self.load_buttons)
        for picker in (self.button, self.layer, self.profile):
            picker.currentIndexChanged.connect(self.show_assignment)
        self.load_buttons()
        layout.addWidget(setup)

        lib_card, lib_body = card('Saved macro library',
                                  'Reusable named macros. Edit once or assign any saved macro to the button chosen above.')
        self.library_list = QListWidget()
        self.library_list.setAccessibleName('Saved macro library')
        self.library_list.setMaximumHeight(130)
        self.library_list.itemDoubleClicked.connect(lambda _item: self.edit_library_macro())
        self.library_list.currentItemChanged.connect(lambda *_: self.update_library_buttons())
        lib_body.addWidget(self.library_list)
        lib_tools = QHBoxLayout()
        lib_tools.setSpacing(8)
        self.lib_new = push('+ New macro…', self.new_library_macro, small=True)
        self.lib_edit = push('Edit…', self.edit_library_macro, small=True)
        self.lib_rename = push('Rename', self.rename_library_macro, small=True)
        self.lib_duplicate = push('Duplicate', self.duplicate_library_macro, small=True)
        self.lib_delete = push('Delete', self.delete_library_macro, small=True)
        self.lib_assign = push('Assign to chosen button', self.assign_library_macro, primary=True, small=True)
        for btn in (self.lib_new, self.lib_edit, self.lib_rename, self.lib_duplicate, self.lib_delete):
            lib_tools.addWidget(btn)
        lib_tools.addStretch(1)
        lib_tools.addWidget(self.lib_assign)
        lib_body.addLayout(lib_tools)
        layout.addWidget(lib_card)

        search_row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        search_shortcuts(self.search)
        self.search.setPlaceholderText('Filter by profile, mouse, button or sequence')
        self.search.setAccessibleName('Filter assigned macros')
        self.search.textChanged.connect(self.filter_macros)
        search_row.addWidget(self.search, 1)
        self.save_assigned_button = push('Save selected to library…', self.save_selected_to_library, small=True)
        search_row.addWidget(self.save_assigned_button)
        layout.addLayout(search_row)
        self.table = QTableWidget(0, 6)
        self.table.setAccessibleName('Assigned macros')
        self.table.setAlternatingRowColors(True)
        self.table.cellActivated.connect(lambda row, _column: self.window.edit_macro(self.uses[row]))
        self.table.currentCellChanged.connect(lambda *_: self.update_library_buttons())
        self.table.setHorizontalHeaderLabels(['Profile', 'Mouse', 'Button', 'Layer', 'Macro', ''])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(0, 145)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(5, 80)
        self.table.verticalHeader().setDefaultSectionSize(max(36, self.fontMetrics().height() + 12))
        layout.addWidget(self.table, 1)
        self.empty = text(muted=True, wrap=True)
        layout.addWidget(self.empty, 1, Qt.AlignmentFlag.AlignTop)
        self.update_library_buttons()

    def start_from(self, tab):
        self.mouse.setCurrentIndex(self.mouse.findData(tab.model))
        self.profile.setCurrentIndex(self.profile.findData(tab.profile_id()))
        self.layer.setCurrentIndex(int(tab.customize.layer.manual_shifted))
        self.button.setCurrentIndex(0)

    def load_buttons(self):
        model = self.mouse.currentData()
        self.button.clear()
        self.profile.setCurrentIndex(self.profile.findData(self.window.mice[model].profile_id()))
        self.button.addItem('Choose a button…', None)
        for _, controls in groups(model):
            for control in controls:
                self.button.addItem(NAMES[control], control)

    def show_assignment(self):
        control = self.button.currentData()
        profile = self.window.config.profiles.get(self.profile.currentData())
        self.profile.setToolTip(profile.name if profile else '')
        if control is None or profile is None:
            self.assign.setEnabled(False)
            self.current.setText('Choose a button to see its current assignment before editing.')
            self.update_library_buttons()
            return
        self.assign.setEnabled(True)
        labels = self.window.labels(profile, self.mouse.currentData())
        action = labels[control][int(self.layer.currentData())]
        self.current.setText(f'Current assignment · {action.value}')
        self.update_library_buttons()

    def edit_sequence(self):
        self.window.edit_control(self.mouse.currentData(), self.button.currentData(), self.layer.currentData(),
                                 self.profile.currentData(), start_macro=True)

    def selected_library_id(self) -> str | None:
        item = self.library_list.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def update_library_buttons(self):
        if not hasattr(self, 'library_list') or not hasattr(self, 'table'):
            return
        has_sel = self.selected_library_id() in self.library_entries
        has_button = self.button.currentData() is not None and self.profile.currentData() in self.window.config.profiles
        for btn in (self.lib_edit, self.lib_rename, self.lib_duplicate, self.lib_delete):
            btn.setEnabled(has_sel)
        self.lib_assign.setEnabled(has_sel and has_button)
        row = self.table.currentRow()
        self.save_assigned_button.setEnabled(0 <= row < len(self.uses) and not self.table.isRowHidden(row))

    def refresh_library(self):
        selected = self.selected_library_id()
        self.library_list.blockSignals(True)
        self.library_list.clear()
        try:
            self.library_entries = self.window.macro_library.read()
        except (OSError, ValueError):
            self.library_entries = {}
        for entry in self.library_entries.values():
            item = QListWidgetItem(f'{entry.name}   ·   {macro_summary(entry.action)}')
            item.setData(Qt.ItemDataRole.UserRole, entry.id)
            item.setToolTip(f'{entry.name}\n{macro_summary(entry.action)}')
            self.library_list.addItem(item)
            if entry.id == selected:
                self.library_list.setCurrentItem(item)
        self.library_list.blockSignals(False)
        self.update_library_buttons()

    def new_library_macro(self):
        from .gui import ActionDialog
        name, ok = QInputDialog.getText(self, 'New library macro', 'Macro name:')
        if not ok or not name.strip():
            return
        dialog = ActionDialog(Action(), self.window.config.profiles, self)
        dialog.kind.setCurrentIndex(dialog.kind.findData('macro'))
        dialog.playback.setCurrentIndex(dialog.playback.findData('once'))
        dialog.setWindowTitle(f'New library macro · {name.strip()}')
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if dialog.action.kind != 'macro':
            QMessageBox.information(self, 'Macro required', 'Choose Macro sequence (or Type text snippet) to save in the library.')
            return
        try:
            entry = self.window.macro_library.add(name.strip(), dialog.action)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, 'Cannot save macro', str(error))
            return
        self.refresh_library()
        for row in range(self.library_list.count()):
            if self.library_list.item(row).data(Qt.ItemDataRole.UserRole) == entry.id:
                self.library_list.setCurrentRow(row)
                break
        self.window.toast.show_message(f'Saved macro “{entry.name}” to library')

    def edit_library_macro(self):
        from .gui import ActionDialog
        macro_id = self.selected_library_id()
        entry = self.library_entries.get(macro_id)
        if entry is None:
            return
        dialog = ActionDialog(entry.action, self.window.config.profiles, self)
        dialog.setWindowTitle(f'Edit library macro · {entry.name}')
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if dialog.action.kind != 'macro':
            QMessageBox.information(self, 'Macro required', 'Library entries must remain macro actions.')
            return
        try:
            self.window.macro_library.update(macro_id, action=dialog.action)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, 'Cannot update macro', str(error))
            return
        self.refresh_library()
        self.window.toast.show_message(f'Updated library macro “{entry.name}”')

    def rename_library_macro(self):
        macro_id = self.selected_library_id()
        entry = self.library_entries.get(macro_id)
        if entry is None:
            return
        name, ok = QInputDialog.getText(self, 'Rename library macro', 'Macro name:', text=entry.name)
        if not ok or not name.strip():
            return
        try:
            self.window.macro_library.update(macro_id, name=name.strip())
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, 'Cannot rename macro', str(error))
            return
        self.refresh_library()

    def duplicate_library_macro(self):
        macro_id = self.selected_library_id()
        if macro_id not in self.library_entries:
            return
        try:
            copy = self.window.macro_library.duplicate(macro_id)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, 'Cannot duplicate macro', str(error))
            return
        self.refresh_library()
        self.window.toast.show_message(f'Duplicated macro as “{copy.name}”')

    def delete_library_macro(self):
        macro_id = self.selected_library_id()
        entry = self.library_entries.get(macro_id)
        if entry is None:
            return
        buttons = QMessageBox.StandardButton
        if QMessageBox.question(self, 'Delete library macro', f'Delete “{entry.name}” from the library?',
                                buttons.Yes | buttons.No, buttons.No) != buttons.Yes:
            return
        try:
            self.window.macro_library.delete(macro_id)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, 'Cannot delete macro', str(error))
            return
        self.refresh_library()

    def assign_library_macro(self):
        macro_id = self.selected_library_id()
        entry = self.library_entries.get(macro_id)
        control = self.button.currentData()
        profile_id = self.profile.currentData()
        model = self.mouse.currentData()
        shifted = bool(self.layer.currentData())
        if entry is None or control is None or profile_id not in self.window.config.profiles:
            return
        profile = self.window.config.profiles[profile_id]
        normal = resolve_action(profile, model, control, stored=self.window.stored(model))
        if shifted and normal is not None and normal.kind == 'hypershift':
            QMessageBox.information(self, 'HyperShift button',
                                    'This button turns on HyperShift, so it does the same on both layers. '
                                    'Choose the Standard layer or another button.')
            return
        self.window.change_profile(profile_id, lambda p: set_override(p, model, control, shifted, entry.action),
                                   f'{NAMES[control]} → {entry.name}', models=(model,))

    def save_selected_to_library(self):
        row = self.table.currentRow()
        if not 0 <= row < len(self.uses) or self.table.isRowHidden(row):
            return
        use = self.uses[row]
        default_name = f'{NAMES[use.control]} macro'
        name, ok = QInputDialog.getText(self, 'Save macro to library', 'Macro name:', text=default_name)
        if not ok or not name.strip():
            return
        try:
            entry = self.window.macro_library.add(name.strip(), use.action)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, 'Cannot save macro', str(error))
            return
        self.refresh_library()
        self.window.toast.show_message(f'Saved “{entry.name}” to macro library')

    def refresh(self):
        config = self.window.config
        selected = self.profile.currentData() or self.window.mice[self.mouse.currentData()].profile_id()
        self.profile.blockSignals(True)
        self.profile.clear()
        for profile in config.profiles.values():
            self.profile.addItem(profile.name, profile.id)
        self.profile.setCurrentIndex(max(0, self.profile.findData(selected)))
        self.profile.blockSignals(False)
        self.show_assignment()
        self.refresh_library()
        self.uses = macro_uses(config)
        self.table.setRowCount(len(self.uses))
        for row, use in enumerate(self.uses):
            cells = (config.profiles[use.profile].name, use.where, NAMES[use.control],
                     'HyperShift' if use.shifted else 'Standard', macro_summary(use.action))
            for column, value in enumerate(cells):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.table.setItem(row, column, item)
            self.table.setCellWidget(row, 5, push('Edit', lambda u=use: self.window.edit_macro(u), small=True))
        self.search.setVisible(bool(self.uses))
        self.save_assigned_button.setVisible(bool(self.uses))
        if not self.uses:
            self.search.clear()
        self.filter_macros()
        self.update_library_buttons()

    def filter_macros(self):
        terms = self.search.text().casefold().split()
        visible = 0
        for row in range(len(self.uses)):
            values = ' '.join(
                item.text() for column in range(5)
                if (item := self.table.item(row, column)) is not None
            ).casefold()
            match = all(term in values for term in terms)
            self.table.setRowHidden(row, not match)
            visible += match
        self.empty.setText('No matching macros. Clear the filter to show all assignments.' if self.uses else
                           'No macros assigned yet. Saved macros from all profiles will appear here.')
        self.empty.setVisible(not visible)
        self.table.setVisible(bool(visible))
        self.update_library_buttons()


class SettingsPage(QWidget):
    window: Any

    def __init__(self, window):
        super().__init__()
        self.window = window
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
        cross, cross_body = card('Cross-mouse behavior & notifications',
                                 'Share HyperShift across both Naga mice and show brief OSD notifications on profile, DPI, HyperShift and low-battery events.')
        self.inter_device_hs = QCheckBox('Inter-Device HyperShift (holding HyperShift on one mouse shifts both mice)')
        self.inter_device_hs.setAccessibleName('Inter-Device HyperShift')
        prefs = DevicePreferences(preference_path(window.store.path))
        self.inter_device_hs.setChecked(prefs.inter_device_hypershift())
        self.inter_device_hs.clicked.connect(self.toggle_inter_device_hs)
        cross_body.addWidget(self.inter_device_hs)
        self.osd_notifications = QCheckBox('Desktop OSD notifications (profile switch, DPI change, HyperShift toggle and low battery)')
        self.osd_notifications.setAccessibleName('Desktop OSD notifications')
        self.osd_notifications.setChecked(prefs.notifications())
        self.osd_notifications.clicked.connect(self.toggle_notifications)
        cross_body.addWidget(self.osd_notifications)
        self.cross_note = text(muted=True, small=True, wrap=True)
        cross_body.addWidget(self.cross_note)
        layout.addWidget(cross)
        layout.addStretch(1)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scrolled(inner))

    def sync_state(self, state):
        if not isinstance(state, dict) or self.job is not None:
            return
        if 'inter_device_hypershift' in state:
            self.inter_device_hs.blockSignals(True)
            self.inter_device_hs.setChecked(bool(state['inter_device_hypershift']))
            self.inter_device_hs.blockSignals(False)
        if 'notifications' in state:
            self.osd_notifications.blockSignals(True)
            self.osd_notifications.setChecked(bool(state['notifications']))
            self.osd_notifications.blockSignals(False)

    def _run_pref_toggle(self, command: str, checkbox: QCheckBox, enabled: bool, local_setter):
        if self.job is not None:
            checkbox.blockSignals(True)
            checkbox.setChecked(not enabled)
            checkbox.blockSignals(False)
            return
        if self.window.service.last is not None:
            store_path = self.window.store.path
            self.job = HardwareJob(
                lambda: asyncio.run(service_request(command, settings={'enabled': enabled}, config_path=store_path)),
                self,
            )
            def on_ok(result):
                warning = result.get('warning') if isinstance(result, dict) else ''
                self.cross_note.setText(warning or 'Saved and active in the running service.')
            def on_fail(error):
                checkbox.blockSignals(True)
                checkbox.setChecked(not enabled)
                checkbox.blockSignals(False)
                self.cross_note.setText(f'Could not update running service: {error}')
            def on_done():
                if self.job is not None:
                    self.job.deleteLater()
                    self.job = None
                self.inter_device_hs.setEnabled(True)
                self.osd_notifications.setEnabled(True)
            self.job.succeeded.connect(on_ok)
            self.job.failed.connect(on_fail)
            self.job.finished.connect(on_done)
            self.inter_device_hs.setEnabled(False)
            self.osd_notifications.setEnabled(False)
            self.cross_note.setText('Saving setting…')
            self.job.start()
            return
        try:
            prefs = DevicePreferences(preference_path(self.window.store.path))
            local_setter(prefs, enabled)
            prefs.save()
            self.cross_note.setText('Saved locally. Takes effect when the service starts.')
        except (OSError, ValueError) as error:
            checkbox.blockSignals(True)
            checkbox.setChecked(not enabled)
            checkbox.blockSignals(False)
            self.cross_note.setText(f'Could not save preference: {error}')

    def toggle_inter_device_hs(self, checked: bool):
        self._run_pref_toggle('inter-device-hypershift', self.inter_device_hs, bool(checked),
                              lambda prefs, val: prefs.set_inter_device_hypershift(val))

    def toggle_notifications(self, checked: bool):
        self._run_pref_toggle('notifications', self.osd_notifications, bool(checked),
                              lambda prefs, val: prefs.set_notifications(val))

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
