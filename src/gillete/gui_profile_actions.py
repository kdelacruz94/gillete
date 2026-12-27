"""New, rename, copy, delete, import and export a profile, and edit the window rules."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from PySide6.QtWidgets import QFileDialog, QMessageBox, QPushButton, QWidget

from .gui_applications import ApplicationPicker
from .gui_profile_transfer import ImportPreview
from .gui_rule_preview import RulePreviewDialog
from .gui_rules import RulesTable
from .gui_widgets import ask_name, plain, run_dialog
from .mapping_view import MODEL_NAMES
from .model import CONTROL_NAMES, MAX_PROFILE_NAME, MODELS, Profile
from .profile_transfer import (duplicate as duplicate_profile, export_document, layer_sections, plan_import, read_bundle, refuse_own_file,
                               write_export)
from .profiles import Rule
from .shortcuts import counted

USES_SHOWN = 10


def uses(config, identifier):
    """What keeps a profile from being deleted, apart from its rules. Its own buttons go with it."""
    found = [f'• the default on the {MODEL_NAMES[model]}' for model in MODELS if config.defaults[model] == identifier]
    found += [f'• pinned on the {MODEL_NAMES[model]}' for model in MODELS if config.pinned.get(model) == identifier]
    for profile in config.profiles.values():
        for _, scope, layers in layer_sections(profile) if profile.id != identifier else ():
            for layer, actions in (('Standard', layers.normal), ('HyperShift', layers.shifted)):
                found += [f'• the target of {CONTROL_NAMES[control]} ({scope}, {layer}) in “{profile.name}”'
                          for control, action in actions.items() if action.kind == 'profile' and action.target == identifier]
    return found


if TYPE_CHECKING:
    class _Host(QWidget):
        rules: RulesTable
        application_button: QPushButton

        @property
        def editor_window(self) -> Any: ...
else:
    _Host = object


class ProfileActions(_Host):
    """Mixed into the Profiles page and into the classic window. The widget that uses it provides:

    - ``editor_window``: the EditorWindow that holds the profiles
    - ``chosen``: the identifier of the profile chosen in its list
    - ``rules``: its RulesTable, and ``application_button``, off while open windows are being listed
    - ``choose(identifier)``: choose a profile in its list, so that it is visible there
    - ``show_rules()``: redraw what depends on the rule table
    - ``show_rule_owner(identifier)``: bring the rule table into view with this profile's rules
    """

    @property
    def chosen(self) -> Any:
        raise NotImplementedError

    def choose(self, identifier):
        raise NotImplementedError

    def show_rules(self):
        """Nothing depends on the rule table unless the widget says so."""

    def show_rule_owner(self, identifier):
        raise NotImplementedError

    # ---- whole profiles ----------------------------------------------------------------------
    def save(self, change, done='', *, seen=None, choose=None, undo=None, failed='Not saved'):
        """Make and save an edit of the profiles, choose one of them, and say that it is done; False after saying why not.

        change and seen are as for EditorWindow.commit. Without done, the caller has more to do and says so itself.
        """
        window = self.editor_window
        try:
            window.commit(change, seen=seen)
        except ValueError as error:
            window.show_profiles()  # A list that already shows the choice has to go back.
            QMessageBox.warning(self, failed, str(error))
            return False
        if choose is not None:
            self.choose(choose)
        window.show_profiles()
        if done:
            window.say(done, undo=undo)
        return True

    def ask_name(self, title, save, current=''):
        """Ask for a profile name until save(name) has saved it or the user cancels."""
        ask_name(self, title, 'Name', MAX_PROFILE_NAME, current, save)

    def new_profile(self):
        profile = Profile(uuid4().hex, 'New')

        def save(name):
            profile.name = name
            return self.save(lambda config: config.profiles.update({profile.id: profile}), f'Created “{name}”', choose=profile.id)
        self.ask_name('New profile', save)

    def rename(self):
        identifier = self.chosen

        def present(config):
            profile = config.profiles.get(identifier)
            return profile and profile.name
        seen = present(self.editor_window.config)

        def save(name):
            nonlocal seen

            def change(config):
                config.profiles[identifier].name = name
            if self.save(change, f'Renamed to “{name}”', seen=(present, seen), choose=identifier):
                return True
            seen = present(self.editor_window.config)
            return seen is None  # Deleted elsewhere: there is nothing left to rename.
        if seen is not None:
            self.ask_name('Rename profile', save, seen)

    def duplicate(self):
        original, identifier, rules = self.chosen, '', []

        def change(config):
            nonlocal identifier, rules
            config, identifier, rules = duplicate_profile(config, original)
            return config

        def read(config):
            return config.profiles.get(original), [rule for rule in config.rules if rule.profile == original]
        if (original in self.editor_window.config.profiles
                and self.save(change, seen=(read, read(self.editor_window.config)), failed='Cannot duplicate profile')):
            self.choose(identifier)
            self.add_drafts(rules)
            self.editor_window.show_profiles()
            self.editor_window.say(f'Profile copied; {counted(len(rules), "window rule")} copied, turned off.')

    def delete(self):
        identifier, config = self.chosen, self.editor_window.config
        profile = config.profiles.get(identifier)
        if profile is None:
            return
        # An unfinished row may not parse as a Rule yet. Check its owner
        # directly and keep drafts for the other profiles intact. A saved rule
        # whose removal is not saved yet still uses the profile, too.
        if (any(self.rules.owner(row) == identifier for row in range(self.rules.rowCount()))
                or any(rule.profile == identifier for rule in config.rules)):
            QMessageBox.information(self, 'Profile is in use',
                                    'Remove this profile’s window rules and save the rules before deleting it.')
            return

        if used := uses(config, identifier):
            shown = used[:USES_SHOWN] + ([f'and {len(used) - USES_SHOWN} more'] if len(used) > USES_SHOWN else [])
            QMessageBox.information(self, 'Profile is in use', plain(
                f'“{profile.name}” can be deleted once nothing uses it any more. It is\n\n' + '\n'.join(shown)))
            return

        def change(config):
            del config.profiles[identifier]
        buttons = QMessageBox.StandardButton
        if QMessageBox.question(self, 'Delete profile', plain(f'Delete {profile.name}?'),
                                buttons.Yes | buttons.No, buttons.No) != buttons.Yes:
            return
        if self.save(change, f'Deleted “{profile.name}”', seen=(lambda config: config.profiles.get(identifier), profile)):
            self.editor_window.forget_tuning(identifier)

    def make_default(self, model, identifier):
        """Use this profile on a mouse when no rule matches."""
        config = self.editor_window.config
        before, seen = config.defaults[model], (lambda config: config.defaults[model], config.defaults[model])
        if identifier == before:
            self.save(None, seen=seen)
        elif identifier in config.profiles:
            self.save(lambda config: config.defaults.update({model: identifier}),
                      f'“{config.profiles[identifier].name}” is the default on the {MODEL_NAMES[model]} now',
                      seen=seen, undo=lambda: self.make_default(model, before))
        else:
            self.editor_window.say(f'That profile was deleted in the meantime. The default on the {MODEL_NAMES[model]} is still '
                                   f'“{config.profiles[before].name}”.', error=True)

    def export_profile(self):
        identifier = self.chosen
        suggested = self.editor_window.config.profiles[identifier].name.replace('/', '-') + '.json'
        name, _ = QFileDialog.getSaveFileName(self, 'Export profile and linked profiles', suggested, 'JSON (*.json)')
        if name:
            try:
                # The file, not this window's copy: something else may have changed it since.
                document = export_document(self.editor_window.saved_profiles(), identifier)
                refuse_own_file(Path(name), self.editor_window.store.path)
                write_export(Path(name), document)
                self.editor_window.say(f'Exported {counted(len(document["profiles"]), "profile")} and '
                                       f'{counted(len(document["rules"]), "window rule")}.')
            except (ValueError, OSError) as error:
                QMessageBox.warning(self, 'Export failed', str(error))

    def import_profile(self):
        name, _ = QFileDialog.getOpenFileName(self, 'Import profile', '', 'JSON (*.json)')
        if not name:
            return
        reviewed = self.editor_window.config.profiles  # They decide the names and links that the review shows.
        try:
            bundle = read_bundle(Path(name))
            preview = ImportPreview(plan_import(self.editor_window.config, bundle), self)
        except (ValueError, TypeError, KeyError, OSError, AttributeError) as error:
            QMessageBox.warning(self, 'Import failed', plain(str(error)))
            return
        if not run_dialog(preview):
            return
        activate, allow = preview.activate.isChecked(), preview.allow_actions.isChecked()
        root, imported = '', []

        def change(config):
            # Planned again: the rules may have changed while the review was open.
            nonlocal root, imported
            plan = plan_import(config, bundle)
            result = plan.configuration(activate_rules=activate, allow_actions=allow)
            root, imported = plan.root, result.rules[len(config.rules):]
            return result

        if self.save(change, seen=(lambda config: config.profiles, reviewed), failed='Import failed'):
            self.choose(root)
            self.add_drafts(imported)
            self.editor_window.show_profiles()
            self.editor_window.say(f'Imported {counted(len(bundle.profiles), "profile")} and {counted(len(imported), "window rule")} '
                                   f'({sum(rule.enabled for rule in imported)} on).')

    # ---- window rules ------------------------------------------------------------------------
    def add_drafts(self, rules):
        """Show rules that were just saved with a profile, next to a draft that may hold unsaved ones."""
        self.rules.add_rules(rules)
        self.show_rules()

    def add_rule(self, rule=None):
        rule = rule if isinstance(rule, Rule) else None  # QPushButton.clicked passes a boolean.
        row = self.rules.add_rule(rule, profile=self.chosen)
        self.show_rules()
        self.rules.setCurrentCell(row, 1)
        self.rules.setFocus()

    def remove_rule(self):
        row = self.rules.currentRow()
        if row >= 0 and not self.rules.isRowHidden(row):
            self.rules.removeRow(row)
            self.show_rules()

    def valid_rules(self):
        """The rule table as rules. None after showing what is wrong with the first row that is not one."""
        self.rules.finish_typing()
        try:
            return self.rules.rules()
        except ValueError as error:
            if self.rules.invalid_cell is not None:
                row, column = self.rules.invalid_cell
                self.show_rule_owner(self.rules.owner(row))
                self.rules.setCurrentCell(row, column)
                self.rules.scrollTo(self.rules.currentIndex())
                self.rules.setFocus()
            QMessageBox.warning(self, 'Invalid rule', plain(str(error)))
            return None

    def save_rules(self):
        """Save the rule table; False when it was not saved."""
        draft = self.valid_rules()
        if draft is None:
            return False
        # The draft stays in the table and its starting point stays as loaded until a save succeeds,
        # so a conflict can still tell the draft from the rules it started from.
        if not self.editor_window.write_rules(draft):
            return False
        self.editor_window.show_profiles()
        self.editor_window.say('Window rules saved.')
        return True

    def preview_rules(self):
        draft = self.valid_rules()
        if draft is None:
            return
        config = deepcopy(self.editor_window.config)
        config.rules = draft
        try:
            config.validate()  # Such as a rule whose profile was deleted elsewhere.
        except ValueError as error:
            QMessageBox.warning(self, 'Invalid rule', plain(str(error)))
            return
        dialog = RulePreviewDialog(config, self)

        def load_windows():
            if not self.editor_window.load_applications(dialog.set_windows, dialog.windows_failed):
                dialog.windows_failed('Another application list is still loading; retry shortly')
        dialog.load_windows_requested.connect(load_windows)
        run_dialog(dialog)

    def choose_application(self):
        identifier = self.chosen  # Another profile may be chosen while the list loads.
        self.editor_window.load_applications(
            lambda windows: self.applications_loaded(windows, identifier),
            lambda error: QMessageBox.warning(self, 'Cannot list applications', error))

    def applications_loaded(self, windows, identifier):
        dialog, window = ApplicationPicker(windows, self), self.editor_window
        if not run_dialog(dialog):
            return
        if identifier not in window.config.profiles:
            window.say('The profile was removed in the meantime; no window rule was added.', error=True)
            return
        try:
            rule = dialog.rule(identifier)
        except ValueError as error:  # A window title can be longer than a rule may be.
            window.say(f'No window rule was added. {error}.', error=True)
            return
        self.show_rule_owner(identifier)
        self.add_rule(rule)
        window.say('Window rule added. Choose Save rules to use it.')
