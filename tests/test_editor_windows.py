"""What both editor windows do through their shared code: save, undo, settle outside changes, and report."""
from copy import deepcopy
import json
import threading
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFrame, QInputDialog, QLabel, QMessageBox, QPushButton
import shiboken6

from gillete import (gui, gui_a, gui_a_dpi, gui_a_parts, gui_diagnostics, gui_editor_window, gui_hardware, gui_profile_actions,
                     gui_tray, profile_selection)
from gillete.device_prefs import DevicePreferences, preference_path
from gillete.devices import Device
from gillete.gui_a_parts import Toast
from gillete.durable import journal_directory
from gillete.gui_applications import ApplicationPicker
from gillete.gui_editor_window import GONE, REMOVED, SAVED_AGAIN
from gillete.gui_jobs import HardwareJob
from gillete.gui_rules import RELOADED
from gillete.gui_service import ServiceStart
from gillete.gui_startup import StartupPanel
from gillete.macro_library import library_path
from gillete.model import Action, ConfigurationError, Layers, MODEL_CONTROLS, MODELS, Profile, sequence
from gillete.profile_selection import Selection
from gillete.profile_transfer import export_document, read_bundle, write_export
from gillete.profiles import Configuration, Rule, Window
from gillete.startup import AutostartEntry
from gui_helpers import (answer_rules_question, classic_window, close, config_with, edit_elsewhere, everyday, KEY, lock_out,
                         open_window, status, wait_for)
from mouse_helpers import snapshot
from narrowing import present

V2, V3 = MODELS


def pin_elsewhere(store):
    """What a button that switches profiles does: the service saves the pin."""
    edit_elsewhere(store, lambda config: config.pinned.update({V3: 'work'}))


def says(window, message, *, error):
    assert window.toast.isVisibleTo(window) and window.toast.message.text() == message
    assert window.toast.dismiss.isVisibleTo(window) is error


# ---- profiles ---------------------------------------------------------------------------------

def test_new_rename_duplicate_default_and_delete_are_the_same_in_both_windows(editor, monkeypatch):
    window, store, actions = editor.window, editor.store, editor.actions
    names = ['Game', 'Racing']
    monkeypatch.setattr(QInputDialog, 'getText', lambda *_args, **_options: (names.pop(0), True))
    monkeypatch.setattr(QMessageBox, 'question', lambda *_args: QMessageBox.StandardButton.Yes)
    actions.new_profile()
    made = actions.chosen
    assert store.read().profiles[made].name == 'Game'
    says(window, 'Created “Game”', error=False)
    actions.rename()
    assert store.read().profiles[made].name == 'Racing' and actions.chosen == made
    says(window, 'Renamed to “Racing”', error=False)
    actions.make_default(V3, made)
    assert store.read().defaults == {V2: 'default', V3: made}
    says(window, '“Racing” is the default on the Naga V3 Pro now', error=False)
    window.toast.undo.click()
    assert store.read().defaults == {V2: 'default', V3: 'default'}
    actions.duplicate()
    copied = actions.chosen
    assert copied != made and len(store.read().profiles) == 4
    says(window, 'Profile copied; 0 window rules copied, turned off.', error=False)
    name = window.config.profiles[copied].name
    actions.delete()
    assert copied not in store.read().profiles and window.config == store.read()
    says(window, f'Deleted “{name}”', error=False)


def test_a_profile_whose_rule_was_only_removed_in_the_table_is_not_deleted_yet(editor, monkeypatch):
    """The saved rule still uses it, and a save of the profiles would be refused for a reason nobody sees."""
    window, store, actions = editor.window, editor.store, editor.actions
    told = []
    monkeypatch.setattr(QMessageBox, 'information', lambda *args: told.append(args[1:]))
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: pytest.fail('Asked about a delete that cannot be done'))
    edit_elsewhere(store, lambda config: config.rules.append(Rule('work', app_class='editor')))
    window.reload_from_disk()
    actions.choose('work')
    actions.rules.removeRow(0)
    actions.delete()
    assert told == [('Profile is in use', 'Remove this profile’s window rules and save the rules before deleting it.')]
    actions.rules.load(window.config.rules)
    assert 'work' in store.read().profiles


def test_a_profile_deleted_elsewhere_gives_way_to_the_one_the_mouse_uses(editor):
    window, store = editor.window, editor.store

    def add(config):
        config.profiles['game'] = Profile('game', 'Game')
        config.defaults[V3] = 'work'
    edit_elsewhere(store, add)
    window.reload_from_disk()
    if editor.classic:
        window.model.setCurrentIndex(window.model.findData(V3))
        window.choose('game')
    else:
        window.mice[V3].picker.setCurrentIndex(window.mice[V3].picker.findData('game'))
        window.service.last = None  # Otherwise the page goes on to the profile that runs.
    edit_elsewhere(store, lambda config: config.profiles.pop('game'))
    window.reload_from_disk()
    shown = window.current().id if editor.classic else window.mice[V3].profile_id()
    assert shown == 'work'
    page = 'This window' if editor.classic else 'The Naga V3 Pro page'
    says(window, f'“Game” was deleted. {page} shows “Writing” now.', error=False)


def test_a_profile_in_use_is_not_deleted_and_what_uses_it_is_named(editor, monkeypatch):
    window, store, actions = editor.window, editor.store, editor.actions
    told, link = [], Action('profile', target='work')
    monkeypatch.setattr(QMessageBox, 'information', lambda *args: told.append(args[1:]))

    def use(config):
        config.defaults[V3], config.pinned[V2] = 'work', 'work'
        config.profiles['default'].common.shifted['side_4'] = link
        config.profiles['default'].overrides[V3].normal['ring_finger'] = link
        config.profiles['work'].common.normal['side_1'] = link  # Its own button does not keep it.
    edit_elsewhere(store, use)
    window.reload_from_disk()
    actions.choose('work')
    actions.delete()
    assert told == [('Profile is in use', ('“Writing” can be deleted once nothing uses it any more. It is\n\n'
                     '• the default on the Naga V3 Pro\n• pinned on the Naga V2 HyperSpeed\n'
                     '• the target of Side 4 (Both mice, HyperShift) in “Everyday”\n'
                     '• the target of Ring finger (Naga V3 Pro, Standard) in “Everyday”'))]

    def many(config):
        config.profiles['default'].common.normal.update({f'side_{number}': link for number in range(1, 13)})
    edit_elsewhere(store, many)
    window.reload_from_disk()
    actions.delete()
    assert told[1][1].endswith('\nand 6 more') and told[1][1].count('•') == 10 and 'work' in store.read().profiles

    def release(config):
        config.defaults[V3] = 'default'
        config.pinned.clear()
        config.profiles['default'] = everyday()
    edit_elsewhere(store, release)
    window.reload_from_disk()
    monkeypatch.setattr(QMessageBox, 'question', lambda *_args: QMessageBox.StandardButton.Yes)
    actions.delete()
    assert len(told) == 2 and set(store.read().profiles) == {'default'}


@pytest.mark.parametrize('operation', ['new_profile', 'rename'])
def test_a_name_is_offered_again_when_it_could_not_be_saved(editor, monkeypatch, operation):
    offered, warned, let_through = [], [], lock_out(editor.store, monkeypatch)

    def ask(*_args, text):
        offered.append(text)
        if len(offered) == 2:
            let_through()
        return 'A long name nobody wants to type twice', True
    monkeypatch.setattr(QInputDialog, 'getText', ask)
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warned.append(args[2]))
    editor.actions.choose('work')
    getattr(editor.actions, operation)()
    assert warned == ['Profiles are being saved by another program; try again']
    assert offered == ['Writing' if operation == 'rename' else '', 'A long name nobody wants to type twice']
    names = [profile.name for profile in editor.store.read().profiles.values()]
    assert names.count(offered[1]) == 1 and len(names) == (2 if operation == 'rename' else 3)


@pytest.mark.parametrize('elsewhere', ['renamed', 'deleted'])
def test_a_rename_that_meets_another_change_of_that_profile(editor, monkeypatch, elsewhere):
    store, offered, warned = editor.store, [], []

    def change(config):
        if elsewhere == 'deleted':
            del config.profiles['work']
        else:
            config.profiles['work'].name = 'Theirs'

    def ask(*_args, text):
        offered.append(text)
        if len(offered) == 1:
            edit_elsewhere(store, change)
        return 'Mine', True
    monkeypatch.setattr(QInputDialog, 'getText', ask)
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warned.append(args[2]))
    editor.actions.choose('work')
    editor.actions.rename()
    assert warned == [RELOADED]  # Then saving it once more replaces the other name.
    assert offered == (['Writing'] if elsewhere == 'deleted' else ['Writing', 'Mine'])
    assert {profile.name for profile in store.read().profiles.values()} == (
        {'Everyday'} if elsewhere == 'deleted' else {'Everyday', 'Mine'})


def test_a_layer_that_the_other_mouse_switches_needs_no_trigger_of_its_own(editor):
    window, store = editor.window, editor.store

    def fill(config):
        config.profiles['default'].overrides[V2] = Layers(normal={control: Action('disabled') for control in MODEL_CONTROLS[V2]})
    edit_elsewhere(store, fill)
    window.reload_from_disk()

    def assign_shifted():
        return window.edit_profile('default', lambda profile: profile.overrides[V2].shifted.update(side_1=KEY('F9')), models=(V2,))

    def shown():
        if editor.classic:
            return window.shift_status.text()
        return next(label.text() for label in window.mice[V2].findChildren(QLabel) if 'what buttons do while' in label.text()
                    or 'can’t be reached' in label.text())

    def service_says(state):
        window.service.last = state
        window.service.updated.emit(state)
    if editor.classic:
        window.model.setCurrentIndex(window.model.findData(V2))
    else:
        window.mice[V2].findChild(gui_a_parts.LayerChoice).buttons['hs'].click()
    service_says(status())
    with pytest.raises(ConfigurationError, match='Assign HyperShift to a button'):
        assign_shifted()
    service_says(status() | {'inter_device_hypershift': True})
    assert assign_shifted() and 'other mouse' in shown()
    service_says(status() | {'inter_device_hypershift': False})
    assert 'other mouse' not in shown()
    # Without a service: as saved.
    preferences = DevicePreferences(preference_path(store.path))
    preferences.set_inter_device_hypershift(True)
    preferences.save()
    service_says(None)
    window.follow_shared_layer()
    assert 'other mouse' in shown()


def test_a_profile_removed_elsewhere_stays_removed_when_its_deletion_here_conflicts(editor, monkeypatch):
    window, store, actions = editor.window, editor.store, editor.actions
    warned = []
    monkeypatch.setattr(QMessageBox, 'question', lambda *_args: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warned.append(args[-1]))
    actions.choose('work')
    edit_elsewhere(store, lambda config: config.profiles.pop('work'))
    actions.delete()
    assert warned == [RELOADED]
    assert set(window.config.profiles) == set(store.read().profiles) == {'default'}


def test_the_profiles_shown_are_saved_again_when_the_file_was_removed(editor, monkeypatch):
    window, store, actions = editor.window, editor.store, editor.actions
    monkeypatch.setattr(QInputDialog, 'getText', lambda *_args, **_options: ('Game', True))
    edit_elsewhere(store, lambda config: config.startup_models.append(V3))
    window.reload_from_disk()
    mappings = store.read().profiles['default'].json()
    store.path.unlink()
    window.reload_from_disk()  # As after a pin.
    says(window, GONE, error=True)
    assert set(window.config.profiles) == {'default', 'work'} and window.startup.mice[V3].isChecked()
    actions.new_profile()
    says(window, SAVED_AGAIN + ' Created “Game”', error=False)
    saved = store.read()
    assert {profile.name for profile in saved.profiles.values()} == {'Everyday', 'Writing', 'Game'}
    assert saved.profiles['default'].json() == mappings and saved == window.config
    store.path.unlink()
    window.startup.mice[V2].setChecked(True)
    window.startup.save_mice()
    assert store.read().startup_models == [V2, V3] and len(store.read().profiles) == 3


def test_that_the_profiles_were_saved_again_is_told_together_with_how_the_edit_went(editor):
    window, store = editor.window, editor.store
    store.path.unlink()
    window.commit(lambda config: None)
    window.say('Not added: the macro is too long', error=True)
    says(window, SAVED_AGAIN + ' Not added: the macro is too long', error=True)
    QApplication.processEvents()  # And only once.
    says(window, SAVED_AGAIN + ' Not added: the macro is too long', error=True)
    window.say('Saved')
    says(window, 'Saved', error=False)
    store.path.unlink()
    window.commit(lambda config: None)  # Nobody says how it went.
    assert wait_for(lambda: window.toast.message.text() == SAVED_AGAIN)


def test_a_draft_does_not_overwrite_what_the_window_has_already_loaded(editor, monkeypatch):
    """The profiles were loaded again for another reason, such as a pin, while the draft stood there."""
    window, store, panel = editor.window, editor.store, editor.window.startup
    refused = 'Not saved: ' + RELOADED

    def change(config):
        config.emergency_shortcut, config.startup_models = 'Ctrl+Alt+F1', [V2]
    panel.stop_key.setCurrentText('F5')
    panel.mice[V3].setChecked(True)
    edit_elsewhere(store, change)
    window.reload_from_disk()
    assert panel.unsaved() == ['startup mouse choices', 'emergency shortcut']
    let_go = lock_out(store, monkeypatch)
    panel.save_stop()  # Refused as changed before the busy file is even tried.
    assert panel.stop_result.text() == refused
    panel.save_stop()
    assert 'being saved by another program' in panel.stop_result.text()
    let_go()
    panel.save_mice()
    assert panel.result.text() == refused
    assert store.read().emergency_shortcut == 'Ctrl+Alt+F1' and store.read().startup_models == [V2]
    panel.save_stop()
    panel.save_mice()
    assert store.read().emergency_shortcut == panel.chord() and store.read().startup_models == [V3]
    assert panel.chord().endswith('F5') and not panel.unsaved()


def test_a_draft_that_was_saved_elsewhere_too_is_not_unsaved_any_more(editor):
    window, store, panel = editor.window, editor.store, editor.window.startup
    panel.mice[V3].setChecked(True)
    edit_elsewhere(store, lambda config: setattr(config, 'startup_models', [V3]))
    window.reload_from_disk()
    assert not panel.unsaved()
    panel.mice[V2].setChecked(True)
    panel.save_mice()  # It was seen, so this is no reason to refuse.
    assert store.read().startup_models == [V2, V3]


@pytest.mark.parametrize('shown', ['in the window', 'alone'])
def test_startup_choices_that_changed_elsewhere_are_not_overwritten(editor, shown, tmp_path):
    window, store = editor.window, editor.store
    panel = window.startup if shown == 'in the window' else StartupPanel(
        store, entry=AutostartEntry(store.path, path=tmp_path / 'autostart/gillete.desktop'))
    refused = 'Not saved: ' + RELOADED
    edit_elsewhere(store, lambda config: setattr(config, 'emergency_shortcut', 'Ctrl+Alt+F1'))
    panel.stop_key.setCurrentText('F5')
    panel.save_stop()
    assert store.read().emergency_shortcut == 'Ctrl+Alt+F1' and panel.stop_result.text() == refused
    assert panel.chord().endswith('F5')  # What was entered is still there, and choosing Save again means it.
    panel.save_stop()
    assert store.read().emergency_shortcut == panel.chord() and panel.stop_result.text().startswith('Saved')
    edit_elsewhere(store, lambda config: setattr(config, 'startup_models', [V2]))
    panel.mice[V3].setChecked(True)
    panel.save_mice()
    assert store.read().startup_models == [V2] and panel.result.text() == refused
    assert panel.unsaved() == ['startup mouse choices']
    panel.save_mice()
    assert store.read().startup_models == [V3] and not panel.unsaved()
    edit_elsewhere(store, lambda config: setattr(config, 'emergency_shortcut', 'Ctrl+Alt+F2'))
    panel.mice[V2].setChecked(True)
    panel.save_mice()  # A change to something else is no reason to refuse.
    assert store.read().startup_models == [V2, V3] and store.read().emergency_shortcut == 'Ctrl+Alt+F2'
    if panel is not window.startup:
        window.reload_from_disk()
        panel.deleteLater()


def test_an_edit_does_not_undo_what_was_changed_in_the_file_by_hand(editor, monkeypatch):
    """A text editor, or a folder that is synchronized, leaves the revision as it was."""
    window, store, actions = editor.window, editor.store, editor.actions
    monkeypatch.setattr(QInputDialog, 'getText', lambda *_args, **_options: ('Game', True))
    text = json.loads(store.path.read_text())
    revision = text['revision']
    text['profiles'].append(Profile('hand', 'By hand').json())
    store.path.write_text(json.dumps(text))
    actions.new_profile()
    assert {profile.name for profile in store.read().profiles.values()} == {'Everyday', 'Writing', 'By hand', 'Game'}
    assert store.read().revision == revision + 1 and window.config == store.read()


@pytest.mark.parametrize('choice', ['work', None])
def test_a_pin_saves_the_profiles_shown_again_when_their_file_was_removed(editor, monkeypatch, tmp_path, choice):
    async def absent(*_args, **_options):
        raise FileNotFoundError
    monkeypatch.setattr(profile_selection, 'request', absent)
    monkeypatch.setattr(profile_selection, 'socket_path', lambda: tmp_path / 'runtime/control.sock')
    window, store = editor.window, editor.store
    vars(window.service).pop('send', None)  # open_window has a stand-in for it.
    edit_elsewhere(store, lambda config: (config.pinned.update({V3: 'default'}), config.startup_models.append(V2)))
    window.reload_from_disk()
    before = store.read()
    store.path.unlink()
    window.populate_tray_menu()
    submenu = next(action.menu() for action in window.tray_menu.actions() if action.text().startswith('Naga V3 Pro'))
    offered = {action.data(): action for action in submenu.actions() if action.data()}
    assert set(offered) == {'automatic', 'default', 'work'}
    offered[choice or 'automatic'].trigger()
    assert wait_for(lambda: window.service.job is None)
    saved = store.read()
    assert saved.pinned == ({V3: choice} if choice else {}) and saved == window.config
    assert (saved.profiles, saved.startup_models) == (before.profiles, [V2])
    pinned = '“Writing” is pinned on the Naga V3 Pro.' if choice else 'The Naga V3 Pro chooses its profile automatically.'
    says(window, f'{SAVED_AGAIN} {pinned} That starts with the background service, which is not running.', error=False)
    store.path.unlink()
    lock_out(store, monkeypatch)
    window.select_pin(V3, 'default')
    says(window, 'Choosing the profile failed: Profiles are being saved by another program; try again', error=True)
    assert window.service.job is None and set(window.config.profiles) == {'default', 'work'}


def test_an_export_has_the_profile_shown_when_the_file_was_removed(editor, monkeypatch, tmp_path):
    path = tmp_path / 'exported.json'
    monkeypatch.setattr(gui_profile_actions.QFileDialog, 'getSaveFileName', lambda *_args: (str(path), ''))
    shown = editor.store.read().profiles['default']
    editor.store.path.unlink()
    editor.actions.choose('default')
    editor.actions.export_profile()
    assert [profile.json() for profile in read_bundle(path).profiles.values()] == [shown.json()]


def test_an_import_is_refused_when_the_profiles_changed_while_it_was_reviewed(editor, monkeypatch, tmp_path):
    window, store, path, warned = editor.window, editor.store, tmp_path / 'game.json', []
    game = Profile('shared', 'Game')
    write_export(path, export_document(Configuration({'shared': game}, dict.fromkeys(MODELS, 'shared')), 'shared'))
    monkeypatch.setattr(gui_profile_actions.QFileDialog, 'getOpenFileName', lambda *_args: (str(path), ''))
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warned.append(args[1:]))

    def review(_dialog):
        edit_elsewhere(store, lambda config: config.profiles.update(other=Profile('other', 'Game')))
        window.reload_from_disk()  # As after a pin.
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(gui_profile_actions.ImportPreview, 'exec', review)
    editor.actions.import_profile()
    assert warned == [('Import failed', RELOADED)]
    assert [profile.name for profile in store.read().profiles.values()] == ['Everyday', 'Writing', 'Game']


def test_the_rule_table_loads_as_one_change_and_counts_rules_by_profile(editor):
    table, changes = editor.actions.rules, []
    table.changed.connect(lambda: changes.append(table.rowCount()))
    table.load([Rule('default', 'one'), Rule('work', 'two'), Rule('default', 'three'), Rule('work', 'four')])
    assert changes == [4] and not table.dirty()
    table.item(3, 5).setText('high')
    with pytest.raises(ConfigurationError, match='Writing · Rule 2: Enter a whole number'):
        table.rules()
    table.load(table.loaded)
    assert table.text(3, 5) == '0' and not table.dirty()
    table.load([])


def test_a_rule_can_choose_the_profiles_as_they_are_now(editor):
    window, store, table = editor.window, editor.store, editor.actions.rules
    edit_elsewhere(store, lambda config: config.rules.append(Rule('work', 'editor')))
    window.reload_from_disk()

    def rename_and_add(config):
        config.profiles['work'].name = 'Prose'
        config.profiles['game'] = Profile('game', 'Game')
    edit_elsewhere(store, rename_and_add)
    window.reload_from_disk()
    box = table.owner_box(0)
    assert [box.itemText(index) for index in range(box.count())] == ['Everyday', 'Prose', 'Game']
    assert box.currentText() == 'Prose' and not table.dirty()


def test_a_deleted_profile_leaves_no_undo_and_no_tuning_for_an_imported_one(editor, monkeypatch, tmp_path):
    window, store, actions = editor.window, editor.store, editor.actions
    path, tuned = tmp_path / 'work.json', preference_path(store.path)
    write_export(path, export_document(store.read(), 'work'))
    monkeypatch.setattr(QMessageBox, 'question', lambda *_args: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(gui_profile_actions.QFileDialog, 'getOpenFileName', lambda *_args: (str(path), ''))
    monkeypatch.setattr(gui_profile_actions.ImportPreview, 'exec', lambda _dialog: QDialog.DialogCode.Accepted)
    preferences = DevicePreferences(tuned)
    for identifier in ('default', 'work'):
        preferences.set_profile_polling(V3, identifier, 125)
        preferences.set_profile_sensitivity(V2, identifier, 60)
    preferences.save()

    def assign(profile):
        profile.common.normal['side_3'] = KEY('F3')
    assert window.edit_profile('work', assign) and window.undo_state
    actions.choose('work')
    actions.delete()
    assert window.undo_state is None and wait_for(lambda: not window.findChildren(HardwareJob))
    left = DevicePreferences(tuned)
    left.load()
    assert left.profile_polling(V3) == {'default': 125} and left.profile_sensitivity(V2) == {'default': 60}
    actions.import_profile()
    assert store.read().profiles['work'].common.normal == {} and window.undo_state is None


def test_an_export_suggests_a_file_name(editor, monkeypatch):
    suggested = []
    edit_elsewhere(editor.store, lambda config: setattr(config.profiles['work'], 'name', 'Work/Home'))
    editor.window.reload_from_disk()
    editor.actions.choose('work')
    monkeypatch.setattr(gui_profile_actions.QFileDialog, 'getSaveFileName', lambda *args: (suggested.append(args[2]), ('', ''))[1])
    editor.actions.export_profile()
    assert suggested == ['Work-Home.json']


@pytest.mark.parametrize('meanwhile', ['the same button', 'an override'])
def test_the_classic_window_says_what_a_button_does_now_after_a_change_elsewhere(app, isolated, monkeypatch, meanwhile):
    window, store = classic_window(isolated, config_with(Profile('default', 'Everyday', Layers({'side_1': KEY('F1')}))))
    notes = []

    def elsewhere(config):
        profile = config.profiles['default']
        if meanwhile == 'an override':
            profile.overrides[V2] = Layers({'side_1': KEY('F9')})
        else:
            profile.common.normal['side_1'] = KEY('F8')

    def fill_in(dialog):
        note = dialog.layout().itemAt(0).widget()
        notes.append(note.text())
        edit_elsewhere(store, elsewhere)
        dialog.keys.setText('F5')
        dialog.save()
        notes.append(note.text())
        if dialog.result() != dialog.DialogCode.Accepted:
            dialog.save()
        return dialog.result()
    monkeypatch.setattr(gui, 'run_dialog', fill_in)
    try:
        window.model.setCurrentIndex(window.model.findData(V2))
        window.scope.setCurrentIndex(window.scope.findData('common'))
        window.edit_selected_control('side_1', False)
        assert 'F1' in notes[0] and store.read().profiles['default'].common.normal['side_1'] == KEY('F5')
        if meanwhile == 'an override':
            assert window.toast.message.text().endswith('has its own override, so it does not reach it.')
        else:
            assert 'F8' in notes[1] and window.toast.message.text() == gui.SAVED
    finally:
        close(window)


def test_choosing_the_default_that_is_shown_says_when_another_one_was_saved(editor, monkeypatch):
    window, store, actions, warned = editor.window, editor.store, editor.actions, []
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warned.append(args[1:]))
    before = store.path.read_bytes()
    actions.make_default(V2, 'default')
    assert warned == [] and store.path.read_bytes() == before and window.toast.isHidden()
    edit_elsewhere(store, lambda config: config.defaults.update({V2: 'work'}))
    actions.make_default(V2, 'default')
    assert warned == [('Not saved', RELOADED)] and window.config == store.read()
    actions.make_default(V2, 'default')  # Now that the change was shown.
    assert store.read().defaults[V2] == 'default' and len(warned) == 1


def test_a_failed_save_puts_every_edit_back_and_says_why(editor, monkeypatch):
    window, store, actions = editor.window, editor.store, editor.actions
    warned, before = [], store.read()
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warned.append(args[1:]))

    def full(*_args, **_options):
        raise OSError('Disk full')
    monkeypatch.setattr(store, 'save', full)
    actions.make_default(V2, 'work')
    assert warned == [('Not saved', 'Disk full')]
    assert window.config == before == store.read()


@pytest.mark.parametrize('operation', ['new', 'rename', 'duplicate', 'default', 'delete', 'import'])
def test_a_profile_pinned_elsewhere_does_not_stop_an_edit_of_the_profiles(editor, monkeypatch, tmp_path, operation):
    window, store, actions = editor.window, editor.store, editor.actions
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: pytest.fail('warned: ' + args[-1]))
    monkeypatch.setattr(QMessageBox, 'question', lambda *_args: pin_elsewhere(store) or QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QInputDialog, 'getText', lambda *_args, **_options: pin_elsewhere(store) or ('Game', True))
    path = tmp_path / 'profile.json'
    write_export(path, export_document(Configuration({'shared': Profile('shared', 'Shared')}, dict.fromkeys(MODELS, 'shared')), 'shared'))
    monkeypatch.setattr(gui_profile_actions.QFileDialog, 'getOpenFileName', lambda *_args: (str(path), ''))
    monkeypatch.setattr(gui_profile_actions.ImportPreview, 'exec', lambda _dialog: pin_elsewhere(store) or QDialog.DialogCode.Accepted)
    if operation == 'delete':
        edit_elsewhere(store, lambda config: config.profiles.update(spare=Profile('spare', 'Spare')))
        window.reload_from_disk()
    actions.choose({'delete': 'spare'}.get(operation, 'work'))
    if operation in ('duplicate', 'default'):
        pin_elsewhere(store)
    {'new': actions.new_profile, 'rename': actions.rename, 'duplicate': actions.duplicate, 'delete': actions.delete,
     'default': lambda: actions.make_default(V2, 'work'), 'import': actions.import_profile}[operation]()
    saved = store.read()
    names = sorted(profile.name for profile in saved.profiles.values())
    assert names == {'new': ['Everyday', 'Game', 'Writing'], 'rename': ['Everyday', 'Game'], 'default': ['Everyday', 'Writing'],
                     'duplicate': ['Everyday', 'Writing', 'Writing copy'], 'delete': ['Everyday', 'Writing'],
                     'import': ['Everyday', 'Shared', 'Writing']}[operation]
    assert saved.defaults[V2] == ('work' if operation == 'default' else 'default')
    assert saved.pinned == {V3: 'work'} and window.config == saved
    if operation in ('new', 'rename', 'duplicate', 'import'):
        assert saved.profiles[actions.chosen].name in ('Game', 'Writing copy', 'Shared')


def test_a_profile_name_that_is_too_long_is_refused_with_the_limit(editor, monkeypatch):
    told, before = [], editor.store.read()
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: told.append(args[1:]))
    offered = []

    def answer(*_args, text):
        offered.append(text)
        return ('x' * 257, True) if len(offered) % 2 else ('', False)  # Too long, then Cancel.
    monkeypatch.setattr(QInputDialog, 'getText', answer)
    editor.actions.new_profile()
    editor.actions.rename()
    assert told == [(title, 'Use at most 256 characters for the name.') for title in ('New profile', 'Rename profile')]
    assert offered[1] == offered[3] == 'x' * 257  # It can be corrected.
    assert editor.store.read() == before


def test_an_export_has_what_is_saved_even_when_this_window_has_not_seen_it(editor, monkeypatch, tmp_path):
    editor.actions.choose('default')
    edit_elsewhere(editor.store, lambda config: config.profiles['default'].common.normal.update({'side_7': KEY('F7')}))
    path = tmp_path / 'export.json'
    monkeypatch.setattr(gui_profile_actions.QFileDialog, 'getSaveFileName', lambda *_args: (str(path), ''))
    editor.actions.export_profile()
    assert read_bundle(path).profiles['default'].common.normal['side_7'] == KEY('F7')


@pytest.mark.parametrize('way', ['itself', 'a link to it'])
@pytest.mark.parametrize('target', ['profiles', 'macros', 'devices', 'journal'])
def test_an_export_or_a_backup_never_replaces_a_file_gillete_uses(editor, monkeypatch, tmp_path, target, way):
    window, refused = editor.window, []
    own = {'profiles': window.store.path, 'macros': library_path(window.store.path),
           'devices': preference_path(window.store.path), 'journal': journal_directory() / 'settings-1.json'}[target]
    own.parent.mkdir(parents=True, exist_ok=True)
    if target != 'profiles':
        own.write_text('{}')
    before, path = own.read_bytes(), own
    if way != 'itself':
        path = tmp_path / 'link.json'
        path.symlink_to(own)
    monkeypatch.setattr(gui_profile_actions.QFileDialog, 'getSaveFileName', lambda *_args: (str(path), ''))
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: refused.append(args[1:]))
    window.hardware.snapshot = snapshot(V2)
    editor.actions.export_profile()
    window.hardware.backup_slot()
    assert own.read_bytes() == before
    assert [title for title, _why in refused] == ['Export failed', 'Backup failed']
    assert all(str(path) in why and 'Choose another' in why for _title, why in refused)


def test_a_rule_whose_profile_is_gone_is_shown_and_not_previewed(editor, monkeypatch):
    window, actions = editor.window, editor.actions
    warned = []
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warned.append(args[1]))
    actions.add_rule(Rule('work', app_class='writer'))
    window.config.profiles.pop('work')
    actions.preview_rules()
    assert warned == ['Invalid rule']
    actions.rules.item(0, 5).setText('high')
    assert not actions.save_rules() and actions.rules.currentColumn() == 5
    assert warned == ['Invalid rule'] * 2
    window.reload_from_disk()  # Keeps the unsaved rule.
    assert actions.rules.rowCount() == 1 and 'work' in window.config.profiles
    actions.choose('work')
    window.show_profiles()
    actions.rules.setCurrentCell(0, 1)
    actions.remove_rule()
    assert not actions.rules.dirty()


@pytest.mark.parametrize('cells, column, message', [
    ({5: 'high'}, 5, 'Enter a whole number from -10000 to 10000 for priority.'),
    ({1: '', 5: 'high'}, 5, 'Enter a whole number from -10000 to 10000 for priority.'),
    ({5: '10001'}, 5, 'Enter a whole number from -10000 to 10000 for priority.'),
    ({1: ''}, 1, 'Rules need a profile and at least one window condition'),
    ({2: 'x' * 4097}, 2, 'The title of a rule can have at most 4096 characters')])
def test_a_mistake_in_a_rule_is_named_and_its_cell_chosen(editor, monkeypatch, cells, column, message):
    window, actions, warned = editor.window, editor.actions, []
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warned.append(args[2]))
    actions.choose('work')
    actions.add_rule(Rule('work', app_class='writer'))
    for index, text in cells.items():
        actions.rules.item(0, index).setText(text)
    assert not actions.save_rules()
    assert warned == [f'Writing · Rule 1: {message}'] and actions.rules.currentColumn() == column
    actions.rules.load([])
    window.show_profiles()


def test_a_window_title_too_long_for_a_rule_is_refused_with_the_reason(editor, monkeypatch):
    """Each * and [ in a title takes three characters in a pattern. It raised out of the click."""
    window, actions = editor.window, editor.actions

    def choose(picker):
        picker.match_title.setChecked(True)
        picker.table.selectRow(0)
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(ApplicationPicker, 'exec', choose)
    actions.choose('work')
    actions.applications_loaded([Window('0x1', 'writer', '*' * 1400, '/usr/bin/writer')], 'work')
    says(window, 'No window rule was added. The title of a rule can have at most 4096 characters.', error=True)
    assert actions.rules.rowCount() == 0


def test_undoing_a_default_whose_profile_is_gone_says_so(editor, monkeypatch):
    window, store, actions = editor.window, editor.store, editor.actions
    actions.make_default(V2, 'work')
    edit_elsewhere(store, lambda config: (config.defaults.update({V3: 'work'}), config.profiles.pop('default')))
    window.reload_from_disk()
    actions.make_default(V2, 'default')  # What Undo does.
    says(window, 'That profile was deleted in the meantime. The default on the Naga V2 HyperSpeed is still “Writing”.', error=True)
    assert store.read().defaults[V2] == 'work'


@pytest.mark.parametrize('button', ['Use saved', 'Replace'])
def test_a_pin_while_the_question_about_the_rules_is_open_is_not_forgotten(editor, monkeypatch, button):
    """The tray stays usable then, and the window went back to what it had read before the pin."""
    window, store, actions = editor.window, editor.store, editor.actions
    outside = [Rule('default', app_class='steam')]
    edit_elsewhere(store, lambda config: setattr(config, 'rules', outside))

    def answer(box):
        pin_elsewhere(store)
        next(b for b in box.buttons() if b.text() == button).click()
        return 0
    monkeypatch.setattr(QMessageBox, 'exec', answer)
    actions.add_rule(Rule('work', app_class='writer'))
    window.reload_from_disk()
    saved = store.read()
    assert window.config == saved and saved.pinned
    assert saved.rules == (outside if button == 'Use saved' else [Rule('work', app_class='writer')]) == actions.rules.rules()
    assert not actions.rules.dirty()


def test_a_rule_whose_profile_was_deleted_elsewhere_says_so_and_can_be_given_another(editor, monkeypatch):
    monkeypatch.setattr(QMessageBox, 'warning', lambda *_args: None)
    editor.actions.add_rule(Rule('work', app_class='writer'))
    edit_elsewhere(editor.store, lambda config: config.profiles.pop('work'))
    editor.window.reload_from_disk()
    rules = editor.actions.rules
    assert rules.owner(0) == 'work' and rules.owner_box(0).currentText() == 'Missing profile'
    rules.owner_box(0).setCurrentIndex(rules.owner_box(0).findData('default'))
    assert editor.actions.save_rules() and editor.store.read().rules == [Rule('default', app_class='writer')]


def test_quitting_does_not_go_on_when_the_rules_could_not_be_saved(editor, monkeypatch):
    warned = []
    monkeypatch.setattr(QMessageBox, 'question', lambda *_args: QMessageBox.StandardButton.Save)
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warned.append(args[1]))
    editor.actions.add_rule(Rule('default', app_class='writer'))
    let_through = lock_out(editor.store, monkeypatch)
    assert not editor.actions.save_rules() and 'rules saved' not in editor.window.toast.message.text()
    assert not editor.window.confirm_quit()
    assert warned == ['Cannot save rules'] * 2 and editor.actions.rules.dirty()
    let_through()
    assert editor.window.confirm_quit() and editor.store.read().rules == [Rule('default', app_class='writer')]


def test_rules_are_saved_over_an_unrelated_change_made_elsewhere(editor):
    editor.actions.add_rule(Rule('default', app_class='writer'))
    pin_elsewhere(editor.store)
    assert editor.actions.save_rules()
    saved = editor.store.read()
    assert saved.rules == [Rule('default', app_class='writer')] and saved.pinned == {V3: 'work'}


def test_a_draft_with_a_faulty_row_that_is_to_replace_the_saved_rules_waits_until_it_is_right(editor, monkeypatch):
    answer_rules_question(monkeypatch, 'Replace')
    rules = editor.actions.rules
    editor.actions.add_rule(Rule('default', app_class='writer'))
    rules.item(0, 5).setText('high')
    edit_elsewhere(editor.store, lambda config: config.rules.append(Rule('work', app_class='elsewhere')))
    editor.window.reload_from_disk()
    assert rules.rowCount() == 1 and rules.text(0, 5) == 'high'
    assert editor.store.read().rules == [Rule('work', app_class='elsewhere')]
    rules.item(0, 5).setText('1')
    assert editor.actions.save_rules()
    assert editor.store.read().rules == [Rule('default', app_class='writer', priority=1)]


# ---- edits that meet a change made elsewhere ----------------------------------------------------

F9 = KEY('F9')


def assign(editor, answer, action=F9, model=V2):
    """Edit Side 1 in a window. answer() runs while its dialog is open; returns the dialog's error."""
    module, window = (gui if editor.classic else gui_a), editor.window
    real, errors = module.ActionDialog, []

    class Dialog(real):
        def exec(self):
            answer()
            self.finish(action)
            errors.append(self.error.text())
            return self.result()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(module, 'ActionDialog', Dialog)
        if editor.classic:
            window.model.setCurrentIndex(window.model.findData(model))
            window.scope.setCurrentIndex(window.scope.findData('device'))
            window.edit_selected_control('side_1', False)
        else:
            window.edit_control(model, 'side_1', False, 'default')
    return errors[0]


def side_1(store, model=V2):
    return store.read().profiles['default'].overrides[model].normal['side_1']


NEEDS_THE_MOUSE = [Action('dpi', target='up'), Action('dpi', target='cycle_down'), Action('device', target='wheel_mode_cycle'),
                   Action('device', target='scroll_stage_up'), Action('device', target='onboard_profile_cycle')]


@pytest.mark.parametrize('action', NEEDS_THE_MOUSE, ids=lambda action: action.target)
def test_an_action_that_needs_the_mouse_is_saved_without_a_read_of_it(editor, action):
    """The service holds the mouse, so the editor cannot read it. The service checks the action with its own read."""
    window = editor.window
    assert window.hardware.snapshot is None
    for model in ((V2, V3) if action.kind == 'dpi' else (V3,)):
        assert assign(editor, lambda: None, action, model) == '' and side_1(editor.store, model) == action
        shown = window.labels(window.config.profiles['default'], model)['side_1'][0] if not editor.classic else None
        assert shown is None or 'Needs a mouse read' in shown.tooltip


def test_an_action_the_mouse_was_read_not_to_have_is_still_refused(editor):
    window, read = editor.window, snapshot(V3)
    read.settings = {name: raw for name, raw in read.settings.items() if name != 'stages'}
    window.hardware.snapshot = read
    assert 'must be read successfully' in assign(editor, lambda: None, NEEDS_THE_MOUSE[0], V3)
    assert 'side_1' not in editor.store.read().profiles['default'].overrides.get(V3, Layers()).normal


def test_an_edit_is_saved_and_undone(editor):
    before = side_1(editor.store)
    assign(editor, lambda: None)
    assert side_1(editor.store) == KEY('F9') and editor.window.toast.undo.isVisibleTo(editor.window)
    editor.window.toast.undo.click()
    assert side_1(editor.store) == before
    says(editor.window, 'Undone', error=False)
    editor.window.undo()  # Once only.
    assert side_1(editor.store) == before


def test_undo_survives_a_pin_made_elsewhere_and_a_save_that_is_refused(editor, monkeypatch):
    window, store = editor.window, editor.store
    before = side_1(store)
    assign(editor, lambda: None)
    let_through = lock_out(store, monkeypatch)
    window.toast.undo.click()
    assert window.toast.message.text() == 'Not undone. Profiles are being saved by another program; try again'
    assert window.toast.undo.isVisibleTo(window) and side_1(store) == KEY('F9')  # Offered again.
    let_through()
    pin_elsewhere(store)
    window.toast.undo.click()
    says(window, 'Undone', error=False)
    assert side_1(store) == before and store.read().pinned == {V3: 'work'} and window.config == store.read()


def test_undo_never_saves_what_the_window_itself_would_refuse(editor):
    """Such as a HyperShift layer that lost the other mouse's trigger while Undo was offered. The service refuses it."""
    window, store = editor.window, editor.store

    def share(on):
        saved = DevicePreferences(preference_path(store.path))
        saved.set_inter_device_hypershift(on)
        saved.save()
    share(True)
    edit_elsewhere(store, lambda config: config.profiles['default'].overrides.update({V2: Layers(
        normal={control: Action('disabled') for control in MODEL_CONTROLS[V2]}, shifted={'side_1': KEY('F9')})}))
    window.reload_from_disk()
    before = store.read().profiles['default']

    def drop(profile):
        profile.overrides[V2].shifted.clear()
    assert window.change_profile('default', drop, 'Removed', models=(V2,))
    share(False)
    window.undo()
    says(window, 'Not undone. Assign HyperShift to a button on the Standard layer to use this mouse\'s shifted mappings.', error=True)
    assert not store.read().profiles['default'].overrides[V2].shifted and window.toast.undo.isVisibleTo(window)
    share(True)
    window.undo()
    says(window, 'Undone', error=False)
    assert store.read().profiles['default'] == before


def test_undo_puts_back_a_problem_that_was_there_already(editor):
    window, store = editor.window, editor.store
    edit_elsewhere(store, lambda config: config.profiles['default'].overrides.update({V2: Layers(
        normal={control: Action('disabled') for control in MODEL_CONTROLS[V2]}, shifted={'side_1': KEY('F9')})}))
    window.reload_from_disk()
    before = store.read().profiles['default']
    assert window.problems(before, V2)
    assert window.change_profile('default', lambda profile: profile.overrides[V2].normal.update(
        side_2=Action('hypershift', playback='held')), 'Added', models=(V2,))
    window.undo()
    says(window, 'Undone', error=False)
    assert store.read().profiles['default'] == before


@pytest.mark.parametrize('button', ['Use saved', 'Replace'])
def test_undo_ends_when_its_profile_changes_while_the_question_about_the_rules_is_open(editor, monkeypatch, button):
    window, store = editor.window, editor.store
    assign(editor, lambda: None)
    edit_elsewhere(store, lambda config: setattr(config, 'rules', [Rule('default', app_class='steam')]))

    def answer(box):
        edit_elsewhere(store, lambda config: config.profiles['default'].overrides[V2].normal.update(side_4=KEY('F2')))
        next(b for b in box.buttons() if b.text() == button).click()
        return 0
    monkeypatch.setattr(QMessageBox, 'exec', answer)
    editor.actions.add_rule(Rule('work', app_class='writer'))
    window.reload_from_disk()
    assert window.undo_state is None
    window.undo()
    assert store.read().profiles['default'].overrides[V2].normal['side_4'] == KEY('F2')


def test_undo_does_not_replace_what_was_assigned_elsewhere_since(editor):
    window, store = editor.window, editor.store
    assign(editor, lambda: None)
    edit_elsewhere(store, lambda config: config.profiles['default'].overrides[V2].normal.update(side_1=KEY('F2')))
    window.undo()
    says(window, f'Not undone. {RELOADED}', error=True)
    assert side_1(store) == KEY('F2') and window.undo_state is None and not window.toast.undo.isVisibleTo(window)


def test_an_edit_that_cannot_be_saved_stays_in_its_dialog_until_it_can(editor, monkeypatch):
    errors, let_through = [], lock_out(editor.store, monkeypatch)
    module = gui if editor.classic else gui_a

    class Dialog(module.ActionDialog):
        def exec(self):
            self.kind.setCurrentIndex(self.kind.findData('ui:text'))
            self.snippet_text.setPlainText('A long text nobody wants to type twice')
            self.save()
            errors.append((self.error.text(), self.result(), self.snippet_text.toPlainText()))
            let_through()
            self.save()
            return self.result()
    monkeypatch.setattr(module, 'ActionDialog', Dialog)
    if editor.classic:
        editor.window.scope.setCurrentIndex(editor.window.scope.findData('device'))
        editor.window.edit_selected_control('side_1', False)
    else:
        assert editor.window.edit_control(V2, 'side_1', False, 'default')
    assert errors == [('Profiles are being saved by another program; try again', 0, 'A long text nobody wants to type twice')]
    assert side_1(editor.store).kind == 'macro'


def test_saving_again_replaces_what_the_dialog_said_was_changed_elsewhere(app, isolated, monkeypatch):
    window, store, _ = open_window(isolated, config_with(everyday()))
    seen = []

    class Dialog(gui_a.ActionDialog):
        def exec(self):
            edit_elsewhere(store, lambda config: config.profiles['default'].overrides[V2].normal.update(side_1=KEY('F2')))
            self.finish(KEY('F9'))
            seen.append((self.error.text(), next(label.text() for label in self.findChildren(QLabel) if ' only. Now: ' in label.text())))
            self.finish(KEY('F9'))
            return self.result()
    monkeypatch.setattr(gui_a, 'ActionDialog', Dialog)
    try:
        assert window.edit_control(V2, 'side_1', False, 'default') and side_1(store) == KEY('F9')
        assert seen == [(RELOADED, 'Naga V2 HyperSpeed only. Now: F2 (This mouse’s override).')]
        window.undo()
        assert side_1(store) == KEY('F2')
    finally:
        close(window)


@pytest.mark.parametrize('reloaded', [False, True])
def test_a_button_changed_elsewhere_while_its_editor_was_open_is_not_overwritten(editor, reloaded):
    def meanwhile():
        def change(config):
            config.profiles['default'].overrides[V2].normal['side_1'] = KEY('F2')
        edit_elsewhere(editor.store, change)
        if reloaded:
            editor.window.service_command_finished('pin', Selection(V2, None, {}))  # Such as a profile pinned from the tray.
    assert assign(editor, meanwhile) == RELOADED  # In the dialog, which stays open.
    assert side_1(editor.store) == KEY('F2') and editor.window.config == editor.store.read()


def test_confirming_an_assignment_that_was_replaced_elsewhere_meanwhile_says_so(editor):
    """Nothing changes compared with what the dialog showed, but that is not what is saved any more."""
    store, shown = editor.store, side_1(editor.store)

    def meanwhile():
        edit_elsewhere(store, lambda config: config.profiles['default'].overrides[V2].normal.update(side_1=KEY('F2')))
    assert assign(editor, meanwhile, shown) == RELOADED
    assert side_1(store) == KEY('F2') and editor.window.config == store.read()
    # Something else changed elsewhere, or nothing did: it is still so, and nothing is written.
    assert assign(editor, lambda: pin_elsewhere(store), KEY('F2')) == '' and editor.window.config == store.read()
    before = store.path.read_bytes()
    assert assign(editor, lambda: None, KEY('F2')) == '' and store.path.read_bytes() == before


@pytest.mark.parametrize('reloaded', [False, True])
def test_another_button_changed_elsewhere_keeps_both_edits(editor, reloaded):
    def meanwhile():
        def change(config):
            config.profiles['default'].overrides[V2].normal['side_7'] = KEY('F2')
        edit_elsewhere(editor.store, change)
        if reloaded:
            editor.window.reload_from_disk()
    assign(editor, meanwhile)
    normal = editor.store.read().profiles['default'].overrides[V2].normal
    assert (normal['side_1'], normal['side_7']) == (KEY('F9'), KEY('F2'))
    assert editor.window.config == editor.store.read()


def test_a_profile_removed_while_its_button_editor_was_open(editor):
    def meanwhile():
        def change(config):
            config.defaults = dict.fromkeys(MODELS, 'work')
            config.profiles.pop('default')
        edit_elsewhere(editor.store, change)
        editor.window.reload_from_disk()
    assert assign(editor, meanwhile) == REMOVED
    assert editor.store.read().profiles['work'] == Profile('work', 'Writing')


def test_standalone_choices_changed_elsewhere_are_not_overwritten(editor, monkeypatch):
    window, store = editor.window, editor.store
    mine, theirs = Layers(normal={'side_1': KEY('F1')}), Layers(normal={'side_1': KEY('F2')})
    outside, errors = [False], []

    class Dialog(gui_editor_window.StandaloneDialog):
        def exec(self):
            self.layers = deepcopy(mine)
            if outside[0]:
                edit_elsewhere(store, lambda config: config.profiles['default'].standalone.update({V2: theirs}))
                window.reload_from_disk()
            self.save()
            errors.append(self.error.text())
            return self.result()
    monkeypatch.setattr(gui_editor_window, 'StandaloneDialog', Dialog)
    assert window.edit_standalone(V2, 'default') and store.read().profiles['default'].standalone == {V2: mine}
    window.undo()
    assert store.read().profiles['default'].standalone == {}
    outside[0] = True
    assert not window.edit_standalone(V2, 'default')
    assert store.read().profiles['default'].standalone == {V2: theirs}
    assert errors == ['', RELOADED]


def test_an_edit_that_cannot_work_is_refused_in_the_classic_window_too(app, isolated):
    window, store = classic_window(isolated, config_with(everyday()))
    try:
        before = store.read()
        window.change_mapping('wheel_up', False, Action('hypershift', playback='held'), 'common')
        assert store.read() == before and window.config == before
        assert window.toast.dismiss.isVisibleTo(window)
        assert 'held HyperShift ends with each scroll event' in window.toast.message.text()
    finally:
        close(window)


def test_a_macro_changed_elsewhere_while_it_was_edited_is_not_overwritten(app, isolated, monkeypatch):
    profile = everyday()
    profile.overrides[V2].normal['side_3'] = sequence(('KEY_A',), ('KEY_B',))
    window, store, _ = open_window(isolated, config_with(profile))

    class Dialog(gui_a.ActionDialog):
        def exec(self):
            def change(config):
                config.profiles['default'].overrides[V2].normal['side_3'] = KEY('F2')
            edit_elsewhere(store, change)
            window.reload_from_disk()
            self.finish(sequence(('KEY_C',)))
            assert not self.result() and self.error.text() == RELOADED
            return self.result()
    monkeypatch.setattr(gui_a, 'ActionDialog', Dialog)
    try:
        window.edit_macro(window.macros_page.uses[0])
        assert store.read().profiles['default'].overrides[V2].normal['side_3'] == KEY('F2')
    finally:
        close(window)


def test_a_button_s_macro_is_edited_with_what_was_read_from_the_mouse(app, isolated, monkeypatch):
    """Without it the dialog said that the mouse had to be read first, for an action it can check."""
    profile = everyday()
    profile.overrides[V2].normal['side_3'] = sequence(('KEY_A',), ('KEY_B',))
    window, _, _ = open_window(isolated, config_with(profile))
    window.hardware.snapshot = snapshot(V2)
    opened = []

    class Dialog(gui_a.ActionDialog):
        def exec(self):
            opened.append(self.snapshot)
            return self.result()
    monkeypatch.setattr(gui_a, 'ActionDialog', Dialog)
    try:
        window.edit_macro(window.macros_page.uses[0])
        window.edit_control(V2, 'side_3', False, 'default')
        assert opened == [window.hardware.snapshot] * 2
    finally:
        close(window)


def test_copying_to_the_other_mouse_inside_the_editor_does_not_count_as_an_outside_change(app, isolated, monkeypatch):
    window, store, _ = open_window(isolated, config_with(everyday()))

    class Dialog(gui_a.ActionDialog):
        def exec(self):
            next(b for b in self.findChildren(gui_a_parts.QPushButton) if b.text().startswith('Copy to')).click()
            present(self.also_other).setChecked(True)
            self.finish(KEY('F9'))
            return self.result()
    monkeypatch.setattr(gui_a, 'ActionDialog', Dialog)
    try:
        assert window.edit_control(V2, 'side_1', False, 'default')
        saved = store.read().profiles['default'].overrides
        assert saved[V2].normal['side_1'] == saved[V3].normal['side_1'] == KEY('F9')
    finally:
        close(window)


def test_the_dialog_itself_says_how_copying_to_the_other_mouse_went(app, isolated, monkeypatch):
    """The short message is on the window behind it."""
    window, store, _ = open_window(isolated, config_with(everyday()))
    seen = []

    class Dialog(gui_a.ActionDialog):
        def exec(self):
            def copy():
                next(b for b in self.findChildren(gui_a_parts.QPushButton) if b.text().startswith('Copy to')).click()
                note = next(label.text() for label in self.findChildren(QLabel) if ' only. Now: ' in label.text())
                seen.append((self.error.text(), *note.splitlines()[1:]))
            let_through = lock_out(store, monkeypatch)
            copy()
            assert window.toast.isHidden()  # It would say so twice.
            let_through()
            copy()
            copy()
            self.reject()
            return self.result()
    monkeypatch.setattr(gui_a, 'ActionDialog', Dialog)
    try:
        before = store.read()
        window.edit_control(V2, 'side_1', False, 'default')
        assert seen == [('Profiles are being saved by another program; try again',),
                        ('', 'Side 1 copied to Naga V3 Pro (both layers)'), ('', 'Side 1 is already the same on both mice')]
        window.undo()
        assert store.read().profiles == before.profiles
    finally:
        close(window)


# ---- results that must not get lost -------------------------------------------------------------

@pytest.mark.parametrize('profile, message', [('work', '“Writing” is pinned on the Naga V2 HyperSpeed.'),
                                              (None, 'The Naga V2 HyperSpeed chooses its profile automatically.')])
def test_a_pin_says_that_it_is_done(editor, profile, message):
    editor.window.service.succeeded('pin', Selection(V2, profile, status()))
    says(editor.window, message, error=False)



def test_a_refused_service_command_shows_in_both_windows_until_dismissed(editor):
    window = editor.window
    window.service.failed('Pin refused by the service', False, 'pin')
    says(window, 'Choosing the profile failed: Pin refused by the service', error=True)
    window.toast.timer.timeout.emit()
    window.toast.dismiss.click()
    assert window.toast.isHidden()


def test_both_windows_say_whether_there_is_a_service_to_start(editor):
    window = editor.window
    window.service.failed('The running service uses another profile file.', True)
    assert window.tray_state(V2)[:2] == ('error', 'Background service can’t be used')
    if not editor.classic:
        assert window.service_label.text() == 'Service unavailable'
        tab = window.mice[V2]
        assert tab.banner_text.text() == tab.owner.text() == \
            'Background service can’t be used. The running service uses another profile file.'
    window.service.failed('Not running', True, absent=True)
    assert window.tray_state(V2)[:2] == ('off', 'Background service isn’t running')
    if not editor.classic:
        assert window.service_label.text() == 'Service not running'
        assert tab.owner.text() == 'Background service isn’t running. Start it in Settings to remap this mouse.'


def test_a_message_from_the_tray_shows_a_name_as_it_is(editor):
    shown = in_the_tray(editor.window, True)
    editor.window.notify('“A <b>& B” is used')
    assert shown == [('“A &lt;b&gt;&amp; B” is used', 'Information')]


def in_the_tray(window, hidden):
    """A stand-in for the tray; returns the messages it shows."""
    shown = []
    window.tray = SimpleNamespace(showMessage=lambda _title, message, icon: shown.append((message, icon.name)),
                                  setToolTip=lambda _text: None, isVisible=lambda: False)
    window.setVisible(not hidden)
    return shown


@pytest.mark.parametrize('hidden', [False, True])
@pytest.mark.parametrize('command, message', [
    ('stop-actions', 'Stopped every running action'),
    ('pin', 'The Naga V2 HyperSpeed chooses its profile automatically.'),
    ('enable', 'Software control is on for the Naga V2 HyperSpeed.'),
    ('shutdown', 'The background service is stopping.')])
def test_what_the_tray_menu_did_is_shown_there_when_the_window_is_hidden(editor, hidden, command, message):
    window = editor.window
    shown = in_the_tray(window, hidden)
    if command == 'stop-actions':
        window.service.stop_succeeded(status())
    else:
        window.service.succeeded(command, Selection(V2, None, status()) if command == 'pin' else status(), V2)
    says(window, message, error=False)
    assert shown == ([(message, 'Information')] if hidden else [])
    window.tray = None


def test_the_tray_names_the_profile_in_use(app, isolated):
    window, _store = classic_window(isolated, config_with(everyday(), Profile('0123abcd', 'Racing')))
    try:
        tips, now = [], status('0123abcd')
        window.tray = SimpleNamespace(setToolTip=tips.append, isVisible=lambda: False)
        now['devices'][V3]['profile'] = 'gone'
        window.service_status(now)
        assert tips[-1] == 'Gillete — Naga V2 HyperSpeed: Racing (automatic); Naga V3 Pro: gone (automatic)'
        window.tray = None
    finally:
        close(window)


def test_a_button_of_a_profile_that_is_gone_is_not_edited(app, isolated):
    window, _store, _sent = open_window(isolated, config_with(everyday()))
    try:
        assert window.edit_control(V2, 'side_1', False, 'gone') is False
        says(window, REMOVED, error=True)
    finally:
        close(window)


@pytest.mark.parametrize('at_login', [False, True])
def test_a_service_that_was_started_by_hand_says_that_it_runs(editor, monkeypatch, at_login):
    window, service = editor.window, editor.window.service
    shown, answers = in_the_tray(window, hidden=True), [ServiceStart('journalctl'), status()]

    async def ask(*_args):
        return answers.pop(0)
    monkeypatch.setattr(service, 'ask', ask)
    vars(service).pop('send', None)  # The test's recorder.
    (service.start_at_login if at_login else service.start_service)()
    assert wait_for(lambda: service.job is None)
    service.poll()
    assert wait_for(lambda: service.job is None) and not answers
    assert shown == ([] if at_login else [('The background service is running.', 'Information')])
    window.tray = None


@pytest.mark.parametrize('hidden', [False, True])
@pytest.mark.parametrize('refusal', ['', 'The mouse refused the write'])
def test_a_tray_setting_says_how_it_ended(editor, monkeypatch, hidden, refusal):
    window, asked = editor.window, []

    async def request(command, *, model, settings, config_path):
        asked.append((command, model, settings, config_path))
        if refusal:
            raise RuntimeError(refusal)
        return {}
    monkeypatch.setattr(gui_tray, 'service_request', request)
    shown = in_the_tray(window, hidden)
    window._tray_rpc('power-apply', V2, {'preset': 'max-battery'}, 'Max-battery preset')
    window._tray_rpc('extras-apply', V3, {'wheel_mode': 'tactile'}, 'Wheel mode')
    says(window, 'Wheel mode on the Naga V3 Pro was not changed: the previous change from the tray is still running.', error=True)
    assert wait_for(lambda: window._tray_job is None)
    assert asked == [('power-apply', V2, {'preset': 'max-battery'}, window.store.path)]
    result = f'Max-battery preset on the Naga V2 HyperSpeed {"was not changed: " + refusal if refusal else "changed."}'
    says(window, result, error=bool(refusal))
    assert shown[1:] == ([(result, 'Warning' if refusal else 'Information')] if hidden else [])
    window.tray = None


def test_the_tray_menu_sends_the_settings_it_names(editor, monkeypatch):
    window, sent, awake = editor.window, [], status()
    for model, product in ((V2, 0xB4), (V3, 0xE8)):
        awake['devices'][model]['transport'] = {'product': product}
    monkeypatch.setattr(window, '_tray_rpc', lambda *args: sent.append(args))

    def entries(menu):
        for action in menu.actions():
            if action.isVisible():
                yield from entries(action.menu()) if action.menu() else [action]
    window.service.last = awake
    window.populate_tray_menu()
    for name in ('Tactile', 'Free-spin', 'Precision tactile', 'Apply max-battery preset'):
        for action in [action for action in entries(window.tray_menu) if action.text() == name]:
            action.trigger()
    assert sent == [*(('extras-apply', V3, {'wheel_mode': mode}, 'Wheel mode') for mode in ('tactile', 'free_spin', 'precision_tactile')),
                    *(('power-apply', model, {'preset': 'max-battery'}, 'Max-battery preset') for model in MODELS)]
    awake['devices'][V3]['sleeping'] = True
    window.populate_tray_menu()
    assert not [action for action in entries(window.tray_menu) if action.text() == 'Tactile']


def test_an_open_tray_menu_follows_the_answer_it_asked_for(editor, monkeypatch):
    """With the window hidden the last answer can be half a minute old."""
    window, sent = editor.window, []
    window.service.last = None
    window.populate_tray_menu()
    actions = window.tray_menu.actions()
    mouse = next(action.menu() for action in actions if action.text().startswith('Naga V2'))

    def shown(menu):
        return [action.text() for action in menu.actions() if action.isVisible() and action.text()]
    assert 'Start background service' in shown(window.tray_menu)
    assert shown(mouse)[-1] == 'Enable software control' and not mouse.actions()[-2].isEnabled()
    monkeypatch.setattr(window.service, 'send', lambda *args, **_options: sent.append(args))
    now = status('work')
    now['devices'][V2]['transport'] = {'product': 0xB4}
    window.service.status(now)
    assert window.tray_menu.actions() == actions  # Nothing moves under the pointer.
    assert mouse.title() == 'Naga V2 HyperSpeed — Automatic · Writing'
    assert shown(mouse) == ['Automatic', 'Everyday', 'Writing', 'Apply max-battery preset', 'Active: Writing',
                            'Disable software control']
    assert 'Start background service' not in shown(window.tray_menu)
    next(action for action in mouse.actions() if action.text() == 'Disable software control').trigger()
    assert sent == [('disable', V2)]
    window.service.without_service('service stopping')
    assert mouse.title() == 'Naga V2 HyperSpeed — Automatic (inactive)' and shown(mouse)[-1] == 'Enable software control'


MICE = [Device(V2, 'Naga V2 HyperSpeed', '2.4 GHz', 0xB4, '/sys/a', ''), Device(V3, 'Naga V3 Pro', '2.4 GHz', 0xE8, '/sys/b', '')]


@pytest.mark.parametrize('failure', ['', 'Write failed; the journal holds the originals'])
def test_how_a_write_ended_is_told_when_the_page_shows_the_other_mouse(app, isolated, monkeypatch, failure):
    for module in (gui_hardware, gui_diagnostics):
        monkeypatch.setattr(module, 'discover', lambda: MICE)
    window, _, _ = open_window(isolated, config_with(everyday()))
    panel = window.hardware

    def shown(model):
        window.show_tab(model)
        window.mice[model].show_sub('mem')
        return panel.status.text()

    def write():
        if failure:
            raise RuntimeError(failure)
        return {}
    try:
        window.show()
        shown(V2)
        panel.run_job(panel.devices.currentData(), 'Saving to mouse…', write, lambda result: panel.saved(result, '/x/y.json'), writes=True)
        shown(V3)
        assert wait_for(lambda: panel.job is None)
        outcome = f'Operation failed: {failure}' if failure else 'Stored assignments verified by readback. Recovery journal: /x/y.json'
        assert panel.status.text() == 'Read the Naga V3 Pro first.'
        assert window.toast.message.text().startswith(f'Naga V2 HyperSpeed: {outcome}')
        assert window.toast.dismiss.isVisibleTo(window) is bool(failure)
        assert shown(V2).startswith(outcome)
        # Gone again when that mouse is used again; a read that nobody waited for says nothing.
        window.toast.hide()
        panel.run_job(panel.devices.currentData(), 'Reading mouse…', dict, lambda _result: None)
        shown(V3)
        assert wait_for(lambda: panel.job is None)
        assert shown(V2) == 'Read the Naga V2 HyperSpeed first.' and window.toast.isHidden()
    finally:
        close(window)


@pytest.mark.parametrize('left', [[], [MICE[1]]])
def test_a_mouse_that_left_while_its_write_was_reviewed_is_the_one_the_outcome_names(app, isolated, monkeypatch, left):
    for module in (gui_hardware, gui_diagnostics):
        monkeypatch.setattr(module, 'discover', lambda: MICE)
    monkeypatch.setattr(gui_hardware.hardware, 'inspect', lambda device, _bank: snapshot(device.model))
    window, _, _ = open_window(isolated, config_with(everyday()))
    panel, written = window.hardware, []

    def write(device, *_args):
        written.append(device.model)
        raise OSError('No such device')
    monkeypatch.setattr(gui_hardware.hardware, 'apply', write)

    class Preview:
        def __init__(self, *_args): pass

        def deleteLater(self): pass

        def exec(self):
            window.devices_found(left)
            return QDialog.DialogCode.Accepted
    monkeypatch.setattr(gui_hardware, 'SavePreview', Preview)
    try:
        window.show()
        window.show_tab(V2)
        window.mice[V2].show_sub('mem')
        panel.read_mouse()
        assert wait_for(lambda: panel.job is None) and panel.snapshot.model == V2
        panel.save_mouse()
        assert wait_for(lambda: panel.job is None)
        assert written == [V2] and panel.results == {V2: 'Operation failed: No such device'}
    finally:
        close(window)


def test_a_card_that_writes_to_a_mouse_keeps_the_window_open_and_one_that_reads_does_not(app, isolated, monkeypatch):
    answer = threading.Event()

    async def request(command, **_kwargs):
        answer.wait(10)
        return {}

    monkeypatch.setattr('gillete.gui_a_dpi.request', request)
    monkeypatch.setattr('gillete.gui_a_settings_card.request', request)
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        for tab in window.mice.values():
            for card, read, write in ((tab.dpi_card, 'settings-read', 'settings-apply'),
                                      (tab.power_card, 'power-read', 'power-apply'),
                                      (tab.extras_card, 'extras-read', 'extras-apply')):
                for command, held in ((read, False), (write, True)):
                    answer.clear()
                    card.send(command, {})
                    assert card.job is not None and window.has_active_jobs() is held, command
                    answer.set()
                    assert wait_for(lambda card=card: card.job is None)
    finally:
        answer.set()
        close(window)


def stage_view(tag):
    return {'product': 0xB4, 'dpi': [800, 800], 'stages': {'active': 1, 'values': [[800, 800], [1600, 1600]]},
            'polling': 1000, 'settings': {'stages': tag}, 'keep_dpi': True, 'saved_dpi': None}


@pytest.mark.parametrize('meanwhile', ['nothing', 'the mouse slept', 'the mouse came back changed'])
def test_the_stage_dialog_never_saves_over_settings_nobody_saw(app, isolated, monkeypatch, meanwhile):
    window, _, _ = open_window(isolated, config_with(everyday()))
    card, sent, offered = window.mice[V2].dpi_card, [], []

    class Dialog:
        def __init__(self, *_args, draft):
            offered.append(draft)
            self.draft = 'the draft'

        def deleteLater(self): pass

        def exec(self):
            if len(offered) > 1:
                return QDialog.DialogCode.Rejected
            if meanwhile == 'the mouse slept':
                asleep = status()
                asleep['devices'][V2]['sleeping'] = True
                window.service.last = asleep
                window.service_status(asleep)
            elif meanwhile == 'the mouse came back changed':
                card.show_view(stage_view('new'))
            return QDialog.DialogCode.Accepted
    try:
        monkeypatch.setattr(card, 'send', lambda *args, **_options: sent.append(args))
        monkeypatch.setattr(gui_a_dpi, 'SettingsDialog', Dialog)
        monkeypatch.setattr(gui_a_dpi, 'draft_json', lambda draft: draft)
        window.service.last = status()
        window.service_status(window.service.last)
        card.show_view(stage_view('old'))
        sent.clear()
        card.edit_stages()
        if meanwhile == 'the mouse slept':
            assert not sent and window.toast.dismiss.isVisibleTo(window)
            assert window.toast.message.text().startswith('The DPI stages and polling were not changed')
        else:  # The service refuses when the mouse no longer has the reviewed settings.
            assert [args[:2] for args in sent] == [('settings-apply', {'reviewed': {'stages': 'old'}, 'draft': 'the draft'})]
        # What was entered is there again next time, until the mouse has it or the user cancels.
        assert window.unsaved() == ['DPI stages and polling of the Naga V2 HyperSpeed']
        card.show_view(stage_view('new'))
        card.edit_stages()
        assert offered == [None, 'the draft'] and window.unsaved() == []
    finally:
        close(window)


# ---- messages -----------------------------------------------------------------------------------

def test_a_message_waits_for_its_reader_and_an_error_for_its_dismissal(app, monkeypatch):
    spoken = []
    monkeypatch.setattr(gui_a_parts, 'announce', lambda _widget, message, *, urgent: spoken.append((message, urgent)))
    host = QFrame()
    host.resize(600, 300)
    toast = Toast(host)
    try:
        host.show()
        host.activateWindow()
        QApplication.processEvents()
        toast.show_message('Saved', undo=lambda: None, timeout=1)
        toast.undo.setFocus()
        QTest.qWait(20)
        assert toast.isVisible()  # The keyboard is on Undo.
        toast.undo.clearFocus()
        QApplication.sendEvent(toast, QEvent(QEvent.Type.Leave))
        assert wait_for(lambda: not toast.isVisible())
        toast.show_message('Broken', error=True, timeout=1)
        QTest.qWait(20)
        assert toast.isVisible() and not toast.timer.isActive()
        QTest.keyClick(toast.dismiss, Qt.Key.Key_Space)
        assert not toast.isVisible()
        assert spoken == [('Saved', False), ('Broken', True)]
    finally:
        host.close()
        host.deleteLater()


@pytest.mark.parametrize('button', ['undo', 'dismiss'])
def test_the_keyboard_goes_back_to_where_it_was_when_a_message_is_closed(editor, button):
    window, calls = editor.window, []
    window.show()
    window.activateWindow()
    QApplication.processEvents()
    before = [box for box in window.findChildren(QPushButton) if box.isVisible() and box.isEnabled()
              and not window.toast.isAncestorOf(box)][-1]

    def undo():
        calls.append(True)
        window.say('Undone')
    window.say('Changed', undo=undo, error=button == 'dismiss')
    before.setFocus()
    closing = getattr(window.toast, button)
    closing.setFocus()
    QTest.keyClick(closing, Qt.Key.Key_Space)
    assert QApplication.focusWidget() is before and calls == [True] * (button == 'undo')
    # The same when another message takes the button away.
    window.say('Changed', undo=undo, error=button == 'dismiss')
    closing.setFocus()
    window.say('Something else')
    assert QApplication.focusWidget() is before
    # What had the focus may be gone by then.
    window.say('Changed', undo=undo, error=button == 'dismiss')
    closing.setFocus()
    window.toast.came_from = gone = QPushButton(window)
    shiboken6.delete(gone)
    QTest.keyClick(closing, Qt.Key.Key_Space)
    assert QApplication.focusWidget() is not closing


def test_a_screen_reader_is_told_about_a_message(app, monkeypatch):
    from PySide6 import QtGui

    from gillete.gui_widgets import announce
    sent = []
    monkeypatch.setattr(QtGui.QAccessible, 'updateAccessibility', lambda event: sent.append(
        (event.message(), event.politeness().name) if hasattr(event, 'message') else event.type().name))
    host = QFrame()
    announce(host, 'Saved')
    announce(host, 'Broken', urgent=True)
    if hasattr(QtGui, 'QAccessibleAnnouncementEvent'):
        assert sent == [('Saved', 'Polite'), ('Broken', 'Assertive')]
        monkeypatch.delattr(QtGui, 'QAccessibleAnnouncementEvent')
    announce(host, 'Older Qt')
    assert sent[-1] == 'Alert' and host.accessibleName() == 'Older Qt'
