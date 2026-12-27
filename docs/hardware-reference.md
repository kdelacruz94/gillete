# Hardware reference: physical controls and behaviour

From Razer's master guides for the two mice (supplied by the owner on 2026-11-28) and the owner's
own checks. The guides themselves are not stored in the repository.

## Naga V2 HyperSpeed (USB product 00b4)

- **Top, left edge beside the left click:** DPI stage up, DPI stage down.
- **Top:** left and right buttons; 4-way tilt wheel (wheel up/down, wheel click, tilt left/right).
- **Behind the wheel:** scroll mode button (Free-Spin Scrolling / Tactile Cycling). It is
  handled inside the mouse and does not appear among Gillete's 21 controls, so it cannot
  be remapped.
- **Status indicator** below the scroll mode button. It blinks red twice, repeatedly, when
  the battery is under 5 %. It briefly shows the DPI stage colour (400 red, 800 green,
  1600 blue, 3200 cyan, 6400 yellow).
- **12-button thumb grid:** 4 columns × 3 rows. With the front to the left, the front column
  is 1 (bottom), 2, 3 (top); then 4–6, 7–9, and 10–12 at the rear.
- **Underside:** slider switch Bluetooth / Off / HyperSpeed 2.4 GHz.
- **Power:** one AA battery; about 250 h on 2.4 GHz, 400 h on Bluetooth. Razer's guide
  allows alkaline and lithium cells only. The mouse does not charge rechargeable ones. The power
  card offers a **Battery type** if the firmware has discharge curves (`07:94`); firmware 0101 has none,
  and neither does Synapse. There is no cable mode. The dongle is stored under the top cover.
- **Lift-off distance and Smart Tracking** (measured 2026-12-26): low, medium or high (`0B:0B` mode 1),
  an asymmetric pair (mode 2), or separate lift-off and landing distances with the V3's commands and
  limits (see there). Reading them back (`0B:85`) puts the mode and the height in front of the two
  steps, one byte more than on the V3, and shows zeros while they are not used. **Smart Tracking** off
  (`0B:03`) is confirmed and ignored once it is on. Switching the mouse off and on turns it off;
  the lift-off setting, separate steps included, DPI, stages, polling rate, sleep timer and low power stay.
- **Bluetooth pairing:** hold side 12 + DPI up + DPI down for 3 s.
- **Default DPI stages:** 400 / 800 / 1600 / 3200 / 6400. The owner's mouse is at 1800.

## Naga V3 Pro (00e7 cable, 00e8 receiver)

- **Quick-access edge buttons (left edge beside the left click):** DPI stage up, DPI stage
  down.
- **Top:** left and right buttons; HyperScroll tilt wheel (wheel up/down, middle click,
  tilt left/right).
- **Behind the wheel:**
  - **scroll mode button** (Gillete `top_front`; stored action "Cycle wheel mode"), which
    cycles Tactile → Free-spinning → Precision Tactile. On the way from Precision Tactile to
    Tactile the mouse reports Free-spinning for its first 40 to 80 ms (measured 2026-12-26, with
    Smart-Reel on and off), so a readback right after the write can be wrong;
  - **Smart-Reel** has the levels 0 to 4. On 2026-12-25 the owner's mouse took 0, 1 and 4 and
    rejected 5 (twice, in tactile and in free spin). Synapse starts at 2. **Scroll acceleration**
    has the same levels: on 2026-12-26 the mouse took 0 and rejected 5. By hand, Smart-Reel
    went into free spin more easily at level 4 than at level 1;
  - for up to 0.2 s after a change of the wheel mode, the mouse confirms the next change without
    making it (2026-12-26, longest after switching to free spin);
  - the **modes in use** are a register of their own (`15:8B/0B`, bit 0 tactile, 1 free spin,
    2 precision tactile). The mouse confirms a mode that is not in use without switching to it, and
    leaves the current one by itself when it is taken out of use. It takes a value with no mode at
    all, which Gillete never writes (measured 2026-12-26);
  - the wheel has **no haptic presets**: the stage registers (`15:80`, `15:87`) are empty, and the
    browsing mode (`15:08`) is confirmed but not kept;
  - **AI Prompt Master button** (Gillete `top_rear`; its stored action is Disabled, and
    Razer's function needs Synapse).
- **Right flank:** lockable **ring finger button** (Gillete `ring_finger`), which is Razer's
  HyperShift key. A switch on it sets Unlocked / Locked. While it is locked the button
  cannot be pressed, so HyperShift on the V3 is unavailable.
- **Underside:**
  - slider switch Bluetooth / Off / 2.4 GHz;
  - **profile button** (Gillete `profile_button`), which cycles up to 5 onboard profiles,
    with a **profile indicator** (Active white, 1 red, 2 green, 3 blue, 4 cyan);
  - ring finger toggle;
  - cover puck (interchangeable with Razer's charging puck).
- **Lift-off distance** (measured 2026-12-26): low, medium or high (`0B:0B` mode 1), or separate
  lift-off and landing distances (mode 4, then both steps minus one with `0B:05`). The V3 rejects the
  V2's asymmetric pairs (mode 2). `0B:05` is rejected without Smart Tracking or in another mode. Reading it
  back (`0B:85`) puts the height of the single distance in front of the two steps. Turning **Smart
  Tracking** off sets the distance to high. Switching the mouse off turns it off too, and keeps a single distance. Synapse offers 2 to 26 and 1 to 25, starts at 13 and 12, and
  always turns Smart Tracking on. The mouse itself does not check that landing is the lower one.
- **Lighting effects:** profile 1 is the stored effect. The V3 answers a read of it with a 0 in place of
  the 1. An effect written to profile 0 is not stored.
- **Side plates (interchangeable):** 12-button (installed), 6-button, 2-button. Gillete
  supports the 12-button plate. A swap is detected over the receiver; the 2-button plate's
  buttons act as Side 1 and Side 2, and presses on an unknown plate end the session with
  "Unsupported button plate or pointer report bits".
- **12-button plate:** same order as the V2 (front column 1 bottom → 3 top; 10–12 rear).
- **Power:** rechargeable over USB-C; about 4 h from empty; usable wired while charging.
- **Receiver:** the box includes a USB dongle adapter for use with the cable, to bring the
  receiver close to the mouse. Receiver placement matters: on 2026-11-28 a receiver next to
  a USB 3 hub, a webcam and audio interfaces dropped the link every few seconds (see
  progress.md).
- **Bluetooth pairing:** hold DPI up + DPI down + wheel click for 3 s.
- **Low battery:** the Razer logo blinks red.
- **Default DPI stages:** 400 / 800 / 1600 / 3200 / 6400. The owner keeps 1600.
- **Receiver pairing** (re-pairing after a lost link): see the receiver pairing protocol in
  progress.md (2026-11-28).

## What the editor makes of this

- The V2's scroll mode button is drawn behind the wheel, as one that the mouse handles and
  that cannot be remapped (`photo_layout.SCROLL_MODE`).
- The V3's `top_front` and `top_rear` are called **Scroll mode** and **AI Prompt**.
- Where HyperShift is held with the V3's ring finger button, the editor says to unlock it
  first (`mapping_labels.hypershift_line`).
- The Status page names the V3's side plate. Buttons of a plate Gillete does not know end
  the session with an error that says so.
- The Status page says how each mouse is powered: replace the AA battery, or charge with
  the cable.
- A mouse switched to Bluetooth looks like one that is off: Gillete has no Bluetooth
  transport. The hint is to check the receiver and the switch underneath.
