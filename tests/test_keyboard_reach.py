"""Everything on a page or dialog can be reached, and left again, with Tab alone, and the focus can be seen on it."""

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QPoint, Qt, QTimer
from PySide6.QtGui import QAccessible, QColor, QImage, QKeyEvent, QRegion
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QAbstractItemView, QAbstractSpinBox, QApplication, QCheckBox, QComboBox, QLineEdit,
                               QPushButton, QScrollArea, QWidget)

from gillete.devices import Device
from gillete.gui import MainWindow
from gillete.gui_a_style import sheet, SURFACE
from gillete.gui_action_dialog import ActionDialog
from gillete.gui_hardware import SavePreview
from gillete.gui_settings import SettingsDialog
from gillete.gui_standalone import StandaloneDialog
from gillete.gui_widgets import ScrollArea, Table
from gillete.model import Action, Layers, MODELS, Profile, sequence
from gillete.profiles import ProfileStore
from gui_helpers import close, config_with, dialogs, everyday, open_window, RULES, status
from mouse_helpers import snapshot
from narrowing import present

V2, V3 = MODELS
CONTROLS = (QPushButton, QComboBox, QCheckBox, QLineEdit, QAbstractSpinBox, QAbstractItemView)


def walk(start, key, look=None):
    """The widgets the focus visits from start until it comes round again. look(widget) sees each with and without it."""
    visited, unseen = [], []
    start.setFocus()
    for _ in range(300):
        focus = present(QApplication.focusWidget())
        if focus in visited:
            assert not unseen, f'The focus cannot be seen on {unseen}'
            return visited
        visited.append(focus)
        focused = look and look(focus)
        QTest.keyClick(focus, key)
        if look and strongest_change(focused, look(focus)) < 3:
            unseen.append(f'{type(focus).__name__} {focus.accessibleName() or focus.property("text")!r}')
    raise AssertionError('Tab never comes round')


def picture(widget):
    """The widget as it looks on a card. Of a page only the edge: what is on the page can have the focus as well."""
    image = QImage(widget.size(), QImage.Format.Format_RGB32)
    image.fill(QColor(SURFACE))
    widget.render(image, QPoint(), QRegion(widget.rect()), QWidget.RenderFlag.DrawChildren)
    if isinstance(widget, QScrollArea):
        image = image.copy(0, 0, 2, image.height())
    return image


def luminance(color):
    red, green, blue = (value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4
                        for value in (color.redF(), color.greenF(), color.blueF()))
    return .2126 * red + .7152 * green + .0722 * blue


def strongest_change(before, after):
    """The highest contrast between two pictures of the same place, over at least ten pixels."""
    assert before.size() == after.size()
    ratios = {}
    changes = []
    for y in range(before.height()):
        for x in range(before.width()):
            pair = before.pixel(x, y), after.pixel(x, y)
            if pair[0] != pair[1]:
                if pair not in ratios:
                    low, high = sorted(luminance(QColor(value)) for value in pair)
                    ratios[pair] = (high + .05) / (low + .05)
                changes.append(ratios[pair])
    return sorted(changes, reverse=True)[9] if len(changes) >= 10 else 1


def usable(root):
    """What someone with a mouse could use here. Buttons that act as one choice share a Tab stop."""
    for widget in root.findChildren(QWidget):
        inner = isinstance(widget.parentWidget(), (QAbstractSpinBox, QComboBox))
        grouped = isinstance(widget, QPushButton) and widget.isCheckable()
        if (isinstance(widget, CONTROLS) and widget.isVisibleTo(root) and widget.isEnabled() and not inner and not grouped
                and widget.focusPolicy() & Qt.FocusPolicy.TabFocus):
            yield widget


def check(root, start=None):
    window = QWidget.window(root)  # The pages of the default window have their own `window`.
    window.show()
    window.activateWindow()
    QApplication.processEvents()
    wanted = list(usable(root))
    assert wanted
    for key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
        visited = walk(start or wanted[0], key, picture if key == Qt.Key.Key_Tab else None)
        missed = [f'{type(widget).__name__} {widget.accessibleName() or widget.property("text")!r}'
                  for widget in wanted if widget not in visited]
        assert not missed, f'{key.name} never reaches {missed}'
    nameless = [type(widget).__name__ for widget in visited if not spoken_name(widget)]
    assert not nameless, f'A screen reader has no name for {nameless}'
    return visited


def spoken_name(widget):
    return QAccessible.queryAccessibleInterface(widget).text(QAccessible.Text.Name)


def test_the_profiles_page_with_rules(app, isolated):
    window, _, _ = open_window(isolated, config_with(everyday(), rules=RULES))
    try:
        window.show_tab('profiles')
        page = window.profiles_page
        check(page, page.search)
        # The boxes in the rows follow the table, row by row, not the end of the page.
        order = walk(page.rules, Qt.Key.Key_Tab)
        assert order[:5] == [page.rules, *(page.rules.cellWidget(row, column) for row in range(2) for column in (4, 6))]
    finally:
        close(window)


def test_the_macros_page(app, isolated):
    profile = everyday()
    profile.overrides[V2].normal['side_3'] = sequence(('KEY_A',), ('KEY_B',))
    window, _, _ = open_window(isolated, config_with(profile))
    try:
        window.show_tab('macros')
        assert window.macros_page.table.rowCount()
        check(window.macros_page, window.macros_page.mouse)
    finally:
        close(window)


@pytest.mark.parametrize('tab', range(6))
def test_each_tab_of_the_classic_window(app, isolated, tab):
    store = ProfileStore(isolated / 'classic.json')
    store.save(config_with(everyday(), rules=RULES), expected_revision=0)
    window = MainWindow(store)
    window.service.timer.stop()
    assert window.tabs.count() == 6
    try:
        window.service.last = status()
        window.service.status(status())
        window.tabs.setCurrentIndex(tab)
        check(window)
    finally:
        close(window)


@pytest.mark.parametrize('page', ['cust', 'perf', 'mem', 'status'])
def test_each_page_of_a_mouse(app, isolated, page):
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        window.show_tab(V3)
        mouse = window.mice[V3]
        mouse.show_sub(page)
        window.service.last = status()
        window.service_status(status())
        mouse.power_card.received({'product': 0xE8, 'idle_sleep_seconds': 300, 'low_power_percent': 20,
                                   'smart_illumination': {'mode': 'off', 'enabled': True}})
        mouse.extras_card.received({'product': 0xE8, 'smart_tracking': True, 'scroll_acceleration': False})
        check(mouse)
    finally:
        close(window)


def test_the_settings_page(app, isolated):
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        window.show_tab('settings')
        check(window.pages.currentWidget())
    finally:
        close(window)


def test_the_bar_at_the_top_and_a_message_with_undo(app, isolated):
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        window.service.last = status()
        window.service_status(status())
        window.say('Changed', undo=lambda: None)
        assert window.toast.undo in check(window)
    finally:
        close(window)


def test_the_current_cell_stands_out_from_its_row(app, isolated):
    """The arrows move between cells and Enter edits the current one, so it has to be clear which that is."""
    window, _, _ = open_window(isolated, config_with(everyday(), rules=RULES))
    try:
        window.show_tab('profiles')
        window.show()
        window.activateWindow()
        rules = window.profiles_page.rules
        rules.setFocus()
        rules.setCurrentCell(0, 1)
        app.processEvents()
        cell = rules.visualItemRect(rules.item(0, 1))
        current = rules.viewport().grab(cell).toImage()
        QTest.keyClick(rules, Qt.Key.Key_Right)
        assert rules.currentRow() == 0 and rules.currentColumn() == 2
        assert strongest_change(current, rules.viewport().grab(cell).toImage()) >= 3
    finally:
        close(window)


def test_a_page_is_a_tab_stop_only_while_it_scrolls(app):
    content = QWidget()
    content.setMinimumHeight(400)
    page = ScrollArea(content, 'Long page')
    try:
        page.resize(300, 200)
        page.show()
        app.processEvents()
        assert page.focusPolicy() & Qt.FocusPolicy.TabFocus
        assert QAccessible.queryAccessibleInterface(page).text(QAccessible.Text.Name) == 'Long page'
        page.resize(300, 600)
        app.processEvents()
        assert not page.focusPolicy() & Qt.FocusPolicy.TabFocus
    finally:
        shiboken6.delete(page)


ACTIONS = {'keys': Action('keys', keys=('KEY_A',)), 'program': Action('launch', argv=('/usr/bin/true',)),
           'application': Action('launch', desktop_id='x.desktop'),
           'website': Action('launch', argv=('xdg-open', 'https://a.example')),
           'turbo': Action('turbo', keys=('KEY_A',), playback='held'), 'scroll': Action('scroll', value=1, playback='held'),
           'clutch': Action('dpi', target='clutch', value=50), 'wheel': Action('device', target='wheel_mode_cycle'),
           'profile': Action('profile', target='work')}


def more_dialogs(directory):
    """The reviews and the rest, which show what a mouse or a file holds."""
    from gillete.gui_launch import InstalledApplicationPicker
    from gillete.gui_native_library import NativeLibraryReview
    from gillete.gui_native_profile import NativeProfileReview
    from gillete.gui_persistence import PersistenceDialog
    from gillete.gui_profile_from_mouse import MouseProfileReview
    from gillete.gui_recording import RecordingDialog
    from gillete.gui_settings import SettingsPreview
    from gillete.profile_from_mouse import MouseProfileDraft
    from gillete.settings import SettingsDraft, plan
    from gui_helpers import settings_snapshot
    from macro_helpers import library
    from macro_helpers import fixture
    settings = settings_snapshot()
    return {'save to the mouse': lambda: SavePreview(snapshot(V3), everyday(), None),
            'profile from the mouse': lambda: MouseProfileReview(MouseProfileDraft(snapshot(V3)), 'made', 'Made'),
            'mouse settings': lambda: SettingsDialog(settings),
            'mouse settings review': lambda: SettingsPreview(settings, plan(settings, SettingsDraft(dpi=(900, 900)))),
            'restart check': lambda: PersistenceDialog(Device(V3, 'Naga V3 Pro', '2.4 GHz', 0xE8, '1-1', 'serial'),
                                                       directory / 'save.json', directory / 'check'),
            'recording': RecordingDialog,
            'installed application': InstalledApplicationPicker,
            'native profile': lambda: NativeProfileReview(fixture()[1], allow_save=True),
            'native library': lambda: NativeLibraryReview(library(directory)[1])}


def reach(dialog):
    dialog.setStyleSheet(sheet())  # In the editor it comes from the window.
    try:
        check(dialog)
    finally:
        dialog.close()
        shiboken6.delete(dialog)


@pytest.mark.parametrize('name', sorted(dialogs()))
def test_a_dialog_with_a_table(app, name):
    dialog = dialogs()[name]()
    assert dialog.findChildren(Table)
    reach(dialog)


@pytest.mark.parametrize('name', ['save to the mouse', 'profile from the mouse', 'mouse settings', 'mouse settings review',
                                  'restart check', 'recording', 'installed application', 'native profile', 'native library'])
def test_a_dialog_about_a_mouse_or_a_file(app, tmp_path, name):
    reach(more_dialogs(tmp_path)[name]())


@pytest.mark.parametrize('name', sorted(ACTIONS))
def test_the_action_editor(app, name):
    reach(ActionDialog(ACTIONS[name], {'work': Profile('work', 'Writing')}, model=V3, control='side_1'))


LAUNCH = Action('launch', argv=('/usr/bin/true',))
ENTER = {'program': (LAUNCH, 'argv'), 'website': (Action('launch', argv=('xdg-open', 'https://a.example')), 'url'),
         'keys': (Action('keys', keys=('KEY_A',)), 'keys'), 'macro': (sequence(('KEY_A',)), 'playback'),
         'clutch': (Action('dpi', target='clutch', value=50), 'clutch_percent')}


@pytest.mark.parametrize('name', sorted(ENTER))
def test_enter_in_the_action_editor_saves_and_on_a_button_presses_that_button(app, name):
    action, field = ENTER[name]
    dialog = ActionDialog(action, {}, model=V2, control='side_1')
    try:
        dialog.show()
        dialog.activateWindow()
        app.processEvents()

        def default():
            return [button.text() for button in dialog.findChildren(QPushButton) if button.isDefault()]
        others = [button for button in dialog.findChildren(QPushButton) if button.isVisible() and button.isEnabled()]
        assert len(others) >= 2
        for button in others:
            button.setFocus()
            assert default() == [button.text()]
        getattr(dialog, field).setFocus()
        assert default() == ['Save']
        if field == 'argv':  # A file chooser opened here before.
            dialog.argv.setText('/usr/bin/false')
        QTest.keyClick(getattr(dialog, field), Qt.Key.Key_Return)
        assert dialog.result() == dialog.DialogCode.Accepted and dialog.action.kind == action.kind
        if field == 'argv':
            assert dialog.action.argv == ('/usr/bin/false',)
    finally:
        dialog.close()
        shiboken6.delete(dialog)


def test_a_captured_enter_that_is_held_down_neither_captures_again_nor_saves(app):
    dialog = ActionDialog(Action('keys', keys=('KEY_A',)), {}, model=V2, control='side_1')
    try:
        dialog.show()
        dialog.activateWindow()
        button = dialog.capture_button
        button.setFocus()
        QTest.keyClick(button, Qt.Key.Key_Return)
        assert button.isChecked()
        QTest.keyPress(button, Qt.Key.Key_Return)
        assert dialog.keys.text() == 'Enter' and not button.isChecked()
        for _ in range(3):
            QApplication.sendEvent(button, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return,
                                                     Qt.KeyboardModifier.NoModifier, '\r', True))
        assert not button.isChecked() and dialog.isVisible() and dialog.keys.text() == 'Enter'
    finally:
        dialog.close()
        shiboken6.delete(dialog)


def test_enter_in_the_dpi_dialog_goes_on_to_the_review(app):
    dialog = SettingsDialog(snapshot(V3))
    try:
        dialog.show()
        dialog.activateWindow()
        app.processEvents()
        dialog.count.setFocus()
        assert [button for button in dialog.findChildren(QPushButton) if button.isDefault()] == [dialog.review]
    finally:
        dialog.close()
        shiboken6.delete(dialog)


def test_enter_in_a_review_that_can_write_to_the_mouse_cancels(app, tmp_path):
    from gillete.gui_native_library import NativeLibraryReview
    from gillete.gui_native_profile import NativeProfileReview
    from macro_helpers import library
    from macro_helpers import fixture
    profile = everyday()
    profile.standalone[V2] = Layers(normal={'side_1': Action('keys', keys=('KEY_F24',))})
    reviews = [(SavePreview(snapshot(V2), profile, None), 'save_button'),
               (NativeProfileReview(fixture()[1], allow_save=True), 'save_button'),
               (NativeLibraryReview(library(tmp_path)[1]), 'delete_button')]
    for dialog, writes in reviews:
        try:
            dialog.show()
            dialog.activateWindow()
            app.processEvents()
            default, = [button for button in dialog.findChildren(QPushButton) if button.isDefault()]
            assert default.text() in ('Cancel', 'Close') and default is not getattr(dialog, writes)
            QTest.keyClick(dialog, Qt.Key.Key_Return)
            assert dialog.result() == dialog.DialogCode.Rejected and not dialog.isVisible()
        finally:
            dialog.close()
            shiboken6.delete(dialog)


def test_enter_in_a_table_edits_that_row_and_never_presses_the_dialogs_default_button(app):
    dialog = StandaloneDialog(everyday(), V2)
    opened, pressed = [], []

    def close_editor():
        editor = QApplication.activeModalWidget()
        assert isinstance(editor, ActionDialog)
        opened.append(editor.control)
        editor.reject()
    try:
        dialog.show()
        dialog.activateWindow()
        for button in dialog.findChildren(QPushButton):
            button.clicked.connect(lambda _checked=False, button=button: pressed.append(button.text()))
        dialog.table.setCurrentCell(4, 0)
        QTimer.singleShot(0, close_editor)
        QTest.keyClick(dialog.table, Qt.Key.Key_Return)
        assert opened == [dialog.rows[4][0]] and not pressed and dialog.isVisible()
    finally:
        dialog.close()
        shiboken6.delete(dialog)
