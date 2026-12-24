# UI research: how other mouse apps are built, and why option A v10 went wrong

Written 2026-11-29, after Kevin found v10 busier than v2, with less accurate mouse
drawings and no obvious way to navigate. Council review loops are on hold.

The evidence is in four detailed reports. Every claim in them carries a source URL,
and anything unverified is marked:

- [ui-research/vendor-apps.md](ui-research/vendor-apps.md): Razer Synapse 3 and 4,
  Logitech G HUB, Logi Options+, SteelSeries GG, Corsair iCUE.
- [ui-research/independent-apps.md](ui-research/independent-apps.md): Piper, Input
  Remapper, X-Mouse Button Control, Polychromatic, Solaar, Mac Mouse Fix, SteerMouse,
  BetterTouchTool, reWASD, Steam Input, plus the GNOME and KDE guidelines.
- [ui-research/user-sentiment.md](ui-research/user-sentiment.md): user complaints and
  praise, how MMO players use a 12-button plate, and the published UX guidance.
- [ui-research/postmortem-v2-to-v10.md](ui-research/postmortem-v2-to-v10.md): what
  changed from v2 to v10 and why the review loop let it happen.

The screenshots stay outside this public repo, in
`~/.review-loop/gillete-ui/research/img/`. The Synapse screenshots there were extracted
from Razer's master guides, which are not in the repo either. The owner supplied them,
and no public download is known; [hardware-reference.md](hardware-reference.md) has what
Gillete uses from them.

## Why v10 went wrong

- **Clutter was never measured.** The rubric discarded any finding without a concrete
  failure scenario, so "too busy" and "I can't tell where to start" could never be filed.
- **Every category rewarded adding things.** Fixes were always additions, so each round
  added controls and notes.
- **Reviewers already knew the design.** They read the spec and feature notes first, so
  nobody saw the screens with fresh eyes.
- **Nobody compared the drawings to the real mice.** No reviewer saw Razer's device
  drawings.
- **No round compared versions.** None looked back at v2 or at other apps.
- **Nothing was clicked** until the prototype.
- **The mouse drawings got worse:**
  - v3 replaced the mouse shapes with a bare grid and a lettered oval;
  - v5 turned the side grid so that 1 2 3 runs bottom to top. Correction: Razer's own
    side photo shows the plate exactly this way when the mouse sits on the desk (columns
    1-2-3, 4-5-6 and so on, front at left). Razer's guide drawings and Synapse instead
    stand the mouse on its tail, so the plate reads 1 2 3 across. Both views are real.
    The loss in v3 to v10 was the mouse shape, not this rotation.

## What the established apps agree on

1. **The device comes first, then its buttons.** Every vendor app opens on the
   connected devices, and remapping is two levels down (device, then buttons).
   Synapse gives each device its own top tab.
2. **The mouse looks like the real mouse.** All five vendors draw the real product.
   The button's *current action* sits in a label at the end of a line from the button.
   Only one view shows at a time, and small thumbnails switch between views (top, side).
3. **The side plate is shown large and numbered.**
   - Razer's guides draw the plate upright, as 1 2 3 / 4 5 6 / 7 8 9 / 10 11 12. Razer's
     product photos show it as it sits on the desk: four columns of three, 1 at the
     bottom front.
   - SteelSeries shows a 3 x 4 grid of S1 to S12 tiles.
   - Logitech's old G600 screen drew the plate large, with a label on each key.
   - Players copy this 3 x 4 grid onto their in-game action bars.
4. **A plain list of every button backs up the picture.** Synapse, SteelSeries and
   iCUE all have one, and Steam pairs a labelled picture with a list editor. A list is
   quicker for checking or changing many bindings, and the picture is quicker for one.
5. **The editor opens beside the button and never on a new page.** Action types are
   grouped into about 5 to 14 categories, and "Default" and "Disable" are among the
   choices.
6. **The second layer is one switch under the mouse.** Synapse labels it
   "Standard | Hypershift" and G HUB "Default | G-Shift". The same picture then shows
   the other layer. Making a button the shift key is just one of its actions.
7. **Profiles get one picker, and linking them to apps happens elsewhere.** Synapse has
   one profile dropdown per device, and games are linked on a separate Linked Games tab.
   X-Mouse Button Control and BetterTouchTool use a global default plus per-app
   overrides, with the app list in a left column.
8. **Device settings live on their own pages.** DPI, polling rate, power and calibration
   are separate sub-tabs (Synapse: Customize, Performance, Power, Calibration).
9. **Pressing a button finds it.** The simpler tools (Mac Mouse Fix, Input Remapper,
   BetterTouchTool, X-Mouse Button Control) all have this, and Gillete's "Find a
   button" already matches it.
10. **Writing to the mouse's own memory is a separate, explicit step.** G HUB and iCUE
    present onboard memory as its own mode, with fewer features. Piper, X-Mouse Button
    Control and reWASD commit with an explicit Apply.
11. **The desktop guidelines agree on navigation.** Up to 5 destinations go in a tab bar
    (KDE) or view switcher (GNOME); more than that need a sidebar. Keep to one level of
    hierarchy, and "Each view should have a clear focus or subject" (GNOME). The
    simplest tools stay simple by leaving features out of the main window: Input
    Remapper keeps layers out of the GUI, and Solaar puts per-app rules in a separate
    editor.

## What users struggle with across vendors

The counts are independent sources.

- **Automatic per-app switching that fails, or whose reason is invisible** (6 sources).
- **Onboard memory versus software profiles** (7 sources). Users can't tell what the
  mouse itself stores, or why a macro only works while the app is running.
- **Not knowing which profile is really active.** One user wrote that Synapse "still
  SAYS it's using my custom profile, but it simply isn't". Users miss Synapse 2's
  on-screen notice when the profile switched.
- **Shift-layer mode errors.** G HUB lets you edit G-Shift while the mouse is in
  G-Shift. Unbinding left click there leaves you unable to click. UX research favours a
  shift that is held over one that stays on, and asks for at least two signs of which
  layer is showing.
- **Clutter and very long option lists** (Synapse, G HUB, SteelSeries, iCUE).
- **Players get their extra layers from Shift and Ctrl in game.** In 6 WoW threads,
  nobody mentioned HyperShift. They plan by button number and by thumb reach, and
  mirror the 3 x 4 grid on screen.

## Where v10 departs from this

| What the apps do | What v10 does |
|---|---|
| One device at a time, picked from a tab | Both mice on screen as cards, plus "Which mouse gets this?" on every edit |
| Real mouse shape; labels show current actions | Bare grid plus a lettered oval with a separate key list |
| Side plate drawn on the mouse body | Side plate as a bare grid, detached from the mouse |
| One profile picker; app linking elsewhere | Three profile controls on the Buttons screen (Editing profile, In use per mouse) |
| One Standard / HyperShift switch under the picture | A Normal / HyperShift switch in the editor, plus HS badges on every key and a 4-line legend |
| Editor beside the button, about 5 to 14 grouped types | Side panel with 10 chips, a scope chooser and a 2-row "after you save" preview |
| Device settings on their own sub-pages | Mice page combines status, DPI, polling, diagnostics and mouse memory |

## What this suggests for the next design (direction, not a design)

- **Mice as the top-level tabs.** "Naga V2 HyperSpeed" and "Naga V3 Pro" become tabs,
  next to Profiles, Macros and Settings. That is at most 5 destinations.
- **On a mouse's tab:**
  - one profile picker, with a single line saying which profile is active now and why;
  - Customize as the main view, and Performance (DPI, polling) as a second view;
  - Mouse memory as its own view, with an explicit Write to mouse step.
- **Customize:**
  - Use Razer's guide line art for the shapes: Synapse-style views (top, side plate)
    switched by thumbnails, labels showing the current action, and the plate drawn on
    the mouse (which orientation suits Kevin is a choice for the wireframes).
  - An optional button list sits on the left.
  - One Standard | HyperShift switch sits under the picture, and the picture shows the
    layer being edited.
  - The editor opens beside the selected button.
- **Edit one mouse at a time.** "Copy to the other mouse" becomes an explicit action,
  instead of a scope chooser on every edit.
- **Window rules live on the Profiles page only.** Show the active profile, and why it
  is active, in the header, and notify on a switch.
- **Drop from the main screen:** the legend paragraphs, the per-mouse "In use"
  dropdowns, the All / Set in Gillete filter, and the "after you save" preview for
  single-mouse edits.
- **Judge it by clicking it.** Build the next design as a clickable prototype first,
  and judge it on tasks someone actually does on first use, not against a rubric. Any
  later review should include a first-look test by someone who hasn't read the spec,
  an element-count budget per screen, and a side-by-side comparison with the previous
  version.
