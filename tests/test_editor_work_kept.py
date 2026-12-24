"""What the editor owes somebody at work in it: nothing entered is lost without a question, the keyboard
focus stays where it was, and how an operation went is said aloud too."""
import asyncio
from dataclasses import replace
from pathlib import Path
import re
import threading
from types import SimpleNamespace
from typing import Any

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QAccessible, QContextMenuEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (QAbstractButton, QAbstractSpinBox, QApplication, QComboBox, QDialogButtonBox, QFileDialog,
                               QInputDialog, QLabel, QMenu, QMessageBox, QPushButton, QWidget)

from gillete import (gui, gui_a_dpi, gui_a_mouse, gui_a_settings_card, gui_a_settings_page, gui_a_tuning, gui_editor_window, gui_hardware,
                     gui_macro_steps, gui_persistence, gui_service, gui_tray, gui_widgets)
from gillete.control_client import ChangeSaved, ChangeUnknown
from gillete.devices import Device
from gillete.focus import Window
from gillete.gui_action_dialog import ActionDialog
from gillete.gui_applications import ApplicationPicker
from gillete.gui_presets import KeyCaptureButton
from gillete.gui_profile_from_mouse import MouseProfileReview
from gillete.gui_rule_preview import RulePreviewDialog
from gillete.gui_settings import SettingsDialog
from gillete.gui_standalone import StandaloneDialog
from gillete.gui_widgets import SavingComboBox, plain
from gillete.gui_service import ServicePanel
from gillete.macro_library import MacroLibrary
from gillete.mapping_view import MODEL_NAMES
from gillete.model import Action, Layers, MODELS, Profile, Step, sequence
from gillete.profile_from_mouse import MouseProfileDraft
from gillete.profile_selection import Selection
from gillete.profiles import Configuration, ProfileStore, Rule
from gillete.protocol import DeviceUnavailable
from gillete.settings import SettingsDraft
from gillete.shortcuts import describe
from gui_helpers import (answer_rules_question, classic_window, close, config_with, edit_elsewhere, everyday, lock_out,
                         open_window, settings_snapshot, status, wait_for)
from mouse_helpers import snapshot
from narrowing import present

V2, V3 = MODELS
POWER = {'product': 0xE8, 'idle_sleep_seconds': 300, 'low_power_percent': 20}
DPI: dict[str, Any] = {'product': 0xE8, 'dpi': [800, 800], 'stages': {'active': 1, 'values': [[800, 800], [1600, 1600]]},
                       'polling': 1000, 'settings': {}, 'keep_dpi': True, 'saved_dpi': None}


@pytest.fixture
def window(app, isolated):
    """The default window with both mice awake, on the V3's Performance page."""
    window, _, _ = open_window(isolated, config_with(everyday(), Profile('work', 'Writing')))
    window.show()
    window.activateWindow()
    window.mice[V3].show_sub('perf')
    window.show_tab(V3)
    tell(window, status())
    assert wait_for(lambda: window.mice[V3].dpi_card.job is None)  # It reads the mouse by itself; nobody answers here.
    yield window
    close(window)


@pytest.fixture
def heard(monkeypatch):
    """What a screen reader is asked to say."""
    said, real = [], QAccessible.updateAccessibility

    def update(event):
        if event.type() == QAccessible.Event.Announcement:
            said.append(event.message())
        real(event)
    monkeypatch.setattr(QAccessible, 'updateAccessibility', update)
    return said


def tell(window, state):
    window.service.last = state
    window.service_status(state)


def nap(window, model):
    """The mouse falls asleep and wakes up again."""
    asleep = status()
    asleep['devices'][model]['sleeping'] = True
    tell(window, asleep)
    tell(window, status())


def answer(monkeypatch, module, name, reply):
    """Answer what a card asks the service; reply(command) may raise."""
    async def request(command, *_args, **_options):
        await asyncio.sleep(0)
        return reply(command)
    monkeypatch.setattr(module, name, request)


def refuse(_command):
    raise RuntimeError('The mouse did not answer')


def in_the_dialog(act):
    """Run act(dialog) as soon as a dialog is open."""
    QTimer.singleShot(0, lambda: act(QApplication.activeModalWidget()))


def open_action(editor):
    """Open the action dialog of Side 1, as a click on it does."""
    if editor.classic:
        editor.window.edit_selected_control('side_1', False)
    else:
        editor.window.edit_control(V2, 'side_1', False, 'default')


# ---- nothing entered is lost ----------------------------------------------------------------------

def type_in_rule(editor, app, text):
    """Type in the first rule's App class cell and leave the cell open."""
    window, rules = editor.window, editor.actions.rules
    edit_elsewhere(editor.store, lambda config: config.rules.append(Rule('default', app_class='firefox')))
    window.reload_from_disk()
    window.show()
    window.activateWindow()
    if editor.classic:
        window.tabs.setCurrentIndex(1)
    else:
        window.show_tab('profiles')
    rules.setCurrentCell(0, 1)
    rules.editItem(rules.item(0, 1))
    app.processEvents()
    cell = rules.indexWidget(rules.currentIndex())
    cell.selectAll()
    QTest.keyClicks(cell, text)
    return cell


def test_a_cell_that_is_still_open_is_saved_with_the_rules(editor, app):
    cell = type_in_rule(editor, app, 'kitty')
    if editor.classic:
        editor.window.save_rules()
    else:
        QTest.keyClick(cell, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
    assert [rule.app_class for rule in editor.store.read().rules] == ['kitty']


@pytest.mark.parametrize('elsewhere', [False, True])
def test_a_pin_from_the_tray_does_not_close_the_cell_being_typed_in(editor, app, elsewhere):
    cell = type_in_rule(editor, app, 'kity')
    QTest.keyClick(cell, Qt.Key.Key_Left)
    QTest.keyClick(cell, Qt.Key.Key_Left)
    if elsewhere:
        edit_elsewhere(editor.store, lambda config: config.pinned.update({V2: 'default'}))
    editor.window.service_command_finished('pin', Selection(V2, 'default', status()))
    app.processEvents()
    assert editor.actions.rules.cell_editor() is cell and cell.hasFocus() and cell.text() == 'kity'
    QTest.keyClicks(cell, 't')  # Where the caret was.
    QTest.keyClick(cell, Qt.Key.Key_Return)
    app.processEvents()
    assert editor.actions.rules.text(0, 1) == 'kitty'
    editor.actions.save_rules()
    assert [rule.app_class for rule in editor.store.read().rules] == ['kitty']


def test_what_is_being_typed_counts_as_a_change_when_the_rules_changed_elsewhere(editor, app, monkeypatch):
    asked = answer_rules_question(monkeypatch, 'Replace')
    type_in_rule(editor, app, 'kitty')
    edit_elsewhere(editor.store, lambda config: config.rules.append(Rule('work', app_class='elsewhere')))
    editor.window.reload_from_disk()
    assert len(asked) == 1 and [rule.app_class for rule in editor.store.read().rules] == ['kitty']


def test_a_cell_that_is_still_open_counts_as_unsaved_when_quitting(editor, app, monkeypatch):
    type_in_rule(editor, app, 'kitty')
    asked = []
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: asked.append(args[1]) or QMessageBox.StandardButton.Cancel)
    assert not editor.window.confirm_quit() and asked == ['Save rule changes?']
    editor.actions.rules.load(editor.store.read().rules)


def test_quitting_waits_for_an_open_dialog(editor, app, monkeypatch):
    window, told, quits = editor.window, [], []
    monkeypatch.setattr(QMessageBox, 'information', lambda _parent, title, *_args: told.append(title))
    monkeypatch.setattr(QCoreApplication, 'quit', lambda *_args: quits.append(1))
    window.show()

    def quit_from_the_tray(dialog):
        window.request_quit()
        assert dialog.isVisible()
        dialog.reject()
    in_the_dialog(quit_from_the_tray)
    open_action(editor)
    assert told == ['Finish this first'] and quits == []


def test_a_closed_dialog_does_not_stay_in_memory(editor, app):
    editor.window.show()
    for _ in range(3):
        in_the_dialog(lambda dialog: dialog.reject())
        open_action(editor)
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert editor.window.findChildren(ActionDialog) == []


def test_a_profile_from_the_mouse_that_cannot_be_saved_stays_in_its_dialog(editor, monkeypatch):
    let_through, notes = lock_out(editor.store, monkeypatch), []

    def fill_in(review):
        review.name.setText('My careful name')
        review.accept()
        notes.append(review.note.text())
        let_through()
        review.accept()
        return review.result()
    monkeypatch.setattr(gui_editor_window.MouseProfileReview, 'exec', fill_in)
    editor.window.create_profile_from_mouse(snapshot(V3))
    assert notes == ['Profiles are being saved by another program; try again']
    assert 'My careful name' in [profile.name for profile in editor.store.read().profiles.values()]


def test_edited_power_settings_outlive_a_nap_until_they_are_applied_or_read_again(window, heard):
    card = window.mice[V3].power_card
    card.received(POWER)
    card.sleep_min.setValue(9)
    card.chroma_effect.setCurrentIndex(card.chroma_effect.findData('static'))
    card.chroma_color.setText('#123456')
    nap(window, V3)
    assert card.view is None and window.unsaved() == ['power settings of the Naga V3 Pro']
    heard.clear()
    card.received({**POWER, 'low_power_percent': 35})
    assert (card.sleep_min.value(), card.low_power.value()) == (9, 35)  # Theirs, and what the mouse has now.
    assert card.changes() == {'idle_sleep_seconds': 540, 'chroma_effect': 'static', 'chroma_color': '#123456'}
    assert 'not applied yet' in card.message.text() and card.message.text() in heard[-1]
    card.received(POWER)
    assert card.sleep_min.value() == 5 and card.changes() == {} and window.unsaved() == [] and card.message.text() == ''


def test_profile_tuning_that_was_not_saved_is_there_again_for_its_profile(window):
    tuning = window.mice[V3].power_card.tuning
    tuning.sensitivity.setValue(60)
    tuning.profile_picker.setCurrentIndex(tuning.profile_picker.findData('work'))
    assert tuning.sensitivity.value() == 100 and window.unsaved() == ['profile tuning of the Naga V3 Pro']
    tuning.profile_picker.setCurrentIndex(tuning.profile_picker.findData('default'))
    assert tuning.sensitivity.value() == 60 and not tuning.drafts
    tuning.sensitivity.setValue(100)
    assert window.unsaved() == []


def test_quitting_names_every_section_that_is_not_saved(window, monkeypatch):
    asked = []
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: asked.append(args[2]) or QMessageBox.StandardButton.Cancel)
    window.startup.stop_key.setCurrentText('F9')
    window.mice[V2].extras_card.received({'product': 0xB4, 'smart_tracking': True})
    window.mice[V2].extras_card.smart_tracking.setChecked(False)
    assert not window.confirm_quit()
    window.tray = None
    window.show()
    window.close()  # Without a tray this quits.
    assert window.isVisible()
    assert asked == ['Quit and discard these changes?\n\n• Emergency shortcut\n• Sensor settings of the Naga V2 HyperSpeed'] * 2
    monkeypatch.setattr(QMessageBox, 'question', lambda *_args: QMessageBox.StandardButton.Discard)
    assert window.confirm_quit()


@pytest.mark.parametrize('linked', [True, False])
def test_the_stages_dialog_starts_from_what_could_not_be_saved(app, linked):
    draft = SettingsDraft(dpi=(1200, 1200), stages=((400, 400), (900, 900 if linked else 950), (3000, 3000)), active=2, polling=500)
    read = settings_snapshot()
    dialog = SettingsDialog(read, draft=draft)
    try:
        assert dialog.collect() == draft and dialog.link_axes.isChecked() is linked
        assert dialog.review.isEnabled() and SettingsDialog(read).collect() != draft
    finally:
        dialog.deleteLater()


def test_a_refused_settings_save_from_the_memory_page_is_offered_again(app, monkeypatch):
    draft, offered = SettingsDraft(polling=500), []

    class Dialog:
        def __init__(self, _snapshot, _parent, *, draft):
            offered.append(draft)
            self.draft = draft_entered

        def exec(self):
            return gui_hardware.QDialog.DialogCode.Accepted

        def deleteLater(self): pass
    draft_entered = draft
    outcomes = [OSError('No such device'), None]

    def write(*_args):
        if (error := outcomes.pop(0)) is not None:
            raise error
    monkeypatch.setattr(gui_hardware, 'discover', list)
    monkeypatch.setattr(gui_hardware, 'SettingsDialog', Dialog)
    monkeypatch.setattr(gui_hardware.hardware, 'apply_settings', write)
    panel = gui_hardware.HardwarePanel(lambda: everyday())
    try:
        panel.devices.addItem('V3', Device(V3, 'Naga V3 Pro', 'receiver', 0xE8, '1-1', 'serial'))
        for kept in ({V3: draft}, {}):
            panel.snapshot = snapshot(V3)
            panel.edit_settings()
            assert wait_for(lambda: panel.job is None)
            assert panel.unsaved_settings == kept
            assert ('What you entered is kept' in panel.status.text()) is bool(kept)
        assert offered == [None, draft]
    finally:
        panel.deleteLater()


def test_a_name_that_is_too_long_for_the_library_is_asked_again(window, monkeypatch):
    warned, offered = [], []

    def ask(*_args, text):
        offered.append(text)
        return ('x' * 257 if len(offered) == 1 else 'Short', True)
    monkeypatch.setattr(QInputDialog, 'getText', ask)
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warned.append(args[2]))
    window.macros_page.library.add(sequence(('KEY_A',)), 'Save macro to library')
    assert warned == ['Use at most 256 characters for the name.'] and offered == ['', 'x' * 257]
    assert [entry.name for entry in window.macro_library.read().values()] == ['Short']


@pytest.mark.parametrize('error, reason', [(RuntimeError('It was refused'), 'It was refused'), (TimeoutError(), 'TimeoutError')])
def test_a_choice_that_failed_while_the_editor_closed_is_reported(app, tmp_path, monkeypatch, capsys, error, reason):
    panel = ServicePanel(ProfileStore(tmp_path / 'profiles.json'))
    panel.timer.stop()

    async def ask(command, *_args):
        raise error
    monkeypatch.setattr(panel, 'ask', ask)
    panel.send('enable', V3)
    panel.send('disable', V2)
    panel.shutdown_ui()  # Before the event loop could deliver any answer.
    assert capsys.readouterr().err.splitlines() == [
        f'gillete: {command} failed while the editor closed: {reason}' for command in ('enable', 'disable')]
    panel.deleteLater()


@pytest.mark.parametrize('queued', [False, True])
def test_a_service_that_did_not_start_while_the_editor_closed_is_reported(app, tmp_path, monkeypatch, capsys, queued):
    async def absent(*_args, **_options):
        raise FileNotFoundError

    def start(_path):
        raise RuntimeError('Could not start gillete.service.')
    monkeypatch.setattr(gui_service, 'request', absent)
    monkeypatch.setattr(gui_service, 'start_service_process', start)
    panel = ServicePanel(ProfileStore(tmp_path / 'profiles.json'))
    panel.timer.stop()
    if queued:
        panel.poll()
    panel.start_service()
    panel.shutdown_ui()
    assert capsys.readouterr().err == ('gillete: ensure-service failed while the editor closed: '
                                       'Could not start gillete.service.\n')
    panel.deleteLater()


def test_a_slot_that_was_read_can_be_backed_up_after_the_mouse_was_unplugged(app, monkeypatch, tmp_path):
    mouse, path = Device(V2, 'Naga V2 HyperSpeed', 'receiver', 0xB4, '1-1', 'serial'), tmp_path / 'slot.json'
    monkeypatch.setattr(gui_hardware, 'discover', lambda: [mouse])
    panel = gui_hardware.HardwarePanel(lambda: everyday())
    try:
        panel.apply_devices([mouse])
        panel.loaded(snapshot(V2))

        def unplugged(*_args):
            panel.apply_devices([])  # The list is refreshed while the file dialog is open.
            return str(path), ''
        monkeypatch.setattr(QFileDialog, 'getSaveFileName', unplugged)
        panel.backup_slot()
        assert panel.snapshot is None and path.stat().st_size > 0
        assert panel.status.text() == 'Slot backup saved, including unrecognized Synapse assignments.'
    finally:
        panel.close()
        panel.deleteLater()


@pytest.mark.parametrize('answered', [False, True])
def test_waiting_ends_with_the_answer_and_not_after_it(app, tmp_path, answered):
    panel = ServicePanel(ProfileStore(tmp_path / 'profiles.json'))
    panel.timer.stop()
    panel.slow.start()  # Its time can be up between the answer and the end of the job that brought it.
    if answered:
        panel.succeeded('enable', status(), V2)
    else:
        panel.failed('enable refused', False, 'enable')
    assert not panel.slow.isActive()
    panel.deleteLater()


def test_a_choice_that_waits_for_an_unanswered_request_says_so(app, tmp_path, monkeypatch):
    panel, answered = ServicePanel(ProfileStore(tmp_path / 'profiles.json')), threading.Event()
    panel.timer.stop()
    panel.slow.setInterval(1)

    async def ask(command, *_args):
        assert answered.wait(15)
        raise RuntimeError(f'{command} refused')
    monkeypatch.setattr(panel, 'ask', ask)
    panel.poll()
    QTest.qWait(30)
    assert panel.info.toPlainText() == ''  # Nobody asked for this one.
    panel.send('enable', V3)
    assert wait_for(lambda: panel.info.toPlainText().startswith('Waiting for the background service'))
    answered.set()
    assert wait_for(lambda: panel.info.toPlainText() == 'enable refused' and panel.job is None)
    QTest.qWait(30)
    assert panel.info.toPlainText() == 'enable refused'
    panel.deleteLater()


# ---- the focus stays, and outcomes are said -------------------------------------------------------

def focused():
    QApplication.processEvents()
    return QApplication.focusWidget()


@pytest.mark.parametrize('reply', [lambda _command: POWER, refuse])
def test_a_card_gives_the_focus_back_and_says_how_it_went(window, monkeypatch, heard, reply):
    card = window.mice[V3].power_card
    card.received(POWER)
    card.sleep_min.setValue(9)
    looked = threading.Event()

    def later(command):
        assert looked.wait(15)
        return reply(command)
    answer(monkeypatch, gui_a_settings_card, 'request', later)
    card.apply_button.setFocus()
    heard.clear()
    card.apply_button.click()
    assert focused() is not card.apply_button and not card.apply_button.isEnabled()
    looked.set()
    assert wait_for(lambda: card.job is None)
    assert focused() is card.apply_button
    assert len(heard) == 1 and heard[0].startswith('The mouse did not answer' if reply is refuse else 'Now: sleep 5 min')
    card.received(POWER)


def test_the_focus_is_not_taken_from_where_the_user_went(window, monkeypatch):
    card = window.mice[V3].power_card
    card.received(POWER)
    answer(monkeypatch, gui_a_settings_card, 'request', lambda _command: POWER)
    card.read_button.setFocus()
    card.read_button.click()
    window.tabs.buttons['macros'].setFocus()
    assert wait_for(lambda: card.job is None)
    assert focused() is window.tabs.buttons['macros']


def test_a_dpi_stage_keeps_the_focus_when_it_is_chosen(window, monkeypatch, heard):
    card = window.mice[V3].dpi_card
    card.received(DPI)
    second = card.stage_buttons[1]
    chosen = {**DPI, 'dpi': [1600, 1600], 'stages': {**DPI['stages'], 'active': 2}}
    answer(monkeypatch, gui_a_dpi, 'request', lambda _command: chosen)
    second.setFocus()
    heard.clear()
    second.click()
    assert wait_for(lambda: card.job is None)
    assert focused() is second is card.stage_buttons[1] and second.isChecked() and not card.stage_buttons[0].isChecked()
    assert heard == ['Now: 1600 DPI · stage 2 of 2 · polling 1000 Hz']
    answer(monkeypatch, gui_a_dpi, 'request', refuse)
    card.stage_buttons[0].setFocus()
    card.stage_buttons[0].click()
    assert wait_for(lambda: card.job is None)
    assert focused() is card.stage_buttons[0] and second.isChecked() and heard[-1] == 'The mouse did not answer'


def test_dpi_stages_come_before_the_exact_value_in_the_tab_order(window):
    card = window.mice[V3].dpi_card
    for count in (2, 3):  # New buttons are made when the number of stages changes.
        card.received({**DPI, 'stages': {'active': 1, 'values': [[800 * i, 800 * i] for i in range(1, count + 1)]}})
        card.stage_buttons[0].setFocus()
        for expected in (*card.stage_buttons, card.exact):
            assert focused() is expected
            QTest.keyClick(expected, Qt.Key.Key_Tab)


def test_a_switch_on_the_settings_page_keeps_the_focus(window, monkeypatch, heard):
    page = window.settings_page
    window.show_tab('settings')
    answer(monkeypatch, gui_a_settings_page, 'change_preferences', refuse)
    page.osd_notifications.setFocus()
    before = page.osd_notifications.isChecked()
    page.osd_notifications.click()
    assert wait_for(lambda: page.job is None)
    assert focused() is page.osd_notifications and page.osd_notifications.isChecked() is before
    assert heard[-1] == 'Could not save this setting: The mouse did not answer'


def test_saving_profile_tuning_says_so_and_keeps_the_focus(window, monkeypatch, heard):
    tuning = window.mice[V3].power_card.tuning
    answer(monkeypatch, gui_a_tuning, 'change_preferences', refuse)
    tuning.sensitivity.setValue(60)
    tuning.save_button.setFocus()
    tuning.save_button.click()
    assert wait_for(lambda: tuning.job is None)
    assert focused() is tuning.save_button and heard[-1] == 'Could not save profile tuning: The mouse did not answer'
    tuning.sensitivity.setValue(100)


def test_the_startup_choices_say_whether_they_were_saved(window, monkeypatch, heard):
    panel = window.startup
    panel.save_mice()
    assert heard[-1] == panel.result.text() and heard[-1].startswith('Saved.')
    lock_out(window.store, monkeypatch)
    panel.save_stop()
    assert heard[-1] == panel.stop_result.text() == 'Not saved: Profiles are being saved by another program; try again'


def test_reading_the_mouse_memory_keeps_the_focus_and_says_how_it_went(app, monkeypatch, heard):
    monkeypatch.setattr(gui_hardware, 'discover', list)
    monkeypatch.setattr(gui_hardware.hardware, 'inspect', lambda *_args: refuse(''))
    panel = gui_hardware.HardwarePanel(lambda: everyday())
    try:
        panel.devices.addItem('V3', Device(V3, 'Naga V3 Pro', 'receiver', 0xE8, '1-1', 'serial'))
        panel.show()
        panel.activateWindow()
        read = next(button for button in panel.findChildren(QPushButton) if button.text() == 'Read mouse')
        read.setFocus()
        read.click()
        assert not panel.isEnabled()
        assert wait_for(lambda: panel.job is None)
        assert focused() is read and heard == ['Operation failed: The mouse did not answer']
    finally:
        panel.close()
        panel.deleteLater()


def test_the_macro_list_keeps_the_focus_on_the_macro_that_was_edited(app, isolated):
    profile = everyday()
    for control in ('side_3', 'side_4'):
        profile.overrides[V2].normal[control] = sequence(('KEY_A',))
    window, _, _ = open_window(isolated, config_with(profile))
    try:
        window.show()
        window.activateWindow()
        window.show_tab('macros')
        page = window.macros_page
        button = page.table.cellWidget(1, 5)
        assert button.accessibleName() == 'Edit Side 4, Standard layer, Everyday, Naga V2'
        button.setFocus()

        def add_a_step(dialog):
            dialog.macro.add(Step('wait', milliseconds=9))
            dialog.save()
        in_the_dialog(add_a_step)
        button.click()
        window.activateWindow()
        assert focused().accessibleName() == 'Edit Side 4, Standard layer, Everyday, Naga V2'
        window.change_profile('default', lambda edited: edited.overrides[V2].normal.pop('side_3'), 'Removed')
        assert focused() is page.table.cellWidget(0, 5)  # The same macro, a row higher.
        assert focused().accessibleName() == 'Edit Side 4, Standard layer, Everyday, Naga V2'
    finally:
        close(window)


def test_the_macro_list_keeps_the_selection_on_the_same_macro(app, isolated):
    """Save selected to the library would otherwise save the macro that moved into its row."""
    profile = everyday()
    for control, key in (('side_3', 'KEY_A'), ('side_4', 'KEY_B')):
        profile.overrides[V2].normal[control] = sequence((key,))
    window, _, _ = open_window(isolated, config_with(profile))
    try:
        page = window.macros_page
        page.table.setCurrentCell(1, 2)
        assert page.selected_use().control == 'side_4'
        window.change_profile('default', lambda edited: edited.overrides[V2].normal.pop('side_3'), 'Removed')
        assert page.table.currentRow() == 0 and page.table.currentColumn() == 2 and page.selected_use().control == 'side_4'
        window.change_profile('default', lambda edited: edited.overrides[V2].normal.update(
            side_1=sequence(('KEY_C',)), side_2=sequence(('KEY_D',))), 'Added')
        assert page.table.currentRow() == 2 and page.selected_use().control == 'side_4'
        window.change_profile('default', lambda edited: edited.overrides[V2].normal.pop('side_4'), 'Removed')
        assert page.selected_use() is None and not page.save_assigned_button.isEnabled()
    finally:
        close(window)


def test_the_restart_check_says_each_step_and_keeps_the_focus(app, tmp_path, monkeypatch, heard):
    monkeypatch.setattr(gui_persistence, 'discover', list)
    device = Device(V3, 'Naga V3 Pro', 'receiver', 0xE8, '1-1', 'serial')
    dialog = gui_persistence.PersistenceDialog(device, tmp_path / 'save.json', tmp_path / 'check')
    outcomes = [DeviceUnavailable('No answer'), None, ValueError('Another mouse')]

    def step(phase):
        if (error := outcomes.pop(0)) is not None:
            raise error
        dialog.verification.phase = phase
    monkeypatch.setattr(dialog.verification, 'power_cycle', lambda: step('awaiting-disconnect'))
    monkeypatch.setattr(dialog.verification, 'finish', lambda *_args: None)
    try:
        dialog.show()
        dialog.activateWindow()
        dialog.verification.phase = 'awaiting-power-cycle'
        dialog.render()
        dialog.action.setFocus()
        for said in ('Read incomplete: No answer', 'Power-cycle readback matches.'):
            dialog.action.click()
            assert wait_for(lambda: dialog.job is None)
            assert heard[-1].startswith(said)
            if dialog.action.isEnabled():
                assert focused() is dialog.action
        dialog.verification.phase = 'awaiting-power-cycle'
        dialog.render()
        assert focused() is dialog.action  # Once it can be used again.
        dialog.action.click()
        assert wait_for(lambda: dialog.job is None)
        assert heard[-1].startswith('Verification failed: Another mouse')
    finally:
        dialog.timer.stop()
        dialog.deleteLater()


# ---- macro steps ----------------------------------------------------------------------------------

@pytest.fixture
def macro(app):
    dialog = ActionDialog(sequence(('KEY_A',), ('KEY_B',)), {})
    yield dialog.macro
    shiboken6.delete(dialog)  # Now: a window that goes during the next test takes the focus from it.


def front(window):
    window.show()
    window.activateWindow()
    assert wait_for(window.isActiveWindow)


@pytest.mark.parametrize('start', ['click', 'key'])
def test_an_operation_is_chosen_from_a_list_that_opens_in_its_cell(macro, start):
    window, table = macro.window(), macro.table
    front(window)
    before = macro.read()
    assert before[1].kind == 'wait' and not table.findChildren(QComboBox)
    table.setFocus()
    table.setCurrentCell(1, 0)
    if start == 'click':
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=table.visualItemRect(table.item(1, 0)).center())
    else:
        QTest.keyClick(table, Qt.Key.Key_Return)
    box, = table.findChildren(QComboBox)
    assert (box.accessibleName(), box.currentText()) == ('Step 2 operation', 'wait')
    assert wait_for(lambda: box.view().isVisible())  # Open at once, so one more click or key chooses.
    QTest.keyClick(box.view(), Qt.Key.Key_Down)
    QTest.keyClick(box.view(), Qt.Key.Key_Return)
    assert wait_for(lambda: not table.findChildren(QComboBox))
    assert table.item(1, 0).text() == 'relative' and window.focusWidget() is table
    with pytest.raises(ValueError, match='Step 2'):
        macro.read()  # It has no axis yet.
    table.item(1, 0).setText('wait')
    assert macro.read() == before


def test_an_operation_is_left_as_it_is_with_escape(macro):
    window, table, before = macro.window(), macro.table, macro.read()
    front(window)
    table.setFocus()
    table.setCurrentCell(1, 0)
    QTest.keyClick(table, Qt.Key.Key_Return)
    box, = table.findChildren(QComboBox)
    assert wait_for(lambda: box.view().isVisible())
    QTest.keyClick(box.view(), Qt.Key.Key_Down)
    QTest.keyClick(box.view(), Qt.Key.Key_Escape)
    QTest.keyClick(box, Qt.Key.Key_Escape)
    assert wait_for(lambda: not table.findChildren(QComboBox))
    assert macro.read() == before and window.focusWidget() is table and window.isVisible()


def test_the_longest_macro_has_no_list_for_each_step(app):
    dialog = ActionDialog(Action('macro', steps=(Step('wait', milliseconds=1),) * 10_000), {})
    assert dialog.macro.count() == 10_000 and len(dialog.macro.read()) == 10_000
    assert len(dialog.macro.table.findChildren(QWidget)) < 50  # They held the window for seconds.
    dialog.deleteLater()


def test_moving_a_step_changes_two_rows(macro):
    before = macro.read()
    macro.table.setCurrentCell(0, 1)
    macro.move_step(1)
    assert macro.read() == (before[1], before[0], *before[2:]) and macro.table.currentRow() == 1
    macro.move_step(-1)
    macro.move_step(-1)  # It is the first already.
    assert macro.read() == before


@pytest.mark.parametrize('way', ['saved macro', 'recording', 'typed'])
def test_steps_that_are_saved_nowhere_are_not_replaced_without_a_question(macro, monkeypatch, way):
    asked, answers = [], [QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Yes]
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: asked.append(args[2]) or answers.pop(0))
    new = sequence(('KEY_X',))

    def record(dialog):
        dialog.action = new
        return True
    monkeypatch.setattr(gui_macro_steps, 'run_dialog', record)

    def replace():
        if way == 'saved macro':
            macro.use(new)
        elif way == 'recording':
            macro.record()
        else:
            macro.typed.setText('X')
            macro.build()
    macro.add(Step('wait', milliseconds=9))
    edited = macro.read()
    replace()
    assert macro.read() == edited and len(asked) == 1 and 'not saved' in asked[0]
    replace()
    assert macro.read() == new.steps and not answers
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: asked.append(args[2]) or QMessageBox.StandardButton.Cancel)
    replace()  # A recording can not be had again; the others can.
    assert len(asked) == (3 if way == 'recording' else 2)


def test_steps_as_they_were_opened_are_replaced_without_a_question(macro):
    macro.use(sequence(('KEY_X',)))
    assert macro.read() == sequence(('KEY_X',)).steps
    macro.table.setRowCount(0)
    macro.use(sequence(('KEY_Y',)))  # Nothing is lost from an empty table either.
    assert macro.read() == sequence(('KEY_Y',)).steps


def test_replacing_delays_leaves_the_other_steps(macro, monkeypatch):
    before = macro.read()
    monkeypatch.setattr(QInputDialog, 'getInt', lambda *_args: (7, True))
    macro.retime()
    assert macro.read() == tuple(Step('wait', milliseconds=7) if step.kind == 'wait' else step for step in before)


# ---- text and sizes -------------------------------------------------------------------------------

def test_a_name_with_tags_is_shown_as_it_is():
    assert plain('Writing & more\nSide 1') == 'Writing & more\nSide 1'
    assert '<b>' not in plain('<b>Bold</b>') and '&lt;b&gt;' in plain('<b>Bold</b>')


@pytest.mark.parametrize('kind', ['default', 'classic'])
def test_buttons_are_not_cut_off_with_a_large_font(app, isolated, kind):
    usual, large = app.font(), app.font()
    large.setPointSizeF(18)
    app.setFont(large)
    try:
        if kind == 'classic':
            window, _ = classic_window(isolated, config_with(everyday()))
            area = window.control_selector
        else:
            window, _, _ = open_window(isolated, config_with(everyday()))
            window.show_tab('profiles')
            area = window.profiles_page.left
        window.show()
        app.processEvents()
        buttons = [button for button in area.findChildren(QAbstractButton) if button.isVisible() and button.text()]
        assert buttons and [button.text() for button in buttons if button.width() < button.sizeHint().width()] == []
        close(window)
    finally:
        app.setFont(usual)


# ---- the wheel scrolls, it does not edit ----------------------------------------------------------

def turn_wheel(widget):
    centre = QPointF(widget.rect().center())
    event = QWheelEvent(centre, QPointF(widget.mapToGlobal(widget.rect().center())), QPoint(), QPoint(0, -120),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(widget, event)


def test_scrolling_the_page_over_a_box_does_not_change_it(window):
    window.mice[V3].power_card.received(POWER)
    window.show_tab('profiles')
    page, before = window.profiles_page, window.store.read()
    page.add_rule(Rule('default', app_class='firefox'))
    boxes = [box for box in window.findChildren(QComboBox) + window.findChildren(QAbstractSpinBox) if box.isEnabled()]
    values = [box.currentIndex() if isinstance(box, QComboBox) else box.text() for box in boxes]
    assert {*page.defaults.values(), page.rules.owner_box(0), window.mice[V3].power_card.sleep_min} <= {*boxes}
    page.defaults[V2].setFocus()  # Where it stays after a choice, with the pointer still over it.
    for box in boxes:
        turn_wheel(box)
    assert values == [box.currentIndex() if isinstance(box, QComboBox) else box.text() for box in boxes]
    assert window.store.read() == before
    page.rules.load([])


def test_the_wheel_still_turns_a_number_that_is_being_edited(window):
    minutes = window.mice[V3].power_card.sleep_min
    window.mice[V3].power_card.received(POWER)
    minutes.setFocus()
    turn_wheel(minutes)
    assert minutes.value() == 4
    window.mice[V3].power_card.received(POWER)


def test_the_keys_open_a_list_that_saves_and_only_a_final_choice_is_saved(window, app):
    """Each step of an arrow key was saved, and Undo went back one step of them."""
    page, store = window.profiles_page, window.store
    config = store.read()
    config.profiles['mail'] = Profile('mail', 'Mail')
    store.save(config, expected_revision=config.revision)
    window.reload_from_disk()
    window.show()
    window.activateWindow()
    window.show_tab('profiles')
    box, revision = page.defaults[V2], store.read().revision
    assert isinstance(box, SavingComboBox)
    names = [box.itemText(index) for index in range(box.count())]
    box.setFocus()

    def chosen():
        return store.read().defaults[V2], box.currentText(), store.read().revision - revision
    for key in (Qt.Key.Key_Down, Qt.Key.Key_End, Qt.Key.Key_M):
        QTest.keyClick(box, key)
        assert box.view().isVisible() and box.view().currentIndex().data() == names[1 if key == Qt.Key.Key_Down else 2]
        QTest.keyClick(box.view(), Qt.Key.Key_Escape)
        assert not box.view().isVisible() and chosen() == ('default', names[0], 0)
    QTest.keyClick(box, Qt.Key.Key_Up)  # Nothing above the first one.
    assert not box.view().isVisible()
    QTest.keyClick(box, Qt.Key.Key_Down)
    QTest.keyClick(box.view(), Qt.Key.Key_Down)
    QTest.keyClick(box.view(), Qt.Key.Key_Return)
    app.processEvents()
    assert chosen() == ('mail', 'Mail', 1)
    window.toast.undo.click()
    assert chosen()[:2] == ('default', names[0])


def test_no_window_makes_a_box_that_the_wheel_can_change():
    sources = Path(gui_widgets.__file__).parent.glob('gui*.py')
    assert [path.name for path in sources if path.name != 'gui_widgets.py'
            and re.search(r'\bQ(ComboBox|SpinBox|DoubleSpinBox)\(', path.read_text())] == []


# ---- the DPI card, the tray, the rules and the library ----------------------------------------------

def test_a_typed_dpi_stays_until_the_mouse_has_it(window, monkeypatch):
    card = window.mice[V3].dpi_card
    card.received(DPI)
    assert window.unsaved() == []
    card.exact.setValue(1250)
    answer(monkeypatch, gui_a_dpi, 'request', refuse)
    card.set_exact()
    assert wait_for(lambda: card.job is None)
    card.received(DPI)  # Read again, such as after a nap.
    assert card.exact.value() == 1250 and window.unsaved() == ['exact DPI of the Naga V3 Pro']
    answer(monkeypatch, gui_a_dpi, 'request', lambda _command: {**DPI, 'dpi': [1250, 1250]})
    card.set_exact()
    assert wait_for(lambda: card.job is None)
    assert card.exact.value() == 1250 and window.unsaved() == []
    card.received(DPI)
    assert card.exact.value() == 800


def test_a_stage_chosen_instead_of_a_typed_dpi_replaces_it(window, monkeypatch):
    card = window.mice[V3].dpi_card
    card.received(DPI)
    card.exact.setValue(1250)
    answer(monkeypatch, gui_a_dpi, 'request',
           lambda _command: {**DPI, 'dpi': [1600, 1600], 'stages': {**DPI['stages'], 'active': 2}})
    card.choose_stage(2)
    assert wait_for(lambda: card.job is None)
    assert card.exact.value() == 1600 and window.unsaved() == []


def test_linking_the_axes_keeps_the_dpi_that_was_typed(app):
    dialog = SettingsDialog(settings_snapshot())
    try:
        dialog.link_axes.setChecked(False)
        row = dialog.rows[dialog.active.value() - 1]
        row[1].setValue(row[0].value() + 400)
        dialog.current[0].setValue(3200)
        dialog.current[1].setValue(3100)
        dialog.link_axes.setChecked(True)
        assert [box.value() for box in dialog.current] == [3200, 3200]
        assert row[1].value() == row[0].value() != 3200
        row[0].setValue(900)  # Linked now, and the selected stage is the current DPI again.
        assert [box.value() for box in (*row, *dialog.current)] == [900] * 4
    finally:
        shiboken6.delete(dialog)


def test_why_the_main_button_went_off_is_said_once(app, heard):
    dialog = SettingsDialog(settings_snapshot())
    try:
        dialog.show()
        assert not dialog.review.isEnabled() and not heard
        dialog.current[0].setValue(dialog.current[0].value() + 100)
        assert dialog.review.isEnabled() and not heard
        dialog.current[0].setValue(dialog.current[0].value() - 100)
        assert not dialog.review.isEnabled() and heard == ['No changes to save.']
        dialog.changed()
        assert len(heard) == 1
    finally:
        shiboken6.delete(dialog)


def test_a_profile_from_the_mouse_says_what_is_wrong_with_its_name(app, heard):
    review = MouseProfileReview(MouseProfileDraft(snapshot(V3)), 'made', 'Made')
    try:
        review.show()
        review.name.setText('')
        assert not review.create_button.isEnabled() and heard == [review.note.text()]
        review.name.setText('Again')
        assert review.create_button.isEnabled() and len(heard) == 1 and 'remain stored' in review.note.text()
    finally:
        shiboken6.delete(review)


def test_why_a_dpi_was_refused_stays_when_the_mouse_falls_asleep(window, monkeypatch):
    card = window.mice[V3].dpi_card
    card.received(DPI)
    card.exact.setValue(1250)
    answer(monkeypatch, gui_a_dpi, 'request', refuse)
    card.set_exact()
    assert wait_for(lambda: card.job is None)
    answer(monkeypatch, gui_a_dpi, 'request', lambda _command: DPI)
    asleep = status()
    asleep['devices'][V3]['sleeping'] = True
    tell(window, asleep)
    assert card.message.text() == 'The mouse did not answer' and 'asleep' in card.summary.text()
    tell(window, status())  # Awake again: it is read by itself.
    assert wait_for(lambda: card.job is None)
    assert card.message.text() == 'The exact DPI you entered is not applied yet. Choose “Apply DPI” to apply it.'
    card.unsaved = SettingsDraft(polling=500)
    card.received(DPI)
    assert card.message.text().startswith('The stages and polling you entered are not applied yet.')
    monkeypatch.setattr(gui_a_dpi, 'run_dialog', lambda _dialog: False)
    card.edit_stages()  # Opened with them, and given up.
    assert card.message.text().startswith('The exact DPI')
    card.received({**DPI, 'writable': False})
    assert card.message.text().startswith('On the USB-C cable')
    card.exact.setValue(800)
    card.received(DPI)
    assert card.message.text() == ''


@pytest.mark.parametrize('away', ['another page', 'the tray'])
def test_a_mouse_that_woke_while_its_page_was_hidden_is_read_when_the_page_shows(window, monkeypatch, away):
    asked = []
    answer(monkeypatch, gui_a_dpi, 'request', lambda command: asked.append(command) or DPI)
    card = window.mice[V3].dpi_card
    card.refresh()
    assert wait_for(lambda: card.job is None)
    leave, come_back = ((window.hide, window.show) if away == 'the tray' else
                        (lambda: window.show_tab('profiles'), lambda: window.show_tab(V3)))
    leave()
    nap(window, V3)
    tell(window, status())
    assert card.job is None and asked == ['settings-read']  # An open window costs the mouse no radio traffic.
    assert card.summary.text() == 'The DPI and polling of this mouse were not read yet.'
    come_back()
    tell(window, status())
    assert wait_for(lambda: card.job is None)
    assert asked == ['settings-read'] * 2 and card.summary.text().startswith('Now: 800 DPI')
    for _ in range(2):  # Neither the next status nor showing the page again reads it once more.
        leave()
        come_back()
        tell(window, status())
        assert card.job is None
    assert len(asked) == 2


def test_a_first_read_that_failed_does_not_say_that_the_mouse_is_not_controlled(window, monkeypatch):
    card = window.mice[V3].dpi_card
    answer(monkeypatch, gui_a_dpi, 'request', refuse)
    card.show_view(None)
    card.refresh()
    assert wait_for(lambda: card.job is None)
    tell(window, status())
    assert card.job is None and card.message.text() == 'The mouse did not answer'
    assert card.summary.text() == 'The DPI and polling of this mouse were not read yet.'


@pytest.mark.parametrize('change', ['stages', 'exact', 'stage'])
def test_a_mouse_that_goes_while_its_dpi_is_changed_is_reported(window, monkeypatch, change):
    card = window.mice[V3].dpi_card
    card.received(DPI)

    left = threading.Event()

    def leave(_command):
        assert left.wait(15)
        raise RuntimeError('The mouse did not answer.')
    replies = [leave, lambda _command: DPI]
    answer(monkeypatch, gui_a_dpi, 'request', lambda command: replies.pop(0)(command))
    if change == 'stages':
        card.unsaved = SettingsDraft(polling=500)
        card.send('settings-apply', saved=card.stages_saved)
    elif change == 'exact':
        card.exact.setValue(1250)
        card.set_exact()
    else:
        card.choose_stage(2)
    nap(window, V3)
    left.set()
    assert wait_for(lambda: card.job is None and not replies)
    after = {'stages': 'Choose “Stages and polling…” once it is back to try again with what you entered.',
             'exact': 'Choose “Apply DPI” once it is back to try again.', 'stage': 'Try again once it is back.'}[change]
    assert window.toast.message.text() == ('The Naga V3 Pro disconnected while its settings were being changed. '
                                           f'The mouse did not answer. {after}')
    card.unsaved = None
    card.exact.setValue(800)


def test_quitting_names_settings_that_could_not_be_written_directly(editor, monkeypatch):
    asked = []
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: asked.append(args[2]) or QMessageBox.StandardButton.Cancel)
    editor.window.hardware.unsaved_settings[V2] = SettingsDraft(polling=500)
    assert not editor.window.confirm_quit()
    assert asked == ['Quit and discard these changes?\n\n• Direct DPI and polling settings of the Naga V2 HyperSpeed']
    editor.window.hardware.unsaved_settings.clear()


@pytest.mark.parametrize('late', [True, False])
def test_a_background_start_waits_for_the_tray_of_the_desktop(editor, monkeypatch, late):
    window, available = editor.window, []
    monkeypatch.setattr(gui_tray, 'TRAY_CHECK_MS', 5)
    monkeypatch.setattr(gui_tray, 'TRAY_WAIT_MS', 10_000 if late else 20)
    monkeypatch.setattr(gui_tray.QSystemTrayIcon, 'isSystemTrayAvailable', lambda: bool(available))
    window.start_in_tray()
    assert window.tray is None and not window.isVisible()
    if late:
        available.append(True)
        assert wait_for(lambda: window.tray is not None) and not window.isVisible()
        window.tray.hide()
        QApplication.setQuitOnLastWindowClosed(True)
    else:
        assert wait_for(window.isVisible)  # Otherwise nothing could open it.


def test_a_window_in_the_tray_asks_less_often_and_one_in_sight_every_second(editor):
    window, timer = editor.window, editor.window.service.timer
    timer.start()
    try:
        for change, pace in ((window.show, window.service.POLL_VISIBLE_MS), (window.hide, window.service.POLL_HIDDEN_MS),
                             (window.open_from_tray, window.service.POLL_VISIBLE_MS),
                             (window.showMinimized, window.service.POLL_HIDDEN_MS)):
            change()
            QApplication.processEvents()
            assert timer.interval() == pace, change
    finally:
        timer.stop()


def test_rules_that_cannot_be_saved_while_quitting_from_the_tray_are_shown(editor, monkeypatch):
    window, rules = editor.window, editor.actions.rules
    editor.actions.add_rule()  # An empty one matches nothing, so it is refused.
    window.hide()
    monkeypatch.setattr(QMessageBox, 'question', lambda *_args: QMessageBox.StandardButton.Save)
    monkeypatch.setattr(QMessageBox, 'warning', lambda *_args: None)
    assert not window.confirm_quit() and window.isVisible()
    rules.load([])


def test_enter_opens_a_cell_of_the_rules(editor, app):
    window, rules = editor.window, editor.actions.rules
    editor.actions.add_rule(Rule('default', app_class='firefox'))
    window.show()
    window.activateWindow()
    window.tabs.setCurrentIndex(1) if editor.classic else window.show_tab('profiles')
    for column, opened in ((1, lambda: rules.state() == rules.State.EditingState), (4, lambda: focused() is rules.cellWidget(0, 4))):
        rules.setFocus()
        rules.setCurrentCell(0, column)
        QTest.keyClick(rules, Qt.Key.Key_Return)
        assert opened()
        rules.finish_typing()
    rules.load([])


def test_enter_picks_a_running_program(app):
    picker = ApplicationPicker([Window('0x1', 'firefox', 'Mail'), Window('0x2', 'kitty', 'shell')])
    picker.show()
    picker.table.setFocus()
    picker.table.setCurrentCell(1, 0)
    QTest.keyClick(picker.table, Qt.Key.Key_Return)
    assert picker.result() == picker.DialogCode.Accepted and picker.rule('default').app_class == 'kitty'
    picker.deleteLater()


def test_saving_steps_to_the_library_says_so_and_shows_them_there(window, monkeypatch, heard):
    monkeypatch.setattr(QInputDialog, 'getText', lambda *_args, **_options: ('Sign off', True))
    dialog = ActionDialog(sequence(('KEY_A',)), {}, window, macro_library=window.macro_library)
    dialog.macro.save_to_library()
    assert heard[-1] == dialog.macro.note.text() == 'Saved “Sign off” to the macro library.' and not dialog.macro.note.isHidden()
    dialog.macro.failed.emit('')
    assert dialog.macro.note.isHidden()
    dialog.deleteLater()
    window.show_tab('macros')
    library = window.macros_page.library
    assert [library.list.item(row).text().split('   ')[0] for row in range(library.list.count())] == ['Sign off']
    library.list.setCurrentRow(0)
    monkeypatch.setattr(QInputDialog, 'getText', lambda *_args, **_options: ('Goodbye', True))
    monkeypatch.setattr(QMessageBox, 'question', lambda *_args: QMessageBox.StandardButton.Yes)
    library.rename()
    assert window.toast.message.text() == 'Renamed library macro to “Goodbye”'
    library.delete()
    assert window.toast.message.text() == 'Deleted library macro “Goodbye”' and not window.macro_library.read()


def test_the_choice_for_both_mice_is_reached_before_the_buttons_under_it(window):
    order = []

    def walk(dialog):
        widget = dialog.also_other
        while not order or widget is not dialog.also_other:
            order.append(widget)
            widget = widget.nextInFocusChain()
        dialog.reject()
    in_the_dialog(walk)
    window.edit_control(V2, 'side_1', False, 'default')
    after = [widget for widget in order[1:] if widget.focusPolicy() != Qt.FocusPolicy.NoFocus]
    assert isinstance(after[0].parentWidget(), QDialogButtonBox)


def test_a_switch_to_a_profile_is_shown_by_its_name(editor):
    window = editor.window
    window.change_profile('default', lambda p: p.overrides[V2].normal.update(side_1=Action('profile', target='work')), 'Changed')
    shown = []
    in_the_dialog(lambda dialog: (shown.extend(label.text() for label in dialog.findChildren(QLabel)), dialog.reject()))
    open_action(editor)
    if editor.classic:
        shown += [window.mapping.item(row, 1).text() for row in range(window.mapping.rowCount())]
        shown.append(window.control_selector.buttons['side_1'].toolTip())
    else:
        shown.append(window.mice[V2].customize.stage.labels['side_1'].tooltip)
    named = [text for text in shown if 'Profile: Writing' in text]
    assert len(named) == (3 if editor.classic else 2) and not any('Profile: work' in text for text in shown)
    assert describe(Action('profile', target='work')) == 'Switch profile'
    assert describe(Action('profile', target='gone'), window.config.profiles) == 'Profile: (missing)'


def test_the_battery_preset_keeps_what_it_does_not_set(window, monkeypatch, heard):
    card, sent = window.mice[V3].power_card, []

    def reply(command):
        sent.append(command)
        return {**POWER, 'idle_sleep_seconds': 60, 'low_power_percent': 30}
    answer(monkeypatch, gui_a_settings_card, 'request', reply)
    card.received(POWER)
    card.sleep_min.setValue(9)  # The preset sets this one itself.
    card.chroma_effect.setCurrentIndex(card.chroma_effect.findData('static'))
    card.chroma_color.setText('#ff0000')
    card.preset_button.click()
    assert wait_for(lambda: card.job is None) and sent == ['power-apply']
    assert card.sleep_min.value() == 1 and card.changes() == {'chroma_effect': 'static', 'chroma_color': '#ff0000'}
    assert 'not applied yet' in card.message.text() and card.message.text() in heard[-1]
    card.received(POWER)
    assert not card.unsaved()


@pytest.mark.parametrize('preset', [False, True])
def test_a_mouse_that_naps_while_it_is_changed_leaves_nothing_unsaved(window, monkeypatch, preset):
    card, napped = window.mice[V3].power_card, threading.Event()
    now = {**POWER, 'idle_sleep_seconds': 60 if preset else 540}

    def reply(_command):
        assert napped.wait(15)
        return now
    answer(monkeypatch, gui_a_settings_card, 'request', reply)
    card.received(POWER)
    card.sleep_min.setValue(9)
    (card.preset_button if preset else card.apply_button).click()
    nap(window, V3)
    napped.set()
    assert wait_for(lambda: card.job is None)
    assert card.sleep_min.value() == now['idle_sleep_seconds'] // 60 and card.message.text() == ''
    assert not card.unsaved() and window.unsaved() == []


@pytest.mark.parametrize('reply', ['refused', 'applied'])
def test_the_battery_preset_keeps_what_was_changed_before_a_nap(window, monkeypatch, reply):
    card = window.mice[V3].power_card
    now = {**POWER, 'idle_sleep_seconds': 60, 'low_power_percent': 30}
    answer(monkeypatch, gui_a_settings_card, 'request', refuse if reply == 'refused' else lambda _command: now)
    card.received(POWER)
    card.sleep_min.setValue(9)
    card.chroma_effect.setCurrentIndex(card.chroma_effect.findData('static'))
    nap(window, V3)
    assert card.view is None and card.unsaved()
    card.preset_button.click()
    assert wait_for(lambda: card.job is None)
    if reply == 'refused':
        assert window.unsaved() == ['power settings of the Naga V3 Pro']
        card.received(POWER)
        assert card.sleep_min.value() == 9
    else:
        assert card.sleep_min.value() == 1  # The preset sets this one.
    assert card.changes()['chroma_effect'] == 'static'
    card.received(POWER)


def test_a_refused_battery_preset_leaves_the_edits_for_the_next_read_to_discard(window, monkeypatch):
    card = window.mice[V3].power_card
    answer(monkeypatch, gui_a_settings_card, 'request', refuse)
    card.received(POWER)
    card.chroma_effect.setCurrentIndex(card.chroma_effect.findData('static'))
    card.preset_button.click()
    assert wait_for(lambda: card.job is None) and card.changes()['chroma_effect'] == 'static'
    card.received(POWER)  # Read again, which discards them.
    assert not card.unsaved()


def saved_but_silent(_command):
    raise ChangeSaved('The change is saved on the mouse, but reading it back afterwards failed: Device timeout')


def stuck_halfway(_command):
    raise ChangeUnknown('Settings recovery required: settings-1.json')


def out_of_reach(_command):
    raise TimeoutError('The Gillete service did not answer within 30 seconds.')


@pytest.mark.parametrize('failure, sleep, shown, said', [
    (None, 60, True, 'changed.'),
    (saved_but_silent, 60, False, 'changed. The change is saved on the mouse, but reading it back'),
    (out_of_reach, 60, False, 'may not have changed: The Gillete service did not answer'),
    (stuck_halfway, 60, False, 'may not have changed: Settings recovery required'),
    (refuse, 300, True, 'was not changed: The mouse did not answer')])
def test_a_power_card_never_compares_with_what_the_tray_replaced(window, monkeypatch, failure, sleep, shown, said):
    """It said “No power settings changed” for the value the mouse no longer had, and could not put it back."""
    card, now = window.mice[V3].power_card, {**POWER, 'idle_sleep_seconds': 60}
    answer(monkeypatch, gui_tray, 'service_request', failure or (lambda _command: now))
    asked = []
    answer(monkeypatch, gui_a_settings_card, 'request', lambda command: asked.append(command) or {**POWER, 'idle_sleep_seconds': sleep})
    card.received(POWER)
    card.low_power.setValue(45)
    window._tray_rpc('power-apply', V3, {'preset': 'max-battery'}, 'Max-battery preset')
    assert wait_for(lambda: window._tray_job is None)
    assert window.toast.message.text().startswith(f'Max-battery preset on the Naga V3 Pro {said}')
    assert (card.view is not None) is shown and card.unsaved()
    if not shown:  # The next look at the mouse says what it has.
        card.read_button.click()
        assert wait_for(lambda: card.job is None)
    assert card.sleep_min.value() == sleep // 60 and card.changes() == {'low_power_percent': 45}
    card.sleep_min.setValue(5)
    assert ('idle_sleep_seconds' in card.changes()) is (sleep == 60)
    card.received(POWER)
    card.refresh()
    assert wait_for(lambda: card.job is None)


@pytest.mark.parametrize('answered', [True, False])
def test_a_tray_change_while_the_card_waits_for_its_own_answer(window, monkeypatch, answered):
    """The answer is newer than the tray's. Without one, what the card showed is older."""
    card, waiting, now = window.mice[V3].power_card, threading.Event(), {**POWER, 'idle_sleep_seconds': 60}

    def reply(command):
        assert waiting.wait(15)
        return {**now, 'low_power_percent': 20} if answered else refuse(command)
    answer(monkeypatch, gui_a_settings_card, 'request', reply)
    answer(monkeypatch, gui_tray, 'service_request', lambda _command: now)
    card.received(POWER)
    card.low_power.setValue(45)
    card.apply_button.click()
    window._tray_rpc('power-apply', V3, {'preset': 'max-battery'}, 'Max-battery preset')
    try:
        assert wait_for(lambda: window._tray_job is None)
        assert card.view['idle_sleep_seconds'] == 300 and card.low_power.value() == 45
    finally:
        waiting.set()
    assert wait_for(lambda: card.job is None)
    if answered:
        assert (card.sleep_min.value(), card.low_power.value()) == (1, 20) and not card.unsaved()
    else:
        assert card.view is None and card.unsaved()
        card.received(now)
        assert card.changes() == {'low_power_percent': 45}
        assert card.sleep_min.value() == 1
    answer(monkeypatch, gui_a_settings_card, 'request', refuse)
    card.low_power.setValue(30)
    card.apply_button.click()
    assert wait_for(lambda: card.job is None)
    assert card.view is not None and card.low_power.value() == 30  # Nothing came in between this time.
    card.received(now)
    card.refresh()
    assert wait_for(lambda: card.job is None) and not card.unsaved()


def test_a_wheel_mode_from_the_tray_reaches_the_card_that_shows_it(window, monkeypatch):
    extras, power, other = window.mice[V3].extras_card, window.mice[V3].power_card, window.mice[V2].extras_card
    was, now = {'product': 0xE8, 'wheel_mode': 'tactile'}, {'product': 0xE8, 'wheel_mode': 'free_spin'}
    extras.received(was)
    power.received(POWER)
    before = power.view
    answer(monkeypatch, gui_tray, 'service_request', lambda _command: now)
    window._tray_rpc('extras-apply', V3, {'wheel_mode': 'free_spin'}, 'Wheel mode')
    assert wait_for(lambda: window._tray_job is None)
    assert extras.wheel_mode.currentData() == 'free_spin' and 'wheel free spin' in extras.summary.text()
    assert power.view is before and other.view is None  # Not read, so there is nothing to correct.
    extras.wheel_mode.setCurrentIndex(extras.wheel_mode.findData('tactile'))
    assert extras.changes() == {'wheel_mode': 'tactile'}
    extras.received(was)


@pytest.mark.parametrize('failure', [saved_but_silent, out_of_reach])
@pytest.mark.parametrize('preset', [False, True])
def test_a_card_forgets_what_it_showed_when_its_change_was_not_read_back(window, monkeypatch, failure, preset):
    card = window.mice[V3].power_card
    card.received(POWER)
    card.sleep_min.setValue(9)
    card.low_power.setValue(45)
    card.chroma_effect.setCurrentIndex(card.chroma_effect.findData('static'))
    answer(monkeypatch, gui_a_settings_card, 'request', failure)
    (card.preset_button if preset else card.apply_button).click()
    assert wait_for(lambda: card.job is None)
    assert card.view is None and card.message.text().startswith(('The change is saved', 'The Gillete service did not'))
    # What the mouse has for certain is not unsaved work. Without an answer it may be, until the next read tells.
    left: dict[str, Any] = {} if failure is saved_but_silent else {'idle_sleep_seconds': 9, 'low_power_percent': 45}
    if preset or left:
        left['chroma_effect'] = 'static'
    assert {name: value for name, value in card.kept.items() if name != 'chroma_color'} == left
    assert card.unsaved() is bool(left)
    now = {**POWER, 'idle_sleep_seconds': 540, 'low_power_percent': 45}
    card.received(now)
    assert not set(card.changes()) - {'chroma_effect', 'chroma_color'}
    card.received(now)
    assert not card.unsaved()


@pytest.mark.parametrize('failure', [saved_but_silent, out_of_reach])
def test_the_dpi_card_reads_again_when_its_change_was_not_read_back(window, monkeypatch, failure):
    card, asked = window.mice[V3].dpi_card, []
    chosen = {**DPI, 'dpi': [1200, 1200]}

    def reply(command):
        asked.append(command)
        return failure(command) if command == 'settings-apply' else chosen
    card.received(DPI)
    answer(monkeypatch, gui_a_dpi, 'request', reply)
    card.exact.setValue(1200)
    card.set_button.click()
    assert wait_for(lambda: card.job is None)
    assert card.view is None and card.message.text()
    assert card.exact_typed() is (failure is out_of_reach)
    tell(window, status())
    assert wait_for(lambda: card.job is None) and asked == ['settings-apply', 'settings-read']
    assert card.summary.text().startswith('Now: 1200 DPI') and not card.exact_typed() and not card.message.text()


def test_a_mouse_that_leaves_right_after_a_saved_change_is_not_to_be_changed_again(window, monkeypatch):
    card, gone = window.mice[V3].dpi_card, threading.Event()

    def reply(command):
        assert gone.wait(15)
        return saved_but_silent(command)
    card.received(DPI)
    answer(monkeypatch, gui_a_dpi, 'request', reply)
    card.exact.setValue(1200)
    card.set_button.click()
    asleep = status()
    asleep['devices'][V3]['sleeping'] = True
    tell(window, asleep)
    gone.set()
    assert wait_for(lambda: card.job is None)
    assert window.toast.message.text().endswith('reading it back afterwards failed: Device timeout.')
    assert not card.exact_typed()


def test_listing_the_running_programs_gives_the_focus_back(editor, app, monkeypatch):
    """It would land on Remove rule, where a second press of Space removes the draft."""
    listing = threading.Event()

    async def windows():
        await asyncio.to_thread(listing.wait, 15)
        return []
    monkeypatch.setattr(gui_editor_window, 'query_windows', windows)
    monkeypatch.setattr(QMessageBox, 'information', lambda *_args: None)
    monkeypatch.setattr(ApplicationPicker, 'exec', lambda _dialog: 0)
    window, button = editor.window, editor.actions.application_button
    window.show()
    window.activateWindow()
    if editor.classic:
        window.tabs.setCurrentIndex(1)
    else:
        window.show_tab('profiles')
    button.setFocus()
    QTest.keyClick(button, Qt.Key.Key_Space)
    assert not button.isEnabled() and focused() is not button
    listing.set()
    assert wait_for(lambda: window.application_job is None)
    assert focused() is button


@pytest.mark.parametrize('kept', [True, False])
def test_a_rule_from_a_running_program_goes_to_the_profile_it_was_asked_for(editor, monkeypatch, kept):
    window, actions, listing = editor.window, editor.actions, threading.Event()

    async def windows():
        await asyncio.to_thread(listing.wait, 15)
        return [Window('0x1', 'firefox', 'Tab')]
    monkeypatch.setattr(gui_editor_window, 'query_windows', windows)

    def pick(_dialog):
        if not kept:
            edit_elsewhere(editor.store, lambda config: config.profiles.pop('work'))
            window.reload_from_disk()
        return 1
    monkeypatch.setattr(ApplicationPicker, 'exec', pick)
    actions.choose('work')
    actions.choose_application()
    actions.choose('default')  # While the programs are listed.
    listing.set()
    assert wait_for(lambda: window.application_job is None)
    if not kept:
        assert not actions.rules.dirty() and window.toast.message.text().startswith('The profile was removed')
        return
    assert [(rule.profile, rule.app_class) for rule in actions.rules.rules()] == [('work', 'firefox')]
    assert actions.chosen == ('default' if editor.classic else 'work')  # The classic window has one table for all.
    assert window.toast.message.text() == 'Window rule added. Choose Save rules to use it.'
    actions.rules.load([])


def test_an_ampersand_in_a_name_is_shown_on_buttons_and_in_menus(window):
    """Qt takes a single one for the mark of a shortcut, and leaves it out."""
    window.config.profiles['work'].name = 'R&D'
    window.config.profiles['default'].overrides[V3].normal['profile_button'] = Action('profile', target='work')
    window.mice[V3].customize.view = 'top'
    window.mice[V3].customize.refresh()
    assert window.mice[V3].customize.underside.text().endswith('Profile: R&&D')
    page = window.profiles_page
    page.selected, page.map_model = 'default', V3
    page.refresh_map()
    assert page.underside.text().endswith('Profile: R&&D')
    steps = sequence(('KEY_A',))
    dialog = ActionDialog(steps, {}, macro_library=SimpleNamespace(
        read=lambda: {'1': SimpleNamespace(name='Cut & paste', action=steps)}))
    dialog.macro.fill_library_menu()
    menu = present(dialog.macro.library_menu.findChild(QMenu))
    assert [entry.text() for entry in menu.actions()] == ['Cut && paste']
    dialog.deleteLater()


def test_a_menu_is_gone_after_it_was_used(window, monkeypatch):
    customize, menu = window.mice[V3].customize, window.tray_menu

    class Menu(QMenu):
        pass
    monkeypatch.setattr(Menu, 'exec', lambda _menu, _position: None)
    monkeypatch.setattr(gui_a_mouse, 'QMenu', Menu)

    def menus():
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        return len(window.findChildren(QMenu))
    window.populate_tray_menu()
    before = menus()
    for _ in range(3):
        window.populate_tray_menu()
        customize.context_menu('side_1', QPoint())
    assert menus() == before and len([entry for entry in menu.actions() if entry.menu()]) == 2


@pytest.mark.parametrize('entry', ['Change Standard…', 'Change HyperShift…', 'Remove Standard override', 'Copy to Naga V2 HyperSpeed'])
def test_a_button_menu_keeps_to_the_profile_it_was_opened_on(window, monkeypatch, entry):
    """The page shows the active profile, which a program that gets the focus can switch."""
    tab = window.mice[V3]
    window.change_profile('default', lambda profile: profile.overrides.update({V3: Layers(normal={'side_1': Action('disabled')})}), '')
    done = []
    for name, position in (('edit_control', 3), ('reset_override', 3), ('copy_control', 2)):
        monkeypatch.setattr(window, name, lambda *args, place=position, **_options: done.append(args[place]))

    def choose(menu, _position):
        chosen = next(action for action in menu.actions() if action.text() == entry)
        switched = status()
        switched['devices'][V3]['profile'] = 'work'
        tell(window, switched)
        assert tab.profile_id() == 'work'
        chosen.trigger()
    monkeypatch.setattr(gui_a_mouse, 'ask_menu', choose)
    assert tab.profile_id() == 'default'
    tab.customize.context_menu('side_1', QPoint())
    assert done == ['default']


def test_passing_another_kind_of_action_does_not_change_the_playback(app):
    before = replace(sequence(('KEY_A',)), playback='count', count=5, interval_ms=0)
    dialog = ActionDialog(before, {}, model=V3)
    try:
        assert dialog.compose_macro() == before
        for kind in ('turbo', 'scroll', 'hypershift', 'keys', 'turbo', 'macro'):
            dialog.kind.setCurrentIndex(dialog.kind.findData(kind))
        assert dialog.compose_macro() == before
        dialog.kind.setCurrentIndex(dialog.kind.findData('turbo'))
        assert dialog.playback.currentData() == 'held' and dialog.interval.value() == 1  # What it can do.
        dialog.playback.setCurrentIndex(dialog.playback.findData('toggle'))
        dialog.interval.setValue(70)
        dialog.kind.setCurrentIndex(dialog.kind.findData('macro'))  # What was chosen there does count.
        assert (dialog.playback.currentData(), dialog.interval.value()) == ('toggle', 70)
    finally:
        dialog.deleteLater()


def test_a_setting_the_mouse_did_not_report_after_a_nap_is_put_back_when_it_does(window, monkeypatch):
    card = window.mice[V3].power_card
    card.received(POWER)
    card.sleep_min.setValue(9)
    nap(window, V3)
    partly = {name: value for name, value in POWER.items() if name != 'idle_sleep_seconds'}
    card.received(partly)
    assert card.changes() == {} and window.unsaved() == ['power settings of the Naga V3 Pro']
    assert card.message.text().startswith('The mouse did not report everything you changed before.')
    answer(monkeypatch, gui_a_settings_card, 'request', refuse)
    card.low_power.setValue(35)
    card.apply_current()  # Neither a refusal nor another nap drops it.
    assert wait_for(lambda: card.job is None)
    nap(window, V3)
    card.received(POWER)
    assert card.changes() == {'idle_sleep_seconds': 540, 'low_power_percent': 35}
    nap(window, V3)
    card.received(partly)
    answer(monkeypatch, gui_a_settings_card, 'request', lambda _command: POWER)
    card.refresh()  # Reading again discards all of it.
    assert wait_for(lambda: card.job is None)
    assert card.sleep_min.value() == 5 and not card.unsaved()
    assert card.message.text() == 'Your changes that were not applied are gone: this is what the mouse has.'
    card.refresh()
    assert wait_for(lambda: card.job is None) and card.message.text() == ''


def test_assigning_the_macro_a_button_already_has_says_so(window):
    page = window.macros_page
    entry = SimpleNamespace(name='Greeting', action=sequence(('KEY_A',)))
    page.mouse.setCurrentIndex(page.mouse.findData(V3))
    page.button.setCurrentIndex(page.button.findData('side_2'))
    for said in ('Side 2 → Greeting', 'Side 2 already plays Greeting'):
        page.assign_from_library(entry)
        assert window.toast.message.text() == said


@pytest.mark.parametrize('model', MODELS)
def test_taking_and_releasing_a_mouse_is_said_and_the_focus_goes_to_the_other_button(window, heard, model):
    def told(command, **state):
        heard.clear()
        changed = status()
        changed['devices'][model].update(state)
        window.service.succeeded(command, changed, model)
    name = MODEL_NAMES[model]
    page = window.mice[model]
    window.show_tab(model)
    page.show_sub('status')
    for first, second, panel in ((page.hand_back, page.take_over, False),
                                 (window.service.disable[model], window.service.enable[model], True)):
        if panel:
            window.show_tab('settings')
        first.setFocus()
        told('disable', active=False, requested=False, profile=None)
        assert focused() is second and f'Software control is off for the {name}.' in heard
        told('enable', active=False, requested=True)
        assert focused() is first
        assert f'Software control is requested for the {name}. Waiting for this mouse.' in heard
        told('enable', active=False, requested=True, error='Mouse not connected')
        assert f'Software control is requested for the {name}. Not working: Mouse not connected.' in heard
        told('enable', active=True, requested=True)
        assert focused() is first and f'Software control is on for the {name}.' in heard


def test_the_focus_stays_where_the_user_went_while_the_service_answered(window):
    window.show_tab('settings')
    window.service.status(status())
    window.service.stop_button.setFocus()
    off = status()
    off['devices'][V3].update(active=False, requested=False, profile=None)
    window.service.status(off)
    assert focused() is window.service.stop_button
    off['devices'][V3].update(active=True)  # It is being given back: Enable and Disable can both be used.
    window.service.status(off)
    for button in (window.service.enable[V3], window.service.disable[V3]):
        button.setFocus()
        window.service.status(off)
        assert focused() is button


def test_starting_and_stopping_the_service_is_said_and_moves_the_focus(window, heard):
    panel = window.service
    window.show_tab('settings')
    panel.status(status())
    panel.quit_button.setFocus()
    heard.clear()
    panel.succeeded('shutdown', None)
    assert focused() is panel.start_button and 'The background service is stopping.' in heard
    heard.clear()
    panel.succeeded('ensure-service', gui_service.ServiceStart('look'))
    assert not heard  # It has to answer first.
    panel.status(status())
    assert focused() is panel.quit_button and 'The background service is running.' in heard
    heard.clear()
    panel.status(status())
    assert not heard


def test_the_rule_preview_gives_the_focus_back_and_says_what_was_loaded(app, heard):
    dialog = RulePreviewDialog(Configuration())
    dialog.show()
    dialog.activateWindow()
    for outcome, said in ((lambda: dialog.set_windows([Window('0x1', 'firefox', 'Mail')]), '1 running windows loaded'),
                          (lambda: dialog.windows_failed('no compositor'), 'Could not read running windows')):
        dialog.load_button.setFocus()
        dialog.load_button.click()
        assert focused() is not dialog.load_button and not dialog.load_button.isEnabled()
        outcome()
        assert focused() is dialog.load_button and heard[-1].startswith(said)
    dialog.deleteLater()


def test_copying_what_is_the_same_already_says_so(window):
    window.config.profiles['default'].overrides.clear()
    assert not window.copy_control(V3, 'side_1', 'default')
    assert window.toast.message.text() == 'Side 1 is already the same on both mice' and window.toast.undo.isHidden()


@pytest.mark.parametrize('key', [Qt.Key.Key_Menu, Qt.Key.Key_F10])
def test_the_menu_key_is_about_the_current_assignment(app, isolated, monkeypatch, key):
    shared = Layers({f'side_{i}': Action('keys', keys=(f'KEY_F{i}',)) for i in range(1, 13)})
    window, store = classic_window(isolated, config_with(Profile('default', 'Everyday', shared)))
    offered = []

    def choose(menu, position):
        entry, = menu.actions()
        offered.append(entry.text())
        assert table.viewport().rect().contains(table.viewport().mapFromGlobal(position))
        return entry
    monkeypatch.setattr(gui, 'ask_menu', choose)
    try:
        window.resize(1100, 900)
        window.show()
        table = window.mapping
        row = [control for _model, control in window.mapping_rows].index('side_4')
        table.setCurrentCell(row, 1)
        table.setFocus()
        QTest.keyClick(table, key, Qt.KeyboardModifier.ShiftModifier if key == Qt.Key.Key_F10 else Qt.KeyboardModifier.NoModifier)
        here = table.visualRect(table.model().index(row, 1)).center()
        # Qt sends the Menu key as this event as well, at a place that is not in the row.
        app.sendEvent(table, QContextMenuEvent(QContextMenuEvent.Reason.Keyboard, here, table.mapToGlobal(here)))
        assert offered == ['Remove shared assignment · Side 4 · Standard']
        assert set(shared.normal) - set(store.read().profiles['default'].common.normal) == {'side_4'}
        below = table.visualRect(table.model().index(row + 2, 1)).center()
        app.sendEvent(table.viewport(), QContextMenuEvent(QContextMenuEvent.Reason.Mouse, below, table.viewport().mapToGlobal(below)))
        assert offered[1:] == ['Remove shared assignment · Side 6 · Standard']
    finally:
        close(window)


def test_alt_l_opens_the_list_of_the_mouse_on_screen_from_the_top_bar(window):
    window.show_tab(V2)
    window.tabs.buttons[V2].setFocus()
    QTest.keyClick(window, Qt.Key.Key_L, Qt.KeyboardModifier.AltModifier)
    assert focused() is window.mice[V2].customize.list and window.mice[V3].subtabs.current == 'perf'


def test_what_appears_away_from_the_focus_is_said(window, heard):
    window.mice[V3].show_sub('cust')
    page = window.mice[V3].customize
    page.toggle_list()
    heard.clear()
    page.search.setText('no such button')
    page.search.setText('no such button at all')
    assert heard == [page.empty.text()]
    failed = status()
    failed['devices'][V3] |= {'active': False, 'error': 'Another remapper holds the mouse'}
    for _ in range(2):
        tell(window, failed)
    assert len(heard) == 2 and heard[1] == window.mice[V3].banner_text.text() and 'Another remapper' in heard[1]
    failed['devices'][V3]['requested'] = True
    for seconds in (30, 29, 28):
        failed['devices'][V3]['retry_in_ms'] = seconds * 1000
        tell(window, failed)
        assert f'(retrying in {seconds} s)' in window.mice[V3].banner_text.text()
    assert len(heard) <= 3 and 'retrying in' not in ''.join(heard)
    capture = KeyCaptureButton(window)
    capture.setChecked(True)
    QTest.keyClick(capture, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
    assert heard[-1] == 'Captured Ctrl+K' and not capture.isChecked()


@pytest.mark.parametrize('entered', ['steps', 'chords', 'text', 'command', 'address', 'nothing', 'a macro from the library'])
@pytest.mark.parametrize('answer', ['Discard', 'Cancel'])
def test_escape_asks_before_it_drops_a_recording_or_a_text(app, monkeypatch, entered, answer):
    asked, button = [], getattr(QMessageBox.StandardButton, answer)
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: asked.append(args[2]) or button)
    dialog = ActionDialog(sequence(('KEY_A',), ('KEY_B',)), {}, model=V2, control='side_1')
    try:
        dialog.show()
        {'steps': lambda: dialog.macro.replace((Step('down', key='KEY_C'), Step('up', key='KEY_C'))),  # As a recording does.
         'chords': lambda: dialog.macro.typed.setText('Ctrl+B, Alt+S'),
         'text': lambda: dialog.snippet_text.setPlainText('A long answer'),
         'command': lambda: dialog.argv.setText('notify-send "Side button"'),
         'address': lambda: dialog.url.setText('https://example.com/a/long/one'),
         'nothing': lambda: dialog.kind.setCurrentIndex(0),
         'a macro from the library': lambda: dialog.macro.use(sequence(('KEY_D',)))}[entered]()
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        steps, needed = entered in ('steps', 'chords'), entered not in ('nothing', 'a macro from the library')
        assert len(asked) == needed and dialog.isVisible() is (needed and answer == 'Cancel')
        assert not needed or asked[0].startswith('Macro steps were changed here' if steps else 'Text was entered here')
        if dialog.isVisible():
            dialog.close()  # The button of the window asks the same.
            assert len(asked) == 2 and dialog.isVisible()
    finally:
        dialog.hide()
        shiboken6.delete(dialog)


def test_a_command_that_is_only_looked_at_needs_no_question(app, monkeypatch):
    monkeypatch.setattr(QMessageBox, 'question', lambda *_args: pytest.fail('asked'))
    dialog = ActionDialog(Action('launch', argv=('notify-send', 'Side button')), {}, model=V2, control='side_1')
    dialog.show()
    dialog.reject()
    assert not dialog.isVisible()
    shiboken6.delete(dialog)


@pytest.mark.parametrize('make, change, back', [
    (lambda: SettingsDialog(settings_snapshot()), lambda d: d.polling.setCurrentIndex(0),
     lambda d: d.polling.setCurrentIndex(d.polling.findData(1000))),
    (lambda: SettingsDialog(settings_snapshot(), draft=SettingsDraft(polling=500)), None,
     lambda d: d.polling.setCurrentIndex(d.polling.findData(1000))),
    (lambda: MouseProfileReview(MouseProfileDraft(snapshot(V3)), 'made', 'Made'), lambda d: d.name.setText('Mine'),
     lambda d: d.name.setText('Made')),
    (lambda: MouseProfileReview(MouseProfileDraft(snapshot(V3)), 'made', 'Made'),
     lambda d: d.choices['side_1', False].setCurrentIndex(1), lambda d: d.choices['side_1', False].setCurrentIndex(0))],
    ids=['settings', 'settings from before', 'name', 'choice'])
def test_escape_asks_before_it_drops_what_was_changed_in_a_review(app, monkeypatch, make, change, back):
    asked, buttons = [], QMessageBox.StandardButton
    replies = [buttons.Cancel, buttons.Discard]
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: asked.append(args[2]) or replies.pop(0))
    dialog = make()
    try:
        dialog.show()
        if change is not None:
            change(dialog)
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        assert len(asked) == 1 and 'not saved' in asked[0] and dialog.isVisible()
        dialog.reject()
        assert len(asked) == 2 and not dialog.isVisible()
        dialog.show()
        back(dialog)  # Nothing would be lost any more.
        dialog.reject()
        assert len(asked) == 2 and not dialog.isVisible()
    finally:
        dialog.hide()
        shiboken6.delete(dialog)


@pytest.mark.parametrize('source', ['library', 'recording'])
def test_typed_chords_are_not_replaced_without_a_question(app, monkeypatch, source):
    asked, opened, buttons = [], [], QMessageBox.StandardButton
    replies = [buttons.Cancel, buttons.Yes]
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: asked.append(args[2]) or replies.pop(0))
    monkeypatch.setattr(gui_macro_steps, 'run_dialog', lambda dialog: opened.append(dialog) or False)
    dialog = ActionDialog(Action(), {}, model=V2, control='side_1')
    try:
        act = {'library': lambda: dialog.macro.use(sequence(('KEY_D',))), 'recording': dialog.macro.record}[source]
        dialog.macro.typed.setText('Alt+H, O, A')
        act()
        assert dialog.macro.typed.text() == 'Alt+H, O, A' and not dialog.macro.count() and not opened
        assert 'the chords you typed' in asked[0] and 'the table' not in asked[0]
        act()
        assert len(asked) == 2 and bool(opened or dialog.macro.count())
        dialog.macro.build()  # That is what these were typed for.
        assert len(asked) == 2
    finally:
        dialog.hide()
        shiboken6.delete(dialog)


@pytest.mark.parametrize('column, text', [(1, 'Q'), (2, '250')])
def test_the_text_of_an_open_macro_cell_counts(app, monkeypatch, column, text):
    asked, buttons = [], QMessageBox.StandardButton
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: asked.append(args[2]) or buttons.Cancel)
    row = {1: 0, 2: 1}[column]
    dialog = ActionDialog(Action('macro', steps=(Step('down', key='KEY_C'), Step('wait', milliseconds=100),
                                                 Step('up', key='KEY_C'))), {}, model=V2, control='side_1')
    dialog.show()
    try:
        table = dialog.macro.table
        table.setCurrentCell(row, column)
        table.open_cell(row, column)
        cell = table.cell_editor()
        cell.setText(text)
        assert column == 1 or dialog.macro.read()[1] == Step('wait', milliseconds=250)
        assert dialog.macro.unsaved() and table.cell_editor() is cell and cell.text() == text
        dialog.macro.use(sequence(('KEY_D',)))
        assert len(asked) == 1 and 'the steps in the table' in asked[0]
    finally:
        dialog.hide()
        shiboken6.delete(dialog)


def test_an_open_list_of_operations_does_not_disturb_reading_the_steps(app):
    dialog = ActionDialog(Action('macro', steps=(Step('wait', milliseconds=1),)), {}, model=V2, control='side_1')
    dialog.show()
    try:
        dialog.macro.table.setCurrentCell(0, 0)
        dialog.macro.table.open_cell(0, 0)
        assert isinstance(dialog.macro.table.cell_editor(), QComboBox)
        assert dialog.macro.read() == (Step('wait', milliseconds=1),) and not dialog.macro.unsaved()
    finally:
        dialog.hide()
        shiboken6.delete(dialog)


def test_typed_chords_are_what_to_correct_after_a_step_was(app):
    dialog = ActionDialog(Action('macro', steps=(Step('wait', milliseconds=1),)), {}, model=V2, control='side_1')
    dialog.show()
    try:
        macro = dialog.macro
        present(macro.table.item(0, 2)).setText('soon')
        dialog.save()
        assert focused() is macro.table and macro.field_to_correct() is macro.table
        macro.table.item(0, 2).setText('5')
        macro.typed.setText('Ctrl+B')
        dialog.save()
        assert 'Choose Build steps' in dialog.error.text() and focused() is macro.typed
    finally:
        dialog.hide()
        shiboken6.delete(dialog)


@pytest.mark.parametrize('source', ['library', 'recording'])
def test_steps_that_were_just_built_are_not_replaced_without_a_question(app, monkeypatch, source):
    asked, opened = [], []
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: asked.append(args[2]) or QMessageBox.StandardButton.Cancel)
    monkeypatch.setattr(gui_macro_steps, 'run_dialog', lambda dialog: opened.append(dialog) or False)
    dialog = ActionDialog(Action(), {}, model=V2, control='side_1')
    try:
        macro = dialog.macro
        for chords in ('Alt+H', 'Ctrl+C, Ctrl+V'):  # Building again is how a typing mistake is corrected.
            macro.typed.setText(chords)
            assert macro.build() and not asked
        built = macro.rows()
        {'library': lambda: macro.use(sequence(('KEY_D',))), 'recording': macro.record}[source]()
        assert len(asked) == 1 and 'the steps in the table' in asked[0]
        assert macro.rows() == built and not opened
    finally:
        dialog.hide()
        shiboken6.delete(dialog)


def test_steps_that_were_saved_to_the_library_need_no_question(app, tmp_path, monkeypatch):
    library = MacroLibrary(tmp_path / 'macros.json')
    monkeypatch.setattr(QMessageBox, 'question', lambda *_args: pytest.fail('asked'))
    monkeypatch.setattr(QInputDialog, 'getText', lambda *_args, **_options: ('Mine', True))
    dialog = ActionDialog(Action('macro', steps=(Step('wait', milliseconds=1),)), {}, model=V2, control='side_1', macro_library=library)
    try:
        dialog.macro.replace((Step('down', key='KEY_C'), Step('up', key='KEY_C')))
        dialog.macro.save_to_library()
        dialog.show()
        dialog.reject()
        assert not dialog.isVisible() and [entry.name for entry in library.read().values()] == ['Mine']
    finally:
        shiboken6.delete(dialog)


@pytest.mark.parametrize('answer', ['Discard', 'Cancel'])
def test_standalone_choices_are_not_dropped_without_a_question(app, monkeypatch, answer):
    asked, button = [], getattr(QMessageBox.StandardButton, answer)
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: asked.append(args[2]) or button)
    dialog = StandaloneDialog(everyday(), V2)
    try:
        dialog.show()
        dialog.choose(Action('disabled'))
        dialog.choose(None)  # As it was.
        dialog.reject()
        assert not asked and not dialog.isVisible()
        dialog.show()
        dialog.choose(Action('disabled'))
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        assert len(asked) == 1 and dialog.isVisible() is (answer == 'Cancel')
        dialog.show()
        dialog.save()
        assert len(asked) == 1 and not dialog.isVisible()
    finally:
        dialog.hide()
        shiboken6.delete(dialog)
