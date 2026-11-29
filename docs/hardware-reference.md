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
- **Power:** one AA battery (alkaline or lithium, not rechargeable); about 250 h on
  2.4 GHz, 400 h on Bluetooth. There is no cable mode. The dongle is stored under the top
  cover.
- **Bluetooth pairing:** hold side 12 + DPI up + DPI down for 3 s.
- **Default DPI stages:** 400 / 800 / 1600 / 3200 / 6400. The owner's mouse is at 1800.

## Naga V3 Pro (00e7 cable, 00e8 receiver)

- **Quick-access edge buttons (left edge beside the left click):** DPI stage up, DPI stage
  down.
- **Top:** left and right buttons; HyperScroll tilt wheel (wheel up/down, middle click,
  tilt left/right).
- **Behind the wheel:**
  - **scroll mode button** (Gillete `top_front`; stored action "Cycle wheel mode"), which
    cycles Tactile → Free-spinning → Precision Tactile;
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
- **Side plates (interchangeable):** 12-button (installed), 6-button, 2-button. Gillete
  supports only the 12-button plate and has no plate detection; another plate shows up as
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

## Implications for the UI (feed into the next design revision)

- Draw the V2's scroll mode button behind the wheel as "handled by the mouse, not
  remappable".
- Name the V3's `top_front` / `top_rear` "Scroll mode button" and "AI Prompt button" in
  the UI.
- Where the V3's HyperShift trigger matters, note that the ring finger button's lock
  switch must be unlocked.
- Label the V3 "12-button plate". Give any other plate an explicit unsupported state that
  pauses remapping, rather than a decoder error.
- Low battery: "Replace the AA battery" (V2), "Charge with the USB-C cable; it works wired
  while charging" (V3).
- A mouse switched to Bluetooth can't be remapped by Gillete (no BT transport); say so, and
  suggest the 2.4 GHz position.
