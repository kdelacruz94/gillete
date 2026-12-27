# Architecture

Gillete is two programs that share a configuration:

- **The service** (`gillete daemon`) takes over the mice, translates their input
  and is the only program that talks to a mouse it has taken over.
- **The editor** (`gillete gui`) edits the profile file and asks the service for
  everything else. It talks to a mouse directly only from the panel in
  `gui_hardware` (saved assignments and macros, stored DPI and polling), and only
  while the service has not taken that mouse over.

```text
 mouse ──hidraw──▶ input_stream ─▶ runtime ─▶ engine ─▶ macros ─▶ uinput ─▶ desktop
   ▲                                             ▲
   │ settings, mode                              │ active profile
   │                                             │
 hid / driver_mode ◀── device_session ◀── supervisor      focus ◀── Hyprland
                                                 ▲          ▲
                                                 │          │ config_publisher ◀── profiles.json
 editor, tray, bar, CLI ──control.sock──▶ control_server ─▶ service
```

## What happens to one press

1. `mouse_inputs` holds the mouse's event nodes exclusively, so the desktop sees
   nothing from it directly. `input_stream` reads the raw reports, because only
   they tell every button apart.
2. `reports` turns the bytes into a `Frame`: which controls are down, motion and
   wheel pulses. Anything it does not know ends the session instead of being guessed.
3. `runtime` compares frames and calls `engine.press` and `engine.release`.
4. `engine` picks the layer, finds the action in the profile and plays it. Each
   kind of action has one method, listed in the `PLAY` table. With Inter-Device
   HyperShift, `Daemon.other_mouse_shifted` tells it that the other mouse's
   trigger is held, and `hypershift.availability` asks for no trigger here.
5. `macros` runs timed steps as cancellable tasks. Its `KeyLedger` knows who
   holds which key, so two sources can hold the same key and every stop releases
   exactly what is still down.

## The service

`service.Daemon` owns the parts and connects them; it holds no logic of its own
beyond start, stop and the command list.

| Part | Decides |
| --- | --- |
| `supervisor` | when a mouse's session starts, stops and is retried |
| `device_session` | the setup steps of one mouse, and undoing them in reverse |
| `mode_watch` | whether the mouse is awake and still in driver mode |
| `focus` | which profile a mouse uses, from the focused window, rules and pins |
| `config_publisher` | when an edited profile file takes effect; a bad one never does |
| `desktop_session` | suspend, resume and whether this login session is active |
| `mode_recovery` | returning mice to normal mode after a crash, or when their session could not before the service stopped |
| `emergency_guard` | keeping the stop shortcut bound while a mouse is taken over |
| `startup_choices` | enabling the saved mice once the desktop is ready |
| `service_settings` | commands that change a mouse setting or preference |
| `service_status` | the status document |
| `control_server` | the private socket: one JSON line in, one out |

A session that ends reports one failure. `session_errors` says what kind it is,
and the supervisor turns that into a retry with backoff, a wait for the next
input, or giving up with a visible error. The kinds a mouse command can fail with are
in `protocol`: `unreachable_error` (no answer), `DamagedReply` (an answer that cannot be
read, so the mouse is there) and `ModeNotHeld` (it restarted while being taken over)
are all tried again; an answer that contradicts what was asked is not. What a mouse lacks
and what could not be read are kept apart: `mouse_snapshot.Snapshot.unread` holds the
error of a read that got no good answer. Such a snapshot is not reused, and a profile that
needs the missing part makes the session start over instead of giving up. The kernel
announces a plugged-in mouse before udev has given the user access to its nodes:
`hotplug.Arrivals` knows how long each mouse has been there, so that denied access just
after that is waited out.

**Threads.** Everything runs on one asyncio loop. Calls that can block (hidraw,
file writes, D-Bus) go to worker threads, one at a time per mouse behind
`io_lock`. `system_bus` runs a GLib thread per bus connection and hands events
to the loop. What must outlive a reconnect, such as when the polling rate was last
written, belongs to the supervisor and is lent to each session. A loop that does its work again after a notice waits in
`wakeups.woken`, so that a notice arriving during the work is not lost.

**The log** goes to stderr. `service_log` marks each line with its priority, so
`journalctl -p warning` finds what went wrong.

**What the parts use:**

| For | Modules |
| --- | --- |
| finding a mouse | `devices`, `hotplug`, `activity` (someone moved a mouse that has no session), `descriptors` (how long its reports are, which tells the interfaces of the V3 on its cable apart) |
| reading reports | `input_stream`, `reports`, `raw_keyboard` (the two kinds of key report) |
| a session | `device_controls` (DPI and wheel changes from a button), `profile_polling` (a profile's polling rate), `profile_activation` and `device_action_support` (whether the mouse can play a profile), `stored_actions` and `stored_native` (what a button without an assignment does), `applications` (starting an installed app), `battery`, `control_trace` (a record for the hands-on checks) |
| typing keys | `keyboard_map` and `function_keymap` (F13 to F24 on the virtual keyboards) |
| the stop shortcut | `emergency` (binding it in Hyprland), `stop_shortcut` (which ones are possible) |
| the desktop | `hyprland_ipc`, `system_bus`, `sleep_watcher` (suspend, from logind), `notifications` |
| noticing an edited file | `inotify_watch` |
| what the user is told | `profile_status` (one line for each mouse), `diagnostics` (what is missing before a mouse can be used) |

## Rules the code keeps

- **A write can always be undone.** Every change to a mouse goes through
  `journaled_write` (settings) or `onboard` and `native_profile_transaction`
  (saved assignments and macros): original bytes to a journal on disk, write, read
  back, and restore if they differ. `recovery` can finish any journal later.
- **A write is never repeated on a guess.** A lost reply means "unknown", and the
  journal stays until a read has settled it. What the service changes by itself, a saved
  DPI put back or a profile's polling rate, the next session reads and changes again. A
  DPI or wheel step from a button is pressed again. Neither leaves anything to restore
  (`journaled_write.by_itself`).
- **Input is not taken over halfway.** The emergency stop, focus tracking and
  suspend tracking must work first. Losing one holds presses back at once and gives
  the mice back, for the stop shortcut once it could not be bound again
  (`emergency_guard.give_back`); a mouse that is not in use is given back at the supervisor's next
  pass, within a minute.
- **Unknown means stop.** Unknown reports, firmware, stored actions and settings
  are refused or left alone, never replaced with a default.
- **Files are replaced, never edited** (`durable`): written beside the target,
  flushed, then renamed. A save is refused when the file on disk is not the one the
  edit started from, by its revision or by its contents.
- **The socket trusts only its owner.** It lives in the user's runtime directory
  with mode 0600, and the server checks the peer's user ID as well.

`tests/test_architecture.py` enforces the shape: no import cycles, no use of
`gillete.lab` by the app, no Qt in the service and no module over 1,200 lines.

## The editor

`gui_app` starts one editor per profile file. The default window is `gui_a` with
one module per page; `gui` is the classic window. What both do is written once:

- `gui_editor_window.EditorWindow` is the base of both windows. It owns the panels,
  loads the profile file and saves every edit; `window.config` is always what the
  file holds, never a draft. An edit is a function that takes the saved profiles
  and returns the changed ones, and `commit` saves it. If the file changed
  elsewhere in the meantime, `commit` loads it and makes the edit again; it refuses
  only when what the user was looking at (`seen`) is what changed. `edit_profile`
  does this for one profile and offers Undo.
- `gui_editor_window.OpenEdit` is an edit that is open in a dialog. A dialog gets it
  as its `commit`: when saving is refused, the dialog says why and stays open with
  everything that was entered.
- `gui_profile_actions.ProfileActions` has the actions on profiles and rules (new,
  copy, import, preview and so on). The classic window and the Profiles page mix it in.
- `gui_widgets.Problem` is the line in a dialog that says what is wrong. It is read
  out by a screen reader, and the dialog moves the focus to the field to correct.
- `gui_widgets.report` shows how an operation went and has a screen reader say it.
  `FocusReturn` gives the keyboard focus back to a control that was disabled while
  its request was running. `run_dialog` shows a dialog and deletes it afterwards.
- `EditorWindow.unsaved` lists what has changes that are not saved or applied; quitting
  asks about them. A card keeps such changes when its mouse goes away.
- Nothing starts over from a missing profile file. `saved_profiles` then gives the profiles the
  window holds: a reload keeps them, an export has them, and the next edit or pin saves them
  all again. The service keeps the profiles it has loaded (`ConfigPublisher.read_changed`), and
  it and `profile_selection` refuse a pin without a file (`ProfileStore.read_for_pin`).
- `EditorWindow.in_sight` sets how often the window asks for the status: every second, or
  every 30 seconds while it is in the tray or minimized.
- `gui_rules.RulesTable` is the rules table with its unsaved draft.
- `run_dialog` also sizes the dialog (`gui_widgets.fit`) so that its text fits at any
  font size. `gui_review.review_page` makes a review dialog: a page that scrolls, above
  buttons that stay. `tests/test_dialog_sizes.py` opens each dialog in three font sizes.
- `gui_widgets.Table` is the base of every table: Tab leaves it, Enter opens a row, and
  `menu_requested` names the cell a menu is for, by mouse or by key.
  In a page that scrolls, `keep_in_sight` says how many rows it shows at least.
  `ComboBox` and `SpinBox` there are used instead of Qt's own, whose values change when
  the page is scrolled over them; a test refuses the others. `ScrollArea` is a Tab stop
  only while there is something to scroll.
- `tests/test_keyboard_reach.py` walks the pages and dialogs of both windows with Tab and
  compares pictures: each stop must have a name and a visible ring. A new dialog is added
  to the lists there.
- Qt reads `&` in a label as a shortcut: a name someone typed goes through
  `gui_widgets.literal` first.
- `profile_selection.change_preferences` saves a preference through the service, or
  in the file when the service is stopped.

| Area | Modules |
| --- | --- |
| Starting | `gui_app`, `gui_instance` (one editor for each profile file), `gui_jobs` |
| Both windows | `gui_editor_window`, `gui_profile_actions`, `gui_rules`, `gui_widgets` |
| Classic window | `gui`, `gui_controls` |
| Mouse tab | `gui_a_mouse`, `gui_photo`, `photo_layout`, `mapping_labels` |
| Performance page | `gui_a_dpi`, `gui_a_power`, `gui_a_extras`, `gui_a_tuning`, on `gui_a_settings_card` |
| Other pages | `gui_a_profiles_page`, `gui_a_macros_page`, `gui_a_library`, `gui_a_settings_page`, on `gui_a_pages` |
| Profile dialogs | `gui_applications` (running programs), `gui_rule_preview`, `gui_profile_transfer` (import), `gui_profile_from_mouse` |
| Action dialog | `gui_action_dialog`, `gui_macro_steps`, `gui_presets`, `gui_recording`, `gui_launch` (installed apps) |
| Mouse memory | `gui_hardware`, `gui_settings` (stored DPI and polling), `gui_standalone`, `gui_native_*`, `gui_persistence`, `gui_review` |
| Service and tray | `gui_service`, `gui_startup`, `gui_diagnostics`, `gui_tray` |
| Look | `gui_a_style`, `gui_a_parts` |

What they share with the command line, without Qt: `mapping_view` (which layer an
assignment comes from), `mapping_labels` and `shortcuts` (its wording), `profile_transfer`,
`profile_from_mouse`, `examples` (the profiles that can be added), `recorder` (a recorded
macro), `startup` (the entry that starts the editor at login) and `device_images`.

The window thread never waits for a mouse or the service: `gui_jobs` and
`gui_service` run those on worker threads and report back with signals.

## Data

| File | Module | Notes |
| --- | --- | --- |
| `profiles.json` | `profiles`, `model` | versioned; every value checked on load; revision counter, and a hash of the file in memory |
| `macros.json` | `macro_library` | separate, so older releases still read the profiles |
| `devices.json` | `device_prefs` | DPI to put back, per-profile tuning, switches |
| `~/.local/state/gillete/` | `journals`, `durable` | recovery journals, pruned once settled |
| `$XDG_RUNTIME_DIR` | `durable.runtime_directory` | sockets, the emergency stop receipt and the virtual keymaps; gone after logout |

## Where to change what

| To | Change |
| --- | --- |
| add a kind of action | in `model` `ACTION_KINDS`, `ACTION_FIELD_KINDS`, `KIND_CHECKS`, and `STANDALONE_KINDS` if the mouse can store it; `engine.PLAY`, and for one that acts while its button is held also `engine.release` and, for **Stop actions**, `engine.cancel`; for one that plays over time, `repeats` in `engine.press`, the kinds `MacroRunner.start` takes and the branch in `MacroRunner._run` that plays it; `compile_onboard.ENCODERS`; a sample in `ONE_OF_EACH` in `tests/test_action_kinds.py`; in `gui_action_dialog` `KINDS`, `HINTS`, `ROWS`, `COMPOSERS` and a `build_` and `compose_` method, its playbacks in `limit_playback` if it has a choice of them, and `refresh` and `field_to_correct` where its rows depend on each other or a mistake belongs to one of them; its wording in `shortcuts.describe`, and in `mapping_labels` where the picture needs a shorter one. An import treats it as one that acts (saved as Disabled) unless `profile_transfer.INPUT_KINDS` leaves it out; `profile_transfer.highlighted` marks the ones to look at first in its review. One that needs a button that stays pressed gets its message for the wheel in `hypershift.pulse_playback_issue` |
| add a mouse setting | its read in `power_reads`, with the command in `POWER_GETTERS` (or `hardware_extras`), its write in `power_controls`: `POWER_SPECS`, `PowerDraft`, `DRAFT_FIELDS`, `_target_bytes` and the bytes it may have in `validate_field_bytes` (or the same in `hardware_extras`); in `cli_hardware` a row in `POWER_OPTIONS` for the flag and in `POWER_REPORT` for the output (or `EXTRAS_OPTIONS`, `EXTRAS_REPORT`); one `Field` on the card. The tests need the register and its setter in `tests/fake_hardware.py` and another value for it in `ANOTHER_VALUE` in `tests/test_hardware_extras.py` |
| add a service command | a handler in `service_settings`, or in `service.queued_command`; who sends it: `cli` or a `cli_` module, or the editor: `ServicePanel.send` for a command with a mouse and a profile, `control_client.request` in a `HardwareJob` for one with settings, as `gui_a_settings_card` does. One that changes a setting on the mouse from anywhere but that setting's card tells the card with `changed_elsewhere`, as the tray does |
| change when a mouse is retried | `session_errors` (what failed), `supervisor` (when to retry) |
| change what a button report means | `reports`, with a captured report as the test |
| change what both windows do on an edit | `gui_editor_window` or `gui_profile_actions` |
| change colors or the padding inside a control | `gui_a_style`; the mouse picture draws its own in `gui_photo` and `gui_a_mouse` |
| change the space between controls | `setSpacing` and `setContentsMargins` where the page builds its layout |

## The mice

The protocol is Razer's 90-byte feature report (`protocol`), sent through hidraw
(`hid`). Taking a mouse over switches it to "driver mode", in which it reports
every button as itself instead of playing its stored assignment. That switch is
a journaled lease (`driver_mode`), so a crash cannot leave a mouse in it for
good. The V3 on its cable uses other interfaces and allows fewer writes:
`wired_routes`, `wired_transport` and `wired_backend`. Saving macros on the mouse
compares its complete state before and after (`mouse_state`, `native_state`). What a
command, a report or a stored byte means is in the tables beside the code that uses it
(`settings.SPECS`, `POWER_SPECS`, `EXTRAS_SPECS`, `reports`, `compile_onboard`); how each was
found is in [feasibility](feasibility.md) and [protocol research](remaining-protocol-research.md).

| Mouse memory | Modules |
| --- | --- |
| assignments | `hardware`, `onboard`, `bindings` (where one is stored), `compile_onboard`, `mouse_snapshot`, `persistence` (are they still there after a replug) |
| DPI, polling, lighting, wheel | `settings`, `power_reads`, `power_controls`, `hardware_extras` |
| a macro | `native_macro` (its bytes), `macro_inspection` and `macro_reads` (reading one), `macro_memory` (writing one), `native_macro_library` (finding one that is there already) |
| saving a profile with macros | `native_macro_plan`, `native_profile_support` (which mice and firmware), `native_profile_transaction`, `native_profile_review` (what the editor shows), `native_profile_undo`, `native_history` and `native_cleanup` (macros no longer used) |
| every read and write | `memory_access` (not while the service has the mouse), `read_budget` (a limit on a long read), `recorded_reads` (the V3 on its cable) |

## Tests

The suite needs no mouse, compositor or session bus. The transport, clock and file
system are passed in or patched at one place, and the hardware tests play recorded
reports and register values from `tests/fixtures/`. A test file never imports another
one. What several of them use is in `tests/`:

- `conftest.py`: what holds for every test (its own home folder, no real mice, no
  downloads, nothing left running), and the shared fixtures. `editor` runs a test
  in both windows.
- `session_helpers.py`: a mouse the service can find, and a session without one.
- `service_helpers.py`: a real session or a real service on a stand-in mouse, with
  the desktop around it.
- `mouse_helpers.py`: mice as their registers, and the V3 on its cable.
- `macro_helpers.py`: a mouse with macros saved on it.
- `lab_helpers.py`: the hands-on checks' own stand-ins.
- `gui_helpers.py`: opening an editor window, answering its questions, closing it.
- `narrowing.py`: `present()`, for a value that may be None and in this test is not.
- `fake_hardware.py`: the registers behind the settings cards.
- `fake_logind.py`: a private message bus with a logind on it.

`test_random_sequences.py` runs the whole service with both mice through random events. Its number picks
the order; give it more numbers after a change to sessions, waking or shutting down.

`test_recovery_properties.py` cuts off a change of the mouse, a lease and a save of the profiles at every step
they have, and checks that what comes next finishes it. A new kind of change gets a `Family` there. Its controls
break one rule of the code each and expect the check to fail.
