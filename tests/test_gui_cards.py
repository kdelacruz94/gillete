"""The settings cards on Performance, the macro library card, and what every page owes a screen reader."""
import asyncio
import json

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QAccessible, QColor, QFont, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QAbstractSpinBox, QCheckBox, QComboBox, QInputDialog, QLabel, QLineEdit,
    QMessageBox, QStyle, QStyleOptionFrame, QTextEdit, QVBoxLayout, QWidget,
)

from gillete import control_client, gui_a_library, gui_a_settings_card, gui_widgets, profile_selection
from gillete.device_prefs import DevicePreferences, preference_path
from gillete.gui import MainWindow
from gillete.gui_a_settings_card import SettingSpin, display, value_of
from gillete.gui_a_style import TICK, palette, sheet
from gillete.gui_action_dialog import KINDS, ActionDialog
from gillete.gui_applications import ApplicationPicker
from gillete.gui_recording import RecordingDialog
from gillete.gui_rule_preview import RulePreviewDialog
from gillete.gui_settings import SettingsDialog
from gillete.gui_standalone import StandaloneDialog
from gillete.hardware_extras import ExtrasDraft, decode_wheel_button_modes
from gillete.macro_library import library_path
from gillete.model import MODELS, Action, sequence
from gillete.power_controls import PowerDraft
from gui_helpers import close, config_with, everyday, open_window, status, wait_for
from mouse_helpers import snapshot

V2, V3 = MODELS
WIRED = {'product': 0xE7}


@pytest.fixture
def window(app, isolated):
    window, _, _ = open_window(isolated, config_with(everyday()))
    window.service.last = status()
    window.service_status(window.service.last)
    yield window
    close(window)


def service(monkeypatch, answer):
    """Answer the cards' requests; `answer` may raise. Returns what was asked."""
    asked = []

    async def request(command, *, model=None, settings=None, config_path=None, path=None):
        asked.append((command, model, settings))
        return answer(command, settings)
    for module in (gui_a_settings_card, profile_selection):
        monkeypatch.setattr(module, 'request', request)
    return asked


POWER = {'product': 0xE8, 'idle_sleep_seconds': 300, 'low_power_percent': 20, 'polling_hz': 500,
         'chroma_brightness': {'logo': {'percent': 70}, 'wheel': {'percent': 70}},
         'led_max_battery_brightness': {'percent': 30},
         'chroma_effects': {'logo': {'effect': 'static', 'colors': ['#336699']}},
         'smart_illumination': {'enabled': False, 'mode': 'half'}, 'profile_polling': {'default': 1000}}


def test_the_power_card_reads_shows_and_sends_only_what_changed(window, monkeypatch):
    card = window.mice[V3].power_card
    asked = service(monkeypatch, lambda command, settings: POWER if command == 'power-read' else {**POWER, 'low_power_percent': 35})
    card.read_button.click()
    assert not card.read_button.isEnabled() and card.message.text() == 'Reading power settings…'
    assert wait_for(lambda: card.job is None)
    assert card.summary.text() == ('Now: sleep 5 min · low-power 20% · RGB 70% · effect static #336699')
    assert card.baseline == {'idle_sleep_seconds': 5, 'low_power_percent': 20, 'rgb_brightness': 70,
                             'led_max_battery_brightness': 30, 'smart_illumination': 'disabled'}
    card.apply_button.click()
    assert card.message.text() == 'No power settings changed since the last read.' and len(asked) == 1
    card.low_power.setValue(35)
    card.sleep_min.setValue(9)
    card.apply_button.click()
    assert wait_for(lambda: card.job is None)
    assert asked[1:] == [('power-apply', V3, {'idle_sleep_seconds': 540, 'low_power_percent': 35})]
    assert card.message.text() == '' and card.baseline['low_power_percent'] == 35
    card.preset_button.click()
    assert wait_for(lambda: card.job is None)
    assert asked[-1] == ('power-apply', V3, {'preset': 'max-battery'})


@pytest.mark.parametrize('name, kind', [('power_card', PowerDraft), ('extras_card', ExtrasDraft)])
def test_a_card_offers_every_setting_there_is(window, name, kind):
    offered = {field.setting for model in MODELS for field in getattr(window.mice[model], name).fields}
    # An effect is chosen rather than compared, so it is no Field; the next test is about it.
    assert offered == set(kind.__dataclass_fields__) - {'chroma_effect', 'chroma_color'}


def test_a_color_is_offered_and_sent_only_with_an_effect_that_has_one(window, monkeypatch):
    card = window.mice[V3].power_card
    asked = service(monkeypatch, lambda *_: POWER)
    card.show_view(POWER)
    for effect, colored in (('spectrum', False), ('breathing', True)):
        card.chroma_effect.setCurrentIndex(card.chroma_effect.findData(effect))
        assert card.chroma_color.isEnabled() is card.color_pick_button.isEnabled() is colored
    card.chroma_color.setText('')
    card.apply_button.click()
    assert wait_for(lambda: card.job is None)
    assert asked == [('power-apply', V3, {'chroma_effect': 'breathing', 'chroma_color': '#00ff00'})]
    assert card.chroma_effect.currentData() is None  # Back to "Keep current" after it was applied.


@pytest.mark.parametrize('points', [10, 16])
def test_the_color_field_shows_a_whole_color(app, isolated, points):
    usual = app.font()
    app.setFont(QFont(usual.family(), points))
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        field, style = window.mice[V3].power_card.chroma_color, QStyleOptionFrame()
        window.show()
        field.setText('#DDDDDD')
        field.initStyleOption(style)
        room = field.style().subElementRect(QStyle.SubElement.SE_LineEditContents, style, field).width()
        assert room >= field.fontMetrics().horizontalAdvance(field.text()) + 5  # Two pixels on each side, and the caret.
    finally:
        app.setFont(usual)
        close(window)


def test_a_failed_request_says_why_and_leaves_the_card_usable(window, monkeypatch):
    # The real client against a socket that does not exist: the text a person sees, not an errno.
    card = window.mice[V2].extras_card
    card.read_button.click()
    assert wait_for(lambda: card.job is None)
    assert 'service is not running' in card.message.text() and 'Errno' not in card.message.text()
    assert card.view is None and card.read_button.isEnabled()


@pytest.mark.parametrize('name', ['power_card', 'extras_card'])
def test_a_v3_on_its_cable_is_shown_but_never_written(window, monkeypatch, name):
    card = getattr(window.mice[V3], name)
    asked = service(monkeypatch, lambda *_: WIRED)
    card.show_view({**POWER, **WIRED, 'smart_tracking': True})
    assert 'read-only on USB cable' in card.summary.text() and not card.apply_button.isEnabled()
    assert not any(field.widget.isEnabled() for field in card.fields)
    card.apply_current()
    if name == 'power_card':
        assert not card.preset_button.isEnabled()
        card.apply_max_battery()
    # The service's own report of the transport counts too, before anything was read.
    card.show_view(None)
    window.service.last['devices'][V3]['transport'] = WIRED
    assert card.read_only()
    assert asked == []


@pytest.mark.parametrize('model, product', [(V2, 0xB4), (V3, 0xE8)])
def test_the_separate_distances_are_sent_only_when_they_are_chosen(window, monkeypatch, model, product):
    card = window.mice[model].extras_card
    separate = {'product': product, 'smart_tracking': True, 'lift_off_distance': {'distance': 'separate', 'lift': 20, 'landing': 5}}
    asked = service(monkeypatch, lambda *_: separate)
    card.show_view({'product': product, 'smart_tracking': False, 'lift_off_distance': {'distance': 'medium'}})
    steps = card.lift_steps, card.landing_steps
    assert not any(box.isEnabled() for box in steps)
    card.lift_off.setCurrentIndex(card.lift_off.findData('separate'))
    assert all(box.isEnabled() for box in steps) and card.changes() == {'lift_off_distance': 'separate'}
    card.lift_steps.setValue(20)
    card.lift_off.setCurrentIndex(card.lift_off.findData('low'))
    assert card.changes() == {'lift_off_distance': 'low'}
    card.lift_off.setCurrentIndex(card.lift_off.findData('separate'))
    card.apply_button.click()
    assert wait_for(lambda: card.job is None)
    assert asked == [('extras-apply', model, {'lift_off_distance': 'separate', 'lift_off_steps': 20})]
    assert card.summary.text() == 'Now: Smart Tracking on · lift-off 20, landing 5' and not card.edited()
    assert [box.value() for box in steps] == [20, 5]
    assert (card.lift_off.findData('asymmetric_1_2') >= 0) is (model == V2)


def test_what_the_mouse_did_not_do_is_said_after_a_change(window, monkeypatch):
    card = window.mice[V2].extras_card
    still_on = {'product': 0xB4, 'smart_tracking': True, 'lift_off_distance': {'distance': 'medium'}}
    service(monkeypatch, lambda *_: still_on | {'notice': 'Still on.'})
    card.show_view(still_on)
    card.smart_tracking.setChecked(False)
    card.apply_button.click()
    assert wait_for(lambda: card.job is None)
    assert card.message.text() == 'Still on.' and card.smart_tracking.isChecked() and not card.unsaved()


def test_every_set_of_wheel_modes_can_be_chosen(window):
    card = window.mice[V3].extras_card
    offered = {card.wheel_button_modes.itemData(index) for index in range(card.wheel_button_modes.count())}
    assert offered == {decode_wheel_button_modes(bytes((1, modes))) for modes in range(1, 8)}
    card.show_view({'product': 0xE8, 'wheel_mode': 'tactile', 'wheel_button_modes': 'tactile,precision_tactile'})
    assert card.summary.text() == 'Now: wheel tactile · wheel button tactile and precision tactile'
    card.show_view({'product': 0xE8, 'wheel_mode': 'tactile', 'wheel_button_modes': 'tactile,free_spin,precision_tactile'})
    assert card.summary.text() == 'Now: wheel tactile'
    card.show_view({'product': 0xE8, 'wheel_mode': 'tactile'})
    assert not card.wheel_button_modes.isVisibleTo(card.frame)


def test_a_value_the_card_cannot_represent_is_left_alone(window):
    card = window.mice[V3].extras_card
    card.show_view({'product': 0xE8, 'wheel_mode': 'new_mode', 'smart_reel_level': 9, 'smart_tracking': 1,
                    'scroll_stage': {'name': 'unknown'}, 'lift_off_distance': {'distance': 'low'}})
    assert card.baseline == {'lift_off_distance': 'low', 'lift_off_steps': 13, 'landing_steps': 12}
    assert not card.wheel_mode.isEnabled() and card.lift_off.isEnabled()
    assert not any(widget.isVisibleTo(card.frame) for widget in (card.scroll_stage, card.scroll_stage_label, card.browsing_mode))
    card.smart_reel_level.setValue(2)
    assert card.changes() == {}
    card.show_view({'product': 0xE8})
    assert card.summary.text() == 'No scroll and sensor settings were reported.'


def test_widgets_show_exactly_the_values_they_can_hold(app):
    box, choice, number = QCheckBox(), QComboBox(), SettingSpin(1, 5)
    choice.addItem('Low', 'low')
    for widget, good, bad in ((box, True, 'on'), (choice, 'low', 'high'), (number, 3, 6)):
        assert display(widget, good) and value_of(widget) == good
        assert not display(widget, bad) and not display(widget, None) and value_of(widget) == good


def test_a_value_between_the_offered_ones_is_shown_as_it_is_and_any_offered_one_is_a_change(window, monkeypatch):
    """Another program can store them. A rounded one looked chosen already, so it could not be applied."""
    card = window.mice[V3].power_card
    odd = {**POWER, 'idle_sleep_seconds': 90, 'low_power_percent': 3,
           'chroma_brightness': {'logo': {'percent': 40}, 'wheel': {'percent': 70}}}
    asked = service(monkeypatch, lambda *_: POWER)
    card.show_view(odd)
    assert (card.sleep_min.text(), card.low_power.text(), card.rgb_spin.text()) == ('90 s', '3%', '40 to 70%')
    assert 'sleep 90 s · low-power 3% · RGB 40 to 70%, not the same in every zone' in card.summary.text()
    assert card.changes() == {} and not card.unsaved()
    card.low_power.stepUp()
    assert card.low_power.value() == 5  # Not 7: the lowest one comes first.
    card.low_power.stepDown()
    assert card.low_power.text() == '3%' and card.changes() == {}
    card.sleep_min.stepUp()
    card.sleep_min.stepUp()
    card.rgb_spin.setValue(70)
    card.apply_button.click()
    assert wait_for(lambda: card.job is None)
    assert asked == [('power-apply', V3, {'idle_sleep_seconds': 120, 'rgb_brightness': 70})]
    # The mouse has values of the boxes now, and they offer no others.
    assert (card.sleep_min.text(), card.sleep_min.minimum(), card.rgb_spin.minimum()) == ('5', 1, 0) and card.changes() == {}
    card.show_view({**POWER, 'idle_sleep_seconds': 1200})
    assert card.sleep_min.text() == '20 min' and card.changes() == {}


def test_a_step_down_stops_at_the_lowest_number_before_it_shows_what_the_mouse_has(app):
    box = SettingSpin(5, 100, step=5)
    box.show_other('3%')
    box.setValue(7)
    texts = []
    for _ in range(3):
        box.stepDown()
        texts.append(box.text())
    assert texts == ['5', '3%', '3%']
    box.show_number(20)
    box.stepBy(-9)
    assert box.text() == '5'


def test_profile_tuning_goes_through_a_running_service_and_reports_its_warning(window, monkeypatch):
    tuning = window.mice[V2].power_card.tuning
    asked = service(monkeypatch, lambda *_: {'warning': 'Applied, but not saved'})
    tuning.polling.setCurrentIndex(tuning.polling.findData(500))
    tuning.sensitivity.setValue(100)
    tuning.save_button.click()
    assert not tuning.save_button.isEnabled() and window.has_active_jobs()
    assert wait_for(lambda: tuning.job is None)
    assert asked == [('polling-profile', V2, {'profile': 'default', 'polling': 500})]  # The speed was not changed.
    assert tuning.message.text() == 'Applied, but not saved' and tuning.save_button.isEnabled()

    def refused(*_): raise RuntimeError('Unknown profile')
    service(monkeypatch, refused)
    tuning.save_button.click()
    assert wait_for(lambda: tuning.job is None)
    assert tuning.message.text() == 'Could not save profile tuning: Unknown profile'
    assert window.unsaved() == ['profile tuning of the Naga V2 HyperSpeed']
    tuning.polling.setCurrentIndex(0)


def test_why_profile_tuning_was_not_saved_stays_when_the_card_reads_the_mouse(window, monkeypatch):
    card = window.mice[V2].power_card
    def refused(*_): raise RuntimeError('No space left on device')
    service(monkeypatch, refused)
    card.tuning.sensitivity.setValue(80)
    card.tuning.save_button.click()
    assert wait_for(lambda: card.tuning.job is None)
    card.received({'product': 0xB4, 'idle_sleep_seconds': 300, 'low_power_percent': 20})
    assert card.tuning.message.text() == 'Could not save profile tuning: No space left on device' and card.message.text() == ''
    card.tuning.sensitivity.setValue(100)


def test_profile_tuning_keeps_what_was_changed_elsewhere_while_the_card_was_open(window):
    tuning = window.mice[V2].power_card.tuning
    path = preference_path(window.store.path)

    def elsewhere(change):
        preferences = DevicePreferences(path)
        change(preferences)
        preferences.save()

    def saved():
        preferences = DevicePreferences(path)
        return preferences.profile_polling(V2), preferences.profile_sensitivity(V2)
    elsewhere(lambda preferences: preferences.set_profile_polling(V2, 'default', 125))
    window.service_status(None)
    assert tuning.polling.currentData() == 125  # A box nobody touched follows.
    tuning.sensitivity.setValue(80)
    elsewhere(lambda preferences: preferences.set_profile_polling(V2, 'default', 500))
    window.service_status(None)
    assert (tuning.polling.currentData(), tuning.sensitivity.value()) == (500, 80)  # One being edited does not change.
    elsewhere(lambda preferences: preferences.set_profile_polling(V2, 'default', 1000))
    tuning.save()  # Before the card has noticed.
    assert wait_for(lambda: tuning.job is None)
    assert saved() == ({'default': 1000}, {'default': 80})
    tuning.save()
    assert tuning.job is None and tuning.message.text() == 'Nothing to save: these are the saved choices.'


# ---- The macro library ----------------------------------------------------------------------

MACRO = sequence(('KEY_A',), ('KEY_B',))


def test_a_damaged_library_is_reported_instead_of_looking_empty(window):
    card = window.macros_page.library
    window.macro_library.add('Greeting', MACRO)
    card.refresh()
    card.list.setCurrentRow(0)
    assert card.list.count() == 1 and not card.problem.isVisibleTo(card) and card.edit_button.isEnabled()
    path = library_path(window.store.path)
    good = path.read_text()
    path.write_text(good[:-20])
    card.refresh()
    assert card.list.count() == 0 and not card.edit_button.isEnabled()
    assert card.problem.isVisibleTo(card) and 'Saved macros cannot be shown' in card.problem.text()
    path.write_text(good)
    card.refresh()
    assert card.list.count() == 1 and not card.problem.isVisibleTo(card)


def test_library_macros_are_renamed_duplicated_and_deleted_from_the_card(window, monkeypatch):
    card = window.macros_page.library
    warnings, names = [], iter(['  Renamed ', ''])
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warnings.append(args[2]))
    monkeypatch.setattr(QInputDialog, 'getText', lambda *_, **__: (next(names), True))
    first = window.macro_library.add('Greeting', MACRO)
    card.refresh(first.id)
    card.rename_button.click()
    assert card.selected().name == 'Renamed'
    card.rename_button.click()  # An empty name changes nothing.
    card.duplicate_button.click()
    assert [entry.name for entry in card.entries.values()] == ['Renamed', 'Renamed copy']
    assert card.selected().name == 'Renamed copy'  # The new one is selected, ready to edit.
    for answer, left in ((QMessageBox.StandardButton.No, 2), (QMessageBox.StandardButton.Yes, 1)):
        monkeypatch.setattr(QMessageBox, 'question', lambda *_, reply=answer: reply)
        card.delete_button.click()
        assert card.list.count() == left
    assert not warnings
    # Another program deleted the entry this window still shows.
    window.macro_library.delete(first.id)
    monkeypatch.setattr(QInputDialog, 'getText', lambda *_, **__: ('Again', True))
    card.list.setCurrentRow(0)
    card.rename_button.click()
    assert warnings == ['Macro not found in library']


def test_a_macro_name_is_offered_again_when_it_could_not_be_saved(window, monkeypatch):
    card, library = window.macros_page.library, window.macro_library
    offered, warned, real = [], [], type(library).save
    first = library.add('First', MACRO)
    card.refresh(first.id)

    def ask(*_args, text):
        offered.append(text)
        if len(offered) % 2 == 0:
            monkeypatch.setattr(library, 'save', lambda macros: real(library, macros))
        return f'Name {(len(offered) + 1) // 2}', True

    def full(_macros):
        raise OSError('Disk full')
    monkeypatch.setattr(QInputDialog, 'getText', ask)
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warned.append(args[2]))
    dialog = ActionDialog(MACRO, {}, window, macro_library=library)
    for save in (card.rename, lambda: card.add(MACRO, 'Save macro to library', 'Side 1 macro'), dialog.macro.save_to_library):
        monkeypatch.setattr(library, 'save', full)
        save()
    dialog.deleteLater()
    assert warned == ['Disk full'] * 3
    assert offered == ['First', 'Name 1', 'Side 1 macro', 'Name 2', '', 'Name 3']
    assert [entry.name for entry in library.read().values()] == ['Name 1', 'Name 2', 'Name 3']


def test_a_new_or_edited_library_entry_must_be_a_macro(window, monkeypatch):
    card = window.macros_page.library
    told = []
    monkeypatch.setattr(QInputDialog, 'getText', lambda *_, **__: ('Made here', True))

    class Dialog(gui_a_library.ActionDialog):
        kind_to_save = 'macro'

        def exec(self):
            self.kind.setCurrentIndex(self.kind.findData(self.kind_to_save))
            self.macro.load(MACRO.steps)
            self.save()
            told.append(self.error.text())
            return self.result()
    monkeypatch.setattr(gui_a_library, 'ActionDialog', Dialog)
    card.new_button.click()
    assert card.selected().name == 'Made here' and card.selected().action.steps == MACRO.steps
    monkeypatch.setattr(Dialog, 'kind_to_save', 'disabled')
    card.edit_button.click()
    assert told == ['', 'The library keeps macros. Choose Macro sequence (or Type text snippet).']
    assert card.selected().action.kind == 'macro'


@pytest.mark.parametrize('kind, fill, field, message', [
    ('keys', lambda d: d.keys.setText('Ctrl+Nope'), 'keys', 'Unknown/invalid Linux key: KEY_NOPE'),
    ('turbo', lambda d: d.keys.setText('A') or d.press.setValue(900) or d.interval.setValue(5), 'press', ''),
    ('launch', lambda d: d.argv.setText(''), 'argv', ''),
    ('ui:text', lambda d: d.snippet_text.setPlainText('é'), 'snippet_text', ''),
    ('macro', lambda d: d.macro.load(MACRO.steps) or d.macro.table.item(1, 2).setText('soon'), 'macro.table',
     'Step 2: Enter a whole number in the last column'),
])
def test_a_refused_assignment_is_read_out_and_leads_to_the_field(window, monkeypatch, kind, fill, field, message):
    spoken = []
    monkeypatch.setattr(gui_widgets, 'announce', lambda widget, said, *, urgent: spoken.append((widget, said, urgent)))
    dialog = ActionDialog(Action(), window.config.profiles, window, model=V2, control='side_1')
    try:
        dialog.show()
        dialog.activateWindow()
        dialog.kind.setCurrentIndex(dialog.kind.findData(kind))
        fill(dialog)
        dialog.save()
        said = dialog.error.text()
        assert said and message in said and not dialog.result()
        assert spoken == [(dialog.error, said, True)]
        assert QAccessible.queryAccessibleInterface(dialog.error).text(QAccessible.Text.Name) == said
        widget = dialog
        for name in field.split('.'):
            widget = getattr(widget, name)
        assert dialog.focusWidget() is widget
        if kind == 'macro':
            assert (dialog.macro.table.currentRow(), dialog.macro.table.currentColumn()) == (1, 2)
    finally:
        dialog.hide()
        dialog.deleteLater()


def test_a_label_s_name_never_hides_its_text(window):
    """A label with a name of its own is read out as that name, without what it says."""
    window.macros_page.library.problem.setText('Saved macros cannot be shown.')
    dialog = ActionDialog(Action(), window.config.profiles, window, model=V3, control='side_1')
    named = [label.accessibleName() for root in (window, dialog) for label in root.findChildren(QLabel) if label.accessibleName()]
    dialog.deleteLater()
    assert not named


def test_the_text_field_can_be_left_from_the_keyboard(window):
    dialog = ActionDialog(Action(), window.config.profiles, window, model=V2, control='side_1')
    try:
        dialog.kind.setCurrentIndex(dialog.kind.findData('ui:text'))
        dialog.show()
        dialog.activateWindow()
        assert 'Ctrl+Tab' in dialog.hint.text()
        for key, modifier, then in ((Qt.Key.Key_Tab, Qt.KeyboardModifier.ControlModifier, dialog.snippet_delay),
                                    (Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier, dialog.kind)):
            dialog.snippet_text.setFocus()
            QTest.keyClick(dialog.snippet_text, Qt.Key.Key_Tab)
            assert dialog.focusWidget() is dialog.snippet_text
            QTest.keyClick(dialog.snippet_text, key, modifier)
            assert dialog.focusWidget() is then
        assert dialog.snippet_text.toPlainText() == '\t\t'
    finally:
        dialog.close()
        dialog.deleteLater()


# ---- Accessibility --------------------------------------------------------------------------

def explained(control):
    """Whether a screen reader is told what a control is for. For a list, Qt gives it the chosen entry as the name."""
    interface = QAccessible.queryAccessibleInterface(control)
    kind = QAccessible.Text.Description if isinstance(control, QComboBox) else QAccessible.Text.Name
    return bool(interface.text(kind).strip())


def unnamed(root):
    """Interactive controls a screen reader could only call "button" or "combo box"."""
    captions = {label.buddy() for label in root.findChildren(QLabel) if label.buddy() is not None}
    found = []
    for kind in (QAbstractButton, QAbstractItemView, QAbstractSpinBox, QComboBox, QLineEdit, QTextEdit):
        for control in root.findChildren(kind):
            inside = control.parent()
            if (control.focusPolicy() == Qt.FocusPolicy.NoFocus or control in captions or explained(control)
                    or isinstance(control, QAbstractButton) and control.text().strip()
                    # Qt's own parts of a spin box, drop-down or table report through their owner.
                    or isinstance(inside, (QAbstractSpinBox, QComboBox)) or isinstance(inside and inside.parent(), QComboBox)
                    or type(control).__name__ in ('QTableCornerButton', 'QHeaderView')):
                continue
            found.append((type(control).__name__, control.objectName(), type(inside).__name__))
    return found


def test_every_control_in_the_window_has_a_name(window):
    assert unnamed(window) == []


@pytest.mark.parametrize('kind', [kind for _, kind in KINDS])
def test_every_control_in_the_action_editor_has_a_name(window, kind):
    dialog = ActionDialog(Action(), window.config.profiles, window, model=V3, control='side_1')
    dialog.kind.setCurrentIndex(dialog.kind.findData(kind))
    assert unnamed(dialog) == []
    dialog.close()


def test_every_control_in_the_other_windows_has_a_name(window, app):
    profile = next(iter(window.config.profiles.values()))
    dialogs = [SettingsDialog(snapshot(V3), window), StandaloneDialog(profile, V3, window), RecordingDialog(window),
               ApplicationPicker([], window), RulePreviewDialog(window.config, window)]
    for dialog in dialogs:
        assert unnamed(dialog) == [], type(dialog).__name__
        dialog.close()
    classic = MainWindow(window.store)
    assert unnamed(classic) == []
    close(classic)


def test_text_keeps_a_readable_contrast_and_checkboxes_can_be_seen(app):
    def luminance(color):
        parts = [value / 12.92 if value <= .03928 else ((value + .055) / 1.055) ** 2.4
                 for value in (color.redF(), color.greenF(), color.blueF())]
        return .2126 * parts[0] + .7152 * parts[1] + .0722 * parts[2]

    def contrast(one, other):
        light, dark = sorted((luminance(QColor(one)), luminance(QColor(other))), reverse=True)
        return (light + .05) / (dark + .05)
    from gillete import gui_a_style as style
    for ink in (style.TEXT, style.MUTED, style.ACCENT, style.HYPERSHIFT, style.ERROR, style.FROM_MOUSE, style.ALT):
        for paper in (style.BG, style.SURFACE, style.SURFACE2):
            assert contrast(ink, paper) >= 4.5, (ink, paper)

    host = QWidget()
    host.setPalette(palette())
    host.setStyleSheet(sheet() + f'QWidget {{ background: {style.BG}; }}')
    layout, images = QVBoxLayout(host), {}
    for checked in (False, True):
        box = QCheckBox()
        box.setChecked(checked)
        layout.addWidget(box)
        host.show()
        QTest.qWait(1)
        images[checked] = box.grab().toImage()
    strongest = {checked: max(contrast(image.pixelColor(x, y), style.BG) for x in range(image.width()) for y in range(image.height()))
                 for checked, image in images.items()}
    # An empty box needs a visible outline (3:1), not only the tick when it is on.
    assert strongest[False] >= 3 and strongest[True] >= 3 and images[True] != images[False]
    assert not QImage(str(TICK)).isNull()
    host.close()


# ---- The messages behind every card ---------------------------------------------------------

def test_each_way_the_service_can_fail_to_answer_has_its_own_message(tmp_path, monkeypatch):
    path = tmp_path / 'control.sock'

    async def ask(reply):
        async def client(reader, writer):
            await reader.readline()
            if reply is not None:
                writer.write(reply)
                writer.close()
            else:
                await reader.read()  # Hold the line open without answering.
                writer.close()
        async with await asyncio.start_unix_server(client, str(path)):
            return await control_client.request('status', path=path, config_path=tmp_path / 'p.json')

    with pytest.raises(control_client.ServiceNotRunning, match='service is not running'):
        asyncio.run(control_client.request('status', path=path))
    assert asyncio.run(ask(b'{"ok": true, "result": {"running": true}}\n')) == {'running': True}
    with pytest.raises(RuntimeError, match='Unknown profile'):
        asyncio.run(ask(json.dumps({'ok': False, 'error': 'Unknown profile'}).encode() + b'\n'))
    with pytest.raises(ConnectionError, match='stopped before it answered'):
        asyncio.run(ask(b'{"ok": tr'))
    monkeypatch.setattr(control_client, 'ANSWER_SECONDS', .05)
    with pytest.raises(TimeoutError, match='did not answer within'):
        asyncio.run(ask(None))


SWITCHES = [('osd_notifications', 'notifications'), ('inter_device_hs', 'inter_device_hypershift')]


def saved(window, name):
    return getattr(DevicePreferences(preference_path(window.store.path)), name)()


@pytest.mark.parametrize('switch, name', SWITCHES)
def test_a_settings_switch_goes_through_a_running_service(window, monkeypatch, switch, name):
    page = window.settings_page
    box, before = getattr(page, switch), saved(window, name)
    answers = [{}, {'warning': 'Saved, but no notification server answers.'}, RuntimeError('Service stopped')]

    async def request(command, *, model, settings, path, config_path):
        assert (command, model, config_path) == (name.replace('_', '-'), None, window.store.path)
        sent.append(settings['enabled'])
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    sent = []
    monkeypatch.setattr(profile_selection, 'request', request)
    box.setChecked(before)
    for expected, note in ((not before, 'Saved and active in the running service.'),
                           (before, 'Saved, but no notification server answers.'),
                           (before, 'Could not save this setting: Service stopped')):
        box.click()
        assert not box.isEnabled() and page.cross_note.text() == 'Saving setting…'
        page.sync_state({name: not box.isChecked()})  # A status that arrives meanwhile is not newer.
        assert wait_for(lambda: page.job is None)
        assert (box.isChecked(), page.cross_note.text(), box.isEnabled()) == (expected, note, True)
    assert sent == [not before, before, not before]
    assert saved(window, name) == before  # The service owns the file while it runs.
    page.sync_state({name: not before})
    assert box.isChecked() is not before


@pytest.mark.parametrize('switch, name', SWITCHES)
def test_a_settings_switch_is_saved_locally_without_a_service(window, monkeypatch, switch, name):
    page = window.settings_page
    box, before = getattr(page, switch), saved(window, name)
    box.setChecked(before)
    box.click()
    assert wait_for(lambda: page.job is None)
    assert saved(window, name) is not before and box.isChecked() is not before
    assert page.cross_note.text() == 'Saved. Takes effect when the service starts.'

    def full(_):
        raise OSError('Disk full')
    monkeypatch.setattr(DevicePreferences, 'save', full)
    box.click()
    assert wait_for(lambda: page.job is None)
    assert box.isChecked() is not before and page.cross_note.text() == 'Could not save this setting: Disk full'
