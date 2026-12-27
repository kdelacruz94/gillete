# Gillete user guide

What each part of Gillete does, by topic. To install it and take over a mouse
for the first time, start with the [README](../README.md). When something does
not work, see [Operating Gillete](operations.md).

- [The window](#the-window)
- [Profiles and program rules](#profiles-and-program-rules)
- [Assigning buttons](#assigning-buttons)
- [Macros, turbo and text snippets](#macros-turbo-and-text-snippets)
- [HyperShift](#hypershift)
- [DPI, polling rate and pointer speed](#dpi-polling-rate-and-pointer-speed)
- [Battery and power saving](#battery-and-power-saving)
- [Lighting](#lighting)
- [Scroll wheel and sensor](#scroll-wheel-and-sensor)
- [Desktop notifications](#desktop-notifications)
- [Launching programs](#launching-programs)
- [Software control](#software-control)
- [Sleep, reconnect and suspend](#sleep-reconnect-and-suspend)
- [Emergency stop](#emergency-stop)
- [Start with the desktop](#start-with-the-desktop)
- [Mouse memory](#mouse-memory)
- [Diagnostics](#diagnostics)
- [The virtual keyboard and F13 to F24](#the-virtual-keyboard-and-f13-to-f24)
- [The classic window](#the-classic-window)

## The window

Press **F1** for setup help and shortcuts. **Ctrl+1** through **Ctrl+5** open
the two mice, Profiles, Macros and Settings in order. **Ctrl+F** searches
Customize, Profiles or Macros. **Stop all** stops running macros and repeats.

- The **Editing** picker changes the profile you see. **Follow active** returns
  the editor to the profile in use and tracks future switches. **Pin this profile**
  changes the profile the mouse uses, now or once it is in use again. **Back to automatic**
  restores program rules.
- **Customize** shows a mouse photo or a button list. Click a button to edit it.
  **Ctrl+F** finds a button or shortcut on either layer. **Enter** opens the
  indicated layer and **Esc** clears the search. **Alt+L** focuses the list.
  **Shift+F10** opens a button's menu. Removing an override reveals its inherited
  assignment. Use **Undo** to restore the previous mapping.
- With software control on, hold the mouse's **HyperShift** button to preview
  the second layer in Customize or on the Profiles map. Release
  it to return to your previous layer. An edit opened during the hold stays on
  that layer even after release. The preview follows each mouse independently
  and leaves your selected profile alone. Toggle assignments don't trigger it.
- **Performance** shows live DPI while Gillete controls the mouse. Select a stage,
  apply an exact DPI, edit the stages and polling rate or restore DPI on reconnect.
  When software control is off, **Direct settings** reads and changes the mouse itself.
- **Mouse memory** lets you inspect a slot, preview a save, make a backup, restore
  from a journal or create a local profile from a read. Native macro tools appear
  for supported devices. **Status** shows connection checks and who controls the
  mouse. Use **Enable software control** or **Release mouse…** to change that.
- **Profiles** lets you create, rename, duplicate, import, export and delete
  profiles. Use **+ Running program…** to add a rule from an open window.
  **Preview…** tests your draft. **Ctrl+S** saves pending rule edits across
  profiles. If a row needs correction, the editor opens its profile and focuses the field.
- **Macros** lists assignments across profiles. Pick a mouse, profile, layer
  and button to see its current action. Choose **Edit sequence…** to set a
  macro on that mouse. Use **Edit** in the list to change a shared macro.
  Separate typed chords with commas. **Build steps** replaces the steps in the table.
  Saving a new sequence can build the steps directly when the table is empty.
- **Settings** contains **Background service**, **Startup and emergency stop** and
  **Cross-mouse behavior and notifications**. Save the startup mice and emergency
  shortcut separately. Both take effect on the next service start.

A short message at the bottom confirms a change of your profiles or a pin, with
**Undo** where there is something to undo. An error stays until you dismiss it or the
next message takes its place. Settings of the mouse say on their own card how it went,
and enabling or disabling a mouse shows in the top bar and on its page.

In a table, **Tab** goes to the next box or button, the arrow keys move between cells
and **Enter** opens the selected row or edits the cell. A **Default profiles** list
saves what you choose at once; the arrow keys open it, and **Enter** chooses. The mouse
wheel scrolls the page: it never changes a list, and a number only while you are
editing it.

When the profiles change while the window is open (from the tray, a command or an
edit of the file itself), the window loads them when you next save or pin something. An edit
of something else is then made on the newer version. When the change was to what
you are editing, the save is refused first and the message says so: saving once
more replaces it.

Settings of the mouse that you changed and did not apply stay in the window when the
mouse falls asleep or refuses them. Quitting asks before it drops anything unsaved, and
**Cancel** or Escape in a dialog asks before it drops macro steps, a text or command you
typed, or changed settings.

### Pictures and files

The default window shows Razer's product photos, which are not part of this
repository. They are downloaded once from Razer's site and cropped into `$XDG_CACHE_HOME/gillete/devices`
(or `~/.cache/gillete/devices`); `GILLETE_DEVICE_IMAGES=/some/dir` points at a
folder of already processed pictures instead. Without them, the window shows a
plain button list.

The editor opens without grabbing a device or changing mouse settings. Local
profiles save to `$XDG_CONFIG_HOME/gillete/profiles.json` or
`~/.config/gillete/profiles.json`. Use `--config /path/to/profiles.json` before
the subcommand to isolate experiments. Each `profiles.json` uses the adjacent
`devices.json` for DPI preferences. Other profile filenames get their own
preference file, so `--config games.json` uses `games.json.devices.json`.
After upgrading, set the desired DPI once for a custom filename. Gillete leaves
the previously shared preferences in place for the default profile store.

You can edit `profiles.json` in a text editor, or restore a copy of it, while the
service and the window are open: the service loads it if it is valid, and the window
takes it for a change made elsewhere. `revision` can stay as it is. Stop the service
before you change `devices.json`: it reads that file once, when it starts, and writes
its own copy over it later. If the file is missing or damaged at that moment, the service
reads it as soon as it is complete, and never replaces one it cannot read.

## Profiles and program rules

A **profile** is a named set of assignments for both mice. Each control has a
Standard and a HyperShift layer. A control without an assignment keeps what is
stored on the mouse.

A mouse uses its **default profile** unless a **rule** matches the focused window,
by application class, title or executable. When several match, the highest
priority wins; at equal priority, the first matching row. A **pin** holds one
profile whatever is focused, until you choose **Back to automatic**. Both mice
choose independently.

### Rules

On **Profiles**, choose a profile and add its rules:

- **+ Running program…** fills a rule from an open game or program. Matching the
  window title as well is optional.
- **+ Add rule** adds an empty row. Every filled field has to match, upper and lower
  case included. `*` stands for any text, `?` for one character and `[abc]` for one of
  those; write `[[]` for a plain `[`.
- The **On** box switches a rule off without deleting it.
- **Save rules** (Ctrl+S) applies the edits of every profile.

**Preview…** predicts each mouse's profile from the rules currently shown,
including unsaved edits. Enter a window's class, title or executable, or use
**Load running windows** and choose a program to treat as focused. The preview
shows matching rules, priorities, defaults and pins, including what automatic
selection would choose while a pin is active. **No program window is focused**
checks the fallback. The preview is a snapshot: it saves nothing, sends the
service nothing and opens no mouse.

### Copies, export and import

**Duplicate** copies a profile's assignments, standalone choices and saved rules.
Buttons that select the profile itself select the copy instead; buttons for other
profiles keep their targets. The copied rules start switched off.

**Export…** saves the profile, every profile its buttons can switch to and their
saved rules in one JSON file. Save pending rule edits first. It refuses to replace a
file Gillete itself uses, such as `profiles.json`. **Import…** shows
the profiles and rules before saving them. Existing profiles are kept: an import
with the same name or ID becomes a separate copy, and links between imported
profiles follow the copies. Imported rules start switched off unless **Keep
enabled program rules active** is selected, and existing rules win at equal
priority. Imported buttons that press keys, scroll, start programs or change the
mouse are listed with everything they do, a macro step by step, and saved as
**Disabled**; select **Enable imported button actions** if you trust the file. Of a
command thousands of characters long, or a macro of more than 300 chords and scrolls, the list shows
the start, the end and how much is left out. Defaults, pins and startup choices stay as they
were. Files from older releases, with a single profile, still import. An export
holds local configuration; it is not a backup of the mouse's memory.

### Unfinished profiles

A profile may stay unfinished while software control runs, as long as the mouse
cannot reach it. Before taking a mouse over or switching, Gillete checks its
default profile, the profiles of all enabled rules for that mouse, and every
profile their buttons can select. With a pin, it checks the pinned profile and
the profiles its buttons select. An action Gillete does not know, or HyperShift
assignments without a usable trigger, in any of these stops the switch and says
which profile is at fault.

## Assigning buttons

On a mouse tab, open **Customize**, choose **Standard** or **HyperShift** and
click a button. The dialog names the mouse, profile and layer, and shows what
the button does now.

A change made here applies to this mouse only. **Also apply to…** saves the same
action on the other mouse, and **Copy to…** copies both layers of the button as
they are now. A button's menu (right-click or Shift+F10) also has **Remove
Standard override** and **Remove HyperShift override**, which bring back the
assignment both mice share, or what is stored on the mouse.

For a key or chord, type the names or choose **Capture…** and press the keys. A key is
stored by its place on a US keyboard, whatever your layout is: the key that types `z`
on a German keyboard is captured as `Y`, and the button then does what that key does.

The kinds of action: a key or chord, a media key, a mouse function, a desktop
shortcut, a text snippet, scrolling, DPI, a macro, turbo, HyperShift, a profile
switch, a program or URL, and the V3's own wheel controls. **Disabled** makes the
button do nothing, and **Keep stored mouse assignment** leaves it to the mouse.

Scrolling produces a pulse for each wheel step. Use **Once**, **Fixed count**
or **Toggle on/off** for scroll-triggered macros, and **Toggle on/off** for
turbo. **While held** needs a physical button that stays down. Older profiles
with held playback on wheel up or down need that assignment changed before
software control can start.

DPI and native V3 actions show what they need from the mouse in the button's
label and in the dialog. DPI-stage buttons need a valid read of the DPI stages;
wheel-mode buttons need a V3 that reports its wheel mode. You can assign them
without reading the mouse; the label then says **Needs a mouse read**. The service
checks them with its own read, and keeps the last working profiles, with the reason
on **Status**, when the mouse cannot do what a button asks. Onboard-slot cycling
works from the mouse's own memory, not from the service; use **Switch profile**
for Linux profiles.

## Macros, turbo and text snippets

The macro editor supports recorded input, editable event rows, and comma-separated
chords such as `Alt+H, O, A` or `Ctrl+B, Alt+S`. Set **Key hold** and **Between
chords** before choosing **Build steps**. **Replace delays…** changes all existing
delay rows without inserting pauses between simultaneous chord members.
Building steps, a recording and a macro from the library replace the whole table. If it
holds steps that are saved nowhere, or you typed chords and did not build them, Gillete
asks first.
Pressing the button again while its macro or text snippet still plays starts it from the
beginning; with **Toggle on/off** it stops.
Recording opens physical input devices only after **Start recording** and never grabs them;
another remapper's exclusive ownership may make its mouse events unavailable.
Choose **Recorded timing** or **Fixed delay between events** before starting.
Press **F12** to finish without capturing the stop-button click. Keys still held
at that point are released in the recorded macro, with their final hold timing
preserved. A dropped or disconnected input ends the recording with a visible
error; **Start recording** then starts a fresh capture. Pointer movement is
optional and off by default; virtual inputs are excluded.

### Saved macro library

The **Macros** page has a library of named macros. **+ New macro…** makes one, and
**Edit…**, **Rename**, **Duplicate** and **Delete** manage it. **Assign to
chosen button** puts a copy on the button chosen on the page, and **Save selected
to library…** keeps a macro that is already on a button. In the action dialog, **Library…** loads a saved macro or saves the one being edited. Editing
a library entry does not change buttons it was already assigned to.

The library is `macros.json` beside `profiles.json` (up to 500 macros and
2 MiB); another profile file gets its own, so `games.json` uses
`games.json.macros.json`. If the file is damaged, the card says why and leaves
it untouched.

### Text snippets

**Type text snippet** turns a short text into key presses on the virtual
keyboard. It assumes the US layout and accepts printable ASCII, tab and new
line. The delay per keystroke is adjustable from 0 to 500 ms. Snippets are
stored as plain text in the profile, so do not use one for a password.

## HyperShift

HyperShift is a second layer of assignments, active while its trigger button is
held. With **HyperShift** shown, **Customize** names that button. To change it, give
another button the **HyperShift** action on its **Standard** layer; the trigger
does the same on both layers.

When the trigger is the one stored on the mouse, it is unknown until you use
**Read mouse** on **Mouse memory**. A profile with HyperShift assignments and no
usable trigger is refused before software control takes the mouse over. Scroll up
or down can toggle HyperShift; holding it needs a button that stays pressed.

**Inter-Device HyperShift** (on **Settings**, or `gillete control
inter-device-hypershift --state on`) lets the HyperShift button on one mouse
switch the layer on the other as well. It is off by default. While it is on, a
mouse can have HyperShift assignments without a HyperShift button of its own. It
can't be turned off while a mouse in use depends on it that way; the message names
the profile. If it is turned off while the service is not running, that mouse is
refused at the next start until it has a button or no such assignments.

## DPI, polling rate and pointer speed

### While Gillete controls the mouse

The **Pointer sensitivity** card on **Performance** works through the running
service:

- Click a stage to use it, or enter an **Exact DPI** and choose **Apply DPI**.
  Choosing a stage also makes later DPI steps start from there.
- **Stages and polling…** edits the stages and the polling rate.
- **Restore this DPI on reconnect** (on by default) keeps the last DPI set here or
  by a DPI button in `~/.config/gillete/devices.json` and sets it again at the
  start of every session. That undoes DPI changes the mouse's own buttons made
  while Gillete was not in control. A DPI that already matches is left alone. If
  the preference could not be saved, the card says that the change applies only to
  this session.

### While it does not

Under **Direct settings**, choose **Read mouse** and then **Edit DPI and
polling…**. It supports 1 to 5 stages, separate or linked X and Y DPI, and polling
at 125, 500 or 1000 Hz. Review the values before saving. A save is refused when
the mouse changed since the read, and keeps a recovery journal of all the values
it touches.

### Buttons

A button can step or cycle the DPI stages, step them with the wheel while it is
held (**On-the-fly sensitivity**), or act as a **Sensitivity clutch**: while held,
the pointer moves at 5 to 200 percent of its normal speed. The clutch is computed
by the service, so it is instant and writes nothing to the mouse.

### Per profile

**Per-profile polling and sensitivity**, on the **Battery and power saving** card,
gives a profile its own settings, for up to 200 profiles on each mouse. **Save profile
tuning** works with or without the service.

- **Polling** (125, 500 or 1000 Hz). The mouse stores this in its flash memory, so
  Gillete limits the writes: it waits 1.5 seconds before raising the rate and 15
  seconds before lowering it, and never writes twice within 10 seconds. A quick
  alt-tab writes nothing. **A profile without a rate leaves the mouse at the last
  one**, so give the profile you come back to a rate as well.
- **Speed** (25 to 300 percent), computed by the service while the profile is active.
  A profile without one moves at 100 percent. Nothing is written to the mouse.

This polls at 1000 Hz in the game and at 125 Hz after it:

```bash
gillete power polling --model v3 --profile game --hz 1000
gillete power polling --model v3 --profile Default --hz 125
gillete power sensitivity --model v3 --profile game --percent 60
```

`off` in place of the number clears it, and leaves the mouse at the rate it has.
`--profile` takes the profile's name, in quotes if it has spaces, or its ID. When two
profiles have the same name, the command lists their IDs and changes nothing.

## Battery and power saving

Both mouse tabs show a battery icon and the last reported percentage.
Hover a tab or open **Status** for the age of the reading. A red icon means
20% or less. The V2 takes an AA and the V3 charges over USB-C. The cable
label identifies the connection only. Gillete does not estimate hours left.

With software control active, the service reads each mouse on connection.
After 60 minutes (20 minutes at 30% or less, 10 minutes at 20% or less), the
next active input from that wireless mouse triggers a refresh; sleep and
release reports never wake a sleeping mouse or send radio queries. The wired
V3 can refresh every five minutes without movement if its firmware answers the
query. A `~` marks a reading at least two hours old, a failed refresh or a
mouse waking up. A dash means there is no reading for the current session.
Without software control you can still use **Read mouse** for a one-time
receiver reading.

`gillete battery` prints both levels. `gillete battery --json` returns just
the battery information, keyed by model. Both read the service cache.
`gillete power` performs an explicit read-only query of awake mice for their
hardware idle-sleep timer, low-power threshold, polling rate and V3 RGB
brightness without waking sleeping mice. Opening the editor or checking the bar
sends no battery queries to idle mice.

The **Battery and power saving** card on each mouse's **Performance** page changes
what the mouse itself does to save power. Choose **Read power settings** first, and again
after you changed something on the mouse itself: the card shows what it last read.

| Setting | Command line | Mice |
| --- | --- | --- |
| Sleep after 1 to 15 minutes | `--sleep-seconds 60..900` | both |
| Low-power mode below a charge | `--low-power 5..100` | both |
| Battery chemistry (alkaline, NiMH, lithium) | `--battery-curve` | V2, if its firmware has it |
| Brightest LED level on battery | `--led-max-battery 0..100` | V3 |
| Lights when idle: off, dimmed to 25% or 50%, or never dimmed | `--smart-dim off`, `quarter`, `half` or `disabled` | V3 |
| Brightness of all lights | `--rgb-brightness 0..100` | V3 |
| Polling rate (on the card, choose **Stages and polling…** or a rate per profile) | `--polling 125`, `500` or `1000` | both |
| The longest battery life | `--preset max-battery` | both |

The preset sets sleep after 1 minute and low-power mode below 30 percent. On the V3 it
also turns the lights off: their brightness, their brightest level on battery and the
lights when idle. It never changes the battery chemistry of the V2 or the polling rate.

```bash
gillete power
gillete power set --model v3 --sleep-seconds 300 --low-power 20
```

The first reads both mice, the second changes one.

Every change is written to a recovery journal first and read back afterwards.
A V3 on its cable is shown but not changed. The
[bar widget](noctalia.md) shows the battery level on a Noctalia bar.

## Lighting

The V3's lights are set on the same card, or with `gillete power set --model v3`:
`--rgb-brightness 0..100` for all zones, and `--effect` with `off`, `static`,
`breathing`, `spectrum` or `reactive`. `static`, `breathing` and `reactive` take
a `--color '#RRGGBB'`. The effect is stored on the mouse. There is no
synchronization with other devices or per-LED control.

## Scroll wheel and sensor

The scroll and sensor card on **Performance** (**HyperScroll Pro and optical
sensor** for the V3, **Optical sensor calibration** for the V2) and the `gillete
extras` command read and change:

| Setting | Command line | Mice |
| --- | --- | --- |
| Wheel mode: tactile, free spin or precision tactile (finer steps) | `--wheel-mode` | V3 |
| Which of these modes the button behind the wheel uses | `--wheel-button-modes`, names with commas between them | V3 |
| Smart-Reel automatic switching and its sensitivity | `--smart-reel-auto`, `--smart-reel-level 0..4` | V3 |
| Haptic scroll preset | `--scroll-stage` | a wheel with presets; the V3's has none |
| Scroll acceleration and its level | `--scroll-accel`, `--scroll-accel-level 0..4` | V3 |
| Haptic browsing mode | `--browsing-mode` | a wheel with presets; the V3's has none |
| Smart Tracking | `--smart-tracking` | both |
| Lift-off distance: low, medium or high, or an asymmetric pair on the V2 | `--lift-off` | both |
| Separate lift-off and landing distances | `--lift-off-steps 2..26`, `--landing-steps 1..25` | both |

```bash
gillete extras --model v3
gillete extras set --model v3 --wheel-mode free_spin --lift-off low
gillete extras set --model v3 --lift-off-steps 13 --landing-steps 12
```

With separate distances the mouse stops tracking at the lift-off distance when you raise it, and starts
again at the landing distance when you put it down. The landing distance has to be the lower one. They
need Smart Tracking: choosing them turns it on, and to turn it off choose low, medium or high.

Both mice turn Smart Tracking off when you switch them off. The service turns it on again when the mouse
is back, together with the separate distances, if that is what you chose in Gillete. On the V2 this is also
the only way to turn it off: turn it off in Gillete first, then switch the mouse off and on.

The button behind the V3's wheel steps through the three wheel modes when its assignment
is **Cycle wheel mode**. To skip one, choose the others under **Wheel button uses**. The mouse then
does not switch to that mode at all, so to use it again, add it there first.

Smart-Reel is not a wheel mode but a setting of its own: it lets a tactile wheel spin freely while you
scroll fast. The higher its sensitivity, the more easily the wheel lets go. Up to release 23 Gillete
called precision tactile "Smart-Reel" by mistake; `--wheel-mode smart_reel` still selects it.

A setting the mouse does not report stays greyed out or hidden and is never written. The
V3's 2-, 6- and 12-button side plates are recognized when they are swapped; only
the 12-button plate has a full set of assignments.

## Desktop notifications

Gillete shows a short notification when a profile, DPI or toggled HyperShift
layer changes, and one when a battery falls to 20 percent and again at 5. An urgent
one says that the service gave up on a mouse: until you enable it again, nothing
assigned to it works. Another says that the mice were given back because the
[emergency shortcut](#emergency-stop) cannot be bound for now. Turn them off on
**Settings** or with `gillete control notifications --state off`. That includes the
urgent ones, so then only the editor and `gillete control status` say it. They need a notification daemon; without one
the service logs that once and goes on.

## Launching programs

**Launch program / URL** starts an installed application (**Choose
application…**), an executable or script with its arguments (**Browse…**), or
opens a web address. The application picker uses the
[system desktop registry](https://docs.gtk.org/gio/type_func.AppInfo.get_all.html)
and saves the application's ID, so an update of the program does not break the
button. Arguments are passed on as they are; Gillete never runs them through a
shell. A failed launch appears under **Background service** on **Settings** and does
not stop the remapping. Launch actions need the running service.

## Software control

Software control means that the background service has taken a mouse over and
plays your profiles.

1. On **Settings**, choose **Start service** under **Background service**.
2. Pause any other remapper for the mouse. Gillete reports a conflict instead of
   stopping another program.
3. Choose **Enable** beside the mouse, or **Enable software control** on its
   **Status** page.

**Disable** or **Release mouse…** gives a mouse back. **Stop actions** ends
running macros without giving it back. Both mice start disabled; the saved mice
under **Startup and emergency stop** are enabled when the service starts, once
window tracking, suspend tracking and the emergency shortcut work. Saving that
choice changes nothing until then.

The tray menu has the pins, enabling and disabling for each mouse, and stopping all
actions. For a wireless mouse that is awake it also has **Apply max-battery preset**
and, on the V3, **Wheel mode**. It says how a change made there went, and the cards on
the mouse's page follow it. Closing the window hides it
when there is a tray; **Quit editor** ends the editor while the service goes on.
Opening Gillete again brings back the editor that is already open for that file.

Pins are kept across restarts. The running service checks a pinned profile before
it is saved and used. With the service stopped, the pin is only saved; when the
service does not answer, nothing is changed.

### What it does with your input

- The service switches the mouse to a temporary mode in which every button reports
  itself, holds its input, and sends the result from a virtual keyboard and mouse.
  Disabling or stopping restores the normal mode. Profile switches write nothing to
  the mouse.
- When another window gets the focus, macros and turbo stop and a HyperShift layer that
  was toggled on goes off, also when both windows use the same profile. Dragging with an
  unchanged button goes on, and so does HyperShift while you hold its button, unless the new
  profile uses that button for something else. Until the new window is known, the
  pointer moves and releases pass, but a button pressed in between does nothing
  until it is pressed again.
- A window that only changes its title keeps macros running when the profile stays
  the same.
- When window tracking is lost, the mouse goes back to its normal mode until
  tracking returns. Macros do not resume on their own.
- Before a suspend the service asks logind to wait until the mice are back in normal
  mode (a "delay" lock, which can hold a suspend for five seconds at most).

## Sleep, reconnect and suspend

A wireless mouse waking from sleep sends input before its receiver answers
queries, sometimes for several seconds, and it usually comes back in its normal
mode, in which the buttons send whatever is stored on the mouse. The session
keeps running through that. The pointer moves at once; new presses are held
back until the mouse confirms driver mode (at most 15 seconds). If it woke in
normal mode, the service checks that it is the same mouse with the same onboard
slot, waits until no button is down, switches it back to driver mode, puts the
DPI back and goes on, with no reconnect. Nothing the mouse sends in between
reaches the desktop. Only a different serial number, a changed onboard slot or
an unexpected answer makes it reconnect in full.

When a session does end because the mouse stopped answering, the service
watches the mouse's input nodes, read-only, and starts a new session as soon as
the mouse sends anything (about a second after it wakes). A sleeping mouse that
sends nothing is left alone (one attempt a day at most), because every attempt is
a burst of radio traffic that can keep it awake. When the mouse cannot be watched,
the service retries after 5, 10, 20 and then every 30 seconds.

A reconnect of the same mouse reuses its last full read (a few queries instead of
one per stored button); enabling a mouse, a replug or a suspend reads it in full
again. A mouse that was just plugged in is opened once the system has given access to it,
which takes a moment; access that is still missing after 15 seconds is reported. The
mouse's **Status** page and **Background service** show "reconnects when
you move the mouse", the countdown to the next attempt or the reason for the wait.

Only one connection per model can be used at a time: the V3's receiver or its
cable. Errors in an assignment, missing permissions, another remapper and an
unfinished recovery stop the retries and stay visible until you have dealt with
them. A retry never repeats a settings write you asked for whose result is unknown, and
never restarts an old macro. A saved DPI and a profile's polling rate are read and set
again if needed.

## Emergency stop

**Ctrl+Alt+Pause** stops macros and releases every generated key. To change it,
choose Pause, Escape (with a modifier) or F1 to F12 and any of Ctrl, Alt, Shift and
Super under **Startup and emergency stop** on **Settings**, then **Save emergency shortcut**.
It takes effect when the service is restarted; until then the page shows both the
active and the saved shortcut. The choice belongs to this computer and is not part
of exported profiles.

If Hyprland already uses the shortcut, no mouse is taken over, and mice that are in
use are given back as soon as something else binds it. Choose another shortcut, or free
this one, and enable them again. While the shortcut is missing for another reason, such
as in the moment after a Hyprland reload, no new press is taken. When Gillete cannot
bind it again within a few seconds, it gives the mice back, says so in a notification,
and tries again until it can.

Gillete binds the shortcut through Hyprland's
[Lua interface](https://wiki.hypr.land/configuring/core/binds/) or, on older
versions, its keyword interface, and checks the result. A record on disk lets a
later start clean up after a crash; a binding that someone else changed or shares
is left alone.

## Start with the desktop

**Start with desktop**, under **Startup and emergency stop**, is off by default. It creates an
[XDG autostart entry](https://specifications.freedesktop.org/autostart/latest/)
for Hyprland/UWSM, opening the tray and starting the service at the next login.
It preserves a conflicting existing entry instead of overwriting it. The editor waits up
to 20 seconds for the desktop's tray, and shows its window when there is none. Plain
Hyprland sessions need an XDG autostart manager, or may launch
`gillete gui --background --start-service` from their own session startup.
Desktop launch arguments
follow the [Desktop Entry Exec rules](https://specifications.freedesktop.org/desktop-entry/latest/exec-variables.html).

## Mouse memory

Everything above works through the service. The mouse also has its own memory,
which it uses when Gillete is not in control and on other computers. The **Mouse
memory** page reads it, and writes it only when you say so.

Give the mouse back first (**Release mouse…** on **Status**): direct access is
refused while the service has it, is starting on it or cannot be asked. The
service itself and the other mouse can go on.

### Read a slot

**Read mouse** reads the selected slot: its assignments, DPI, polling rate, battery
and firmware. A value the mouse did not report is named as unavailable. Actions
Gillete does not know are shown as they are and are never changed or replaced with
a guess. A profile that depends on one of them cannot be used for software control
until you assign something else.

**Back up inspected slot…** saves the assignments of the slot you read. A slot that
uses native macros is refused, because the backup could not restore the macros
themselves; keep the recovery journal of the save and an exported profile instead.

### Make a profile from the mouse

After a read, **Create Linux profile…** lists both layers of the slot. Known actions
become overrides for this mouse in a new profile. Rows that cannot be converted
are set to **Keep stored** and can be disabled one by one. The new profile is not
activated and no default, pin or rule changes. DPI, polling and unknown data are
not part of it.

### Standalone mappings

Some actions need the service: program launches, profile switches, most macros.
**Edit standalone mappings…** chooses what such a button does when Gillete is not
there. For example, side button 12 can play `Ctrl+K, M` through the service and
send F24 on its own.

The choices belong to the profile and can be made without the mouse. **Save choices
locally** keeps them; nothing is written to the mouse. **Follow profile** removes a
choice, and **Keep stored** leaves that layer of the button as it is on the mouse. A
HyperShift choice that is not set follows the Standard one, unless the profile has
its own HyperShift assignment.

### Save to the mouse

1. **Read mouse**, then **Preview Save to Mouse…**. It compares, for each button and
   layer, the profile's action, what is on the mouse and what would be saved. It
   starts with the changed and blocked rows; clear the filter to see the rest.
2. Blocked rows need a standalone choice first.
3. **Save to Mouse** writes the rows, reads them back and keeps a recovery journal.

**Restore from journal…** undoes a save from its journal. Later changes to other
buttons or settings are kept. After a save that was interrupted, so are later changes to the
buttons and settings in the journal, and the page names them. For a save with macros, the
restore is refused when one of its buttons was changed since. It is refused, too, when
something it needs is gone.

Journals are kept under `$XDG_STATE_HOME/gillete/onboard` (normally
`~/.local/state/gillete/onboard`).

### Native macros

The V3 can store macros itself. This works on the V3's receiver with firmware 1.1
when slot 1 is active and the only assigned slot, for keyboard sequences played
once and for single keys repeated a fixed number of times (1 to 255), on both
layers. Everything else (held, toggled and turbo playback, repeated sequences,
mouse steps, the V2, the V3 on its cable, native F13 to F23) works through the
service only.

- **Review native macro profile…** shows what would be stored: new and reused
  macros, free space and slots. **Save to Mouse** in that window stores and checks
  the macros before any button refers to them.
- **Restore from journal…** takes the save's `profile.json`. It puts the buttons back
  and removes only new macros that nothing uses any more.
- **Manage native macro storage…** lists the stored macros and removes the ones you
  select, if they are unused and match a local save byte for byte. It names the
  recovery records that need them and asks for confirmation when removing them
  would make an undo impossible. A receipt keeps the deleted bytes; they are not
  written back on their own. An unclear answer from the mouse stops the batch.

A macro stored on the mouse runs to its end, including the pause after its last
round. Use the service when it should stop as the window changes. The space of a
deleted macro may not be free at once; Gillete never formats or compacts the
storage. See [managed native storage](native-storage.md).

**Read mouse** also reads macros of these kinds that are already stored, so a **Keep
stored** button can play them through the service with the same timing. The
[protocol research](remaining-protocol-research.md) lists what is still unknown
about the others.

### Check a save after a restart

**Verify after restart…** checks that a save survives losing power. Choose the
journal of a completed save. The dialog reads the mouse, asks you to switch it off
and on, then to unplug the receiver and plug it into the same USB port, and
compares the assignments after each. It only reads. It accepts nothing but the
same mouse, firmware and slots, gives each read a time limit and ends after five
minutes. The result is a separate receipt beside the journal; it covers the
assignments, not DPI settings or what the buttons type.

### The V3 on its cable

**Read mouse**, **Create Linux profile…** and software control also work on the
cable, with firmware 1.1 and slot 1 as the only assigned slot. Anything else is
refused before input is taken over. DPI and polling can be read but not changed,
and nothing can be saved to the mouse. Buttons with DPI or native V3 actions need
another action on the cable. Unplug the receiver or the cable, so that only one of
them is connected when you enable the mouse.

## Diagnostics

**Connection checks** on a mouse's **Status** page has four tabs:

- **Connection and service**: which mice are connected and how, and what the service
  is doing with them.
- **Device permissions**: whether you may use each device file. Settings need read
  and write access to the hidraw file; software control needs readable input files
  and a writable `/dev/uinput`. The README's [Install](../README.md#install) section
  says how to get them. Readable does not mean free: another remapper may
  still hold the mouse.
- **Feature validation**: what has been tried on real mice, partly tried, or only
  simulated. This describes the mice used for development, not yours.
- **Interrupted journals**: changes that were cut off and need a recovery.

Choose **Refresh connection checks** after reconnecting or changing permissions.
Diagnostics opens no mouse, writes nothing and starts no service.

`gillete example excel` (or `vscode`, `herdr`) plays a macro into a simulated
output and types nowhere.
`gillete snapshot --product 00b4` (or `00e8`) reads a mouse's firmware, mode, battery
and assignments. Its output contains the serial number; keep it private. Gillete
does not need to run as root.

## The virtual keyboard and F13 to F24

On Hyprland, Gillete compiles a complete keymap for its uniquely named virtual
output. F13–F24 keep their function-key symbols with all 256 core modifier states;
modifiers remain available to application shortcuts. This also fixes the higher
level Shift+Super+F23 and Control+Super+F24 aliases left by the standard option.
Layouts, variants, other options and regular keys are preserved. The private
file is loaded only for Gillete's output, with symbol-based compositor shortcuts.
Input ownership waits until Hyprland reports the compiled map's unique layout
marker. Reloads, layout/option changes, replaced outputs or changed files stop
the affected software session. Disabling closes the output before removing its
private file, without changing global or physical-keyboard settings.

A custom `kb_file` must use an absolute path (a leading `~` is supported);
invalid or unsupported maps block activation instead of falling back to US. The integration and complete modifier matrix pass offline tests;
the V3 all-controls test now verifies its base/Shift/Alt/Shift+Alt F13–F24 delivery
in Qt plus Ctrl/Ctrl+Alt on F13. Other application/layout/reload scenarios remain
pending. See
[virtual function-key maps](virtual-function-keymap.md).
Onboard F-key assignments still depend on the receiving computer's keyboard
configuration; the [physical-keyboard research](native-keyboard-compatibility-research.md)
records the limits of automatic setup for the real mice.

## The classic window

The first editor is still there, with every button in one table. Choose **Quit
editor** in the tray menu (closing the window only hides it), then run:

```bash
gillete gui --layout classic
```

`GILLETE_LAYOUT=classic` in the environment does the same. Run `gillete gui` again for the default window. Both edit the same files.

| Default window | Classic window |
| --- | --- |
| Mouse tab, Customize | Buttons & macros, with the mouse chosen at the top |
| Mouse tab, Performance: Direct settings | Mouse memory & settings |
| Mouse tab, Mouse memory | Mouse memory & settings |
| Mouse tab, Status | Devices & diagnostics, Software control |
| Profiles | Program profiles, and the buttons above the tabs |
| Settings, Background service | Software control |
| Settings, Startup and emergency stop | Startup |
| Edit standalone mappings… | Standalone mappings… |
| Pin this profile, Back to automatic | Pin selected profile, Automatic |

What works differently:

- Edits go to **Shared mappings** (both mice) or **This mouse's overrides**, chosen
  at the top. Each cell says where its action comes from. When an override hides
  the shared action you edit, the dialog says so.
- Double-click a cell, or press Enter, to edit it. Right-click offers to remove the
  assignment in the chosen scope.
- V3-only buttons stay listed for the V2. Editing one switches to the V3.
- **Shortcut examples…** adds a set of example profiles.
- **Also apply to…**, **Copy to…** and **Library…** in the action dialog, the live DPI,
  power, lighting, scroll and per-profile cards, the **Macros** page and the
  notification switches exist only in the default window.
