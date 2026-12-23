"""What both editor windows do: keep the saved profiles, make and undo edits, and close safely."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from typing import Any

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox

from .device_action_support import issues as device_action_issues
from .device_prefs import DevicePreferences, preference_path
from .focus import query_windows
from .gui_a_parts import Toast
from .gui_diagnostics import DiagnosticsPanel
from .gui_hardware import HardwarePanel
from .gui_jobs import HardwareJob
from .gui_profile_from_mouse import MouseProfileReview
from .gui_rules import ChangedElsewhere, settle_rules
from .gui_service import HyperShiftMonitor, ServicePanel
from .gui_standalone import StandaloneDialog
from .gui_startup import StartupPanel
from .gui_tray import TrayMenu
from .gui_widgets import FocusReturn, run_dialog
from .hypershift import availability
from .mapping_view import MODEL_NAMES
from .model import ConfigurationError, MODELS
from .profile_from_mouse import MouseProfileDraft
from .profile_selection import change_preferences
from .profile_transfer import available_name, fresh_id
from .profiles import Configuration, ConflictError, ProfileStore
from .stored_actions import from_snapshot

GONE = ('The profiles file was removed or moved. The profiles shown here are still complete, '
        'and your next change saves all of them again.')
SAVED_AGAIN = 'The profiles file was removed or moved. All profiles shown here were saved again.'
REMOVED = 'That profile was removed outside the editor; the change was not saved.'
COMMAND_NAMES = {'enable': 'Taking over the mouse', 'disable': 'Handing back the mouse', 'pin': 'Choosing the profile',
                 'stop-actions': 'Stop all', 'shutdown': 'Stopping the service', 'ensure-service': 'Starting the service'}


def assignments(profile):
    """What a profile assigns, without its name; None when there is no profile."""
    return None if profile is None else (profile.common, profile.overrides, profile.standalone)


class OpenEdit:
    """An edit of one profile while its dialog is open. A refused save keeps the dialog, with what was
    entered; the message says what changed elsewhere, so saving once more replaces that.
    """

    def __init__(self, window, identifier):
        self.window, self.identifier = window, identifier
        self.profile = window.config.profiles[identifier]  # As the user saw it: a profile is never edited in place.
        self.saved = False

    def save(self, change, read, models=()):
        """Save it, while read(profile) is still what the user saw. Raises ConfigurationError as edit_profile does."""
        try:
            self.saved = self.window.edit_profile(self.identifier, change, seen=(read, read(self.profile)), models=models)
        except ConfigurationError:
            self.profile = self.window.config.profiles.get(self.identifier, self.profile)
            raise


class EditorWindow(TrayMenu, QMainWindow):
    """The base of the default and the classic window.

    A window lays out its own pages. For the methods here it provides:

    - ``profile_actions``: its ProfileActions, which hold the rule table
    - ``toast``: where ``say`` shows short messages
    - ``show_profiles()``: redraw everything that shows the configuration
    - ``profile_made(identifier, model)``: open a profile that was just made from a mouse
    """
    toast: Toast

    def __init__(self, store: ProfileStore):
        super().__init__()
        self.store, self.config = store, store.read()  # Always the profiles as saved; see commit().
        self.application_job = self.tuning_job = None
        self.undo_state = None  # The profile last edited, what it was before and its problems then, while Undo is offered.
        self.notice = ''  # To be said together with how the edit went that is being made.
        self.pin_notice = ''  # The same for a pin, which the service answers later.

    def make_panels(self, profile):
        """The panels both windows show. profile() is the one a write to a mouse's memory uses."""
        self.diagnostics = DiagnosticsPanel()
        self.hardware = HardwarePanel(profile, store=self.store)
        self.hardware.create_profile_requested.connect(self.create_profile_from_mouse)
        self.hardware.finished_elsewhere.connect(lambda message, failed: self.say(message, error=failed))
        self.service = ServicePanel(self.store)
        self.service.command_finished.connect(self.service_command_finished)
        self.service.outcome.connect(self.notify)
        self.service.command_failed.connect(self.service_command_failed)
        self.layer_shared = self.shares_hypershift()
        self.service.updated.connect(lambda status: self.follow_shared_layer() if status else None)
        self.hypershift = HyperShiftMonitor(self)
        self.startup = StartupPanel(self.store, commit=self.commit)
        self.startup.saved.connect(lambda: self.reload_from_disk())

    # ---- in sight or in the tray ---------------------------------------------------------------
    def in_sight(self, visible: bool):
        """The window was shown, or was hidden or minimized: then it asks for less, and less often."""
        self.service.set_window_visible(visible)

    def showEvent(self, event):
        super().showEvent(event)
        self.in_sight(not self.isMinimized())

    def hideEvent(self, event):
        super().hideEvent(event)
        self.in_sight(False)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == event.Type.WindowStateChange:
            self.in_sight(self.isVisible() and not self.isMinimized())

    @property
    def profile_actions(self) -> Any:
        raise NotImplementedError

    def show_profiles(self):
        raise NotImplementedError

    def profile_made(self, identifier, model):
        raise NotImplementedError

    def say(self, message, *, undo=None, error=False):
        """Show a short message. An error stays until it is dismissed or the next message comes."""
        notice, self.notice = self.notice, ''
        self.toast.show_message(' '.join(filter(None, (notice, message))), undo=undo, error=error)

    # ---- saving ------------------------------------------------------------------------------
    def commit(self, change, *, seen=None):
        """Make an edit and save it. Raises ConfigurationError when it was not saved; the window then
        still has the profiles as saved.

        change(config) edits the configuration it is given, or returns another one; None saves nothing
        and only checks that what the user saw is still what is saved. When the profiles
        were saved elsewhere since this window read them, such as by a profile pinned from a button,
        the edit is made again on those. seen is (read, value): read(config) is the part the edit
        depends on and value what it was when the user started; it has to be the same still.
        """
        try:
            for _ in range(3):
                if seen is not None and seen[0](self.config) != seen[1]:
                    break
                try:
                    if change is not None:
                        self.write(change)
                    elif self.saved_profiles().digest != self.config.digest:
                        raise ConflictError('The profiles were saved elsewhere')
                    return
                except ConflictError:
                    self.take_saved()
        except OSError as error:
            raise ConfigurationError(str(error)) from error
        raise ChangedElsewhere

    def write(self, change):
        """Save one edit of the profiles as this window shows them. They change here once it is saved."""
        config = deepcopy(self.config)
        config = change(config) or config
        lost = self.file_lost()
        self.store.save(config, expected_revision=config.revision, lock_timeout=2.0)
        self.config = config
        if lost:
            self.notice = SAVED_AGAIN
            QTimer.singleShot(0, self, lambda: self.say('') if self.notice else None)  # Nothing else was said.
        if self.undo_state is not None and self.undo_state[0] not in config.profiles:
            self.undo_state = None  # An imported profile could get the same ID.
        self.profile_actions.rules.loaded = list(config.rules)

    def write_rules(self, draft):
        """Save the rule table's rules; False when they were not saved."""
        def change(config):
            config.rules = draft
        try:
            self.write(change)
            return True
        except ConflictError:
            return bool(self.reload_from_disk(saving_rules=True))  # Asks when the rules changed elsewhere too.
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, 'Cannot save rules', str(error))
            return False

    def reload_from_disk(self, *, saving_rules=False):
        """Use the profiles as saved elsewhere; True when the rule draft was saved over them, None when they can't be read."""
        try:
            return self.take_saved(saving_rules)
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, 'Cannot reload profiles', str(error))
            return None

    def file_lost(self):
        """Whether the file the shown profiles came from is not there any more."""
        return self.config != Configuration() and not self.store.path.exists()

    def saved_profiles(self):
        """The profiles as saved. Without a file these are the ones shown here: the only copy left."""
        fresh = self.store.read_saved()
        if fresh is None:
            fresh = deepcopy(self.config)
            fresh.revision = 0  # The next save makes the file.
        return fresh

    def select_pin(self, model, identifier):
        if not self.store.path.exists():
            try:
                self.commit(lambda config: None)  # A pin is saved in the file, so the file comes first.
            except ConfigurationError as error:
                self.say(f'{COMMAND_NAMES["pin"]} failed: {error}', error=True)
                return
            self.notice, self.pin_notice = '', self.notice
        super().select_pin(model, identifier)

    def take_saved(self, saving_rules=False):
        """Read the saved profiles, settle the rule draft, and drop an Undo whose mappings changed there."""
        fresh = self.saved_profiles()
        if self.file_lost():
            self.say(GONE, error=True)
        table = self.profile_actions.rules
        table.take_typing()
        shown = self.config
        self.config, keep, saved = settle_rules(self, self.store, fresh, table.draft(), table.loaded, saving_rules)
        if self.undo_state is not None:
            now, before = (config.profiles.get(self.undo_state[0]) for config in (self.config, shown))
            if assignments(now) != assignments(before):
                self.undo_state = None
        if keep:
            table.loaded = list(self.config.rules)
        else:
            table.load(self.config.rules)
        self.startup.reload(self.config)
        self.show_profiles()
        return saved

    def forget_tuning(self, identifier):
        """Clear the polling rate and pointer speed of a deleted profile. An imported one could get the same ID."""
        saved = DevicePreferences(preference_path(self.store.path))
        saved.load()
        requests = [(command, model, {'profile': identifier, value: None})
                    for command, value, values in (('polling-profile', 'polling', saved.profile_polling),
                                                   ('sensitivity-profile', 'sensitivity', saved.profile_sensitivity))
                    for model in MODELS if identifier in values(model)]

        def change(preferences):
            for model in MODELS:
                preferences.set_profile_polling(model, identifier, None)
                preferences.set_profile_sensitivity(model, identifier, None)
        if requests:
            self.tuning_job = HardwareJob(lambda: asyncio.run(change_preferences(self.store, requests, change)), self)
            self.tuning_job.failed.connect(
                lambda error: self.say(f'The polling rate and speed of the deleted profile are still saved: {error}', error=True))
            self.tuning_job.finished.connect(self.tuning_job.deleteLater)
            self.tuning_job.start()

    # ---- edits and undo ----------------------------------------------------------------------
    def stored(self, model):
        """What the mouse's own memory does with each control, if that was read and is in use."""
        snapshot = self.hardware.snapshot
        if snapshot and snapshot.model == model and snapshot.bank == snapshot.active:
            return from_snapshot(snapshot)[0]
        return None

    def shares_hypershift(self) -> bool:
        """Whether HyperShift on one mouse switches the other as well: as the service does it, or as saved."""
        status = self.service.last or {}
        if 'inter_device_hypershift' in status:
            return bool(status['inter_device_hypershift'])
        return DevicePreferences(preference_path(self.store.path)).inter_device_hypershift()

    def follow_shared_layer(self):
        """Show what a layer without a trigger does now. It can be switched on Settings and from the command line."""
        if (shared := self.shares_hypershift()) != self.layer_shared:
            self.layer_shared = shared
            self.show_profiles()

    def problems(self, profile, model):
        """What would not work on one mouse: a HyperShift layer without a trigger, or an unsupported function."""
        snapshot = self.hardware.snapshot
        snapshot = snapshot if snapshot and snapshot.model == model else None
        return [*availability(profile, model, shared=self.shares_hypershift()).issues,
                *device_action_issues(profile, model, self.stored(model), snapshot)]

    def edit_profile(self, identifier, change, *, seen=None, models=()):
        """Make an edit on one profile and save it. False when it changes nothing.

        Raises ConfigurationError when it was not saved, and refuses an edit that gives a mouse it
        touches (models) a new problem, so the service never has to refuse the profile. seen is as for
        commit, with read(profile); without it none of the profile's mappings may have changed.
        """
        profile = self.config.profiles.get(identifier)
        if profile is None:
            raise ConfigurationError(REMOVED)
        read, value = seen or (assignments, assignments(profile))
        trial, before, known = deepcopy(profile), profile, {}
        change(trial)
        changes = trial != profile

        def make(config):
            nonlocal before, known
            before, edited = self.config.profiles[identifier], config.profiles[identifier]
            change(edited)
            known = {model: self.problems(before, model) for model in MODELS}
            self.refuse_new_problems(edited, known, models)

        def part(config):
            present = config.profiles.get(identifier)
            return present is not None and (read(present),)
        try:
            self.commit(make if changes else None, seen=(part, (value,)))
        except ConfigurationError:
            if identifier not in self.config.profiles:
                raise ConfigurationError(REMOVED) from None
            raise
        if not changes:
            return False
        self.undo_state = identifier, before, known
        self.show_profiles()
        return True

    def refuse_new_problems(self, profile, known, models=MODELS):
        added = [issue for model in models for issue in self.problems(profile, model) if issue not in known[model]]
        if added:
            raise ConfigurationError(' '.join(dict.fromkeys(added)))

    def change_profile(self, identifier, change, message, *, same='', seen=None, models=(), say=None):
        """Edit a profile, say so and offer Undo, or say why it was not saved. same is said when it was so already."""
        say = say or self.say
        try:
            changed = self.edit_profile(identifier, change, seen=seen, models=models)
        except ValueError as error:
            say(str(error), error=True)
            return False
        if changed:
            say(message, undo=self.undo)
        elif same:
            say(same)
        return changed

    def undo(self):
        """Put back the mappings the last edit replaced. It is offered again when that can't be saved now."""
        if self.undo_state is None or self.undo_state[0] not in self.config.profiles:
            self.undo_state = None
            self.say('Not undone. The profile was changed elsewhere or deleted since that edit.', error=True)
            return
        identifier, before, known = self.undo_state

        def read(config):
            return assignments(config.profiles.get(identifier))

        def restore(config):
            # The name stays: the profile may have been renamed while Undo was offered.
            profile = config.profiles[identifier]
            profile.common, profile.overrides, profile.standalone = before.common, before.overrides, before.standalone
            self.refuse_new_problems(profile, known)  # Fine when it was edited, but maybe not since, such as with sharing off.
        try:
            self.commit(restore, seen=(read, read(self.config)))
        except ValueError as error:
            self.say(f'Not undone. {error}', undo=self.undo if self.undo_state is not None else None, error=True)
            return
        self.undo_state = None
        self.show_profiles()
        self.say('Undone')

    def edit_standalone(self, model, identifier):
        profile = self.config.profiles.get(identifier)
        if profile is None:
            return False

        edit, dialog = OpenEdit(self, identifier), StandaloneDialog(profile, model, self)
        dialog.commit = lambda: edit.save(dialog.apply_to, lambda target: target.standalone.get(model))
        if run_dialog(dialog) and edit.saved:
            self.say('Saved standalone mappings', undo=self.undo)
        return edit.saved

    def create_profile_from_mouse(self, snapshot):
        if snapshot is None or self.hardware.busy:
            return
        try:
            draft = MouseProfileDraft(snapshot)
            identifier = fresh_id(set(self.config.profiles))
            name = available_name(f'{MODEL_NAMES[draft.model]} slot {draft.bank}', ' copy',
                                  {profile.name for profile in self.config.profiles.values()})
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, 'Cannot create profile from mouse', str(error))
            return
        review = MouseProfileReview(draft, identifier, name, self, shares_hypershift=self.shares_hypershift())
        review.commit = lambda made: self.commit(lambda config: config.profiles.update({identifier: made}))
        if run_dialog(review):
            self.profile_made(identifier, draft.model)
            self.say('Made a profile from the mouse. It isn’t used until you pick it.')

    # ---- the applications that are open ------------------------------------------------------
    def load_applications(self, succeeded, failed):
        """List the open windows off the GUI thread; False while an earlier list is still loading."""
        if self.application_job is not None:
            return False
        button = self.profile_actions.application_button
        self.application_focus = FocusReturn(button.parentWidget())
        with self.application_focus.leaving():
            button.setEnabled(False)
        self.application_job = HardwareJob(lambda: asyncio.run(query_windows()), self)
        self.application_job.succeeded.connect(succeeded)
        self.application_job.failed.connect(failed)
        self.application_job.finished.connect(self.applications_finished)
        self.application_job.start()
        return True

    def applications_finished(self):
        if self.application_job is not None:
            self.application_job.deleteLater()
            self.application_job = None
        self.profile_actions.application_button.setEnabled(True)
        self.application_focus.back()

    # ---- the service -------------------------------------------------------------------------
    def service_command_finished(self, command, data):
        if command == 'stop-actions':
            self.notify('Stopped every running action')
        if command == 'pin' and self.reload_from_disk() is not None:
            profile, name = self.config.profiles.get(data.profile), MODEL_NAMES[data.model]
            self.notice, self.pin_notice = self.pin_notice, ''
            self.notify((f'“{profile.name}” is pinned on the {name}.' if profile is not None else
                      f'The {name} chooses its profile automatically.')
                     + ('' if data.status is not None else ' That starts with the background service, which is not running.'))

    def service_command_failed(self, command, error):
        if command == 'pin':
            self.notice, self.pin_notice = self.pin_notice, ''
        self.notify(f'{COMMAND_NAMES.get(command, command or "Request")} failed: {error}', error=True)

    # ---- closing -----------------------------------------------------------------------------
    def has_active_jobs(self) -> bool:
        """Whether an operation is running that closing the window must not cut short."""
        return self.hardware.busy

    def closeEvent(self, event):
        if self.tray is not None and self.tray.isVisible():
            self.hide()  # Whatever runs goes on, and Quit asks what needs asking.
            event.ignore()
        elif self.has_active_jobs():
            event.ignore()
            QMessageBox.information(self, 'Mouse operation in progress',
                                    'Wait for the current mouse operation to finish before closing.')
        elif not self.confirm_quit():
            event.ignore()
        else:
            super().closeEvent(event)
            app = QApplication.instance()
            if app is not None:
                app.quit()

    def unsaved(self):
        """What else, besides the rules, has changes that are not saved: in words that follow "the"."""
        return self.startup.unsaved() + self.hardware.unsaved()

    def confirm_quit(self):
        """Ask about everything that is not saved; False keeps the window open."""
        if not self.confirm_rules():
            return False
        sections = self.unsaved()
        if not sections:
            return True
        buttons = QMessageBox.StandardButton
        answer = QMessageBox.question(self, 'Unsaved settings', 'Quit and discard these changes?\n\n'
                                      + '\n'.join('• ' + section[0].upper() + section[1:] for section in sections),
                                      buttons.Discard | buttons.Cancel, buttons.Cancel)
        return answer == buttons.Discard

    def confirm_rules(self):
        """Ask about unsaved window rules; False keeps the window open."""
        self.profile_actions.rules.finish_typing()
        if not self.profile_actions.rules.dirty():
            return True
        buttons = QMessageBox.StandardButton
        answer = QMessageBox.question(self, 'Save rule changes?', 'The window rules have changes that are not saved.',
                                      buttons.Save | buttons.Discard | buttons.Cancel, buttons.Save)
        if answer == buttons.Save:
            saved = self.profile_actions.save_rules()
            if not saved and not self.isVisible():
                self.open_from_tray()  # What is wrong with the rules is to be seen there.
            return saved
        return answer == buttons.Discard

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.toast.isVisible():
            self.toast.place()
