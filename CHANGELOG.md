# Changelog

Releases are numbered by the Arch package release: `gillete --version` prints
`0.1.0-26 (<commit>)` for release 26. Newest first.

## Release 26 (2026-12-26)

Tried with simulated mice only when it was packaged.

### Fixed

- **HyperShift went off while you held its button** when another window got the focus. A button that
  switches workspaces on that layer worked once per hold. HyperShift stays on now until you let go.

## Release 25 (2026-12-26)

Tried on the real mice before this was packaged, except the restore after a mouse was switched
off as a part of the running service: only its code was run on the V2.

### Added

- **Separate lift-off and landing distances on the V2**, as Synapse has them: a lift-off distance of
  2 to 26 and a lower landing distance of 1 to 25. They need Smart Tracking, so choosing them turns it on.

### Fixed

- **Smart Tracking could not be turned off on the V2**, and Gillete showed an error. The mouse confirms
  the command and stays as it is until you switch it off and on. Gillete says so now, and leaves
  Smart Tracking off after that. A change that turned it on and then failed can be undone again, too.
- **Smart Tracking was off after you switched the mouse off and on**, on both mice, and the separate
  lift-off and landing distances need it. The service now sets what you chose in Gillete again when
  the mouse is back. If you turned Smart Tracking on with an earlier release, choose it once more.

## Release 24 (2026-12-26)

The changes to the V3's settings were tried on the real mouse before this was packaged. The
ones to saved DPI, interrupted changes and the computer's sleep were not.

### Added

- **Choose which modes the V3's wheel button uses**, for example only tactile and precision
  tactile: **Wheel button uses** on Performance, or `gillete extras set --model v3
  --wheel-button-modes tactile,precision_tactile`. The mouse keeps the choice. It does not
  switch to a mode that the button skips, so the tray and the editor cannot choose it either.

### Fixed

- **Saved DPI and per-profile polling rates could be lost.** When `devices.json` could
  not be read at the start of the service, for example because it was still being
  written, the next DPI change replaced it with the defaults. The file is now read again
  as soon as it is complete, and what was changed meanwhile is added to it.
- **Changing only the polling rate** replaced the saved DPI with the one the mouse had at that
  moment. Only a DPI or stages that somebody chose are saved now.
- **A DPI chosen after an interrupted change** was lost when restoring that change was
  interrupted as well, at the moment between its two writes.
- **Mice left alone after a sleep.** When the system's login service (logind) was
  restarted while the computer slept, Gillete kept waiting for the end of that sleep
  until the next one. It now asks the new logind.
- **The V3's third wheel mode had the wrong name.** The tray, the editor and `gillete extras`
  called precision tactile "Smart-Reel", which is a separate setting. What is written to the
  mouse is the same, and `--wheel-mode smart_reel` still works.
- **The Smart-Reel level is called Sensitivity** in the editor, no longer Threshold: a higher
  level spins free more easily, not less.
- **The V3's Smart-Reel and scroll acceleration levels are 0 to 4.** Gillete offered 1 to 5: the
  mouse rejected the 5, and the 0 could not be chosen.
- **The V3's wheel button could end Gillete's control of the mouse.** On the way from precision
  tactile to tactile the mouse reports free spin for a moment. Gillete took that for a failed
  change, and undoing it failed for the same reason. It now waits up to half a second for the
  wheel mode to settle, also when the mode is chosen in the tray, the editor or `gillete extras`.
- **A second change of the V3's wheel mode right after the first could get lost.** For up to
  0.2 seconds the mouse confirms the next change without making it. Gillete sends it again now.
- **The V3's lighting effects could not be set.** Gillete wrote them to the place for temporary
  effects, saw that nothing was stored, and undid the change. They are stored on the mouse now.
- **Separate lift-off and landing distances on the V3.** The three asymmetric choices are the
  V2's; the V3 rejects them. It now has what Synapse offers: a lift-off distance of 2 to 26 and a
  lower landing distance of 1 to 25. They need Smart Tracking, so choosing them turns it on.
- **Turning the V3's Smart Tracking off** also set the lift-off distance to High, because the
  mouse does that by itself. Your distance is put back now.
- **Settings the V3's wheel does not have** are no longer offered: the browsing mode, which the
  mouse confirmed but never kept, and buttons for the next or previous HyperScroll preset.

## Release 23 (2026-12-23)

Nothing here had been tried on the real mice when it was packaged. The changes to
waking, suspending, replugging and reading a mouse need that most.

### Fixed

- **Buttons after a wake.** A mouse that came back from sleep in its normal mode
  made the whole session restart, and presses during that time were lost or did
  what is stored on the mouse. The session now stays, puts the mouse back in
  driver mode in place and only then lets presses through.
- **Lighting changes on the V3** checked their values too loosely in two cases
  (keypad backlight brightness and effect).
- Apps that ask to be started over D-Bus could fail to launch from a button.
- After a mouse battery had been critical, charging it a little and draining it
  again gave no second warning.
- A lost burst of kernel device events stopped the service from noticing
  plugged-in mice until it was restarted.
- An unreadable macro library looked like an empty one. The card now says what
  is wrong with the file.
- Another user's refused request, and a service that stops while it is
  answering, now give a clear message instead of a connection error.
- Disabling a mouse or stopping the service could hang when a setting was being
  written or the mouse was waking up at that moment.
- A lost radio link during a wake check let two threads talk to the mouse at once.
- After a reconnect the per-profile polling rate could stay at the wrong value.
- The first press of a button that was held when the link dropped did nothing.
- A program that was slow to start held up the input of both mice.
- A setting whose old value was outside the editor's range could not be put back
  after an interrupted change. Such a value now stops the change before it starts.
- In the editor, a change made elsewhere (a pin from the tray, a second editor) is
  no longer overwritten by a dialog that was already open.
- The result of a write to one mouse is shown even when you have moved to the
  other mouse's tab.
- Changes made from the tray say when they failed.
- A second press of the stop shortcut, or a second reload, that arrived while the
  first was being handled was ignored.
- A macro or turbo that is toggled on in one layer can be stopped from the other.
- Rules for a program kept matching nothing after an update replaced it while it was
  running.
- A `profiles.json` that is a symlink (a dotfiles folder) stays one when it is saved.
- A save the editor has to refuse no longer closes the dialog: it says why, and what
  you entered is still there. A change made elsewhere to something else, such as a
  pin, no longer makes it refuse at all.
- **Undo** is offered again when undoing failed.
- Keys pressed while a macro is being recorded no longer also operate the dialog.
- Saving a tuning card changes only the settings you changed, and leaves the ones
  changed elsewhere alone.
- Choosing twice in quick succession applies the last choice, also when the editor is
  closed right after.
- In a short window the mouse picture could not be scrolled to its lower buttons.
- A rule is saved with the text of a cell that is still being edited, and quitting
  asks about it.
- Quitting from the tray while a dialog is open asks you to finish it first, instead
  of dropping what was entered there.
- Changed mouse settings, profile tuning and DPI stages are kept when the mouse falls
  asleep or refuses them, and quitting asks before it drops them.
- The keyboard focus returns to the button you pressed after a mouse setting, a
  switch or a macro is saved, and DPI stages are where they look in the Tab order.
- Moving a step of a long macro took seconds.
- Dialogs stayed in memory until the editor closed.
- With a large font, some buttons and the lighting color were cut off, and the Macros page
  could not scroll.
- A profile name with HTML in it is shown as text everywhere.
- A disk that is full while a mouse is being taken over is reported as that, and the
  mouse stays in its normal mode.
- When the profiles change while a mouse is being taken over, it reconnects with the
  new ones instead of giving up.
- A wake that fails twice is tried again, and presses stay held back until the mouse
  has answered.
- `profiles.json` as a link: a change to the file it points to is noticed.
- A mouse that was plugged in again could be given up with "Permission denied",
  because the service opened it before the system had given access to it.
- A command that failed, or a disk that was full, just as a mouse was being given
  back made the service give the mouse up.
- A HyperShift viewer that stopped reading could hold up the end of the service.
- Scrolling a page with the pointer over a list or a number changed it. For a default
  profile that was saved at once.
- A mouse that disconnects while its DPI is being changed is reported, and an exact
  DPI that was typed stays until the mouse has it.
- Quitting also asks about direct DPI and polling settings that could not be saved.
- A button that switches to a profile shows the name of the profile everywhere, not its
  internal ID.
- An editor that starts at login before the desktop's tray waits for the tray, instead
  of opening its window.
- The side plate of the V3 is shown as not read until the mouse has said which one is
  fitted.
- A mouse that was busy, restarted while it was being taken over, or sent a damaged
  reply is tried again instead of being given up.
- When the stop shortcut cannot be bound, the service tries again after a second or
  two, not after a minute.
- Changing the DPI just as a mouse connected could put the old DPI back.
- After a setting that could be neither confirmed nor undone, the mouse is given back
  with that error, instead of going on in an unknown state.
- Notifications show names with `<` or `&` in them as they are, also on desktops that
  do not read markup.
- A mouse that keeps reconnecting no longer has its per-profile polling rate written
  more often than every ten seconds.
- With one mouse connected twice (its receiver and its cable), the service looked for
  devices twice a second. It now waits until one is unplugged.
- An action that only the software needs, such as a DPI change, can be saved before the
  mouse has been read.
- Applying a power preset keeps your other unsaved changes on the card.
- Tab can be recorded in a macro.
- An `&` in the name of a profile or a macro is shown.
- The preview of an imported profile shows invisible characters in commands and text.
- Dialogs are as large as their text needs at any font size, and the long reviews scroll
  while their buttons stay in view.
- A setting that could be neither confirmed nor undone just as its mouse was being given
  back is now reported.
- A mouse that is unplugged while it is being opened is waited for, not given up.
- Soon after the computer was started, a press from just before the service took a mouse
  over could do what another button does.
- Opening a macro with thousands of steps took seconds.
- Why a DPI change was refused stays on the card when the mouse falls asleep, and the
  card says when a DPI or stages you entered are not on the mouse yet.
- A power or sensor setting that was saved while the mouse fell asleep is no longer
  called not applied.
- A service command that has to wait says so.
- A native macro save or cleanup that was confirmed is carried out for the mouse that was
  reviewed, also when the page shows the other one by then.
- Copying a button to the other mouse, or assigning it the macro it already plays, says
  so when nothing changes.
- One damaged or missing reply while a mouse was being read at the start could switch
  that mouse off with "needs attention". It is read again.
- A per-profile polling rate the mouse refused is tried up to three times, and the error
  goes away when it was accepted.
- A damaged reply to a settings read is reported, not shown as a setting the mouse does
  not have.
- With `profiles.json` as a link, **Start with desktop** started Gillete with the macros
  and device settings beside the linked file instead of its own.
- A power preset that was refused, or chosen after the mouse had slept, keeps the other
  changes on the card.
- A classic window opened from the tray updated only every 30 seconds.
- The button list is as wide as its text needs, and in a narrow window the mouse picture
  scrolls sideways too.
- The rule preview gives the keyboard focus back after it has listed the running
  programs, and says how that went.
- Quitting from the tray opens the window when the rules cannot be saved.
- The preview of an imported profile shows invisible characters in names and rules, too.
- After ten days without a suspend or a restart, the clean-up of `/tmp` could remove a
  file the service needs, and the mouse was switched off. The file is now kept in the
  runtime folder of the login and made again when it is gone.
- Changing a custom keymap in the Hyprland settings switched the mice off. They reconnect
  with the new one.
- A V3 whose side plate could not be read was given up at the first press on a plate with
  two buttons. It reconnects and reads the plate again.
- A late reply about one lighting zone could be taken for the next zone.
- In the classic window, the Menu key and Shift+F10 opened the menu of the row below the
  current one. The menu names the button now.
- When the profiles file is removed while the editor is open, the next change or pin saves
  the profiles on the screen again, instead of starting over with an empty file, and an
  export has them. A pin from a button or the command line is refused while there is no
  file.
- **Undo** is no longer offered on an imported profile for an edit of a deleted one, and
  deleting a profile also removes its polling rate and pointer speed.
- Alt+L works from the top bar, too, and the top bar grows with the font.
- A captured shortcut, a search without a result and a new notice on a mouse's page are
  read out by a screen reader.
- The classic window says what a button does now when it was changed elsewhere meanwhile.
- A build that failed no longer makes the next one say that the package is from another
  commit.
- A mouse that does not answer just as the service stops is tried three times more, and
  the log says when it may still be in the service's mode.
- The notification about a profile names the one the mouse switched to and says correctly
  whether it is pinned. Editing the profile in use no longer sends one.
- An import whose profiles were changed elsewhere during the review is refused, instead of
  being saved under a name that the review did not show.
- A mouse that is being reconnected is read out once by a screen reader, not every second.
- With hundreds of window rules, the rule table froze the window for seconds.
- Mistakes in a window rule are reported with its number in its profile.
- After Hyprland crashed and was started again without a new login, the service did not
  find the new one, because the old one had left its socket behind. No mouse was remapped
  until the service was restarted. The status and the log now say why Hyprland cannot be
  followed, and presses wait until the stop shortcut is bound in the new one.
- When the radio link dropped and came back while a mouse was being woken, a press could
  do what another button does.
- A V3 that was put on its cable with the receiver still plugged in was shown as asleep.
- A mouse that woke up while its page was hidden kept showing "asleep" on its DPI card.
- Startup mice and the stop shortcut that were changed elsewhere are not overwritten: the
  editor says so, and saves yours when you choose Save again.
- A rule made from a running program goes to the profile it was asked for, also when
  another one was chosen while the programs were listed.
- A slot that was read can still be backed up after the mouse was unplugged.
- A pin that waits for a busy service says what happened, not "TimeoutError" or nothing.
- Holding more side buttons than the mouse can report at once, as when gripping it, switched
  the mouse off until it was enabled again.
- When Hyprland did not take the virtual keyboard's keymap, disabling the mouse or stopping the
  service could wait for a minute and a half. It now takes five seconds.
- A stop that was asked for while the service was still taking a startup mouse over could be
  followed by another try.
- The review of an import can be scrolled to the end of a long command and lists what a macro
  does, not only how many steps it has. The action has the most room.
- A `profiles.json` that was changed by a text editor or a synchronized folder is no longer
  overwritten by a window that was open. The change counts also when `revision` is the same.
- Trying another kind of action in the dialog and going back keeps the playback and the timing
  you had set.
- A button's menu that was open while another profile was chosen changed that other profile.
- When a mouse came back without reporting every setting, what you had entered for the missing
  ones was dropped. It is kept until the mouse reports them, and the card says so.
- Quitting right after **Start service** failed says so.
- **Capture…** stored the wrong key on keyboards with another layout than US.
- A text with a character that cannot be saved is refused with a message that says so.
- A mouse whose battery was already low when it connected gave no warning.
- A mouse that fell asleep just while its per-profile polling rate was being written was given
  up. It reconnects.
- A profile that needs a setting the mouse had not given yet was refused until the mouse
  reconnected for another reason, and the other mouse did not get the change either.
- Switching to a profile with another polling rate before a mouse that was off has been moved
  no longer shows an error.
- A program that starts no longer clears the error another button had reported.
- Notifications that come faster than the desktop answers replace each other, too.
- A `profiles.json` that is put in place while a window without one is open is no longer
  overwritten.
- Closing the window to the tray works while a mouse is being changed.
- **Pin this profile** is offered while the service is stopped or the mouse is not in use, too.
- A mouse that lost its link, or was unplugged, just while the service put its DPI back or set
  a profile's polling rate was given up, and a journal was left to restore. It reconnects, and
  the change is made then.
- **Save to Mouse** and a restore from a journal are refused while the service is between two
  tries to reach that mouse. The service went on with the buttons it had read before.
- Confirming an assignment or a default profile that was replaced elsewhere in the meantime
  closed the dialog without a word. The editor says so.
- With the keyboard, every step through a **Default profiles** list was saved. The keys open
  the list now, and only what you choose there is saved.
- How **Copy to** the other mouse went is said in the dialog too, not only behind it.
- A sleep time, low-power threshold or lighting level that another program set is shown as it
  is. The card rounded it, and the rounded value could not be applied.
- A pin from the tray no longer closes a rule cell you are typing in.
- The tray menu follows the service while it is open. With the window hidden, it could show a
  state half a minute old.
- The heading of a profile names every condition of its first rule, and says when the profile
  is a default as well.
- `gillete extras` shows the scroll acceleration level also when the switch could not be read.
- With **Inter-Device HyperShift** on, a mouse without a HyperShift button of its own was still
  refused, and dropped when such a profile was saved while it ran. The other mouse's button counts now.
- When `profiles.json` was moved or deleted while the service ran, both mice silently went to an
  empty default profile. They keep the profiles they have, and the editor says what happened.
- A pin that met an edit saved at the same moment was refused. It is made on what the edit saved.
- `gillete` commands spell out control characters in a profile name instead of sending them to
  the terminal.
- Enter in a field of the action dialog saves. With **Launch program** it opened a file chooser.
  Enter on a button there presses that button.
- Holding Enter while capturing it could press **Save** as well.
- Closing a message with **Undo** or **Dismiss** gives the keyboard focus back to where it was.
- A name for a profile or a library macro that could not be saved is offered again, not lost.
- Why a profile can't be deleted is said with the names of what still uses it.
- When another program bound the stop shortcut while a mouse was in use, or Hyprland kept refusing
  it, every click was held back without a word. The mice are given back now, with a notification.
  The mouse's page, **Background service** and the log say why.
- A mouse that lost its link just as a button changed its DPI was given up. It reconnects.
- A startup mouse that could not be enabled after three tries is reported in a notification.
- Linking the X and Y DPI replaced a DPI you had just typed with the one of the selected stage.
- A recording, a macro from the library and built steps no longer replace steps that are saved
  nowhere without a question.
- Enabling or disabling a mouse and starting or stopping the service are confirmed, and the keyboard
  focus goes to the button that undoes it. An Enable that still waits for the mouse says that it waits.
- Reloading Hyprland four times in two minutes, as while editing its configuration, switched the mice
  off although each reload had been repaired. Only losses in a row count now.
- One damaged reply to the check of a mouse whose button is held down ended the session and let go of
  the button. The mouse is asked again first.
- A mouse that got another device number while it was being opened was given up. It is looked for again.
- After a quick switch between consoles the service could take the desktop for inactive when it was not,
  or the other way round.
- A startup mouse choice or stop shortcut that you had changed but not saved overwrote one that was saved
  elsewhere, when the window had loaded that one in between. The editor says so first now.
- A profile whose window rule was only removed in the table, not saved, could not be deleted, and the
  message did not say why.
- When the profile you were editing is deleted elsewhere, the page shows the one the mouse uses, and says
  so. It showed the first in the list.
- After a macro was added or removed, the selection on the Macros page could be on another macro.
- The review of an import with a command megabytes long froze the window. It shows both ends of it.
- With hundreds of profiles that have a polling rate or pointer speed of their own, the file with these
  settings could grow larger than the service reads.
- `gillete --version` stays on one line in a narrow terminal.
- Every window, message and preview calls a button by the same name. The classic window and some previews
  said "Dpi Up", "Top front" or "Rear index".
- A screen reader hears why the main button of a dialog cannot be used.
- After a change from the tray, or one that was saved but could not be read back, the cards with the
  mouse's settings went on comparing with the old values: they said that nothing had changed, and the
  old value could not be put back. They show what the mouse has now, or ask to read it again.
- A tray change that was saved but not confirmed was reported as "not changed".
- **Cancel** and Escape in the action dialog and in **Standalone mappings** ask before they drop recorded
  steps, a typed text or changed choices.
- Disabling a mouse that was only waited for takes "Mouse not connected" away, too.
- **Stop actions** while the service was starting a mouse at login did not stop that start.
- A service that is stopped gives the mice back at once, also when a client is still waiting for an answer.
- A mouse is no longer opened before the system has made all its device nodes. That cost five seconds.
- A mistake in a rule's priority is named as that, also when the rule has no condition yet.
- A rule from a program whose window title is thousands of characters long is refused with the reason.
- **Undo** of a default profile that was deleted meanwhile says so.
- A pin from the tray while the editor asked about changed window rules was not shown.
- **Edit** on the Macros page said that the mouse had to be read, when it had been.
- The review of an import shows how a very long macro ends, not only how it starts.
- With a large font, the list of mice in the window rules read "Naga V" for both.
- A layer with a HyperShift button that toggles said to hold that button.
- **Undo** could save a HyperShift layer that nothing can reach any more, which the service refuses, and
  could replace an assignment made elsewhere while the question about changed window rules was open.
- A recording or a library macro asks before it replaces chords that were typed and not built.
- **Cancel** and Escape also ask before they drop a typed command or address, changed DPI and polling settings,
  and what was chosen for a profile made from the mouse.
- An imported profile whose name hides or reorders characters keeps the spelled-out name the review shows.
- A mouse that reconnected while the service looked for mice could show its old error for up to a minute.
- When Hyprland does not answer while another console is in front, the mouse waits for the desktop to come
  back. It was given up.
- When a change to a mouse failed halfway and could not be taken back, the editor said that nothing had changed.
- A mouse setting changed from the tray while a card waited for an answer that did not come left the card
  with the old values.
- An export, or the backup of a slot, could be saved over `profiles.json`, `macros.json` or `devices.json`.
  Gillete refuses that, and a name in the folder of the recovery records.
- Text typed in a cell of the macro steps that was still open did not count as a change, so that closing the
  dialog or loading another macro dropped it without a question.
- A library macro or a recording replaced steps that had just been built without a question.
- What the tray menu did (a pin, **Stop actions**, taking over a mouse) was only shown in the window. With the
  window hidden, the tray shows it.
- With a control character in the path of the profiles file, or an `=` in the path of Python, the editor did
  not open. Only **Start with desktop** is refused.
- When only one of two changes to a profile's tuning could be saved, the message says so.
- The button for the next or previous HyperScroll preset could step to a sixth preset that does not exist, after
  the mouse had once not answered.
- The service could keep one file open when it was stopped while it asked logind to wait.
- `gillete recover` and **Restore from journal…** could undo a setting or a button that was changed again after an
  interrupted write. They keep the newer value and name it.
- One reply of the wrong length from a mouse switched it off with "needs attention". It is tried again.
- The profile in use could not be pinned in the default window while it was chosen automatically.
- The tray of the classic window showed the internal ID of a profile instead of its name.
- Why the tuning of a profile was not saved could disappear when the card finished reading the mouse. It has its own
  line now, and reading a card again says so when that dropped changes you had not applied.
- After a wrong macro step was corrected, a message about the typed chords put the focus on that step.
- The reason the service refused a request could be replaced by "Waiting for the background service".
- In the classic window with a large font, the header "Physical control" was cut off, and the arrows beside the
  tabs could hardly be seen.
- With hundreds of window rules, every key typed in the rule preview froze it for seconds.
- A service that runs but gives no status, for example because it uses another profile file, was called not
  running, without a reason. The details, the mouse's page and the top bar say what is wrong. After **Stop service**
  they say when it has stopped.
- The desktop's own shortcut to close a window ended a macro recording and dropped it without a word. The recording
  goes on until F12 or **Discard**.
- A message shown from the tray lost whatever looked like HTML in the name of a profile.
- What a standalone choice does, and which profile the rule preview predicts, is read out by a screen reader, and the
  small mouse pictures on the Profiles page have names.
- A damaged recovery record could keep a mouse from being given back, or a settings change from ending.
- A change to one mouse could fail when the service cleaned up the records of the other at that moment.

### Changed

- The guide and the profile tuning say that a profile without a polling rate leaves the mouse at the last one.
- A notification says when a HyperShift layer that was toggled on goes off because another window got the focus.
- The battery card no longer repeats the polling rates, which the DPI card and the profile tuning below it show.
- The package's udev rule gives the `input` group access to `/dev/uinput`, so that a
  fresh installation can send input without a rule of your own. It takes effect after
  the computer is restarted.
- A desktop notification says when the service gave up on a mouse, and the editor says
  when the service does not start. After five failed starts in five minutes systemd
  stops trying.
- `journalctl -p warning` shows only what went wrong.
- An error in the action dialog is read out by a screen reader, names the macro step,
  and moves to the field to correct.
- The outcome of saving, reading or changing a mouse setting is read out, too.
- The keyboard focus has a clear ring on every control, and text and rows follow the
  system's font size.
- The layer of a button without HyperShift is called **Standard** everywhere.
- The current table cell and a page that scrolls show the keyboard focus, lists say
  their name to a screen reader, and the focus returns after the running programs
  have been listed.
- `--profile` takes a profile's name as well as its ID, and the reports show names.
- The **Feature validation** tab of the classic window says what has been tried on the real mice, in the same words as
  the README.
- `--product` explains the IDs it accepts, and `--smart-dim` what its choices do.
- Making, renaming and deleting a profile or a library macro, saving steps to the
  library and choosing a default profile are confirmed; a new default has **Undo**.
- Enter edits a cell of the window rules and picks a running program.
- The service asks logind to wait (five seconds at most) until the mice are back
  in normal mode before the computer sleeps.
- `gillete` commands say that the service is not running and how to start it.
- Check boxes have a visible outline and tick, and fields a clearer border; every
  control has a name for screen readers, and labels are tied to their fields.
- Tables work with the keyboard: Tab leaves the table and Enter opens a row.
- Error messages stay until dismissed or replaced by the next message, and all messages are read out by a screen
  reader.
- The classic window has Undo, and warns about HyperShift changes that cannot work,
  as the default window does.
- A notification setup that does not work is logged once.
- Pinning a profile, or going back to automatic, is confirmed.
- All hands-on hardware probes moved to `gillete.lab`, for example
  `python -m gillete.lab.dpi_probe`.

### Development

- The session, service, command line, action dialog and page modules were split,
  and both windows share one base; no module imports in a circle, and a test keeps
  it that way.
- CI covers Python 3.11 and 3.14. Development and build tools are pinned with
  hashes.
- What several test files use moved to helper modules, listed in
  `docs/architecture.md`. No test file imports another one, and a test keeps it that way.
- A test that opens an unexpected message box, leaves a window polling or leaves an editor
  window behind fails.
- A seeded test runs the whole service with two simulated mice through random presses, sleep, replugs, suspends,
  commands and lost replies, and checks that nothing is left pressed, open or in the service's mode.
- The package is built in a folder of its own also when `makepkg.conf` or `BUILDDIR` names another, so that no source
  of an earlier build gets into it.
- The README became a short start page; the details moved to `docs/user-guide.md`,
  `docs/architecture.md` and `docs/hardware-checks.md`.

## Release 22 (2026-12-19)

- The Noctalia bar shows one battery reading, with both mice on hover.

## Release 21 (2026-12-19)

- Hides the battery chemistry setting on a V2 whose firmware does not have it.

## Release 20 (2026-12-19)

- Desktop notifications for profile, DPI, HyperShift and low battery.
- V3 lighting and settings reads are more tolerant; fewer wakeups on the computer.

## Release 19 (2026-12-19)

- Fixes V3 lighting and Smart-Reel readbacks, and the lift-off setting.

## Release 18 (2026-12-19)

- V3 lighting effects, HyperScroll, sensor calibration and side-plate detection.
- V2 battery chemistry.
- Saved macro library, text snippets, on-the-fly DPI, sensitivity clutch, shared
  HyperShift between mice, and per-profile polling rate and pointer speed.

## Releases 14 to 17 (2026-12-19)

- Sleep, low-power, polling and lighting settings with journaled writes.
- Per-profile polling rate that limits writes to the mouse.
- Much less radio traffic: a sleeping mouse is left alone.

## Release 13 (2026-12-18)

- Battery levels in the editor and on the Noctalia bar.

## Release 12 (2026-12-15)

- Checks chords and macro steps by the key they produce.

## Release 11 (2026-12-11)

- The editor previews the HyperShift layer while the button is held.

## Release 10 (2026-12-11)

- Redesigned editor pages, search, and protection for unsaved changes.

## Release 9 (2026-12-11)

- Fixes for saving profiles, recovery, waking and editing.

## Release 8 (2026-12-10)

- The session survives a mouse's sleep. DPI card, and the DPI is put back on
  reconnect.

## Releases 5 to 7 (2026-12-05 to 2026-12-07)

- The fixes from the first full review: recovery after a crash, one service unit,
  journals, hermetic tests, CI and an operations guide.

## Release 4 (2026-12-05)

- The redesigned window became the default.

## Releases 1 to 3 (2026-11-28 to 2026-12-03)

- First installed releases: remapping, HyperShift, macros and turbo, program
  rules, saving to the mouse, and recovery after a login or a lost receiver.
