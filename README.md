# Gillete

Native Linux profiles, macros, and onboard programming for the Razer Naga V2
HyperSpeed and Naga V3 Pro. Built for CachyOS/Hyprland.

**Under development; hardware acceptance is ongoing.** The native editor,
onboard preview/save/recovery flow, user service and input router are implemented.
Both receivers passed side-12 onboard persistence/HyperShift tests and complete
physical-control identification (21 V2 / 25 V3 controls). The first V3 live test
passed chords, toggle turbo and focus cancellation; an F23 desktop-keymap issue
was corrected and physically revalidated on the V3. Full service acceptance,
wired onboard writes, device-settings acceptance and migration remain unfinished.
The V3 cable passed all 50 normal/HyperShift software pairs; the main app supports
reads and software remapping on the tested firmware1.1/hid-generic layout.
Keep your input-remapper configuration for rollback.

## Install and run

Gillete is installed as an Arch package built locally with `tools/build_arch.py`
(see [Build](#build-and-check-a-release)) and installed with `pacman -U`. The
package provides `/usr/bin/gillete`, the **Gillete** desktop launcher, the user
unit `gillete.service`, and a udev rule that gives the active desktop user access
to the hidraw nodes of only the three supported Naga USB product IDs. Installing
enables nothing. It depends on PySide6, python-evdev, python-gobject, Hyprland,
libxkbcommon 1.11+, xkeyboard-config and GLib 2.84+, and on the exact Python minor
version it was built with: pacman refuses a Python minor upgrade until Gillete is
rebuilt against the new interpreter.

Upgrades, rollback, backups, a Python minor upgrade and troubleshooting are
covered in the [operations runbook](docs/operations.md).

Open the editor with `gillete gui` or the launcher. `gillete --version` names the
running build as version, package release and commit (`0.1.0-4 (<commit>)`); a
run from a checkout reports `(dev)`. `gillete control status` reports the same
build for the background service, with its process ID and start time.

**Start with desktop** (Settings, under **Startup and emergency stop**)
writes an XDG autostart entry that opens Gillete in the tray at login and starts
the background service (`gillete gui --background --start-service`). The window
starts the service on request (**Start service** in Settings, **Start background
service** in the tray menu, or that autostart entry). With the default profile file and the
packaged `gillete.service` installed, it runs `systemctl --user start
gillete.service`, so systemd restarts the service after a crash and stops it in
order at logout; a failed start is reported in Settings under **Background
service**. With `--config` pointing at another file, or without the unit, the
window starts a separate `gillete daemon` process for that file instead.
Programs that a button starts from a command line run in their own transient
systemd scope, outside the service's control group.

### Mouse batteries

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
brightness without waking sleeping mice. `gillete power set` (and the
**Battery & power saving** card on each mouse's Performance page) applies
journaled, readback-verified power and RGB changes, and `gillete power polling`
configures flash-safe per-profile polling rates (with asymmetric alt-tab
debounce). Opening
the editor or checking the bar sends no battery queries to idle mice.

#### Optional Noctalia bar widget

The Arch package includes a local Noctalia v5 plugin (plugin API 43).
With Noctalia running and `gtk-launch` installed, run these commands once
using the default XDG data directory.

```sh
mkdir -p ~/.local/share/noctalia/plugins
ln -s /usr/share/gillete/noctalia/gillete-battery ~/.local/share/noctalia/plugins/gillete-battery
noctalia msg config-reload
noctalia msg plugins enable gillete/mouse-battery
```

Add **Gillete mouse batteries** to the bar in Noctalia settings. Include
each monitor that overrides the default widget list. The widget checks
the service every 60 seconds. The bar shows one reading, the mouse that
most needs a charge (a fresh reading wins over a stale one). Hover for
both readings and click to open Gillete. Remove the widget from the bar and disable the plugin to undo it.

##### Noctalia plugin contract

Downstream desktop deployers that pin Noctalia plugins (such as
[dotfiles PR #308](https://github.com/kdelacruz94/dotfiles/pull/308)) admit
this widget as a package-managed overlay. Keep these four invariants aligned
with any packaging or README change:

1. Keep the plugin ID `gillete/mouse-battery` (never a `terminal-config/` ID
   or another existing Noctalia plugin ID).
2. Install the packaged plugin at `/usr/share/gillete/noctalia/gillete-battery/`
   with no symlinks inside, root-owned, mode `755` for directories and `644`
   for regular files only.
3. Document and use the exact symlink name `gillete-battery` pointing to the
   absolute target `/usr/share/gillete/noctalia/gillete-battery` (not a
   relative link or a copied directory).
4. Declare any additional Noctalia plugin shipped by Gillete in the dotfiles
   overlay manifest before enabling it.

### Software input needs the `input` group

Reading mouse settings and saving to mouse memory use the hidraw nodes the
packaged udev rule opens. Software control (remapping, macros, turbo and program
launches) and macro recording also read `/dev/input/event*` and write
`/dev/uinput`, which that rule does not cover: your user must be a member of the
`input` group. That membership is broad. It gives read and write access to every
keyboard and mouse event device on the system, so any program you run can read
all keystrokes and inject input, not only Gillete and not only for the Nagas.
Check it with:

```bash
id -nG    # the list must include input
```

or open a mouse tab's **Status** page, whose **Connection checks** show read and
write access for each node. To join the group, run `sudo usermod -aG input $USER`
and log in again.

### Run from a checkout

Requires Python 3.11+ with the same libraries. From the repository root:

```bash
PYTHONPATH=src python -m gillete.cli gui
```

Only one editor runs per profile file: if the installed editor is already open
for the same file, this brings that window forward instead. Quit it first (tray
menu, **Quit editor**) to run the checkout's code.

### The window

Press **F1** for setup help and shortcuts. **Ctrl+1** through **Ctrl+5** open
the two mice, Profiles, Macros and Settings in order. **Ctrl+F** searches
Customize, Profiles or Macros. **Stop all** stops running macros and repeats.

- The **Editing** picker changes the profile you see. **Follow active** returns
  the editor to the profile in use and tracks future switches. **Pin this profile**
  changes the profile the mouse uses. **Back to automatic** restores program rules.
- **Customize** shows a mouse photo or a button list. Click a button to edit it.
  **Ctrl+F** finds a button or shortcut on either layer. **Enter** opens the
  indicated layer and **Esc** clears the search. **Alt+L** focuses the list.
  **Shift+F10** opens a button's menu. Removing an override reveals its inherited
  assignment. Use **Undo** to restore the previous mapping.
- With software control active, hold the mouse's **HyperShift** button to preview
  the second layer in Customize, the Profiles map or the classic editor. Release
  it to return to your previous layer. An edit opened during the hold stays on
  that layer even after release. The preview follows each mouse independently
  and leaves your selected profile alone. Toggle assignments don't trigger it.
- **Performance** shows live DPI while Gillete controls the mouse. Select a stage,
  apply an exact DPI, edit the stages and polling rate or restore DPI on reconnect.
  When software control is off, read the mouse directly and open **Edit DPI and polling**.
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
  Separate typed chords with commas. **Build steps** replaces the sequence.
  Saving a new sequence can build the steps directly when the table is empty.
- **Settings** contains **Background service** and **Startup and emergency stop**.
  Save the startup mice and emergency shortcut separately. Both take effect on
  the next service start.

The guide also uses the classic editor's labels.

| Classic editor | Default editor |
| --- | --- |
| Software control | Settings, Background service |
| Startup | Settings, Startup and emergency stop |
| Devices & diagnostics | Mouse tab, Status |
| Mouse memory & settings | Mouse tab, Mouse memory or Performance |
| Program profiles | Profiles |
| Buttons & macros | Mouse tab, Customize or Macros |
| Show V3-only assignments | Naga V3 Pro tab |

See the [editor review](docs/editor-ux-review.md) for the flows and display sizes checked.

Under **Mouse memory**, choose **Edit standalone mappings…** to prepare
alternatives for use without Gillete. You can edit them while disconnected.
They stay in the Linux profile until you explicitly save to the mouse.

To use the classic editor, choose **Quit editor** in the tray menu (closing
the window only hides it), then run:

```bash
gillete gui --layout classic   # or GILLETE_LAYOUT=classic
```

Run `gillete gui` again afterwards for layout A.

Layout A shows Razer's product photos, which are not part of this repository. They are
downloaded once from Razer's site and cropped into `$XDG_CACHE_HOME/gillete/devices`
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

**Devices & diagnostics** separates connection/service checks, per-node
permissions and feature-validation evidence. Select the receiver or cable by
model, transport and USB port. Configuration queries require both read and write
access to their hidraw node; software input requires readable input nodes and a
writable `/dev/uinput`. Readable input does not prove that another remapper has
released its grab. The panel reports Gillete's existing ownership/error state
without testing ownership by taking control of the mouse.

Use **Refresh connection checks** after reconnecting or changing permissions.
Service status updates while the editor is open and identifies its USB route,
so an active receiver is not presented as control of an attached cable. Feature
validation distinguishes implemented behavior, partial live tests and unfinished
work. Those results describe development hardware; they do not certify the
connected unit or its current mappings. Diagnostics opens no mouse/input nodes,
writes no settings, starts no service and never changes input-remapper.

Double-click a normal or HyperShift cell to edit an assignment. Shared mappings
and per-mouse overrides keep the V3 ring-finger control distinct from the V2.
Each cell identifies its source: shared, a mouse-specific override, inherited
Normal, or mouse memory. Editing **Shared mappings** opens the shared value even
when an override is active; the dialog explains which value currently applies.
Right-click to remove an assignment in the selected scope and reveal the inherited
value. Configured V3-only controls remain listed in the V2 view, including separate
standalone choices. Double-click those rows, or use **Show V3-only assignments**,
to switch to the V3 without moving the mapping onto a V2 button.
The control selector also exposes every button on the selected model; choose
Normal or HyperShift and click the physical control. In Program profiles,
**Running program…** fills a rule from an open game or program;
select **Save rules** to apply it. Title matching is optional.

Scrolling produces a pulse for each wheel step. Use **Once**, **Fixed count**
or **Toggle on/off** for scroll-triggered macros, and **Toggle on/off** for
turbo. **While held** needs a physical button that stays down. Older profiles
with held playback on wheel up or down need that assignment changed before
software control can start. A bundle with such a mapping can still be imported
with its input actions disabled.

**Preview rules…** predicts each mouse's profile from the rules currently shown,
including unsaved edits. Enter a window's class/title/executable or use **Load
running windows** and choose a game or program to treat as focused. The preview
shows matching rules, priorities, defaults and manual pins, including what
Automatic would choose while a pin is active. Equal priorities use the first
matching row. **No program window is focused** checks the fallback behavior.
The preview takes a snapshot when opened; reopen it after other configuration
changes. It saves nothing, sends no service command and opens no mouse/input
device. Mapping readiness is checked separately when software control is enabled.

**Duplicate** keeps the selected profile's mappings, standalone choices and saved
program rules. Buttons that select that same profile select the copy instead;
buttons for other profiles keep their targets. Copied rules start disabled.
In **Program profiles**, toggle **Enabled** and select **Save rules** to activate
or suspend a rule without deleting it. Existing rules remain enabled when reading
an older configuration.

**Export** saves the selected profile, every profile its buttons can switch to,
and their saved program rules in one portable JSON bundle. Save pending rule edits
first. **Import** reviews the profiles and rules before saving; existing profiles
are preserved and conflicting IDs/names receive distinct copies. Links between
imported profiles follow those copies, including self-switch buttons. Imported
rules start disabled unless **Keep enabled program rules active** is selected;
rules disabled in the export remain disabled. Existing rules win equal-priority
ties. Defaults, manual pins and startup choices stay as they were.
Older single-profile exports still import. A legacy link to another local profile
is shown in the review; missing linked profiles require a new bundle export.
Profile bundles contain local configuration, not a backup of mouse memory.

Unused profiles may remain unfinished while software control runs. In Automatic
mode, Gillete checks the selected mouse's default, all enabled program rules for
that mouse, and every profile their effective buttons can select on either
layer. A manual pin uses the pinned profile and its button-linked profiles;
choosing Automatic checks the automatic profiles again before switching.
Disabled rules do not activate a profile, but a button link still can.
Unknown stored actions and unusable HyperShift triggers block activation of any
of these selectable profiles. Editing an unrelated draft does not stop the
current mapping. Disabling the active program rule selects the applicable
fallback and cancels its macros if the selected profile changes.

DPI and native-device assignments show their software prerequisites in the
mapping cells, control selector and action editor. Native wheel-mode and
onboard-slot actions are V3-only; shared profiles can provide a different V2
override. A V3 with one assigned onboard slot has nothing to cycle. Cycling
multiple onboard slots from the service is still unimplemented; use **Switch
profile** for Linux profiles or choose another software mapping. DPI-stage
buttons need valid DPI/stage reads, and native wheel cycling needs a recognized
wheel-mode read. The next explicit V3 mouse read includes that optional query.
These checks apply before software input ownership, live pins and configuration
reloads. Inactive drafts remain editable, and the checks follow effective
overrides and HyperShift inheritance. Readable prerequisites do not establish
physical setter behavior; hardware acceptance remains pending.

The mapping page shows the HyperShift trigger for the selected mouse. An inherited
trigger stays **unverified** until you read its active slot in Mouse memory &
settings; the label then identifies the trigger from that read. A profile with
custom shifted mappings and no usable trigger is rejected before software control
takes ownership. To change a trigger, edit its **Normal** assignment. It stays
available on both layers. Scroll up/down can toggle software HyperShift; use a
button that can stay pressed for held HyperShift. V3-only shifted controls do not
require a trigger on the V2 unless that profile also assigns shifted V2 controls.

The macro editor supports recorded input, editable event rows, and comma-separated
chords such as `Alt+H, O, A` or `Ctrl+B, Alt+S`. Set **Key hold** and **Between
chords** before choosing **Build steps**. **Replace delays…** changes all existing
delay rows without inserting pauses between simultaneous chord members.
Recording opens physical input devices only after Start and never grabs them;
another remapper's exclusive ownership may make its mouse events unavailable.
Choose **Recorded timing** or **Fixed delay between events** before starting.
Press **F12** to finish without capturing the stop-button click. Keys still held
at that point are released in the recorded macro, with their final hold timing
preserved. A dropped or disconnected input ends the recording with a visible
error; **Start recording** then starts a fresh capture. Pointer movement is
optional and off by default; virtual inputs are excluded.

**Launch program** supports **Choose application…** for installed desktop apps,
or **Browse…** for an executable/script with explicit arguments. The app picker
uses the [system desktop registry](https://docs.gtk.org/gio/type_func.AppInfo.get_all.html)
and saves the application ID, so it can resolve the installed entry when used.
GIO handles desktop launch settings, including working directory and D-Bus
activation. Command arguments remain literal; Gillete does not interpret them
as a shell script. Failed launches appear in Software control without disabling
mouse remapping. Launch actions require the Linux service.

The shortcut examples are optional imports. Pin/Automatic selections persist
locally. A running service validates the selection before saving and applying it.
When the service is confirmed offline, selection only saves the preference;
an unavailable or timed-out service never triggers an unvalidated local switch.
The Software control tab starts the background service and explicitly
enables each mouse. Both mice start disabled by default. The Startup tab lets
you explicitly select which mice to enable on future service starts. It waits
for focus and suspend monitoring, then checks the emergency shortcut and input
ownership before activation. Saving startup choices does not change current
software control. Existing configurations retain the disabled default.
The tray menu provides profile pins and Automatic for each mouse, enable/disable,
and stopping software actions. Closing the editor hides it when a system tray
is available; **Quit editor** exits the UI while the service can continue.
Opening Gillete again brings back the existing editor for that profile file.
Ctrl+Alt+Pause is the default emergency stop for generated actions. In **Startup**,
choose Pause or F1–F12 with optional Ctrl/Alt/Shift/Super modifiers and select
**Save emergency shortcut**. Stop and restart the background service
to apply it. Saving does not change the active shortcut or desktop bindings;
Software control shows the active choice and any saved choice awaiting restart.
Existing configurations keep the default. The preference belongs to this local
installation and stays unchanged when importing or duplicating profiles.

An existing Hyprland binding on the selected chord prevents activation. Gillete
uses the compositor's [Lua bind/unbind interface](https://wiki.hypr.land/configuring/core/binds/)
or its older keyword interface, checking registered state before and after.
An interrupted installation retains an ownership receipt for recovery, including
a command whose reply was lost. Cleanup preserves changed/shared bindings and
retains recovery data when it cannot verify removal. The configurable path is
tested with simulated compositor replies; live desktop acceptance remains pending.

The service uses temporary driver mode and evdev ownership plus uinput output.
It restores normal mode on disable/shutdown. Program focus changes select local
profiles without writing onboard bindings. Suspend/disconnect/focus loss cancel
macros and turbo; ordinary unchanged mouse dragging survives a focus transition.
Buffered presses from before a cancellation are suppressed until release and a
fresh press, including reports still waiting in Linux's raw-input buffer.
Active-window events cancel generated actions before waiting for a window query.
The event reader continues during that query, and newer events invalidate stale
results. While focus details are pending, pointer motion and releases continue;
new mapped presses, scroll actions and queued button commands wait for settled
focus and a fresh press. Title-only refreshes keep an unchanged profile's macros
running. Software control reports when the active window is being refreshed.
Delayed button commands are discarded if their profile/focus context changed.
Generated keys are released before shutdown waits for an in-flight USB operation;
that operation completes before the transport closes and normal mode is restored.
Do not enable two remappers for the same mouse. The service reports ownership
conflicts instead of stopping another application.
If focus monitoring disconnects, new mapped input is blocked and normal mouse
mode is restored. Reconnection waits for monitoring to return; macros do not
resume automatically.
A wireless mouse waking from sleep sends input before its receiver answers
queries, sometimes for several seconds. The session keeps running through that:
the pointer moves at once, new presses are held back until the mouse confirms
it is still in driver mode (at most 15 seconds), and then mapping resumes with
no reconnect. A mouse that comes back in normal mode (it was switched off and
on) reconnects at once.
When a session does end because the mouse stopped answering, the service
watches the mouse's input nodes, read-only, and starts a new session as soon as
the mouse sends anything (about a second after it wakes). With no input it
retries only rarely, backing off to five minutes, because every attempt is a
burst of radio traffic that can keep an idle mouse from sleeping. A reconnect of
the same mouse reuses its last full read (a few queries instead of one per
stored button); enabling a mouse, a replug or a suspend reads it in full again.
Software control shows "reconnects when the mouse is used", the retry countdown
or the reason it is waiting. Reconnection requires one transport for that model and
working desktop monitoring; any retained mode lease is recovered before new
input ownership. Mapping, permission, ownership and recovery errors stop automatic
activation and remain visible until addressed. A device retry never resends an
uncertain settings write or restarts an old macro.

**Start with desktop** is a separate opt-in in the Startup tab. It creates an
[XDG autostart entry](https://specifications.freedesktop.org/autostart/latest/)
for Hyprland/UWSM, opening the tray and starting the service at the next login.
It preserves a conflicting existing entry instead of overwriting it. Plain
Hyprland sessions need an XDG autostart manager, or may launch
`gillete gui --background --start-service` from their own session startup.
Desktop launch arguments
follow the [Desktop Entry Exec rules](https://specifications.freedesktop.org/desktop-entry/latest/exec-variables.html).

On Hyprland, Gillete compiles a complete keymap for its uniquely named virtual
output. F13–F24 keep their function-key symbols with all256 core modifier states;
modifiers remain available to application shortcuts. This also fixes the higher
level Shift+Super+F23 and Control+Super+F24 aliases left by the standard option.
Layouts, variants, other options and regular keys are preserved. The private
file is loaded only for Gillete's output, with symbol-based compositor shortcuts.
Input ownership waits until Hyprland reports the compiled map's unique layout
marker. Reloads, layout/option changes, replaced outputs or changed files stop
the affected software session. Disabling closes the output before removing its
private file, without changing global or physical-keyboard settings.

An inherited custom `kb_file` must use an absolute path (a leading `~` is
supported); invalid or unsupported maps block activation instead of falling
back to US. The integration and complete modifier matrix pass offline tests;
the V3 all-controls test now verifies its base/Shift/Alt/Shift+Alt F13–F24 delivery
in Qt plus Ctrl/Ctrl+Alt on F13. Other application/layout/reload scenarios remain
pending. See
[virtual function-key maps](docs/virtual-function-keymap.md).
Onboard F-key assignments still depend on the receiving computer's keyboard
configuration; the [physical-keyboard research](docs/native-keyboard-compatibility-research.md)
records the limits of automatic setup for the real mice.

"Stored mouse assignment" refers to the actual saved binding, including existing
Synapse customizations. Unknown firmware actions stay intact in onboard previews
and recovery data. Software activation is blocked if a selectable profile inherits
an action whose software behavior is not implemented; it is never replaced with a guessed
factory mapping. Several existing V2 firmware actions still need this work.

After **Read mouse**, select **Create Linux profile from this read…** to review
both layers of the selected stored slot. Recognized actions become editable
overrides for that mouse in a new local profile; other mice keep their stored
assignments. Unresolved rows default to **Keep stored**. You can explicitly
disable individual rows in the Linux profile, including device actions that
cannot run through the service. The review shows HyperShift triggers and known
device prerequisites. Creating the profile does not activate it, change defaults,
pins or program rules, start remapping, or write the mouse. It copies the last
read, including an inactive assigned slot, rather than making a complete onboard
backup. DPI/polling settings and opaque native data are not imported.

The mouse-memory view now identifies stored turbo parameters and macro
references, while marking unverified timing and unavailable macro content.
On the V3 receiver with firmware1.1, **Read mouse** also retrieves supported
once-only keyboard sequences and counted single-key macro bodies. It requires
the reference to be in the catalog, reads the complete bytes twice and rechecks
the referring bindings.
**Keep stored** can then reproduce that exact key/delay sequence through the
Linux service; the virtual keyboard handles its base function-key mapping.
Activation rechecks bodies required by selectable profiles before input ownership.
Explicit host overrides do not depend on unused native bodies. Missing, changed,
mouse, held/toggle and counted multi-key native macros remain unresolved.
This integration is tested in simulation; its combined live acceptance is pending.
It does not upload, alter or delete any macro, and an inspection snapshot remains
insufficient for a complete native macro backup.
Counted bodies retain their encoded delays, including the final iteration's
trailing wait. Their Linux action uses zero **extra macro gap**, so playback
does not add another delay between iterations. Creating a Linux profile from
the read preserves the count, timing and both layers; the editor accepts a zero
extra gap for macros while keeping turbo's positive interval requirement.
Software focus/profile changes and Stop still cancel these stored macros and
release their keys. Native firmware playback continues to use its own lifecycle.
The [remaining protocol research](docs/remaining-protocol-research.md) records
the REA capture analysis and the evidence still needed for those actions and
the V3 wired transport.

**Standalone mappings…** lets each named profile keep separate alternatives for
each mouse and layer. For example, keep `Ctrl+K, M` as the Linux macro on side12,
then choose F24 as that button's standalone alternative. **Save choices locally**
stores the preference in the profile, including import/export; it does not write
mouse memory. **Follow profile** removes an alternative. **Keep stored** explicitly
preserves that layer's existing mouse assignment, including an unknown Synapse
function. Unassigned HyperShift alternatives inherit the normal alternative unless
the Linux profile already has an explicit shifted assignment.

Mouse memory reads assigned slots and compares each button layer with
the Linux action, current mouse assignment and proposed saved assignment side by
side. The preview focuses on changed and blocked rows. Clear the filter to
see unchanged rows as well. Only **Save to Mouse** writes those assignments. Software-only actions still
block saving until you choose supported alternatives. The Linux service continues
using the original profile actions. For supported native macros, read the V3
receiver and select **Review native macro profile…**, then explicitly choose
**Save to Mouse**. The current acceptance gate covers firmware 1.1, active
slot1 as the sole assigned slot, keyboard sequences played once, and counted
single-key macros on normal/HyperShift layers. Multiple buttons can share their
macro data. The native count field permits1–255 iterations; the physical test
exercised three F24 presses. Native counted playback runs to completion and
includes its trailing gap after the final iteration. Use Linux service playback
when focus-based cancellation is required.
Native counted multi-key sequences, held/toggle/turbo, mouse macros, V2 macro storage
and wired V3 remain gated; those actions continue to work through the Linux
service. Native F13–F23 desktop interpretation is also gated pending scoped
keyboard-map validation; the Linux service's virtual keyboard already has its
function-key correction. These are remaining implementation/acceptance requirements.

Native saves verify macro data before assigning references and preserve full
transaction originals. **Restore from recovery journal…** accepts the native
save's `profile.json`, restores affected original mappings and removes only
verified unreferenced new objects. Later unrelated DPI/button edits are preserved;
shared or unmatched macro objects are retained and reported. Missing/changed
original dependencies or edits to affected mappings block unsafe restoration.
Byte-identical objects from the same named profile
are reused after metadata/data verification; unchanged saves require no new
objects. Changed objects are retained for undo, and the preview shows new/reused
counts and free-space/slot limits. **Manage native macro storage…** reviews the
current catalog against validated local native-save artifacts. It permits only
explicitly selected, unused objects whose complete metadata and event bytes
match; assigned, foreign and modified objects stay on the mouse. The dialog
lists affected recovery records and requires acknowledgement when deleting
their original data could break undo or complete-state verification. Changing
the selection resets that acknowledgement. Nothing is preselected.

Cleanup rechecks all button banks/layers, ownership and local history before
each deletion, retaining exact selected bytes in a private `cleanup.json` receipt.
The progress window can stop between checks. An uncertain reply stops the batch;
fresh catalog reads identify absent IDs without repeating a deletion. Review
storage again to choose any remaining objects. Old save records and Linux
profiles are preserved. Deleted data is not automatically re-uploaded for undo.
Deletion may free slots while leaving bytes reclaimable rather than already
free; formatting/defragmentation remains excluded. This integrated cleanup path
passes simulation/GUI checks; live acceptance is pending. See
[managed native storage](docs/native-storage.md).

Assignment-only slot backups refuse nonzero native
macro references because they cannot restore the referenced data; retain the
full native recovery journal and exported Linux profile instead.
Recovery journals live under
`$XDG_STATE_HOME/gillete/onboard` (normally `~/.local/state/gillete/onboard`).
Disable software control for the selected mouse before direct mouse-memory
operations. Native macro review/save/undo queries the service's actual ownership
state: the selected model must have no requested, active, stopping or pending
startup session. An idle background service and software control of the other
mouse can remain running. Unknown or unavailable service status blocks the
operation; the app never disables a mouse or stops a service automatically.
Transport exclusivity and normal-mode checks still guard the subsequent access.
**Edit DPI and
polling…** opens the native settings editor after reading the active slot. It
supports 1–5 stages, a selected stage, separate or linked X/Y DPI, and receiver
rates of 125/500/1000 Hz. Review the before/after values before saving. Current
DPI and the stage table are preserved separately, including existing Synapse
values that differ. Settings saves reject stale previews and keep recovery
journals for the entire affected group. Physical settings acceptance is ongoing.
The **DPI** card above it does the same through the running service, without
disabling the mouse. With **Put this DPI back whenever the mouse reconnects**
on (the default), the last DPI set there or by a mapped DPI button is kept in
`~/.config/gillete/devices.json` and set again at the start of every session.
That undoes DPI changes the mouse's own buttons made while Gillete was not in
control. Reconnecting leaves a matching DPI alone. Choosing a numbered stage
also selects that stage for subsequent DPI steps, even when multiple stages
have the same value. If a local preference save fails, the service reports
that the change applies only to this session. Correct the storage problem
and set the preference again before restarting the service.
The same read shows reported battery level and firmware when those queries
succeed; unavailable values are identified explicitly.

**Verify after restart…** opens a read-only, user-paced
check for either receiver. Select a completed **Save to Mouse** binding journal
and stop software control first. After the baseline is read, the dialog asks
you to power-cycle the mouse while leaving the receiver connected. Confirm
when it is awake. It then asks you to unplug the receiver, waits until its
absence is observed, and lets you check again after reconnecting to the same
USB port. A new USB enumeration, the same hardware identity and firmware,
unchanged assigned slots, and matching stored/active bindings are required.

The check writes a separate private receipt under the recovery directory and
leaves the save journal intact. Changed or restored journals, stale bindings,
and active-slot mismatches cannot pass. Each read has a bounded query/time
budget; the dialog has a five-minute overall limit and waits for an in-flight
read before closing. A transient timeout after preparation allows an explicit
retry. Closing the check leaves your saved assignments in place.
The receipt distinguishes a reported mouse power cycle from observed receiver
disconnection/re-enumeration. It verifies readback of the recorded bindings;
physical button output, settings persistence and broader model acceptance
remain separate tests. This workflow has been tested in simulation; the user's
receiver-replug acceptance is still pending.

## Diagnostics and tests

```bash
PYTHONPATH=src python -m gillete.cli devices
PYTHONPATH=src python -m gillete.cli validate
PYTHONPATH=src python -m gillete.cli example herdr
python -m pytest -q
```

The tests need Python 3.14, libxkbcommon 1.11 or newer with xkb-data
(xkeyboard-config), GObject introspection for GLib and Gio, and cairo. On Arch,
Gillete's dependencies plus python-pytest and ruff are enough. Elsewhere,
install the pinned Python packages in a venv and run the suite and the linter:

```bash
python -m pip install -r requirements-dev.txt
python -m pip install -e .
python -m pytest -q
ruff check
```

`python tools/check.py` runs the linter at the pinned version and then the
suite, which is what CI runs. To run it before every commit, arm the hook once
per clone with `git config core.hooksPath .githooks`.

`tests/conftest.py` gives every test a temporary HOME and XDG directories,
offscreen Qt, no session bus or compositor and no picture downloads, so the
suite never touches the running service, your profiles or a mouse. CI
(`.github/workflows/test.yml`) runs the same commands on a GitHub-hosted
Ubuntu 26.04 runner for every push and pull request.

The opt-in `.venv/bin/python tools/diagnose_fkeys.py --all-function-keys`
opens a short-lived Wayland window and checks actual F13–F24 delivery through
the engine and uinput. It requires focus, emits only into its own active window,
and never opens a physical mouse. The original F23 regression can be reproduced
with `--raw --uncorrected`; do not use that mode if TouchpadOff is bound to a
desktop action.

`example` uses a simulated output sink; it does not type into another program.
The explicit `snapshot --product 00b4` or `snapshot --product 00e8` command
requires hidraw access and reads firmware/mode/battery and assignment descriptors.
It submits read-query feature reports, never setting commands. Snapshot output
contains device identity and should be kept private. Running the entire GUI as
root is not required or recommended.

The development software-test harness supports both receivers, with a read-only
preview before live activation:

```bash
python -m gillete.guided_service prepare --product 00b4 --directory evidence/v2-software-test1.local
# Review the printed temporary mappings before running the test.
python -m gillete.guided_service run --directory evidence/v2-software-test1.local --seconds 180
```

Use `00e8` for V3 and a new directory for each attempt. This test changes live
mouse behavior and generates keys. Its private profile masks undecoded firmware
actions and device-setting actions explicitly; the preview lists the effect
inside and outside the test window. The current V2 plan also disables the four
old MapleStory macros retired by the owner. Normal decoding remains strict.
The test window shows model-specific instructions and starts its countdown only
when the service is active with that window's profile. Closing it stops the test;
Ctrl+Alt+Pause stops generated actions. Cleanup verifies normal mode, saved
bindings, profile selection and saved settings. Recovery journals remain under
the test directory's `run/state/gillete/onboard/` if verification fails.

A separate **all-controls** plan is prepared for complete receiver mapping
acceptance. It guides 42 V2 or 50 V3 control/layer taps, including the HyperShift
trigger itself through a second trigger assignment. Each pass needs a routed
mouse press/release and the corresponding key pair in the window; typing a
marker on the keyboard alone cannot pass. Both receivers have passed their
complete50/42-pair suites with verified normal-mode restoration and unchanged
saved state. It uses an isolated service and
bounded control tracing, leaves saved bindings/settings unchanged, and restores
normal mode on exit. The separately documented wired V3 suite also passed all
50 pairs; standalone writes and wider lifecycle acceptance remain separate.

```bash
python -m gillete.guided_service prepare --product 00e8 --suite controls --directory evidence/v3-all-controls1.local
# Review every temporary binding before authorizing this separate test.
python -m gillete.guided_service run --directory evidence/v3-all-controls1.local --seconds 600
```

Use `00b4` and a new directory for V2. The window advances after a verified tap;
release the HyperShift trigger when instructed. **R** retries a failed attempt
without deleting its evidence; **Escape** ends the test and restores mode.
See [software control acceptance](docs/software-control-acceptance.md) for scope,
markers, receipts and interrupted-run recovery. The existing shortcut/turbo
test remains a separate plan; wired acceptance remains gated.

An opt-in firmware diagnostic prepares private evidence for unresolved macro
storage and DPI selectors, without changing mappings or settings:

```bash
python -m gillete.firmware_probe --product 00b4 --output evidence/v2-firmware-read1.local.json
```

Use a new report path and an awake mouse in normal mode. Product `00e8` selects
the V3 receiver; wired probing remains separate and unverified. `--sections macros`
or `--sections dpi` narrows the queries. An explicit V3 receiver-only polling
inspection is also prepared:

```bash
python -m gillete.firmware_probe --product 00e8 --sections polling --output evidence/v3-polling-read1.local.json
```

It queries only currently assigned profile IDs with the separate profile and
high-speed getters. Successful replies are read again after baseline verification;
unknown codes retain their bytes and never default to 8000 Hz. A clean device
rejection stops that command family; transport, framing or selector failures
stop remaining polling candidates without retrying. Normal mode, firmware,
identity, active-mirror and active-slot bindings and saved settings are compared
before/after.
These observations cannot prove Synapse's conditional route, actual report
cadence or setter/retention support. Wired querying stays separate; the settings
editor still offers only 125, 500 and 1000 Hz. No polling experiment was run
to prepare this diagnostic. See [protocol findings](docs/remaining-native-protocols.md).
The [feature-parameter trace](docs/synapse-polling-feature-flags.md) resolves the
retained model startup's named high-speed flags as absent, while retaining a
separate dual-link path. Cached Linux USB metadata describes a 1 ms interrupt
interval for these connected receivers; neither observation measures actual
motion cadence or admits additional polling rates.

`--include-macro-data` captures bounded
raw bytes plus an inert interpretation of recognized key, mouse, wheel, delay and
cursor records beside the raw bytes. Unknown or incomplete records retain
their unparsed remainder; held inputs are reported without invented releases.
Only nonzero IDs enumerated from the catalog are read, within the source-backed
15-bit ID and existing byte/count limits. This does not create playable actions.
Reports contain device
identity and, if requested, macro contents; files are private and summaries omit
both. Query failures retain their device/transport errors in the report.
Readback alone establishes neither native macro playback, temporary DPI writes
nor an effective polling rate; this diagnostic enables no new application
capability automatically.

A separate development experiment can test DPI getter independence before
per-program hardware sensitivity is implemented:

For a user-paced sensitivity/power-cycle observation, `gillete.dpi_sensor_probe`
provides read-only `prepare` followed by explicit `run`. Preparation can select
an exact lower DPI with `--dpi` (prepare-only); otherwise it uses roughly half
the original value. The run waits up to three minutes for reported observations
in its private run directory, then verifies protected state and restores the
original settings. Timeout/cancellation also attempts restoration, with a
retained journal recoverable through `gillete.dpi_probe recover`. A reported
power cycle is labeled as user-reported, not observed USB removal. No automatic
hardware capability is enabled by these experiments.

`gillete.dpi_replug_probe` provides a separate receiver-retention experiment.
Its read-only `prepare` records the receiver's port and USB enumeration address
as well as the complete original mouse state. Explicit `run` writes the
prepared lower DPI, closes the descriptor and waits up to three minutes for
observed USB removal and a new enumeration address on that same port. It then
opens a fresh transport, reads protected state and restores the original values.
USB enumeration alone does not mean the mouse radio can answer yet. Reconnect
also waits for current read/write access to the new configuration HID node,
allowing udev/seat permissions to finish before opening it. This wait does not
change permissions or treat an inaccessible existing node as USB removal.
Reconnect
and restoration preflight retry only transient getter failures using fresh
transports, with a per-phase 2048-read allowance shared across attempts, at most 16 attempts and a
45-second limit checked between attempts. Identity/state errors stop the test;
setter failures never enter that retry loop.
If the receiver remains absent at timeout, restoration is unverified and the
journal is retained for `gillete.dpi_probe recover` after reconnecting it.

`gillete.dpi_driver_probe` isolates DPI validation in temporary driver mode.
Read-only preparation retains originals; explicit run journals both mode and
settings, enters driver mode, applies the prepared lower DPI and waits up to
three minutes for a movement-only observation. Use another mouse for clicks.
It restores normal mode before repairing/verifying original settings and
bindings. Recovery must use this module's `recover --directory` command so
the mode journal is restored before the DPI journal. This test neither grabs
input nor starts software remapping, and does not automatically enable DPI
switching in the application.

```bash
python -m gillete.dpi_probe prepare --product 00b4 --directory evidence/v2-dpi-selector1.local
# Review the exact proposed DPI change and original saved settings first.
python -m gillete.dpi_probe run --directory evidence/v2-dpi-selector1.local --hold-seconds 3
# Only if the experiment retains an unresolved recovery journal:
python -m gillete.dpi_probe recover --journal evidence/v2-dpi-selector1.local/run/journal.json
```

`prepare` is read only. `run` briefly changes DPI through candidate selector zero
and restores it; recovery may also restore original saved DPI/stages/polling if
their readback changed. Use a new private directory and an awake mouse in normal
mode, with software control disabled. Both receivers are supported by this
experiment; wired operation remains gated. All known controls in the active
mirror and every assigned slot are checked, including opaque Synapse bindings.
No binding, profile-selection or mode setter is used. Interrupting the experiment
requests cleanup; disconnected or unverifiable restoration retains its journal.

The hold is limited to 0–10 seconds, with a separate query/time budget checked
between device operations; restoration runs even after that budget expires.
Kernel I/O itself can exceed the deadline. A successful result establishes only
the observed getter separation and restoration. Coupled getters do not prove a
permanent write; separated getters do not prove sensor behavior or persistence.
Physical movement, power-cycle/receiver-replug checks and driver-mode validation
are still required before enabling automatic profile DPI. This tool neither
enables that feature nor substitutes software pointer scaling. Physical execution
of this experiment remains deferred during the current development session.

V3 wired inspection has its own read-only diagnostic:

```bash
# Read descriptors and driver associations from sysfs; no HID queries.
python -m gillete.wired_probe --output evidence/v3-wired-descriptors1.local.json
# Also test the two candidate configuration routes with getter requests.
python -m gillete.wired_probe --query-routes --output evidence/v3-wired-reads1.local.json
```

Use a new report path each time. The second command requires an awake V3 on its
USB cable in normal mode. Its receiver may stay attached: the cable is selected
by product ID and USB ancestry. The tool records all four descriptors, hashes,
report sizes and bound drivers. It checks device-node identity around queries
and tries interface03 only if the interface00 bootstrap fails. A working route
is checked for firmware, normal mode, profile inventory, active/stored bindings
and settings. Reports include private hardware identity and raw assignments.
Queries are bounded to 256 requests/120 seconds per route between kernel calls.

No input is captured, and no mode, setting, profile or binding setter is admitted.
A successful report identifies a read-only route; it does not enable wired
remapping or saving. On2026-11-11 the development V3 passed225 getter requests on
interface00 with matching before/after state, including its1600×1600 DPI.
Interface03 was not tried after that success. The bundled descriptor fixtures
remain public contributor evidence; the private local report records the live
measurement. Wired physical controls and write/persistence acceptance remain
separate requirements.

The raw-mode experiment requires approval for its temporary mode/input scope:

```bash
python -m gillete.wired_capture prepare --inspection evidence/v3-wired-reads1.local.json --directory evidence/v3-wired-capture1.local
# Only after approval for temporary driver mode and physical button capture:
python -m gillete.wired_capture run --directory evidence/v3-wired-capture1.local
```

Preparation checks the completed read-only inspection and current USB metadata;
it sends no HID requests. Run checks fresh state before journaling temporary
driver mode, then records only this wired mouse for up to180 seconds/4096 retained
reports. Pointer-only duplicates are suppressed; retained raw reports can contain
motion fields. It takes no input grabs and creates no virtual keyboard. Live
button behavior can differ while driver mode is active. No binding, macro, DPI,
polling or profile setter is permitted. The V2 and its remapper remain available.
Normal mode is restored and the captured active/stored bindings and settings
are compared afterward; this does not compare all flash or unknown inventory IDs.

Ctrl+C/SIGTERM runs cleanup. After interruption, retain the directory and use
`python -m gillete.wired_capture recover --directory evidence/v3-wired-capture1.local`.
Recovery permits a new wired enumeration only with matching descriptors, firmware
and serial. It restores normal mode alone and reports other state differences
without replacing current settings. Getter/mode-only helpers are shared with
the main app's validated wired read/software path; saved-state setters remain gated.

The development wired capture passed on 2026-11-11: all 25 controls and the
ring+side12/left+side1 holds were observed, followed by verified normal mode
and unchanged saved state at 1600 DPI. A sanitized input excerpt is bundled
with source tests. The separate software experiment below subsequently passed
all 50 control/layer pairs, with normal mode and 1600 DPI verified afterward:

```bash
python -m gillete.wired_acceptance prepare --capture evidence/v3-wired-capture1.local --directory evidence/v3-wired-controls1.local
# After separate approval for input ownership and virtual-key generation:
python -m gillete.wired_acceptance run --directory evidence/v3-wired-controls1.local
```

Preparation is getter-only and opens no window or input grab. For software
testing, connect only the V3 cable transport; unplug its receiver if present.
The V2 stays available. The isolated window guides 50 taps over both layers,
including the HyperShift trigger through an alternate trigger, for up to ten
minutes. F13–F24 markers with Shift/Ctrl/Alt may reach desktop shortcuts.
Escape stops the test. Cleanup restores normal mode and checks the 50 captured
stored descriptors, settings, assigned slot and firmware. No native object,
binding, DPI, polling or wheel setter is permitted. Unknown stored actions and
device-setting actions are temporarily masked outside the pad too, as listed
in the proposal; main profiles and input-remapper stay untouched.

After interruption, stop software control before running
`python -m gillete.wired_acceptance recover --directory evidence/v3-wired-controls1.local`.
Recovery accepts fresh nodes after replug only with matching descriptors,
serial and firmware, restores only owned mode journals and verifies the saved
snapshot without repairing unrelated state changes. Retain all evidence if
verification fails. Wired onboard saving remains gated.

The normal **Read mouse** flow now supports the tested V3 cable, including
creating an inactive Linux profile from its 50 stored bindings. Software control
uses the same validated decoder and mode guards. The backend requires the exact
captured descriptors, hid-generic/usbhid, firmware01010000 and sole active slot1.
Unsupported firmware/drivers fail before input ownership. Connect only one V3
transport when enabling software control. No development proof files are needed
for normal app use, and enabling it still requires an explicit user action.

Wired binding/macro/settings writes and saved-state recovery remain unavailable.
The DPI/polling values can be read, while their editor/save controls stay disabled.
Existing device-setting actions must be explicitly remapped or disabled for
software use; they cannot silently issue unverified wired setters. Host keys,
macros, turbo, profile switching and HyperShift use the Linux service. Owned
input-mode recovery is available through the normal recovery flow or
`gillete recover --product 00e7 /path/to/mode-owned.json`. Source profiles,
input-remapper and startup preferences are unchanged by this integration.

The next native-writing experiment has a separate, narrow tool:

```bash
python -m gillete.wired_binding_probe prepare --directory evidence/v3-wired-binding1.local
# Only after approval for changing one saved binding:
python -m gillete.wired_binding_probe run --directory evidence/v3-wired-binding1.local
```

Preparation reads current state and proposes normal side12 -> F24 for up to
180 seconds, followed by exact restoration. It requires simple keyboard originals
with the known reply metadata. Run admits only that control/layer's F24/original
setter and observes F24 on the selected wired mouse without grabs or injection.
Other mappings, modes, settings and macro objects cannot be written. Interrupted
or failed tests retain a binding journal; the dedicated `recover` operation can
restore an owned candidate, preserving unrelated DPI edits and refusing to
overwrite a later target edit. This initial test checks mapping/readback and a
physical press only, not power-loss persistence. The development run passed on
2026-11-11: F24 down/up was observed, and normal mode, original bindings/settings
and 1600 DPI were restored with exactly two setting commands.

Power/cable retention has a separately prepared experiment:

```bash
python -m gillete.wired_binding_replug prepare --directory evidence/v3-wired-retention1.local
# After approval for a fresh temporary F24 binding and the physical cycle:
python -m gillete.wired_binding_replug run --directory evidence/v3-wired-retention1.local
```

After REPLUG READY, switch the V3 off, unplug its USB cable, wait five seconds,
switch it on and reconnect to the same port. Keep the V2 available. Wait for
TAP READY before pressing/releasing side12. There is a three-minute replug
window and a separate three-minute key observation window; preparation/recovery
have their own bounded getter retries. Old HID handles close before unplugging.
The tool requires observed removal/new enumeration, checks identity/firmware
and retained F24/protected state, then restores the exact original binding.
It retries only getter readiness, including transient access failures; it never
replays the setter path. Known keyboard-size encoding differences are recorded
and compared semantically for F24; other state stays strict.

After interruption, retain the directory and use the module's `recover`
operation once the wired mouse is connected again. Current unrelated edits are
preserved; a changed target is not overwritten. Raw USB evidence establishes
re-enumeration, while the physical off/on sequence needs the user's confirmation.
It does not identify NVM technology or prove battery-removal retention. The first
development attempt read back retained F24 after reconnection, then lost the
device during key observation when a second USB disconnect occurred. No F24
press was recorded. A later dedicated recovery restored the original binding,
normal mode and complete captured state at 1600 DPI. The full acceptance test
needs a repeat; normal wired onboard saves remain gated. Disappearance during
device selection uses the existing bounded getter retries, while a receiver or
ambiguous V3 transport is rejected without retrying or replaying a setter.

Service CLI commands:

```bash
gillete daemon
gillete control status
gillete control enable --model v3
gillete control stop-actions
gillete control disable --model v3
gillete control shutdown
```

Use `gillete recover --product 00e8 /path/to/journal.json` for an explicit
identity-checked recovery after an interrupted binding, mode or supported
device-setting transaction. Retain the journal until recovery is verified.

### Build and check a release

From a clean checkout:

```bash
python tools/build_arch.py
python tools/check_package.py
```

The builder requires git, uv, pacman and makepkg. It refuses a working tree with
uncommitted or untracked files and builds only the committed tree, with the
hash-pinned build tools in `requirements-build.txt` and `SOURCE_DATE_EPOCH` set
from the commit. It writes the source archive, wheel and Arch package to `dist/`,
plus `dist/build-manifest.json` with the commit, each file's name and SHA-256,
the build date and this host's installed version of every runtime dependency.
`check_package.py` refuses a manifest from another commit or `pkgrel`, or a
file that was replaced after the build, then runs the whole test suite from the
built source archive and smoke-tests the package and the wheel. The version is written only in
`pyproject.toml`; a new package release of the same version raises `pkgrel` in
`PKGBUILD`. The package's Python dependency is bounded to the build interpreter's
minor version, so rebuild after a Python minor upgrade (see the
[operations runbook](docs/operations.md)). The checks do not install
anything on the host. No service or input-remapper migration is automatically
enabled by packaging.

See the [approved specification](docs/specification.md),
[feasibility and hardware evidence](docs/feasibility.md), and
[reuse investigation](docs/reuse-investigation.md).
