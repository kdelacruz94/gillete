"""The panels both editor windows share, on their own."""

import json
import os
import threading
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QHeaderView, QMessageBox, QStyledItemDelegate, QTableWidgetItem, QVBoxLayout, QWidget
import shiboken6

from gillete import gui_service
from gillete.control_client import ServiceNotRunning
from gillete.device_images import DeviceImages
from gillete.devices import Device
from gillete.diagnostics import findings
from gillete.gui_hardware import HardwarePanel
from gillete.gui_profile_transfer import ImportPreview
from gillete.gui_rule_preview import RulePreviewDialog
from gillete.gui_review import change_filter, review_table
from gillete.gui_service import ServicePanel
from gillete.gui_widgets import Table
from gillete.model import Action, Layers, MODELS, Profile
from gillete.profile_transfer import export_document, parse_bundle, plan_import
from gillete.profiles import Configuration, ProfileStore, Rule
from gui_helpers import running_job, status as gui_status
from narrowing import present


def _app():
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    return QApplication.instance() or QApplication([])


def test_device_images_fetch_missing_respects_cancel_and_keeps_loaded_cache(tmp_path):
    _app()
    calls = []

    def fetch(url):
        calls.append(url)
        images.cancel.set()
        raise RuntimeError('should be suppressed by cancel')

    images = DeviceImages(fetch=fetch, override=tmp_path / 'none', cache=tmp_path / 'cache')
    images.loaded[MODELS[0], 'side'] = QImage()
    result = images.fetch_missing()
    assert result == []
    assert len(calls) == 1
    assert (MODELS[0], 'side') in images.loaded


def test_diagnostics_differentiates_uinput_and_hidraw_permission_guidance():
    v2 = Device(MODELS[0], 'Naga V2', '2.4 GHz', 0xB4, '/sys/usb/1', 'v2-1')
    v2.interfaces = [
        {'kind': 'hidraw', 'number': '00', 'path': '/dev/null'},
        {'kind': 'hidraw', 'number': '01', 'path': '/dev/null'},
        {'kind': 'hidraw', 'number': '02', 'path': '/dev/null'},
        {'kind': 'input', 'number': '00', 'path': '/dev/null'},
    ]
    rows = findings(v2, [v2], uinput_access=False)
    guidance = next(r.detail for r in rows if r.name == 'Permission guidance')
    assert 'input group' in guidance
    assert '/dev/uinput' in guidance and 'scoped Gillete udev rule' not in guidance  # That one is for the hidraw nodes.


def test_hardware_panel_clears_info_on_model_switch_and_preserves_snapshot_on_local_file_error(tmp_path, monkeypatch):
    _app()
    v2 = Device(MODELS[0], 'Naga V2', '2.4 GHz', 0xB4, '/sys/usb/1', 'v2-1')
    v3 = Device(MODELS[1], 'Naga V3 Pro', '2.4 GHz', 0xE8, '/sys/usb/2', 'v3-1')
    monkeypatch.setattr('gillete.gui_hardware.discover', lambda: [v2, v3])
    panel = HardwarePanel(lambda: Profile('default', 'Default'))
    panel.bind(MODELS[0])
    panel.info.setPlainText('V2 data')
    panel.snapshot = SimpleNamespace(model=MODELS[0], bank=1, active=1, product=0xB4)
    # Local restore error must not wipe snapshot or print udev guidance.
    monkeypatch.setattr('gillete.gui_hardware.QFileDialog.getOpenFileName', lambda *_a, **_kw: (str(tmp_path / 'missing.json'), ''))
    monkeypatch.setattr(QMessageBox, 'warning', lambda *_a, **_kw: QMessageBox.StandardButton.Ok)
    panel.restore_mouse()
    assert panel.snapshot is not None
    assert 'udev rule' not in panel.info.toPlainText()
    # Switching to V3 must clear V2 info text.
    panel.bind(MODELS[1])
    assert panel.snapshot is None
    assert panel.info.toPlainText() == ''


def test_the_last_choice_for_a_mouse_is_the_one_that_is_sent(tmp_path):
    _app()
    panel = ServicePanel(ProfileStore(tmp_path / 'profiles.json'))
    panel.timer.stop()
    panel.job = running_job()  # Something is still running.
    for profile in ('a', 'b', 'a'):
        panel.send('pin', MODELS[0], profile=profile)
    panel.send('pin', MODELS[1], profile='c')
    for command in ('enable', 'disable', 'enable'):
        panel.send(command, MODELS[0])
    panel.send('status', quiet=True)
    assert panel.pending == [('pin', MODELS[0], 'a'), ('pin', MODELS[1], 'c'), ('enable', MODELS[0], None)]
    panel.job = None
    panel.pending.clear()


def test_a_choice_that_waits_behind_another_request_is_still_sent_when_the_window_closes(tmp_path, monkeypatch, capsys):
    _app()
    sent, answering = [], threading.Event()

    async def request(command, **_options):
        sent.append(command)
        if command == 'status':
            answering.wait(10)
        raise RuntimeError('Refused')

    async def select_profile(_store, model, profile):
        sent.append((model, profile))
    monkeypatch.setattr(gui_service, 'request', request)
    monkeypatch.setattr(gui_service, 'select_profile', select_profile)
    panel = ServicePanel(ProfileStore(tmp_path / 'profiles.json'))
    panel.poll()
    panel.send('pin', MODELS[0], profile='work')
    panel.send('disable', MODELS[1])
    answering.set()
    panel.shutdown_ui()
    assert sent == ['status', (MODELS[0], 'work'), 'disable'] and not panel.pending
    assert capsys.readouterr().err == 'gillete: disable failed while the editor closed: Refused\n'


def test_the_details_say_why_there_is_no_service(tmp_path):
    _app()
    panel = ServicePanel(ProfileStore(tmp_path / 'profiles.json'))
    panel.timer.stop()
    gone, refused = 'The Gillete service is not running.', 'The running service uses another profile file.'

    def text_after(error, **options):
        panel.failed(error, True, **options)
        return panel.info.toPlainText()
    try:
        assert text_after(gone, absent=True) == '' and panel.trouble == ''  # The box says how to start it.
        assert text_after(refused) == refused and panel.trouble == refused  # From the first time it is asked.
        panel.info.setPlainText('What a button here did')
        assert text_after(refused) == 'What a button here did'  # Said once, not every second.
        assert text_after(gone, absent=True) == gone and panel.trouble == ''
        panel.status(gui_status())
        assert 'Focus monitoring' in panel.info.toPlainText()
        panel.succeeded('shutdown', {})
        assert text_after('The Gillete service stopped before it answered.') == gui_service.STOPPING
        assert text_after(gone, absent=True) == gui_service.STOPPED == text_after(gone, absent=True)
        assert 'service not running' in panel.labels[MODELS[0]].text()
        panel.succeeded('shutdown', {})
        panel.service_started(gui_service.ServiceStart('look'))
        assert text_after(gone, absent=True) == gui_service.STARTING  # Not that it has stopped.
    finally:
        panel.shutdown_ui()


@pytest.mark.parametrize('error, trouble', [(ServiceNotRunning('Not running'), ''), (TimeoutError('No answer'), 'No answer')])
def test_a_poll_tells_no_service_from_one_that_gives_no_answer(tmp_path, monkeypatch, error, trouble):
    app = _app()
    panel = ServicePanel(ProfileStore(tmp_path / 'profiles.json'))
    panel.timer.stop()

    async def request(*_args, **_options):
        raise error
    monkeypatch.setattr(gui_service, 'request', request)
    try:
        panel.poll()
        present(panel.job).wait()
        while panel.job is not None:
            app.processEvents()
        assert (panel.last_error, panel.trouble) == (str(error), trouble)
    finally:
        panel.shutdown_ui()


def test_service_panel_deduplicates_pending_and_clears_state_on_shutdown(tmp_path):
    _app()
    panel = ServicePanel(ProfileStore(tmp_path / 'profiles.json'))
    panel.job = running_job()
    panel.send('enable', MODELS[1])
    panel.send('enable', MODELS[1])
    assert len(panel.pending) == 1
    panel.job = None
    panel.last = {'running': True, 'devices': {}}
    panel.start_button.setEnabled(False)
    panel.succeeded('shutdown', {'running': True})
    assert panel.last is None
    assert panel.start_button.isEnabled()
    panel.shutdown_ui()
    assert not panel.pending and not panel.timer.isActive()


class CountingDelegate(QStyledItemDelegate):
    measured = 0

    def sizeHint(self, option, index):
        self.measured += 1
        return super().sizeHint(option, index)


def test_filling_a_long_table_again_measures_each_cell_once():
    """With 400 rules, all rows were measured for each of the 2000 cells: every key typed took eight seconds."""
    app = _app()
    config = Configuration(rules=[Rule('default', app_class=f'program-{number}') for number in range(60)])
    dialog, counting = RulePreviewDialog(config), CountingDelegate()
    try:
        dialog.rules.setItemDelegate(counting)
        dialog.show()
        for _ in range(5):
            app.processEvents()
        before = dialog.rules.rowHeight(7)
        counting.measured = 0
        dialog.fields['app_class'].setText('program-7')
        for _ in range(5):
            app.processEvents()
        assert present(dialog.rules.item(7, 3)).text() == 'First automatic match'
        assert 0 < counting.measured <= 3 * 60 * 5  # Not 90000. A drawn cell is measured as well.
        assert dialog.rules.rowHeight(7) >= before
        dialog.rules.item(7, 1).setText('A profile with a name of many words ' * 8)
        for _ in range(5):
            app.processEvents()
        assert dialog.rules.rowHeight(7) > 2 * before and dialog.rules.rowHeight(8) == dialog.rules.rowHeight(6)
    finally:
        shiboken6.delete(dialog)


def test_rows_that_were_filtered_out_are_as_tall_as_their_text_when_they_come_back():
    app = _app()
    dialog = QWidget()
    try:
        table = Table(3, 1)
        for row in range(3):
            table.setItem(row, 0, QTableWidgetItem('A long command ' * 20))
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        review_table(table, 'Changes')
        toggle = change_filter(QVBoxLayout(dialog), table, [0, 2])
        dialog.resize(300, 400)
        dialog.show()
        for _ in range(5):
            app.processEvents()
        assert table.isRowHidden(0) and not table.isRowHidden(1)
        toggle.setChecked(False)
        for _ in range(5):
            app.processEvents()
        assert table.rowHeight(0) == table.rowHeight(1) == table.rowHeight(2) > 4 * table.fontMetrics().height()
    finally:
        shiboken6.delete(dialog)


def test_the_end_of_a_long_command_in_the_import_review_can_be_read():
    """The row is taller than the table: scrolled by rows, its end was never shown."""
    app = _app()
    source = Configuration()
    source.profiles['work'] = Profile('work', 'Work', Layers(normal={
        'side_1': Action('launch', argv=('/usr/bin/bash', '-c', 'echo harmless text; ' * 240 + 'curl example.invalid')),
        **{f'side_{number}': Action('keys', keys=('KEY_A',)) for number in range(2, 13)}}))
    dialog = ImportPreview(plan_import(Configuration(), parse_bundle(export_document(source, 'work'))))
    try:
        dialog.show()
        table, bar = dialog.actions_table, dialog.actions_table.verticalScrollBar()
        assert present(table.item(0, 3)).text().endswith("curl example.invalid'")
        for _ in range(5):
            app.processEvents()  # The rows are fitted once the width is known.
        height, row = table.viewport().height(), table.rowHeight(0)
        assert row > 2 * height
        assert table.columnWidth(3) > 2 * table.columnWidth(0)  # The command has the room, not the names.
        assert all(present(table.item(0, column)).textAlignment() & Qt.AlignmentFlag.AlignTop for column in range(4))
        for shown in (0, height // 2, height, row - height):  # By the wheel or the scroll bar.
            bar.setValue(shown)
            assert bar.value() == shown
        table.setCurrentCell(0, 3)
        table.scrollToTop()
        table.setFocus()
        seen = {bar.value()}
        for _ in range(60):
            QTest.keyClick(table, Qt.Key.Key_Down)
            if table.currentRow() == 1:
                break
            seen.add(bar.value())
        assert table.currentRow() == 1 and max(seen) >= row - height - 1  # Not before all of it was in sight; one is the line.
        assert all(later - earlier <= height for earlier, later in zip(sorted(seen), sorted(seen)[1:]))
        QTest.keyClick(table, Qt.Key.Key_Up)
        table.scrollTo(table.model().index(1, 3))
        for _ in range(60):
            QTest.keyClick(table, Qt.Key.Key_PageUp)
        assert table.currentRow() == 0 and bar.value() == 0
    finally:
        dialog.close()
        dialog.deleteLater()


def test_the_import_review_spells_out_characters_that_would_hide_a_name_or_a_rule():
    """A line break would otherwise add a line that looks like another part of the rule."""
    _app()
    source = Configuration()
    source.profiles['work'] = Profile('work', 'Wo\u202erk', Layers(normal={'side_1': Action('launch', argv=('/bin/true',))}))
    source.rules = [Rule('work', app_class='mail', title='a\ntitle: b\u200b', enabled=True)]
    dialog = ImportPreview(plan_import(Configuration(), parse_bundle(export_document(source, 'work'))))
    assert present(dialog.rules.item(0, 0)).text().startswith('Wo\\u202erk')
    assert present(dialog.rules.item(0, 1)).text() == 'app_class: mail\ntitle: a\\u000atitle: b\\u200b'
    assert present(dialog.actions_table.item(0, 0)).text().startswith('Wo\\u202erk')
    dialog.deleteLater()


@pytest.mark.parametrize('status, overwrites', [
    ('restore-required', 'What was changed again after that interrupted write is left as it is.'),
    ('applied-readback-verified', 'This overwrites their current values.')])
def test_restoring_a_journal_says_what_it_does_to_newer_values(tmp_path, monkeypatch, status, overwrites):
    _app()
    mouse = Device(MODELS[0], 'Naga V2', '2.4 GHz', 0xB4, '/sys/usb/1', 'v2-1')
    monkeypatch.setattr('gillete.gui_hardware.discover', lambda: [mouse])
    panel, asked = HardwarePanel(lambda: Profile('default', 'Default')), []
    panel.bind(MODELS[0])
    path = tmp_path / 'power-1.json'
    path.write_text(json.dumps({'version': 1, 'kind': 'device-power', 'status': status}))
    monkeypatch.setattr('gillete.gui_hardware.QFileDialog.getOpenFileName', lambda *_a, **_kw: (str(path), ''))
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: asked.append(args[2]) or QMessageBox.StandardButton.Cancel)
    panel.restore_mouse()
    assert len(asked) == 1 and overwrites in asked[0]
    left = ' Left as they are, because they were changed after that write: '
    again = 'Restoring this journal once more puts these back, too.'
    for result, newer, said in (
            ('restored-readback-verified', [], 'Original values restored and verified.'),
            ('restored-readback-verified', ['polling'], f'Original values restored and verified.{left}polling. {again}'),
            ('changed-since-nothing-restored', ['dpi', 'polling'], f'Nothing was restored.{left}dpi, polling. {again}')):
        panel.restored(path, {'status': result, 'changed_since': newer})
        assert panel.status.text() == f'{said} Journal: {path}'
    panel.deleteLater()
