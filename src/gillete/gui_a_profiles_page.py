"""Profiles page: the list of profiles, what each one changes, and the window rules."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (QBoxLayout, QComboBox, QFrame, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem,
                               QVBoxLayout, QWidget)

from .gui_a_pages import page_layout, search_shortcuts
from .gui_a_style import scaled
from .gui_a_parts import labelled, Choice, ElidedLabel, LayerChoice, card, push, text
from .gui_photo import PhotoStage
from .gui_profile_actions import ProfileActions
from .gui_rules import RulesTable
from .gui_widgets import literal, plain, restyle, SavingComboBox, ScrollArea
from .mapping_labels import hypershift_line
from .mapping_view import MODEL_NAMES
from .model import CONTROL_NAMES, MODELS
from .photo_layout import Options, SHORT_MODEL, UNDERSIDE


def in_use_marker(profile, using):
    """A profile row's text and tooltip, with a dot for each mouse using it now."""
    models = [m for m in MODELS if using.get(m) == profile.id]
    dots = ' '.join('● ' + SHORT_MODEL[m][-2:] for m in models)
    return (profile.name + (f'    {dots}' if dots else ''),
            'In use now on ' + ', '.join(MODEL_NAMES[m] for m in models) if models else '')


def used_when(config, identifier):
    """In words: the first rule in full, how many more there are, and where the profile is the default."""
    rules = [rule for rule in config.rules if rule.profile == identifier and rule.enabled]
    defaults = [SHORT_MODEL[m] for m in MODELS if config.defaults[m] == identifier]
    uses = []
    if rules:
        rule = rules[0]
        conditions = (('app', rule.app_class), ('window title', rule.title), ('program', rule.executable))
        uses.append('when ' + ' and '.join(f'the {what} is {pattern}' for what, pattern in conditions if pattern)
                    + (f' on the {SHORT_MODEL[rule.model]}' if rule.model else '')
                    + (f' (+{len(rules) - 1} more)' if len(rules) > 1 else ''))
    if defaults:
        uses.append('when no rule matches' + ('' if len(defaults) == 2 else ' on the ' + defaults[0]))
    return 'used ' + ', and '.join(uses) if uses else 'no rules yet'


class ProfilesPage(ProfileActions, QWidget):
    editor_window: Any

    def __init__(self, window):
        super().__init__()
        self.editor_window = window
        self.selected = None
        self.map_model = MODELS[0]
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        inner = QWidget()
        layout = page_layout(inner, 'Profiles')
        row = QHBoxLayout()
        row.setSpacing(20)
        row.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addLayout(row, 1)
        outer.addWidget(ScrollArea(inner, 'Profiles page'))
        # left: the list
        left, left_layout = card()
        self.left = left
        left.setFixedWidth(scaled(218))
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
        left_layout.addWidget(text('●  In use on this mouse', muted=True, small=True, wrap=True))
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
        rules_layout.addWidget(text('Match all filled fields in a row, upper and lower case included. Use * for any text, ? for one '
                                    'character and [[] for a [. The highest priority wins. A pin overrides the rules.',
                                    muted=True, small=True, wrap=True))
        self.rules = RulesTable(lambda: self.config.profiles)
        self.rules.changed.connect(self.update_dirty)
        self.rules.moved.connect(self.show_profile)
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
        self.save_keys.activated.connect(self.save_rules)  # Not the button: it is off until a cell is finished.
        tools.addWidget(self.save_button)
        rules_layout.addLayout(tools)
        fallback = QHBoxLayout()
        fallback.setSpacing(10)
        fallback.addWidget(text('Default profiles', muted=True, small=True))
        self.defaults = {}
        for model in MODELS:
            combo = SavingComboBox()
            combo.setToolTip('Used when no rule matches. Changes save immediately.')
            combo.setMinimumContentsLength(9)
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.activated.connect(lambda _i, m=model: self.make_default(m, self.defaults[m].currentData()))
            labelled(fallback, SHORT_MODEL[model], combo, SHORT_MODEL[model] + ' default profile', small=True)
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
        for stage, view in ((self.side, 'side'), (self.top, 'top')):
            stage.setAccessibleName(f'Picture of the mouse, {view} view')
            stage.setAccessibleDescription('What the buttons do in this profile. Edit buttons shows the same as a list.')
            stage.picked.connect(self.jump)
        pic_layout.addWidget(self.side, 0, Qt.AlignmentFlag.AlignVCenter)
        column = QVBoxLayout()
        column.addWidget(self.top, 0, Qt.AlignmentFlag.AlignHCenter)
        self.underside = push('Underside', lambda: self.jump(UNDERSIDE[self.map_model]), small=True)
        self.underside.setProperty('chip', True)
        column.addWidget(self.underside, 0, Qt.AlignmentFlag.AlignHCenter)
        pic_layout.addLayout(column)
        pic_layout.addStretch(1)
        preview_layout.addWidget(self.pic)
        self.missing = text('Pictures are unavailable. Choose Edit buttons to use the list.', muted=True, wrap=True)
        preview_layout.addWidget(self.missing)
        self.legend = text(
            'Italic actions come from mouse memory. An equal sign means the Standard action is inherited.',
            muted=True,
            small=True,
            wrap=True,
        )
        preview_layout.addWidget(self.legend)
        self.hs_line = text(wrap=True)
        self.hs_line.setProperty('hsline', True)
        preview_layout.addWidget(self.hs_line)
        right.addWidget(preview)
        right.addStretch(1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        direction = QBoxLayout.Direction
        self.left.setFixedWidth(scaled(190 if self.width() < 1100 else 218))
        self.pic_layout.setDirection(direction.TopToBottom if self.width() < 1260 else direction.LeftToRight)

    # ---- what the shared profile actions need ------------------------------------------------
    @property
    def config(self):
        return self.editor_window.config

    @property
    def chosen(self):
        return self.selected

    def choose(self, identifier):
        self.search.clear()
        self.selected = identifier

    def show_rules(self):
        self.show_profile()

    def show_rule_owner(self, identifier):
        self.choose(identifier if identifier in self.config.profiles else self.selected)
        self.editor_window.show_tab('profiles')

    # ---- layout ------------------------------------------------------------------------------
    def open_buttons(self):
        tab = self.editor_window.mice[self.map_model]
        self.editor_window.show_tab(self.map_model)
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
            name = self.config.profiles[item.data(Qt.ItemDataRole.UserRole)].name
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
        config = self.config
        if self.selected not in config.profiles:
            self.selected = config.defaults[MODELS[0]]
        using = self.editor_window.in_use()
        self.list.blockSignals(True)
        self.list.clear()
        for profile in config.profiles.values():
            label, tooltip = in_use_marker(profile, using)
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, profile.id)
            item.setToolTip(plain(self.profile_tooltip(label, tooltip)))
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
        self.rules.refresh_profiles()
        self.show_profile()

    def profile_tooltip(self, label, tooltip):
        if self.list.fontMetrics().horizontalAdvance(label) > self.left.width() - 46:
            return label + ('\n' + tooltip if tooltip else '')
        return tooltip

    def update_in_use(self):
        """Mark the profiles the mice use now, changing only the rows' text and tooltips."""
        using, profiles = self.editor_window.in_use(), self.config.profiles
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
                item.setToolTip(plain(tooltip))

    def list_changed(self, current, _previous):
        if current is not None:
            self.selected = current.data(Qt.ItemDataRole.UserRole)
            self.show_profile()

    def show_profile(self):
        config = self.config
        profile = config.profiles.get(self.selected)
        if profile is None:
            return
        self.heading.setText(f'{profile.name} · {used_when(config, profile.id)}')
        self.heading.setToolTip(plain(self.heading.text()))
        self.rules.show_only(profile.id)
        self.rules.fit()
        self.no_rules.setVisible(not self.rules.visible_rows())
        self.map_title.setText(f'Button assignments · {profile.name}')
        self.map_title.setToolTip(plain(self.map_title.text()))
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
        profile = self.config.profiles.get(self.selected)
        model, images = self.map_model, self.editor_window.images
        self.map_layer.set_held(model in self.editor_window.hypershift.held)
        pictures = profile is not None and images.available(model)
        self.pic.setVisible(pictures)
        self.missing.setVisible(not pictures)
        self.legend.setVisible(pictures)
        self.hs_line.setVisible(pictures and self.map_shifted)
        if not pictures:
            return
        labels = {control: pair[int(self.map_shifted)] for control, pair in self.editor_window.labels(profile, model).items()}
        self.side.set_content(model, 'side', images.image(model, 'side'), labels,
                              Options(iw=320, lw=100, g=6, lh=scaled(18), tw=124, gv=16, hot=17), shifted=self.map_shifted)
        self.top.set_content(model, 'top', images.image(model, 'top'), labels,
                             Options(ih=280, lw=165, g=12, lh=scaled(18), hot=11, all_right=True, pad_v=4),
                             shifted=self.map_shifted)
        underside = UNDERSIDE.get(model)
        self.underside.setVisible(underside is not None)
        if underside:
            self.underside.setText(literal(f'Underside · {CONTROL_NAMES[underside]}: {labels[underside].value}'))
        restyle(self.pic, hs=self.map_shifted)
        self.hs_line.setVisible(self.map_shifted)
        self.hs_line.setText(self.map_layer.hold_hint() if self.map_layer.held else
                             hypershift_line(profile, model, self.editor_window.stored(model),
                                             shared=self.editor_window.shares_hypershift()))

    def jump(self, control):
        self.editor_window.jump_to(self.map_model, control, self.map_shifted, self.selected)

    # ---- unsaved rules -----------------------------------------------------------------------
    def update_remove(self):
        row = self.rules.currentRow()
        self.remove_button.setEnabled(row >= 0 and not self.rules.isRowHidden(row))

    def update_dirty(self):
        dirty = self.rules.dirty()
        self.unsaved.setVisible(dirty)
        self.save_button.setEnabled(dirty)
        self.update_remove()
