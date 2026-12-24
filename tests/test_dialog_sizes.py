"""Dialogs open large enough for what is in them, at any font size.

Qt gives a dialog room for one line of each text that wraps. The other lines then
take theirs from the fields, which end up too low to read.
"""

from types import SimpleNamespace

import pytest

pytest.importorskip('PySide6')
from PySide6.QtCore import QRect
from PySide6.QtGui import QFont, QScreen
from PySide6.QtWidgets import (QAbstractButton, QAbstractSpinBox, QApplication, QComboBox, QDialog, QDialogButtonBox, QLabel,
                               QLineEdit, QStyle, QStyleOptionComboBox, QWidget)
import shiboken6

from gillete.gui import MainWindow
from gillete.gui_a_style import sheet
from gillete.gui_recording import RecordingDialog
from gillete.gui_settings import SettingsDialog
from gillete.gui_widgets import ScrollArea, Table, run_dialog
from gillete.model import MODELS, Action, open_url
from gillete.profiles import MAX_PRIORITY, ProfileStore, Rule
from gui_helpers import close, config_with, dialogs, everyday, open_window


V2, V3 = MODELS
SCREEN = QRect(0, 0, 1920, 1080)
FIELDS = QLineEdit, QComboBox, QAbstractSpinBox, QAbstractButton


@pytest.fixture(params=[10, 13, 20])
def font(app, request, monkeypatch):
    monkeypatch.setattr(QScreen, 'availableGeometry', lambda _screen: SCREEN)
    usual = app.font()
    larger = QFont(usual)
    larger.setPointSize(request.param)
    app.setFont(larger)
    yield request.param
    app.setFont(usual)


def in_a_table(widget):
    while (widget := widget.parentWidget()) is not None:
        if isinstance(widget, Table):
            return True
    return False


def cut_off(dialog):
    """What is lower than its text, or narrower than a button's."""
    found = []
    for widget in dialog.findChildren(QWidget):
        if not widget.isVisible() or in_a_table(widget):
            continue
        need = widget.minimumSizeHint()
        if isinstance(widget, QLabel) and widget.text():
            high = widget.heightForWidth(widget.width()) if widget.wordWrap() else need.height()
        elif isinstance(widget, FIELDS) and not isinstance(widget.parentWidget(), (QAbstractSpinBox, QComboBox)):
            high = widget.minimumHeight() or need.height()  # The style sheet sets the first for some.
        else:
            continue
        if widget.height() < high or isinstance(widget, QAbstractButton) and widget.width() < need.width():
            text = widget.accessibleName() or widget.property('text')
            found.append(f'{type(widget).__name__} {text!r}: {widget.width()}x{widget.height()}, needs {need.width()}x{high}')
    return found


def check(dialog):
    dialog.show()
    for _ in range(4):
        QApplication.processEvents()
    assert not cut_off(dialog)
    assert dialog.width() <= SCREEN.width() and dialog.height() <= SCREEN.height()
    for buttons in dialog.findChildren(QDialogButtonBox):  # Never below the end of a page that scrolls.
        assert QRect(buttons.mapTo(dialog, buttons.rect().topLeft()), buttons.size()).bottom() <= dialog.height()
    for page in dialog.findChildren(ScrollArea):
        assert page.viewport().height() >= 150


@pytest.fixture
def opened(monkeypatch):
    """Dialogs show up here instead of waiting for someone to close them."""
    seen = []

    def shown(dialog):
        seen.append(dialog.windowTitle())
        check(dialog)
        dialog.hide()
        return QDialog.DialogCode.Rejected
    monkeypatch.setattr(QDialog, 'exec', shown)
    return seen


def assignments():
    profile = everyday()
    profile.overrides[V2].normal.update(side_4=open_url('https://example.org/'), side_5=Action('dpi', target='clutch', value=25))
    return config_with(profile)


@pytest.mark.parametrize('anchor', [None, QRect(300, 300, 80, 24)])
def test_editing_a_button_in_the_default_window(font, isolated, opened, anchor):
    window, _, _ = open_window(isolated, assignments())
    try:
        for control in ('side_1', 'side_2', 'side_3', 'side_4', 'side_5'):
            window.edit_control(V2, control, False, 'default', anchor)
        assert len(opened) == 5
    finally:
        close(window)


def test_editing_a_button_in_the_classic_window(font, isolated, opened):
    store = ProfileStore(isolated / 'classic.json')
    store.save(assignments(), expected_revision=0)
    window = MainWindow(store)
    window.service.timer.stop()
    try:
        for control in ('side_1', 'side_2', 'side_3', 'side_4', 'side_5'):
            window.edit_selected_control(control, False)
        assert len(opened) == 5
    finally:
        close(window)


def settings():
    snapshot = SimpleNamespace(model=V2, product=0xB4, settings={
        'dpi': '01070807080000', 'polling': '01', 'stages': '0101020104b004b0000203200320' + '00' * 24})
    return SettingsDialog(snapshot)


@pytest.mark.parametrize('name', [*sorted(dialogs()), 'recording', 'settings'])
def test_every_other_dialog(font, name):
    dialog = {**dialogs(), 'recording': RecordingDialog, 'settings': settings}[name]()
    dialog.setStyleSheet(sheet())
    dialog.exec = lambda: check(dialog)
    run_dialog(dialog)


def test_a_dialog_grows_for_a_message_and_for_another_choice(font, isolated):
    dialog = dialogs()['macro steps']()
    dialog.setStyleSheet(sheet())
    try:
        dialog.kind.setCurrentIndex(dialog.kind.findData('dpi'))
        check(dialog)
        dialog.dpi_direction.setCurrentIndex(dialog.dpi_direction.findData('clutch'))
        check(dialog)
        before = dialog.height()
        dialog.error.show_message('Not saved: ' + 'the profile was changed elsewhere in the meantime. ' * 5)
        check(dialog)
        assert dialog.height() > before
    finally:
        shiboken6.delete(dialog)


def test_the_button_list_is_as_wide_as_its_text_needs(app, isolated, font):
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        window.resize(1280, 800)
        window.show()
        page = window.mice[V3].customize
        window.show_tab(V3)
        page.toggle_list()
        app.processEvents()
        listing, cut = page.list, set()
        for item in listing.rows.values():
            for column in range(3):
                if listing.sizeHintForIndex(listing.indexFromItem(item, column)).width() > listing.columnWidth(column):
                    cut.add(item.text(column))
        assert 'Mouse setting' in {item.text(1) for item in listing.rows.values()}
        if font < 20:  # There it gets half the page, and what is cut has a tooltip.
            assert not cut and not listing.horizontalScrollBar().isVisible()
        else:
            assert cut <= {'Mouse setting'}
        assert page.list_panel.width() <= page.width() // 2 + 1
    finally:
        close(window)


def test_the_columns_of_the_rule_table_are_as_wide_as_their_text_needs(font, editor):  # The font first.
    """“Naga V2” and “Naga V3” both read “Naga V” in a list that was too narrow."""
    window, rules = editor.window, editor.actions.rules
    for model in MODELS:
        editor.actions.add_rule(Rule('default', app_class='firefox', model=model, priority=-MAX_PRIORITY))
    window.resize(1280, 800)
    window.show()
    if editor.classic:
        window.tabs.setCurrentIndex(1)
    else:
        window.show_tab('profiles')
    QApplication.processEvents()
    header = rules.horizontalHeader()
    for column in (4, 5, 6):
        assert header.sectionSizeFromContents(column).width() <= rules.columnWidth(column), rules.COLUMNS[column]
    mouse, option = rules.cellWidget(0, 4), QStyleOptionComboBox()
    mouse.initStyleOption(option)
    room = mouse.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxEditField, mouse)
    assert all(mouse.fontMetrics().horizontalAdvance(mouse.itemText(row)) <= room.width() for row in range(mouse.count()))
    assert rules.sizeHintForIndex(rules.model().index(0, 5)).width() <= rules.columnWidth(5)
    rules.load([])  # Nothing unsaved is left for the end of the test.


def test_the_picture_of_a_narrow_window_can_be_scrolled_to_its_right_side(app, isolated):
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        window.resize(680, 520)
        window.show()
        window.show_tab(V3)
        page = window.mice[V3].customize
        page.toggle_list()
        app.processEvents()
        bar = page.center.horizontalScrollBar()
        assert bar.isVisible() and bar.maximum() > 0
        page.toggle_list()
        window.resize(1280, 800)
        app.processEvents()
        assert bar.maximum() == 0
    finally:
        close(window)


def test_the_top_bar_is_as_high_as_its_buttons(app, isolated, font):
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        window.resize(1400, 800)
        window.show()
        app.processEvents()
        for shown in (*window.tabs.buttons.values(), window.stop_button, window.help_button):
            assert shown.height() >= shown.sizeHint().height(), shown.text()
        assert window.tabs.parentWidget().height() == 54 or font > 13
    finally:
        close(window)
