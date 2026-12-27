# How commercial mouse configuration apps structure their UI

Research date: 2026-11-29.
Scope: Razer Synapse 4 (and 3), Logitech G HUB, Logi Options+, SteelSeries GG (Engine), Corsair iCUE. Short notes on ASUS Armoury Crate and Turtle Beach Swarm II at the end.
Purpose: evidence for the Gillete redesign. This file reports what the vendors do. It does not propose a design.

## How to read this file

- Every claim has a source link or a local file path.
- "Unverified" means I could not confirm the claim from a primary source or a review I could read.
- "Seen in screenshot" means I read it off an official or review screenshot myself; the screenshot is listed under Images.
- Some vendor sites refused automated fetching: Razer's support site (`mysupport.razer.com`, HTTP 401), TechPowerUp (HTTP 403), TweakTown (HTTP 403) and Corsair's help centre (`help.corsair.com`, HTTP 403). Where a claim about those pages came only from a search engine's summary of the page, it is marked "search summary only".
- The two Razer master guides are Razer's own PDFs. They are not stored in this repository; the names below are the owner's copies:
  - Naga V3 Pro master guide (documents the "New Razer Synapse", which is Synapse 4): `docs/NAGAV3PRO-00000231-en.pdf`. Called **[V3 guide]** below.
  - Naga V2 HyperSpeed master guide (documents Synapse 3): `docs/NAGAV2HYPERSPEED-00000180-en.pdf`. Called **[V2 guide]** below.
  - I could not find a public download URL for either PDF; the files themselves are the evidence.

---

## 1. Razer Synapse 4 (with Synapse 3 where it documents better)

### 1.1 Top-level navigation

- Synapse 4 opens on the "Synapse" tab, which holds a Dashboard, Gamer Room, Devices & Modules and Global Shortcuts. Source: [V3 guide] pp. 14-17 (PDF pp. 15-18).
- Each connected device gets its own top-level tab named after the device, for example "NAGA V3 PRO". Source: [V3 guide] p. 18; seen in screenshot `synapse4-naga-v3pro-customize-remap-list-and-action-editor.png`.
- The other top-level tabs are LINKED GAMES, MACRO, SETTINGS and FEEDBACK. Seen in the same screenshot; described in [V3 guide] pp. 29-36.
- Inside the device tab there are subtabs: CUSTOMIZE, PERFORMANCE, LIGHTING, POWER, CALIBRATION. Source: [V3 guide] pp. 18-28; seen in screenshot.
- Synapse 3 used the same idea with fewer tabs: SYNAPSE, MOUSE, PROFILES, and subtabs CUSTOMIZE, PERFORMANCE, CALIBRATION, POWER. Source: [V2 guide] pp. 13-27; seen in `synapse3-naga-v2-customize-sidebar-12-button-module.jpg`.
- Remapping a button is two levels deep: device tab, then the Customize subtab (which is the default subtab), then click the button. Source: [V3 guide] p. 18 ("The Customize subtab is for modifying your mouse's button assignments").
- Changes on the device tab "will be saved automatically to your local system and cloud storage". Source: [V3 guide] p. 18.

### 1.2 How the mouse is shown

- The Customize subtab shows a product render of the mouse from above. Seen in screenshot (PDF p. 21 of [V3 guide]).
- Each button has a callout line running from a small dot on the render to a text label naming the current assignment, laid out in two columns left and right of the render. Seen in screenshot.
- Below the render is a row of view thumbnails. For the Naga V3 Pro there are four: the top view, then the 2-button, 6-button and 12-button side plates. Seen in screenshot.
- One side-plate thumbnail carries a check mark. My reading is that it marks the side plate currently fitted; the guide does not say. Unverified.
- Synapse 3 showed the Naga V2 HyperSpeed with two view thumbnails (front, side). Seen in `synapse3-naga-v2-customize-sidebar-12-button-module.jpg`.
- A "Remap Menu" button (Synapse 4) or "Sidebar" button (Synapse 3) opens a numbered list of every button and its current assignment, docked on the left. Source: [V3 guide] p. 19; [V2 guide] p. 17.
- Each list row shows a number, a small-caps category (for example MOUSE, SENSITIVITY, SWITCH PROFILE) and the assignment name. Seen in screenshot.
- In Synapse 3 the list is grouped under headings "FRONT VIEW" and "12 BUTTON MODULE", so the side plate is its own group of rows numbered 1 to 12. Seen in `synapse3-naga-v2-customize-sidebar-12-button-module.jpg`.
- In Synapse 4 the list has an "All Buttons" filter dropdown at the top. Seen in screenshot.
- Left Click is shown greyed out in the list, so it cannot be remapped from there. Seen in screenshot.

### 1.3 Task: change what side button 1 does

- Click path (Synapse 4): device tab, Customize, then either click the button's label on the render or open the Remap Menu and click the row. Source: [V3 guide] pp. 19-20 ("Alternatively, you can skip to a specific assignment by selecting it on the Customize tab").
- To reach a side button on the render you first pick the side-plate thumbnail. This follows from the thumbnail row; the guide does not spell it out. Unverified.
- The action editor in Synapse 4 is a floating panel that opens beside the docked button list, titled with the button's current name, with a close (X) button. Seen in screenshot.
- The panel has a vertical rail of icon-only category tabs on its left edge and the editor for the chosen category on the right. Seen in screenshot.
- The panel has CANCEL and SAVE buttons, so each assignment is confirmed on its own. Seen in screenshot.
- In Synapse 3 the editor replaced the left sidebar with a labelled list of categories and a second column for the selected category, also with CANCEL and SAVE. Seen in `synapse3-naga-v2-action-category-list.jpg`.
- The action categories, in order, are: Default, Keyboard Function, Mouse Function, Sensitivity, Macro, Inter-device, Switch Profile, Switch Chroma Effect, Razer Hypershift, Launch, Multimedia, Windows Shortcuts, Text Function, Disable. Source: [V3 guide] pp. 20-23.
- Turbo is not a separate category; it is an option inside Keyboard Function and inside some Mouse Functions. Source: [V3 guide] p. 21.
- Sensitivity holds the DPI actions: Sensitivity Clutch, Stage Up, Stage Down, On-The-Fly Sensitivity, Cycle Up and Cycle Down. Source: [V3 guide] pp. 21-22.
- The Macro category only appears when the Macro module is installed. Source: [V3 guide] p. 22.
- Macros are recorded and edited on a separate top-level MACRO tab, which also has a "Key Binds" subtab to assign a macro to a button from there. Source: [V3 guide] pp. 31-33.

### 1.4 Secondary layer (Hypershift)

- Hypershift is "a secondary set of button assignments activated when the Hypershift key is held down". Source: [V3 guide] p. 19.
- The layer is switched with a "Standard / Hypershift" segmented toggle directly under the mouse render. Source: [V3 guide] p. 19; seen in screenshot.
- By default the Hypershift key is the fn key of a Razer keyboard; any mouse button can be made the Hypershift key by giving it the "Razer Hypershift" action. Source: [V3 guide] pp. 19, 22.
- Razer's support article on Hypershift describes the same flow: select the mouse, click the Hypershift button below the device layout, assign a separate set of commands. Source: https://mysupport.razer.com/app/answers/detail/a_id/1789 (search summary only; the site refused fetching).
- Users on Razer's forum have asked for a second Hypershift layer. Source: https://insider.razer.com/razer-synapse-4-55/feature-request-hypershift-2-option-for-power-users-87364 (title seen in search results only).

### 1.5 Profiles and per-app switching

- Profiles are per device and live in a dropdown at the top left of the device tab, next to a "..." (Miscellaneous) button for add, import, rename, duplicate, export and delete. Source: [V3 guide] p. 18.
- The active profile is shown by name in that dropdown, for example "RZB-SG-E390-Default 1". Seen in screenshot.
- An on-screen notification appears when a "Switch Profile" button changes profile. Source: [V3 guide] p. 22.
- App linking lives on a separate top-level LINKED GAMES tab with GAMES and DEVICES subtabs. Source: [V3 guide] pp. 29-30.
- To link, you click a game in the list and choose a device and one of its profiles; the device then switches to that profile "whenever you launch the app". Source: [V3 guide] p. 29.
- Apps are added with an Add button, a Scan button, or drag and drop of the executable. Source: [V3 guide] pp. 29-30.
- Synapse 3 put the same thing on a PROFILES tab: device on the left, its profiles in the middle, "LINKED GAMES +" on the right with the prompt "Select a game or two to link to this profile". Seen in `synapse3-profiles-tab-linked-games.jpg`; [V2 guide] pp. 26-27.
- On the mouse itself the Naga V3 Pro shows the active onboard profile with a coloured profile LED (white, red, green, blue, cyan). Source: [V3 guide] p. 13.

### 1.6 Onboard memory vs software mode

- The Naga V3 Pro guide says the mouse "can store up to 5 profiles from the Razer Synapse app, allowing you to use these profiles even on systems without the app installed". Source: [V3 guide] p. 13.
- Razer's Synapse 4 profile article ends with "click on the memory card icon to assign a profile to the on-board memory". Source: https://mysupport.razer.com/app/answers/detail/a_id/13863 (search summary only).
- A memory card icon sits next to the profile dropdown in the Synapse 4 screenshot. Seen in screenshot; that it is the on-board memory control is my inference from the article above.
- In Synapse 3 the on-board panel opened from that icon and profiles were dragged into on-board slots. Source: https://mysupport.razer.com/app/answers/detail/a_id/1893 (search summary only).
- A Naga V2 HyperSpeed owner reported in May 2026 that Synapse 4 shows "no icon or anything to save to memory like I've seen in synapse 3", and later found that the default profile becomes the onboard setup. Source: https://insider.razer.com/razer-synapse-4-55/razer-naga-v2-hyperspeed-synapse-4-and-onboard-memory-88903
- Neither master guide has a section explaining the difference between onboard and software profiles. Source: [V3 guide], [V2 guide] (searched both texts).

### 1.7 Multiple devices

- Each connected device gets its own top-level tab. Source: [V3 guide] p. 18.
- The Synapse tab's Dashboard is "an overview of your Razer Synapse, where you can access all your Razer devices". Source: [V3 guide] p. 15.
- A "More" button opens a pop-up with Devices, Modules and Other Installed Apps. Source: [V3 guide] p. 15.
- Linked Games has a DEVICES subtab that lists which apps are linked to each device. Source: [V3 guide] p. 30.

### 1.8 Praise and criticism

- Razer says the Synapse 4 UI "is completely rewritten and further refined". Source: https://www.razer.com/newsroom/product-news/introducing-razer-synapse-4 (search summary only).
- Windows Central called Synapse 4 "a snappy app to use". Source: https://www.windowscentral.com/software-apps/razer-synapse-4-launch (search summary only).
- Tom's Hardware (2025-06-20) says Synapse 4 "looks a lot like Synapse 3" and that logging in to a Razer account is required to remap mouse buttons. Source: https://www.tomshardware.com/opinion/gaming-peripheral-apps-ranked-from-worst-to-worst
- The same article criticises frequent update prompts and about 15 background processes. Source: same URL.
- Tom's Hardware's Naga V3 Pro review says Synapse 4 "didn't give me too much trouble" moving settings over from a Naga V2 Pro. Source: https://www.tomshardware.com/peripherals/gaming-mice/razer-naga-v3-pro-review
- Razer's forum has many threads calling Synapse 4 buggy. Example: https://insider.razer.com/razer-synapse-4-55/synapse-4-is-still-a-buggy-mess-68555 (title seen in search results only).

---

## 2. Logitech G HUB

### 2.1 Top-level navigation

- The home page shows every connected device in the centre, as tiles, with a tile/list view switch. Source: https://www.logitechg.com/en-us/software/guides/g-hub-basics ; seen in that page's first screenshot.
- A menu icon at the top left opens Home, Games & Applications, Community, Resources and Settings. Source: same URL; seen in its second screenshot.
- The profile selector ("Desktop: Default") sits at the top right of the home page. Seen in the g-hub-basics screenshots.
- Older G HUB builds showed the devices as a horizontal carousel with left/right arrows and "ACTIVE PROFILE / DESKTOP Default" at the top centre. Seen in https://cx-assets.logi.com/CC%20Graphics/GHUB/Assign_1.jpg from https://support.logi.com/hc/en-us/articles/360023204494
- Clicking a device opens its page; the page has an icon rail of features such as LIGHTSYNC, Assignments and Sensitivity. Source: https://www.logitechg.com/en-us/software/guides/g-hub-basics ("The device configuration page features tabs for settings like Sensitivity, LIGHTSYNC, and Assignments").
- Remapping is two levels deep: home, device, Assignments. Source: https://support.logi.com/hc/en-us/articles/360023204494

### 2.2 How the mouse is shown

- The Assignments page shows a product render of the mouse. Seen in `ghub-assignments-panel-keys-tab-gshift-toggle.jpg`.
- Each button has a white dot hotspot on the render with a callout line to a text label such as "Primary Click", "Forward" or "Back". Seen in screenshot.
- Arrows left and right of the render rotate to other views of the mouse. Seen in screenshot.
- After binding, the button label shows the new command. Source: https://support.logi.com/hc/en-us/articles/4412850686231 ("G-Keys with an assignment display their current command").
- I found no current G HUB screenshot of an MMO side plate. Unverified.
- Logitech's legacy app (Logitech Gaming Software, LGS) showed the G600's 12 side buttons as a photo-real side view with each key numbered (G9 to G20) and a label box per key placed over or beside it. Seen in `logitech-lgs-g600-side-plate-gshift-callouts.jpg` from https://support.logi.com/hc/en-ca/articles/360023248894
- In that LGS view the top-of-mouse buttons were shown on a second, top-down render below the side view, on the same screen. Seen in the same image.

### 2.3 Task: change what side button 1 does

- Path: device, Assignments, then pick a command from the left panel. Source: https://support.logi.com/hc/en-us/articles/360023204494
- The command library is a docked left panel titled "Assignments" with tabs COMMANDS, KEYS, ACTIONS, MACROS, SYSTEM and a search box. Seen in screenshot; tab list confirmed by https://support.logi.com/hc/en-us/articles/4412850686231
- The G HUB manual describes the five tabs: Commands (shortcuts and hotkeys), Keys (keyboard keys), Actions (integrations such as Discord and OBS), Macros, System (mouse, media, editing, audio hotkeys, Launch Application). Source: https://www.manualslib.com/manual/2944117/Logitech-G-Hub.html?page=20 (Logitech's manual hosted by ManualsLib).
- Binding is drag and drop: "Drag a command onto a target to assign it to the device." Source: same manual page; the panel shows the same sentence in the screenshot.
- An alternative is to click the button so it highlights in blue, then double-click a command. Source: https://support.logi.com/hc/en-us/articles/4412850686231
- Clicking a bound button opens a small popover by its label with "USE DEFAULT" and "DISABLE". Source: https://support.logi.com/hc/en-us/articles/360023204494 ; seen in https://cx-assets.logi.com/CC%20Graphics/GHUB/Assign_6.jpg
- So the flow is library-first (pick a command, drop it on a button), not button-first.

### 2.4 Secondary layer (G-Shift)

- G-Shift is assigned by dragging it from the SYSTEM tab onto a button. Source: https://www.manualslib.com/manual/2944117/Logitech-G-Hub.html?page=23
- A G-Shift key on one device also puts the other Logitech devices into G-Shift. Source: same page.
- The layer is chosen with a "DEFAULT / G-SHIFT" toggle centred under the mouse render. Seen in `ghub-assignments-panel-keys-tab-gshift-toggle.jpg`.
- The toggle only appears once some button is assigned G-Shift. Source: https://support.logi.com/hc/en-ca/articles/360023248894 (LGS article; G HUB behaviour unverified).
- In LGS, switching to G-Shift turned every button label green. Source: same article; seen in `logitech-lgs-g600-side-plate-gshift-callouts.jpg`.
- A button assigned as G-Shift cannot have its own G-Shift assignment. Source: https://support.logi.com/hc/en-gb/articles/360023409833-Configuring-the-G600-gaming-mouse-buttons
- Tom's Hardware reports that G HUB makes the device live in G-Shift mode while you edit G-Shift, so unbinding primary click there leaves you unable to click. Source: https://www.tomshardware.com/opinion/gaming-peripheral-apps-ranked-from-worst-to-worst

### 2.5 Profiles and per-app switching

- Profiles are per game or application, not per device: "Game profiles are associated with specific games or applications", and the default is "DESKTOP". Source: https://www.manualslib.com/manual/2944117/Logitech-G-Hub.html?page=6
- G HUB detects installed games and creates profiles that "automatically activate when that game is running". Source: same page.
- You add a profile from the profile bar with a "+" icon that links it to a game or app. Source: same page.
- An app can have several user profiles, of which one is active. Source: same page.
- Profiles can be copied to another app. Source: https://support.logi.com/hc/articles/360023370953 (title seen in search results only).
- The active profile is shown in the profile selector at the top of the home and device pages. Seen in screenshots.
- Tom's Guide warns that clicking away from G HUB switches back to the desktop profile while you edit. Source: https://www.tomsguide.com/us/how-to-use-logitech-g-hub,news-27719.html (search summary only; fetch was truncated).

### 2.6 Onboard memory vs software mode

- Onboard memory is a per-device setting: open the device, click the settings cog at top right, set "ON-BOARD MEMORY MODE" to ON and choose the profile. Source: https://support.logi.com/hc/en-gb/articles/6505257646743-Enable-On-Board-Memory-mode-on-your-gaming-mouse-with-Logitech-G-HUB
- The control lists SLOT 1 to SLOT 5 with a profile name each and a "RESTORE ALL PROFILE SLOTS TO DEFAULT" link. Seen in the article's screenshot https://support.logi.com/hc/article_attachments/21153055472407
- The article explains onboard memory as settings such as DPI stored on the mouse so they work on another computer without G HUB. Source: same article.
- While onboard memory mode is on you cannot change the device in G HUB. Source: https://support.logi.com/hc/en-ca/articles/360057433714-How-to-enable-On-Board-Memory-Mode-to-use-Onboard-Memory-Manager (search summary only).
- Tom's Hardware reports that turning onboard mode off overwrites the saved onboard profile with the default. Source: https://www.tomshardware.com/opinion/gaming-peripheral-apps-ranked-from-worst-to-worst
- LGS made the choice explicit at the top level: a toggle between "Automatic Game Detection" and "On-Board Memory". Source: https://support.logi.com/hc/en-gb/articles/360023409833-Configuring-the-G600-gaming-mouse-buttons ; seen in https://secure.logitech.com/assets/44965/4/g600-mmo-gaming-mouse.jpg

### 2.7 Multiple devices

- All devices appear on the home page; you click one to configure it and use a back arrow to return. Source: https://www.logitechg.com/en-us/software/guides/g-hub-basics ; back arrow seen in screenshots.
- Each home tile shows battery level and quick buttons for that device. Seen in the g-hub-basics home screenshot.

### 2.8 Praise and criticism

- Tom's Hardware: "convoluted and zero percent intuitive", with "several long lists of keys, actions, commands, system...commands". Source: https://www.tomshardware.com/opinion/gaming-peripheral-apps-ranked-from-worst-to-worst
- Tom's Hardware: hardware stops working properly when G HUB quits unless onboard memory is on. Source: same URL.
- PC Gamer's 2018 beta look called it fast, clear and easy to use. Source: https://pcgamer.com/logitech-replaces-its-old-gaming-software-with-the-snazzy-new-g-hub (search summary only).

---

## 3. Logi Options+

### 3.1 Top-level navigation

- The first screen is a greeting ("Good Afternoon") and a horizontal row of product renders of every paired device, each with battery and connection status, with an arrow to scroll. Seen in https://resource.logitech.com/w_1416,h_796,ar_16:9,c_fill,q_auto,f_auto,dpr_1.0/d_transparent.gif/content/dam/logitech/en/software/logi-options-plus/options-plus-personalize-mice-new.jpg (from https://www.logitech.com/en-us/software/logi-options-plus.html).
- The header has ADD DEVICE, SMART ACTIONS, an account icon and a settings cog. Seen in the same image.
- Clicking a device opens its page; a third-party guide says the device page has a "Buttons" section. Source: https://techbabble.co.uk/2025/10/29/how-do-i-customize-buttons-and-gestures-with-logi-options-on-the-mx-master-3s/ (third-party).
- Remapping is two levels deep: home, device, click the button. Source: same guide.

### 3.2 How the mouse is shown

- The device page shows a large product render with circular hotspots on each button. Seen in `logi-options-plus-app-strip-and-button-hotspots.jpg`.
- Each hotspot has a white card beside it naming the current action, with a second line for detail (for example "Gestures / Virtual desktops"). Seen in the same image.
- Options+ targets office mice; I found no MMO or 12-button side plate support. Unverified that none exists.

### 3.3 Task: change what side button 1 does

- You click the button on the render, then pick an action. Source: https://techbabble.co.uk/2025/10/29/how-do-i-customize-buttons-and-gestures-with-logi-options-on-the-mx-master-3s/ (third-party).
- That guide lists the action categories as Keystroke, System, Navigation, Media, Smart Actions and App/Website. Source: same (third-party).
- Tom's Hardware's reviewer set a button to a shortcut by choosing "Keyboard Shortcut as the output for that button". Source: https://www.tomshardware.com/reviews/logitech-mx-master-3s-mouse
- Logitech's Actions Ring article says actions are picked from a list "on the right side of the customization screen". Source: https://support.logi.com/hc/articles/17859866534423-How-can-I-customize-the-Actions-Ring (search summary only).
- Whether the button action picker is a right-hand side panel: unverified.

### 3.4 Secondary layer

- I found no HyperShift-style hold layer in Options+. Unverified.
- The nearest features are the Gesture button (hold and move) and the Actions Ring, a pop-up ring of actions opened by a mapped button. Sources: https://www.logitech.com/en-us/software/logi-options-plus.html ; https://support.logi.com/hc/articles/17859866534423-How-can-I-customize-the-Actions-Ring (search summary only).

### 3.5 Profiles and per-app switching

- Per-app settings are shown as a strip of app icons across the top of the device page: an "all apps" icon, one icon per app, and a "+" to add an app. Seen in `logi-options-plus-app-strip-and-button-hotspots.jpg`.
- The selected app is underlined in that strip, and the render's labels show that app's mappings. Seen in the same image.
- Options+ ships default settings for apps such as Word, PowerPoint, Chrome, Edge, Zoom and Teams, and you can add any app. Source: https://www.tomshardware.com/reviews/logitech-mx-master-3s-mouse
- There is no named "profile" object; the unit is a per-app override of the global mapping. Source: Tom's Hardware above ("customize each button and both scroll wheels by app"); the word "profile" does not appear in the Options+ UI in the screenshots I saw.
- Tom's Hardware wanted per-website settings rather than one setting for the whole browser. Source: same review.

### 3.6 Onboard memory vs software mode

- The mouse works without software "at default settings for the buttons, wheels and DPI". Source: https://www.tomshardware.com/reviews/logitech-mx-master-3s-mouse
- Options+ backs settings up to the cloud instead of to the device. Source: same review; https://www.logitech.com/en-us/software/logi-options-plus.html
- I found no onboard-memory control in Options+. Unverified.

### 3.7 Multiple devices

- All devices sit on the home row; you click one to configure it and use a back arrow to return. Seen in the two Options+ images above.

### 3.8 Praise and criticism

- Tom's Hardware calls it "Logitech's powerful Options+ app". Source: https://www.tomshardware.com/reviews/logitech-mx-master-3s-mouse
- Tom's Guide says Options+ "feels a little limiting" next to Corsair iCUE. Source: https://www.tomsguide.com/computing/peripherals/logitech-mx-master-3s-review
- Tom's Hardware notes Options+ only runs on Windows and macOS. Source: https://www.tomshardware.com/reviews/logitech-mx-master-3s-mouse

---

## 4. SteelSeries GG (Engine)

### 4.1 Top-level navigation

- GG is a suite; mouse settings live in its Engine section. Source: https://www.tomshardware.com/peripherals/gaming-mice/steelseries-aerox-9-wireless-review
- Engine has tabs Gear, Prism, Apps and Library. Seen in the screenshot https://support.steelseries.com/hc/article_attachments/46403827489805 from https://support.steelseries.com/hc/en-us/articles/40968043630477-What-are-QuickSet-and-Library-Apps-in-SteelSeries-GG
- The GG Home page shows "QUICKSET PROFILES" with a "LIVE" marker and a row of profile tiles, plus cards for connected devices. Seen in https://support.steelseries.com/hc/article_attachments/40968030108173
- Each device opens in its own window titled with the device name (for example "Aerox 9 Wireless"). Seen in `steelseries-engine-aerox9-side-button-grid-and-actions-list.jpg`.
- In that window, all settings are on one screen: buttons, CPI, battery, acceleration, polling and angle snapping, with "Settings" and "Illumination" tabs above the mouse. Seen in the same screenshot.
- TweakTown notes the settings are on a single screen but you must go through the main GG window to reach them. Source: https://www.tweaktown.com/reviews/10260/steelseries-aerox-9-wireless-gaming-mouse/index.html (search summary only; site refused fetching).

### 4.2 How the mouse is shown

- The mouse is a top-down product render in the centre. Seen in screenshot.
- Top buttons have square labels (B1, B2, B3, CPI) joined to the render by thin callout lines. Seen in screenshot.
- The 12 side buttons are not drawn on the render. They are a 3 x 4 grid of square tiles labelled S1 to S12, placed beside the render on the side where the buttons are. Seen in screenshot.
- A docked ACTIONS list on the left names every button ("Button 1" ... "Side Button 12") with its current binding beside it and an icon for the binding type. Seen in screenshot.

### 4.3 Task: change what side button 1 does

- Click "Side Button 1" in the ACTIONS list or tile S1. Both exist in the screenshot; that both open the editor is unverified.
- SteelSeries says you can "Rebind a button to any other mouse button, key or system function from a single editor". Source: https://steelseries.com/gg/engine
- Where the binding editor appears (popover, panel or page) and how binding types are grouped: unverified.
- A "Macro Editor: LAUNCH" button under the list opens macro editing separately. Seen in screenshot.
- Engine uses an explicit save model: the bottom bar has REVERT and SAVE, plus a "LIVE PREVIEW ON" switch. Seen in screenshot.

### 4.4 Secondary layer

- I found no SteelSeries documentation of a hold layer for mice. Unverified.
- SteelSeries keyboards have one: Tom's Hardware names the "SS key" as SteelSeries' equivalent of HyperShift. Source: https://www.tomshardware.com/opinion/gaming-peripheral-apps-ranked-from-worst-to-worst
- SteelSeries' controller help says remaps have "primary and shift layers" visible in GG Engine. Source: https://support.steelseries.com/hc/en-us/articles/48459302766861-How-do-I-remap-buttons-on-my-Aeon-Pro-controller (search summary only).

### 4.5 Profiles and per-app switching

- Engine calls profiles "configurations". The device window has a CONFIGURATIONS list on the left, with the active one highlighted and a game-linked one shown with the game's icon. Seen in screenshot.
- The bottom bar has "+ NEW" and "CONFIGS" buttons. Seen in screenshot.
- Games are linked in the Library tab: "Once you've assigned a profile to a game in the Library, QuickSet watches for that game's .exe to launch". Source: https://support.steelseries.com/hc/en-us/articles/40968043630477-What-are-QuickSet-and-Library-Apps-in-SteelSeries-GG
- When the game closes, gear goes "back to your default setup automatically". Source: same.
- A QuickSet profile spans keyboard, mouse and headset together. Source: same.
- The home page marks the current QuickSet profile "LIVE". Seen in the article's screenshot.

### 4.6 Onboard memory vs software mode

- On Aerox mice, onboard memory "will save the last active profile in Engine". Source: https://support.steelseries.com/hc/en-us/articles/15250138269837-Aerox-Mice-Onboard-Memory
- Only basic bindings, CPI, polling rate and lighting-off are saved; macros, acceleration and lighting colours are not, "as these are all software driven". Source: same.
- There is no explicit "write to mouse" control in that article; saving is implicit. Source: same.
- SteelSeries explains onboard memory per model in separate help articles (Prime, Rival 3 Gen 2, Rival 5). Source: https://support.steelseries.com/hc/en-us/articles/4423306466061-What-features-save-onto-the-Prime-s-onboard-memory (search summary only).
- The Aerox 9 Engine screen carries a note that several settings return to defaults in Bluetooth mode. Seen in screenshot.

### 4.7 Multiple devices

- Devices are listed in Engine's Gear tab and on the GG home page; each opens its own configuration window. Seen in the screenshots above; Gear tab name from the Library article screenshot.

### 4.8 Praise and criticism

- Tom's Hardware's Aerox 9 reviewer: "the SteelSeries GG software is one of the best from the big peripheral manufacturers". Source: https://www.tomshardware.com/peripherals/gaming-mice/steelseries-aerox-9-wireless-review
- The same reviewer set up per-game profiles and mapped macros "with ease". Source: same.
- Tom's Hardware's app round-up: Engine is "a little clunky" and "its focus on details can make it pretty overwhelming". Source: https://www.tomshardware.com/opinion/gaming-peripheral-apps-ranked-from-worst-to-worst
- The same piece objects to GG bundling Sonar and Moments with the mouse app. Source: same.

---

## 5. Corsair iCUE (iCUE 5)

### 5.1 Top-level navigation

- The top bar has Home, Dashboard and Murals. Seen in `icue5-scimitar-device-page-memory-mode-profiles-rail.png` and https://d1q3zw97enxzq2.cloudfront.net/images/game_profile1.width-1000.format-webp.webp
- Home shows a grid of tiles, one per Corsair device, with a profile selector and a "Your Profiles" tray on the left. Seen in the game_profile images from https://www.corsair.com/us/en/explorer/diy-builder/how-tos/how-to-create-an-icue-profile-for-your-favorite-game/
- A device page has a left menu: Lighting Effects, Key Assignments, DPI, Surface Calibration (Scimitar Elite Wireless SE). Seen in `icue5-scimitar-device-page-memory-mode-profiles-rail.png`.
- Device-wide settings (firmware, polling, sleep) are in a separate Settings modal, which states they "are applied automatically and not linked to Profiles". Seen in https://cdn.mos.cms.futurecdn.net/3JDWqbRtmcNX2CaJYCF9qa-1200-80.png from https://www.tomshardware.com/peripherals/gaming-mice/corsair-scimitar-elite-se-wireless-review
- Remapping is two levels deep: Home, device, Key Assignments. Source: https://www.corsair.com/us/en/explorer/gamer/mice/assigning-mouse-buttons-with-icue/

### 5.2 How the mouse is shown

- The device page shows a product render. Seen in screenshots.
- Alternate views (including the 12-button side) are small thumbnails on the right edge. Seen in `icue5-scimitar-device-page-memory-mode-profiles-rail.png`.
- On Key Assignments, the buttons are also shown as a grid of named tiles (Left Click, Right Click, Middle Click, DPI Toggle, Forward, Back) next to the render. Seen in `icue-key-assignments-assignment-type-panels.png` (Katar Pro Wireless).
- How iCUE 5 lays out the Scimitar's 12 side buttons on Key Assignments: unverified.

### 5.3 Task: change what side button 1 does

- Corsair's steps: select the mouse on Home, click Key Assignments, click "+" under Assignments, choose the type under REMAP, choose the key, then "Click the button on the mouse image". Source: https://www.corsair.com/us/en/explorer/gamer/mice/assigning-mouse-buttons-with-icue/
- So iCUE creates an assignment first and binds it to a button second. Source: same.
- The editor is a row of docked panels along the bottom of the page: an Assignments list with "+" and search, "Assignment Type", "Key", and a detail panel such as "Remap: Keyboard" with Selection and Advanced tabs. Seen in `icue-key-assignments-assignment-type-panels.png`.
- Assignment types are icon tiles in two groups: REMAP (Keystroke, Long Keys, Mouse, Keyboard) and REGULAR (Text, Media, Launch App, Disable, Profile Switch, Macro). Seen in the same screenshot.
- The keyboard remap shows a full on-screen keyboard to click the target key. Seen in the same screenshot.

### 5.4 Secondary layer

- I found no Corsair documentation of a HyperShift-style hold layer for mice. Unverified.

### 5.5 Profiles and per-app switching

- iCUE profiles span all Corsair devices at once (lighting, key remaps, DPI, audio, fans). Source: https://www.corsair.com/us/en/explorer/diy-builder/how-tos/how-to-create-an-icue-profile-for-your-favorite-game/
- Profiles live in a tray on the left of Home; "+" opens a "Create New Profile" dialog. Same source; seen in its screenshots.
- The dialog has Profile Name, Profile Icon, Background Image or Video, and "Linked Apps" with "Add App". Seen in https://d1q3zw97enxzq2.cloudfront.net/images/game_profile3.width-1000.format-webp.webp
- A linked profile activates when the program "is brought to the foreground". Source: same how-to.
- The active profile is shown top left of Home with its icon and name (for example "MAIN"). Seen in the game_profile1 image.
- On device pages, profiles are a vertical rail of profile icons on the far left, with the active one highlighted. Seen in `icue5-scimitar-device-page-memory-mode-profiles-rail.png`.

### 5.6 Onboard memory vs software mode

- iCUE calls it "Device Memory Mode": a toggle directly under the device name on the device page. Seen in screenshot; Source: https://www.corsair.com/explorer/gamer/accessories/how-to-set-up-device-memory-mode-lighting-and-key-assignments-icue-v514-newer/
- Corsair's explanation: "all software settings are ignored", and the device runs with the settings it uses without iCUE. Source: same.
- When the mode is on, a row of memory card icons (one per onboard slot) appears under the switch, and icons appear beside each menu category. Source: same.
- Lighting and key assignment options are "more limited compared to using software profiles". Source: same.
- Unsaved onboard changes show a save icon on the slot, and leaving prompts you to save. Source: same.
- Devices in this mode show a memory card icon on the iCUE home page. Source: same.
- Tom's Hardware: after setup you "can save your changes to the hardware (three profiles) and uninstall iCUE". Source: https://www.tomshardware.com/peripherals/gaming-mice/corsair-scimitar-elite-se-wireless-review

### 5.7 Multiple devices

- Home is a grid of device tiles; clicking one opens its page. Seen in the game_profile images.
- On a device page, a strip across the top shows thumbnails of the device and its related hardware (mouse, wireless receiver) to switch between. Seen in `icue5-scimitar-device-page-memory-mode-profiles-rail.png`.

### 5.8 Praise and criticism

- Tom's Hardware (Scimitar Elite SE): "Corsair iCUE may now be my least-favorite peripheral software", mainly for slow, restart-heavy firmware updates. Source: https://www.tomshardware.com/peripherals/gaming-mice/corsair-scimitar-elite-se-wireless-review
- Tom's Hardware app round-up: iCUE is large (3.54 GB reported) and resource-heavy. Source: https://www.tomshardware.com/opinion/gaming-peripheral-apps-ranked-from-worst-to-worst
- Tom's Guide calls it "Corsair's fantastic iCUE software". Source: https://www.tomsguide.com/computing/peripherals/logitech-mx-master-3s-review
- TechPowerUp's Scimitar Elite Wireless review praises it, saying iCUE "no longer is as resource-heavy as it used to be". Source: https://techpowerup.com/review/corsair-scimitar-elite-wireless/7.html (search summary only; site refused fetching).

---

## 6. Short notes: ASUS Armoury Crate and Turtle Beach Swarm II

- Not researched in depth.
- Tom's Hardware calls Armoury Crate's interface "confusing (and full of unnecessary movable tiles) and laggy". Source: https://www.tomshardware.com/opinion/gaming-peripheral-apps-ranked-from-worst-to-worst
- The same piece says ROCCAT's Swarm was "trying way too hard to look cool" and "packed with features nobody has ever needed". Source: same.

---

## 7. Images saved

All in `~/.review-loop/gillete-ui/research/img/vendor/`.

| File | Shows | Source |
|---|---|---|
| `synapse4-naga-v3pro-customize-remap-list-and-action-editor.png` | Synapse 4 Customize: render with callouts, side-plate thumbnails, Standard/Hypershift toggle, numbered button list, floating action editor with icon rail | [V3 guide] PDF p. 21, extracted from `docs/NAGAV3PRO-00000231-en.pdf` |
| `synapse3-naga-v2-customize-sidebar-12-button-module.jpg` | Synapse 3 Customize with sidebar grouped FRONT VIEW / 12 BUTTON MODULE | [V2 guide] PDF p. 19, from `docs/NAGAV2HYPERSPEED-00000180-en.pdf` |
| `synapse3-naga-v2-action-category-list.jpg` | Synapse 3 action editor: labelled category list plus detail column, CANCEL/SAVE | [V2 guide] PDF p. 19 |
| `synapse3-profiles-tab-linked-games.jpg` | Synapse 3 Profiles tab: device, profiles, linked games | [V2 guide] PDF p. 27 |
| `ghub-assignments-panel-keys-tab-gshift-toggle.jpg` | G HUB Assignments: command library tabs, render hotspots with callouts, drag to bind, DEFAULT/G-SHIFT toggle | https://cx-assets.logi.com/CC%20Graphics/GHUB/Assign_4.jpg (from https://support.logi.com/hc/en-us/articles/360023204494) |
| `logitech-lgs-g600-side-plate-gshift-callouts.jpg` | Legacy LGS: G600 12-button side plate with per-key label boxes, G-Shift layer in green, mode wheel | https://secure.logitech.com/assets/44965/13/g600-mmo-gaming-mouse.jpg (from https://support.logi.com/hc/en-ca/articles/360023248894) |
| `logi-options-plus-app-strip-and-button-hotspots.jpg` | Options+: per-app icon strip with "+", render with hotspots and label cards | https://resource.logitech.com/w_928,h_1238,ar_3:4,c_fill,q_auto,f_auto,dpr_1.0/d_transparent.gif/content/dam/logitech/en/software/logi-options-plus/2025/options-plus-highlight-app-specific-customization.jpg (from https://www.logitech.com/en-us/software/logi-options-plus.html) |
| `steelseries-engine-aerox9-side-button-grid-and-actions-list.jpg` | Engine for Aerox 9: S1-S12 tile grid, callouts, ACTIONS list, CONFIGURATIONS list, REVERT/SAVE | https://cdn.mos.cms.futurecdn.net/A4CEAEzoEVvEY2sQNa36Q5.jpg (from https://www.tomshardware.com/peripherals/gaming-mice/steelseries-aerox-9-wireless-review) |
| `icue5-scimitar-device-page-memory-mode-profiles-rail.png` | iCUE 5 Scimitar device page: Device Memory Mode toggle, profile rail, side-view thumbnails, device strip | https://cdn.mos.cms.futurecdn.net/RTgDHFe6dLWHmd7cdnoCna-1200-80.png (from https://www.tomshardware.com/peripherals/gaming-mice/corsair-scimitar-elite-se-wireless-review) |
| `icue-key-assignments-assignment-type-panels.png` | iCUE Key Assignments: button tiles, bottom panels (Assignments, Assignment Type, Key, Remap: Keyboard) | https://d1q3zw97enxzq2.cloudfront.net/images/icue_4_-_assign_key_to_mouse_but.width-1000.format-webp.webp (from https://www.corsair.com/us/en/explorer/gamer/mice/assigning-mouse-buttons-with-icue/), converted from WebP to PNG |

---

## 8. Patterns across vendors

### What most of them do the same way

- **Device first, then feature.** All five open on a list or grid of connected devices (Synapse adds a tab per device). Button remapping is two levels down in every app: device, then a buttons/assignments section. Sources: sections 1.1, 2.1, 3.1, 4.1, 5.1.
- **A product render is the main way to pick a button.** All five draw the real mouse as a product render. None uses an abstract line drawing for the main view. Sources: 1.2, 2.2, 3.2, 4.2, 5.2.
- **Labels sit outside the mouse on callout lines.** Synapse, G HUB, Options+ and Engine put each button's current action in a text label joined to a hotspot dot by a thin line. Labels show the *current action*, not a button number. Sources: 1.2, 2.2, 3.2, 4.2.
- **A list of every button backs up the picture.** Synapse (Remap Menu / Sidebar), Engine (ACTIONS list) and iCUE (button tiles) all show a full list of buttons with current bindings next to the render. G HUB and Options+ rely on the render alone. Sources: 1.2, 4.2, 5.2.
- **Other views are thumbnails.** Synapse and iCUE switch between top view and side views with a row or column of small thumbnails. G HUB uses left/right arrows. Sources: 1.2, 2.2, 5.2.
- **The editor stays on the same page.** No vendor opens a new page or a blocking modal to edit a button. Synapse 4 uses a floating panel next to the list, Synapse 3 and G HUB a docked left panel, iCUE docked panels along the bottom, G HUB a small popover for reset/disable. Sources: 1.3, 2.3, 5.3.
- **Action types are grouped into roughly 6 to 14 categories.** Every app groups them: Synapse 14 categories, G HUB 5 tabs, iCUE 10 tiles in REMAP and REGULAR, Options+ about 6 per a third-party guide. Each app has "Default" or "Use default" and "Disable" as choices. Sources: 1.3, 2.3, 3.3, 5.3.
- **The second layer is a toggle on the same screen.** Synapse ("Standard / Hypershift") and G HUB ("DEFAULT / G-SHIFT") put a two-state switch directly under the mouse render, and the same render and labels then show the other layer. Making a button the shift key is an ordinary action in the action list. Sources: 1.4, 2.4.
- **Per-app switching links a profile to an executable.** Synapse, G HUB, Engine and iCUE all link profiles to executables and switch automatically on launch or focus. Each has a default or desktop profile it falls back to. Sources: 1.5, 2.5, 4.5, 5.5.
- **The active profile is named at the top.** Synapse, G HUB and iCUE show the active profile's name in a dropdown or selector at the top of the window. Engine marks it "LIVE". Sources: 1.5, 2.5, 4.5, 5.5.
- **Onboard memory is presented as a separate mode with fewer features.** G HUB ("ON-BOARD MEMORY MODE") and iCUE ("Device Memory Mode") use a per-device toggle plus numbered slots. Both say software-only features (macros, rich lighting) do not carry over. SteelSeries says the same in help text. Sources: 2.6, 4.6, 5.6.

### Where they differ

- **Button-first vs library-first.** Synapse, Engine and Options+ are button-first: click the button, then choose its action. G HUB is library-first: drag a command from a list onto the mouse. iCUE is assignment-first: create an assignment, then click the button it applies to. Sources: 1.3, 2.3, 3.3, 4.3, 5.3.
- **How a dense 12-button side plate is shown.**
  - Synapse 3 gives the side plate its own group in the button list ("12 BUTTON MODULE") and its own view thumbnail.
  - Synapse 4 has one thumbnail per swappable side plate.
  - SteelSeries does not draw the side buttons on the render at all; it shows a 3 x 4 grid of S1-S12 tiles beside it.
  - Legacy Logitech LGS drew the G600 side plate as a large side render with numbered keys and a label box on each.
  - Sources: 1.2, 2.2, 4.2.
- **Where profiles live.** Razer profiles are per device and linked to games on a separate LINKED GAMES tab. G HUB profiles are per game, across devices. iCUE profiles are global across all Corsair hardware. SteelSeries QuickSet spans keyboard, mouse and headset. Options+ has no profiles, only per-app overrides in an icon strip on the device page. Sources: 1.5, 2.5, 3.5, 4.5, 5.5.
- **Save model.** Synapse saves device-tab changes automatically, with a per-assignment CANCEL/SAVE in the editor. G HUB applies a drop immediately. SteelSeries Engine has a global REVERT/SAVE bar with "LIVE PREVIEW". iCUE device memory mode shows an unsaved icon and prompts on exit. Sources: 1.1, 1.3, 2.3, 4.3, 5.6.
- **How visible onboard memory is.** G HUB and iCUE give it a named toggle and slot list. Synapse hides it behind a memory card icon, and users report not finding it in Synapse 4. SteelSeries Aerox saves "the last active profile" implicitly with no control. Sources: 1.6, 2.6, 4.6, 5.6.
- **Action editor labels.** Synapse 3 labels its categories in text. Synapse 4 changed to an icon-only rail. iCUE uses icon tiles with small captions. G HUB uses text tabs. Sources: 1.3, 2.3, 5.3.
- **Second layer on non-Razer, non-Logitech mice.** Not documented for SteelSeries or Corsair mice in the sources I could read. Unverified.

### Most repeated criticism in reviews

- The main complaints in the reviews are size, background processes, update prompts, crashes and account requirements. A few are about layout: G HUB's long command lists, Engine being "overwhelming", Armoury Crate's "movable tiles". Source: https://www.tomshardware.com/opinion/gaming-peripheral-apps-ranked-from-worst-to-worst
- G HUB's G-Shift editing leaves the device in G-Shift mode while you edit, which can strand the user without a primary click. Source: same.
