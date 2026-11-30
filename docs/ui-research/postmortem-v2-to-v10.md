# Why v10 is busier and less accurate than v2

Evidence: renders in `~/.review-loop/gillete-ui/2026-11-28-2036/renders/` (v2, v3final, v5final,
v10final), the rubric (`rubric.md`), and the Razer master guides in `docs/` (device layout
pages and the Synapse screenshots extracted to `research/img/guides/raw/`).

## What changed on the main Buttons screen

- v2 drew the V2 as two mouse-shaped views: the side with the 12-key plate inside the body
  outline, and the top with leader lines to labelled boxes. The plate read as 1 2 3 across,
  like Razer's guide diagrams (which stand the mouse on its tail).
- v3 (my own self-review, before the council) replaced both views:
  - the side view became a bare 3x4 grid with a small thumbnail arrow for orientation;
  - the top view became a plain oval with lettered circles (A to I) and a separate lettered
    list. The reader now has to match letters between the drawing and the list.
- v5 rotated the grid so "1 is front-bottom" (columns 1-2-3 run bottom to top, front at
  left). That matches Razer's own side photo of the mouse on the desk, so it is accurate.
  (An earlier draft of this note called it inaccurate; the product photo shows otherwise.)
- Elements on the screen grew with each round:
  - the action chips went from 7 to 10;
  - per-mouse "In use" dropdowns were added beside the "Editing profile" dropdown;
  - Find a button, an All / Set in Gillete filter, a 4-line legend paragraph, explanatory
    paragraphs under the top-view list and a two-row "After you save" preview were added.
- Three profile controls sit on one screen (Editing profile, plus In use for each mouse).
  Synapse has one profile picker per device and links profiles to apps on a separate tab.

## Why the review loop produced this

- Every finding had to name a concrete failure scenario, and "a finding without a concrete
  failure scenario is an opinion: leave it out" (rubric). "This screen is hard to read" or
  "I can't tell where to start" therefore could not be filed. Clutter was invisible to
  the process.
- Every category rewarded adding things:
  - state_visibility: "every state the user acts on is visible where they act on it";
  - error_prevention: "every cross-mouse, destructive or conflicting change previews its effect";
  - coverage: every state drawn;
  - copy: "every disabled or error state carries a reason and a next step".
  Nothing rewarded removing an element, and nothing measured density or first-look
  learnability. visual_hierarchy was judged on overlap, clipping and spacing, which a busy
  screen can pass.
- Each finding was fixed by adding a control, label or note. Nothing was ever taken out,
  so the screens only grew.
- Reviewers read the spec, the dispositions and app-features notes before looking at the
  boards, so they already knew what every element meant. They could not experience the
  confusion of a first look.
- mental_model was checked against a text hardware reference, not against pictures of the
  mice. No reviewer was given the guide's device drawings, so the loss of the real shapes
  and the rotated plate went unchallenged.
- No round compared against an earlier version or against how other apps solve the same
  problems, so drift from v2 was never measured.
- Nobody, me included, clicked anything until the prototype (see the session's earlier
  admission).

## What Razer's own Synapse does (from the master guides in docs/)

- One device view at a time, picked from thumbnails under the mouse (top, side, and so on);
  the V3 page offers four views.
- Product render in the middle, button names on leader lines to the left and right.
- A single Standard | Hypershift switch under the mouse.
- An optional sidebar lists every button by number, grouped (front view, 12-button module).
- Clicking a button opens an editor beside it: an icon rail of action types, the type's
  fields, then Cancel and Save.
- Profile: one dropdown at the top of the device page. Linking games is a separate tab
  (Linked Games), not on the mapping screen.
- DPI, polling, calibration and power live on separate sub-tabs (Performance, Power,
  Calibration), not on the mapping screen.
