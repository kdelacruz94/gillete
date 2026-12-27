# Hands-on hardware checks

Development tools that were used to learn how these mice behave and to accept
each feature on real hardware. Nobody needs them to use Gillete. They live in
`gillete.lab`, run one at a time from a terminal, and neither the service nor the
editor ever starts one.

Run the commands on this page from the root of a checkout with `export PYTHONPATH=src`
set first. Without it they use the installed release, if there is one, not the checkout.

Ask the owner of the mouse before running anything marked "yes" below, use a
new evidence directory for every attempt, and keep that directory until the
tool reports that everything was restored.

| Tool | What it does | Takes over input | Writes saved memory |
| --- | --- | --- | --- |
| `gillete.lab.wired_probe` | reads descriptors and settings routes of a wired V3 | no | no |
| `gillete.lab.firmware_probe` | reads macro, DPI and polling data | no | no |
| `gillete.lab.guided_service` | guided test of remapping, for either receiver | yes | no |
| `gillete.lab.wired_capture` | records raw button reports of a wired V3 | driver mode only | no |
| `gillete.lab.wired_acceptance` | guided test of remapping on the cable | yes | no |
| `gillete.lab.driver_capture` | records raw reports of a receiver mouse | driver mode only | no |
| `gillete.lab.dpi_probe` | changes the DPI for seconds, then restores it | no | **yes**, temporarily |
| `gillete.lab.dpi_sensor_probe` | the same, for a user to feel | no | **yes**, temporarily |
| `gillete.lab.dpi_replug_probe` | the same, across a receiver replug | no | **yes**, temporarily |
| `gillete.lab.dpi_driver_probe` | the same, in driver mode | driver mode only | **yes**, temporarily |
| `gillete.lab.settings_check` | changes DPI, stages and polling, then restores them | no | **yes**, temporarily |
| `gillete.lab.guided_test` | saves one button through a receiver, then restores it | no | **yes**, temporarily |
| `gillete.lab.wired_binding_probe` | saves F24 on one wired V3 button, then restores it | no | **yes**, temporarily |
| `gillete.lab.wired_binding_replug` | the same, across a cable replug | no | **yes**, temporarily |
| `gillete.lab.native_macro_probe` | uploads one macro to the V3, then removes it | no | **yes**, temporarily |
| `gillete.lab.native_profile_probe` | uploads two macros and assigns them, then restores | no | **yes**, temporarily |
| `gillete.lab.native_sequence_probe` | the same for chords and counts, across a power cycle | no | **yes**, temporarily |

`control_validation`, `validation_plan`, `control_pad`, `validation_pad`,
`native_sequence_pad` and `native_macro_observer` are the plans, test windows and key
recorder the others use. Every tool
that writes journals the original bytes first, restores them at the end, on
Ctrl+C and on SIGTERM. After a run that was cut off, use the tool's own `recover`
command. The DPI sensor and replug probes are recovered with
`python -m gillete.lab.dpi_probe recover`, the others without a `recover` command with
`gillete recover` and their journal.

Most tools have two steps: `prepare` only reads, and `run` makes the changes. Two
make changes as soon as they start: `gillete.lab.guided_test` and
`gillete.lab.driver_capture`. Both need `--journal` with the path of a new journal, and
`driver_capture` also needs `--product` with the USB product ID and `--output`, the file
for the reports.

What each run found is recorded in the [development log](progress.md), the
[macro validation notes](native-macro-validation.md) and the
[software control acceptance](software-control-acceptance.md).

## The stop shortcut

After an installation, a new stop shortcut or a Hyprland update, check once that the
service you use every day can be stopped from the keyboard. Nothing is written to a mouse:

1. Give a button a turbo that is toggled on, with a key that does no harm, such as F13.
2. Focus a window that shows key presses, such as `wev`, and start the turbo.
3. Press the stop shortcut (Ctrl+Alt+Pause unless you chose another). The key presses have to end at once.
4. Start the turbo again, hold a button that is assigned Shift, and press the shortcut once more. It has to
   work then, too.

The suite runs the command behind the shortcut against a service of its own. Only this
check shows that Hyprland runs it.

## Remapping test with a receiver

The development software-test harness supports both receivers, with a read-only
preview before live activation:

```bash
python -m gillete.lab.guided_service prepare --product 00b4 --directory evidence/v2-software-test1.local
# Review the printed temporary mappings before running the test.
python -m gillete.lab.guided_service run --directory evidence/v2-software-test1.local --seconds 180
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

### All controls

A separate **all-controls** plan is prepared for complete receiver mapping
acceptance. It guides 42 V2 or 50 V3 control/layer taps, including the HyperShift
trigger itself through a second trigger assignment. Each pass needs a routed
mouse press/release and the corresponding key pair in the window; typing a
marker on the keyboard alone cannot pass. Both receivers have passed their
complete 50/42-pair suites with verified normal-mode restoration and unchanged
saved state. It uses an isolated service and
bounded control tracing, leaves saved bindings/settings unchanged, and restores
normal mode on exit. The separately documented wired V3 suite also passed all
50 pairs; standalone writes and wider lifecycle acceptance remain separate.

```bash
python -m gillete.lab.guided_service prepare --product 00e8 --suite controls --directory evidence/v3-all-controls1.local
# Review every temporary binding before authorizing this separate test.
python -m gillete.lab.guided_service run --directory evidence/v3-all-controls1.local --seconds 600
```

Use `00b4` and a new directory for V2. The window advances after a verified tap;
release the HyperShift trigger when instructed. **R** retries a failed attempt
without deleting its evidence; **Escape** ends the test and restores mode.
See [software control acceptance](software-control-acceptance.md) for scope,
markers, receipts and interrupted-run recovery. The shortcut and turbo test is
a separate plan; the wired V3 has [its own test](#the-v3-on-its-cable).

## Firmware reads

An opt-in firmware diagnostic prepares private evidence for unresolved macro
storage and DPI selectors, without changing mappings or settings:

```bash
python -m gillete.lab.firmware_probe --product 00b4 --output evidence/v2-firmware-read1.local.json
```

Use a new report path and an awake mouse in normal mode. Product `00e8` selects
the V3 receiver; a wired V3 has [its own tool](#the-v3-on-its-cable). `--sections macros`
or `--sections dpi` narrows the queries. An explicit V3 receiver-only polling
inspection is also prepared:

```bash
python -m gillete.lab.firmware_probe --product 00e8 --sections polling --output evidence/v3-polling-read1.local.json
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
to prepare this diagnostic. See [protocol findings](remaining-native-protocols.md).
The [feature-parameter trace](synapse-polling-feature-flags.md) resolves the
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

## DPI experiments

A separate development experiment can test DPI getter independence before
per-program hardware sensitivity is implemented.

```bash
python -m gillete.lab.dpi_probe prepare --product 00b4 --directory evidence/v2-dpi-selector1.local
# Review the exact proposed DPI change and original saved settings first.
python -m gillete.lab.dpi_probe run --directory evidence/v2-dpi-selector1.local --hold-seconds 3
# Only if the experiment retains an unresolved recovery journal:
python -m gillete.lab.dpi_probe recover --journal evidence/v2-dpi-selector1.local/run/journal.json
```

`prepare` is read only. `run` briefly changes DPI through candidate selector zero
and restores it; recovery may also restore original saved DPI/stages/polling if
their readback changed. Use a new private directory and an awake mouse in normal
mode, with software control disabled. Both receivers are supported by this
experiment, a wired V3 is not. All known controls in the active
mirror and every assigned slot are checked, including opaque Synapse bindings.
No binding, profile-selection or mode setter is used. Interrupting the experiment
requests cleanup; disconnected or unverifiable restoration retains its journal.

The hold is limited to 0–10 seconds, with a separate query/time budget checked
between device operations; restoration runs even after that budget expires.
Kernel I/O itself can exceed the deadline. A successful result establishes only
the observed getter separation and restoration. Coupled getters do not prove a
permanent write; separated getters do not prove sensor behavior or persistence.
Physical movement, power cycles, receiver replugs and driver mode each need the
separate test below. This tool enables no feature of the app. What the runs on both
receivers found is in the [development log](progress.md).

### With the user moving the mouse

For a user-paced sensitivity/power-cycle observation, `gillete.lab.dpi_sensor_probe`
provides read-only `prepare` followed by explicit `run`. Preparation can select
an exact lower DPI with `--dpi` (prepare-only); otherwise it uses roughly half
the original value. The run waits up to three minutes for what you noticed, in
`run/observation.json` below the directory you chose, then verifies protected state and
restores the original settings. The file holds exactly
`{"slower": true, "power_cycled": true, "speed_after_cycle": "original"}`: `slower` is
whether the pointer was slower at first, and the last one is `original`, `slower` or
`unsure`. The READY line repeats this. Timeout/cancellation also attempts restoration, with a
retained journal recoverable through `gillete.lab.dpi_probe recover`. A reported
power cycle is labeled as user-reported, not observed USB removal. No automatic
hardware capability is enabled by these experiments.

### Across a receiver replug

`gillete.lab.dpi_replug_probe` provides a separate receiver-retention experiment.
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
journal is retained for `gillete.lab.dpi_probe recover` after reconnecting it.

### In driver mode

`gillete.lab.dpi_driver_probe` isolates DPI validation in temporary driver mode.
Read-only preparation retains originals; explicit run journals both mode and
settings, enters driver mode, applies the prepared lower DPI and waits up to
three minutes for a movement-only observation: `run/observation.json` with
`{"feels_usual": true}`, or `false`. Use another mouse for clicks.
It restores normal mode before repairing/verifying original settings and
bindings. Recovery must use this module's `recover --directory` command so
the mode journal is restored before the DPI journal. This test neither grabs
input nor starts software remapping, and does not automatically enable DPI
switching in the application.

## The V3 on its cable

### Read descriptors and routes

V3 wired inspection has its own read-only diagnostic:

```bash
# Read descriptors and driver associations from sysfs; no HID queries.
python -m gillete.lab.wired_probe --output evidence/v3-wired-descriptors1.local.json
# Also test the two candidate configuration routes with getter requests.
python -m gillete.lab.wired_probe --query-routes --output evidence/v3-wired-reads1.local.json
```

Use a new report path each time. The second command requires an awake V3 on its
USB cable in normal mode. Its receiver may stay attached: the cable is selected
by product ID and USB ancestry. The tool records all four descriptors, hashes,
report sizes and bound drivers. It checks device-node identity around queries
and tries interface 03 only if the interface 00 bootstrap fails. A working route
is checked for firmware, normal mode, profile inventory, active/stored bindings
and settings. Reports include private hardware identity and raw assignments.
Queries are bounded to 256 requests/120 seconds per route between kernel calls.

No input is captured, and no mode, setting, profile or binding setter is admitted.
A successful report identifies a read-only route; it does not enable wired
remapping or saving. On 2026-11-11 the development V3 passed 225 getter requests on
interface 00 with matching before/after state, including its 1600×1600 DPI.
Interface03 was not tried after that success. The bundled descriptor fixtures
remain public contributor evidence; the private local report records the live
measurement. Wired physical controls and write/persistence acceptance remain
separate requirements.

### Record the buttons

The raw-mode experiment requires approval for its temporary mode/input scope:

```bash
python -m gillete.lab.wired_capture prepare --inspection evidence/v3-wired-reads1.local.json --directory evidence/v3-wired-capture1.local
# Only after approval for temporary driver mode and physical button capture:
python -m gillete.lab.wired_capture run --directory evidence/v3-wired-capture1.local
```

Preparation checks the completed read-only inspection and current USB metadata;
it sends no HID requests. Run checks fresh state before journaling temporary
driver mode, then records only this wired mouse for up to 180 seconds/4096 retained
reports. Pointer-only duplicates are suppressed; retained raw reports can contain
motion fields. It takes no input grabs and creates no virtual keyboard. Live
button behavior can differ while driver mode is active. No binding, macro, DPI,
polling or profile setter is permitted. The V2 and its remapper remain available.
Normal mode is restored and the captured active/stored bindings and settings
are compared afterward; this does not compare all flash or unknown inventory IDs.

Ctrl+C/SIGTERM runs cleanup. After interruption, retain the directory and use
`python -m gillete.lab.wired_capture recover --directory evidence/v3-wired-capture1.local`.
Recovery permits a new wired enumeration only with matching descriptors, firmware
and serial. It restores normal mode alone and reports other state differences
without replacing current settings. Getter/mode-only helpers are shared with
the main app's validated wired read/software path; saved-state setters remain gated.

The development wired capture passed on 2026-11-11: all 25 controls and the
ring+side 12/left+side1 holds were observed, followed by verified normal mode
and unchanged saved state at 1600 DPI. A sanitized input excerpt is bundled
with source tests. The software experiment below then passed all 50
control/layer pairs, with normal mode and 1600 DPI verified afterward.

### Remapping test on the cable

```bash
python -m gillete.lab.wired_acceptance prepare --capture evidence/v3-wired-capture1.local --directory evidence/v3-wired-controls1.local
# After separate approval for input ownership and virtual-key generation:
python -m gillete.lab.wired_acceptance run --directory evidence/v3-wired-controls1.local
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
`python -m gillete.lab.wired_acceptance recover --directory evidence/v3-wired-controls1.local`.
Recovery accepts fresh nodes after replug only with matching descriptors,
serial and firmware, restores only owned mode journals and verifies the saved
snapshot without repairing unrelated state changes. Retain all evidence if
verification fails. Wired onboard saving remains gated.

### Save one button

The next native-writing experiment has a separate, narrow tool:

```bash
python -m gillete.lab.wired_binding_probe prepare --directory evidence/v3-wired-binding1.local
# Only after approval for changing one saved binding:
python -m gillete.lab.wired_binding_probe run --directory evidence/v3-wired-binding1.local
```

Preparation reads current state and proposes normal side 12 -> F24 for up to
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

### Save one button and replug

Power/cable retention has a separately prepared experiment:

```bash
python -m gillete.lab.wired_binding_replug prepare --directory evidence/v3-wired-retention1.local
# After approval for a fresh temporary F24 binding and the physical cycle:
python -m gillete.lab.wired_binding_replug run --directory evidence/v3-wired-retention1.local
```

After REPLUG READY, switch the V3 off, unplug its USB cable, wait five seconds,
switch it on and reconnect to the same port. Keep the V2 available. Wait for
TAP READY before pressing/releasing side 12. There is a three-minute replug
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

## Function keys F13 to F24

The opt-in `python tools/diagnose_fkeys.py --all-function-keys`
opens a short-lived Wayland window and checks actual F13–F24 delivery through
the engine and uinput. It requires focus, emits only into its own active window,
and never opens a physical mouse. The original F23 regression can be reproduced
with `--raw --uncorrected`; do not use that mode if TouchpadOff is bound to a
desktop action.
