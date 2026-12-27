import asyncio
import os
from types import SimpleNamespace
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QFont, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QMenu, QMessageBox, QPushButton

from gillete import gui_a_mouse, gui_diagnostics, gui_hardware
from gillete.device_images import DeviceImages
from gillete.gui import MainWindow
from gillete.gui_action_dialog import ActionDialog
from gillete.gui_app import window_class
from gillete.gui_a_profiles_page import used_when
from gillete.gui_a_style import ACCENT
from gillete.mapping_labels import copy_control, label, macro_uses, set_override
from gillete.model import Action, Layers, MODELS, Profile, sequence
from gillete.photo_layout import HOT, Options, SCROLL_MODE, layout
from gillete.profile_status import active_line
from gillete.profiles import ProfileStore, Rule
from gui_helpers import answer_rules_question, close, config_with, everyday, KEY, open_window, status, wait_for
from narrowing import present
from session_helpers import FakeSession, idle_mouse

V2, V3 = MODELS
# ---- label text -----------------------------------------------------------------------------

def test_labels_show_the_other_layer_only_when_it_differs():
    profile = Profile('p', 'P', overrides={V2: Layers(normal={'side_1': KEY('F5')},
                                                      shifted={'side_2': KEY('LEFTSHIFT', '2')})})
    inherited = label(profile, V2, 'side_1', False)
    assert (inherited.value, inherited.alt, inherited.from_mouse) == ('F5', '', False)
    assert label(profile, V2, 'side_1', True).same_as_standard
    standard = label(profile, V2, 'side_2', False)
    assert standard.from_mouse and standard.value == 'Mouse setting'
    assert (standard.alt_tag, standard.alt) == ('HS', 'Shift+2')
    shifted = label(profile, V2, 'side_2', True)
    assert (shifted.value, shifted.alt_tag, shifted.alt, shifted.from_mouse) == ('Shift+2', 'Std', 'Mouse setting', False)


def test_mouse_memory_actions_are_marked_without_from_mouse_wording_and_keep_full_tooltip():
    profile = Profile('p', 'P')
    stored = {('left_click', False): Action('keys', keys=('BTN_LEFT',)),
              ('left_click', True): Action('keys', keys=('BTN_LEFT',))}
    known = label(profile, V2, 'left_click', False, stored)
    assert known.from_mouse and known.value == 'Left click' and known.alt == ''
    assert 'From mouse' not in known.value and 'Mouse memory' in known.tooltip
    unread = label(profile, V2, 'side_6', False)
    assert unread.from_mouse and unread.value == 'Mouse setting'
    assert 'not read' in unread.tooltip


def test_profile_targets_show_names():
    target = Profile('wow', 'World of Warcraft')
    profile = Profile('p', 'P', overrides={V2: Layers(normal={'side_3': Action('profile', target='wow')})})
    assert label(profile, V2, 'side_3', profiles={'wow': target}).value == 'Profile: World of Warcraft'


# ---- layout ---------------------------------------------------------------------------------

@pytest.mark.parametrize('model', MODELS)
@pytest.mark.parametrize('view, options', [
    ('side', Options(iw=660, lw=215, g=30, lh=26, tw=215, hot=34)),
    ('top', Options(ih=420, lw=330, g=40, lh=25, hot=15)),
    ('side', Options(iw=320, lw=100, g=6, lh=18, tw=124, gv=16, hot=17)),
    ('top', Options(ih=280, lw=165, g=12, lh=18, hot=11, all_right=True, pad_v=4))])
def test_labels_stay_inside_the_stage_and_never_overlap(model, view, options):
    stage = layout(model, view, options)
    rects = [QRectF(*item.rect) for item in stage.items]
    assert len(rects) == len(HOT[model][view])
    bounds = QRectF(0, 0, stage.width, stage.height)
    for index, rect in enumerate(rects):
        assert bounds.contains(rect), (stage.items[index].control, rect)
        for other in rects[index + 1:]:
            assert not rect.adjusted(0.5, 0.5, -0.5, -0.5).intersects(other)


# ---- window ---------------------------------------------------------------------------------

def test_hover_lights_circle_line_and_label_together_and_fades_the_rest(app, isolated):
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        window.show()
        stage = window.mice[V2].customize.stage
        assert stage.view == 'side'
        item = stage.items['side_2']
        centre = QRectF(*item.rect).center()
        move = QMouseEvent(QEvent.Type.MouseMove, centre, stage.mapToGlobal(centre), Qt.MouseButton.NoButton,
                           Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(stage, move)
        assert stage.hover == 'side_2'
        look = stage.look('side_2')
        assert look.lit and look.line_color == ACCENT and look.line_alpha == 1 and look.label_background
        faded = stage.look('side_3')
        assert not faded.lit and faded.line_alpha == pytest.approx(0.22)
        x1, y1, x2, y2 = item.line
        assert stage.item_at(QPointF((x1 + x2) / 2, (y1 + y2) / 2)) == 'side_2'
        assert stage.item_at(QRectF(*item.hot).center()) == 'side_2'
        stage.set_hover(None)
        assert stage.look('side_3').line_alpha == pytest.approx(0.72)
        window.mice[V2].customize.set_view('top')
        stage.set_hover(SCROLL_MODE)
        assert stage.hover is None  # the scroll mode button is the mouse's own
    finally:
        close(window)


def test_mouse_tab_edit_writes_this_mouse_override_and_can_be_undone(app, isolated, monkeypatch):
    window, store, _ = open_window(isolated, config_with(everyday()))
    new = KEY('LEFTCTRL', 'LEFTSHIFT', 'T')
    opened = []

    def answer(dialog):
        opened.append((dialog.action, dialog.windowTitle()))
        dialog.finish(new)
        return dialog.result()
    monkeypatch.setattr(ActionDialog, 'exec', answer)
    try:
        tab = window.mice[V2]
        tab.customize.stage.picked.emit('side_1')
        assert opened[0][0] == KEY('LEFTCTRL', 'W') and 'Side 1 · Standard · Everyday · Naga V2' == opened[0][1]
        saved = store.read()
        assert saved.revision == 2
        assert saved.profiles['default'].overrides[V2].normal['side_1'] == new
        assert saved.profiles['default'].common == Layers()
        assert V3 not in saved.profiles['default'].overrides or 'side_1' not in saved.profiles['default'].overrides[V3].normal
        assert window.toast.isVisibleTo(window) and window.toast.undo.isVisibleTo(window)
        assert 'Side 1' in window.toast.message.text()
        window.toast.undo.click()
        assert store.read().profiles['default'].overrides[V2].normal['side_1'] == KEY('LEFTCTRL', 'W')
        # HyperShift layer edits land in the shifted override only.
        tab.customize.set_layer(True)
        tab.customize.stage.picked.emit('side_6')
        layers = store.read().profiles['default'].overrides[V2]
        assert layers.shifted['side_6'] == new and 'side_6' not in layers.normal
    finally:
        close(window)


def test_hypershift_trigger_cannot_be_edited_on_the_hypershift_layer(app, isolated, monkeypatch):
    profile = Profile('default', 'Everyday', overrides={V2: Layers(normal={'dpi_up': Action('hypershift', playback='held')})})
    window, store, _ = open_window(isolated, config_with(profile))
    told = []
    monkeypatch.setattr(QMessageBox, 'information', lambda *args: told.append(args[2]))
    monkeypatch.setattr(ActionDialog, 'exec', lambda dialog: pytest.fail('opened an editor for the trigger'))
    try:
        window.edit_control(V2, 'dpi_up', True, 'default')
        assert told and 'both layers' in told[0]
        assert store.read().revision == 1
    finally:
        close(window)


def test_live_hypershift_through_the_service_socket(app, isolated, monkeypatch):
    """Exercise real routed reports, socket updates and the editor without a live mouse."""
    from tempfile import TemporaryDirectory
    from gillete.engine import Engine
    from gillete.macros import KeyLedger, RecordingOutput
    from gillete.reports import Frame
    from gillete.runtime import Router
    from gillete.control_client import socket_path
    from gillete.service import Daemon

    profile = everyday()
    held = Action('hypershift', playback='held')
    profile.overrides[V2].normal.update(dpi_up=held, dpi_down=held)
    profile.overrides[V3].normal['top_rear'] = Action('hypershift', playback='toggle')
    window, store, sent = open_window(isolated, config_with(profile))
    daemon = Daemon(store)
    routers = {}
    for model in MODELS:
        engine = Engine(model, profile, KeyLedger(RecordingOutput()), stored={('ring_finger', False): held})
        engine.on_hold_changed = daemon.holds.changed
        daemon.supervisor.sessions[model] = FakeSession(idle_mouse(model), ready=True, engine=engine)
        routers[model] = Router(engine)

    async def until(condition):
        async with asyncio.timeout(15):
            while not condition():
                app.processEvents()
                await asyncio.sleep(.002)

    async def check():
        path = socket_path()
        path.parent.mkdir(mode=0o700)
        v2, v3 = (window.mice[m].customize for m in MODELS)
        async with await asyncio.start_unix_server(daemon.server.client, str(path)):
            await routers[V2].feed(Frame('buttons', frozenset({'dpi_up'})))
            window.show()
            await until(lambda: v2.shifted)
            assert v2.layer.current == 'hs' and v2.stage.shifted and not v3.shifted
            assert daemon.status()['devices'][V2]['hypershift_held']
            stale = daemon.status()
            stale['devices'][V2]['hypershift_held'] = False
            window.hypershift.service_updated(stale)
            assert v2.shifted
            await routers[V2].feed(Frame('buttons', frozenset({'dpi_up', 'dpi_down'})))
            await routers[V2].feed(Frame('buttons', frozenset({'dpi_down'})))
            await routers[V3].feed(Frame('buttons', frozenset({'ring_finger'})))
            await until(lambda: v3.shifted)
            assert v2.shifted and window.current_mouse().model == V2
            await routers[V2].feed(Frame('buttons'))
            await until(lambda: not v2.shifted)
            assert v3.shifted
            await routers[V3].engine.cancel(preserve_pointer=False)  # Stop actions.
            await until(lambda: not v3.shifted)
            await routers[V3].feed(Frame('buttons'))
            await routers[V3].feed(Frame('buttons', frozenset({'top_rear'})))
            await routers[V3].feed(Frame('buttons'))
            assert routers[V3].engine.shifted and not daemon.held_models()
            await routers[V2].feed(Frame('buttons', frozenset({'dpi_up'})))
            await until(lambda: v2.shifted)
            assert not v3.shifted
            window.hide()
            await until(lambda: not daemon.holds.watchers)
            assert not v2.shifted
            window.show()
            await until(lambda: v2.shifted)
            window.hypershift.service_updated(None)
            await until(lambda: not daemon.holds.watchers)
            assert not v2.shifted
            window.hypershift.service_updated(daemon.status())
            await until(lambda: v2.shifted)
            daemon.shutdown.set()
            daemon.holds.changed()
            await until(lambda: not v2.shifted and not daemon.holds.watchers)
            assert not sent and store.read().revision == 1

    try:
        with TemporaryDirectory() as runtime:  # Keep the Unix socket path short.
            monkeypatch.setenv('XDG_RUNTIME_DIR', runtime)
            asyncio.run(check())
    finally:
        close(window)


@pytest.mark.parametrize('pictures', [True, False])
def test_hold_keeps_search_focus_and_edit_target_across_release(app, isolated, monkeypatch, pictures):
    profile = everyday()
    profile.overrides[V2].shifted['side_1'] = KEY('F8')
    images = None if pictures else DeviceImages(override=isolated, cache=isolated)
    window, store, _ = open_window(isolated, config_with(profile), images=images)
    page = window.mice[V2].customize

    def answer(dialog):
        assert 'Side 1 · HyperShift' in dialog.windowTitle()
        window.hypershift.clear()
        assert not page.shifted and 'Standard' in page.match_hint.text()
        dialog.finish(KEY('F11'))
        return dialog.result()
    monkeypatch.setattr(ActionDialog, 'exec', answer)
    try:
        window.resize(1000, 675)
        shown(window)
        page.find_button()
        page.search.setText('side 1')
        # Opening the list first resizes the stage, then Qt centers its new frame in the scrolled page.
        for _ in range(4):
            app.processEvents()
        item = page.list.currentItem()
        position = page.stage.mapToGlobal(QPointF())
        window.hypershift.update_held({V2})
        app.processEvents()
        app.processEvents()
        assert page.search.hasFocus() and page.list.currentItem() is item
        assert 'held' in page.list.headerItem().text(2) and 'HyperShift' in page.match_hint.text()
        if pictures:
            assert page.stage.labels['side_1'].value == 'F8'
            assert page.stage.mapToGlobal(QPointF()) == position
        QTest.keyClick(page.search, Qt.Key.Key_Return)
        saved = store.read().profiles['default'].overrides[V2]
        assert saved.normal['side_1'] == KEY('LEFTCTRL', 'W') and saved.shifted['side_1'] == KEY('F11')
        assert not page.shifted and page.search.text() == 'side 1'
    finally:
        close(window)


def test_hold_restores_manual_layers_and_never_pins_a_preview_on_navigation(app, isolated, monkeypatch):
    window, store, _ = open_window(isolated, config_with(everyday(), Profile('work', 'Work')))
    opened = []
    monkeypatch.setattr(ActionDialog, 'exec', lambda dialog: opened.append(dialog.windowTitle()) or 0)
    try:
        window.mice[V3].customize.set_layer(True)
        window.show_tab('profiles')
        page = window.profiles_page
        page.selected = 'work'
        page.refresh()
        window.hypershift.update_held({V2})
        assert page.map_shifted and page.side.shifted and page.selected == 'work'
        page.map_mouse.select(V3, emit=True)
        assert not page.map_shifted
        page.map_mouse.select(V2, emit=True)
        page.side.picked.emit('side_2')
        assert opened == ['Side 2 · HyperShift · Work · Naga V2']
        window.hypershift.update_held({V3})
        assert not window.mice[V2].customize.shifted and not page.map_shifted
        window.hypershift.clear()
        assert window.mice[V3].customize.shifted
        assert window.mice[V2].profile_id() == 'work' and store.read().revision == 1
    finally:
        close(window)


def test_classic_held_layer_tracks_the_selected_mouse(app, isolated):
    store = ProfileStore(isolated / 'profiles.json')
    store.save(config_with(everyday()), expected_revision=0)
    window = MainWindow(store)
    window.service.timer.stop()
    try:
        selector = window.control_selector
        window.hypershift.update_held({V2})
        assert selector.layer.currentData() and window.mapping.currentColumn() == 2
        window.model.setCurrentIndex(1)
        assert not selector.layer.currentData() and window.mapping.currentColumn() == 1
        selector.layer.setCurrentIndex(1)
        window.hypershift.update_held({V3})
        window.hypershift.clear()
        assert selector.layer.currentData() and window.mapping.currentColumn() == 1
        assert store.read().revision == 1
    finally:
        close(window)


def test_copy_to_other_mouse_copies_both_layers_into_its_override(app, isolated):
    profile = Profile('default', 'Everyday', common=Layers(shifted={'side_6': KEY('C')}),
                      overrides={V2: Layers(normal={'side_6': KEY('A')}, shifted={'side_6': KEY('B')}),
                                 V3: Layers(normal={'ring_finger': Action('hypershift', playback='held')})})
    window, store, _ = open_window(isolated, config_with(profile))
    try:
        window.copy_control(V2, 'side_6', 'default')
        saved = store.read().profiles['default']
        assert saved.overrides[V3].normal['side_6'] == KEY('A') and saved.overrides[V3].shifted['side_6'] == KEY('B')
        assert saved.common.shifted['side_6'] == KEY('C')
        for shifted in (False, True):
            assert saved.resolve(V3, 'side_6', shifted) == saved.resolve(V2, 'side_6', shifted)
        assert 'copied to Naga V3 Pro' in window.toast.message.text()
        window.undo()
        assert 'side_6' not in store.read().profiles['default'].overrides[V3].normal
        revision = store.read().revision
        window.copy_control(V3, 'ring_finger', 'default')
        assert store.read().revision == revision
        assert 'has no Ring finger' in window.toast.message.text()
    finally:
        close(window)


def test_copy_keeps_both_layers_equal_with_shared_and_inherited_shifts():
    shared = Profile('p', 'P', common=Layers(shifted={'side_1': KEY('C')}),
                     overrides={V2: Layers(normal={'side_1': KEY('A')}), V3: Layers(shifted={'side_1': KEY('Z')})})
    inherited = Profile('q', 'Q', overrides={V2: Layers(normal={'side_1': KEY('A')}),
                                             V3: Layers(shifted={'side_1': KEY('Z')})})
    for profile in (shared, inherited):
        copy_control(profile, V2, V3, 'side_1')
        for shifted in (False, True):
            assert profile.resolve(V3, 'side_1', shifted) == profile.resolve(V2, 'side_1', shifted)
    assert 'side_1' not in inherited.overrides[V3].shifted  # still inherits Standard, as on the V2
    set_override(inherited, V3, 'side_1', False, None)
    assert V3 not in inherited.overrides


def test_editor_offers_copy_to_the_other_mouse(app, isolated, monkeypatch):
    window, store, _ = open_window(isolated, config_with(everyday()))

    def press_copy(dialog):
        buttons = dialog.findChild(QDialogButtonBox)
        copy = next(b for b in buttons.buttons() if b.text() == 'Copy to Naga V3 Pro')
        copy.click()
        return dialog.DialogCode.Rejected
    monkeypatch.setattr(ActionDialog, 'exec', press_copy)
    try:
        window.mice[V2].edit('side_2', False)
        assert store.read().profiles['default'].overrides[V3].normal['side_2'] == KEY('F9')
    finally:
        close(window)


def test_pin_and_automatic_links_send_the_service_pin_command(app, isolated):
    wow = Profile('wow', 'World of Warcraft')
    window, _, sent = open_window(isolated, config_with(everyday(), wow))
    try:
        tab = window.mice[V2]
        assert 'isn’t reachable' in tab.active.text()
        window.service.last = status()
        window.service_status(window.service.last)
        assert tab.active.text() == 'Active now · no window rule matches firefox'
        assert tab.pin_link.isVisibleTo(tab) and tab.pin_link.text() == 'Pin this profile'
        tab.pin_link.click()  # The profile in use can be held as well.
        assert sent[-1] == (('pin', V2), {'profile': 'default'})
        tab.select_profile('wow')
        assert tab.active.text() == 'In use · Everyday (no rule matches firefox)'
        assert tab.pin_link.text() == 'Pin this profile'
        tab.pin_link.click()
        assert sent[-1] == (('pin', V2), {'profile': 'wow'})
        window.service.last = status('wow', 'pinned')
        window.service_status(window.service.last)
        assert tab.active.text() == 'Active now · pinned to this mouse'
        assert tab.pin_link.text() == 'Back to automatic'
        tab.pin_link.click()
        assert sent[-1] == (('pin', V2), {'profile': None})
        window.stop_button.click()
        assert sent[-1] == (('stop-actions',), {'own_request': True})
    finally:
        close(window)


def test_active_line_explains_rules_defaults_and_no_focus():
    config = config_with(everyday(), Profile('wow', 'World of Warcraft'),
                         rules=[Rule('wow', title='World of Warcraft', priority=20)])
    focus = {'address': '0x2', 'app_class': 'wow.exe', 'title': 'World of Warcraft', 'executable': ''}
    assert active_line(config, V2, 'wow', status('wow', focus=focus)).text == 'Active now · window title matches World of Warcraft'
    line = active_line(config, V2, 'default', status('wow', focus=focus))
    assert line.text == 'In use · World of Warcraft (window title matches World of Warcraft)' and line.link == 'pin'
    empty = {'address': '', 'app_class': '', 'title': '', 'executable': ''}
    assert active_line(config, V2, 'default', status(focus=empty)).text == 'Active now · no window is focused'
    off = status()
    off['devices'][V2].update(active=False, requested=False)
    assert 'isn’t controlling' in active_line(config, V2, 'default', off).text
    # A pin can be chosen, changed and removed while nothing remaps the mouse: it is saved for later.
    for status_now in (off, None):
        config.pinned.clear()
        assert [active_line(config, V2, picked, status_now).link for picked in ('default', 'wow', None)] == ['pin', 'pin', None]
        config.pinned[V2] = 'wow'
        assert [active_line(config, V2, picked, status_now).link for picked in ('default', 'wow', None)] == ['pin', 'unpin', 'unpin']


def test_profiles_map_click_jumps_to_that_mouse_editor(app, isolated, monkeypatch):
    wow = Profile('wow', 'World of Warcraft', overrides={V2: Layers(shifted={'side_2': KEY('LEFTSHIFT', '2')})})
    window, _, _ = open_window(isolated, config_with(everyday(), wow))
    opened = []
    monkeypatch.setattr(ActionDialog, 'exec', lambda dialog: opened.append(dialog.windowTitle()) or 0)
    try:
        window.show_tab('profiles')
        page = window.profiles_page
        page.selected = 'wow'
        page.refresh()
        assert page.heading.text().startswith('World of Warcraft · ')
        page.map_layer.select('hs', emit=True)
        assert page.side.labels['side_2'].value == 'Shift+2'
        page.side.picked.emit('side_2')
        assert opened == ['Side 2 · HyperShift · World of Warcraft · Naga V2']
        tab = window.mice[V2]
        assert window.pages.currentWidget() is tab and tab.profile_id() == 'wow' and tab.customize.shifted
    finally:
        close(window)


def test_macros_list_every_macro_assignment_and_edit_where_it_is_stored(app, isolated, monkeypatch):
    macro = sequence(('KEY_LEFTALT', 'KEY_H'), ('KEY_O',))
    excel = Profile('excel', 'Excel sequence', Layers(normal={'side_1': macro}),
                    {V2: Layers(normal={'side_1': KEY('A')}), V3: Layers(shifted={'side_4': macro})})
    uses = macro_uses(config_with(everyday(), excel))
    assert [(u.profile, u.model, u.control, u.shifted, u.where) for u in uses] == [
        ('excel', None, 'side_1', False, 'Naga V3 only'), ('excel', V3, 'side_4', True, 'Naga V3')]
    window, store, _ = open_window(isolated, config_with(everyday(), excel))
    replacement = sequence(('KEY_LEFTCTRL', 'KEY_C'),)
    monkeypatch.setattr(ActionDialog, 'exec', lambda dialog: dialog.finish(replacement) or dialog.result())
    try:
        page = window.macros_page
        window.show_tab('macros')
        assert page.table.rowCount() == 2
        assert page.table.item(0, 1).text() == 'Naga V3 only' and page.table.item(0, 4).text().startswith('9 steps')
        page.table.cellWidget(0, 5).click()
        assert store.read().profiles['excel'].common.normal['side_1'] == replacement
    finally:
        close(window)


def test_tray_menu_still_works_with_the_new_window(app, isolated):
    window, _, sent = open_window(isolated, config_with(everyday()))
    try:
        window.populate_tray_menu()
        titles = [a.text() for a in window.tray_menu.actions()]
        assert titles[0] == 'Open Gillete' and any(t.startswith('Naga V2 HyperSpeed') for t in titles)
        submenu = next(a.menu() for a in window.tray_menu.actions() if a.menu() and a.text().startswith('Naga V3'))
        next(a for a in submenu.actions() if a.data() == 'default').trigger()
        assert sent[-1] == (('pin', V3), {'profile': 'default'})
    finally:
        close(window)


# ---- pictures missing ---------------------------------------------------------------------

def test_without_pictures_customize_shows_the_button_list_and_a_download_button(app, isolated, monkeypatch):
    empty = isolated / 'empty'
    empty.mkdir()
    images = DeviceImages(fetch=lambda url: (_ for _ in ()).throw(OSError('offline')), override=empty, cache=empty)
    window, _, _ = open_window(isolated, config_with(everyday()), images=images)
    try:
        window.show()
        page = window.mice[V2].customize
        assert not page.center.isVisible() and page.list.isVisible() and page.missing.isVisible()
        assert page.download.text() == 'Download pictures'
        assert not window.mice[V2].list_toggle.isVisible()
        row = page.list.rows['side_1']
        assert row.text(1) == 'Ctrl+W' and row.text(2) == 'Ctrl+W'
        assert page.list.rows['side_6'].font(1).italic()
        page.download.click()
        for _ in range(200):
            QTest.qWait(5)
            if window.image_job is None:
                break
        assert window.image_job is None and 'offline' in page.missing_text.text()
        assert page.download.isEnabled()
    finally:
        close(window)


# ---- default ------------------------------------------------------------------------------

def test_layout_a_is_the_default_and_classic_stays_available(monkeypatch):
    from gillete.gui_a import LayoutAWindow
    monkeypatch.delenv('GILLETE_LAYOUT', raising=False)
    assert window_class() is LayoutAWindow
    assert window_class('a') is LayoutAWindow
    assert window_class('classic') is MainWindow
    monkeypatch.setenv('GILLETE_LAYOUT', 'classic')
    assert window_class() is MainWindow
    assert window_class('a') is LayoutAWindow
    with pytest.raises(ValueError, match='Unknown window layout: b'):
        window_class('b')


def test_blocked_mouse_save_says_how_to_reach_standalone_mappings(app):
    from PySide6.QtWidgets import QTextEdit
    from gillete.compile_onboard import CONTROL_IDS
    from gillete.gui_hardware import SavePreview
    from gillete.mouse_snapshot import Snapshot
    from gillete.bindings import Location
    records = {Location(1, c, layer): bytes((1, c, 0)) + bytes.fromhex('0202001e000000')
               for c in CONTROL_IDS[V2].values() for layer in (0, 1)}
    snapshot = Snapshot(0xB4, V2, 'test', 1, (1,), 1, set(CONTROL_IDS[V2].values()), records, {})
    # A Linux macro cannot be stored on the mouse, so the save is blocked.
    profile = Profile('p', 'P', Layers(normal={'side_12': sequence(('KEY_LEFTCTRL', 'KEY_K'), ('KEY_M',))}))
    preview = SavePreview(snapshot, profile, None)
    try:
        assert not preview.save_button.isEnabled()
        message = present(preview.findChild(QTextEdit)).toPlainText()
        assert message.startswith('Save blocked') and 'Standalone mappings' in message
        assert 'Mouse memory' in message and 'Edit standalone mappings' in message
    finally:
        shiboken6.delete(preview)


def test_cli_passes_the_layout_switch_to_the_gui(monkeypatch, tmp_path):
    from gillete import cli, gui_app
    calls = []
    monkeypatch.setattr(gui_app, 'start', lambda store, **kwargs: calls.append(kwargs) or 0)
    assert cli.main(['--config', str(tmp_path / 'p.json'), 'gui', '--layout', 'a']) == 0
    assert cli.main(['--config', str(tmp_path / 'p.json'), 'gui']) == 0
    assert calls[0]['layout'] == 'a' and calls[1]['layout'] is None
    assert not any(call['background'] or call['start_service'] for call in calls)


@pytest.mark.parametrize('allow', [False, True])
def test_layout_a_import_saves_imported_input_actions_disabled_unless_enabled(app, isolated, monkeypatch, allow):
    from PySide6.QtWidgets import QFileDialog
    from gillete.gui_profile_transfer import ImportPreview
    from gillete.profile_transfer import write_export
    from gui_helpers import NINE, risky_document
    window, store, sent = open_window(isolated, config_with(everyday()))
    warnings = []
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warnings.append(args[2]))
    try:
        path = isolated / 'risky.json'
        document = risky_document()
        write_export(path, document)
        monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *args: (str(path), 'JSON'))
        def review(dialog):
            assert not dialog.allow_actions.isChecked() and dialog.actions_table.rowCount() == 9
            dialog.allow_actions.setChecked(allow)
            assert ('as they are' in dialog.actions_caption.text()) is allow
            return dialog.DialogCode.Accepted
        monkeypatch.setattr(ImportPreview, 'exec', review)
        window.profiles_page.import_profile()
        saved = store.read()
        imported = next(p for p in saved.profiles.values() if p.name == 'Risky')
        original = Profile.parse(document['profiles'][0])
        def listed(profile):
            return [profile.common.normal[c] for c in NINE[:8]] + [profile.overrides[V3].normal['side_8']]
        assert listed(imported) == (listed(original) if allow else [Action('disabled')] * 9)
        assert saved.profiles['default'].json() == everyday().json()
        assert not warnings and not sent
    finally:
        close(window)


def test_customize_follows_the_profile_the_service_switches_to(app, isolated):
    wow = Profile('wow', 'World of Warcraft', Layers(normal={'side_1': KEY('F12')}))
    window, _, _ = open_window(isolated, config_with(everyday(), wow))
    try:
        tab = window.mice[V2]
        window.service.last = status('default')
        window.service_status(window.service.last)
        assert tab.profile_id() == 'default' and tab.customize.stage.labels['side_1'].value == 'Ctrl+W'
        window.service.last = status('wow')
        window.service_status(window.service.last)
        assert tab.picker.currentText() == 'World of Warcraft'
        assert tab.customize.stage.labels['side_1'].value == 'F12'
        assert tab.customize.list.rows['side_1'].text(1) == 'F12'
    finally:
        close(window)


def idle(state=None, **changes):
    """A status where neither mouse has a session."""
    state = state or status()
    for device in state['devices'].values():
        device.update(active=False, requested=False, profile=None, **changes)
    return state


def test_configuration_and_device_errors_show_on_the_mouse_tabs(app, isolated):
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        state = idle()
        state['configuration_error'] = 'Invalid configuration fields'
        window.service.last = state
        window.service_status(state)
        for model in MODELS:
            tab = window.mice[model]
            assert tab.banner_wrap.isVisibleTo(tab) and 'Invalid configuration fields' in tab.banner_text.text()
            assert tab.banner.property('error') is True and tab.owner.text() != 'Gillete'
        assert 'error' in window.service_label.text()
        state = status()
        state['devices'][V2].update(active=False, requested=True, profile=None, retry_in_ms=3000,
                                    error='Another application owns a mouse interface; suspend its remapping first')
        window.service.last = state
        window.service_status(state)
        tab = window.mice[V2]
        assert 'Not working: Another application owns a mouse interface' in tab.banner_text.text()
        assert 'retrying in 3 s' in tab.banner_text.text() and tab.banner.property('error') is True
        assert tab.owner.text().startswith('Not Gillete') and 'Not working' in tab.active.text()
        assert window.mice[V3].owner.text() == 'Gillete'
        assert window.service_label.text() == 'Service running · Naga V2 error · Naga V3 on'
    finally:
        close(window)


def tray_title(window, model):
    window.populate_tray_menu()
    prefix = {V2: 'Naga V2', V3: 'Naga V3'}[model]
    return next(a.text() for a in window.tray_menu.actions() if a.menu() and a.text().startswith(prefix))


def test_tray_title_says_when_a_pinned_mouse_is_not_being_remapped(app, isolated):
    config = config_with(everyday())
    config.pinned[V2] = 'default'
    window, _, _ = open_window(isolated, config)
    try:
        window.service.last = idle()
        assert 'Pinned: Everyday' in tray_title(window, V2) and '(inactive)' in tray_title(window, V2)
        failing = status()
        failing['devices'][V2].update(active=False, requested=True, error='Device timeout')
        window.service.last = failing
        assert tray_title(window, V2).endswith('(error)')
        window.service.last = status()
        assert tray_title(window, V2) == 'Naga V2 HyperSpeed — Pinned: Everyday'
    finally:
        close(window)


def test_connection_line_follows_discovery_while_a_mouse_has_no_session(app, isolated, monkeypatch):
    import time
    from gillete.devices import Device
    found, calls = [], []

    def discover():
        calls.append(1)
        return list(found)
    monkeypatch.setattr(gui_diagnostics, 'discover', discover)
    window, _, _ = open_window(isolated, config_with(everyday()))
    assert window.discovery_timer.interval() == 10_000 and window.discovery_timer.isActive()
    window.discovery_timer.stop()  # Only the test makes it tick from here on.
    assert wait_for(lambda: window.discovery_job is None)

    def refresh(devices):
        found[:] = devices
        before = len(calls)
        window.discovery_timer.timeout.emit()
        window.discovery_timer.timeout.emit()  # Coalesced into the running refresh.
        deadline = time.monotonic() + 15
        while window.discovery_job is not None and time.monotonic() < deadline:
            QTest.qWait(5)
        return len(calls) - before

    cable = Device(V2, 'Test mouse', 'USB wired', 0xB5, '/test/usb1/1-2', '')
    receiver = Device(V2, 'Test mouse', '2.4 GHz', 0xB4, '/test/usb1/1-3', '')
    try:
        tab = window.mice[V2]
        window.service.last = idle()
        window.service_status(window.service.last)
        assert refresh([cable]) == 1 and tab.connection.text() == 'USB-C cable'
        assert refresh([]) == 1 and tab.connection.text() == 'Not connected'
        assert refresh([cable]) == 1 and tab.connection.text() == 'USB-C cable'
        assert refresh([receiver]) == 1 and tab.connection.text() == '2.4 GHz receiver'
        # A session's route wins over discovery for that mouse only.
        state = idle()
        state['devices'][V3].update(active=True, requested=True, profile='default',
                                    transport={'product': 0xE8, 'usb_path': '/test/usb1/1-4', 'transport': '2.4 GHz'})
        window.service.last = state
        window.service_status(state)
        assert refresh([Device(V3, 'Test mouse', 'USB wired', 0xE7, '/test/usb1/1-5', '')]) == 1
        assert window.mice[V3].connection.text() == '2.4 GHz receiver' and tab.connection.text() == 'Not connected'
        # With a route for every mouse, discovery is not run at all.
        state['devices'][V2].update(active=True, requested=True, profile='default',
                                    transport={'product': 0xB5, 'usb_path': '/test/usb1/1-2', 'transport': 'USB wired'})
        window.service_status(state)
        assert refresh([]) == 0 and tab.connection.text() == 'USB-C cable'
    finally:
        close(window)


def fake_mice(*models):
    from gillete.devices import Device
    return [Device(model, 'Test ' + model, '2.4 GHz', 0xB4 if model == V2 else 0xE8, '/test/' + model, '')
            for model in models]


def wait_idle(panel):
    import time
    deadline = time.monotonic() + 15
    while panel.job is not None and time.monotonic() < deadline:
        QTest.qWait(5)
    assert panel.job is None


def test_mouse_pages_for_an_unconnected_mouse_are_disabled(app, isolated, monkeypatch):
    monkeypatch.setattr(gui_hardware, 'discover', lambda: fake_mice(V2))
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        window.show_tab(V2)
        window.mice[V2].show_sub('perf')
        assert window.hardware.isEnabled() and window.hardware.devices.currentData().model == V2
        window.show_tab(V3)
        window.mice[V3].show_sub('perf')
        assert not window.hardware.isEnabled()
        assert window.hardware.status.text() == 'Connect the Naga V3 Pro to read or change its settings.'
        window.mice[V3].show_sub('mem')
        assert not window.hardware.isEnabled()
    finally:
        close(window)


def test_a_read_finishing_after_a_tab_switch_never_lands_on_the_other_mouse(app, isolated, monkeypatch):
    import threading
    from mouse_helpers import snapshot
    monkeypatch.setattr(gui_hardware, 'discover', lambda: fake_mice(V2, V3))
    release, reads = threading.Event(), []

    def inspect(device, bank):
        reads.append(device.model)
        assert release.wait(15)
        return snapshot(device.model)
    monkeypatch.setattr(gui_hardware.hardware, 'inspect', inspect)
    window, _, _ = open_window(isolated, config_with(everyday()))
    panel = window.hardware
    try:
        window.show_tab(V2)
        window.mice[V2].show_sub('perf')
        panel.read_mouse()
        assert panel.busy
        window.show_tab(V3)
        window.mice[V3].show_sub('perf')
        assert panel.bound_model == V3 and panel.devices.currentData().model == V2  # Applied when the read ends.
        release.set()
        wait_idle(panel)
        assert reads == [V2] and panel.snapshot is None and window.stored(V2) is None
        assert panel.devices.currentData().model == V3 and panel.isEnabled()
        assert not panel.settings_button.isEnabled() and not panel.preview.isEnabled()
        assert panel.status.text() == 'Read the Naga V3 Pro first.'
        panel.read_mouse()
        wait_idle(panel)
        assert reads == [V2, V3] and panel.snapshot.model == V3 and panel.settings_button.isEnabled()
    finally:
        release.set()
        close(window)


def test_reads_and_writes_for_another_mouse_than_the_page_are_refused(app, isolated, monkeypatch):
    from PySide6.QtWidgets import QFileDialog
    from gillete.gui_settings import SettingsDialog
    from mouse_helpers import snapshot
    monkeypatch.setattr(gui_hardware, 'discover', lambda: fake_mice(V2, V3))
    for module, name in ((gui_hardware.hardware, 'inspect'), (gui_hardware.hardware, 'apply'),
                         (gui_hardware.hardware, 'apply_settings'), (gui_hardware.recovery, 'restore')):
        monkeypatch.setattr(module, name, lambda *a, **k: pytest.fail('reached the mouse'))
    monkeypatch.setattr(SettingsDialog, 'exec', lambda dialog: pytest.fail('opened the settings editor'))
    monkeypatch.setattr(QFileDialog, 'getOpenFileName', lambda *a: pytest.fail('asked for a journal'))
    window, _, _ = open_window(isolated, config_with(everyday()))
    panel = window.hardware
    try:
        window.show_tab(V3)
        window.mice[V3].show_sub('perf')
        panel.devices.setCurrentIndex(next(i for i in range(panel.devices.count())
                                           if panel.devices.itemData(i).model == V2))
        panel.snapshot = snapshot(V2)
        for request in (panel.edit_settings, panel.save_mouse, panel.restore_mouse, panel.read_mouse):
            request()
            assert panel.job is None and 'This page is for the Naga V3 Pro' in panel.status.text()
    finally:
        close(window)


def test_settings_editor_title_names_the_mouse(app):
    from gillete.gui_settings import SettingsDialog
    from mouse_helpers import snapshot
    dialog = SettingsDialog(snapshot(V3))
    try:
        assert dialog.windowTitle() == 'Naga V3 Pro DPI and polling rate'
    finally:
        shiboken6.delete(dialog)


def real_service(window, monkeypatch, request):
    """Undo open_window's recorders and answer service requests with a fake."""
    from gillete import gui_service
    del window.service.send
    del window.service.stop_actions
    monkeypatch.setattr(gui_service, 'request', request)


def test_a_refused_enable_request_shows_its_error_in_the_window(app, isolated, monkeypatch):
    from gillete.service import DesktopNotReady

    async def request(command, **kwargs):
        raise DesktopNotReady('Desktop monitoring changed while enabling the mouse; try again when ready')
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        real_service(window, monkeypatch, request)
        window.service.last = idle()
        window.service_status(window.service.last)
        window.mice[V2].take_over.click()
        assert wait_for(lambda: window.service.job is None)
        assert window.toast.isVisibleTo(window)
        assert window.toast.message.text() == ('Taking over the mouse failed: Desktop monitoring changed while '
                                               'enabling the mouse; try again when ready')
    finally:
        close(window)


def test_starting_the_service_runs_systemctl_off_the_window_thread_and_reports_failure(app, isolated, monkeypatch):
    import threading
    from gillete import gui_service
    threads = []

    async def request(command, **kwargs):
        raise FileNotFoundError('no control socket')

    def start(path):
        threads.append(threading.current_thread())
        raise RuntimeError('Could not start gillete.service (systemctl exit status 1).')
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        real_service(window, monkeypatch, request)
        monkeypatch.setattr(gui_service, 'start_service_process', start)
        window.service.start_service()
        assert wait_for(lambda: window.service.job is None)
        assert threads and threads[0] is not threading.main_thread()
        assert window.toast.message.text() == ('Starting the service failed: '
                                               'Could not start gillete.service (systemctl exit status 1).')
    finally:
        close(window)


def test_stop_all_is_sent_at_once_while_another_request_waits(app, isolated, monkeypatch):
    import threading
    release, calls = threading.Event(), []

    async def request(command, **kwargs):
        calls.append(command)
        if command == 'enable':
            assert release.wait(15)
        return status()
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        real_service(window, monkeypatch, request)
        window.service.last = status()
        window.service_status(window.service.last)
        window.service.send('enable', V2)
        assert wait_for(lambda: calls == ['enable'])
        window.stop_button.click()
        assert wait_for(lambda: window.toast.message.text() == 'Stopped every running action')
        assert calls == ['enable', 'stop-actions'] and window.service.job is not None
        release.set()
        assert wait_for(lambda: window.service.job is None and not window.service.stop_jobs)
    finally:
        release.set()
        close(window)


def test_stop_all_with_a_failing_reply_shows_the_error_not_success(app, isolated, monkeypatch):
    async def request(command, **kwargs):
        raise RuntimeError('Could not release a held key')
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        real_service(window, monkeypatch, request)
        window.service.last = status()
        window.service_status(window.service.last)
        window.stop_button.click()
        assert wait_for(lambda: not window.service.stop_jobs)
        assert window.toast.message.text() == 'Stop all failed: Could not release a held key'
    finally:
        close(window)


def shown(window):
    window.show()
    window.activateWindow()
    assert QTest.qWaitForWindowActive(window)
    return window


def test_the_small_pictures_say_what_they_are_and_where_the_list_is(app, isolated):
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        page = window.profiles_page
        assert [stage.accessibleName() for stage in (page.side, page.top)] == \
            ['Picture of the mouse, side view', 'Picture of the mouse, top view']
        assert 'Edit buttons shows the same as a list' in page.side.accessibleDescription()
        assert [button.text() for button in page.findChildren(QPushButton) if button.text() == 'Edit buttons']
    finally:
        close(window)


def test_alt_l_opens_the_shown_tabs_button_list_and_enter_edits_a_button(app, isolated, monkeypatch):
    opened = []

    def answer(dialog):
        opened.append(dialog.windowTitle())
        return dialog.DialogCode.Rejected
    monkeypatch.setattr(ActionDialog, 'exec', answer)
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        shown(window)
        for model, other in ((V2, V3), (V3, V2)):
            window.show_tab(model)
            tab = window.mice[model]
            assert window.images.available(model) and not tab.customize.list.isVisible()
            assert tab.customize.stage.accessibleDescription() == 'Mouse picture; press Alt+L for the button list'
            assert tab.list_toggle.focusPolicy() & Qt.FocusPolicy.TabFocus
            tab.list_toggle.setFocus()
            QTest.keyClick(tab.list_toggle, Qt.Key.Key_L, Qt.KeyboardModifier.AltModifier)
            listing = tab.customize.list
            assert listing.isVisible() and listing.hasFocus()
            assert not window.mice[other].customize.list.hasFocus()
            listing.setCurrentItem(listing.rows['side_2'])
            for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                QTest.keyClick(listing, key)
                assert opened.pop().startswith('Side 2 · Standard · Everyday · ' + {V2: 'Naga V2', V3: 'Naga V3'}[model])
                assert listing.current_control() == 'side_2'
    finally:
        close(window)


@pytest.mark.parametrize('view', ['side', 'top'])
@pytest.mark.parametrize('model', MODELS)
def test_a_click_on_the_picture_edits_that_button_and_a_right_click_opens_its_menu(app, isolated, monkeypatch, model, view):
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        edited = []
        monkeypatch.setattr(window, 'edit_control', lambda *args, **_: edited.append(args))
        monkeypatch.setattr('gillete.gui_a_mouse.ask_menu', lambda menu, _position: menu.actions()[1].trigger())
        shown(window)
        window.show_tab(model)
        page = window.mice[model].customize
        page.set_view(view)
        QApplication.processEvents()
        stage = page.stage
        assert len([item for item in stage.items.values() if not item.fixed]) >= 5
        for control, item in stage.items.items():
            for place in (item.rect, item.hot):
                centre = QRectF(*place).center()
                hit = control if place == item.rect else stage.item_at(centre)  # A label can lie over another button.
                QTest.mouseClick(stage, Qt.MouseButton.LeftButton, pos=centre.toPoint())
                QTest.mouseClick(stage, Qt.MouseButton.RightButton, pos=centre.toPoint())
                assert edited == ([] if stage.items[hit].fixed else [(model, hit, False, 'default'), (model, hit, True, 'default')])
                edited.clear()
        QTest.mouseClick(stage, Qt.MouseButton.LeftButton, pos=QPoint(2, 2))  # Beside every button.
        assert edited == []
    finally:
        close(window)


def test_menu_key_and_shift_f10_on_a_list_row_open_its_menu(app, isolated):
    from PySide6.QtCore import QTimer
    menus = []

    def read_and_close_menu():
        menu = QApplication.activePopupWidget()
        if menu is None:
            QTimer.singleShot(10, read_and_close_menu)
            return
        menus.append([action.text() for action in menu.actions()])
        menu.close()
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        shown(window)
        tab = window.mice[V2]
        tab.show_button_list()
        listing = tab.customize.list
        listing.setCurrentItem(listing.rows['side_4'])
        for key, modifier in ((Qt.Key.Key_Menu, Qt.KeyboardModifier.NoModifier),
                              (Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)):
            QTimer.singleShot(0, read_and_close_menu)
            QTest.keyClick(listing, key, modifier)
            assert 'Copy to Naga V3 Pro' in menus.pop()
    finally:
        close(window)


def test_the_edited_row_stays_current_after_the_list_is_rebuilt(app, isolated, monkeypatch):
    new = KEY('F7')

    def answer(dialog):
        dialog.finish(new)
        return dialog.result()
    monkeypatch.setattr(ActionDialog, 'exec', answer)
    window, store, _ = open_window(isolated, config_with(everyday()))
    try:
        shown(window)
        tab = window.mice[V2]
        tab.show_button_list()
        listing = tab.customize.list
        listing.setCurrentItem(listing.rows['side_3'])
        QTest.keyClick(listing, Qt.Key.Key_Return)
        assert store.read().profiles['default'].overrides[V2].normal['side_3'] == new
        assert listing.current_control() == 'side_3' and listing.rows['side_3'].text(1) == 'F7'
    finally:
        close(window)


def test_only_a_mouse_s_own_override_can_be_removed(app, isolated, monkeypatch):
    profile = everyday()
    profile.common.normal['side_5'] = KEY('F5')  # Shared by both mice.
    window, _, _ = open_window(isolated, config_with(profile))
    offered = []

    class Menu(QMenu):
        pass
    monkeypatch.setattr(Menu, 'exec', lambda menu, _position: offered.append(
        [action.text() for action in menu.actions() if 'Remove' in action.text()]))
    monkeypatch.setattr(gui_a_mouse, 'QMenu', Menu)
    try:
        page = window.mice[V2].customize
        page.context_menu('side_5', QPoint())
        page.context_menu('side_1', QPoint())
        assert offered == [[], ['Remove Standard override']]
        assert not window.reset_override(V2, 'side_5', False, 'default') and window.toast.isHidden()
        assert window.reset_override(V2, 'side_1', False, 'default')
    finally:
        close(window)


def luminance(colour):
    def linear(value):
        value /= 255
        return value / 12.92 if value <= .03928 else ((value + .055) / 1.055) ** 2.4
    return .2126 * linear(colour.red()) + .7152 * linear(colour.green()) + .0722 * linear(colour.blue())


def test_the_focus_ring_stands_out_on_every_kind_of_control(app, isolated):
    from PySide6.QtWidgets import QComboBox, QLineEdit, QPlainTextEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget
    from gillete.gui_a_parts import push
    from gillete.gui_a_style import palette, sheet
    host = QWidget()
    host.setPalette(palette())
    host.setStyleSheet(sheet())
    layout = QVBoxLayout(host)
    controls = {'plain': QPushButton('Text'), 'small': push('Text', small=True), 'primary': push('Text', primary=True),
                'small primary': push('Text', primary=True, small=True), 'link': push('Text', link=True),
                'list': QComboBox(), 'line': QLineEdit(), 'text': QPlainTextEdit(), 'number': QSpinBox()}
    controls['text'].setCursorWidth(0)
    elsewhere = QPushButton('Elsewhere')
    for control in (elsewhere, *controls.values()):
        layout.addWidget(control)
    try:
        shown(host)
        for name, control in controls.items():
            elsewhere.setFocus()
            app.processEvents()
            plain, size = control.grab().toImage(), control.sizeHint()
            control.setFocus(Qt.FocusReason.TabFocusReason)
            app.processEvents()
            ring = control.grab().toImage()
            changed = 0
            for x in range(8, plain.width() - 8):  # The top edge, clear of the corners.
                for y in range(5):
                    dark, light = sorted((luminance(plain.pixelColor(x, y)), luminance(ring.pixelColor(x, y))))
                    changed += (light + .05) / (dark + .05) >= 3
            assert changed >= plain.width() - 16, (name, changed, plain.width())
            assert control.sizeHint() == size, name  # The ring takes its room from the padding.
    finally:
        host.close()
        host.deleteLater()


def test_text_grows_with_the_application_font(app, isolated):
    usual = app.font()
    heights = []
    try:
        for points in (usual.pointSizeF(), 2 * usual.pointSizeF()):
            larger = QFont(usual)
            larger.setPointSizeF(points)
            app.setFont(larger)
            window, _, _ = open_window(isolated / str(int(points)), config_with(everyday()))
            page = window.mice[V2].customize
            page.legend.ensurePolished()
            window.profiles_page.save_button.ensurePolished()
            heights.append((page.legend.fontMetrics().height(), window.profiles_page.save_button.fontMetrics().height(),
                            page.stage.font_px(14).pixelSize(), page.options('side').lh))
            close(window)
        # Twice the size, less what a font loses by rounding its heights to whole pixels.
        assert all(large >= 1.7 * small for small, large in zip(*heights, strict=True)), heights
    finally:
        app.setFont(usual)


def test_a_short_window_scrolls_the_picture_instead_of_cutting_its_labels(app, isolated):
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        shown(window)
        window.show_tab(V2)
        page = window.mice[V2].customize
        window.resize(1000, 519)
        for _ in range(4):
            app.processEvents()
        bar = page.center.verticalScrollBar()
        assert bar.maximum() > 0 and page.stage.width() <= page.center.viewport().width()
        seen = set()
        for position in (0, bar.maximum()):
            bar.setValue(position)
            app.processEvents()
            visible = QRectF(page.stage.visibleRegion().boundingRect())
            seen |= {item.control for item in page.stage.stage.items if item.rect and visible.contains(QRectF(*item.rect))}
        assert seen == {item.control for item in page.stage.stage.items if item.rect}
        window.resize(1280, 800)
        for _ in range(4):
            app.processEvents()
        assert bar.maximum() == 0
    finally:
        close(window)


def test_focused_buttons_look_different(app, isolated):
    from PySide6.QtWidgets import QPushButton
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        shown(window)
        window.show_tab('profiles')
        buttons = {b.text(): b for b in window.profiles_page.findChildren(QPushButton)}
        window.profiles_page.add_rule(Rule('default', app_class='Editor'))  # Enable Save rules for the focus test.
        window.show_tab(V2)
        tab = window.mice[V2]
        cases = {'link': buttons['+ New profile'], 'primary': buttons['Save rules'],
                 'checked tab': window.tabs.buttons[V2], 'unchecked tab': window.tabs.buttons['profiles'],
                 'segment': tab.customize.layer.buttons['std']}
        window.show_tab('profiles')
        for name, button in cases.items():
            if name == 'segment':
                window.show_tab(V2)
            assert button.isVisible(), name
            window.stop_button.setEnabled(True)
            window.stop_button.setFocus()
            app.processEvents()
            plain = button.grab().toImage()
            button.setFocus(Qt.FocusReason.TabFocusReason)
            app.processEvents()
            assert button.hasFocus(), name
            assert button.grab().toImage() != plain, name
        tab.show_button_list()
        listing = tab.customize.list
        window.stop_button.setFocus()
        app.processEvents()
        plain = listing.grab().toImage()
        listing.setFocus()
        app.processEvents()
        assert listing.grab().toImage() != plain
    finally:
        window.profiles_page.rules.load([])
        close(window)


def test_service_updates_mark_profiles_in_use_without_rebuilding_the_page(app, isolated):
    profiles = [everyday(), *(Profile(f'p{i}', f'Profile {i:02}') for i in range(40))]
    window, _, _ = open_window(isolated, config_with(*profiles))
    try:
        shown(window)
        window.show_tab('profiles')
        page = window.profiles_page
        bar = page.list.verticalScrollBar()
        assert wait_for(lambda: bar.maximum() > 0)
        bar.setValue(bar.maximum() // 2)
        position, first = bar.value(), page.list.item(0)
        combo = page.defaults[V2]
        combo.showPopup()
        assert combo.view().isVisible()
        window.service.last = status('p3')
        window.service_status(window.service.last)
        assert bar.value() == position and page.list.item(0) is first
        assert combo.view().isVisible()
        marked = page.list.item(4)
        assert marked.text() == 'Profile 03    ● V2 ● V3' and 'Naga V2 HyperSpeed' in marked.toolTip()
        window.service.last = status('default')
        window.service_status(window.service.last)
        assert marked.text() == 'Profile 03' and marked.toolTip() == ''
        assert page.list.item(0).text().endswith('● V2 ● V3') and bar.value() == position
        combo.hidePopup()
    finally:
        close(window)


def quit_recorder(monkeypatch):
    from gillete import gui_tray
    quits = []
    monkeypatch.setattr(gui_tray, 'QApplication', SimpleNamespace(
        activeModalWidget=lambda: None, instance=lambda: SimpleNamespace(quit=lambda: quits.append(1))))
    return quits


def answer_rule_question(monkeypatch, button):
    asked = []

    def question(parent, title, *args):
        asked.append(title)
        return button
    monkeypatch.setattr(QMessageBox, 'question', question)
    return asked


@pytest.mark.parametrize('draft', ['changed', 'invalid'])
def test_quitting_with_unsaved_rule_edits_asks_first(app, isolated, monkeypatch, draft):
    rules = [Rule('default', app_class='firefox')]
    window, store, _ = open_window(isolated, config_with(everyday(), rules=rules))
    quits = quit_recorder(monkeypatch)
    try:
        page = window.profiles_page
        asked = answer_rule_question(monkeypatch, QMessageBox.StandardButton.Cancel)
        window.request_quit()
        assert asked == [] and quits == [1] and not page.unsaved.isVisibleTo(page)
        quits.clear()
        if draft == 'changed':
            page.rules.item(0, 1).setText('code')
        else:
            page.add_rule()  # A blank rule cannot be saved as it is.
        assert page.rules.dirty() and page.unsaved.isVisibleTo(page)
        window.request_quit()
        assert asked == ['Save rule changes?'] and quits == []
        asked = answer_rule_question(monkeypatch, QMessageBox.StandardButton.Discard)
        window.request_quit()
        assert asked == ['Save rule changes?'] and quits == [1]
        quits.clear()
        asked = answer_rule_question(monkeypatch, QMessageBox.StandardButton.Save)
        warnings = []
        monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warnings.append(args[2]))
        window.request_quit()
        if draft == 'changed':
            assert quits == [1] and store.read().rules == [Rule('default', app_class='code')]
            assert not page.rules.dirty()
        else:
            assert quits == [] and warnings and store.read().rules == rules  # A failed save cancels the quit.
    finally:
        close(window)


@pytest.mark.parametrize('tray', [True, False])
def test_closing_while_a_mouse_is_being_changed_only_hides_or_waits(app, isolated, monkeypatch, tray):
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        told, quits = [], []
        monkeypatch.setattr(QMessageBox, 'information', lambda _parent, title, *_: told.append(title))
        monkeypatch.setattr(QApplication, 'quit', lambda *_: quits.append(True))
        window.tray = SimpleNamespace(isVisible=lambda: tray, hide=lambda: None)
        shown(window)
        window.hardware.job = SimpleNamespace(deleteLater=lambda: None)
        window.close()
        assert window.isVisible() is not tray and told == ([] if tray else ['Mouse operation in progress']) and not quits
        window.hardware.job = None
        window.close()
        assert not window.isVisible() and bool(quits) is not tray
    finally:
        window.tray = None
        close(window)


def test_closing_without_a_tray_asks_about_unsaved_rule_edits(app, isolated, monkeypatch):
    window, _, _ = open_window(isolated, config_with(everyday(), rules=[Rule('default', app_class='firefox')]))
    try:
        shown(window)
        if window.tray is not None:
            window.tray.hide()  # As on a desktop without a system tray.
        window.profiles_page.rules.item(0, 1).setText('code')
        asked = answer_rule_question(monkeypatch, QMessageBox.StandardButton.Cancel)
        window.close()
        assert asked == ['Save rule changes?'] and window.isVisible()
        asked = answer_rule_question(monkeypatch, QMessageBox.StandardButton.Discard)
        window.close()
        assert asked == ['Save rule changes?'] and not window.isVisible()
    finally:
        close(window)


def save_elsewhere(store, change):
    """Change the profile file as another editor or the tray would."""
    config = store.read()
    change(config)
    store.save(config, expected_revision=config.revision)


def answer_edits(monkeypatch, *actions):
    """Answer the button editor. Returns what each dialog said when the edit was not saved."""
    answers, errors = iter(actions), []

    def answer(dialog):
        dialog.finish(next(answers))
        errors.append(dialog.error.text())
        return dialog.result()
    monkeypatch.setattr(ActionDialog, 'exec', answer)
    return errors


def test_an_edit_whose_profile_was_removed_while_the_editor_was_open_is_not_saved(app, isolated, monkeypatch):
    gaming = Profile('gaming', 'Gaming')
    window, store, _ = open_window(isolated, config_with(everyday(), gaming))

    def answer(dialog):
        # Another editor deletes the profile, and this window reloads, while the dialog is open.
        save_elsewhere(store, lambda c: c.profiles.pop('gaming'))
        window.reload_from_disk()
        dialog.finish(KEY('A'))
        assert dialog.error.text() == 'That profile was removed outside the editor; the change was not saved.'
        return dialog.result()
    monkeypatch.setattr(ActionDialog, 'exec', answer)
    try:
        assert window.edit_control(V2, 'side_1', False, 'gaming') is False
        assert 'gaming' not in store.read().profiles and window.config == store.read()
    finally:
        close(window)


def test_undo_reverts_the_binding_but_keeps_a_later_rename(app, isolated, monkeypatch):
    from PySide6.QtWidgets import QInputDialog
    window, store, _ = open_window(isolated, config_with(everyday()))
    answer_edits(monkeypatch, KEY('A'))
    monkeypatch.setattr(QInputDialog, 'getText', lambda *args, **kwargs: ('Renamed', True))
    try:
        assert window.edit_control(V2, 'side_1', False, 'default')
        window.profiles_page.rename()
        assert store.read().profiles['default'].name == 'Renamed'
        says = window.toast.message.text()
        window.undo()
        saved = store.read().profiles['default']
        assert says == 'Renamed to “Renamed”' and saved.name == 'Renamed'
        assert saved.resolve(V2, 'side_1') == KEY('LEFTCTRL', 'W')
    finally:
        close(window)


def test_edits_after_an_outside_save_to_another_button_keep_it_and_undo_keeps_it(app, isolated, monkeypatch):
    window, store, _ = open_window(isolated, config_with(everyday()))
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: pytest.fail('warned: ' + args[2]))
    answer_edits(monkeypatch, KEY('A'), KEY('B'), KEY('C'))
    try:
        save_elsewhere(store, lambda c: set_override(c.profiles['default'], V2, 'side_2', False, KEY('F10')))
        assert window.edit_control(V2, 'side_1', False, 'default') is True
        assert window.edit_control(V2, 'side_6', False, 'default') is True
        normal = store.read().profiles['default'].overrides[V2].normal
        assert (normal['side_1'], normal['side_2'], normal['side_6']) == (KEY('A'), KEY('F10'), KEY('B'))
        window.undo()
        normal = store.read().profiles['default'].overrides[V2].normal
        assert (normal['side_1'], normal['side_2']) == (KEY('A'), KEY('F10')) and 'side_6' not in normal
        # Undo of an edit made again on the saved profiles keeps what was saved elsewhere.
        save_elsewhere(store, lambda c: set_override(c.profiles['default'], V2, 'wheel_tilt_left', True, KEY('END')))
        assert window.edit_control(V2, 'side_1', False, 'default') is True
        assert store.read().profiles['default'].overrides[V2].normal['side_1'] == KEY('C')
        window.undo()
        layers = store.read().profiles['default'].overrides[V2]
        assert layers.normal['side_1'] == KEY('A') and layers.shifted['wheel_tilt_left'] == KEY('END')
        assert window.config == store.read()
    finally:
        close(window)


def test_an_edit_of_a_button_changed_elsewhere_reloads_and_shows_the_saved_value(app, isolated, monkeypatch):
    window, store, _ = open_window(isolated, config_with(everyday()))
    errors = answer_edits(monkeypatch, KEY('A'))
    try:
        save_elsewhere(store, lambda c: set_override(c.profiles['default'], V2, 'side_1', False, KEY('F10')))
        assert window.edit_control(V2, 'side_1', False, 'default') is False
        assert store.read().profiles['default'].overrides[V2].normal['side_1'] == KEY('F10')
        assert window.config == store.read() and window.undo_state is None
        assert window.mice[V2].customize.list.rows['side_1'].text(1) == 'F10'
        assert errors == ['Profiles changed elsewhere and were reloaded; make the change again if you still want it.']
    finally:
        close(window)


def test_an_edit_of_a_profile_deleted_elsewhere_reloads_without_it(app, isolated, monkeypatch):
    window, store, _ = open_window(isolated, config_with(everyday(), Profile('games', 'Games')))
    errors = answer_edits(monkeypatch, KEY('A'))
    try:
        window.mice[V2].select_profile('games')
        save_elsewhere(store, lambda c: c.profiles.pop('games'))
        assert window.edit_control(V2, 'side_1', False, 'games') is False
        assert 'games' not in store.read().profiles and 'games' not in window.config.profiles
        assert window.mice[V2].picker.findData('games') == -1 and window.mice[V2].profile_id() == 'default'
        assert [window.profiles_page.list.item(row).data(Qt.ItemDataRole.UserRole)
                for row in range(window.profiles_page.list.count())] == ['default']
        assert errors == ['That profile was removed outside the editor; the change was not saved.']
    finally:
        close(window)


def test_copy_to_the_other_mouse_after_an_outside_save_reloads_and_says_so(app, isolated):
    window, store, _ = open_window(isolated, config_with(everyday()))
    try:
        save_elsewhere(store, lambda c: set_override(c.profiles['default'], V2, 'side_2', False, KEY('F10')))
        assert window.copy_control(V2, 'side_1', 'default') is False
        saved = store.read()
        assert 'side_1' not in saved.profiles['default'].overrides[V3].normal  # Not replayed.
        assert saved.profiles['default'].overrides[V2].normal['side_2'] == KEY('F10')
        assert window.config == saved and 'reloaded' in window.toast.message.text()
        assert window.copy_control(V2, 'side_1', 'default') is True  # Now that the change was shown.
    finally:
        close(window)


@pytest.mark.parametrize('button', ['Use saved', 'Replace'])
def test_saving_a_rule_draft_after_an_outside_rule_edit_asks_which_rules_to_keep(app, isolated, monkeypatch, button):
    rules = [Rule('default', app_class='firefox')]
    window, store, _ = open_window(isolated, config_with(everyday(), rules=rules))
    warnings = []
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warnings.append(args[2]))
    asked = answer_rules_question(monkeypatch, button)
    page = window.profiles_page
    outside = [Rule('default', app_class='firefox'), Rule('default', app_class='steam')]
    try:
        save_elsewhere(store, lambda c: setattr(c, 'rules', list(outside)))
        page.rules.item(0, 1).setText('code')
        save = next(b for b in page.findChildren(QPushButton) if b.text() == 'Save rules')
        revision = store.read().revision
        save.click()
        assert asked == ['The saved rules changed. Replace them with your draft, or use the saved rules?']
        saved = store.read()
        if button == 'Use saved':
            assert saved.rules == outside and saved.revision == revision
            assert page.rules.rules() == outside
        else:
            assert saved.rules == [Rule('default', app_class='code')] and saved.revision == revision + 1
            assert page.rules.rules() == saved.rules
        assert window.config == saved and not page.rules.dirty() and not warnings
    finally:
        close(window)


@pytest.mark.parametrize('outside', [False, True])
def test_deleting_a_profile_cannot_strand_invisible_draft_rules(app, isolated, monkeypatch, outside):
    window, store, _ = open_window(isolated, config_with(everyday(), Profile('draft', 'Draft')))
    page = window.profiles_page
    messages = []
    monkeypatch.setattr(QMessageBox, 'information', lambda *args: messages.append(args[2]))
    answer_rule_question(monkeypatch, QMessageBox.StandardButton.Yes)
    try:
        page.add_rule()
        page.rules.item(0, 1).setText('firefox')
        page.selected = 'draft'
        window.refresh()
        page.add_rule()  # Still blank. Deletion must also handle an invalid draft.
        if outside:
            save_elsewhere(store, lambda config: config.profiles.pop('draft'))
            window.reload_from_disk()
            assert not page.rules.isColumnHidden(0) and 1 in page.rules.visible_rows()
            choice = page.rules.cellWidget(1, 0)
            choice.setCurrentIndex(choice.findData('default'))
        else:
            page.delete()
            assert messages and 'draft' in store.read().profiles and page.rules.visible_rows() == [1]
        page.rules.item(1, 1).setText('editor')
        assert page.save_rules()
        assert store.read().rules == [Rule('default', app_class='firefox'),
                                      Rule('default' if outside else 'draft', app_class='editor')]
    finally:
        close(window)


def test_a_rule_draft_started_from_the_saved_rules_survives_an_outside_profile_save(app, isolated, monkeypatch):
    rules = [Rule('default', app_class='firefox')]
    window, store, _ = open_window(isolated, config_with(everyday(), rules=rules))
    warnings = []
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warnings.append(args[2]))
    monkeypatch.setattr(QMessageBox, 'exec', lambda box: pytest.fail('asked: ' + box.text()))
    page = window.profiles_page
    try:
        save_elsewhere(store, lambda c: setattr(c.profiles['default'], 'name', 'Renamed'))
        page.rules.item(0, 1).setText('code')
        assert window.copy_control(V2, 'side_1', 'default')  # Made again on the renamed profile; the draft stays unsaved.
        assert page.rules.rules() == [Rule('default', app_class='code')] and page.rules.dirty()
        assert page.save_rules() is True
        saved = store.read()
        assert saved.rules == [Rule('default', app_class='code')] and saved.profiles['default'].name == 'Renamed'
    finally:
        close(window)


def test_held_hypershift_on_wheel_up_is_refused_with_the_availability_message(app, isolated, monkeypatch):
    window, store, _ = open_window(isolated, config_with(everyday()))
    opened = []

    def answer(dialog):
        opened.append(dialog.control)
        dialog.finish(Action('hypershift', playback='held'))
        assert 'held HyperShift ends with each scroll event' in dialog.error.text()
        return dialog.result()
    monkeypatch.setattr(ActionDialog, 'exec', answer)
    try:
        window.mice[V2].customize.stage.picked.emit('wheel_up')
        assert opened == ['wheel_up']
        assert store.read().revision == 1 and window.config.profiles['default'] == everyday()
        assert not window.toast.isVisibleTo(window)
    finally:
        close(window)


# ---- DPI card -------------------------------------------------------------------------------

def dpi_view(dpi=(800, 800), active=2, keep=True, saved=None):
    return {'model': V2, 'product': 0xB4, 'writable': True, 'dpi_max': 30000, 'dpi': list(dpi), 'polling': 1000,
            'stages': {'active': active, 'values': [[400, 400], [800, 800], [1800, 1800]]},
            'settings': {'dpi': '01', 'stages': '01', 'polling': '01'}, 'keep_dpi': keep, 'saved_dpi': saved}


def wait_for_job(app, card):
    import time
    deadline = time.monotonic() + 15
    while card.job is not None and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.005)
    assert card.job is None


@pytest.mark.parametrize('values', [((400, 400), (800, 800), (1800, 1800)),
                                   ((1800, 1800), (800, 800), (1800, 1800))])
def test_stage_selection_uses_its_index_even_if_current_dpi_matches(app, isolated, values):
    import asyncio
    from gillete.service import Daemon
    from service_helpers import LiveSession, SettingsMouse
    window, store, _ = open_window(isolated, config_with(everyday()))
    mouse = SettingsMouse(active=1, dpi=(1800, 1800), values=values)
    daemon = Daemon(store)
    daemon.supervisor.sessions[V2] = LiveSession(mouse, isolated)
    card = window.mice[V2].dpi_card

    def send(command, settings, message, *, saved):
        view = asyncio.run(daemon.settings.handlers[command](V2, settings))
        saved()
        card.received(view)
    try:
        card.send = send
        card.show_view(asyncio.run(daemon.settings.handlers['settings-read'](V2, {})))
        assert not card.stage_buttons[2].isChecked()
        card.stage_buttons[2].click()
        assert mouse.stages().active == 3 and mouse.dpi() == (1800, 1800)
        assert [button.isChecked() for button in card.stage_buttons] == [False, False, True]
        assert 'stage 3 of 3' in card.summary.text()
        assert daemon.supervisor.sessions[V2].controls.dpi('down') == (800, 800)
    finally:
        close(window)


def test_dpi_card_keeps_the_last_verified_stage_after_refusal_and_shows_save_warnings(app, isolated, monkeypatch):
    from gillete import gui_a_dpi
    async def refuse(*args, **kwargs):
        raise RuntimeError('Mouse settings changed after inspection')
    monkeypatch.setattr(gui_a_dpi, 'request', refuse)
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        card = window.mice[V2].dpi_card
        card.received(dpi_view())
        card.stage_buttons[2].click()
        wait_for_job(app, card)
        assert [button.isChecked() for button in card.stage_buttons] == [False, True, False]
        assert 'changed after inspection' in card.message.text()
        card.received({'keep_dpi': False, 'saved_dpi': None, 'warning': 'Session only'})
        assert card.message.text() == 'Session only' and not card.keep.isChecked()
        card.received({'keep_dpi': True, 'saved_dpi': [800, 800], 'warning': ''})
        assert not card.message.text() and card.keep.isChecked()
    finally:
        close(window)


def test_dpi_card_reads_on_open_sets_a_stage_and_keeps_it(app, isolated, monkeypatch):
    from gillete import gui_a_dpi
    calls, replies = [], [dpi_view(), dpi_view((1800, 1800), 3, saved=[1800, 1800]),
                          {'model': V2, 'keep_dpi': False, 'saved_dpi': [1800, 1800]}]

    async def request(command, **kwargs):
        calls.append((command, kwargs.get('settings')))
        return replies.pop(0)
    monkeypatch.setattr(gui_a_dpi, 'request', request)
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        card = window.mice[V2].dpi_card
        assert 'isn’t controlling' in card.summary.text() and not card.exact.isEnabled()
        window.service.last = status()
        window.service_status(window.service.last)
        assert calls == []  # Nothing is read until the Performance page is shown.
        window.mice[V2].show_sub('perf')
        wait_for_job(app, card)
        assert calls == [('settings-read', None)]
        assert card.summary.text() == 'Now: 800 DPI · stage 2 of 3 · polling 1000 Hz'
        assert [b.text() for b in card.stage_buttons] == ['400', '800', '1800']
        assert card.stage_buttons[1].isChecked() and card.keep.isChecked()
        card.stage_buttons[2].click()
        wait_for_job(app, card)
        assert calls[-1] == ('settings-apply', {'reviewed': dpi_view()['settings'],
                                               'draft': {'active': 3, 'dpi': [1800, 1800]}})
        assert card.summary.text().startswith('Now: 1800 DPI · stage 3 of 3')
        assert '1800 DPI' in card.keep_note.text()
        card.keep.click()
        wait_for_job(app, card)
        assert calls[-1] == ('dpi-keep', {'keep': False})
        assert not card.keep.isChecked() and card.keep_note.text().startswith('Off')
        window.service.last = status()
        window.service.last['devices'][V2]['sleeping'] = True
        window.service_status(window.service.last)
        assert card.view is None and 'asleep' in card.summary.text()
        assert 'asleep' in window.mice[V2].power_card.summary.text()
        assert not window.mice[V2].power_card.read_button.isEnabled()
        assert len(calls) == 3  # Sleeping mouse never triggers a radio settings-read.
        # Hidden tray window throttles service polling from 1 s to 30 s (30x fewer wakeups).
        window.service.set_window_visible(False)
        assert window.service.timer.interval() == window.service.POLL_HIDDEN_MS == 30_000
        window.service.set_window_visible(True)
        assert window.service.timer.interval() == window.service.POLL_VISIBLE_MS == 1000
        window.service.last = status()
        window.service.last['devices'][V2]['active'] = False
        window.service_status(window.service.last)
        assert card.view is None and 'isn’t controlling' in card.summary.text()
        assert len(calls) == 3  # Status updates never read the mouse.
    finally:
        close(window)


def test_follow_only_changes_the_editor_and_can_be_resumed_after_picking(app, isolated):
    window, store, sent = open_window(isolated, config_with(everyday(), Profile('work', 'Writing')))
    try:
        tab = window.mice[V2]
        original = store.read()
        window.service.status(status('default', 'pinned'))
        tab.select_profile('work')
        assert tab.active.text() == 'In use · Everyday (pinned)'
        assert tab.follow_link.isVisibleTo(tab) and tab.pin_link.text() == 'Pin this profile'
        tab.follow_link.click()
        assert tab.profile_id() == 'default' and not tab.follow_link.isVisibleTo(tab)
        assert not sent and store.read() == original
        window.service.status(status('work'))
        assert tab.profile_id() == 'work'
        tab.select_profile('default')
        window.service.status(status('work', 'pinned'))
        tab.pin_link.click()
        assert sent == [(('pin', V2), {'profile': 'default'})]
        window.service.status(status('missing'))
        assert tab.profile_id() == 'default' and not tab.follow_link.isVisibleTo(tab)
    finally:
        close(window)


@pytest.mark.parametrize('pictures', [True, False])
def test_find_button_opens_the_matching_layer_and_esc_clears_search(app, isolated, monkeypatch, pictures):
    profile = everyday()
    profile.overrides[V2].shifted['side_1'] = KEY('LEFTCTRL', 'Y')
    images = None if pictures else DeviceImages(override=isolated, cache=isolated)
    window, store, sent = open_window(isolated, config_with(profile), images=images)
    opened = []
    monkeypatch.setattr(ActionDialog, 'exec', lambda dialog: opened.append(dialog.windowTitle()) or 0)
    try:
        shown(window)
        tab = window.mice[V2]
        page = tab.customize
        tab.picker.setFocus()
        QTest.keyClick(tab.picker, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        assert page.search.isVisible() and page.search.hasFocus()
        QTest.keyClicks(page.search, 'ctrl+y')
        assert page.list.current_control() == 'side_1' and page.list.currentColumn() == 2
        assert 'HyperShift' in page.match_hint.text()
        assert page.list.rows['side_2'].isHidden() and page.list.rows['dpi_up'].parent().isHidden()
        if pictures:
            assert page.stage.selected == 'side_1'
        QTest.keyClick(page.search, Qt.Key.Key_Return)
        assert opened.pop().startswith('Side 1 · HyperShift · Everyday')
        page.search.setText('no-such-button')
        assert page.empty.isVisible() and not page.list.isVisible()
        QTest.keyClick(page.search, Qt.Key.Key_Return)
        assert not opened
        QTest.keyClick(page.search, Qt.Key.Key_Escape)
        assert page.list.isVisible() and all(not item.isHidden() for item in page.list.rows.values())
        assert not page.match_hint.isVisible() and page.stage.selected is None
        page.set_layer(True)
        page.search.setText('ctrl+w')
        QTest.keyClick(page.search, Qt.Key.Key_Return)
        assert opened.pop().startswith('Side 1 · Standard · Everyday')
        page.search.setText('wheel')
        assert not page.list.rows['wheel_up'].isHidden() and page.list.rows['side_1'].isHidden()
        if pictures:
            assert page.view == 'top' and page.stage.selected in page.stage.items
        assert not sent and store.read().profiles['default'] == profile
    finally:
        close(window)


@pytest.mark.parametrize('points', [9, 12, 15])
@pytest.mark.parametrize('model', MODELS)
def test_narrow_window_fits_picture_and_labels_with_list(app, isolated, model, points):
    usual = app.font()
    font = QFont(usual)
    font.setPointSizeF(points)
    app.setFont(font)
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        window.resize(1000, 675)
        shown(window)
        window.show_tab(model)
        tab = window.mice[model]
        page = tab.customize
        tab.show_button_list()
        for width, height in ((1000, 675), (1160, 728), (1280, 800)):
            window.resize(width, height)
            for view in ('top', 'side'):
                page.set_view(view)
                for shifted in (False, True):
                    page.set_layer(shifted)
                    for _ in range(4):  # The page takes its new size before the picture is centred in it.
                        app.processEvents()
                    stage = page.stage
                    page.center.ensureWidgetVisible(stage, 0, 0)  # A large font may need the scroll bar.
                    assert stage.visibleRegion().boundingRect() == stage.rect(), (model, width, view, shifted)
                    for item in stage.stage.items:
                        assert QRectF(stage.rect()).contains(QRectF(*item.rect))
                    page.center.ensureWidgetVisible(page.layer, 0, 0)
                    assert page.layer.visibleRegion().boundingRect() == page.layer.rect()
    finally:
        close(window)
        app.setFont(usual)


def test_create_macro_from_empty_page_respects_mouse_layer_profile_and_cancel(app, isolated, monkeypatch):
    window, store, sent = open_window(isolated, config_with(everyday(), Profile('work', 'Writing')))
    try:
        before = store.read()
        window.show_tab(V3)
        tab = window.mice[V3]
        tab.select_profile('work')
        tab.customize.set_layer(True)
        window.show_tab('macros')
        page = window.macros_page
        assert page.empty.isVisibleTo(page) and not page.assign.isEnabled()
        assert page.mouse.currentData() == V3 and page.profile.currentData() == 'work'
        assert page.layer.currentData() is True
        page.button.setCurrentIndex(page.button.findData('side_3'))
        assert page.assign.isEnabled() and 'Mouse setting' in page.current.text()
        monkeypatch.setattr(ActionDialog, 'exec', lambda dialog: 0)
        page.assign.click()
        assert store.read() == before and page.table.rowCount() == 0

        def save(dialog):
            assert dialog.windowTitle() == 'Side 3 · HyperShift · Writing · Naga V3'
            assert dialog.kind.currentData() == 'macro' and dialog.playback.currentData() == 'once'
            dialog.macro.typed.setText('Ctrl+C, Ctrl+V')
            dialog.macro.build()
            dialog.save()
            return dialog.result()

        monkeypatch.setattr(ActionDialog, 'exec', save)
        page.assign.click()
        after = store.read()
        assert after.profiles['work'].overrides[V3].shifted['side_3'].kind == 'macro'
        assert V2 not in after.profiles['work'].overrides
        assert after.profiles['default'] == before.profiles['default']
        assert not sent and page.table.rowCount() == 1 and not page.empty.isVisibleTo(page)
        page.button.setCurrentIndex(page.button.findData('ring_finger'))
        page.mouse.setCurrentIndex(0)
        assert page.button.findData('ring_finger') == -1 and not page.assign.isEnabled()
    finally:
        close(window)


def test_memory_standalone_is_local_and_disconnected_controls_return_on_reconnect(app, isolated, monkeypatch):
    window, store, sent = open_window(isolated, config_with(everyday(), Profile('work', 'Writing')))
    try:
        before = store.read()
        window.show_tab(V3)
        tab = window.mice[V3]
        tab.select_profile('work')
        tab.show_sub('mem')
        assert window.hardware.details.isHidden() and not window.hardware.isEnabled()
        edits = []
        monkeypatch.setattr(window, 'edit_standalone', lambda model, profile: edits.append((model, profile)))
        tab.standalone.click()
        assert edits == [(V3, 'work')] and store.read() == before and not sent
        window.devices_found(fake_mice(V3))
        assert not window.hardware.details.isHidden() and window.hardware.isEnabled()
        assert 'Read the Naga V3 Pro first.' == window.hardware.status.text()
        assert window.hardware.snapshot is None and not window.hardware.preview.isEnabled()
    finally:
        close(window)


def test_profile_search_moves_selection_and_never_exposes_hidden_actions(app, isolated):
    window, store, sent = open_window(isolated, config_with(everyday(), Profile('work', 'Writing')))
    try:
        window.show_tab('profiles')
        page = window.profiles_page
        page.search.setText('WRIT')
        assert page.selected == 'work' and 'Writing' in page.heading.text()
        page.search.setText('no match')
        assert page.details.isHidden() and not page.export_button.isEnabled()
        page.search.clear()
        assert not page.details.isHidden() and page.selected == 'work'
        page.search.setText('writing')
        page.duplicate()
        assert not page.search.text() and page.selected not in ('default', 'work')
        assert page.selected in store.read().profiles and not sent
    finally:
        close(window)


def test_keyboard_navigation_reveals_invalid_rule_then_saves_corrected_draft(app, isolated, monkeypatch):
    window, store, _ = open_window(isolated, config_with(everyday(), Profile('work', 'Writing')))
    warnings = []
    monkeypatch.setattr(QMessageBox, 'warning', lambda *args: warnings.append(args[2]))
    page = window.profiles_page
    try:
        shown(window)
        QTest.keyClick(window, Qt.Key.Key_3, Qt.KeyboardModifier.ControlModifier)
        assert window.pages.currentWidget() is page
        page.add_rule()
        page.rules.item(0, 1).setText('writer')
        page.rules.item(0, 5).setText('no')
        page.search.setText('writing')
        assert page.rules.isRowHidden(0)
        assert not page.save_rules()
        assert 'priority' in warnings[0] and not page.search.text()
        assert page.selected == 'default' and page.rules.currentColumn() == 5
        assert not page.rules.isRowHidden(0) and page.rules.hasFocus()
        page.rules.item(0, 5).setText('3')
        QTest.keyClick(page.rules, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
        assert store.read().rules == [Rule('default', app_class='writer', priority=3)]
        assert not page.save_button.isEnabled()
        QTest.keyClick(window, Qt.Key.Key_5, Qt.KeyboardModifier.ControlModifier)
        assert window.pages.currentWidget() is window.settings_page
    finally:
        page.rules.load(page.rules.loaded)
        close(window)


def test_status_never_reports_another_mouse_and_performance_hides_recovery(app, isolated):
    window, _, sent = open_window(isolated, config_with(everyday()))
    try:
        window.devices_found(fake_mice(V3))
        window.mice[V2].show_sub('status')
        panel = window.diagnostics
        assert panel.selector.count() == 0 and 'V2' in panel.summary.text()
        assert panel.last_report is None and len(panel.devices) == 1
        window.show_tab(V3)
        window.mice[V3].show_sub('status')
        assert panel.selector.currentData().model == V3
        window.devices_found(fake_mice(V2, V3))
        assert panel.selector.count() == 1 and len(panel.devices) == 2
        window.mice[V3].show_sub('perf')
        hardware = window.hardware
        assert hardware.preview.isHidden() and hardware.restore_button.isHidden()
        assert not hardware.settings_button.isHidden()
        window.mice[V3].show_sub('mem')
        assert not hardware.preview.isHidden() and not hardware.restore_button.isHidden()
        assert not sent
    finally:
        close(window)


def test_stale_dpi_result_cannot_revive_disconnected_controls(app, isolated):
    window, _, sent = open_window(isolated, config_with(everyday()))
    try:
        window.service.status(status())
        card = window.mice[V2].dpi_card
        card.show_view(dpi_view())
        card.job = SimpleNamespace(deleteLater=lambda: None)
        window.service.failed('Connection lost', True)
        card.received(dpi_view((1800, 1800)))
        card.finished()
        assert card.view is None and not card.set_button.isEnabled() and not sent
    finally:
        close(window)


def test_reset_mouse_override_preserves_shared_action_and_is_undoable(app, isolated):
    profile = everyday()
    profile.common.normal['side_1'] = KEY('F7')
    original = profile.resolve(V2, 'side_1')
    window, store, sent = open_window(isolated, config_with(profile))
    try:
        assert window.reset_override(V2, 'side_1', False, 'default')
        saved = store.read().profiles['default']
        assert saved.resolve(V2, 'side_1') == saved.resolve(V3, 'side_1') == KEY('F7')
        assert saved.overrides[V2].normal['side_2'] == KEY('F9')
        window.undo()
        assert store.read().profiles['default'].resolve(V2, 'side_1') == original and not sent
    finally:
        close(window)


def test_classic_blocked_review_edits_reviewed_target_only_and_cancel_is_default(app, isolated, monkeypatch):
    from gillete.gui_hardware import SavePreview
    from gillete.gui_standalone import StandaloneDialog
    from mouse_helpers import snapshot
    work = Profile('work', 'Writing', Layers(normal={'side_12': sequence(('KEY_A',), ('KEY_B',))}))
    store = ProfileStore(isolated / 'classic.json')
    store.save(config_with(everyday(), work), expected_revision=0)
    window = MainWindow(store)
    window.service.timer.stop()
    try:
        window.model.setCurrentIndex(window.model.findData(V3))
        window.profile.setCurrentIndex(window.profile.findData('default'))
        preview = SavePreview(snapshot(V2), work, window.hardware)
        assert not preview.save_button.isEnabled()
        buttons = present(preview.findChild(QDialogButtonBox))
        assert buttons.button(buttons.StandardButton.Cancel).isDefault()
        assert not preview.save_button.autoDefault()
        assert preview.change_filter.isChecked()
        assert any(preview.table.isRowHidden(i) for i in range(preview.table.rowCount()))
        for row in range(preview.table.rowCount()):
            assert preview.table.isRowHidden(row) == present(preview.table.item(row, 4)).text().endswith('(unchanged)')
        preview.change_filter.click()
        assert not any(preview.table.isRowHidden(i) for i in range(preview.table.rowCount()))

        def choose(dialog):
            assert dialog.profile.id == 'work' and dialog.model == V2
            dialog.layers.normal['side_12'] = KEY('F10')
            dialog.save()
            return dialog.result()

        monkeypatch.setattr(StandaloneDialog, 'exec', choose)
        present(preview.standalone_button).click()
        saved = store.read()
        assert saved.profiles['work'].standalone[V2].normal['side_12'] == KEY('F10')
        assert V3 not in saved.profiles['work'].standalone and not saved.profiles['default'].standalone
        assert window.model.currentData() == V3 and window.profile.currentData() == 'default'
    finally:
        close(window)


def test_macro_text_is_applied_or_an_explicit_replacement_is_required(app):
    dialog = ActionDialog(Action(), {})
    try:
        shown(dialog)
        height = dialog.height()
        dialog.kind.setCurrentIndex(dialog.kind.findData('macro'))
        app.processEvents()
        assert dialog.height() > height
        dialog.macro.typed.setText('Ctrl+K, M')
        dialog.save()
        assert dialog.result() == dialog.DialogCode.Accepted
        assert dialog.action.kind == 'macro' and dialog.action.steps and not dialog.macro.typed.text()
        existing = dialog.action
    finally:
        shiboken6.delete(dialog)
    dialog = ActionDialog(existing, {})
    try:
        dialog.macro.typed.setText('F2, F3')
        dialog.save()
        assert not dialog.result() and 'Build steps' in dialog.error.text()
        assert dialog.macro.read() == existing.steps
        dialog.macro.build_button.click()
        dialog.save()
        assert dialog.action.steps != existing.steps and dialog.result()
    finally:
        shiboken6.delete(dialog)


def test_running_window_search_cannot_choose_a_hidden_result(app):
    from gillete.gui_applications import ApplicationPicker
    from gillete.profiles import Window
    picker = ApplicationPicker([Window('1', 'Browser', 'Tabs', 'web'), Window('2', 'Writer', 'Essay', 'edit')])
    try:
        picker.search.setText('essay EDIT')
        assert picker.rule('work').app_class == 'Writer'
        picker.search.setText('missing')
        assert not picker.choose.isEnabled()
        with pytest.raises(ValueError, match='Choose an application first'):
            picker.rule('work')
        picker.search.clear()
        assert picker.choose.isEnabled()
    finally:
        shiboken6.delete(picker)


def test_startup_sections_preserve_each_others_drafts_and_service_details(app, isolated, monkeypatch):
    window, store, sent = open_window(isolated, config_with(everyday()))
    try:
        service, startup = window.service, window.startup
        monkeypatch.setattr(QMessageBox, 'question', lambda *_: QMessageBox.StandardButton.Discard)
        assert not service.quit_button.isEnabled() and not service.stop_button.isEnabled()
        service.status(status())
        assert 'Everyday' in service.labels[V2].text()
        service.info.selectAll()
        service.status(status())
        assert service.info.textCursor().hasSelection()
        startup.stop_key.setCurrentText('F11')
        startup.mice[V2].setChecked(True)
        startup.save_mice()
        assert startup.stop_key.currentText() == 'F11'
        startup.mice[V3].setChecked(True)
        startup.save_stop()
        assert startup.mice[V3].isChecked() and store.read().startup_models == [V2]
        assert store.read().emergency_shortcut.endswith('F11') and not sent
        assert 'Unsaved' in startup.result.text()
        assert window.confirm_quit()
        monkeypatch.setattr(QMessageBox, 'question', lambda *_: QMessageBox.StandardButton.Cancel)
        assert not window.confirm_quit()
        startup.mice[V3].setChecked(False)
        assert window.confirm_quit()
    finally:
        close(window)


def test_narrow_pages_fit_long_profile_names_and_macro_table(app, isolated):
    from PySide6.QtWidgets import QScrollArea
    work = Profile('work', 'WritingAndDocumentation' * 5,
                   Layers(normal={'side_10': sequence(('KEY_A',), ('KEY_B',))}))
    window, _, _ = open_window(isolated, config_with(everyday(), work))
    try:
        window.resize(950, 640)
        shown(window)
        window.profiles_page.selected = 'work'
        for key in ('profiles', 'macros', 'settings'):
            window.show_tab(key)
            app.processEvents()
            assert window.width() <= 950
            for area in window.pages.currentWidget().findChildren(QScrollArea):
                if area.isVisible():
                    assert area.horizontalScrollBar().maximum() == 0
        assert window.macros_page.table.horizontalScrollBar().maximum() == 0
    finally:
        close(window)


def test_classic_delete_protects_unsaved_work_and_defaults_to_keep(app, isolated, monkeypatch):
    store = ProfileStore(isolated / 'classic.json')
    store.save(config_with(everyday(), Profile('work', 'Writing')), expected_revision=0)
    window = MainWindow(store)
    window.service.timer.stop()
    answers = []
    warnings = []
    buttons = QMessageBox.StandardButton
    monkeypatch.setattr(QMessageBox, 'question', lambda *args: answers.append(args[-1]) or buttons.No)
    monkeypatch.setattr(QMessageBox, 'information', lambda *args: warnings.append(args[1]))
    try:
        window.profile.setCurrentIndex(window.profile.findData('work'))
        window.delete()
        assert answers == [buttons.No] and 'work' in store.read().profiles
        window.add_rule()
        window.delete()
        assert warnings == ['Profile is in use'] and len(answers) == 1
        assert not window.confirm_quit()
        present(window.rules.item(0, 1)).setText('editor')
        monkeypatch.setattr(QMessageBox, 'question', lambda *args: buttons.Save)
        assert window.confirm_quit()
        assert store.read().rules == [Rule('work', app_class='editor')]
    finally:
        window.rules.load(window.config.rules)
        close(window)


def test_context_search_shortcuts_and_device_discovery_failure(app, isolated, monkeypatch):
    from gillete.gui_hardware import HardwarePanel
    work = Profile('work', 'Writing', Layers(normal={'side_2': sequence(('KEY_A',), ('KEY_B',))}))
    window, _, sent = open_window(isolated, config_with(everyday(), work))
    try:
        shown(window)
        for key, page in [('profiles', window.profiles_page), ('macros', window.macros_page)]:
            window.show_tab(key)
            QTest.keyClick(window, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
            assert page.search.hasFocus()
            QTest.keyClicks(page.search, 'writing')
            QTest.keyClick(page.search, Qt.Key.Key_Escape)
            assert not page.search.text()
        window.devices_found(fake_mice(V2))
        window.show_tab(V2)
        window.mice[V2].show_sub('status')
        window.devices_found([], 'Device listing unavailable')
        assert 'Device listing unavailable' in window.diagnostics.summary.text()
        assert not window.diagnostics.selector.isEnabled()
        assert not sent

        def unavailable():
            raise OSError('Device listing unavailable')

        monkeypatch.setattr(gui_hardware, 'discover', unavailable)
        hardware = HardwarePanel(lambda: work, window)
        assert 'Device listing unavailable' in hardware.status.text()
        assert not hardware.preview.isEnabled()
    finally:
        close(window)


def test_enter_in_a_writable_mouse_review_never_confirms_a_write(app, isolated):
    from gillete.gui_hardware import SavePreview
    from mouse_helpers import snapshot
    profile = Profile('work', 'Writing', Layers(normal={'side_4': KEY('F10')}))
    dialog = SavePreview(snapshot(V2), profile, None)
    try:
        shown(dialog)
        assert dialog.save_button.isEnabled()
        dialog.change_filter.setFocus()
        QTest.keyClick(dialog.change_filter, Qt.Key.Key_Return)
        assert not dialog.isVisible() and dialog.result() == dialog.DialogCode.Rejected
    finally:
        shiboken6.delete(dialog)


def test_battery_levels_follow_the_service_in_both_mouse_tabs_status_and_tray(app, isolated):
    window, _, _ = open_window(isolated, config_with(everyday()))
    try:
        state = status()
        state['devices'][V2]['battery'] = {'percent': 15, 'age_seconds': 90, 'stale': False}
        state['devices'][V3]['battery'] = {'percent': 100, 'age_seconds': 720, 'stale': True}
        window.service.status(state)
        window.show()
        for width in (1280, 900):
            window.resize(width, 720)
            app.processEvents()
            assert window.width() == width
            for model, value in ((V2, '15%'), (V3, '~100%')):
                button = window.tabs.buttons[model]
                assert value in button.text() and not button.icon().isNull()
                assert button.width() >= button.sizeHint().width()
                assert value in window.service.labels[model].text() and value in tray_title(window, model)
        assert 'replace the AA' in window.mice[V2].battery_line.text()
        assert window.mice[V2].battery_line.property('error')
        assert '12 min ago' in window.tabs.buttons[V3].toolTip()
        window.service.failed('service offline', True)
        assert '%' not in window.tabs.buttons[V2].text() and '%' not in window.tabs.buttons[V3].text()
        assert '%' not in window.service.labels[V2].toolTip()
    finally:
        close(window)


@pytest.mark.parametrize('rules, default_on, words', [
    ([], (), 'no rules yet'),
    ([], (V2, V3), 'used when no rule matches'),
    ([], (V3,), 'used when no rule matches on the Naga V3'),
    ([Rule('work', app_class='kitty')], (), 'used when the app is kitty'),
    ([Rule('work', 'firefox', '*Mail*', '/usr/bin/firefox', V2), Rule('work', app_class='kitty'),
      Rule('work', app_class='code', enabled=False), Rule('default', app_class='mpv')], (V2,),
     ('used when the app is firefox and the window title is *Mail* and the program is /usr/bin/firefox on the Naga V2 '
      '(+1 more), and when no rule matches on the Naga V2'))])
def test_a_profile_says_all_that_makes_it_used(rules, default_on, words):
    config = config_with(everyday(), Profile('work', 'Writing'), rules=rules)
    config.defaults.update(dict.fromkeys(default_on, 'work'))
    assert used_when(config, 'work') == words
