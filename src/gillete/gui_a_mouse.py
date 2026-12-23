"""A mouse's tab in the layout A window: profile line, Customize and the device pages."""

from __future__ import annotations

from typing import Any, cast

from PySide6.QtCore import QPoint, QRect, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (QComboBox, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLineEdit, QMenu,
                               QMessageBox, QSizePolicy, QStackedWidget, QToolButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .battery import view as battery_view
from .gui_a_dpi import DpiCard
from .gui_a_extras import HardwareExtrasCard
from .gui_a_parts import Choice, ElidedLabel, LayerChoice, card, host, push, text
from .gui_a_power import PowerCard
from .gui_a_style import FROM_MOUSE, HYPERSHIFT, MUTED, scaled
from .gui_photo import PhotoStage
from .gui_widgets import announce, ask_menu, asks_for_menu, ComboBox, handing_on, literal, plain, restyle, ScrollArea
from .mapping_labels import hypershift_line, LEFT_TO_MOUSE, override
from .mapping_view import LAYER_NAMES, MODEL_NAMES, view as mapping_view
from .model import CONTROL_NAMES, MODEL_CONTROLS, MODELS
from .photo_layout import ASPECT, Options, UNDERSIDE, groups, view_of
from .profile_status import active_line, without_countdown

QWIDGETSIZE_MAX = (1 << 24) - 1
OTHER = {MODELS[0]: MODELS[1], MODELS[1]: MODELS[0]}
CARE = {MODELS[0]: 'One AA battery. Replace it when the light behind the wheel blinks red twice.',
        MODELS[1]: 'Rechargeable. Charge it with the USB-C cable; it works wired while charging.'}


def legend_html(shifted):
    other = ('Std: the Standard action' if shifted else
             f'<span style="color:{HYPERSHIFT}">HS</span>: while HyperShift is held')
    return f'Grey italic: left to the mouse · {other}, shown only where it differs'


class ButtonList(QTreeWidget):
    """Every control with its action on both layers; the picture-free view.

    It is also the keyboard path: Enter or Return edits the current button,
    and the Menu key or Shift+F10 opens its menu.
    """
    menu_requested = Signal(str, QPoint)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAccessibleName('Button list')
        self.setColumnCount(3)
        self.setHeaderLabels(['Button', 'Standard', 'HyperShift'])
        self.setRootIsDecorated(False)
        self.setIndentation(8)
        self.setUniformRowHeights(True)
        self.header().setStretchLastSection(True)
        self.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.header().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.rows = {}
        self.match_columns = {}

    def wide_enough(self):
        """The width that shows every button name, and what most buttons do on both layers, in full."""
        advance, padding = self.fontMetrics().horizontalAdvance, 20  # Around the text of a cell, and for slanted letters.
        names = max((advance(item.text(0)) for item in self.rows.values()), default=0) + self.indentation() + padding
        layer = max(advance(LEFT_TO_MOUSE), advance('HyperShift')) + padding
        return names + 2 * layer + self.verticalScrollBar().sizeHint().width() + 2 * self.frameWidth()

    def current_control(self):
        item = self.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None

    def preview_hypershift(self, held, hint):
        self.headerItem().setText(2, 'HS · held' if held else 'HyperShift')
        self.headerItem().setToolTip(2, hint if held else 'HyperShift')
        tint = QBrush(QColor('#3a3021')) if held else QBrush()
        for item in self.rows.values():
            item.setBackground(2, tint)

    def fill(self, model, labels):
        current = self.current_control()
        self.clear()
        self.rows = {}
        for group, controls in groups(model):
            header = QTreeWidgetItem([group])
            header.setFlags(Qt.ItemFlag.ItemIsEnabled)
            header.setForeground(0, QBrush(QColor(MUTED)))
            self.addTopLevelItem(header)
            for control in controls:
                if control not in MODEL_CONTROLS[model]:
                    continue
                standard, shifted = labels[control]
                item = QTreeWidgetItem(header, [CONTROL_NAMES[control], standard.value, shifted.value])
                item.setData(0, Qt.ItemDataRole.UserRole, control)
                for column, entry in ((1, standard), (2, shifted)):
                    item.setToolTip(column, plain(entry.tooltip))
                    if entry.from_mouse:
                        font = QFont(item.font(column))
                        font.setItalic(True)
                        item.setFont(column, font)
                        item.setForeground(column, QBrush(QColor(FROM_MOUSE)))
                self.rows[control] = item
            header.setExpanded(True)
        if current in self.rows:  # Keep the keyboard position across rebuilds.
            self.setCurrentItem(self.rows[current])

    def filter_rows(self, query):
        """Filter both layers. Select the matching cell so Enter opens the right layer."""
        query = query.strip().casefold()
        matches = {}
        for control, item in self.rows.items():
            name, standard, shifted = (item.text(i).casefold() for i in range(3))
            parent = item.parent()
            parent_text = parent.text(0).casefold() if parent is not None else ''
            if query in name or query in parent_text or (
                    query in standard and query in shifted):
                matches[control] = 0
            elif query in standard:
                matches[control] = 1
            elif query in shifted:
                matches[control] = 2
            item.setHidden(control not in matches)
        self.match_columns = matches
        for i in range(self.topLevelItemCount()):
            header = self.topLevelItem(i)
            if header is None:
                continue
            header.setHidden(all(
                (child := header.child(j)) is not None and child.isHidden()
                for j in range(header.childCount())
            ))
            if query:
                header.setExpanded(True)
        if not matches:
            self.setCurrentItem(cast(QTreeWidgetItem, None))
        elif query:
            control = self.current_control()
            if control not in matches:
                control = next(iter(matches))
            self.setCurrentItem(self.rows[control], matches[control])
            self.scrollToItem(self.rows[control])
        return bool(matches)

    def keyPressEvent(self, event):
        control = self.current_control()
        current = self.currentItem()
        if asks_for_menu(event) and control and current is not None:
            rect = self.visualItemRect(current)
            self.menu_requested.emit(control, self.viewport().mapToGlobal(rect.center()))
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and control:
            self.itemClicked.emit(current, self.match_columns.get(control, 0))
            event.accept()
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        # The Menu key arrives as a key press too, and is handled there.
        item = self.itemAt(event.pos()) if event.reason() != event.Reason.Keyboard else None
        control = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        if control and item is not None:
            self.setCurrentItem(item)
            self.menu_requested.emit(control, event.globalPos())
            event.accept()
        else:
            event.ignore()


class CustomizePage(QWidget):
    search_shortcut: Any

    def __init__(self, tab):
        super().__init__()
        self.tab = tab
        self.view = 'side'
        self.show_list = False
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 0, 16, 0)
        self.list_panel = QWidget()
        list_layout = QVBoxLayout(self.list_panel)
        list_layout.setContentsMargins(0, 10, 0, 10)
        self.missing = QWidget()
        missing_layout = QHBoxLayout(self.missing)
        missing_layout.setContentsMargins(0, 0, 0, 4)
        self.missing_text = text('The mouse pictures aren’t downloaded, so this is the button list.', muted=True)
        missing_layout.addWidget(self.missing_text)
        self.download = push('Download pictures', tab.editor_window.download_images, small=True)
        missing_layout.addWidget(self.download)
        missing_layout.addStretch(1)
        list_layout.addWidget(self.missing)
        self.search = QLineEdit()
        self.search.setPlaceholderText('Find a button or action   Ctrl+F')
        self.search.setAccessibleName('Find a button or action')
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.search_changed)
        self.search.returnPressed.connect(self.edit_match)
        list_layout.addWidget(self.search)
        self.match_hint = text(muted=True, small=True)
        list_layout.addWidget(self.match_hint)
        self.list = ButtonList()
        self.list.currentItemChanged.connect(self.preview_match)
        self.list.itemClicked.connect(self.list_clicked)
        self.list.menu_requested.connect(self.context_menu)
        list_layout.addWidget(self.list, 1)
        self.empty = text('No matching buttons. Try a button name or a shortcut like Ctrl+C.', muted=True, wrap=True)
        list_layout.addWidget(self.empty, 1, Qt.AlignmentFlag.AlignTop)
        self.search_shortcut = QShortcut(QKeySequence.StandardKey.Find, self)
        self.search_shortcut.activated.connect(self.find_button)
        self.clear_search = QShortcut(QKeySequence('Esc'), self.list_panel)
        self.clear_search.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.clear_search.activated.connect(self.search.clear)
        self.results_shortcut = QShortcut(QKeySequence('Down'), self.search)
        self.results_shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
        self.results_shortcut.activated.connect(self.tab.show_button_list)
        layout.addWidget(self.list_panel)
        # The picture is sized from the page and never pushes the window wider. A small window scrolls it.
        content = QWidget()
        self.center = ScrollArea(content, 'Mouse picture')
        self.center.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.center.setMinimumSize(1, 1)
        center = QVBoxLayout(content)
        center.setContentsMargins(0, 10, 0, 6)
        center.setSpacing(0)
        center.addStretch(1)
        self.pic = QFrame()
        self.pic.setObjectName('pic')
        pic_layout = QVBoxLayout(self.pic)
        pic_layout.setContentsMargins(6, 6, 6, 6)
        pic_layout.setSpacing(2)
        self.stage = PhotoStage()
        self.stage.picked.connect(lambda control: self.tab.edit(control, self.shifted, self.stage))
        self.stage.context_requested.connect(self.context_menu)
        self.stage.hovered.connect(self.explain)
        pic_layout.addWidget(self.stage, 0, Qt.AlignmentFlag.AlignHCenter)
        self.underside = push('Underside', lambda: self.tab.edit(UNDERSIDE[self.tab.model], self.shifted, self.underside), small=True)
        self.underside.setProperty('chip', True)
        pic_layout.addWidget(self.underside, 0, Qt.AlignmentFlag.AlignHCenter)
        center.addWidget(self.pic, 0, Qt.AlignmentFlag.AlignHCenter)
        thumbs = QHBoxLayout()
        thumbs.setSpacing(8)
        thumbs.addStretch(1)
        self.thumbs = {}
        for view, label in (('top', 'Top'), ('side', 'Side')):
            button = QToolButton()
            button.setText(label)
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.setProperty('thumb', True)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            button.setIconSize(QSize(20, 28) if view == 'top' else QSize(55, 24))
            button.clicked.connect(lambda _checked=False, v=view: self.set_view(v))
            thumbs.addWidget(button)
            self.thumbs[view] = button
        thumbs.addSpacing(18)
        center.addSpacing(15)
        center.addLayout(thumbs)
        self.layer = LayerChoice()
        self.layer.changed.connect(lambda key: self.set_layer(key == 'hs'))
        thumbs.addWidget(self.layer)
        thumbs.addStretch(1)
        self.hs_line = text(wrap=True)
        self.hs_line.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hs_line.setProperty('hsline', True)
        # A hold must not move the hotspot under the pointer.
        policy = self.hs_line.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.hs_line.setSizePolicy(policy)
        center.addSpacing(6)
        center.addWidget(self.hs_line)
        self.legend = text(rich=True, muted=True, small=True, wrap=True)
        # The longer Standard legend wraps at compact widths. Keep room for
        # both lines on either layer so the mouse stays anchored.
        self.legend.setMinimumHeight(2 * self.legend.fontMetrics().height())
        self.legend.setAlignment(Qt.AlignmentFlag.AlignCenter)
        center.addSpacing(11)
        center.addWidget(self.legend)
        center.addStretch(1)
        layout.addWidget(self.center, 1)

    # ---- state -------------------------------------------------------------------------------
    def explain(self, control):
        """Use the same resolution as the editor, including inherited and unread assignments."""
        if not control or control not in self.stage.labels or not self.tab.profile():
            self.legend.setTextFormat(Qt.TextFormat.RichText)
            self.legend.setText(legend_html(self.shifted))
            return
        tab = self.tab
        mapping = mapping_view(tab.profile(), tab.model, control, self.shifted, tab.editor_window.stored(tab.model))
        self.legend.setTextFormat(Qt.TextFormat.PlainText)
        self.legend.setText(f'{CONTROL_NAMES[control]}   ·   {self.stage.labels[control].value}   ·   {mapping.source}')

    def set_view(self, view):
        self.view = view
        self.refresh()

    @property
    def shifted(self):
        return self.layer.shifted

    def set_layer(self, shifted):
        self.layer.choose(shifted)
        self.refresh_layer()

    def toggle_list(self):
        self.show_list = not self.show_list
        self.refresh()

    def find_button(self):
        self.tab.show_button_list()
        self.search.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.search.selectAll()

    def search_changed(self):
        self.filter_list()
        control = self.list.current_control()
        if control and self.search.text().strip() and self.show_list:
            view = view_of(self.tab.model, control)
            if view != self.view:
                self.set_view(view)

    def filter_list(self):
        with QSignalBlocker(self.list):
            matches = self.list.filter_rows(self.search.text())
        self.clear_search.setEnabled(bool(self.search.text()))
        if not matches and self.empty.isHidden():
            announce(self.empty, self.empty.text())
        self.empty.setVisible(not matches)
        self.list.setVisible(matches)
        self.preview_match()

    def preview_match(self):
        control = self.list.current_control() if self.search.text().strip() else None
        self.match_hint.setVisible(bool(control))
        self.stage.selected = self.tab.editing or (control if self.show_list else None)
        self.stage.update()
        if control:
            layer = LAYER_NAMES[self.selected_layer(self.list.match_columns[control])]
            self.match_hint.setText(f'Enter edits {CONTROL_NAMES[control]} · {layer}')

    def edit_match(self):
        control = self.list.current_control()
        if control in self.list.match_columns:
            self.list_clicked(self.list.currentItem(), self.list.match_columns[control])

    def list_width(self):
        """As wide as its text needs, but never more than half the page beside the picture."""
        return max(340, min(self.list.wide_enough(), self.width() // 2))

    def options(self, view):
        pictures = self.tab.editor_window.images.available(self.tab.model)
        listed = self.show_list and pictures
        # Reserve the page margins and picture frame even before Qt lays out the list.
        page_layout = self.layout()
        spacing = page_layout.spacing() if page_layout is not None else 0
        # A short window or a large font makes the page scroll. Its scroll bar must not cover the picture.
        bar = self.center.verticalScrollBar().sizeHint().width()
        width = max(400, self.width() - 48 - bar - (self.list_panel.width() + spacing if listed else 0))
        height = max(210, self.height() - 62 - scaled(166))  # Less the margins, and the text around the picture.
        if view == 'side':
            label_width = min(width // 4, 215 if width >= 1100 else 180 if width >= 860 else 150)
            gap = 30 if width >= 720 else 14
            iw = min(660, width - 2 * (label_width + gap), int((height - 72) * ASPECT[self.tab.model, view]))
            return Options(iw=iw, lw=label_width, g=gap, lh=scaled(26), tw=min(label_width, (iw + 2 * (label_width + gap)) // 4),
                           hot=min(34, round(iw * .065)))
        gap = 16 if width < 760 else 24 if listed else 40
        aspect = ASPECT[self.tab.model, view]
        ih = min(420, height, max(210, int((width - 2 * (180 + gap)) / aspect)))
        label_width = min(330, (width - round(ih * aspect)) // 2 - gap)
        return Options(ih=ih, lw=label_width, g=gap, lh=scaled(25), hot=15)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.list_panel.maximumWidth() != QWIDGETSIZE_MAX:
            self.list_panel.setFixedWidth(self.list_width())
        if self.tab.editor_window.images is not None and self.tab.profile_id() is not None:
            self.refresh_stage_only()

    def refresh_stage_only(self):
        tab = self.tab
        model, profile = tab.model, tab.profile()
        if profile is None or not tab.editor_window.images.available(model):
            return
        labels = tab.editor_window.labels(profile, model)
        shown = {control: pair[int(self.shifted)] for control, pair in labels.items()}
        self.stage.set_content(model, self.view, tab.editor_window.images.image(model, self.view),
                               shown, self.options(self.view), shifted=self.shifted, selected=self.stage.selected)

    def refresh(self):
        tab = self.tab
        model, profile = tab.model, tab.profile()
        if profile is None:
            return
        pictures = tab.editor_window.images.available(model)
        labels = tab.editor_window.labels(profile, model)
        with QSignalBlocker(self.list):
            self.list.fill(model, labels)
        self.filter_list()
        self.list_panel.setVisible(self.show_list or not pictures)
        if pictures:
            self.list_panel.setFixedWidth(self.list_width())
        else:
            self.list_panel.setMinimumWidth(0)
            self.list_panel.setMaximumWidth(QWIDGETSIZE_MAX)
        self.missing.setVisible(not pictures)
        busy = tab.editor_window.image_job is not None
        self.missing_text.setText('Downloading the mouse pictures…' if busy else
                                  'The mouse pictures aren’t downloaded, so this is the button list.'
                                  + (f' ({tab.editor_window.images.error})' if tab.editor_window.images.error else ''))
        self.download.setEnabled(not busy)
        self.center.setVisible(pictures)
        tab.list_toggle.setVisible(pictures and tab.subtabs.current == 'cust')
        tab.list_toggle.setText('Hide list' if self.show_list else 'Button list   Ctrl+F')
        self.refresh_layer(labels)

    def refresh_layer(self, labels=None):
        """Swap the displayed actions without rebuilding the list or moving focus."""
        tab = self.tab
        model, profile = tab.model, tab.profile()
        self.list.preview_hypershift(self.layer.held, self.layer.hold_hint())
        self.preview_match()
        if profile is None or not tab.editor_window.images.available(model):
            return
        if labels is None:
            labels = tab.editor_window.labels(profile, model)
        index = int(self.shifted)
        current = {control: pair[index] for control, pair in labels.items()}
        self.stage.set_content(model, self.view, tab.editor_window.images.image(model, self.view), current,
                               self.options(self.view), shifted=self.shifted, selected=self.stage.selected)
        underside = UNDERSIDE.get(model)
        self.underside.setVisible(self.view == 'top' and underside is not None)
        if underside:
            entry = current[underside]
            self.underside.setText(literal(f'Underside · {CONTROL_NAMES[underside]}: {entry.value}'))
            self.underside.setToolTip(plain(entry.tooltip))
        for view, button in self.thumbs.items():
            image = tab.editor_window.images.image(model, view)
            if image is not None and button.property('picture') != image.cacheKey():
                button.setIcon(QPixmap.fromImage(image))
                button.setProperty('picture', image.cacheKey())
            button.setChecked(view == self.view)
        restyle(self.pic, hs=self.shifted)
        self.hs_line.setVisible(self.shifted)
        self.hs_line.setText(self.layer.hold_hint() if self.layer.held or not self.shifted else
                             hypershift_line(profile, model, tab.editor_window.stored(model),
                                             shared=tab.editor_window.shares_hypershift()))
        self.explain(self.stage.hover)

    def selected_layer(self, column):
        return column == 2 or column == 0 and self.shifted

    def list_clicked(self, item, column):
        control = item.data(0, Qt.ItemDataRole.UserRole)
        if control:
            self.tab.edit(control, self.selected_layer(column), self.list)

    def context_menu(self, control, position):
        tab = self.tab
        identifier = tab.profile_id()  # The page can follow a switch to another one while the menu is open.
        menu = QMenu(self)
        menu.addAction(f'Change {LAYER_NAMES[False]}…', lambda: tab.edit(control, False, self.stage, identifier))
        menu.addAction(f'Change {LAYER_NAMES[True]}…', lambda: tab.edit(control, True, self.stage, identifier))
        for shifted in (False, True):
            if override(tab.profile(), tab.model, control, shifted) is not None:
                menu.addAction(f'Remove {LAYER_NAMES[shifted]} override',
                               lambda _checked=False, layer=shifted:
                               tab.editor_window.reset_override(tab.model, control, layer, identifier))
        menu.addSeparator()
        other = OTHER[tab.model]
        copy = menu.addAction(f'Copy to {MODEL_NAMES[other]}', lambda: tab.editor_window.copy_control(tab.model, control, identifier))
        copy.setEnabled(control in MODEL_CONTROLS[other])
        ask_menu(menu, position)


class MouseTab(QWidget):
    SUBTABS = (('cust', 'Customize'), ('perf', 'Performance'), ('mem', 'Mouse memory'), ('status', 'Status'))
    editor_window: Any

    def __init__(self, window, model):
        super().__init__()
        self.editor_window, self.model = window, model
        self.user_picked = False
        self.editing = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        header = QWidget()
        header.setMinimumHeight(54)
        row = QHBoxLayout(header)
        row.setContentsMargins(16, 0, 16, 0)
        row.setSpacing(14)
        editing = text('Editing', muted=True)
        row.addWidget(editing)
        self.picker = ComboBox()
        editing.setBuddy(self.picker)
        self.picker.setAccessibleName('Profile to edit')
        self.picker.setMinimumContentsLength(11)
        self.picker.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.picker.currentIndexChanged.connect(self.picked)
        row.addWidget(self.picker)
        self.active = ElidedLabel()
        # A long reason must not widen the window; the tooltip has the full line.
        self.active.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.active.setMinimumWidth(120)
        row.addWidget(self.active, 1)
        self.follow_link = push('Follow active', self.follow_active, link=True, small=True)
        self.follow_link.setToolTip('Show the active profile and follow future switches. This only changes the editor.')
        row.addWidget(self.follow_link)
        self.pin_link = push('', self.pin_clicked, link=True, small=True)
        row.addWidget(self.pin_link)
        self.connection = text(muted=True, small=True)
        row.addWidget(self.connection)
        layout.addWidget(header)
        self.banner = QFrame()
        self.banner.setObjectName('banner')
        banner_layout = QHBoxLayout(self.banner)
        banner_layout.setContentsMargins(10, 6, 10, 6)
        self.banner_text = text(wrap=True)
        banner_layout.addWidget(self.banner_text, 1)
        self.banner_action = push('', self.banner_clicked, small=True)
        banner_layout.addWidget(self.banner_action)
        wrap = QWidget()
        wrap_layout = QVBoxLayout(wrap)
        wrap_layout.setContentsMargins(16, 0, 16, 8)
        wrap_layout.addWidget(self.banner)
        self.banner_wrap = wrap
        layout.addWidget(wrap)
        strip = QFrame()
        strip.setObjectName('subtabs')
        strip.setMinimumHeight(42)
        strip_layout = QHBoxLayout(strip)
        strip_layout.setContentsMargins(16, 0, 16, 0)
        self.subtabs = Choice(self.SUBTABS)
        self.subtabs.changed.connect(self.show_sub)
        strip_layout.addWidget(self.subtabs)
        strip_layout.addStretch(1)
        self.undo_button = push('Undo edit', self.editor_window.undo, small=True)
        strip_layout.addWidget(self.undo_button)
        self.list_toggle = push('Button list ▸', lambda: self.customize.toggle_list(), small=True)
        self.list_toggle.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        strip_layout.addWidget(self.list_toggle)
        layout.addWidget(strip)
        self.pages = QStackedWidget()
        layout.addWidget(self.pages, 1)
        self.customize = CustomizePage(self)
        self.pages.addWidget(self.customize)
        self.perf_host, self.memory_host, self.checks_host = host(), host(), host()
        self.pages.addWidget(self.page('Performance page', self.performance_cards()))
        self.pages.addWidget(self.page('Memory page', self.memory_cards()))
        self.pages.addWidget(self.page('Status page', self.status_cards()))
        # Like the shortcuts of every page, this one acts only while its tab is the one shown.
        self.list_shortcut = QShortcut(QKeySequence('Alt+L'), self)
        self.list_shortcut.activated.connect(self.show_button_list)

    # ---- pages -------------------------------------------------------------------------------
    @staticmethod
    def page(name, content):
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(14)
        for widget in content:
            layout.addWidget(widget)
        layout.addStretch(1)
        return ScrollArea(inner, name)

    def performance_cards(self):
        self.dpi_card = DpiCard(self)
        self.power_card = PowerCard(self)
        self.extras_card = HardwareExtrasCard(self)
        frame, layout = card('Direct settings', 'Read the active slot, then choose Edit DPI and polling. '
                            'You can review the changes before writing them.')
        self.direct_settings = frame
        layout.addWidget(self.perf_host)
        return [self.dpi_card.frame, self.power_card.frame, self.extras_card.frame, frame]

    def memory_cards(self):
        slots = ('The V2 has one onboard slot.' if self.model == MODELS[0] else
                 'The V3 supports up to five slots. Read the mouse to see which are assigned.')
        frame, layout = card('Onboard profiles', slots)
        layout.addWidget(self.memory_host)
        draft, draft_layout = card('Standalone mappings',
                                   'Choose what each button should do without Gillete. Edits stay in the selected '
                                   'Linux profile until you save them to the mouse.')
        self.standalone = push('Edit standalone mappings…',
                               lambda: self.editor_window.edit_standalone(self.model, self.profile_id()))
        draft_layout.addWidget(self.standalone, 0, Qt.AlignmentFlag.AlignLeft)
        return [draft, frame]

    def status_cards(self):
        grid = QWidget()
        layout = QGridLayout(grid)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(14)
        layout.setVerticalSpacing(14)
        connection, connection_layout = card('Connection')
        self.link_line = text()
        connection_layout.addWidget(self.link_line)
        self.battery_line = text(heading=True, wrap=True)
        connection_layout.addWidget(self.battery_line)
        self.side_plate_line = None
        if self.model == MODELS[1]:
            self.side_plate_line = text('Side plate: not read', muted=True, small=True, wrap=True)
            connection_layout.addWidget(self.side_plate_line)
        connection_layout.addWidget(text(CARE[self.model], muted=True, small=True, wrap=True))
        layout.addWidget(connection, 0, 0)
        control, control_layout = card('Who controls this mouse')
        self.owner = text(wrap=True)
        control_layout.addWidget(self.owner)
        buttons = QHBoxLayout()
        self.hand_back = push('Release mouse…', self.release, small=True)
        self.take_over = push('Enable software control', lambda: self.editor_window.service.send('enable', self.model), small=True)
        buttons.addWidget(self.hand_back)
        buttons.addWidget(self.take_over)
        buttons.addStretch(1)
        control_layout.addLayout(buttons)
        control_layout.addStretch(1)
        connection_layout.addStretch(1)
        layout.addWidget(control, 0, 1)
        checks, checks_layout = card('Connection checks')
        checks_layout.addWidget(self.checks_host)
        checks.setMinimumHeight(360)
        layout.addWidget(checks, 1, 0, 1, 2)
        return [grid]

    def release(self):
        answer = QMessageBox.question(
            self, 'Release this mouse',
            f'Gillete stops remapping the {MODEL_NAMES[self.model]}. Turn input-remapper back on for it if you use it.')
        if answer == QMessageBox.StandardButton.Yes:
            self.editor_window.service.send('disable', self.model)

    def show_button_list(self):
        """Show this tab's button list, even while pictures are shown, and focus it."""
        if self.subtabs.current != 'cust':
            self.show_sub('cust')
        page = self.customize
        if self.editor_window.images.available(self.model) and not page.show_list:
            page.toggle_list()
        if page.list.isHidden():
            page.search.setFocus(Qt.FocusReason.ShortcutFocusReason)
            return
        if page.list.currentItem() is None and page.list.rows:
            page.list.setCurrentItem(next(iter(page.list.rows.values())))
        page.list.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def unsaved(self):
        """The settings on this tab that were changed and not saved."""
        tuning = self.power_card.tuning
        return [topic for topic, changed in (('exact DPI', self.dpi_card.exact_typed()),
                                             ('DPI stages and polling', self.dpi_card.unsaved is not None),
                                             (self.power_card.topic, self.power_card.unsaved()),
                                             ('profile tuning', tuning.unsaved()),
                                             (self.extras_card.topic, self.extras_card.unsaved())) if changed]

    def show_sub(self, key):
        self.subtabs.select(key)
        self.pages.setCurrentIndex([k for k, _ in self.SUBTABS].index(key))
        if key == 'perf':
            self.dpi_card.refresh()
        self.list_toggle.setVisible(key == 'cust' and self.editor_window.images.available(self.model))
        self.editor_window.place_panels(self)
        self.banner_action.setVisible(self.editor_window.service.last is None or
                                      (key != 'status' and self.connection.text() != 'USB-C cable'))

    # ---- profile -----------------------------------------------------------------------------
    def profile_id(self):
        return self.picker.currentData()

    def profile(self):
        identifier = self.profile_id()
        return self.editor_window.config.profiles.get(identifier) if identifier else None

    def load_profiles(self) -> str:
        """List the saved profiles and stay on the chosen one. Returns its name if it is not there any more."""
        config, selected, deleted = self.editor_window.config, self.profile_id(), ''
        if selected not in config.profiles:  # None yet, or it was deleted.
            deleted = self.picker.currentText() if self.user_picked else ''
            selected, self.user_picked = config.pinned.get(self.model) or config.defaults[self.model], False
        self.picker.blockSignals(True)
        self.picker.clear()
        for profile in config.profiles.values():
            self.picker.addItem(profile.name, profile.id)
        self.picker.setCurrentIndex(max(0, self.picker.findData(selected)))
        self.picker.blockSignals(False)
        return deleted

    def select_profile(self, identifier):
        index = self.picker.findData(identifier)
        if index >= 0 and index != self.picker.currentIndex():
            self.picker.setCurrentIndex(index)

    def picked(self, _index):
        self.user_picked = True
        self.refresh()

    def follow_active(self):
        self.user_picked = False
        self.refresh_status()

    def pin_clicked(self):
        if self.pin_link.property('action') == 'unpin':
            self.editor_window.select_pin(self.model, None)
        else:
            self.editor_window.select_pin(self.model, self.profile_id())

    def refresh(self):
        self.refresh_status()
        self.customize.refresh()

    def banner_clicked(self):
        if self.editor_window.service.last is None:
            self.editor_window.show_tab('settings')
        else:
            self.show_sub('status')

    def refresh_status(self):
        window = self.editor_window
        status = window.service.last
        if status is not None and not self.user_picked:
            state = status['devices'][self.model]
            if state.get('active') and state.get('profile') in window.config.profiles:
                before = self.profile_id()
                self.picker.blockSignals(True)
                self.select_profile(state['profile'])
                self.picker.blockSignals(False)
                if self.profile_id() != before:
                    self.customize.refresh()
        line = active_line(window.config, self.model, self.profile_id(), status)
        self.active.setText(line.text)
        self.active.setToolTip(plain(line.text))
        restyle(self.active, accent=line.active is not None and line.active == self.profile_id())
        undo = window.undo_state
        self.undo_button.setVisible(bool(undo and undo[0] == self.profile_id()))
        self.undo_button.setToolTip(plain('Undo the last assignment edit in ' + self.picker.currentText()))
        self.picker.setToolTip(plain(self.picker.currentText() + '\nChoosing a profile here only changes the editor.'))
        self.follow_link.setVisible(self.user_picked and line.active in window.config.profiles)
        self.pin_link.setProperty('action', line.link)
        self.pin_link.setVisible(line.link is not None)
        self.pin_link.setText('Back to automatic' if line.link == 'unpin' else 'Pin this profile')
        self.pin_link.setToolTip('Let program rules choose the profile for this mouse.' if line.link == 'unpin' else
                                 'Use the profile being edited on this mouse until you switch back to automatic.')
        link = window.connection(self.model)
        self.connection.setText(link)
        self.link_line.setText(link)
        summary = window.mouse_state(self.model)
        banner, level = self.banner_message(summary, link)
        if status is None and not banner:
            banner, level = 'Edit profiles offline. Start the background service to use them on this mouse.', 'info'
        elif status and summary.level == 'off' and not banner:
            banner, level = 'This mouse is available. Enable software control to use your profiles.', 'info'
        self.banner_action.setText('Open Settings' if status is None else 'View status')
        self.banner_action.setVisible(status is None or (self.subtabs.current != 'status' and link != 'USB-C cable'))
        self.banner_wrap.setVisible(bool(banner))
        spoken = without_countdown(banner)
        if banner and spoken != without_countdown(self.banner_text.text()) and self.isVisible():
            announce(self.banner_text, spoken, urgent=level == 'error')
        self.banner_text.setText(banner)
        restyle(self.banner, info=level == 'info', error=level == 'error')
        state = status['devices'][self.model] if status else None
        level = battery_view(self.model, state)
        self.battery_line.setText(level.detail if level.label else f'Battery · {level.detail}')
        restyle(self.battery_line, error=level.low and not level.stale, muted=level.stale or not level.label)
        controlled = bool(state and (state.get('requested') or state.get('active')))
        self.owner.setText(f'{summary.headline}. {summary.detail}' if state is None else
                           'Gillete' if summary.level == 'active' else
                           'Not Gillete right now · ' + summary.headline)
        self.owner.setToolTip(plain(summary.detail))
        with handing_on((self.hand_back, self.take_over)):
            self.hand_back.setVisible(state is not None and controlled)
            self.take_over.setVisible(state is not None and not controlled)
        self.direct_settings.setVisible(not self.dpi_card.connected())
        if self.side_plate_line is not None:
            plate = state.get('side_plate') if state else None
            if plate == '2-button':
                self.side_plate_line.setText('Side plate: 2-button (mapped to Side 1 and Side 2)')
            elif plate == 'none':
                self.side_plate_line.setText('Side plate: detached')
            elif plate:
                self.side_plate_line.setText(f'Side plate: {plate}')
            else:
                self.side_plate_line.setText('Side plate: not read')
        self.dpi_card.status_changed(self.subtabs.current == 'perf' and self.isVisible())
        self.power_card.status_changed()
        self.extras_card.status_changed()

    @staticmethod
    def banner_message(summary, link):
        """The banner text and its colour (error, info or the default warning)."""
        level, headline, detail = summary
        if level in ('error', 'paused'):
            return (f'{headline}. {detail}' if detail else headline), level
        if level == 'active' and detail:
            return detail, 'warning'
        if link == 'USB-C cable':
            return 'On the USB-C cable. Remapping works; writing to the mouse’s memory needs the receiver.', 'info'
        if link == 'Not connected':
            return 'Not connected. Check that the receiver is plugged in and the switch underneath is on 2.4 GHz.', 'warning'
        return '', ''

    # ---- editing -----------------------------------------------------------------------------
    def edit(self, control, shifted, anchor=None, identifier=None):
        identifier = identifier or self.profile_id()
        if identifier is None:
            return
        self.editing = control
        self.customize.stage.selected = control
        self.customize.stage.update()
        try:
            self.editor_window.edit_control(self.model, control, shifted, identifier, anchor=self.anchor_rect(control, anchor))
        finally:
            self.editing = None
            self.customize.refresh()

    def anchor_rect(self, control, anchor):
        """Global rectangle of the clicked label, to open the editor beside it."""
        stage = self.customize.stage
        if anchor is stage and stage.stage is not None and control in stage.items and stage.items[control].rect:
            left, top, width, height = stage.items[control].rect
            return QRect(stage.mapToGlobal(QRect(int(left), int(top), 1, 1).topLeft()), QSize(int(width), int(height)))
        if anchor is not None and anchor.isVisible():
            return QRect(anchor.mapToGlobal(anchor.rect().topLeft()), anchor.size())
        return None

    def show_control(self, control, shifted):
        """Jump here from another page with the right view and layer showing."""
        self.show_sub('cust')
        if control in MODEL_CONTROLS[self.model] and self.editor_window.images.available(self.model):
            self.customize.view = 'top' if control in UNDERSIDE.values() else view_of(self.model, control)
        self.customize.set_layer(shifted)

