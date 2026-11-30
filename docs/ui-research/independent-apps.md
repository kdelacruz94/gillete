# Independent and open-source remapping tools: how their UI is structured

Research for the Gillete UI redesign. Retrieved 2026-11-29. This is a report of what the tools do, not a design proposal.

Conventions:
- Every bullet cites its source.
- "(unverified)" marks an item that rests on a screenshot reading, a secondary summary, or a source I could not open directly.
- "Not documented" means the primary sources I read do not say.
- Images are in `img/independent/`; the list with source URLs is at the end.

---

## 1. Piper (libratbag GUI, GNOME/GTK3)

### First screen and navigation
- Piper is a GTK frontend to the `ratbagd` D-Bus daemon; the devices it supports are whatever libratbag supports. [README](https://github.com/libratbag/piper/blob/master/README.md)
- The header bar holds a profile menu button on the left, a stack switcher in the centre and an Apply button on the right. [MousePerspective.ui](https://github.com/libratbag/piper/blob/master/data/ui/MousePerspective.ui)
- The stack switcher pages are Resolutions, Buttons and LEDs. [button page screenshot](https://github.com/libratbag/piper/blob/wiki/screenshots/piper-buttonpage.png)
- The source tree also has an Advanced page (`advancedpage.py`, `AdvancedPage.ui`). [piper/ directory](https://github.com/libratbag/piper/tree/master/piper)
- The profile button opens a popover listing onboard profiles plus "Add profile" ("Add a new profile to the device"). [MousePerspective.ui](https://github.com/libratbag/piper/blob/master/data/ui/MousePerspective.ui)
- The Apply button's tooltip is "Commit the changes to the device", so edits are staged and then written to the mouse. [MousePerspective.ui](https://github.com/libratbag/piper/blob/master/data/ui/MousePerspective.ui)
- Depth to a button's action: Buttons tab, then click the button's row on the map, which opens a dialog (2 clicks). [buttonspage.py](https://github.com/libratbag/piper/blob/master/piper/buttonspage.py)

### Device representation
- The Buttons page draws a device SVG with leader lines; each leader ends at a button widget showing the current action. [mousemap.py docstring](https://github.com/libratbag/piper/blob/master/piper/mousemap.py)
- Each button widget has a label for the current mapping (for example "Key: …", "Macro: …", "Disabled") and a gear icon. [buttonspage.py](https://github.com/libratbag/piper/blob/master/piper/buttonspage.py), [screenshot](https://github.com/libratbag/piper/blob/wiki/screenshots/piper-buttonpage.png)
- Hovering a button widget highlights the matching element in the SVG (enter/leave handlers set a highlight element). [mousemap.py](https://github.com/libratbag/piper/blob/master/piper/mousemap.py)
- Piper has no "press the physical button to select it" feature on the Buttons page; the only capture is for keystrokes inside the dialog. [buttondialog.py](https://github.com/libratbag/piper/blob/master/piper/buttondialog.py)
- If a button's SVG element or leader is missing, its widget is not added at all ("If the element identifier or its leader is not found in the SVG, the widget is not added"). [mousemap.py](https://github.com/libratbag/piper/blob/master/piper/mousemap.py)

### Device SVGs: how they are made
- Each SVG has three layers: "Device" (the drawing, buttons with ids `buttonX`), "Buttons" (leaders) and "LEDs" (LED leaders). [data/svgs/README.md](https://github.com/libratbag/piper/blob/master/data/svgs/README.md)
- A leader starts with a 7x7 square on the button, runs left or right, and ends in a 1x1 pixel with id `buttonX-leader`; the group is `buttonX-path`. [data/svgs/README.md](https://github.com/libratbag/piper/blob/master/data/svgs/README.md)
- Leaders must be at least 40 px apart vertically, evenly spaced. [data/svgs/README.md](https://github.com/libratbag/piper/blob/master/data/svgs/README.md)
- With few buttons, the device sits on the left and all leaders point right; if leaders would run past the device, half point left and half right with the device centred. [data/svgs/README.md](https://github.com/libratbag/piper/blob/master/data/svgs/README.md)
- Wheel tilt is drawn as two small arrows beside the wheel, not by splitting the wheel. [data/svgs/README.md](https://github.com/libratbag/piper/blob/master/data/svgs/README.md)
- Canvas is 400x400 to 500x500 px. [data/svgs/README.md](https://github.com/libratbag/piper/blob/master/data/svgs/README.md)
- Technique: trace a photo in Inkscape, delete the photo; the result should look "toned-down and not realistic. Do not use dark or bright colors." [data/svgs/README.md](https://github.com/libratbag/piper/blob/master/data/svgs/README.md)
- The Logitech G600 (an MMO mouse with a 12-button thumb grid, G9 to G20) draws the thumb grid as a separate detached inset to the left of the mouse body, with the grid's leaders going left and the top buttons' leaders going right. [logitech-g600.svg](https://github.com/libratbag/piper/blob/master/data/svgs/logitech-g600.svg) (my render of the file)
- The G600 SVG has 20 button ids (button0 to button19). [logitech-g600.svg](https://github.com/libratbag/piper/blob/master/data/svgs/logitech-g600.svg)

### Is a Razer Naga supported?
- No Razer SVG exists in `data/svgs` (Asus, Glorious, Logitech, Mars Gaming, Roccat, SteelSeries and one SN-Tech only). [data/svgs listing](https://github.com/libratbag/piper/tree/master/data/svgs)
- libratbag has no Razer driver on master (drivers: asus, etekcity, gskill, hidpp10, hidpp20, logitech-g300, logitech-g600, marsgaming, openinput, roccat, sinowealth, steelseries). [libratbag src/](https://github.com/libratbag/libratbag/tree/master/src)
- "Support for Razer mice" has been open since 2016-10-13. [libratbag #103](https://github.com/libratbag/libratbag/issues/103)
- A Naga Left-Handed Edition request (1532:008d) is open; `ratbagctl list` returns "No devices available". [libratbag #1797](https://github.com/libratbag/libratbag/issues/1797)
- An open PR (2026-08-26) adds a first `razer` driver for the DeathAdder V3 with DPI and report rate only; "buttons are reported but not remapped". [libratbag PR #1888](https://github.com/libratbag/libratbag/pull/1888)

### Task: change what side button 1 does
- Click the Buttons tab, click that button's widget at the end of its leader; a modal "Configure button N" dialog opens. [buttonspage.py](https://github.com/libratbag/piper/blob/master/piper/buttonspage.py)
- The dialog is a searchable list (search bar, "Search for a button mapping") with grouped rows: "Button mapping", "Special mapping", "Other" (Disable). [ButtonDialog.ui](https://github.com/libratbag/piper/blob/master/data/ui/ButtonDialog.ui), [buttondialog.py](https://github.com/libratbag/piper/blob/master/piper/buttondialog.py)
- Typing in the dialog opens the search bar automatically. [buttondialog.py comment](https://github.com/libratbag/piper/blob/master/piper/buttondialog.py)
- "Send keystroke" switches the dialog to a capture page ("Enter a new key sequence for the macro.") that grabs the keyboard. [ButtonDialog.ui](https://github.com/libratbag/piper/blob/master/data/ui/ButtonDialog.ui)
- The dialog has Cancel and Apply ("Apply any changes made"); the header-bar Apply then commits to the device. [ButtonDialog.ui](https://github.com/libratbag/piper/blob/master/data/ui/ButtonDialog.ui)
- Primary buttons open a different "handedness" page (Left Handed / Right Handed) instead of the list. [ButtonDialog.ui](https://github.com/libratbag/piper/blob/master/data/ui/ButtonDialog.ui)

### Layers / shift
- "Second Mode" is assignable as a special action. [ratbagd.py SPECIAL_DESCRIPTION](https://github.com/libratbag/piper/blob/master/piper/ratbagd.py)
- The G600 driver exposes 41 buttons: "20 buttons + 1 color buffer + 20 G-shift". [driver-logitech-g600.c](https://github.com/libratbag/libratbag/blob/master/src/driver-logitech-g600.c)
- Because the G600 SVG only has ids for 20 buttons and unmatched buttons are not added, the G-shift layer has no widgets on Piper's map. Inferred from the two sources above plus [mousemap.py](https://github.com/libratbag/piper/blob/master/piper/mousemap.py) (unverified in a running app).

### Per-application profiles
- None. Profiles are onboard device profiles chosen from the header popover. [MousePerspective.ui](https://github.com/libratbag/piper/blob/master/data/ui/MousePerspective.ui)

### What it leaves out / design notes
- The GSoC developer merged per-type stack pages into one view because "the options are very much alike". [GSoC part 9](https://www.hjdskes.nl/blog/gsoc-part-9)
- He noted button, key and special mappings are similar enough that users may not notice the difference, and macros are a superset of key mappings. [GSoC part 9](https://www.hjdskes.nl/blog/gsoc-part-9)

### Praise / criticism
- Phoronix called Piper "a very competent mouse configuration UI". [Phoronix](https://www.phoronix.com/news/Piper-GSoC-2017-Success)
- It's FOSS: the GUI "is not impressive" but offers the controls needed. [It's FOSS](https://itsfoss.com/piper-configure-gaming-mouse-linux) (quote via search summary, unverified)
- A community fork, Piper Next, lists classic Piper's weaknesses by contrast: separate pages for buttons, DPI and LEDs, and a dialog-oriented assignment flow. [Piper Next README](https://github.com/Pumacks/piper)
- Piper Next instead keeps "a persistent, larger mouse illustration beside all settings", highlights the physical button when a row is hovered or keyboard-focused, and uses compact dropdowns per button. [Piper Next README](https://github.com/Pumacks/piper)
- Piper Next README has screenshot placeholders only, so its UI is unverified visually. [Piper Next README](https://github.com/Pumacks/piper)

---

## 2. Input Remapper (Linux)

### First screen and navigation
- Usage: "First, select your device ... on the first page, then create a new preset on the second page, and add a mapping." [usage.md](https://github.com/sezanzeb/input-remapper/blob/main/readme/usage.md)
- The header bar has a three-page switcher: Devices, Presets, Editor. [screenshot.png](https://github.com/sezanzeb/input-remapper/blob/main/readme/screenshot.png)
- The Editor shows "device / preset" as a title, then Apply, Stop, Copy, Delete, a Rename field and an Autoload switch. [screenshot.png](https://github.com/sezanzeb/input-remapper/blob/main/readme/screenshot.png)
- Depth to a mapping: Devices (pick device), Presets (pick or create preset), Editor (pick or add mapping) = 3 pages.

### Device representation
- No picture. Mappings are a plain list in the left "Input" column; the right "Output" column edits the selected mapping (list-detail). [screenshot.png](https://github.com/sezanzeb/input-remapper/blob/main/readme/screenshot.png)
- Inputs are identified by pressing them: the Record button puts the input into "recording ..." state and you press the physical key or button. [usage.md](https://github.com/sezanzeb/input-remapper/blob/main/readme/usage.md), [usage_1.png](https://github.com/sezanzeb/input-remapper/blob/main/readme/usage_1.png)
- Combinations are recorded by pressing several inputs at once. [usage.md](https://github.com/sezanzeb/input-remapper/blob/main/readme/usage.md)

### Task: change what side button 1 does
- Editor page, click "+ Add", click "Record", press side button 1, then type the target key or macro into the Output text box. [usage.md](https://github.com/sezanzeb/input-remapper/blob/main/readme/usage.md)
- The Output box autocompletes key names; pressing Enter switches to a multi-line macro editor with line numbers. [usage.md](https://github.com/sezanzeb/input-remapper/blob/main/readme/usage.md)
- Output has a Type toggle (Key or Macro / Analog Axis) and a Target dropdown. [screenshot.png](https://github.com/sezanzeb/input-remapper/blob/main/readme/screenshot.png)
- "Changes are saved automatically. Press the 'Apply' button to activate (inject) the mapping." [usage.md](https://github.com/sezanzeb/input-remapper/blob/main/readme/usage.md)
- To re-record an input you must press "Stop" first, because the daemon otherwise hides the original input. [usage.md](https://github.com/sezanzeb/input-remapper/blob/main/readme/usage.md)
- Errors appear in a status bar at the bottom of the window. [screenshot.png](https://github.com/sezanzeb/input-remapper/blob/main/readme/screenshot.png)

### Layers / shift
- No layer UI. Layers are done in the macro language with `set(var, value)` and `if_eq($var, ...)`. [examples.md](https://github.com/sezanzeb/input-remapper/blob/main/readme/examples.md)
- The maintainer's suggested layer pattern: `set(layer, 1)` and `if_eq($layer, 1, h(b), h(c))`, "not very fun to configure, but it can work now". [issue #91 comment](https://github.com/sezanzeb/input-remapper/issues/91#issuecomment-819005454) (thread)
- Hold/tap distinctions are also macros: `if_tap(...)`, `hold_keys(...)`. [examples.md](https://github.com/sezanzeb/input-remapper/blob/main/readme/examples.md)

### Per-application profiles
- Not built in. An open request "Allow different Input Remaps per application" (2025-03-26) notes it is hard on Wayland. [issue #1082](https://github.com/sezanzeb/input-remapper/issues/1082)
- The usage docs point to a third-party add-on, `input-remapper-xautopresets`. [usage.md](https://github.com/sezanzeb/input-remapper/blob/main/readme/usage.md)
- Per preset, an "Autoload" switch loads that preset for that device at login. [screenshot.png](https://github.com/sezanzeb/input-remapper/blob/main/readme/screenshot.png)

### What it leaves out, stated
- Maintainer, on layers: "I'm a bit afraid of adding features to the gui that make it look more complex though ... It certainly is harder to discover via macros, but that system provides the easiest way to add features for sure, while the gui remains as simple as possible." [issue #91 comment](https://github.com/sezanzeb/input-remapper/issues/91#issuecomment-819005454)

### Praise / criticism
- Tagline: "An easy to use tool for Linux to change the behaviour of your input devices." [README](https://github.com/sezanzeb/input-remapper/blob/main/README.md)
- I found no independent UI review with usable text (unverified gap).

---

## 3. X-Mouse Button Control (XMBC, Windows)

### First screen and navigation
- Opened by double-clicking the tray icon. [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)
- One window: left column "Application / Window Profiles" (checkbox list); right side tabs "Layer 1", "Layer 2", ..., "Scrolling", "Options". [main window screenshot](https://www.highrez.co.uk/downloads/images/xmbc.png)
- Bottom bar: Settings, Save Profile, Load Profile, About, Apply, Close. [main window screenshot](https://www.highrez.co.uk/downloads/images/xmbc.png)
- Depth to a button's action: select profile, select layer tab, open that button's dropdown (the dropdowns are already visible). [main window screenshot](https://www.highrez.co.uk/downloads/images/xmbc.png)

### Device representation
- A fixed form of 9 labelled rows: Left, Right, Middle, Mouse Button 4, Mouse Button 5, Wheel Up, Wheel Down, Tilt Left, Tilt Right; no picture. [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)
- Press-to-locate: "The orange highlight indicates XMBC is currently receiving a standard Windows message from that button/control." [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)

### Task: change what side button 1 does
- Pick the profile on the left, the layer tab, then the "Mouse Button 4" dropdown. [main window screenshot](https://www.highrez.co.uk/downloads/images/xmbc.png)
- The dropdown is one long action list, grouped by similarity by default, optionally alphabetical. [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)
- Its top entries are "** No Change (Don't intercept) **", "Disable", "Simulated Keys", "Button Chording", "Button Held". [main window screenshot](https://www.highrez.co.uk/downloads/images/xmbc.png)
- Configurable actions are edited through a gear button next to the dropdown, which opens a dialog (for example the simulated keystrokes editor). [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)
- Changes take effect after Apply. [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)

### Layers / shift
- "Up to 10 layers of button mapping for every profile"; 2 are shown by default, adjustable 1 to 10 in settings. [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)
- Layers are tabs; with more than 5, only the first tab says "Layer" and the rest show numbers. [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)
- Each layer has a name field; the name appears in a balloon notification when switching (optional). [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)
- A layer can be disabled per profile; then layer 1 actions apply. [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)
- Three buttons at the top right of a layer: copy layer, swap layer, reset layer. [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)
- Layer switching actions are in the button action list: "Layer (Next)", "Layer (Previous)", "Layer 1-10". [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)
- Global "modifier keys" act as hold-to-shift: "Their assigned actions are only applied while the modifier key is held down." [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)
- A layer can auto-revert to another after a timeout. [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)
- Global settings include "Cycle layers by left clicking tray icon" and "Remember current layer when restarting". [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)

### Per-application profiles
- Profiles are a checkbox list; the checkbox enables or disables a profile. [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)
- The active profile's text turns red. [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)
- "Add" opens a chooser of running applications; you can also browse for an EXE, type a process name, or pick a specific window. [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf), [Application Chooser image](https://www.highrez.co.uk/downloads/images/xmbc2.png)
- Window profiles can match on window caption, class, parent class (with regex) and even a window region or quadrant. [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)
- A "Profile Information" box shows how the selected profile matches (Description, Window Caption, Process, Window Class, Parent Class, Match Type). [main window screenshot](https://www.highrez.co.uk/downloads/images/xmbc.png)
- Button actions include "** Same As Default Profile **", so an app profile can inherit per button. [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)
- By default profiles switch on the window under the pointer ("Enable profile switching on mouse move"); a per-profile option disables that. [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)
- Profiles are activated "as the mouse moves over the defined application, window or region." [XMBC download page](https://www.highrez.co.uk/downloads/xmousebuttoncontrol.htm)

### What it leaves out
- Nothing stated. XMBC is "not a driver for pointing devices" and only remaps buttons that send standard Windows messages. [User Guide PDF](https://dvps.highrez.co.uk/downloads/X-Mouse%20Button%20Control%20User%20Guide.pdf)

### Praise / criticism
- SourceForge: "The interface is straightforward, but the sheer number of options can be intimidating." [SourceForge](https://sourceforge.net/app/x-mouse-button-control/)
- Softpedia describes its looks as "far from impressive" (via search summary; page returned 403, unverified). [Softpedia review](https://www.softpedia.com/reviews/windows/X-Mouse-Button-Control-Review-347480.shtml)

---

## 4. Polychromatic (OpenRazer frontend, Linux)

### First screen and navigation
- Main window ("Controller") has tabs Devices and Effects. [docs: Controller](https://docs.polychromatic.app/controller/), [screenshot](https://github.com/polychromatic/polychromatic/blob/master/.github/controller@2x.webp)
- Devices tab: left sidebar with "Tasks" (Apply to All) and a "Devices" list; right pane shows the selected device's controls. [screenshot](https://github.com/polychromatic/polychromatic/blob/master/.github/controller@2x.webp)
- The detail pane has a header (device image, name, current effect and brightness, "Device Info" button) above a form of rows (Brightness slider, Effect tiles, options). [screenshot](https://github.com/polychromatic/polychromatic/blob/master/.github/controller@2x.webp)
- There is a classic menu bar (File, Edit, View, Tools, Help). [screenshot](https://github.com/polychromatic/polychromatic/blob/master/.github/controller@2x.webp)
- Firmware features exposed include DPI and polling interval. [Features](https://polychromatic.app/features/)
- There is a tray applet for quick changes. [Features](https://polychromatic.app/features/)

### Device representation
- A small product image in the device header; no button map. [screenshot](https://github.com/polychromatic/polychromatic/blob/master/.github/controller@2x.webp)

### Task: change what side button 1 does
- Not possible. Maintainer (2020): "key remapping is not supported yet - neither here or in OpenRazer." [#286 comment](https://github.com/polychromatic/polychromatic/issues/286#issuecomment-696861189)

### Layers / per-application profiles
- None for buttons. A README section on "Presets and triggers ... to match the application or game" is commented out in the source. [README source](https://github.com/polychromatic/polychromatic/blob/master/README.md)

### What it leaves out, stated
- "Polychromatic will be focusing on lighting management. If you need to remap keys, a lot of people use Input Remapper." [#286 comment](https://github.com/polychromatic/polychromatic/issues/286#issuecomment-2786083730)
- "Key rebinding is pretty generic feature, OpenRazer is more focused on enabling device-specific functionality and lighting." [#271 comment](https://github.com/polychromatic/polychromatic/issues/271#issuecomment-2786485382)
- A user asked (2026-11-13) for a Naga thumb-grid remapper (naga-remap) to be added to the GUI; open. [#624](https://github.com/polychromatic/polychromatic/issues/624)

### Device support relevant to Gillete
- OpenRazer lists "Razer Naga V2 HyperSpeed (Receiver) 1532:00B4"; no "Naga V3 Pro" entry appears in the README table. [OpenRazer README](https://github.com/openrazer/openrazer/blob/master/README.md)

### Praise / criticism
- No independent UI review found (unverified gap).

---

## 5. Solaar (Logitech, Linux) and its rule editor

### First screen and navigation
- Solaar runs in the tray; clicking the tray icon opens a menu, and clicking a device there opens the main window. [usage.md](https://github.com/pwr-Solaar/Solaar/blob/master/docs/usage.md)
- Main window: device tree on the left (receiver with paired devices), settings for the selected device on the right. [usage.md](https://github.com/pwr-Solaar/Solaar/blob/master/docs/usage.md), [button-actions screenshot](https://github.com/pwr-Solaar/Solaar/blob/master/docs/screenshots/Solaar-main-window-button-actions.png)
- Settings are rows: label on the left, control on the right (switch, slider, dropdown). [button-actions screenshot](https://github.com/pwr-Solaar/Solaar/blob/master/docs/screenshots/Solaar-main-window-button-actions.png)
- The rule editor is a separate window opened from a "Rule Editor" button in the main window. [rules.md](https://github.com/pwr-Solaar/Solaar/blob/master/docs/rules.md)

### Device representation
- No picture. Buttons appear by their Logitech names inside settings. [button-actions screenshot](https://github.com/pwr-Solaar/Solaar/blob/master/docs/screenshots/Solaar-main-window-button-actions.png)

### Task: change what side button 1 does
- In the "Key/Button Actions" row, pick the button in the first dropdown, then its new action in the second dropdown (for example "MIDDLE BUTTON" then "MiddleMouseButton"). [button-actions screenshot](https://github.com/pwr-Solaar/Solaar/blob/master/docs/screenshots/Solaar-main-window-button-actions.png)
- For anything beyond firmware remaps, set the button to "Diverted" in "Key/Button Diversion", then write a rule in the rule editor. [rules.md](https://github.com/pwr-Solaar/Solaar/blob/master/docs/rules.md)

### Rule editor
- A tree: "User-defined rules" and "Built-in rules" roots; each Rule node contains condition rows and action rows, shown as name and value columns. [rule editor screenshot](https://github.com/pwr-Solaar/Solaar/blob/master/docs/screenshots/Solaar-rule-editor.png), [diversion_rules.py](https://github.com/pwr-Solaar/Solaar/blob/master/lib/solaar/ui/diversion_rules.py)
- The selected node is edited in a panel below the tree. [rule editor screenshot](https://github.com/pwr-Solaar/Solaar/blob/master/docs/screenshots/Solaar-rule-editor.png)
- Structure is edited through a right-click context menu: Insert (here/above/below), Insert new rule, Delete, Wrap with, Flatten, Cut, Copy, Paste. [diversion_rules.py](https://github.com/pwr-Solaar/Solaar/blob/master/lib/solaar/ui/diversion_rules.py)
- Top buttons: "Save changes" and "Discard changes"; closing asks "Make changes permanent?". [diversion_rules.py](https://github.com/pwr-Solaar/Solaar/blob/master/lib/solaar/ui/diversion_rules.py)
- Rules are stored in `~/.config/solaar/rules.yaml`. [rules.md](https://github.com/pwr-Solaar/Solaar/blob/master/docs/rules.md)

### Layers / shift
- No layer concept; `KeyIsDown` and `Modifiers` conditions let a rule depend on another diverted key being held. [rules.md](https://github.com/pwr-Solaar/Solaar/blob/master/docs/rules.md)

### Per-application profiles
- Per-app behaviour is a rule condition: `Process` (focused window's process or WM class starts with a string) and `MouseProcess` (window under pointer). [rules.md](https://github.com/pwr-Solaar/Solaar/blob/master/docs/rules.md)
- Process conditions do not work under Wayland except on GNOME with the Solaar GNOME extension. [rules.md](https://github.com/pwr-Solaar/Solaar/blob/master/docs/rules.md)
- User rules run before a built-in rule and can override it. [rules.md](https://github.com/pwr-Solaar/Solaar/blob/master/docs/rules.md)

### Praise / criticism
- Contributor issue "Streamline UI" (open, 2024-02-29): Key/Button Action and Diversion "only show the status of a single button at a time. It is not possible to get to know the status of all buttons at once." [#2349](https://github.com/pwr-Solaar/Solaar/issues/2349)
- Same issue proposes "a fixed list with the input buttons and the drop-down for the setting". [#2349](https://github.com/pwr-Solaar/Solaar/issues/2349)
- Same issue: the "Unpair" button is placed where it can be "accidentally touched". [#2349](https://github.com/pwr-Solaar/Solaar/issues/2349)
- A linked PR says new rules could only be created through the context menu, "not beginner friendly" (via search summary, unverified). [#2349](https://github.com/pwr-Solaar/Solaar/issues/2349)

---

## 6. Mac Mouse Fix (macOS)

### First screen and navigation
- A small preferences-style window with a toolbar of four tabs: General, Buttons, Scrolling, About. [CapturedButtons1.jpg](https://github.com/noah-nuebling/mac-mouse-fix/blob/master/Markdown/Media/Autogenerated/en/CapturedButtons1.jpg)
- Buttons tab: a large "+" drop area at the top, then a table of assignments grouped by button, then "Options..." and "Restore Defaults...". [CapturedButtons1.jpg](https://github.com/noah-nuebling/mac-mouse-fix/blob/master/Markdown/Media/Autogenerated/en/CapturedButtons1.jpg)

### Device representation
- No picture and no full button list; only buttons that have an assignment appear, grouped under headers like "Middle Button" and "Button 4". [CapturedButtons1.jpg](https://github.com/noah-nuebling/mac-mouse-fix/blob/master/Markdown/Media/Autogenerated/en/CapturedButtons1.jpg)
- Buttons are located by pressing them: "Move the mouse pointer inside the '+' field, then Click a mouse button to assign an action to it." [CapturedButtons1.jpg](https://github.com/noah-nuebling/mac-mouse-fix/blob/master/Markdown/Media/Autogenerated/en/CapturedButtons1.jpg), [website](https://macmousefix.com/)

### Task: change what side button 1 does
- Buttons tab, move the pointer into the "+" field, click side button 1 (or double-click, or click and drag); a row appears and you choose the action from that row's popup. [website](https://macmousefix.com/), [CapturedButtons1.jpg](https://github.com/noah-nuebling/mac-mouse-fix/blob/master/Markdown/Media/Autogenerated/en/CapturedButtons1.jpg)
- Each row is "trigger" on the left (Click, Click and Drag, ...) and an action popup on the right (Smart Zoom, Mission Control, ...), with a "-" to remove. [CapturedButtons1.jpg](https://github.com/noah-nuebling/mac-mouse-fix/blob/master/Markdown/Media/Autogenerated/en/CapturedButtons1.jpg)

### Layers / shift
- No layers. Another mouse button can act as a modifier, shown inline as "Click Button 5 + Click Middle Button". [CapturedButtons1.jpg](https://github.com/noah-nuebling/mac-mouse-fix/blob/master/Markdown/Media/Autogenerated/en/CapturedButtons1.jpg)

### Per-application profiles
- None in 3.x; a user asks to "Bring Back App-Specific Settings" that existed in 2.2.5. [#2114](https://github.com/noah-nuebling/mac-mouse-fix/issues/2114)
- Many open requests exist (for example #1284, #1696, #1530, #2096) and two open community PRs add per-app remaps. [#1284](https://github.com/noah-nuebling/mac-mouse-fix/issues/1284), [PR #2101](https://github.com/noah-nuebling/mac-mouse-fix/pull/2101)
- In 3.x, MMF can be disabled for the mouse's buttons from the menu bar icon. [#451 maintainer comment](https://github.com/noah-nuebling/mac-mouse-fix/issues/451#issuecomment-1354927450)

### What it leaves out, stated
- Maintainer: full app-specific settings are planned but "will be a lot of work, and it's quite a while off". [#279 comment](https://github.com/noah-nuebling/mac-mouse-fix/issues/279#issuecomment-1238650369)
- Website heading "Simple yet powerful": "All options you choose will feel great without fiddling." [website](https://macmousefix.com/)

### Praise / criticism
- User on #2114: "Sure, keeping the UI simple and clean is great, but having to manually disable smooth scroll for games is really inconvenient." [#2114 comment](https://github.com/noah-nuebling/mac-mouse-fix/issues/2114)
- A user on #1284: "I understand the UI side of things would get complicated quickly", proposing a per-app "Override profile". [#1284 comment](https://github.com/noah-nuebling/mac-mouse-fix/issues/1284#issuecomment-2664881841)

---

## 7. SteerMouse (macOS)

### First screen and navigation
- Top row: an ON switch, a popup showing "Default" with an "Edit" button, and a device field ("My Mouse"). [main window screenshot](https://plentycom.jp/en/images/product/steermouse/win_main.png)
- Tabs: Buttons, Wheel, Chords, Cursor, Device, License & Support. [main window screenshot](https://plentycom.jp/en/images/product/steermouse/win_main.png)
- Reading the popup as the application selector is my inference from the screenshot (unverified).

### Device representation
- Buttons tab: a list of labelled rows (Left Button, Right Button, Middle Button, Button 4 ... Button 8), each with the current action and an icon. [main window screenshot](https://plentycom.jp/en/images/product/steermouse/win_main.png)
- A generic mouse illustration sits beside the list with one side button tinted; page dots below the list suggest more buttons on further pages. [main window screenshot](https://plentycom.jp/en/images/product/steermouse/win_main.png) (behaviour of the tint and dots unverified)
- Four modifier toggles (command, shift, option, control) sit under the illustration. [main window screenshot](https://plentycom.jp/en/images/product/steermouse/win_main.png)

### Task: change what side button 1 does
- Buttons tab, click the "Button 4" row's field, pick an action (Keyboard Shortcut, Click, Scroll, Zoom, App Switcher, Mission Control, Open, and others). [product page](https://plentycom.jp/en/steermouse/), [screenshot](https://plentycom.jp/en/images/product/steermouse/win_main.png) (click path unverified)

### Layers / shift
- No layers. "You can assign a function to combinations of a button and modifier keys." [product page](https://plentycom.jp/en/steermouse/)
- Button chords (buttons pressed together) have their own tab. [product page](https://plentycom.jp/en/steermouse/)

### Per-application profiles
- "You can configure your mouse for each application individually." The UI for adding an app is not documented on the pages I read. [product page](https://plentycom.jp/en/steermouse/)

### Praise / criticism
- MacUpdate user ratings give 5.0 for ease of use (via search summary, unverified). [MacUpdate](https://steermouse.macupdate.com)

---

## 8. BetterTouchTool (macOS)

### First screen and navigation
- The window has an App List on the left, a trigger-type selector at the top, a trigger list, an action list, and a Configuration Side Bar on the right. [Basic Preferences Overview](https://docs.folivora.ai/docs/configuration/basic-overview/)
- Trigger types include Trackpad, Magic Mouse, Keyboard Shortcuts, Normal Mouse, Stream Deck, MIDI, Gamepads, and an "All Configured Triggers Overview". [Basic Preferences Overview](https://docs.folivora.ai/docs/configuration/basic-overview/)
- "The Configuration Side Bar on the right side of the window is where almost all configuration happens." [Basic Preferences Overview](https://docs.folivora.ai/docs/configuration/basic-overview/)

### Device representation
- No picture. Mouse buttons are rows in the trigger list. [Basic Preferences Overview](https://docs.folivora.ai/docs/configuration/basic-overview/)
- Buttons are captured by pressing: select "Normal Mouse", press +, and record the button by clicking the grey area in the right sidebar. [Assigning actions](https://docs.folivora.ai/docs/normal-mouse/assigning-actions/) (via search summary, page not opened, unverified)

### Task: change what side button 1 does
- Choose the app (or "For All Apps") on the left, choose "Normal Mouse", select the trigger or add one and record the button, then "Add First Action" and choose the action. [New trigger](https://docs.folivora.ai/docs/configuration/new-trigger/)
- Actions are a sequence; "Actions run in sequence when the trigger fires." [Basic Preferences Overview](https://docs.folivora.ai/docs/configuration/basic-overview/)

### Layers / shift
- No layer tabs. "Conditional activation groups" make a set of triggers active under a condition. [Global vs app specific](https://docs.folivora.ai/docs/configuration/global-vs-app-specific/)
- Modifier-held mouse triggers are not documented on the pages I read (unverified).

### Per-application profiles
- Add an app with the + at the bottom left of the App List, from running apps or the file system, or drag it in. [Global vs app specific](https://docs.folivora.ai/docs/configuration/global-vs-app-specific/)
- "App-specific triggers always replace triggers from 'For All Apps'." [Global vs app specific](https://docs.folivora.ai/docs/configuration/global-vs-app-specific/)
- Per app, global triggers can be set to "Disabled (input goes to app name)" or left active with app triggers taking precedence (default). [Global vs app specific](https://docs.folivora.ai/docs/configuration/global-vs-app-specific/)
- Conditional activation groups can cover several apps or exclude apps; conflicts with app triggers default to "Show a menu to choose". [Global vs app specific](https://docs.folivora.ai/docs/configuration/global-vs-app-specific/)

### Praise / criticism
- Setapp reviewer: "a rich treasure trove of productivity options entangled in a somewhat difficult user interface" (via search summary, unverified). [Setapp](https://setapp.com/app-reviews/bettertouchtool-mac)
- FileHorse lists an "overwhelming UI" that can feel cluttered for new users (via search summary, unverified). [FileHorse](https://mac.filehorse.com/download-bettertouchtool)

---

## 9. reWASD (Windows, controller/keyboard/mouse remapper)

### First screen and navigation
- Left: Profile panel (a profile is a folder, usually one per game; a config is a `.rewasd` file). [Workspace](https://help.rewasd.com/interface/workspace.html)
- Below the image: a device panel listing devices; yellow means connected and active. [Workspace](https://help.rewasd.com/interface/workspace.html)
- Centre: the active device image, with a top bar holding View, LED settings, a "Main Layer" dropdown, output device settings and Shortcuts. [Workspace](https://help.rewasd.com/interface/workspace.html)
- Device view switchers to the right of the image change the view (front buttons, back buttons, keyboard, mouse). [Workspace](https://help.rewasd.com/interface/workspace.html)
- Bottom: "Remap ON/OFF", "Apply to Slot" with a slot dropdown, and a Radar icon for Autodetect. [Workspace](https://help.rewasd.com/interface/workspace.html)

### Device representation
- A drawing of the device with every control connected by leader lines to a small label chip around the edge. [reWASD screenshot 3](https://cdn.rewasd.com/_ipx_cdn/f_png&s_1272x908/ds-cdn/screenshots/1150/3.png)
- To assign, you "pick a button, and then choose the mapping itself." [Workspace](https://help.rewasd.com/interface/workspace.html)
- Press-to-select is not documented on the pages I read (unverified).

### Task: change what side button 1 does
- Select the profile and config, pick the mouse view, click the side button on the picture, choose the mapping, then "Apply to Slot". [Workspace](https://help.rewasd.com/interface/workspace.html) (exact editor placement unverified)

### Layers / shift
- Up to 10 Shift layers over the Main layer (Layer 0), since 6.4. [Shift mode](https://help.rewasd.com/basic-functions/shift-mode.html)
- The layer being edited is picked from the "Main Layer" dropdown at the top. [Workspace](https://help.rewasd.com/interface/workspace.html)
- Layers are colour coded: Main yellow, Shift 1 red, Shift 2 green, Shift 3 blue, Shift 4 purple. [Shift mode](https://help.rewasd.com/basic-functions/shift-mode.html)
- Each layer has Copy, Paste, Rename, Clear; the name shows in the Desktop Overlay. [Shift mode](https://help.rewasd.com/basic-functions/shift-mode.html)
- Jump types: Hold, Toggle, Custom. [Shift mode](https://help.rewasd.com/basic-functions/shift-mode.html)
- Unmapped controls in a Shift layer "will reproduce as a mapping from Main layer"; "Do not inherit" stops that per control. [Shift mode](https://help.rewasd.com/basic-functions/shift-mode.html)

### Per-application profiles
- Autodetect lets you "assign an .exe file to a certain profile and apply the config while the application is in focus." [Autodetect](https://help.rewasd.com/basic-functions/autodetect.html)
- "You can choose several .exe files for a profile, but you can't choose one .exe file for two profiles." [Autodetect](https://help.rewasd.com/basic-functions/autodetect.html)
- By default the config is removed from the slot when you switch to another app. [Autodetect](https://help.rewasd.com/basic-functions/autodetect.html)
- Executables are added through the profile's context menu, Edit. [Autodetect](https://help.rewasd.com/basic-functions/autodetect.html)

### What it leaves out, stated
- Staff reply to a request for a simpler version: "There is no basic version for reWASD because there is no basic case to use it." [forum thread](https://forum.rewasd.com/forum/rewasd/suggestions-aa/223081-the-ui-is-extremely-counter-intutitive-and-overwhelming-to-look-at)

### Praise / criticism
- User (2020-12-24): "the UI is extremely counter-intuitive and overwhelming to look at"; did not understand what Autodetect was for. [forum thread](https://forum.rewasd.com/forum/rewasd/suggestions-aa/223081-the-ui-is-extremely-counter-intutitive-and-overwhelming-to-look-at)
- Another user in the same thread: "ReWASD has plenty of settings, so, some time is required for learning." [forum thread](https://forum.rewasd.com/forum/rewasd/suggestions-aa/223081-the-ui-is-extremely-counter-intutitive-and-overwhelming-to-look-at)

---

## 10. Steam Input (Valve)

### First screen and navigation
- Per game: right-click the game, Manage, Controller Layout; the configurator opens in its own resizable window. [GamingOnLinux](https://www.gamingonlinux.com/2022/10/valve-starts-roll-out-of-the-steam-deck-controller-configurator-to-desktop-steam/)
- First screen: "Current Layout" card, with "View Layout" and "Edit Layout" buttons and a short "Quick Settings" list. [GamingOnLinux screenshots](https://www.gamingonlinux.com/2022/10/valve-starts-roll-out-of-the-steam-deck-controller-configurator-to-desktop-steam/)
- Edit Layout: a left sidebar of input groups (Buttons, DPad, Triggers, Joysticks, then Virtual Menus, Action Sets); the right pane lists each input with a binding button and a gear. [GamingOnLinux screenshot 2](https://uploads.golmedia.net/uploads/articles/article_media/19748482271666434569gol1.png)
- View Layout: a controller drawing with current bindings as labels around it. [GamingOnLinux screenshot 3](https://uploads.golmedia.net/uploads/articles/article_media/20511981431666434703gol1.png)
- Clicking the layout name opens a layout browser (Templates, Community Layouts). [GamingOnLinux screenshot 4](https://uploads.golmedia.net/uploads/articles/article_media/7989993241666434825gol1.png)

### Device representation
- Both: a labelled picture for viewing, a sidebar plus list for editing. [GamingOnLinux screenshots](https://www.gamingonlinux.com/2022/10/valve-starts-roll-out-of-the-steam-deck-controller-configurator-to-desktop-steam/)
- Press-to-select in the configurator is not documented on the pages I read (unverified).

### Task: change what a button does
- Edit Layout, select the group (Buttons), click the input's binding button, choose a keyboard, mouse or gamepad action; the gear opens extra settings. [Steamworks: Getting started for players](https://partner.steamgames.com/doc/features/steam_controller/getting_started_for_players?l=english), [screenshot 2](https://uploads.golmedia.net/uploads/articles/article_media/19748482271666434569gol1.png)

### Layers / shift
- Action sets: "Only one action set can be active for any given input device at a given time." [Concepts](https://partner.steamgames.com/doc/features/steam_controller/concepts)
- Action set layers are "overlaid upon an existing set of controls" and "do not wholesale replace what is already active". [Concepts](https://partner.steamgames.com/doc/features/steam_controller/concepts)
- "More than one layer can be applied at a time." [Concepts](https://partner.steamgames.com/doc/features/steam_controller/concepts)
- In the configurator, an "Add Action Layer" button creates a layer; any input's binding can be set to "Apply Action Layer" or remove it. [Action Set Layers](https://partner.steamgames.com/doc/features/steam_controller/action_set_layers)
- Mode shifting: an input "shifted into another mode while a button is being held", reverting on release. [Mode Shifting](https://partner.steamgames.com/doc/features/steam_controller/mode_shifting)
- For native-support games, the action sets are shown at the top and the game switches them automatically. [Getting started for players](https://partner.steamgames.com/doc/features/steam_controller/getting_started_for_players?l=english)

### Per-application profiles
- Configurations are per game by construction; the configurator is opened from the game. [Getting started for players](https://partner.steamgames.com/doc/features/steam_controller/getting_started_for_players?l=english)
- Three global configurations cover outside games: Big Picture, Desktop, and Guide Button Chord. [Getting started for players](https://partner.steamgames.com/doc/features/steam_controller/getting_started_for_players?l=english)

### Praise / criticism
- 2022 forum post on the new configurator: "It's totally changed for absolutely worse. Everything is complicated now." [Steam discussions](https://steamcommunity.com/discussions/forum/1/3719440044275669045/)
- GamingOnLinux: the new one is smoother, resizable and movable, unlike the old fullscreen Big Picture version. [GamingOnLinux](https://www.gamingonlinux.com/2022/10/valve-starts-roll-out-of-the-steam-deck-controller-configurator-to-desktop-steam/)

---

## 11. Platform guidelines: GNOME HIG and KDE HIG

### GNOME HIG
- Showing views inside one window "is generally preferable to showing new windows". [Navigation](https://developer.gnome.org/hig/guidelines/navigation.html)
- View switcher: "a small number of predefined views"; "between three and five views". [View Switchers](https://developer.gnome.org/hig/patterns/nav/view-switchers.html)
- "If you have more views, a sidebar might be a more appropriate choice." [View Switchers](https://developer.gnome.org/hig/patterns/nav/view-switchers.html)
- View switchers move to the bottom edge when the window is too narrow. [View Switchers](https://developer.gnome.org/hig/patterns/nav/view-switchers.html)
- Sidebars suit "a larger number of views than can be accommodated in a standard view switcher", dynamic locations, and "frequent switching back and forth". [Sidebars](https://developer.gnome.org/hig/patterns/nav/sidebars.html)
- Sidebars "should be avoided for apps which provide rich or immersive content". [Sidebars](https://developer.gnome.org/hig/patterns/nav/sidebars.html)
- Sidebar API is `AdwNavigationSplitView`. [Sidebars](https://developer.gnome.org/hig/patterns/nav/sidebars.html)
- Tabs are for "a mutable set of content items, such as pages, documents or images", mainly in editors and browsers. [Tabs](https://developer.gnome.org/hig/patterns/nav/tabs.html)
- Hierarchical navigation suits an "overview" such as "a summary of app settings". [Navigation](https://developer.gnome.org/hig/guidelines/navigation.html)
- "Avoid deeply nested hierarchies ... hierarchies should generally only have one level of depth." [Navigation](https://developer.gnome.org/hig/guidelines/navigation.html)
- "Don't pack too much in." and "Each view should have a clear focus or subject." [Navigation](https://developer.gnome.org/hig/guidelines/navigation.html)
- Boxed lists hold "both controls and information"; examples include "app preferences". [Boxed Lists](https://developer.gnome.org/hig/patterns/containers/boxed-lists.html)
- Boxed lists are for "relatively small static lists". [Boxed Lists](https://developer.gnome.org/hig/patterns/containers/boxed-lists.html)
- "Rows that include controls should generally just have one, and should have a maximum of two." [Boxed Lists](https://developer.gnome.org/hig/patterns/containers/boxed-lists.html)
- Utility panes show controls "alongside the main window view"; place left if the pane affects the main view, right if subordinate. [Utility Panes](https://developer.gnome.org/hig/patterns/containers/utility-panes.html)
- Utility panes should overlap the main view when there is no room beside it (`AdwOverlaySplitView`). [Utility Panes](https://developer.gnome.org/hig/patterns/containers/utility-panes.html)
- "Windows that are sub-divided into numerous small panes or panels are hard to make adaptive." [Adaptive](https://developer.gnome.org/hig/guidelines/adaptive.html)
- Smallest recommended desktop size: 1024x600. [Adaptive](https://developer.gnome.org/hig/guidelines/adaptive.html)

### KDE HIG
- Five or fewer destinations: use a navigation tab bar; otherwise a global drawer (sidebar). [Layout and navigation](https://develop.kde.org/hig/layout_and_nav/)
- "The best navigational flow is nonexistent, because everything is provided to the user as they need it." [Layout and navigation](https://develop.kde.org/hig/layout_and_nav/)
- The view shown at launch should be the first navigation item. [Layout and navigation](https://develop.kde.org/hig/layout_and_nav/)
- Narrow windows: the sidebar becomes on-demand or the first page in a page stack; contextual tool views trail the content and show on demand. [Layout and navigation](https://develop.kde.org/hig/layout_and_nav/)
- In QtWidgets apps, sidebars can be `QDockWidget`. [Layout and navigation](https://develop.kde.org/hig/layout_and_nav/)
- "Group related features or controls and put them on separate pages." [Simple by default](https://develop.kde.org/hig/simple_by_default/)
- Keep the most important functionality visible; do not hide it "behind menus, controls that appear on hover, keyboard shortcuts, or gestures". [Simple by default](https://develop.kde.org/hig/simple_by_default/)
- If only one device is available, skip the device-choice step; otherwise preselect the last-used one. [Simple by default](https://develop.kde.org/hig/simple_by_default/)
- "Don't keep running in the background as a System Tray icon when closed." [Simple by default](https://develop.kde.org/hig/simple_by_default/)
- Avoid a page named "Advanced"; use progressive disclosure where details live on a sub-page or collapsed view. [Powerful when needed](https://develop.kde.org/hig/powerful_when_needed/)
- "Apply newly-saved settings immediately." [Powerful when needed](https://develop.kde.org/hig/powerful_when_needed/)
- Use `Kirigami.FormLayout` for configuration pages. [Powerful when needed](https://develop.kde.org/hig/powerful_when_needed/)

---

## 12. Patterns across tools

### What they share
- Two-level structure is nearly universal: a container you pick first (device, profile or app), then a list of buttons or triggers. XMBC, Solaar, BetterTouchTool, reWASD, Polychromatic and Input Remapper all do this (sections 2 to 5, 8, 9).
- Where apps are first-class, the app list sits in a left column: XMBC's profile list, BetterTouchTool's App List, reWASD's profile panel (sections 3, 8, 9).
- The button's action is edited in place or beside the list, not on a new page: XMBC dropdowns, Mac Mouse Fix row popups, Input Remapper's Output pane, BetterTouchTool's sidebar, Steam's binding buttons (sections 2, 3, 6, 8, 10).
- Piper is the exception: it opens a modal dialog per button (section 1).
- Locating a physical button by pressing it is common in the simpler tools: Mac Mouse Fix's "+" field, Input Remapper's Record, BetterTouchTool's recording area, XMBC's orange row highlight (sections 2, 3, 6, 8).
- Tools with a device picture use leader lines to labels around the edge: Piper, reWASD, Steam's View Layout (sections 1, 9, 10).
- Piper's G600 drawing handles a 12-button thumb grid by drawing the grid as a separate inset beside the mouse (section 1).
- Steam pairs a read-only labelled picture ("View Layout") with a list editor ("Edit Layout") (section 10).
- Layers are always a base plus overlays that inherit unmapped controls: XMBC layer 1 fallback, reWASD "will reproduce as a mapping from Main layer", Steam layers that "apply small modifications" (sections 3, 9, 10).
- The layer being edited is chosen with one selector above the mapping view: XMBC tabs, reWASD's "Main Layer" dropdown (sections 3, 9).
- reWASD colour-codes layers; XMBC names layers and announces switches in a notification (sections 3, 9).
- Per-app models are "global default, app overrides it": BetterTouchTool "App-specific triggers always replace" global ones, XMBC "Same As Default Profile", reWASD Autodetect per exe (sections 3, 8, 9).
- XMBC shows which profile is live by colouring its row red (section 3).
- Tools that write to hardware stage changes and commit with an explicit Apply (Piper "Commit the changes to the device", XMBC Apply, reWASD "Apply to Slot") (sections 1, 3, 9).
- Input Remapper auto-saves and only uses Apply to start injection (section 2).

### What the simple ones leave out
- Mac Mouse Fix shows no button list and no picture, only buttons that already have an action (section 6).
- Mac Mouse Fix 3.x has no per-app settings; users keep asking for them, and its maintainer calls them "a lot of work" (section 6).
- Input Remapper has no layer UI and no per-app switching; its maintainer keeps layers in the macro language so "the gui remains as simple as possible" (section 2).
- Polychromatic left remapping out entirely to focus on lighting and device features, and points users to Input Remapper (section 4).
- Piper has no per-app profiles, no press-to-select, and no widget for a button that is missing from the SVG (section 1).
- Solaar keeps per-app logic out of the main window and in a separate rule editor (section 5).
- Solaar's own contributors flag its one-button-at-a-time dropdown as a problem (section 5).
- The feature-complete tools (reWASD, BetterTouchTool, XMBC) draw the most "overwhelming" or "intimidating" comments, and reWASD staff say there is "no basic version" (sections 3, 8, 9).

---

## Image files

All in `~/.review-loop/gillete-ui/research/img/independent/`.

1. `piper-device-logitech-g600-mmo-12-side-buttons.svg`: Piper device drawing of an MMO mouse with 12 thumb buttons drawn as an inset. Source: https://raw.githubusercontent.com/libratbag/piper/master/data/svgs/logitech-g600.svg
2. `piper-device-logitech-g700-leader-lines.svg`: the reference "many buttons" SVG named in Piper's SVG README. Source: https://raw.githubusercontent.com/libratbag/piper/master/data/svgs/logitech-g700.svg
3. `piper-button-page.png`: Piper Buttons page with leaders and action buttons. Source: https://raw.githubusercontent.com/libratbag/piper/wiki/screenshots/piper-buttonpage.png
4. `input-remapper-editor-input-list-output-pane.png`: Input Remapper Editor page, input list on the left and output editor on the right. Source: https://raw.githubusercontent.com/sezanzeb/input-remapper/main/readme/screenshot.png
5. `xmbc-main-window-app-profiles-layer-tabs.png`: XMBC app profile list, layer tabs and per-button action dropdown. Source: https://www.highrez.co.uk/downloads/images/xmbc.png
6. `polychromatic-device-sidebar-and-detail.png`: Polychromatic device sidebar and detail pane (converted from WebP, scaled to 50%). Source: https://raw.githubusercontent.com/polychromatic/polychromatic/master/.github/controller@2x.webp
7. `solaar-rule-editor-tree.png`: Solaar rule editor tree. Source: https://raw.githubusercontent.com/pwr-Solaar/Solaar/master/docs/screenshots/Solaar-rule-editor.png
8. `mac-mouse-fix-buttons-tab-press-to-add.jpg`: Mac Mouse Fix Buttons tab with the "+" press-to-add field (scaled to 40%). Source: https://raw.githubusercontent.com/noah-nuebling/mac-mouse-fix/master/Markdown/Media/Autogenerated/en/CapturedButtons1.jpg
9. `rewasd-main-layer-device-picture-callouts.png`: reWASD controller picture with leader-line labels and the "Main Layer" selector. Source: https://cdn.rewasd.com/_ipx_cdn/f_png&s_1272x908/ds-cdn/screenshots/1150/3.png
10. `steam-input-edit-layout-sidebar-list-detail.png`: Steam Input "Edit Layout" sidebar and binding list. Source: https://uploads.golmedia.net/uploads/articles/article_media/19748482271666434569gol1.png (from the GamingOnLinux article)

Not downloaded because of the 10-image cap: the SteerMouse main window (https://plentycom.jp/en/images/product/steermouse/win_main.png) and Solaar's main window with button actions (https://raw.githubusercontent.com/pwr-Solaar/Solaar/master/docs/screenshots/Solaar-main-window-button-actions.png).
