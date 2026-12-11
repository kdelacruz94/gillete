"""A mouse's tab in the layout A window: profile line, Customize and the device pages."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (QComboBox, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QMenu,
                               QMessageBox, QScrollArea, QSizePolicy, QStackedWidget, QToolButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .gui_a_dpi import DpiCard
from .gui_a_parts import Choice, card, host, push, restyle, text
from .gui_a_style import FROM_MOUSE, HYPERSHIFT, MUTED
from .gui_photo import PhotoStage
from .mapping_labels import LAYER_NAMES, hypershift_line
from .mapping_view import MODEL_NAMES
from .model import MODEL_CONTROLS, MODELS
from .photo_layout import NAMES, Options, UNDERSIDE, groups, view_of
from .profile_status import active_line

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

    def current_control(self):
        item = self.currentItem()
        return item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None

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
                item = QTreeWidgetItem(header, [NAMES[control], standard.value, shifted.value])
                item.setData(0, Qt.ItemDataRole.UserRole, control)
                for column, entry in ((1, standard), (2, shifted)):
                    item.setToolTip(column, entry.tooltip)
                    if entry.from_mouse:
                        font = QFont(item.font(column))
                        font.setItalic(True)
                        item.setFont(column, font)
                        item.setForeground(column, QBrush(QColor(FROM_MOUSE)))
                self.rows[control] = item
            header.setExpanded(True)
        if current in self.rows:  # Keep the keyboard position across rebuilds.
            self.setCurrentItem(self.rows[current])

    def keyPressEvent(self, event):
        menu = event.key() == Qt.Key.Key_Menu or (event.key() == Qt.Key.Key_F10
                                                  and event.modifiers() == Qt.KeyboardModifier.ShiftModifier)
        control = self.current_control()
        if menu and control:
            rect = self.visualItemRect(self.currentItem())
            self.menu_requested.emit(control, self.viewport().mapToGlobal(rect.center()))
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and control:
            self.itemClicked.emit(self.currentItem(), 0)
            event.accept()
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        # The Menu key arrives as a key press too, and is handled there.
        item = self.itemAt(event.pos()) if event.reason() != event.Reason.Keyboard else None
        control = item.data(0, Qt.ItemDataRole.UserRole) if item is not None else None
        if control:
            self.setCurrentItem(item)
            self.menu_requested.emit(control, event.globalPos())
            event.accept()
        else:
            event.ignore()


class CustomizePage(QWidget):
    def __init__(self, tab):
        super().__init__()
        self.tab = tab
        self.view = 'side'
        self.shifted = False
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
        self.download = push('Download pictures', tab.window.download_images, small=True)
        missing_layout.addWidget(self.download)
        missing_layout.addStretch(1)
        list_layout.addWidget(self.missing)
        self.list = ButtonList()
        self.list.itemClicked.connect(self.list_clicked)
        self.list.menu_requested.connect(self.context_menu)
        list_layout.addWidget(self.list, 1)
        layout.addWidget(self.list_panel)
        self.center = QWidget()
        # The picture is sized from the page; it must never push the window wider.
        self.center.setMinimumSize(1, 1)
        center = QVBoxLayout(self.center)
        center.setContentsMargins(0, 10, 0, 6)
        center.setSpacing(0)
        center.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.pic = QFrame()
        self.pic.setObjectName('pic')
        pic_layout = QVBoxLayout(self.pic)
        pic_layout.setContentsMargins(6, 6, 6, 6)
        pic_layout.setSpacing(2)
        self.stage = PhotoStage()
        self.stage.picked.connect(lambda control: self.tab.edit(control, self.shifted, self.stage))
        self.stage.context_requested.connect(self.context_menu)
        pic_layout.addWidget(self.stage, 0, Qt.AlignmentFlag.AlignHCenter)
        self.underside = push('', lambda: self.tab.edit(UNDERSIDE[self.tab.model], self.shifted, self.underside), small=True)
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
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            button.setIconSize(QSize(30, 44) if view == 'top' else QSize(70, 28))
            button.clicked.connect(lambda _checked=False, v=view: self.set_view(v))
            thumbs.addWidget(button)
            self.thumbs[view] = button
        thumbs.addStretch(1)
        center.addSpacing(8)
        center.addLayout(thumbs)
        center.addSpacing(10)
        self.layer = Choice([('std', 'Standard'), ('hs', 'HyperShift')], kind='seg')
        self.layer.changed.connect(lambda key: self.set_layer(key == 'hs'))
        center.addWidget(self.layer, 0, Qt.AlignmentFlag.AlignHCenter)
        self.hs_line = text()
        self.hs_line.setProperty('hsline', True)
        center.addSpacing(6)
        center.addWidget(self.hs_line, 0, Qt.AlignmentFlag.AlignHCenter)
        self.legend = text(rich=True, muted=True, small=True)
        center.addSpacing(6)
        center.addWidget(self.legend, 0, Qt.AlignmentFlag.AlignHCenter)
        center.addStretch(1)
        layout.addWidget(self.center, 1)

    # ---- state -------------------------------------------------------------------------------
    def set_view(self, view):
        self.view = view
        self.refresh()

    def set_layer(self, shifted):
        self.shifted = shifted
        self.layer.select('hs' if shifted else 'std')
        self.refresh()

    def toggle_list(self):
        self.show_list = not self.show_list
        self.refresh()

    def options(self, view):
        pictures = self.tab.window.images.available(self.tab.model)
        listed = self.show_list and pictures
        # Page margins, the list and its spacing, and the picture frame.
        width = max(400, self.width() - (360 if listed else 56))
        if view == 'side':
            label_width = 215 if width >= 1100 else 180 if width >= 860 else 150
            iw = max(260, min(660, width - 2 * (label_width + 30)))
            return Options(iw=iw, lw=label_width, g=30, lh=26, tw=label_width, hot=34 if iw > 500 else 26)
        height = max(320, self.height() - 260)
        return Options(ih=min(420, height), lw=290 if listed else 330, g=24 if listed else 40, lh=25, hot=15)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.tab.window.images is not None and self.tab.profile_id() is not None:
            self.refresh_stage_only()

    def refresh_stage_only(self):
        tab = self.tab
        model, profile = tab.model, tab.profile()
        if profile is None or not tab.window.images.available(model):
            return
        labels = tab.window.labels(profile, model)
        shown = {control: pair[int(self.shifted)] for control, pair in labels.items()}
        self.stage.set_content(model, self.view, tab.window.images.image(model, self.view),
                               shown, self.options(self.view), shifted=self.shifted)

    def refresh(self):
        tab = self.tab
        model, profile = tab.model, tab.profile()
        if profile is None:
            return
        pictures = tab.window.images.available(model)
        labels = tab.window.labels(profile, model)
        self.list.fill(model, labels)
        self.list_panel.setVisible(self.show_list or not pictures)
        if pictures:
            self.list_panel.setFixedWidth(300)
        else:
            self.list_panel.setMinimumWidth(0)
            self.list_panel.setMaximumWidth(QWIDGETSIZE_MAX)
        self.missing.setVisible(not pictures)
        busy = tab.window.image_job is not None
        self.missing_text.setText('Downloading the mouse pictures…' if busy else
                                  'The mouse pictures aren’t downloaded, so this is the button list.'
                                  + (f' ({tab.window.images.error})' if tab.window.images.error else ''))
        self.download.setEnabled(not busy)
        self.center.setVisible(pictures)
        tab.list_toggle.setVisible(pictures and tab.subtabs.current == 'cust')
        tab.list_toggle.setText('◂ Hide list' if self.show_list else 'Button list ▸')
        hs = 'hs' if self.shifted else 'std'
        self.layer.select(hs)
        if not pictures:
            return
        index = int(self.shifted)
        current = {control: pair[index] for control, pair in labels.items()}
        self.stage.set_content(model, self.view, tab.window.images.image(model, self.view), current,
                               self.options(self.view), shifted=self.shifted, selected=tab.editing)
        underside = UNDERSIDE.get(model)
        self.underside.setVisible(self.view == 'top' and underside is not None)
        if underside:
            entry = current[underside]
            self.underside.setText(f'Underside · {NAMES[underside]}: {entry.value}')
            self.underside.setToolTip(entry.tooltip)
        for view, button in self.thumbs.items():
            image = tab.window.images.image(model, view)
            if image is not None and button.property('picture') != image.cacheKey():
                button.setIcon(QPixmap.fromImage(image))
                button.setProperty('picture', image.cacheKey())
            button.setChecked(view == self.view)
        restyle(self.pic, hs=self.shifted)
        self.hs_line.setVisible(self.shifted)
        self.hs_line.setText(hypershift_line(profile, model, tab.window.stored(model)))
        self.legend.setText(legend_html(self.shifted))

    def list_clicked(self, item, column):
        control = item.data(0, Qt.ItemDataRole.UserRole)
        if control:
            shifted = column == 2 or column == 0 and self.shifted
            self.tab.edit(control, shifted, self.list)

    def context_menu(self, control, position):
        tab = self.tab
        menu = QMenu(self)
        menu.addAction(f'Change {LAYER_NAMES[False]}…', lambda: tab.edit(control, False, self.stage))
        menu.addAction(f'Change {LAYER_NAMES[True]}…', lambda: tab.edit(control, True, self.stage))
        other = OTHER[tab.model]
        copy = menu.addAction(f'Copy to {MODEL_NAMES[other]}', lambda: tab.window.copy_control(tab.model, control, tab.profile_id()))
        copy.setEnabled(control in MODEL_CONTROLS[other])
        menu.exec(position)


class MouseTab(QWidget):
    SUBTABS = (('cust', 'Customize'), ('perf', 'Performance'), ('mem', 'Mouse memory'), ('status', 'Status'))

    def __init__(self, window, model):
        super().__init__()
        self.window, self.model = window, model
        self.user_picked = False
        self.editing = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        header = QWidget()
        header.setFixedHeight(50)
        row = QHBoxLayout(header)
        row.setContentsMargins(16, 0, 16, 0)
        row.setSpacing(14)
        row.addWidget(text('Profile:'))
        self.picker = QComboBox()
        self.picker.setMinimumContentsLength(16)
        self.picker.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.picker.currentIndexChanged.connect(self.picked)
        row.addWidget(self.picker)
        self.active = text(muted=True)
        # A long reason must not widen the window; the tooltip has the full line.
        self.active.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.active.setMinimumWidth(120)
        row.addWidget(self.active, 1)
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
        wrap = QWidget()
        wrap_layout = QVBoxLayout(wrap)
        wrap_layout.setContentsMargins(16, 0, 16, 8)
        wrap_layout.addWidget(self.banner)
        self.banner_wrap = wrap
        layout.addWidget(wrap)
        strip = QFrame()
        strip.setObjectName('subtabs')
        strip.setFixedHeight(36)
        strip_layout = QHBoxLayout(strip)
        strip_layout.setContentsMargins(16, 0, 16, 0)
        self.subtabs = Choice(self.SUBTABS)
        self.subtabs.changed.connect(self.show_sub)
        strip_layout.addWidget(self.subtabs, 0, Qt.AlignmentFlag.AlignBottom)
        strip_layout.addStretch(1)
        self.list_toggle = push('Button list ▸', lambda: self.customize.toggle_list(), small=True)
        self.list_toggle.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        strip_layout.addWidget(self.list_toggle)
        layout.addWidget(strip)
        self.pages = QStackedWidget()
        layout.addWidget(self.pages, 1)
        self.customize = CustomizePage(self)
        self.pages.addWidget(self.customize)
        self.perf_host, self.memory_host, self.checks_host = host(), host(), host()
        self.pages.addWidget(self.page(self.performance_cards()))
        self.pages.addWidget(self.page(self.memory_cards()))
        self.pages.addWidget(self.page(self.status_cards()))
        # Alt+L acts only while focus is in this tab, so each tab opens its own list.
        self.list_shortcut = QShortcut(QKeySequence('Alt+L'), self)
        self.list_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.list_shortcut.activated.connect(self.show_button_list)

    # ---- pages -------------------------------------------------------------------------------
    @staticmethod
    def page(content):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(14)
        for widget in content:
            layout.addWidget(widget)
        layout.addStretch(1)
        scroll.setWidget(inner)
        return scroll

    def performance_cards(self):
        self.dpi_card = DpiCard(self)
        frame, layout = card('Read the mouse directly', 'For when Gillete is not controlling this mouse: '
                                                        'read it, then choose Edit DPI and polling. Every change '
                                                        'is shown for review before it is written.')
        layout.addWidget(self.perf_host)
        return [self.dpi_card.frame, frame]

    def memory_cards(self):
        slots = ('The Naga V2 has one profile slot.' if self.model == MODELS[0] else
                 'The Naga V3 can hold 5 profiles. Only slot 1 is set up, and Gillete uses only that one.')
        frame, layout = card('On the mouse now', slots + ' What the mouse does on its own, when Gillete isn’t running, '
                             'is stored there.')
        layout.addWidget(self.memory_host)
        return [frame]

    def status_cards(self):
        grid = QWidget()
        layout = QGridLayout(grid)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(14)
        layout.setVerticalSpacing(14)
        connection, connection_layout = card('Connection')
        self.link_line = text()
        connection_layout.addWidget(self.link_line)
        if self.model == MODELS[1]:
            connection_layout.addWidget(text('Side plate: 12-button (the only plate Gillete supports)', muted=True, small=True))
        connection_layout.addWidget(text(CARE[self.model], muted=True, small=True, wrap=True))
        layout.addWidget(connection, 0, 0)
        control, control_layout = card('Who controls this mouse')
        self.owner = text(wrap=True)
        control_layout.addWidget(self.owner)
        buttons = QHBoxLayout()
        self.hand_back = push('Hand back to input-remapper…', self.release, small=True)
        self.take_over = push('Take it over', lambda: self.window.service.send('enable', self.model), small=True)
        buttons.addWidget(self.hand_back)
        buttons.addWidget(self.take_over)
        buttons.addStretch(1)
        control_layout.addLayout(buttons)
        control_layout.addStretch(1)
        connection_layout.addStretch(1)
        layout.addWidget(control, 0, 1)
        checks, checks_layout = card('Connection checks', 'Read-only. Useful when a mouse stops responding.')
        checks_layout.addWidget(self.checks_host)
        checks.setMinimumHeight(360)
        layout.addWidget(checks, 1, 0, 1, 2)
        return [grid]

    def release(self):
        answer = QMessageBox.question(
            self, 'Hand back this mouse',
            f'Gillete stops remapping the {MODEL_NAMES[self.model]}. Turn input-remapper back on for it if you use it.')
        if answer == QMessageBox.StandardButton.Yes:
            self.window.service.send('disable', self.model)

    def show_button_list(self):
        """Show this tab's button list, even while pictures are shown, and focus it."""
        if self.subtabs.current != 'cust':
            self.show_sub('cust')
        page = self.customize
        if self.window.images.available(self.model) and not page.show_list:
            page.toggle_list()
        if page.list.currentItem() is None and page.list.rows:
            page.list.setCurrentItem(next(iter(page.list.rows.values())))
        page.list.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def show_sub(self, key):
        self.subtabs.select(key)
        self.pages.setCurrentIndex([k for k, _ in self.SUBTABS].index(key))
        if key == 'perf':
            self.dpi_card.refresh()
        self.list_toggle.setVisible(key == 'cust' and self.window.images.available(self.model))
        self.window.place_panels(self)

    # ---- profile -----------------------------------------------------------------------------
    def profile_id(self):
        return self.picker.currentData()

    def profile(self):
        identifier = self.profile_id()
        return self.window.config.profiles.get(identifier) if identifier else None

    def load_profiles(self, selected=None):
        config = self.window.config
        selected = selected or self.profile_id() or config.pinned.get(self.model) or config.defaults[self.model]
        self.picker.blockSignals(True)
        self.picker.clear()
        for profile in config.profiles.values():
            self.picker.addItem(profile.name, profile.id)
        self.picker.setCurrentIndex(max(0, self.picker.findData(selected)))
        self.picker.blockSignals(False)

    def select_profile(self, identifier):
        index = self.picker.findData(identifier)
        if index >= 0 and index != self.picker.currentIndex():
            self.picker.setCurrentIndex(index)

    def picked(self, _index):
        self.user_picked = True
        self.refresh()

    def pin_clicked(self):
        if self.pin_link.property('action') == 'unpin':
            self.window.select_pin(self.model, None)
        else:
            self.window.select_pin(self.model, self.profile_id())

    def refresh(self):
        self.refresh_status()
        self.customize.refresh()

    def refresh_status(self):
        window = self.window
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
        self.active.setToolTip(line.text)
        profile = self.profile()
        self.pin_link.setProperty('action', line.link)
        self.pin_link.setVisible(line.link is not None)
        self.pin_link.setText('Back to automatic' if line.link == 'unpin' else
                              f'Use {profile.name if profile else ""} on this mouse now')
        link = window.connection(self.model)
        self.connection.setText(link)
        self.link_line.setText(link)
        summary = window.mouse_state(self.model)
        banner, level = self.banner_message(summary, link)
        self.banner_wrap.setVisible(bool(banner))
        self.banner_text.setText(banner)
        restyle(self.banner, info=level == 'info', error=level == 'error')
        state = status['devices'][self.model] if status else None
        controlled = bool(state and (state.get('requested') or state.get('active')))
        self.owner.setText('Background service isn’t reachable. Start it in Settings.' if state is None else
                           'Gillete' if summary.level == 'active' else
                           'Not Gillete right now · ' + summary.headline)
        self.owner.setToolTip(summary.detail)
        self.hand_back.setVisible(state is not None and controlled)
        self.take_over.setVisible(state is not None and not controlled)
        self.dpi_card.status_changed(self.subtabs.current == 'perf' and self.isVisible())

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
    def edit(self, control, shifted, anchor=None):
        if self.profile_id() is None:
            return
        self.editing = control
        self.customize.stage.selected = control
        self.customize.stage.update()
        try:
            self.window.edit_control(self.model, control, shifted, self.profile_id(), anchor=self.anchor_rect(control, anchor))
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
        if control in MODEL_CONTROLS[self.model] and self.window.images.available(self.model):
            self.customize.view = 'top' if control in UNDERSIDE.values() else view_of(self.model, control)
        self.customize.set_layer(shifted)

