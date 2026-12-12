# Gillete editor review

The two native editors averaged **9.2 out of 10** in a heuristic review of the
tested desktop workflows. The lowest ratings were 9.0 for keyboard access and
layout resilience. Those are also the two areas most in need of testing on a
physical desktop with assistive technology.

## How to interpret the scores

All nine criteria have equal weight. A score of 8 means a task works but
requires a workaround, a manual recovery step or prior knowledge. A 9 means
the tested task has a clear entry point, visible feedback and a direct way to
correct a mistake. Scores above 9 reflect additional evidence such as tests
that exercise failure paths or measurable reductions in interaction cost. A 10
would require observed use by other people on the target desktop. The scores
are reviewer judgments. The measurements and tests below are independent checks.

| Criterion | Score out of 10 | Evidence |
| --- | ---: | --- |
| First use | 9.1 | F1 walks through mapping, enabling the service and writing to memory. The offline banner links to the relevant next step. |
| Navigation | 9.3 | Ctrl+1 through Ctrl+5 switch tabs. Search follows the visible page. A search for Ctrl+Y opens the correct layer. |
| Visual hierarchy | 9.1 | The device outline, selected layer and action labels stay visible together. Primary text and muted text on cards have contrast ratios of 15.0 and 8.7 to 1. |
| Editing efficiency | 9.3 | The sample chord editor shrank from 620 to 234 pixels tall. Typed macros build on save and require an explicit choice before replacing steps. |
| State clarity | 9.2 | Editing, active and pinned profiles have separate labels. Device checks stay on the selected mouse. A late DPI response cannot reactivate disconnected controls. |
| Recovery and safety | 9.4 | Review starts with changed and blocked assignments when available. Enter cancels a write review. Quitting checks rule and startup drafts in both layouts. |
| Keyboard access | 9.0 | Search, layer editing, context menus, rules and program selection have keyboard paths. Focus indicators and accessible names identify controls. |
| Layout resilience | 9.0 | The main pages fit at 900 × 620. Long names, a 14-point application font and 125% scaling were checked separately. |
| Consistency | 9.1 | Both editors, the tray, shared reviews and three guided tests use the same visual cues. The classic editor keeps separate shared and per-mouse mapping scopes. |

## What changed between passes

Both passes used the same temporary profiles, simulated mouse reads and service
state. The comparison starts from the previous UI pass in the checkout. Qt
rendered 53 final states under Xvfb, with 52 paired earlier states. The help
window is new. The main captures use a 1280 × 800 editor and the classic
captures use 1120 × 780. Measurements are in Qt logical pixels.

| Measurement | Earlier pass | Revised |
| --- | ---: | ---: |
| Main window minimum width hint, active service | 1057 | 769 |
| Classic minimum width hint | 955 | 743 |
| Window width when asked for 900 | 1057 | 900 |
| Profiles horizontal overflow at that request | 233 | 0 |
| Settings horizontal overflow at that request | 142 | 0 |
| Shortcut editor height for Ctrl+C | 620 | 234 |

Smaller windows stack the service and startup panels, and stack the two
profile pictures. This costs vertical scrolling. The full profile name remains
available in tooltips. The main color ratios use the palette values for text
on a card. They do not evaluate every rendered pixel, photo or desktop theme.

## Workflow coverage

1. **Mouse tabs.** Inspected top and side views on V2 and V3, hover, inherited
   and stored actions, HyperShift, the searchable list, missing pictures,
   offline editing, profile tracking, copy, removal of one override and undo.
2. **Profiles.** Checked filtering, creation, duplication, rename, deletion,
   transfer, default profiles and the assignment map. Tried drafts belonging to
   another profile, invalid priorities, missing owners, program selection,
   rule preview, external changes and quit decisions.
3. **Assignments.** Inspected stored, disabled, key, macro, turbo, HyperShift,
   profile, launch, scroll, DPI and V3 actions. Checked the empty macro list,
   recorded versus typed steps, playback options and application selectors.
4. **Device operations.** Inspected live and direct DPI controls, stages,
   polling, stored assignments, blocked and writable reviews, standalone
   choices, local profile creation, native storage and persistence checks.
   Device writes were simulated. Recovery and verification retain their
   existing device and firmware restrictions.
5. **Settings and status.** Checked service state, diagnostics, startup choices,
   emergency shortcuts, the tray, disconnected devices and delayed replies.
   The tray menu was constructed independently of a desktop tray host.
6. **Classic and guided windows.** Inspected the six classic tabs and the
   control, software and native observation windows. Checked that a blocked
   review edits the mouse and profile it names even when the toolbar differs.

## Reproduction and limits

Run the repository check with the systemd tests enabled. For focused coverage,
run the GUI tests in [test_gui_a.py](../tests/test_gui_a.py),
[test_gui.py](../tests/test_gui.py) and
[test_tranche4_gui_fixes.py](../tests/test_tranche4_gui_fixes.py).
Use disposable profiles and simulated device discovery. Keep startup, recording,
remapping and physical writes off when checking a live desktop.

The project check passed 1,622 tests and the pinned linter. The 12 additional
issue reproductions were local review checks outside the tracked test suite.
Separate offscreen runs exercised a 900 × 620 window with a 115-character
profile name, 1000 × 700 with a 14-point application font and 960 × 680 at
125% Qt scaling. These checks cover the editor and the tested states. They
do not establish performance on every compositor or display.

The remaining field checks are native Hyprland window placement, the real
system tray, screen-reader announcements and end-to-end physical mouse feedback.
No live recording, hardware write or user usability study was part of this review.
