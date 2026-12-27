import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from copy import deepcopy
import pytest
import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QInputDialog, QMessageBox

from gillete.gui import MainWindow
from gillete.gui_action_dialog import ActionDialog
from gillete.model import Action, Layers, MODEL_CONTROLS, MODELS, Profile, Step
from gillete.gui_controls import ControlSelector
from gillete.gui_applications import ApplicationPicker
from gillete.profiles import Window
from gillete.profiles import ProfileStore
from gillete.profiles import Configuration
from gillete.gui_settings import SettingsDialog, SettingsPreview
from gillete.gui_startup import StartupPanel
from gillete.startup import AutostartEntry
from gillete.applications import DesktopApplication
from gillete.gui_launch import InstalledApplicationPicker
from gillete.gui_recording import RecordingDialog
from gillete.settings import plan
from types import SimpleNamespace
from typing import Any
from gillete.mouse_snapshot import Snapshot
from gui_helpers import own_windows, running_job, settings_snapshot, submenu
from narrowing import present
from service_helpers import shortcut_of


@pytest.fixture(scope='module')
def app(app):
    with own_windows(app):
        yield app


def test_wheel_assignment_editor_omits_held_playback_and_saves_toggle_turbo(app):
    dialog = ActionDialog(Action('keys', keys=('KEY_A',)), {}, control='wheel_up')
    try:
        dialog.kind.setCurrentIndex(dialog.kind.findData('macro'))
        assert dialog.playback.findData('held') == -1
        assert dialog.playback.currentData() == 'once'
        dialog.kind.setCurrentIndex(dialog.kind.findData('turbo'))
        assert dialog.playback.currentData() == 'toggle'
        dialog.save()
        assert dialog.result() == dialog.DialogCode.Accepted
        assert dialog.action.kind == 'turbo' and dialog.action.playback == 'toggle'
    finally:
        shiboken6.delete(dialog)


def test_scroll_and_dpi_editors_preserve_assignments(app):
    for action in (Action('scroll', axis='REL_HWHEEL', value=-2), Action('dpi', target='down')):
        dialog = ActionDialog(action, {})
        dialog.save()
        assert dialog.result() == dialog.DialogCode.Accepted
        assert dialog.action.kind == action.kind
        assert dialog.action.target == action.target
        assert dialog.action.axis == action.axis and dialog.action.value == action.value
        dialog.close()
        shiboken6.delete(dialog)


def test_action_dialog_opens_for_imported_keys_action_that_carried_argv(app):
    from gillete.profile_transfer import parse_bundle
    profile = {'id': 'imported', 'name': 'Imported',
               'common': {'normal': {'side_1': {'kind': 'keys', 'keys': ['KEY_A'], 'argv': [7]}}}}
    bundle = parse_bundle({'version': 2, 'root': 'imported', 'profiles': [profile]})
    action = bundle.profiles['imported'].common.normal['side_1']
    dialog = ActionDialog(action, {})
    try:
        assert dialog.argv.text() == ''
        dialog.save()
        assert dialog.result() == dialog.DialogCode.Accepted and dialog.action == Action('keys', keys=('KEY_A',))
    finally:
        dialog.close()
        shiboken6.delete(dialog)


def test_wired_mouse_read_exposes_copy_and_backup_but_keeps_onboard_writes_disabled(app,monkeypatch):
    from gillete import gui_hardware
    from gillete.devices import Device
    from mouse_helpers import snapshot
    source=snapshot(MODELS[1]);source.product=0xE7;source.metadata['firmware']='01010000'
    device=Device(MODELS[1],'Test wired','USB wired',0xE7,'/test','')
    monkeypatch.setattr(gui_hardware,'discover',lambda:[device])
    panel=gui_hardware.HardwarePanel(lambda:Profile('default','Default'))
    try:
        panel.loaded(source)
        assert panel.backup_button.isEnabled() and panel.create_profile_button.isEnabled()
        assert not panel.preview.isEnabled() and not panel.settings_button.isEnabled()
        assert not panel.native_review_button.isEnabled() and not panel.native_library_button.isEnabled()
        assert 'Wired' in panel.preview.toolTip()
        panel.restored('/test/mode-owned.json',{'kind':'driver-mode'})
        assert 'Normal input mode verified' in panel.status.text()
    finally:
        panel.close();shiboken6.delete(panel)


def test_copied_native_count_keeps_its_zero_extra_gap_in_the_editor(app):
    from gillete.stored_actions import from_snapshot
    from macro_helpers import combined
    _,source=combined()
    action=from_snapshot(source)[0]['side_12',True]
    dialog=ActionDialog(action,{})
    try:
        assert dialog.interval.minimum()==0 and dialog.interval.value()==0
        assert dialog.count.value()==3
        dialog.save()
        assert dialog.result()==dialog.DialogCode.Accepted and dialog.action==action
        dialog.kind.setCurrentIndex(dialog.kind.findData('turbo'))
        assert dialog.interval.minimum()==1 and dialog.interval.value()==1
    finally:
        dialog.close()
        shiboken6.delete(dialog)


def test_mouse_profile_review_keeps_unknowns_until_rows_are_explicitly_disabled(app):
    from gillete.gui_profile_from_mouse import MouseProfileReview
    from gillete.profile_from_mouse import MouseProfileDraft
    from mouse_helpers import snapshot
    source = snapshot(MODELS[0])
    before = deepcopy(source)
    draft = MouseProfileDraft(source)
    dialog = MouseProfileReview(draft, 'copy', 'My mouse profile')
    try:
        assert dialog.table.rowCount() == 42 and dialog.choices
        assert all(choice.currentData() is False for choice in dialog.choices.values())
        where = next(iter(draft.unknown))
        choice = dialog.choices[where]
        assert dialog.selected_profile().resolve(source.model, *where).kind == 'passthrough'
        choice.setCurrentIndex(1)
        assert dialog.selected_profile().resolve(source.model, *where).kind == 'disabled'
        assert '1 will be disabled' in dialog.note.text()
        dialog.name.setText(' ')
        assert not dialog.create_button.isEnabled()
        dialog.name.setText('My mouse profile')
        dialog.accept()
        assert dialog.result() == dialog.DialogCode.Accepted and present(dialog.profile).name == 'My mouse profile'
        assert source == before
    finally:
        dialog.close()
        shiboken6.delete(dialog)


def test_mouse_profile_review_explains_unavailable_device_actions_and_keeps_trigger_layers_consistent(app):
    from gillete.compile_onboard import CONTROL_IDS, encode_action
    from gillete.gui_profile_from_mouse import MouseProfileReview
    from gillete.bindings import Location
    from gillete.profile_from_mouse import MouseProfileDraft
    from mouse_helpers import snapshot
    source = snapshot(MODELS[1])
    source.assigned = (1, 2)
    where = Location(1, CONTROL_IDS[MODELS[1]]['profile_button'], 0)
    source.records[where] = bytes((1, where.control, 0)) + encode_action(Action('device', target='onboard_profile_cycle'), source.model)
    draft = MouseProfileDraft(source)
    dialog = MouseProfileReview(draft, 'copy', 'Copied')
    try:
        assert 'onboard' in dialog.readiness.toPlainText().lower()
        assert not dialog.choices['ring_finger', True].isEnabled()
        dialog.choices['profile_button', False].setCurrentIndex(1)
        assert dialog.selected_profile().resolve(MODELS[1], 'profile_button').kind == 'disabled'
        dialog.choices['ring_finger', False].setCurrentIndex(1)
        assert dialog.choices['ring_finger', True].isEnabled()
        dialog.choices['ring_finger', True].setCurrentIndex(1)
        profile = dialog.selected_profile()
        assert all(profile.resolve(MODELS[1], 'ring_finger', shifted).kind == 'disabled' for shifted in (False, True))
    finally:
        dialog.close()
        shiboken6.delete(dialog)


@pytest.mark.parametrize('outcome', ['accept', 'cancel', 'disk', 'conflict'])
def test_create_profile_from_mouse_is_local_only_and_preserves_selection_rules_and_originals(app, tmp_path, monkeypatch, outcome):
    from gillete import gui_editor_window
    import gillete.gui_hardware as hardware_ui
    from gillete.profiles import Rule
    from mouse_helpers import snapshot
    monkeypatch.setattr(hardware_ui, 'discover', list)
    store = ProfileStore(tmp_path / 'profiles.json')
    config = store.read()
    config.profiles['game'] = Profile('game', 'Existing game')
    config.pinned[MODELS[0]] = 'game'
    config.rules = [Rule('game', app_class='game')]
    config.startup_models = [MODELS[0]]
    store.save(config, expected_revision=0)
    before_bytes, before = store.path.read_bytes(), store.read()
    window = MainWindow(store)
    source = snapshot(MODELS[1])
    original = deepcopy(source)
    opened, refusals, commands = [], [], []
    class Review(gui_editor_window.MouseProfileReview):
        def exec(self):
            opened.append(self.identifier)
            if outcome == 'conflict':
                external = store.read()
                external.profiles['game'].name = 'Renamed elsewhere'
                store.save(external, expected_revision=external.revision)
            self.reject() if outcome == 'cancel' else self.accept()
            if not self.result():
                refusals.append(self.note.text())
            return self.result()
    monkeypatch.setattr(gui_editor_window, 'MouseProfileReview', Review)
    monkeypatch.setattr(window.service, 'send', lambda *args, **kwargs: commands.append((args, kwargs)))
    if outcome == 'disk':
        def fail(*args, **kwargs): raise OSError('Disk full')
        monkeypatch.setattr(store, 'save', fail)
    try:
        assert not window.hardware.create_profile_button.isEnabled()
        window.hardware.loaded(source)
        assert window.hardware.create_profile_button.isEnabled()
        window.hardware.create_profile_button.click()
        assert opened and not commands and source == original and window.hardware.job is None
        saved = store.read()
        assert saved.defaults == before.defaults and saved.pinned == before.pinned
        assert saved.rules == before.rules and saved.startup_models == before.startup_models
        if outcome == 'accept':
            identifier = opened[0]
            assert set(saved.profiles) == {'default', 'game', identifier}
            assert set(saved.profiles[identifier].overrides) == {MODELS[1]}
            assert window.current().id == identifier and window.model.currentData() == MODELS[1]
            assert window.scope.currentData() == 'device' and window.tabs.currentIndex() == 0
            assert 'private-test-identity' not in store.path.read_text()
        elif outcome == 'conflict':
            assert set(saved.profiles) == {'default', 'game', opened[0]}  # Added to what was saved elsewhere.
            assert saved.profiles['game'].name == 'Renamed elsewhere'
        else:
            assert store.path.read_bytes() == before_bytes
            assert ('Disk full' in refusals) == (outcome == 'disk')  # The dialog stays open and says why.
        window.hardware.invalidate()
        assert not window.hardware.create_profile_button.isEnabled()
    finally:
        window.service.shutdown_ui()
        if window.tray: window.tray.hide()
        shiboken6.delete(window)


def test_native_macro_review_has_mapping_rows_but_no_save_action_or_writes(app):
    from gillete.gui_native_profile import NativeProfileReview
    from macro_helpers import prepared_mouse
    from PySide6.QtWidgets import QPushButton
    mouse, prepared = prepared_mouse()
    previous = deepcopy(prepared)
    dialog = NativeProfileReview(prepared)
    assert dialog.table.rowCount() == len(MODEL_CONTROLS[MODELS[1]]) * 2
    assert any('Native macro:' in present(dialog.table.item(row, 4)).text() for row in range(dialog.table.rowCount()))
    assert 'not enabled' in dialog.notes.toPlainText()
    assert not any('Save' in button.text() for button in dialog.findChildren(QPushButton))
    assert prepared == previous and not mouse.writes
    shiboken6.delete(dialog)


def test_explicit_native_save_preview_checks_firmware_and_preserves_cancelled_plan(app):
    from gillete.gui_native_profile import NativeProfileReview
    from macro_helpers import fixture
    mouse, prepared, _ = fixture()
    previous = deepcopy(prepared)
    dialog = NativeProfileReview(prepared, allow_save=True)
    assert present(dialog.save_button).isEnabled()
    dialog.reject()
    assert prepared == previous and not mouse.writes
    shiboken6.delete(dialog)
    prepared['before']['firmware'] = '0102'
    dialog = NativeProfileReview(prepared, allow_save=True)
    assert not present(dialog.save_button).isEnabled() and 'firmware 1.1' in dialog.notes.toPlainText()
    shiboken6.delete(dialog)


def test_native_save_waits_for_read_worker_then_runs_once(app, tmp_path, monkeypatch):
    from gillete import gui_hardware, gui_native_profile, native_profile_review
    from PySide6.QtTest import QTest
    from macro_helpers import fixture
    _, prepared, device = fixture()
    monkeypatch.setattr(gui_hardware, 'discover', list)
    monkeypatch.setattr(gui_hardware, 'journal_directory', lambda: tmp_path)
    monkeypatch.setattr(gui_native_profile, 'NativeProfileReview', lambda *args, **kwargs:
                        SimpleNamespace(deleteLater=lambda: None, exec=lambda: gui_hardware.QDialog.DialogCode.Accepted))
    calls = []
    monkeypatch.setattr(native_profile_review, 'save_review', lambda *args: calls.append(args) or {})
    panel = gui_hardware.HardwarePanel(lambda: Profile.parse(prepared['profile']))
    monkeypatch.setattr(panel, 'run_job', lambda _device, message, operation, success, **_options: operation())
    panel.job = running_job()
    panel.native_reviewed(device, prepared)
    panel.bind(MODELS[0])  # The page shows the other mouse now; the reviewed one is written all the same.
    QTest.qWait(20)
    assert not calls and panel.busy
    panel.job = None
    QTest.qWait(30)
    assert len(calls) == 1 and not panel.native_save_pending
    assert calls[0][2].parent.parent == tmp_path and calls[0][2].name == 'profile.json'
    shiboken6.delete(panel)


def test_closing_pending_native_save_panel_cancels_deferred_write(app, tmp_path, monkeypatch):
    from gillete import gui_hardware, gui_native_profile
    from PySide6.QtTest import QTest
    from macro_helpers import fixture
    _, prepared, device = fixture()
    monkeypatch.setattr(gui_hardware, 'discover', list)
    monkeypatch.setattr(gui_hardware, 'journal_directory', lambda: tmp_path)
    monkeypatch.setattr(gui_native_profile, 'NativeProfileReview', lambda *args, **kwargs:
                        SimpleNamespace(deleteLater=lambda: None, exec=lambda: gui_hardware.QDialog.DialogCode.Accepted))
    started = []
    panel = gui_hardware.HardwarePanel(lambda: Profile.parse(prepared['profile']))
    panel.run_job = lambda *args, **_options: started.append(args)
    panel.job = running_job()
    panel.native_reviewed(device, prepared)
    assert panel.native_save_pending
    panel.job = None  # It would be written the next time the panel looks.
    shiboken6.delete(panel)
    QTest.qWait(30)
    assert started == []


def test_native_library_review_requires_explicit_unused_selection_and_undo_acknowledgement(app, tmp_path):
    from PySide6.QtCore import Qt
    from gillete.gui_native_library import NativeLibraryReview
    from macro_helpers import library
    mouse, prepared = library(tmp_path)
    before = len(mouse.writes)
    dialog = NativeLibraryReview(prepared)
    assert not dialog.delete_button.isEnabled() and dialog.selected() == []
    assigned_row = next(i for i, r in enumerate(prepared['rows']) if r['id'] == 1)
    unused_row = next(i for i, r in enumerate(prepared['rows']) if r['id'] == 2)
    assert not present(dialog.table.item(assigned_row, 0)).flags() & Qt.ItemFlag.ItemIsEnabled
    present(dialog.table.item(unused_row, 0)).setCheckState(Qt.CheckState.Checked)
    assert dialog.selected() == [2] and not dialog.delete_button.isEnabled()
    assert 'Native game' in dialog.details.toPlainText() and 'native-second/profile.json' in dialog.details.toPlainText()
    dialog.acknowledge.setChecked(True)
    assert dialog.delete_button.isEnabled() and 'private receipt' in dialog.status.text()
    dialog.reject()
    assert len(mouse.writes) == before
    shiboken6.delete(dialog)


def test_native_storage_write_waits_for_reader_and_passes_exact_selection(app, tmp_path, monkeypatch):
    from gillete import gui_hardware, gui_native_library, native_profile_review
    from PySide6.QtTest import QTest
    from macro_helpers import library
    _, prepared = library(tmp_path)
    monkeypatch.setattr(gui_hardware, 'discover', list)
    monkeypatch.setattr(gui_hardware, 'journal_directory', lambda: tmp_path)
    monkeypatch.setattr(gui_native_library, 'NativeLibraryReview', lambda *args:
        SimpleNamespace(deleteLater=lambda: None, exec=lambda: gui_hardware.QDialog.DialogCode.Accepted, selected=lambda: [2],
                        acknowledge=SimpleNamespace(isChecked=lambda: True)))
    class Progress:
        def __init__(self, *args): self.canceled = SimpleNamespace(connect=lambda callback: None)
        def setWindowTitle(self, *args): pass
        def setWindowModality(self, *args): pass
        def setMinimumDuration(self, *args): pass
        def show(self): pass
    monkeypatch.setattr(gui_hardware, 'QProgressDialog', Progress)
    calls = []
    monkeypatch.setattr(native_profile_review, 'cleanup_review', lambda *args, **kwargs: calls.append((args, kwargs)) or {})
    panel = gui_hardware.HardwarePanel(lambda: Profile('test', 'Test'))
    monkeypatch.setattr(panel, 'run_job',
                        lambda _device, message, operation, success, **kwargs: operation(lambda value: None))
    device = SimpleNamespace(model=MODELS[1], product_id=0xE8)
    panel.job = running_job()
    panel.library_reviewed(device, prepared)
    panel.bind(MODELS[0])  # The page shows the other mouse now.
    QTest.qWait(20)
    assert not calls and panel.busy
    panel.job = None
    QTest.qWait(30)
    assert len(calls) == 1 and calls[0][0][2] == [2]
    assert calls[0][0][3].name == 'cleanup.json' and calls[0][1]['acknowledge_undo'] is True
    assert not panel.native_save_pending
    shiboken6.delete(panel)


def test_native_storage_acknowledgement_is_reset_when_selection_changes(app, tmp_path):
    from PySide6.QtCore import Qt
    from gillete.gui_native_library import NativeLibraryReview
    from macro_helpers import library
    _, prepared = library(tmp_path, both=True)
    dialog = NativeLibraryReview(prepared)
    for identifier in (1, 2):
        index = next(i for i, r in enumerate(prepared['rows']) if r['id'] == identifier)
        present(dialog.table.item(index, 0)).setCheckState(Qt.CheckState.Checked)
        assert not dialog.acknowledge.isChecked() and not dialog.delete_button.isEnabled()
        dialog.acknowledge.setChecked(True)
        assert dialog.delete_button.isEnabled()
    shiboken6.delete(dialog)


def test_discarding_native_storage_dialog_never_schedules_deletion(app, tmp_path, monkeypatch):
    from gillete import gui_hardware, gui_native_library, native_profile_review
    from macro_helpers import library
    _, prepared = library(tmp_path)
    monkeypatch.setattr(gui_hardware, 'discover', list)
    monkeypatch.setattr(gui_native_library, 'NativeLibraryReview', lambda *args:
        SimpleNamespace(deleteLater=lambda: None, exec=lambda: gui_hardware.QDialog.DialogCode.Rejected))
    monkeypatch.setattr(native_profile_review, 'cleanup_review', lambda *args, **kwargs:
        (_ for _ in ()).throw(AssertionError('Deletion ran after Cancel')))
    panel = gui_hardware.HardwarePanel(lambda: Profile('test', 'Test'))
    panel.library_reviewed(None, prepared)
    assert not panel.native_save_pending and 'Nothing was deleted' in panel.status.text()
    shiboken6.delete(panel)


def test_native_sequence_pad_records_desktop_modifiers_and_only_after_ready(app, tmp_path):
    from gillete.lab.native_sequence_pad import Pad
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from gillete.durable import read_journal
    output, ready = tmp_path / 'desktop.json', tmp_path / 'ready.json'
    pad = Pad(output, ready)
    pad.isActiveWindow = lambda: True
    key = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
    pad.eventFilter(pad, key)
    assert not pad.events
    ready.touch()
    pad.tick()
    pad.eventFilter(pad, key)
    assert read_journal(output)['events'][0]['modifiers'] == Qt.KeyboardModifier.ControlModifier.value
    pad.eventFilter(pad, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_A, Qt.KeyboardModifier.NoModifier))
    assert read_journal(output)['unexpected_keys']
    pad.close()
    assert read_journal(output)['closed']
    shiboken6.delete(pad)


def test_failed_save_changes_nothing_in_the_window_and_does_not_query_hardware(app, tmp_path, monkeypatch):
    from gillete import hardware
    monkeypatch.setattr(hardware, 'transport', lambda _: (_ for _ in ()).throw(AssertionError('Implicit hardware access')))
    warned = []
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warned.append(args[2]))
    offered, answers = [], [('Unsaved rename', True), ('', False)]
    monkeypatch.setattr(QInputDialog, 'getText', lambda *args, text: offered.append(text) or answers.pop(0))
    store = ProfileStore(tmp_path / 'profiles.json')
    window = MainWindow(store)
    original = deepcopy(window.config.json())
    def fail(*args, **kwargs): raise OSError('Disk full')
    monkeypatch.setattr(store, 'save', fail)
    window.rename()
    assert warned == ['Disk full'] and offered == ['Default', 'Unsaved rename']  # The name is not typed twice.
    assert window.config.json() == original
    assert window.profile.currentText() == 'Default'
    window.close()
    shiboken6.delete(window)


@pytest.mark.parametrize('model', MODELS)
def test_validation_pad_starts_countdown_only_for_matching_ready_signal(app, tmp_path, model):
    from gillete.lab.validation_pad import Pad
    from gillete.durable import durable_json
    ready = tmp_path / 'ready.json'
    pad = Pad(tmp_path / 'input.json', model=model, title='unique test', seconds=30, ready=ready)
    try:
        assert pad.preparation.isActive() and not pad.duration.isActive()
        pad.check_ready()
        assert not pad.duration.isActive()
        expected = 'front small index-finger' if model == MODELS[0] else 'ring-finger'
        assert expected in pad.instructions.text()
        durable_json(ready, {'version': 1, 'model': model, 'title': 'unique test', 'seconds': 30})
        pad.check_ready()
        assert pad.status.text().startswith('READY')
        assert pad.duration.isActive() and pad.duration.interval() == 30_000
        assert not pad.preparation.isActive() and not pad.readiness.isActive()
        pad.close()
        assert not pad.duration.isActive()
    finally:
        shiboken6.delete(pad)


def test_validation_pad_rejects_another_tests_readiness(app, tmp_path):
    from gillete.lab.validation_pad import Pad
    from gillete.durable import durable_json
    ready = tmp_path / 'ready.json'
    pad = Pad(tmp_path / 'input.json', model=MODELS[0], title='test one', seconds=30, ready=ready)
    try:
        pad.show()
        durable_json(ready, {'version': 1, 'model': MODELS[0], 'title': 'test two', 'seconds': 30})
        pad.check_ready()
        assert not pad.isVisible() and not pad.duration.isActive()
    finally:
        shiboken6.delete(pad)


def test_settings_dialog_preserves_existing_values_then_selects_a_stage(app, monkeypatch):
    snapshot = settings_snapshot()
    dialog = SettingsDialog(snapshot)
    assert dialog.current[0].value() == 1800 and dialog.rows[0][0].value() == 1200
    assert not dialog.review.isEnabled() and not plan(snapshot, dialog.collect()).changes
    dialog.active.setValue(2)
    assert tuple(b.value() for b in dialog.current) == (1000, 1000)
    dialog.rows[1][0].setValue(1100)
    assert tuple(b.value() for b in dialog.rows[1]) == (1100, 1100)
    assert tuple(b.value() for b in dialog.current) == (1100, 1100)
    dialog.polling.setCurrentIndex(dialog.polling.findData(500))
    seen = []
    def accept_preview(preview):
        seen.append(preview)
        return preview.DialogCode.Accepted
    monkeypatch.setattr(SettingsPreview, 'exec', accept_preview)
    dialog.review_changes()
    assert seen and dialog.result() == dialog.DialogCode.Accepted
    draft = present(dialog.draft)
    assert draft.dpi == (1100, 1100) and draft.active == 2 and draft.polling == 500
    shiboken6.delete(dialog)


def test_settings_dialog_shrinking_stages_keeps_selection_valid_and_allows_split_axes(app):
    dialog = SettingsDialog(settings_snapshot())
    dialog.active.setValue(5)
    dialog.count.setValue(2)
    assert dialog.active.value() == 2 and dialog.active.maximum() == 2
    assert dialog.table.isRowHidden(2)
    dialog.link_axes.setChecked(False)
    dialog.current[0].setValue(1350)
    assert dialog.collect().dpi == (1350, 1000)
    assert dialog.current[0].maximum() == 30000
    assert dialog.draft is None
    shiboken6.delete(dialog)


def test_unread_dpi_is_not_replaced_with_displayed_defaults_when_editing_polling(app):
    snapshot = settings_snapshot()
    del snapshot.settings['stages']
    dialog = SettingsDialog(snapshot)
    assert not dialog.dpi_available and dialog.polling_available
    dialog.polling.setCurrentIndex(dialog.polling.findData(125))
    draft = dialog.collect()
    assert draft.dpi is None and draft.stages is None and draft.active is None
    assert set(plan(snapshot, draft).changes) == {'polling'}
    shiboken6.delete(dialog)


def test_tray_profile_selection_is_per_mouse_durable_and_preserves_external_edits(app, tmp_path, monkeypatch):
    from gillete import profile_selection
    from PySide6.QtTest import QTest
    async def absent(*args, **kwargs): raise FileNotFoundError()
    monkeypatch.setattr(profile_selection, 'request', absent)
    monkeypatch.setattr(profile_selection, 'socket_path', lambda: tmp_path / 'runtime/control.sock')
    store = ProfileStore(tmp_path / 'profiles.json')
    config = store.read()
    config.profiles['work'] = Profile('work', 'Work')
    store.save(config, expected_revision=0)
    window = MainWindow(store)
    window.service.timer.stop()
    changed_elsewhere = store.read()
    changed_elsewhere.profiles['work'].name = 'Work renamed elsewhere'
    store.save(changed_elsewhere, expected_revision=changed_elsewhere.revision)
    window.populate_tray_menu()
    choices = submenu(window.tray_menu, 'Naga V2')
    next(a for a in choices.actions() if a.data() == 'work').trigger()
    for _ in range(100):
        QTest.qWait(5)
        if window.service.job is None: break
    assert window.service.job is None
    saved = store.read()
    assert saved.pinned == {MODELS[0]: 'work'}
    assert saved.profiles['work'].name == 'Work renamed elsewhere'
    window.populate_tray_menu()
    choices = submenu(window.tray_menu, 'Naga V2')
    assert next(a for a in choices.actions() if a.data() == 'work').isChecked()
    next(a for a in choices.actions() if a.data() == 'automatic').trigger()
    for _ in range(100):
        QTest.qWait(5)
        if window.service.job is None: break
    assert window.service.job is None
    assert store.read().pinned == {}
    window.close()
    shiboken6.delete(window)


def test_live_profile_selection_waits_for_the_service_and_close_hides_to_tray(app, tmp_path, monkeypatch):
    store = ProfileStore(tmp_path / 'profiles.json')
    window = MainWindow(store)
    window.service.timer.stop()
    window.service.last = {'running': True}
    calls = []
    monkeypatch.setattr(window.service, 'send', lambda *args, **kwargs: calls.append((args, kwargs)))
    window.select_pin(MODELS[1], 'default')
    assert calls == [(('pin', MODELS[1]), {'profile': 'default'})]
    assert not store.read().pinned
    tray: Any = SimpleNamespace(isVisible=lambda: True)
    window.tray = tray
    window.show()
    window.close()
    assert not window.isVisible()
    window.tray = None
    shiboken6.delete(window)


def test_missing_cached_service_status_still_routes_pin_through_worker(app, tmp_path, monkeypatch):
    store = ProfileStore(tmp_path / 'profiles.json')
    store.save(store.read(), expected_revision=0)
    window = MainWindow(store)
    window.service.timer.stop()
    window.service.last = None
    calls = []
    monkeypatch.setattr(window.service, 'send', lambda *args, **kwargs: calls.append((args, kwargs)))
    window.select_pin(MODELS[1], 'default')
    window.select_pin(MODELS[1], None)
    assert calls == [(('pin', MODELS[1]), {'profile': 'default'}), (('pin', MODELS[1]), {'profile': None})]
    assert not store.read().pinned
    shiboken6.delete(window)


def test_visual_selector_exposes_every_control_for_each_mouse_and_both_layers(app):
    selector = ControlSelector()
    emitted = []
    selector.edit_requested.connect(lambda control, shifted: emitted.append((control, shifted)))
    for model in MODELS:
        selector.refresh(model, Profile('p', 'P'))
        assert {c for c, b in selector.buttons.items() if not b.isHidden()} == set(MODEL_CONTROLS[model])
        for shifted in (False, True):
            selector.layer.setCurrentIndex(int(shifted))
            for control in MODEL_CONTROLS[model]:
                selector.buttons[control].click()
                assert emitted[-1] == (control, shifted)
    shiboken6.delete(selector)


def profile_editor(tmp_path, profile):
    store = ProfileStore(tmp_path / 'profiles.json')
    config = Configuration(profiles={'default': profile})
    store.save(config, expected_revision=0)
    return MainWindow(store), store


def test_shared_editor_uses_shared_value_and_keeps_mouse_overrides(app, tmp_path, monkeypatch):
    a, b, c = (Action('keys', keys=('KEY_' + key,)) for key in ('A', 'B', 'C'))
    profile = Profile('default', 'Default', Layers(normal={'side_1': a}),
                      {MODELS[0]: Layers(normal={'side_1': b})})
    window, store = profile_editor(tmp_path, profile)
    seen = []
    def edit(dialog):
        seen.append((dialog.action, dialog.windowTitle(), [label.text() for label in dialog.findChildren(QLabel)]))
        dialog.finish(c)
        return dialog.result()
    from PySide6.QtWidgets import QLabel
    monkeypatch.setattr(ActionDialog, 'exec', edit)
    asked = []
    window.choose_hidden_shared_scope = lambda *args: asked.append(args) or 'common'
    try:
        row = MODEL_CONTROLS[MODELS[0]].index('side_1')
        window.edit_mapping(row, 1)
        assert asked == [(MODELS[0], 'side_1', False, [MODELS[1]])]
        assert seen[0][0] == a and seen[0][1].startswith('Shared mapping')
        assert any('override takes priority' in text for text in seen[0][2])
        saved = store.read().profiles['default']
        assert saved.common.normal['side_1'] == c
        assert saved.resolve(MODELS[0], 'side_1') == b
        assert saved.resolve(MODELS[1], 'side_1') == c
        assert window.mapping.item(row, 1).text() == 'B\nThis mouse’s override'
        window.model.setCurrentIndex(1)
        assert window.mapping.item(row, 1).text() == 'C\nShared mapping'
    finally:
        shiboken6.delete(window)


def hidden_shared_edit(app, tmp_path, monkeypatch, choice):
    a, b, c = (Action('keys', keys=('KEY_' + key,)) for key in ('A', 'B', 'C'))
    profile = Profile('default', 'Default', Layers(normal={'side_1': a}),
                      {MODELS[0]: Layers(normal={'side_1': b})})
    window, store = profile_editor(tmp_path, profile)
    def edit(dialog):
        dialog.finish(c)
        return dialog.result()
    monkeypatch.setattr(ActionDialog, 'exec', edit)
    window.choose_hidden_shared_scope = lambda *args: choice
    try:
        window.edit_mapping(MODEL_CONTROLS[MODELS[0]].index('side_1'), 1)
        return store.read().profiles['default'], (a, b, c)
    finally:
        shiboken6.delete(window)


def test_hidden_shared_edit_can_be_saved_to_the_edited_mouse_override(app, tmp_path, monkeypatch):
    saved, (a, _b, c) = hidden_shared_edit(app, tmp_path, monkeypatch, 'device')
    assert saved.overrides[MODELS[0]].normal['side_1'] == c
    assert saved.common.normal['side_1'] == a  # the other mouse keeps its shared value
    assert saved.resolve(MODELS[0], 'side_1') == c
    assert saved.resolve(MODELS[1], 'side_1') == a


def test_hidden_shared_edit_cancel_saves_nothing(app, tmp_path, monkeypatch):
    saved, (a, b, _c) = hidden_shared_edit(app, tmp_path, monkeypatch, None)
    assert saved.common.normal['side_1'] == a
    assert saved.overrides[MODELS[0]].normal['side_1'] == b


def test_shared_edit_without_hiding_override_does_not_ask(app, tmp_path, monkeypatch):
    a, c = Action('keys', keys=('KEY_A',)), Action('keys', keys=('KEY_C',))
    window, store = profile_editor(tmp_path, Profile('default', 'Default', Layers(normal={'side_1': a})))
    def edit(dialog):
        dialog.finish(c)
        return dialog.result()
    monkeypatch.setattr(ActionDialog, 'exec', edit)
    window.choose_hidden_shared_scope = lambda *args: pytest.fail('asked without a hiding override')
    try:
        window.edit_mapping(MODEL_CONTROLS[MODELS[0]].index('side_1'), 1)
        assert store.read().profiles['default'].common.normal['side_1'] == c
    finally:
        shiboken6.delete(window)


def test_hidden_shared_prompt_names_the_mice_it_would_reach(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    window, _ = profile_editor(tmp_path, Profile('default', 'Default'))
    seen = []
    def answer(box):
        seen.append((box.text(), box.informativeText(), [b.text() for b in box.buttons()]))
        next(b for b in box.buttons() if b.text() == 'Save to this mouse’s override').click()
        return 0
    monkeypatch.setattr(QMessageBox, 'exec', answer)
    try:
        assert window.choose_hidden_shared_scope(MODELS[0], 'dpi_down', False, [MODELS[1]]) == 'device'
        text, info, buttons = seen[0]
        assert 'DPI down' in text and 'won’t reach it' in text
        assert 'Naga V3 Pro' in info
        assert 'Save as shared anyway' in buttons
        seen.clear()
        assert window.choose_hidden_shared_scope(MODELS[0], 'dpi_down', True, []) == 'device'
        assert 'no other mouse' in seen[0][1] and 'HyperShift' in seen[0][0]
    finally:
        shiboken6.delete(window)


def test_override_editor_creates_and_removes_only_selected_layer_with_roundtrip(app, tmp_path, monkeypatch):
    a, b, c = (Action('keys', keys=('KEY_' + key,)) for key in ('A', 'B', 'C'))
    profile = Profile('default', 'Default', Layers(normal={'side_1': a}, shifted={'side_1': b}),
                      {MODELS[1]: Layers(normal={'side_1': c})})
    window, store = profile_editor(tmp_path, profile)
    seen = []
    def edit(dialog):
        seen.append(dialog.action)
        dialog.finish(c)
        return dialog.result()
    monkeypatch.setattr(ActionDialog, 'exec', edit)
    try:
        window.scope.setCurrentIndex(1)
        row = MODEL_CONTROLS[MODELS[0]].index('side_1')
        window.edit_mapping(row, 2)
        assert seen == [b]
        saved = store.read().profiles['default']
        assert saved.resolve(MODELS[0], 'side_1') == a and saved.resolve(MODELS[0], 'side_1', True) == c
        assert saved.resolve(MODELS[1], 'side_1') == c and saved.resolve(MODELS[1], 'side_1', True) == b
        window.change_mapping('side_1', True, None)
        saved = store.read().profiles['default']
        assert MODELS[0] not in saved.overrides and saved.common.shifted['side_1'] == b
        assert saved.overrides[MODELS[1]].normal['side_1'] == c
        assert window.mapping.item(row, 2).text() == 'B\nShared mapping'
        assert store.read().revision == 3
        # Removing a non-existent override neither removes shared state nor saves.
        window.change_mapping('side_1', True, None)
        assert store.read().revision == 3
    finally:
        shiboken6.delete(window)


def test_v3_only_assignments_stay_visible_on_v2_and_navigation_never_remaps_them(app, tmp_path, monkeypatch):
    from gillete import hardware
    monkeypatch.setattr(hardware, 'inspect', lambda *_: (_ for _ in ()).throw(AssertionError('Implicit mouse read')))
    trigger = Action('hypershift', playback='held')
    profile = Profile('default', 'Default', Layers(normal={'ring_finger': trigger}),
                      {MODELS[1]: Layers(shifted={'top_rear': Action('keys', keys=('KEY_A',))})},
                      {MODELS[1]: Layers(normal={'profile_button': Action('keys', keys=('KEY_F24',))})})
    window, store = profile_editor(tmp_path, profile)
    original = store.path.read_bytes()
    try:
        assert window.mapping.rowCount() == 24 and not window.other_mouse.isHidden()
        row = window.mapping_rows.index((MODELS[1], 'ring_finger'))
        assert 'V3 only' in window.mapping.item(row, 0).text()
        assert 'HyperShift · held' in window.mapping.item(row, 1).text()
        button_row = window.mapping_rows.index((MODELS[1], 'profile_button'))
        assert 'Standalone: F24' in window.mapping.item(button_row, 1).text()
        window.mapping.setCurrentCell(row, 1)
        assert window.control_selector.selected is None
        assert 'V3 Pro only' in window.control_selector.assignment.text()
        with pytest.raises(ValueError, match='physical control'):
            window.change_mapping('ring_finger', False, Action('disabled'))
        window.edit_mapping(row, 1)
        assert window.model.currentData() == MODELS[1]
        assert window.control_selector.selected == 'ring_finger'
        assert window.other_mouse.isHidden() and window.mapping.rowCount() == 25
        window.model.setCurrentIndex(0)
        window.other_mouse.click()
        assert window.model.currentData() == MODELS[1]
        assert store.path.read_bytes() == original
        assert 'ring_finger' not in window.current().overrides.get(MODELS[0], Layers()).normal
    finally:
        shiboken6.delete(window)


def test_mapping_save_failure_restores_shared_overrides_and_visible_values(app, tmp_path, monkeypatch):
    a, b = Action('keys', keys=('KEY_A',)), Action('keys', keys=('KEY_B',))
    profile = Profile('default', 'Default', Layers(normal={'side_1': a}),
                      {MODELS[0]: Layers(shifted={'side_1': b})})
    window, store = profile_editor(tmp_path, profile)
    original = store.read().json()
    monkeypatch.setattr(QMessageBox, 'warning', lambda *_: None)
    def fail(*args, **kwargs): raise OSError('Disk full')
    monkeypatch.setattr(store, 'save', fail)
    try:
        window.scope.setCurrentIndex(1)
        window.change_mapping('side_1', True, None)
        assert window.config.json() == original
        row = MODEL_CONTROLS[MODELS[0]].index('side_1')
        assert window.mapping.item(row, 2).text() == 'B\nThis mouse’s override'
        window.scope.setCurrentIndex(0)
        window.change_mapping('side_1', False, Action('disabled'))
        assert window.config.json() == original and store.read().json() == original
        assert window.mapping.item(row, 1).text() == 'A\nShared mapping'
    finally:
        shiboken6.delete(window)


def test_shared_shift_edit_is_available_behind_a_mouse_specific_trigger(app, tmp_path, monkeypatch):
    a, b = Action('keys', keys=('KEY_A',)), Action('keys', keys=('KEY_B',))
    profile = Profile('default', 'Default', Layers(normal={'side_1': a}, shifted={'side_1': a}),
                      {MODELS[0]: Layers(normal={'side_1': Action('hypershift', playback='held')})})
    window, store = profile_editor(tmp_path, profile)
    def edit(dialog):
        assert dialog.action == a
        dialog.finish(b)
        return dialog.result()
    monkeypatch.setattr(ActionDialog, 'exec', edit)
    # An override there would not reach this mouse either: the trigger stays active.
    window.choose_hidden_shared_scope = lambda *args: pytest.fail('asked behind a HyperShift trigger')
    try:
        window.edit_mapping(MODEL_CONTROLS[MODELS[0]].index('side_1'), 2)
        saved = store.read().profiles['default']
        assert saved.resolve(MODELS[0], 'side_1', True).kind == 'hypershift'
        assert saved.resolve(MODELS[1], 'side_1', True) == b
    finally:
        shiboken6.delete(window)


def test_service_panel_distinguishes_backoff_waiting_and_actionable_failure(app, tmp_path):
    from gillete.gui_service import ServicePanel
    from gillete.service import Daemon
    store = ProfileStore(tmp_path / 'profiles.json')
    panel = ServicePanel(store)
    panel.timer.stop()
    data = Daemon(store).status()
    try:
        state = data['devices'][MODELS[0]]
        state.update(requested=True, retry_in_ms=4500, error='Mouse transport unavailable')
        panel.status(data)
        assert 'retrying in 5s' in panel.labels[MODELS[0]].text()
        assert panel.disable[MODELS[0]].isEnabled() and not panel.enable[MODELS[0]].isEnabled()
        state['retry_in_ms'] = 0
        panel.status(data)
        assert 'waiting to reconnect' in panel.labels[MODELS[0]].text()
        state.update(requested=False, error='Invalid mapping in profile Timeout')
        panel.status(data)
        assert 'disabled' in panel.labels[MODELS[0]].text()
        assert 'Invalid mapping in profile Timeout' in panel.info.toPlainText()
        assert panel.enable[MODELS[0]].isEnabled() and not panel.disable[MODELS[0]].isEnabled()
    finally:
        shiboken6.delete(panel)


def fake_systemctl(tmp_path, monkeypatch, start_status=0):
    """A systemctl on PATH that knows gillete.service and records each call."""
    import json
    import sys
    tools = tmp_path / 'bin'
    tools.mkdir(parents=True)
    script = tools / 'systemctl'
    script.write_text(f'#!{sys.executable}\n'
                      'import json, sys\n'
                      f'with open({str(tmp_path / "systemctl.log")!r}, "a") as log: log.write(json.dumps(sys.argv[1:]) + "\\n")\n'
                      f'if sys.argv[2] == "start" and {start_status}:\n'
                      '    sys.stderr.write("Job for gillete.service failed.\\n")\n'
                      f'    raise SystemExit({start_status})\n')
    script.chmod(0o755)
    monkeypatch.setenv('PATH', f'{tools}{os.pathsep}{os.environ["PATH"]}')
    return lambda: [json.loads(line) for line in (tmp_path / 'systemctl.log').read_text().splitlines()] \
        if (tmp_path / 'systemctl.log').exists() else []


def detached_spawns(monkeypatch):
    import gillete.gui_service as module
    spawned = []
    monkeypatch.setattr(module, 'QProcess', SimpleNamespace(
        startDetached=lambda program, arguments: spawned.append((program, arguments)) or (True, 1)))
    return spawned


def test_service_start_uses_the_installed_user_unit_for_the_default_profile_file(app, tmp_path, monkeypatch):
    from gillete.gui_service import ServicePanel, start_service_process
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    spawned = detached_spawns(monkeypatch)
    for start_status in (0, 1):
        calls = fake_systemctl(tmp_path / str(start_status), monkeypatch, start_status)
        panel = ServicePanel(ProfileStore())
        panel.timer.stop()
        try:
            if start_status:
                with pytest.raises(RuntimeError, match=r'Could not start gillete\.service .*exit status 1.*failed'):
                    start_service_process(panel.store.path)
            else:
                panel.service_started(start_service_process(panel.store.path))
                assert panel.info.toPlainText().startswith('Starting service')
            assert calls() == [['--user', verb, 'gillete.service'] for verb in ('cat', 'reset-failed', 'start')]
        finally:
            shiboken6.delete(panel)
    assert spawned == []


def test_service_start_keeps_the_detached_spawn_for_an_alternate_profile_file_or_no_unit(app, tmp_path, monkeypatch):
    import sys
    from gillete.gui_service import ServicePanel, start_service_process
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'config'))
    calls = fake_systemctl(tmp_path, monkeypatch)
    spawned = detached_spawns(monkeypatch)
    alternate = tmp_path / 'other/profiles.json'
    panel = ServicePanel(ProfileStore(alternate))
    panel.timer.stop()
    try:
        panel.service_started(start_service_process(panel.store.path))
        assert calls() == []
        assert spawned == [(sys.executable, ['-m', 'gillete.cli', '--config', str(alternate), 'daemon'])]
        assert panel.info.toPlainText().startswith('Starting service')
    finally:
        shiboken6.delete(panel)
    # The default profile file without an installed unit also keeps the detached spawn.
    (tmp_path / 'bin/systemctl').write_text(f'#!{sys.executable}\nraise SystemExit(1)\n')
    default = ProfileStore()
    panel = ServicePanel(default)
    panel.timer.stop()
    try:
        panel.service_started(start_service_process(panel.store.path))
        assert spawned[-1] == (sys.executable, ['-m', 'gillete.cli', '--config', str(default.path), 'daemon'])
    finally:
        shiboken6.delete(panel)


@pytest.mark.parametrize('look', ['journalctl --user -u gillete.service -n 50', 'gillete --config /x/profiles.json daemon'])
def test_a_service_that_was_started_but_never_answers_is_reported_once(app, tmp_path, monkeypatch, look):
    from gillete import gui_service
    from gillete.service import Daemon
    clock = [100.0]
    monkeypatch.setattr(gui_service, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    store = ProfileStore(tmp_path / 'profiles.json')
    panel = gui_service.ServicePanel(store)
    panel.timer.stop()
    told = []
    panel.command_failed.connect(lambda command, problem: told.append((command, problem)))
    try:
        panel.service_started(gui_service.ServiceStart(look))
        clock[0] += 2
        panel.failed('The service is not running', True, absent=True)
        assert not told and panel.info.toPlainText() == gui_service.STARTING
        clock[0] += gui_service.START_SECONDS
        for _ in range(3):
            panel.failed('The service is not running', True, absent=True)
        (command, problem), = told
        assert command == 'ensure-service' and 'does not answer' in problem and f'“{look}”' in problem
        assert panel.info.toPlainText() == problem and panel.start_button.isEnabled()
        # One that does answer is not reported when it stops much later.
        panel.service_started(gui_service.ServiceStart(look))
        panel.status(Daemon(store).status())
        clock[0] += 3600
        panel.failed('The service is not running', True, absent=True)
        assert len(told) == 1 and 'Lost contact' in panel.info.toPlainText()
    finally:
        shiboken6.delete(panel)


def test_diagnostics_refresh_service_updates_and_disconnection_never_open_hardware(app, tmp_path, monkeypatch):
    from gillete import gui_diagnostics, hid
    from gillete.devices import Device
    from gillete.diagnostics import transport_identity
    from gillete.service import Daemon
    device = Device(MODELS[1], 'Naga V3 Pro', '2.4 GHz', 0xE8, '/usb/1-2', 'private-serial',
                    [{'kind': 'hidraw', 'number': '03', 'path': '/dev/hidraw9', 'readable': True, 'writable': False}])
    devices, scans = [device], []
    def discover():
        scans.append(True)
        return list(devices)
    def forbidden(*_): raise AssertionError('Diagnostics must not open a device')
    monkeypatch.setattr(gui_diagnostics, 'discover', discover)
    monkeypatch.setattr(gui_diagnostics.os, 'access', lambda *_: True)
    monkeypatch.setattr(hid.ReadOnlyHID, '__enter__', forbidden)
    panel = gui_diagnostics.DiagnosticsPanel()
    def status(name):
        return next(panel.checks.item(r, 1).text() for r in range(panel.checks.rowCount())
                    if panel.checks.item(r, 0).text() == name)
    try:
        panel.refresh_devices()
        assert status('Mouse configuration') == 'Access missing'
        assert 'private-serial' not in panel.summary.text() + panel.selector.currentText()
        data = Daemon(ProfileStore(tmp_path / 'profiles.json')).status()
        data['devices'][MODELS[1]].update(active=True, requested=True, transport=transport_identity(device))
        panel.set_service_state(data)
        assert status('Input ownership') == 'Held by Gillete' and len(scans) == 1
        panel.set_service_state(None, 'Status request timed out')
        assert status('Input ownership') == 'Not tested' and len(scans) == 1
        devices.clear()
        panel.refresh_devices()
        assert panel.selector.currentIndex() == -1
        assert panel.checks.rowCount() == panel.capabilities.rowCount() == panel.nodes.rowCount() == 0
        assert 'No supported' in panel.summary.text()
    finally:
        shiboken6.delete(panel)


def test_diagnostics_keeps_selected_transport_across_discovery_order_changes(app, monkeypatch):
    from gillete import gui_diagnostics
    from gillete.devices import Device
    first = Device(MODELS[0], 'V2', '2.4 GHz', 0xB4, '/usb/1-2', '')
    second = Device(MODELS[1], 'V3', 'USB wired', 0xE7, '/usb/1-3', '')
    devices = [first, second]
    monkeypatch.setattr(gui_diagnostics, 'discover', lambda: devices)
    panel = gui_diagnostics.DiagnosticsPanel()
    try:
        panel.refresh_devices()
        panel.selector.setCurrentIndex(1)
        devices.reverse()
        panel.refresh_devices()
        assert panel.selector.currentData().product_id == 0xE7
        assert panel.capabilities.item(2, 1).text() == 'Not offered'
        def fail(): raise OSError('Discovery failed')
        monkeypatch.setattr(gui_diagnostics, 'discover', fail)
        panel.refresh_devices()
        assert not panel.checks.rowCount() and not panel.capabilities.rowCount()
        assert 'Discovery failed' in panel.summary.text()
        panel.set_service_state(None, 'Service unavailable')
        assert 'Discovery failed' in panel.summary.text()
    finally:
        shiboken6.delete(panel)


def test_application_picker_matches_literal_app_ids_and_optional_titles(app):
    selected = Window('a', '[Wine]*game?', 'Game [1]*?', '/usr/bin/wine')
    picker = ApplicationPicker([selected])
    rule = picker.rule('default')
    assert rule.matches(MODELS[0], selected)
    assert rule.matches(MODELS[0], Window('b', selected.app_class, 'Different document', selected.executable))
    assert not rule.matches(MODELS[0], Window('c', 'WgameX', selected.title, selected.executable))
    picker.match_title.setChecked(True)
    rule = picker.rule('default')
    assert rule.matches(MODELS[1], selected)
    assert not rule.matches(MODELS[1], Window('b', selected.app_class, 'Game 1hello', selected.executable))
    shiboken6.delete(picker)


def test_rule_preview_explains_per_mouse_pins_matches_and_no_focused_window(app):
    from gillete.gui_rule_preview import RulePreviewDialog
    from gillete.profiles import Rule
    from PySide6.QtCore import Qt
    config = Configuration()
    config.profiles['game'] = Profile('game', '<Game>')
    config.profiles['work'] = Profile('work', 'Work')
    config.pinned[MODELS[1]] = 'default'
    config.rules = [Rule('game', app_class='wine', title='*Warcraft*', executable='*/Wow.exe', model=MODELS[0], priority=20),
                    Rule('work', app_class='wine'), Rule('work', app_class='wine', priority=100, enabled=False)]
    before = deepcopy(config.json())
    dialog = RulePreviewDialog(config)
    try:
        dialog.set_windows([Window('0x1','wine','World of Warcraft <raid>','/games/Wow.exe')])
        dialog.windows.setCurrentIndex(1)
        assert '<Game> (rule 1, priority 20)' in dialog.results[MODELS[0]].text()
        assert 'Default (manual pin)' in dialog.results[MODELS[1]].text()
        assert 'Automatic would choose: Work (rule 2' in dialog.results[MODELS[1]].text()
        assert dialog.results[MODELS[0]].textFormat() == Qt.TextFormat.PlainText
        assert present(dialog.rules.item(0,3)).text() == 'First automatic match'
        assert present(dialog.rules.item(0,4)).text() == 'Other mouse'
        assert present(dialog.rules.item(1,3)).text().startswith('Matches;')
        assert present(dialog.rules.item(2,3)).text() == 'Disabled'
        dialog.fields['title'].setText('An unrelated program')
        assert 'Work (rule 2' in dialog.results[MODELS[0]].text()
        dialog.no_window.setChecked(True)
        assert 'Default (default profile)' in dialog.results[MODELS[0]].text()
        assert 'Default (manual pin)' in dialog.results[MODELS[1]].text()
        assert not dialog.fields['title'].isEnabled()
        assert config.json() == before
        config.profiles['default'].name = 'Changed after opening'
        config.rules.clear()
        config.pinned[MODELS[0]] = 'work'
        config.defaults[MODELS[0]] = 'work'
        dialog.render()
        assert 'Default (default profile)' in dialog.results[MODELS[0]].text()
    finally:
        shiboken6.delete(dialog)


def test_the_rule_preview_says_what_a_change_decides_once(app, monkeypatch):
    from gillete import gui_rule_preview
    from gillete.profiles import Rule
    config = Configuration()
    config.profiles['game'] = Profile('game', 'Game')
    config.profiles['work'] = Profile('work', 'Work')
    config.rules = [Rule('game', app_class='wine', title='Raid', executable='/wow'), Rule('work', app_class='wine')]
    spoken = []
    monkeypatch.setattr(gui_rule_preview, 'announce', lambda _widget, message: spoken.append(message))
    dialog = gui_rule_preview.RulePreviewDialog(config)
    try:
        dialog.show()
        dialog.set_windows([Window('0x1', 'wine', 'Raid', '/wow')])
        dialog.windows.setCurrentIndex(1)  # Fills three boxes. With the first alone it would be Work.
        assert spoken == ['Naga V2 HyperSpeed: Game (rule 1, priority 0)\nNaga V3 Pro: Game (rule 1, priority 0)']
        dialog.fields['title'].setText('Raids')
        dialog.fields['title'].setText('Raids!')  # Decides the same.
        assert spoken[1:] == ['Naga V2 HyperSpeed: Work (rule 2, priority 0)\nNaga V3 Pro: Work (rule 2, priority 0)']
    finally:
        shiboken6.delete(dialog)


def test_rule_preview_keeps_manual_input_on_window_load_failure_or_oversized_details(app):
    from gillete.gui_rule_preview import RulePreviewDialog
    dialog = RulePreviewDialog(Configuration())
    try:
        dialog.fields['app_class'].setText('code')
        dialog.request_windows()
        assert not dialog.load_button.isEnabled()
        dialog.windows_failed('No desktop session')
        assert dialog.load_button.isEnabled() and 'Manual preview remains available' in dialog.window_status.text()
        assert dialog.fields['app_class'].text() == 'code'
        dialog.set_windows([])
        assert dialog.windows.count() == 1 and 'No selectable windows' in dialog.window_status.text()
        dialog.set_windows([Window('large','game','x'*65537)])
        dialog.windows.setCurrentIndex(1)
        assert dialog.windows.currentIndex() == 0 and dialog.fields['app_class'].text() == 'code'
        assert 'exceed the preview limit' in dialog.window_status.text()
    finally:
        shiboken6.delete(dialog)


def test_startup_preferences_preserve_external_profile_edits_and_do_not_activate(app, tmp_path, monkeypatch):
    from gillete import control_client
    async def forbidden(*args, **kwargs): raise AssertionError('Preferences must not send service commands')
    monkeypatch.setattr(control_client, 'request', forbidden)
    store = ProfileStore(tmp_path / 'profiles.json')
    entry = AutostartEntry(store.path, path=tmp_path / 'autostart/gillete.desktop')
    panel = StartupPanel(store, entry=entry)
    changed = store.read()
    changed.profiles['default'].name = 'Changed elsewhere'
    store.save(changed, expected_revision=0)
    panel.mice[MODELS[1]].setChecked(True)
    panel.save_mice()
    assert store.read().startup_models == [MODELS[1]]
    assert store.read().profiles['default'].name == 'Changed elsewhere'
    assert not entry.path.exists()
    panel.desktop.setChecked(True)
    assert entry.enabled()
    panel.desktop.setChecked(False)
    assert not entry.enabled()
    before = store.path.read_bytes()
    def fail(*args, **kwargs): raise OSError('Disk full')
    monkeypatch.setattr(store, 'save', fail)
    panel.mice[MODELS[0]].setChecked(True)
    panel.save_mice()
    assert 'Not saved' in panel.result.text() and store.path.read_bytes() == before
    shiboken6.delete(panel)


def test_emergency_shortcut_preferences_are_local_and_preserve_unrelated_edits(app, tmp_path, monkeypatch):
    from gillete import control_client
    async def forbidden(*args, **kwargs): raise AssertionError('Saving must not contact the compositor or service')
    monkeypatch.setattr(control_client, 'request', forbidden)
    store = ProfileStore(tmp_path / 'profiles.json')
    entry = AutostartEntry(store.path, path=tmp_path / 'autostart/gillete.desktop')
    panel = StartupPanel(store, entry=entry)
    try:
        external = store.read()
        external.profiles['default'].name = 'Edited elsewhere'
        external.startup_models = [MODELS[1]]
        external.pinned[MODELS[0]] = 'default'
        store.save(external, expected_revision=0)
        for name, box in panel.stop_mods.items(): box.setChecked(name in ('Super', 'Shift'))
        panel.stop_key.setCurrentText('F8')
        panel.save_stop_button.click()
        saved = store.read()
        assert saved.emergency_shortcut == 'Shift+Super+F8'
        assert saved.profiles == external.profiles and saved.pinned == external.pinned
        assert saved.startup_models == [MODELS[1]] and saved.rules == external.rules
        assert 'restart' in panel.stop_result.text() and not entry.path.exists()
        before = store.path.read_bytes()
        def fail(*args, **kwargs): raise OSError('Disk full')
        monkeypatch.setattr(store, 'save', fail)
        panel.stop_key.setCurrentText('F9')
        panel.save_stop_button.click()
        assert 'Not saved' in panel.stop_result.text() and store.path.read_bytes() == before
    finally:
        shiboken6.delete(panel)


def test_software_control_displays_active_and_pending_emergency_shortcuts(app, tmp_path):
    from gillete.gui_service import ServicePanel
    from gillete.service import Daemon
    store = ProfileStore(tmp_path / 'profiles.json')
    daemon = Daemon(store)
    shortcut_of(daemon).installed = daemon.coordinator.emergency_ready = True
    present(daemon.coordinator.config).emergency_shortcut = 'Super+F8'
    panel = ServicePanel(store)
    try:
        panel.status(daemon.status())
        text = panel.info.toPlainText()
        assert 'Active emergency stop: Ctrl+Alt+Pause' in text
        assert 'Saved emergency shortcut: Super+F8' in text and 'restart' in text
        daemon.coordinator.emergency_ready, daemon.emergency.error = False, 'Hyprland did not answer in time'
        panel.status(daemon.status())
        assert 'Emergency stop is not bound: Hyprland did not answer in time' in panel.info.toPlainText()
    finally:
        panel.shutdown_ui()
        shiboken6.delete(panel)


def test_installed_app_picker_filters_and_saves_only_the_selected_target(app, monkeypatch):
    from PySide6.QtWidgets import QDialogButtonBox
    apps = [DesktopApplication('editor.desktop', 'Editor', 'Edit source files'),
            DesktopApplication('game.desktop', 'Game', 'Play a game')]
    picker = InstalledApplicationPicker(applications=apps, selected='editor.desktop')
    assert picker.selected() == apps[0]
    picker.search.setText('game')
    assert picker.selected() is None
    assert not picker.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()
    picker.apps.setCurrentRow(1)
    assert picker.selected() == apps[1]
    shiboken6.delete(picker)
    dialog = ActionDialog(Action('launch', argv=('/usr/bin/old', 'argument')), {})
    dialog.launch_type.setCurrentIndex(1)
    dialog.save()
    assert 'Choose an installed' in dialog.error.text()
    dialog.desktop_id = 'editor.desktop'
    dialog.desktop_name.setText('Editor')
    dialog.save()
    assert dialog.action.desktop_id == 'editor.desktop' and dialog.action.argv == ()
    shiboken6.delete(dialog)


def test_macro_builder_timing_and_bulk_retime_preserve_shortcut_order(app, monkeypatch):
    from PySide6.QtWidgets import QInputDialog
    dialog = ActionDialog(Action(), {})
    dialog.macro.typed.setText('Alt+H, O, A')
    dialog.macro.hold.setValue(65)
    dialog.macro.gap.setValue(175)
    dialog.macro.build()
    steps = dialog.macro.read()
    assert [s.milliseconds for s in steps if s.kind == 'wait'] == [65, 175, 65, 175, 65]
    monkeypatch.setattr(QInputDialog, 'getInt', lambda *_args: (80, True))
    dialog.macro.retime()
    assert [s for s in dialog.macro.read() if s.kind != 'wait'] == [s for s in steps if s.kind != 'wait']
    assert [s.milliseconds for s in dialog.macro.read() if s.kind == 'wait'] == [80] * 5
    dialog.save()
    assert dialog.result() == dialog.DialogCode.Accepted
    shiboken6.delete(dialog)


class RecordingSource:
    def __init__(self, path, events=(), held=(), caps=None, fail_active=False):
        self.path, self.events, self.held = path, list(events), held
        self.fd, self.writer = os.pipe()
        self.closed = False
        self.caps, self.fail_active = caps, fail_active

    def capabilities(self):
        from evdev import ecodes as E
        return self.caps or {E.EV_KEY: [E.KEY_A]}

    def active_keys(self):
        if self.fail_active:
            raise OSError('Device disconnected during setup')
        return self.held

    def read(self):
        events, self.events = self.events, []
        return iter(events)

    def close(self):
        if not self.closed:
            os.close(self.fd)
            os.close(self.writer)
            self.closed = True

    def grab(self):
        raise AssertionError('Recording must never grab input')


def recording_event(timestamp, kind, code, value):
    from evdev import InputEvent
    seconds = int(timestamp)
    return InputEvent(seconds, round((timestamp - seconds) * 1_000_000), kind, code, value)


def test_recording_skips_uinput_devices_but_keeps_bluetooth_uhid_keyboards(tmp_path):
    from gillete.gui_recording import virtual_source
    devices, classes = tmp_path / 'devices', tmp_path / 'class'
    targets = {
        'event1': devices / 'virtual/input/input198',  # uinput: Gillete's own output
        'event2': devices / 'virtual/misc/uhid/0005:16C0:27DB.00AB/input/input191',  # Bluetooth keyboard
        'event3': devices / 'pci0000:00/usb5/5-1/5-1.1:1.0/0003:16C0:27DB.0054/input/input104',
    }
    for name, target in targets.items():
        target.mkdir(parents=True)
        (classes / name).mkdir(parents=True)
        (classes / name / 'device').symlink_to(target)
    assert virtual_source('/dev/input/event1', classes, devices)
    assert not virtual_source('/dev/input/event2', classes, devices)
    assert not virtual_source('/dev/input/event3', classes, devices)


def setup_recording(monkeypatch, sources, *, virtual=()):
    from gillete import gui_recording as recording
    monkeypatch.setattr(recording, 'list_devices', lambda: [*sources, *virtual])
    monkeypatch.setattr(recording, 'virtual_source', lambda path: path in virtual)
    opened = []
    def open_source(path):
        opened.append(path)
        return sources[path]
    monkeypatch.setattr(recording, 'InputDevice', open_source)
    monkeypatch.setattr(recording.fcntl, 'ioctl', lambda *_args: 0)
    return opened


@pytest.mark.parametrize('key', [Qt.Key.Key_Space, Qt.Key.Key_Escape, Qt.Key.Key_Return, Qt.Key.Key_A, Qt.Key.Key_Tab,
                                 Qt.Key.Key_Backtab])
def test_a_key_that_is_being_recorded_does_nothing_to_the_dialog(app, monkeypatch, key):
    from evdev import ecodes as E
    pressed = [recording_event(10, E.EV_KEY, E.KEY_SPACE, 1), recording_event(10.1, E.EV_KEY, E.KEY_SPACE, 0),
               recording_event(10.2, E.EV_KEY, E.KEY_F12, 1)]
    source = RecordingSource('keyboard', [])
    setup_recording(monkeypatch, {'keyboard': source})
    dialog, closed = RecordingDialog(), []
    dialog.finished.connect(closed.append)
    try:
        dialog.show()
        dialog.activateWindow()
        QTest.mouseClick(dialog.start_button, Qt.MouseButton.LeftButton)
        app.processEvents()
        assert app.focusWidget() is dialog.status and dialog.stop_button.isEnabled()
        QTest.keyClick(app.focusWidget(), key)
        assert not closed and dialog.sources and app.focusWidget() is dialog.status
        source.events = pressed
        dialog.drain(source)
        assert closed == [QDialog.DialogCode.Accepted]
        assert [step.key for step in present(dialog.action).steps if step.key] == ['KEY_SPACE'] * 2
    finally:
        dialog.reject()
        dialog.deleteLater()


def test_the_desktops_close_shortcut_does_not_lose_a_recording(app, monkeypatch):
    source = RecordingSource('keyboard', [])
    setup_recording(monkeypatch, {'keyboard': source})
    dialog, closed = RecordingDialog(), []
    dialog.finished.connect(closed.append)
    try:
        dialog.show()
        dialog.begin()
        assert not dialog.close() and dialog.isVisible() and dialog.sources == [source] and not closed
        assert dialog.status.text() == 'Still recording. Press F12 to finish, or choose Discard.'
        dialog.failed('The keyboard is gone.')
        assert dialog.close() and closed == [QDialog.DialogCode.Rejected]
    finally:
        dialog.reject()
        dialog.deleteLater()


def test_recording_merges_interfaces_sorts_timestamps_and_excludes_synthetic_and_stop_key(app, monkeypatch):
    from evdev import ecodes as E
    a = RecordingSource('keyboard-a', [recording_event(10, E.EV_KEY, E.KEY_LEFTALT, 1),
                                      recording_event(10.05, E.EV_KEY, E.KEY_LEFTSHIFT, 0),
                                      recording_event(10.21, E.EV_KEY, E.KEY_LEFTALT, 0),
                                      recording_event(10.8, E.EV_KEY, E.KEY_F12, 1)], held=(E.KEY_LEFTSHIFT,))
    b = RecordingSource('keyboard-b', [recording_event(10.02, E.EV_KEY, E.KEY_LEFTALT, 1),
                                      recording_event(10.1, E.EV_KEY, E.KEY_H, 1),
                                      recording_event(10.2, E.EV_KEY, E.KEY_H, 0),
                                      recording_event(10.3, E.EV_KEY, E.KEY_LEFTALT, 0)])
    mouse = RecordingSource('mouse', [recording_event(10.5, E.EV_KEY, E.BTN_LEFT, 1),
                                      recording_event(10.6, E.EV_KEY, E.BTN_LEFT, 0),
                                      recording_event(10.65, E.EV_REL, E.REL_X, 5),
                                      recording_event(10.7, E.EV_REL, E.REL_WHEEL, -1)],
                            caps={E.EV_KEY: [E.BTN_LEFT], E.EV_REL: [E.REL_X, E.REL_WHEEL]})
    sources = {s.path: s for s in (a, b, mouse)}
    opened = setup_recording(monkeypatch, sources, virtual=('Gillete virtual input',))
    dialog = RecordingDialog()
    assert not opened
    dialog.begin()
    assert set(opened) == set(sources)
    # Dispatch the later events first; finishing drains the other interfaces.
    dialog.drain(b)
    dialog.drain(a)
    assert dialog.result() == dialog.DialogCode.Accepted
    steps = present(dialog.action).steps
    keys = [(s.kind, s.key) for s in steps if s.kind in ('down', 'up')]
    assert keys[:4] == [('down', 'KEY_LEFTALT'), ('down', 'KEY_H'), ('up', 'KEY_H'), ('up', 'KEY_LEFTALT')]
    assert len(keys) == 6 and all('F12' not in key and 'SHIFT' not in key for _, key in keys)
    assert [(s.axis, s.value) for s in steps if s.kind == 'relative'] == [('REL_WHEEL', -1)]
    assert [s.milliseconds for s in steps if s.kind == 'wait'][:3] == [100, 100, 100]
    assert all(s.closed for s in sources.values()) and not dialog.events and not dialog.sources
    shiboken6.delete(dialog)


def test_failed_recording_setup_and_dropped_events_can_restart_without_stale_keys(app, monkeypatch):
    from evdev import ecodes as E
    bad = RecordingSource('keyboard', fail_active=True)
    sources = {'keyboard': bad}
    setup_recording(monkeypatch, sources)
    dialog = RecordingDialog()
    dialog.begin()
    assert bad.closed and not dialog.sources and dialog.start_button.isEnabled()
    dropped = RecordingSource('keyboard', [recording_event(10, E.EV_KEY, E.KEY_A, 1),
                                           recording_event(10.1, E.EV_SYN, E.SYN_DROPPED, 0)])
    sources['keyboard'] = dropped
    dialog.begin()
    dialog.drain(dropped)
    assert dialog.action is None and dropped.closed and not dialog.events and not dialog.held
    assert dialog.start_button.isEnabled() and not dialog.stop_button.isEnabled()
    good = RecordingSource('keyboard', [recording_event(12, E.EV_KEY, E.KEY_B, 1),
                                       recording_event(15, E.EV_KEY, E.KEY_B, 0),
                                       recording_event(15.2, E.EV_KEY, E.KEY_F12, 1)])
    sources['keyboard'] = good
    dialog.timing.setCurrentIndex(1)
    dialog.fixed_delay.setValue(45)
    dialog.begin()
    # A signal queued before cleanup must not discard the fresh recording.
    dialog.drain(dropped)
    assert dialog.sources == [good]
    dialog.drain(good)
    assert present(dialog.action).steps == (Step('down', key='KEY_B'), Step('wait', milliseconds=45),
                                   Step('up', key='KEY_B'))
    assert good.closed
    shiboken6.delete(dialog)


def test_recording_stop_preserves_a_held_key_until_f12_and_accepts_media_interface(app, monkeypatch):
    from evdev import ecodes as E
    media = RecordingSource('media', [recording_event(10, E.EV_KEY, E.KEY_VOLUMEUP, 1),
                                      recording_event(10.4, E.EV_KEY, E.KEY_F12, 1)],
                            caps={E.EV_KEY: [E.KEY_VOLUMEUP]})
    setup_recording(monkeypatch, {'media': media})
    dialog = RecordingDialog()
    dialog.begin()
    dialog.drain(media)
    assert present(dialog.action).steps == (Step('down', key='KEY_VOLUMEUP'), Step('wait', milliseconds=400),
                                   Step('up', key='KEY_VOLUMEUP'))
    assert media.closed
    shiboken6.delete(dialog)


def test_editor_updates_hypershift_feedback_from_active_snapshot_without_reading_implicitly(app, tmp_path, monkeypatch):
    from gillete import hardware
    from gillete.compile_onboard import CONTROL_IDS
    from gillete.model import Layers
    from gillete.bindings import Location
    monkeypatch.setattr(hardware, 'inspect', lambda *_: (_ for _ in ()).throw(AssertionError('Implicit mouse read')))
    window = MainWindow(ProfileStore(tmp_path / 'profiles.json'))
    window.model.setCurrentIndex(1)
    profile = window.current()
    profile.common.shifted['side_1'] = Action('keys', keys=('KEY_F23',))
    profile.common.shifted['ring_finger'] = Action('keys', keys=('KEY_X',))
    window.refresh()
    assert 'unverified' in window.shift_status.text()
    records = {Location(1, c, layer): bytes((1, c, 0)) + bytes.fromhex('0202001e000000')
               for c in CONTROL_IDS[MODELS[1]].values() for layer in (0, 1)}
    records[Location(1, 0x39, 0)] = bytes((1, 0x39, 0)) + bytes.fromhex('0c013900000000')
    snapshot = Snapshot(0xE8, MODELS[1], 'test', 1, (1,), 1,
                                 set(CONTROL_IDS[MODELS[1]].values()), records, {})
    window.hardware.loaded(snapshot)
    assert 'Ring finger (hold, stored at last read)' in window.shift_status.text()
    row = MODEL_CONTROLS[MODELS[1]].index('ring_finger')
    assert present(window.mapping.item(row, 2)).text().startswith('Stored HyperShift trigger (hold)\nMouse memory · Standard')
    window.control_selector.select('ring_finger')
    window.control_selector.layer.setCurrentIndex(1)
    assert 'Stored HyperShift trigger' in window.control_selector.assignment.text()
    assert 'Stored HyperShift trigger' in window.control_selector.buttons['ring_finger'].toolTip()
    messages = []
    monkeypatch.setattr(QMessageBox, 'information', lambda *args: messages.append(args[2]))
    window.edit_mapping(row, 2)
    assert 'Standard assignment' in messages[-1]
    assert profile.common.shifted['ring_finger'].keys == ('KEY_X',)
    profile.overrides[MODELS[1]] = Layers(normal={'ring_finger': Action('disabled')})
    window.refresh()
    assert 'unreachable' in window.shift_status.text()
    window.hardware.invalidate()
    assert 'unverified' in window.shift_status.text()
    window.model.setCurrentIndex(0)
    assert 'Ring finger (hold' not in window.shift_status.text()
    assert profile.common.shifted['ring_finger'].keys == ('KEY_X',)
    shiboken6.delete(window)


def test_standalone_editor_keeps_linux_actions_and_shows_normal_inheritance(app):
    from gillete.gui_standalone import StandaloneDialog
    from gillete.model import Layers, sequence
    profile = Profile('p', 'P', Layers(normal={'side_12': sequence(('KEY_LEFTCTRL', 'KEY_K'), ('KEY_M',))}))
    original = deepcopy(profile.json())
    dialog = StandaloneDialog(profile, MODELS[0])
    normal_row = dialog.rows.index(('side_12', False))
    shifted_row = dialog.rows.index(('side_12', True))
    assert 'needs an alternative' in present(dialog.table.item(normal_row, 3)).text()
    dialog.table.selectRow(normal_row)
    dialog.choose(Action('keys', keys=('KEY_F24',)))
    assert present(dialog.table.item(normal_row, 3)).text() == present(dialog.table.item(shifted_row, 3)).text() == 'F24'
    assert 'Macro' in present(dialog.table.item(normal_row, 2)).text()
    assert profile.json() == original
    dialog.table.selectRow(shifted_row)
    dialog.choose(Action())
    assert present(dialog.table.item(shifted_row, 3)).text() == 'Stored mouse assignment'
    dialog.choose(None)
    assert present(dialog.table.item(shifted_row, 3)).text() == 'F24'
    dialog.accept()
    assert dialog.layers.normal['side_12'].keys == ('KEY_F24',) and profile.json() == original
    shiboken6.delete(dialog)


def test_a_standalone_choice_says_what_the_button_does_now(app, monkeypatch):
    from gillete import gui_standalone
    spoken = []
    monkeypatch.setattr(gui_standalone, 'announce', lambda _widget, message: spoken.append(message))
    profile = Profile('default', 'Default', Layers(normal={'side_1': Action('launch', argv=('/usr/bin/true',))}))
    dialog = gui_standalone.StandaloneDialog(profile, MODELS[0])
    try:
        dialog.table.selectRow(dialog.rows.index(('side_1', False)))
        assert dialog.status.text().startswith('2 layer assignments still require')  # HyperShift inherits it.
        dialog.choose(Action())
        assert dialog.status.text().startswith('Choices use')
        assert spoken == [f'Side 1, Standard: Stored mouse assignment. {dialog.status.text()}']
        dialog.choose(None)
        assert spoken[1].startswith('Side 1, Standard: Follow profile') and 'require a supported' in spoken[1]
    finally:
        shiboken6.delete(dialog)


def test_standalone_action_editor_blocks_software_only_choices_and_unsupported_chords(app):
    dialog = ActionDialog(Action(), {}, standalone_model=MODELS[0], control='side_12')
    assert all(dialog.kind.findData(kind) < 0 for kind in ('macro', 'launch', 'turbo', 'profile', 'device'))
    dialog.kind.setCurrentIndex(dialog.kind.findData('keys'))
    dialog.keys.setText('A+B')
    dialog.save()
    assert dialog.result() != dialog.DialogCode.Accepted and 'one supported key' in dialog.error.text()
    dialog.keys.setText('Ctrl+F24')
    dialog.save()
    assert dialog.result() == dialog.DialogCode.Accepted and dialog.action.keys == ('KEY_LEFTCTRL', 'KEY_F24')
    shiboken6.delete(dialog)


def test_standalone_choices_save_locally_and_a_failed_save_keeps_the_dialog_without_hardware(app, tmp_path, monkeypatch):
    from gillete import hardware
    from gillete.gui_standalone import StandaloneDialog
    from gillete.model import sequence
    def forbidden(*_): raise AssertionError('Local choices must not access mouse settings')
    monkeypatch.setattr(hardware, 'inspect', forbidden)
    monkeypatch.setattr(hardware, 'apply', forbidden)
    monkeypatch.setattr(QMessageBox, 'warning', lambda *_: None)
    store = ProfileStore(tmp_path / 'profiles.json')
    config = store.read()
    macro = sequence(('KEY_LEFTCTRL', 'KEY_K'), ('KEY_M',))
    config.profiles['default'].common.normal['side_12'] = macro
    store.save(config, expected_revision=0)
    window = MainWindow(store)
    chosen, errors = [Action('keys', keys=('KEY_F24',))], []
    def accept_choices(dialog):
        dialog.table.selectRow(dialog.rows.index(('side_12', False)))
        dialog.choose(chosen[0])
        dialog.save()
        errors.append(dialog.error.text())
        return dialog.result()
    monkeypatch.setattr(StandaloneDialog, 'exec', accept_choices)
    window.edit_standalone()
    saved = store.read().profiles['default']
    assert saved.standalone[MODELS[0]].normal['side_12'].keys == ('KEY_F24',)
    assert saved.resolve(MODELS[0], 'side_12') == macro
    chosen[0] = Action('disabled')
    monkeypatch.setattr(store, 'save', lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError('Disk full')))
    window.edit_standalone()
    assert errors == ['', 'Disk full']
    assert window.current().json() == saved.json() == store.read().profiles['default'].json()
    shiboken6.delete(window)


def test_onboard_preview_shows_both_actions_and_keep_stored_without_claiming_a_macro_save(app):
    from gillete.compile_onboard import CONTROL_IDS
    from gillete.gui_hardware import SavePreview
    from gillete.mouse_snapshot import Snapshot
    from gillete.model import Layers, sequence
    from gillete.bindings import Location
    records = {Location(1, c, layer): bytes((1, c, 0)) + bytes.fromhex('0202001e000000')
               for c in CONTROL_IDS[MODELS[0]].values() for layer in (0, 1)}
    snapshot = Snapshot(0xB4, MODELS[0], 'test', 1, (1,), 1, set(CONTROL_IDS[MODELS[0]].values()), records, {})
    profile = Profile('p', 'P', Layers(normal={'side_12': sequence(('KEY_LEFTCTRL', 'KEY_K'), ('KEY_M',))}))
    blocked = SavePreview(snapshot, profile, None)
    assert not blocked.save_button.isEnabled()
    shiboken6.delete(blocked)
    profile.standalone[MODELS[0]] = Layers(normal={'side_12': Action('keys', keys=('KEY_F24',))})
    original = deepcopy(profile.json())
    preview = SavePreview(snapshot, profile, None)
    assert preview.save_button.isEnabled() and len(preview.changes) == 2
    row = MODEL_CONTROLS[MODELS[0]].index('side_12') * 2
    assert 'Macro' in present(preview.table.item(row, 2)).text()
    assert present(preview.table.item(row, 3)).text() == '1' and present(preview.table.item(row, 4)).text() == 'F24'
    assert 'Explicit standalone choice' in present(preview.table.item(row, 4)).toolTip()
    preview.reject()
    assert profile.json() == original and snapshot.records == records
    shiboken6.delete(preview)
    profile.standalone[MODELS[0]].normal['side_12'] = Action()
    preview = SavePreview(snapshot, profile, None)
    assert preview.plan.writable and not preview.changes and not preview.save_button.isEnabled()
    assert 'Macro' in present(preview.table.item(row, 2)).text() and '(unchanged)' in present(preview.table.item(row, 4)).text()
    shiboken6.delete(preview)


@pytest.fixture
def transfer_editor(app, tmp_path, monkeypatch):
    from gillete.profiles import Rule
    from gillete.gui_service import ServicePanel
    from gillete.gui_diagnostics import DiagnosticsPanel
    from gillete import hardware
    def unexpected(*args, **kwargs):
        raise AssertionError('Profile transfer must not use hardware or the service')
    monkeypatch.setattr(hardware, 'transport', unexpected)
    monkeypatch.setattr(ServicePanel, 'send', unexpected)
    monkeypatch.setattr(DiagnosticsPanel, 'refresh_devices', lambda *args: None)
    profile = Profile('default', 'Default', Layers(normal={'side_1': Action('profile', target='default')}))
    store = ProfileStore(tmp_path / 'profiles.json')
    config = Configuration(profiles={'default': profile}, rules=[Rule('default', app_class='code')])
    store.save(config, expected_revision=0)
    window = MainWindow(store)
    window.service.timer.stop()
    warnings = []
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warnings.append(args[2]))
    try:
        yield window, store, warnings
    finally:
        shiboken6.delete(window)


def test_rule_preview_uses_unsaved_rows_without_mutating_or_saving_the_editor(transfer_editor,monkeypatch):
    from gillete.gui_rule_preview import RulePreviewDialog
    window,store,warnings = transfer_editor
    before = store.path.read_bytes()
    window.rules.item(0,1).setText('game*')
    window.rules.item(0,5).setText('42')
    original = deepcopy(window.config.json())
    def inspect(dialog):
        assert dialog.config.rules[0].app_class == 'game*' and dialog.config.rules[0].priority == 42
        assert window.config.rules[0].app_class == 'code'
        dialog.fields['app_class'].setText('game.exe')
        assert 'rule 1, priority 42' in dialog.results[MODELS[0]].text()
        assert window.application_job is None
        return dialog.DialogCode.Rejected
    monkeypatch.setattr(RulePreviewDialog,'exec',inspect)
    window.preview_rules()
    assert store.path.read_bytes() == before and window.config.json() == original
    assert window.rules.item(0,1).text() == 'game*' and not warnings


@pytest.mark.parametrize('invalid',['priority','condition','profile'])
def test_invalid_unsaved_rules_cannot_open_a_misleading_preview(transfer_editor,monkeypatch,invalid):
    from gillete.gui_rule_preview import RulePreviewDialog
    window,store,warnings = transfer_editor
    before = store.path.read_bytes()
    original = window.config.json()
    if invalid == 'priority': window.rules.item(0,5).setText('not an integer')
    elif invalid == 'condition': window.rules.item(0,1).setText('')
    else: window.rules.cellWidget(0,0).setCurrentIndex(-1)
    def unexpected(*_): raise AssertionError('Invalid rules must not open the preview')
    monkeypatch.setattr(RulePreviewDialog,'exec',unexpected)
    window.preview_rules()
    assert len(warnings) == 1 and 'Rule 1:' in warnings[0]
    assert store.path.read_bytes() == before and window.config.json() == original


@pytest.mark.parametrize('failure',[False,True])
def test_rule_preview_loads_running_windows_through_a_read_only_worker(transfer_editor,monkeypatch,app,failure):
    from gillete import gui_editor_window
    from gillete.gui_rule_preview import RulePreviewDialog
    window,store,warnings = transfer_editor
    before = store.path.read_bytes()
    calls=[]
    async def windows():
        calls.append(True)
        if failure: raise RuntimeError('Desktop query failed')
        return [Window('0x1','code','Document','/usr/bin/code')]
    monkeypatch.setattr(gui_editor_window, 'query_windows', windows)
    def inspect(dialog):
        dialog.request_windows()
        worker=window.application_job
        assert worker is not None and worker.wait(15000)
        app.processEvents()
        assert dialog.load_button.isEnabled() and window.application_job is None
        if failure:
            assert 'Desktop query failed' in dialog.window_status.text()
        else:
            assert dialog.windows.count() == 2
            dialog.windows.setCurrentIndex(1)
            assert dialog.fields['app_class'].text() == 'code'
            assert 'rule 1' in dialog.results[MODELS[0]].text()
        return dialog.DialogCode.Rejected
    monkeypatch.setattr(RulePreviewDialog,'exec',inspect)
    window.preview_rules()
    assert calls == [True] and not warnings and store.path.read_bytes() == before


def test_closing_rule_preview_during_window_query_keeps_worker_until_it_finishes(transfer_editor,monkeypatch,app,capsys):
    import threading
    from PySide6.QtCore import QCoreApplication,QEvent
    from gillete import gui_editor_window
    from gillete.gui_rule_preview import RulePreviewDialog
    window,store,warnings = transfer_editor
    before=store.path.read_bytes()
    release=threading.Event()
    dialogs=[]
    async def windows():
        release.wait(15)
        return [Window('0x1','code','Document')]
    monkeypatch.setattr(gui_editor_window, 'query_windows', windows)
    def close_early(dialog):
        dialogs.append(dialog)
        dialog.request_windows()
        return dialog.DialogCode.Rejected
    monkeypatch.setattr(RulePreviewDialog,'exec',close_early)
    worker=None
    try:
        window.preview_rules()
        worker=window.application_job
        assert worker is not None
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        assert not shiboken6.isValid(dialogs[0])
    finally:
        release.set()
        if worker is not None: assert worker.wait(15000)
        app.processEvents()
    assert window.application_job is None and window.application_button.isEnabled()
    assert not warnings and store.path.read_bytes() == before
    assert 'deleted' not in capsys.readouterr().err


def test_duplicate_keeps_unsaved_rules_and_saves_copied_rules_disabled(transfer_editor):
    window, store, warnings = transfer_editor
    window.rules.item(0, 1).setText('unsaved edit')
    window.rules.cellWidget(0, 6).setChecked(False)
    window.duplicate()
    identifier = window.current().id
    saved = store.read()
    assert identifier != 'default' and saved.profiles[identifier].common.normal['side_1'].target == identifier
    assert saved.rules[0].app_class == 'code' and saved.rules[0].enabled
    assert saved.rules[1].profile == identifier and not saved.rules[1].enabled
    assert window.rules.item(0, 1).text() == 'unsaved edit' and not window.rules.cellWidget(0, 6).isChecked()
    assert window.rules.rowCount() == 2 and not window.rules.cellWidget(1, 6).isChecked()
    window.save_rules()
    saved = store.read()
    assert saved.rules[0].app_class == 'unsaved edit' and not saved.rules[0].enabled
    assert not warnings


def test_gui_export_keeps_saved_rules_and_linked_profiles(transfer_editor, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from gillete.profile_transfer import read_bundle
    window, store, warnings = transfer_editor
    def link(config):
        config.profiles['linked'] = Profile('linked', 'Linked')
        config.profiles['default'].common.shifted['side_2'] = Action('profile', target='linked')
    window.commit(link)
    window.rules.item(0, 1).setText('not yet saved')
    path = tmp_path / 'export.json'
    monkeypatch.setattr(QFileDialog, 'getSaveFileName', lambda *args: (str(path), 'JSON'))
    window.export_profile()
    bundle = read_bundle(path)
    assert set(bundle.profiles) == {'default', 'linked'}
    assert bundle.rules == tuple(store.read().rules) and bundle.rules[0].app_class == 'code'
    assert window.toast.message.text() == 'Exported 2 profiles and 1 window rule.' and not warnings


@pytest.mark.parametrize('activate', [False, True])
def test_gui_import_reviews_before_save_and_retains_unsaved_rule_rows(transfer_editor, tmp_path, monkeypatch, activate):
    from PySide6.QtWidgets import QFileDialog
    from gillete.gui_profile_transfer import ImportPreview
    from gillete.profile_transfer import export_document, write_export
    window, store, warnings = transfer_editor
    before = store.read().json()
    path = tmp_path / 'import.json'
    write_export(path, export_document(window.config, 'default'))
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *args: (str(path), 'JSON'))
    window.rules.item(0, 1).setText('unsaved edit')
    window.add_rule()
    window.rules.item(1, 1).setText('draft rule')
    def review(dialog):
        assert store.read().json() == before
        assert not dialog.activate.isChecked() and dialog.activate.isEnabled()
        assert dialog.rules.rowCount() == 1 and dialog.rules.item(0, 3).text() == 'Enabled'
        dialog.activate.setChecked(activate)
        return dialog.DialogCode.Accepted
    monkeypatch.setattr(ImportPreview, 'exec', review)
    window.import_profile()
    saved = store.read()
    assert len(saved.profiles) == 2 and len(saved.rules) == 2
    assert saved.rules[-1].enabled is activate and saved.rules[-1].profile == window.current().id
    assert window.current().common.normal['side_1'].target == window.current().id
    assert window.rules.rowCount() == 3
    assert [window.rules.item(r, 1).text() for r in range(3)] == ['unsaved edit', 'draft rule', 'code']
    assert window.rules.cellWidget(2, 6).isChecked() is activate
    assert saved.defaults == before['defaults'] and saved.pinned == before['pinned']
    assert not warnings


@pytest.mark.parametrize('allow', [False, True])
def test_gui_import_saves_imported_input_actions_disabled_unless_enabled(transfer_editor, tmp_path, monkeypatch, allow):
    from PySide6.QtWidgets import QFileDialog
    from gillete.gui_profile_transfer import ALLOW_ACTIONS, ImportPreview
    from gillete.profile_transfer import write_export
    from gui_helpers import NINE, risky_document
    window, store, warnings = transfer_editor
    path = tmp_path / 'risky.json'
    document = risky_document()
    write_export(path, document)
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *args: (str(path), 'JSON'))
    def review(dialog):
        assert dialog.allow_actions.text() == ALLOW_ACTIONS and not dialog.allow_actions.isChecked()
        assert dialog.actions_table.rowCount() == 9 and 'Check first' in dialog.actions_table.item(0, 3).text()
        assert '9 imported button actions will be saved disabled' in dialog.actions_caption.text()
        dialog.allow_actions.setChecked(allow)
        return dialog.DialogCode.Accepted
    monkeypatch.setattr(ImportPreview, 'exec', review)
    window.import_profile()
    saved = store.read()
    imported = next(p for p in saved.profiles.values() if p.name == 'Risky')
    original = Profile.parse(document['profiles'][0])
    actions = {c: imported.common.normal[c] for c in NINE[:8]} | {'side_8': imported.overrides[MODELS[1]].normal['side_8']}
    expected = {c: original.common.normal[c] for c in NINE[:8]} | {'side_8': original.overrides[MODELS[1]].normal['side_8']}
    if allow:
        assert actions == expected
    else:
        assert all(action == Action('disabled') for action in actions.values())
    assert saved.profiles['default'].common.normal['side_1'] == Action('profile', target='default')
    assert not warnings


@pytest.mark.parametrize('operation', ['duplicate', 'import'])
def test_failed_transfer_rolls_back_profiles_rules_and_selection(transfer_editor, tmp_path, monkeypatch, operation):
    from PySide6.QtWidgets import QFileDialog
    from gillete.gui_profile_transfer import ImportPreview
    from gillete.profile_transfer import export_document, write_export
    window, store, warnings = transfer_editor
    before = store.read().json()
    path = tmp_path / 'import.json'
    write_export(path, export_document(window.config, 'default'))
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *args: (str(path), 'JSON'))
    monkeypatch.setattr(ImportPreview, 'exec', lambda dialog: dialog.DialogCode.Accepted)
    def fail_save(*args, **kwargs):
        raise OSError('Disk full')
    monkeypatch.setattr(store, 'save', fail_save)
    window.rules.item(0, 1).setText('unsaved edit')
    (window.duplicate if operation == 'duplicate' else window.import_profile)()
    assert window.config.json() == before == store.read().json()
    assert window.current().id == 'default' and window.rules.rowCount() == 1
    assert window.rules.item(0, 1).text() == 'unsaved edit'
    assert warnings == ['Disk full']


def test_cancelled_import_and_stale_preview_leave_disk_unchanged(transfer_editor, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from gillete.gui_profile_transfer import ImportPreview
    from gillete.profile_transfer import export_document, write_export
    window, store, warnings = transfer_editor
    before = store.read().json()
    path = tmp_path / 'import.json'
    write_export(path, export_document(window.config, 'default'))
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *args: (str(path), 'JSON'))
    monkeypatch.setattr(ImportPreview, 'exec', lambda dialog: dialog.DialogCode.Rejected)
    window.import_profile()
    assert window.config.json() == before == store.read().json() and not warnings
    def concurrent_edit(dialog):
        changed = store.read()
        changed.profiles['default'].name = 'Renamed elsewhere'
        store.save(changed, expected_revision=changed.revision)
        return dialog.DialogCode.Accepted
    monkeypatch.setattr(ImportPreview, 'exec', concurrent_edit)
    window.import_profile()
    saved = store.read()
    assert len(saved.profiles) == 1 and saved.profiles['default'].name == 'Renamed elsewhere'
    # The window shows the profiles saved elsewhere, not the stale ones it had before the import.
    assert window.config.json() == saved.json() and window.rules.rowCount() == 1
    assert window.current().name == 'Renamed elsewhere'
    assert len(warnings) == 1 and 'changed elsewhere and were reloaded' in warnings[0]


def test_classic_save_after_an_outside_save_keeps_both_unless_the_same_thing_changed(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QInputDialog
    window, store = profile_editor(tmp_path, Profile('default', 'Default'))
    window.service.timer.stop()
    warnings = []
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warnings.append(args[2]))
    answers = [('Mine', True), ('Mine', True), ('', False), ('Mine', True)]  # Refused, it is asked again.
    monkeypatch.setattr(QInputDialog, 'getText', lambda *args, **kwargs: answers.pop(0))
    try:
        changed = store.read()
        changed.profiles['other'] = Profile('other', 'Other')
        store.save(changed, expected_revision=changed.revision)
        window.rename()
        saved = store.read()
        assert not warnings and saved.profiles['default'].name == 'Mine' and window.profile.findData('other') >= 0
        saved.profiles['default'].name = 'Theirs'
        store.save(saved, expected_revision=saved.revision)
        window.rename()
        assert len(warnings) == 1 and 'changed elsewhere' in warnings[0]
        assert window.config == store.read() and window.current().name == 'Theirs'
        window.rename()
        saved = store.read()
        assert len(warnings) == 1 and saved.profiles['default'].name == 'Mine' and 'other' in saved.profiles
        assert window.config == saved
    finally:
        window.service.shutdown_ui()
        shiboken6.delete(window)


def wait_for_gui(app, predicate):
    import time
    from PySide6.QtTest import QTest
    # A hang guard, not a speed check: it returns as soon as the predicate holds.
    # Shared CI runners can take seconds to schedule a worker thread.
    deadline = time.monotonic() + 15
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        QTest.qWait(1)
    assert predicate()


@pytest.fixture
def persistence_dialog(app, tmp_path, monkeypatch):
    from gillete import gui_persistence as gui, persistence as core
    from gillete.compile_onboard import CONTROL_IDS
    from gillete.devices import Device
    from gillete.bindings import Location
    from gillete.durable import durable_json
    model = MODELS[0]
    device = Device(model, 'Test mouse', '2.4 GHz', 0xB4, '/test', 'test',
                    [{'kind': 'hidraw', 'number': '00', 'path': '/dev/hidraw9'}])
    state = core.State(0xB4, model, 'test', b'\1\2', (1,), 1, set(CONTROL_IDS[model].values()),
                       {Location(bank, c, layer): bytes((bank, c, 0)) + bytes.fromhex('02020073000000')
                        for bank in (0, 1) for c in CONTROL_IDS[model].values() for layer in (0, 1)})
    source = tmp_path / 'save.json'
    durable_json(source, {'version': 1, 'product': 0xB4, 'serial': 'test', 'status': 'applied-readback-verified',
                         'entries': [{'bank': 1, 'control': 0x4b, 'layer': 0,
                                      'before': '0202001e000000', 'after': '02020073000000'}]})
    world = SimpleNamespace(devices=[device], address={'busnum': '1', 'devnum': '2'}, reads=0)
    def read(_device):
        world.reads += 1
        return deepcopy(state), dict(world.address)
    monkeypatch.setattr(core, 'read_state', read)
    monkeypatch.setattr(gui, 'discover', lambda: world.devices)
    dialog = gui.PersistenceDialog(device, source, tmp_path / 'receipt')
    try:
        yield dialog, world
    finally:
        dialog.reject()
        wait_for_gui(app, lambda: dialog.job is None)
        shiboken6.delete(dialog)


def test_persistence_dialog_waits_for_explicit_steps_and_preserves_completed_receipt(app, persistence_dialog):
    import json
    dialog, world = persistence_dialog
    check = dialog.verification
    assert world.reads == 0 and not check.directory.exists()
    dialog.show()
    dialog.advance()
    wait_for_gui(app, lambda: dialog.job is None)
    assert check.phase == 'awaiting-power-cycle' and 'READY' in dialog.status.text()
    assert world.reads == 1 and dialog.action.isEnabled()
    dialog.advance()
    wait_for_gui(app, lambda: dialog.job is None)
    assert check.phase == 'awaiting-disconnect' and not dialog.action.isEnabled()
    device = world.devices[0]
    world.devices.clear()
    dialog.tick()
    assert check.phase == 'awaiting-reconnect' and not dialog.action.isEnabled()
    world.devices.append(device)
    world.address['devnum'] = '3'
    dialog.tick()
    assert dialog.action.isEnabled()
    dialog.advance()
    wait_for_gui(app, lambda: dialog.job is None)
    assert check.phase == 'verified-readback' and world.reads == 3
    assert 'Physical button output still needs' in dialog.status.text()
    assert not dialog.timer.isActive() and dialog.action.isHidden()
    dialog.reject()
    assert json.loads(check.path.read_text())['status'] == 'verified-readback'


@pytest.mark.parametrize('outcome', ['cancelled', 'timed-out'])
def test_persistence_dialog_waits_for_inflight_read_before_closing(app, persistence_dialog, monkeypatch, outcome):
    import json
    import threading
    from gillete import persistence as core
    dialog, world = persistence_dialog
    original = core.read_state
    started, finish = threading.Event(), threading.Event()
    def delayed(device):
        started.set()
        assert finish.wait(15)
        return original(device)
    monkeypatch.setattr(core, 'read_state', delayed)
    dialog.show()
    dialog.advance()
    try:
        assert started.wait(15)
        dialog.close_check(outcome)
        assert dialog.isVisible() and dialog.job is not None and dialog.pending_close == outcome
        assert not dialog.timer.isActive() and not dialog.action.isEnabled()
    finally:
        finish.set()
        wait_for_gui(app, lambda: dialog.job is None)
    assert not dialog.isVisible() and world.reads == 1
    receipt = json.loads(dialog.verification.path.read_text())
    assert receipt['status'] == outcome and not receipt['receiver_replug_readback_verified']


def test_persistence_dialog_retries_timed_out_read_only_after_user_action(app, persistence_dialog, monkeypatch):
    from gillete import persistence as core
    from gillete.protocol import DeviceUnavailable
    dialog, world = persistence_dialog
    dialog.advance()
    wait_for_gui(app, lambda: dialog.job is None)
    read = core.read_state
    def unavailable(device):
        raise DeviceUnavailable('mouse asleep')
    monkeypatch.setattr(core, 'read_state', unavailable)
    dialog.advance()
    wait_for_gui(app, lambda: dialog.job is None)
    assert dialog.retry and dialog.action.text() == 'Retry read'
    assert dialog.verification.phase == 'awaiting-power-cycle'
    assert not dialog.verification.document['power_cycle_readback_verified']
    monkeypatch.setattr(core, 'read_state', read)
    dialog.tick()
    assert world.reads == 1
    dialog.advance()
    wait_for_gui(app, lambda: dialog.job is None)
    assert dialog.verification.phase == 'awaiting-disconnect' and world.reads == 2


def test_cancelling_final_persistence_read_does_not_leave_a_completed_outcome(app, persistence_dialog, monkeypatch):
    import json
    import threading
    from gillete import persistence as core
    dialog, world = persistence_dialog
    dialog.advance()
    wait_for_gui(app, lambda: dialog.job is None)
    dialog.advance()
    wait_for_gui(app, lambda: dialog.job is None)
    device = world.devices.pop()
    dialog.tick()
    world.devices.append(device)
    world.address['devnum'] = '3'
    dialog.tick()
    started, finish = threading.Event(), threading.Event()
    read = core.read_state
    def delayed(device):
        started.set()
        assert finish.wait(15)
        return read(device)
    monkeypatch.setattr(core, 'read_state', delayed)
    dialog.advance()
    try:
        assert started.wait(15)
        dialog.reject()
        assert dialog.pending_close == 'cancelled'
    finally:
        finish.set()
        wait_for_gui(app, lambda: dialog.job is None)
    assert json.loads(dialog.verification.path.read_text())['status'] == 'cancelled'


def test_persistence_panel_is_busy_during_modal_verification_and_leaves_profiles_alone(transfer_editor, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QFileDialog
    from gillete.devices import Device
    from gillete.gui_persistence import PersistenceDialog
    window, store, warnings = transfer_editor
    before = store.read().json()
    device = Device(MODELS[0], 'Test', '2.4 GHz', 0xB4, '/test', 'test')
    window.hardware.devices.clear()
    window.hardware.devices.addItem('Test receiver', device)
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *args: (str(tmp_path / 'save.json'), 'JSON'))
    prevented = []
    monkeypatch.setattr(QMessageBox, 'information', lambda *args: prevented.append(args[2]))
    def cancel(dialog):
        assert window.hardware.busy and dialog.job is None
        window.request_quit()
        assert prevented
        dialog.reject()
        return dialog.DialogCode.Rejected
    monkeypatch.setattr(PersistenceDialog, 'exec', cancel)
    window.hardware.verify_persistence()
    assert not window.hardware.busy and store.read().json() == before and not warnings


def test_action_editor_explains_native_limits_without_discarding_draft_or_onboard_choices(app):
    native = Action('device', target='wheel_mode_cycle')
    dialog = ActionDialog(native, {}, model=MODELS[0])
    try:
        assert not dialog.support_note.isHidden() and 'Naga V3 Pro' in dialog.support_note.text()
        dialog.save()
        assert dialog.result() == dialog.DialogCode.Accepted and dialog.action == native
    finally:
        shiboken6.delete(dialog)
    snapshot = SimpleNamespace(model=MODELS[1], product=0xE8, assigned=(1,), active=1, metadata={'wheel_mode': '0100'})
    dialog = ActionDialog(native, {}, model=MODELS[1], snapshot=snapshot)
    try:
        assert 'validation is pending' in dialog.support_note.text()
        dialog.device_action.setCurrentIndex(dialog.device_action.findData('onboard_profile_cycle'))
        assert 'No effect' in dialog.support_note.text()
        snapshot.assigned = (1, 2)
        dialog.refresh()
        assert 'not implemented' in dialog.support_note.text() and 'Switch profile' in dialog.support_note.text()
        dialog.kind.setCurrentIndex(dialog.kind.findData('keys'))
        assert dialog.support_note.isHidden()
    finally:
        shiboken6.delete(dialog)
    dialog = ActionDialog(Action('device', target='onboard_profile_cycle'), {}, standalone_model=MODELS[1],
                          model=MODELS[1], snapshot=snapshot)
    try:
        assert dialog.support_note.isHidden()  # Linux-adapter limits do not change firmware encoding.
        dialog.save()
        assert dialog.result() == dialog.DialogCode.Accepted
    finally:
        shiboken6.delete(dialog)


def test_mapping_and_selector_availability_follow_effective_overrides_and_last_read(transfer_editor):
    from gillete.compile_onboard import CONTROL_IDS
    from gillete.mouse_snapshot import Snapshot
    from gillete.bindings import Location
    window, store, warnings = transfer_editor
    profile = window.current()
    profile.common.normal['side_1'] = Action('device', target='wheel_mode_cycle')
    profile.overrides[MODELS[0]] = Layers(normal={'side_1': Action('keys', keys=('KEY_A',))})
    window.refresh()
    row = next(i for i, pair in enumerate(window.mapping_rows) if pair == (MODELS[0], 'side_1'))
    assert 'unavailable' not in window.mapping.item(row, 1).text()
    window.model.setCurrentIndex(window.model.findData(MODELS[1]))
    row = next(i for i, pair in enumerate(window.mapping_rows) if pair == (MODELS[1], 'side_1'))
    assert 'Needs a mouse read' in window.mapping.item(row, 1).text()
    model = MODELS[1]
    snapshot = Snapshot(0xE8, model, 'test', 1, (1,), 1, set(CONTROL_IDS[model].values()),
                        {Location(1, c, s): bytes((1, c, 0)) + bytes.fromhex('00010000000000')
                         for c in CONTROL_IDS[model].values() for s in (0, 1)}, {}, {'wheel_mode': '0102'})
    window.hardware.snapshot = snapshot
    window.refresh()
    assert 'validation is pending' in window.mapping.item(row, 1).text()
    assert 'validation is pending' in window.control_selector.buttons['side_1'].toolTip()
    snapshot.metadata.clear()
    window.refresh()
    assert 'Software action unavailable' in window.mapping.item(row, 1).text()
    assert 'Software action unavailable' in window.control_selector.buttons['side_1'].toolTip()
    assert not warnings and store.read().profiles['default'].common.normal['side_1'].kind == 'profile'
