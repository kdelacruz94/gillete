# User sentiment: mouse configuration software (for the Gillete UI redesign)

Researched 2026-11-29. Scope: what real users and hands-on reviewers find confusing or easy in Razer Synapse 3/4, Logitech G HUB, Logi Options+, SteelSeries GG, Corsair iCUE and X-Mouse Button Control; how MMO players set up a 12-button side plate; and the UX guidance that applies.

## Method and limits

- Reddit could not be used at all. reddit.com and old.reddit.com refused automated fetching, a redlib mirror returned only a placeholder page, and the web search tool rejects reddit.com as a domain filter. No claim below rests on Reddit.
- RTINGS and TechPowerUp served a bot check or an empty shell, so their software sections were not read. Any TechPowerUp line below comes from a search snippet and is marked.
- Corsair's forum returned 403 to every fetch, so iCUE forum evidence is search-snippet only and is marked.
- The Apple HIG page is rendered by JavaScript and returned no body text, so Apple HIG is not cited.
- Forum quotes from Razer Insider, Blizzard forums, Steam, Square Enix and Tom's Hardware forums were extracted from the live pages. Seven of them were spot-checked by downloading the raw page and matching the exact string, and all seven matched.
- The Tom's Hardware article quotes (Purewal, 2025) were read from the raw downloaded page text, not from a summary.
- "Snippet only" means the text came from a search-engine summary of the page, not from reading the page. Treat those as unverified.
- "Independent sources" means different threads, sites or authors. Several posters in one thread count as one source.

## Recurring user pain points

### 1. Automatic per-game or per-window profile switching fails, or the user cannot tell why

Evidence count: 6 independent sources across 4 vendors (Razer, Logitech G HUB, Logi Options+, Corsair), plus 1 snippet-only source for SteelSeries.

- A Razer Insider thread (Feb to Mar 2026) has many posters reporting that Synapse 4 stops switching profiles for some apps. https://insider.razer.com/razer-synapse-4-55/razer-synapse-not-switching-profiles-for-some-major-apps-86147
- One poster in that thread wrote: "Synapse 4 failed to recognize: VSCode, mstsc.exe (windows rdp client), firefox." (hanepudding, Feb 5, 2026). Same URL.
- Another poster wrote that it "sometimes works, sometimes stops working" (erikpienk, Feb 11, 2026). Same URL.
- A poster relayed Razer support's answer: "With Synapse 4, profile switching was redesigned to work specifically with recognized games." (OrigSleuth, Mar 4, 2026). Same URL. Exact string spot-checked.
- A poster relayed a later Razer answer: "we do not have an immediate workaround beyond manual profile switching." (OrigSleuth, Mar 8, 2026). Same URL.
- A separate Razer Insider user (June 29, 2026) said the window-based switching from Synapse 2 is gone: "It is getting old having to manually switch back & forth, every few minutes". https://insider.razer.com/razer-synapse-4-55/synapse-2-vs-4-missing-feature-89714
- Razer Insider has many older threads with the same complaint in Synapse 3, for example "synapse 3 does not switch profiles on game change". https://insider.razer.com/razer-support-45/synapse-3-does-not-switch-profiles-on-game-change-10479
- A G HUB user on the Tom's Hardware forum (Apr 20, 2020) wrote: "I launch my game and back to the Desktop default (single cursor speed) it goes." https://forums.tomshardware.com/threads/g-hub.3596076
- The same user wrote: "I had to set the game as a persistent profile to get my settings to work in-game." Same URL.
- Logitech's own support page shows why that workaround confuses: a persistent profile makes the software "no longer detect the application that is running and only use the Persistent profile." https://support.logi.com/hc/en-ca/articles/360023235694-Setting-up-default-and-persistent-profiles
- A Logi Options+ user reported that pointer speed changes applied only "while the Logi Options+ app is open AND the ACTIVE window." Snippet only; the UserVoice page now returns 410 Gone. https://logitech.uservoice.com/forums/925117-logi-options/suggestions/46441207-mouse-acts-completely-differently-pointer-speed-i
- A Corsair forum thread is titled "iCUE not changing profiles with what you click on or game". Title and snippet only; the page returned 403. https://forum.corsair.com/forums/topic/143790-icue-not-changing-profiles-with-what-you-click-on-or-game/
- A SteelSeries gamesense-sdk GitHub issue reports profile switching breaking on a Rival 710 mouse. Snippet only. https://www.github.com/SteelSeries/gamesense-sdk/issues/122
- Design implication (my inference): show which rule matched and why, and let the user test a rule against the current window, because users repeatedly cannot tell whether switching failed or was never configured.

### 2. Onboard memory versus software profiles is confusing, and what the mouse actually stores is not obvious

Evidence count: 7 independent sources across Razer and Logitech.

- Tom's Hardware (Sarah Jacobsson Purewal, June 20, 2025) says G HUB onboard memory "only works if you turn the onboard memory on in G Hub" and then quit G HUB while it is on. https://www.tomshardware.com/peripherals/gaming-peripheral-apps-ranked-from-worst-to-worst
- The same article says that turning onboard memory off to edit settings means "G Hub immediately overwrites your saved profile with the original, default profile". Same URL.
- The same article says the hardware is dependent on G HUB with "no warning", and that when G HUB quit, a keyboard's function row had no bindings at all. Same URL.
- On a Steam forum thread about a G502, one user advised "Make sure you are changing and saving settings to the device ROM not the local PC profile", and the original poster replied "how do I do that?" https://steamcommunity.com/discussions/forum/11/4298194337941583566
- The same Steam poster said shift assignments "will not be stored in the onboard memory". Same URL.
- A G502 Hero owner on the Tom's Hardware forum (Feb 15, 2020) said "the macro key just wouldn't do anything after switching to On-Board memory mode." https://forums.tomshardware.com/threads/macros-are-not-saving-to-on-board-memory-on-g502-hero-wired.3573885
- Logitech's support page confirms a capability gap: "Only No Repeat macros with text content and modifier are supported in On Board Memory." https://support.logi.com/hc/da/articles/22102343233943-Some-macros-do-not-work-when-in-Onboard-Memory-mode
- The same page lists "Repeat While Holding", "Toggle" and "Sequence" as macro types that do not work onboard. Same URL.
- A G502 X Plus owner (Apr 22, 2024) said the mouse switched onboard profiles by itself: "G-HUB is not running, so I don't see how it could switch to a third profile". https://forums.tomshardware.com/threads/logitech-g502-x-plus-on-board-profile-switching-issue.3842919
- A Naga V2 Pro owner (Aug 19, 2023) said of macros: "It works fine if Synapse is open, but immediately stops working as soon as the app is closed." https://insider.razer.com/razer-support-45/naga-v2-pro-macros-not-saving-to-onboard-profiles-49897
- Another poster in that thread (Jun 10, 2024) wrote: "I want to use this mouse on my real gaming setup without the synapse installed." Same URL.
- A Razer Insider poster (Jan 15, 2026) said "the memory only seems to work with computers that have the razer software installed". https://insider.razer.com/general-discussion-6/is-there-a-way-to-use-onboard-memory-without-synapse-85625?postid=276462
- A reply in that thread explained a hidden rule: "mice that have LESS than 4 onboard profile memory can store single keybinds for each key." Same URL.
- The same reply added: "Mouse which have 4 or more onboard profile memory can store macros". Same URL.
- Design implication (my inference): mark per binding whether it will survive on the mouse without the app, before the user saves, rather than failing silently later.

### 3. Users cannot tell which profile is really active

Evidence count: 3 independent sources, plus 1 snippet-only source.

- A Synapse 4 user wrote: "it still SAYS it's using my custom profile, but it simply isn't". Exact string spot-checked. https://insider.razer.com/razer-synapse-4-55/synapse-4-is-awful-and-it-makes-me-want-to-completely-leave-the-razer-ecosystem-82676
- Another poster in that thread reported "Profiles either vanishing or being completely different". Same URL.
- The Synapse 2 to 4 thread misses an on-screen notice that "displayed in green text in the lower right corner of your primary monitor" when the profile switched. https://insider.razer.com/razer-synapse-4-55/synapse-2-vs-4-missing-feature-89714
- The G502 X Plus onboard thread above shows a user unable to tell why the active onboard profile changed. https://forums.tomshardware.com/threads/logitech-g502-x-plus-on-board-profile-switching-issue.3842919
- A third-party G HUB guide says clicking away from G HUB "will automatically re-enable your desktop profile", and tells users to check the "Active Profile" label at the top. Snippet only. https://mundobytes.com/en/Logitech-G-Hub-Advanced-Profiles--Calibration--and-Troubleshooting/

### 4. The shift layer (HyperShift, G-Shift) causes mode errors in the editor and unclear state in use

Evidence count: 3 independent sources show real confusion; several more are bug reports that make layer state hard to trust. This is the thinnest of the "recurring" patterns.

- Tom's Hardware (Purewal, 2025) says "you can only program a mouse’s G-Shift while in G-Shift mode". https://www.tomshardware.com/peripherals/gaming-peripheral-apps-ranked-from-worst-to-worst
- The same article says: "If you unbind primary click in G-Shift you will no longer be able to click anything, because you’re stuck in G-Shift mode." Same URL.
- The same article says "This has been an issue for years". Same URL.
- A Synapse 4 user wrote: "randomly Synapse4 will activate it even when I don’t have hypershift activated." https://insider.razer.com/razer-support-45/razer-synapse-4-vs-3-can-t-we-have-best-of-both-worlds-74104
- The same user wrote: "I can’t seem to be able to set Synapse4 to open with hypershift." Same URL.
- A Razer Insider user asked for more than one HyperShift layer and asked "why Hypershift was limited to a single layer in the first place." (Jul 29, 2026). https://insider.razer.com/mice-and-surfaces-9/more-hypershift-on-naga-mouse-90358
- That user wants each extra layer key to "work like the real Shift or Alt keys on a keyboard". Same URL.
- A Razer Insider thread is titled "hypershift still broken in synapse 4". Title and snippet only. https://insider.razer.com/razer-synapse-4-55/hypershift-still-broken-in-synapse-4-83963
- A G502 owner on Steam said shift-layer bindings did not save to onboard memory. https://steamcommunity.com/discussions/forum/11/4298194337941583566
- Design implication (my inference): the editor's "which layer am I editing" state is a system-held mode and needs strong, redundant indicators; it must never change what the user's real mouse does while editing.

### 5. Side buttons and keyboard modifiers do not combine the way players expect

Evidence count: 4 independent sources (WoW forums and the FFXIV forum).

- A WoW forum poster explained that the Naga defaults to numpad output, and that "Shift and the numberpad is also a bad idea, since this temporarily toggles the Numlock status for that key." (Thalyn). https://us.forums.blizzard.com/en/wow/t/for-those-having-issues-with-reprogrammable-mice/334633
- The same poster said "[Shift]+Num5 won't respond at all" with Num Lock on. Same URL.
- Another WoW poster said "those 12 button mouse use the num pad keys by default so they are unique binds than the keyboard defualt." (Tralfamadore). https://us.forums.blizzard.com/en/wow/t/razer-naga-keyboard-question/427105
- A macOS player (Aug 19, 2024) said that with Shift, Control or Option held, the Naga "uses that button without the modifier." https://us.forums.blizzard.com/en/wow/t/cannot-use-razer-naga-12-button-with-modifier-keys-for-hotbar-on-macos/1922467
- An FFXIV player wrote "Ive found it impossible to add the ctrl (or alt) modifier" and ended up "limited to one 12 key Hotbar". https://forum.square-enix.com/ffxiv/threads/402052-Razer-Naga-Modifiers-(mac)
- The suggested fix in that thread was "Try Swaping your naga over to numbers(1,2,3 etc) over the num pad numbers." Same URL.
- Unverified: whether the current Naga V2/V3 factory default is numpad or number row. Forum posters disagree and Razer's documentation was not checked for this.
- Design implication (my inference): show the key each button sends, in plain words, and warn when an output (numpad) will not combine with Shift.

### 6. Clutter and overlong option lists

Evidence count: 4 independent sources (one Tom's Hardware article covers three apps and counts once).

- On Razer Insider, a user said the Synapse 4 beta "looks old and full of useless overcomplicated graphic elements". https://insider.razer.com/the-new-razer-synapse-razer-chroma-app-open-beta-53/the-new-user-interface-is-awful-52985
- The same poster said "The layout of the menus and buttons seems random". Same URL. Exact string spot-checked.
- Another reply said "having tabs for each device is kind of weird and feels very unorganized". Same URL.
- Another reply said of the Linked Games page "a simple list would be way better". Same URL. Exact string spot-checked.
- Tom's Hardware says G HUB makes you "scroll through several long lists of keys, actions, commands, system...commands, and approximately 3000 other options you didn’t know you never wanted to see". https://www.tomshardware.com/peripherals/gaming-peripheral-apps-ranked-from-worst-to-worst
- The same article says iCUE lighting works only if you can avoid "getting overwhelmed by the various lighting profiles, colors, animations, and effects". Same URL.
- The same article says SteelSeries Engine's "focus on details can make it pretty overwhelming for anyone who doesn’t want to spend a lot of time getting to know it." Same URL.
- A Synapse 4 user wrote "how about you stop adding features and ideas, and FIX what you have going on." https://insider.razer.com/razer-synapse-4-55/synapse-4-is-awful-and-it-makes-me-want-to-completely-leave-the-razer-ecosystem-82676
- A TechPowerUp review says the SteelSeries GG home section "appears to have become more of a store front page than anything else". Snippet only. https://techpowerup.com/review/steelseries-arctis-nova-pro-wireless/5.html

### 7. Settings are hard to find, or moved or vanished between versions

Evidence count: 4 independent sources.

- Tom's Hardware says G HUB has "taken all of the settings you once knew how to change and turned them into something unnecessarily convoluted and zero percent intuitive." https://www.tomshardware.com/peripherals/gaming-peripheral-apps-ranked-from-worst-to-worst
- The same article says G HUB has a "slick, deceptively straightforward-looking interface". Same URL.
- A G HUB user wrote "The interface is clumsy and the whole thing isn't very intuitive for the average user." (Apr 20, 2020). https://forums.tomshardware.com/threads/g-hub.3596076
- A Synapse 4 user looking for window-based switching wrote "using 4, there doesn't seem to be any such functionality or any setting to do that". https://insider.razer.com/razer-synapse-4-55/synapse-2-vs-4-missing-feature-89714
- A Synapse 4 user said "Razer don't explain what game manager does". https://insider.razer.com/razer-synapse-4-55/synapse-4-is-awful-and-it-makes-me-want-to-completely-leave-the-razer-ecosystem-82676
- Razer Insider users report a missing auto-update toggle in Synapse 4 settings. Snippet only. https://insider.razer.com/razer-synapse-4-55/how-do-you-turn-off-auto-upddate-for-synapse-4-71269

### 8. Macro editors are slow to edit

Evidence count: 3 independent sources, two of them snippet only. G HUB macro editor complaints were searched for and not found.

- A Synapse user (May 2, 2026) asked "Is it not possible to edit multiple delays at one time in the macro module?" https://insider.razer.com/razer-support-45/changing-multiple-delays-in-macro-88342
- The same user asked "Why can't you paste numbers?" Same URL.
- A second user in that thread (Aug 3, 2026) said the change made editing "so slow and clunky". Same URL.
- A Synapse 4 thread reports a forced gap between macro actions "even when the macro itself is set to 0 ms delay". Snippet only. https://insider.razer.com/razer-synapse-4-55/synapse-4-forces-minimum-macro-delay-needs-fix-86477
- A Corsair forum post says the iCUE macro recorder "only records the Left, Middle, and Right click from a mouse, but not Forward and Backward clicks". Snippet only, and the exact thread was not confirmed. https://forum.corsair.com/v3/member.php?u=210100
- A Corsair forum thread is titled "I find macro recording as it is to be tedious". Title only. https://forum.corsair.com/forums/topic/179733-i-find-macro-recording-as-it-is-to-be-tedious/
- A Vortez review of SteelSeries mice says "more complex keystroke combinations are not especially well handled" in Engine. Snippet only. https://www.vortez.net/articles_pages/steelseries_prime_amp_prime_review,5.html

## What users praise

Praise is much thinner than complaint in every source. Treat each item as a single data point unless a count is given.

- A Synapse 2 feature users still miss: a green on-screen notice when the profile switched (June 29, 2026). https://insider.razer.com/razer-synapse-4-55/synapse-2-vs-4-missing-feature-89714
- That same user praised that "Synapse would recognise that you clicked over to a different program". Same URL.
- One Synapse user called "the new UI and new device features" of Synapse 4 "incredible". https://insider.razer.com/razer-support-45/razer-synapse-4-vs-3-can-t-we-have-best-of-both-worlds-74104
- Tom's Hardware's Naga V2 Pro review (Dec 14, 2022) describes Synapse's main screen as "a top-down mouse view, as well as side views for each of the three side plates". https://www.tomshardware.com/reviews/razer-naga-v2-pro
- The same review notes "you do not need to have a specific side plate attached to program its buttons". Same URL.
- Tom's Hardware concedes that "At a glance, G Hub actually looks pretty good." https://www.tomshardware.com/peripherals/gaming-peripheral-apps-ranked-from-worst-to-worst
- Logitech's support doc describes G HUB drag and drop where "the G-key area will become highlighted" as you drag a command onto it. This is vendor documentation, not user praise. https://support.logi.com/hc/en-us/articles/4412850686231
- PC Gamer's G HUB launch coverage praised being able to "drag and drop and easily tweak macro components after recording". Snippet only, press not users. https://pcgamer.com/logitech-replaces-its-old-gaming-software-with-the-snazzy-new-g-hub
- A third-party guide says G HUB shows G-Shift binds in yellow and standard binds in white. Snippet only, unverified. https://windowsdigitals.com/?p=23487
- Download-site reviews praise X-Mouse Button Control because profiles switch automatically when the pointer moves into the target window. Snippet only, reviewers not forum users. https://www.softpedia.com/reviews/windows/X-Mouse-Button-Control-Review-347480.shtml
- Reviews also note X-Mouse lists running applications when you add a profile. Snippet only. https://www.filehorse.com/download-x-mouse-button-control/
- Reviews note X-Mouse supports several layers per profile, switchable by a mouse button. Sources disagree on 5 versus 10 layers. Snippet only. https://en.softonic.com/articles/x-mouse-button-control-review
- The same reviews call the X-Mouse interface dated: Softpedia says "looks are far from being impressive". Snippet only. https://www.softpedia.com/reviews/windows/X-Mouse-Button-Control-Review-347480.shtml
- TechPowerUp's Naga V2 Pro review says five onboard profiles that can be "cycled anytime at the press of a button" make Synapse "even less of a necessity". Snippet only. https://techpowerup.com/review/razer-naga-v2-pro/6.html
- A Linux Mint community listing says Piper "is not impressive, but it does offer all the necessary controls". Snippet only. https://community.linuxmint.com/software/view/org.freedesktop.Piper

## How MMO players use a 12-button plate

All player evidence below is from WoW and FFXIV forums. It is self-reported and comes from a small number of threads.

### Layers come mostly from keyboard modifiers held in game, not from the mouse software's shift layer

- One player uses "modifiers for all 12 with ctrl and alt. For a total of 36." (Ricalloo). https://us.forums.blizzard.com/en/wow/t/does-anyone-else-use-a-12-button-mouse/1099735
- Another player wrote "I use unmodified, shift, and control for all 12 buttons." (Loolie). https://us.forums.blizzard.com/en/wow/t/i-play-with-mmo-gaming-mouse/1949634
- Another uses three 12-button bars, where "the other two have SHIFT and CTRL modifiers to activate." (Minaverus). https://us.forums.blizzard.com/en/wow/t/keybinds-tips-with-12-mouse-buttons/719341
- Another described "One bar for the numbers, one bar for shift, one bar for ctrl." (qaccy). https://us.forums.blizzard.com/en/wow/t/i-play-with-mmo-gaming-mouse/1949634
- One player avoids Shift because it is hard to reach: "I stick to ctrl+1-12". (Nevermiss). Same URL.
- One player reserves modifiers for spells "that are channeled or that i want to avoid accidental fat-finger activating." (Chutzpah). https://us.forums.blizzard.com/en/wow/t/keybinds-tips-with-12-mouse-buttons/719341
- One player puts cooldowns, self-heals and damage reduction on the Shift and Ctrl layers and the rotation on plain buttons (Minaverus). Same URL.
- In the threads read, no player described using HyperShift for these layers. That absence is my observation from 6 threads, not a measured finding.
- Razer's own blog describes the intended HyperShift use as rotation on the base layer with "everything situational is one hold away". Vendor marketing, snippet only. https://www.razer.com/blog/razer-naga-v3-pro-x-guild-wars-2-built-for-the-way-you-play

### Players use both numbers and positions

- The 12-button plate has printed numbers: Tom's Hardware describes "numbered buttons with RGB". https://www.tomshardware.com/reviews/razer-naga-v2-pro
- One player plans by number: "I shoot for primary abilities 1-6, lesser used abilities 7-9, CDs 10-11 and a movement ability in 12." (Goobster). https://us.forums.blizzard.com/en/wow/t/keybinds-tips-with-12-mouse-buttons/719341
- The same player advises "Set your bars up to reflect your mouse: 3 by 4 layout." Same URL. Exact string spot-checked.
- One player groups by grid column number: "1 4 7 = Defensive Power ups", "2 5 8 = Offensive Power ups". (Phane). https://us.forums.blizzard.com/en/wow/t/how-do-you-use-your-keybinds/403257
- One player uses a home button and places common spells "radiating away from the 7 button." (Chutzpah). https://us.forums.blizzard.com/en/wow/t/keybinds-tips-with-12-mouse-buttons/719341
- One player binds "depending on how easy it is for my thumb to reach them." (riley). https://us.forums.blizzard.com/en/wow/t/i-play-with-mmo-gaming-mouse/1949634
- One player advises to "think about the resting state of the hand and what is comfortable." (Haavi). https://us.forums.blizzard.com/en/wow/t/keybinds-tips-with-12-mouse-buttons/719341
- Several players mirror the plate on screen: "I made 12 slot bars in the exact layout of the mouse side buttons". (dandelousx). Same URL. Exact string spot-checked.
- Another wrote that their bars "match the positions/layout of the buttons on my orbweaver and mouse". (Dylanicus). https://us.forums.blizzard.com/en/wow/t/how-do-you-use-your-keybinds/403257
- An FFXIV player reportedly mirrors the 12 buttons on combat hotbars 1 and 2. Snippet only; not found in the part of the thread that was read. https://forum.square-enix.com/ffxiv/threads/402052-Razer-Naga-Modifiers-(mac)

### What keys the buttons send

- One player binds the buttons to "1 to 0 hyphen and equals on the keyboard." (Minaverus). https://us.forums.blizzard.com/en/wow/t/keybinds-tips-with-12-mouse-buttons/719341
- One player binds them to "f1-12". (Daria). https://us.forums.blizzard.com/en/wow/t/i-play-with-mmo-gaming-mouse/1949634
- One player binds all mouse buttons to numpad keys with Ctrl modifiers (Shad). https://us.forums.blizzard.com/en/wow/t/does-anyone-else-use-a-12-button-mouse/1099735
- One player suggests Home, End, Up and Down as safe alternatives to the numpad (Thalyn). https://us.forums.blizzard.com/en/wow/t/for-those-having-issues-with-reprogrammable-mice/334633

### How players split mouse and keyboard

- One player puts "all abilities on the GCD to your mouse and all abilities off the GCD to your keyboard." (Stromboli). https://us.forums.blizzard.com/en/wow/t/keybinds-tips-with-12-mouse-buttons/719341
- Another uses keyboard 1 to 6 for main attacks and the mouse for "buffs, stuns, taunts, etc." (slimey42). Same URL.
- The thread's original poster struggled: "im having a hard time ordering spells". (Aretos). Same URL.

## UX guidance that applies

### Progressive disclosure

- Nielsen (NN/g, Dec 2006): "Initially, show users only a few of the most important options. Offer a larger set of specialized options upon request." https://www.nngroup.com/articles/progressive-disclosure/
- Same article: "You have to disclose everything that users frequently need up front, so that they have to progress to the secondary display only on rare occasions." Same URL.
- GNOME HIG: "Use progressive disclosure and navigation structures to provide a guided experience." https://developer.gnome.org/hig/principles.html
- GNOME HIG: "Don’t overwhelm people with too many elements at once." Same URL.
- GNOME HIG: "Frequently used actions should be close at hand, with less important actions being further away." Same URL.
- Microsoft Win32 UX guide: if users are not motivated to customize the UI, "display the information without using progressive disclosure." https://learn.microsoft.com/en-us/windows/win32/uxguide/ctrl-progressive-disclosure-controls
- Same guide: "If controls unexpectedly appear and disappear, the resulting UI can feel unstable." Same URL.
- Same guide: advanced, complex or independent-subtask information belongs "in a separate window using command buttons or links instead of using a progressive disclosure control." Same URL.
- Applies to: macro editing, polling, lighting and onboard slot management behind a secondary surface; the 12-button map and active profile up front.

### Recognition over recall

- Budiu (NN/g, Jan 2024): "Recognition is easier than recall because it involves more cues". https://www.nngroup.com/articles/recognition-and-recall/
- Same article: promote recognition "By making information and interface functions visible and easily accessible". Same URL.
- GNOME HIG: "Reduce the amount of information that people need to remember while using your app". https://developer.gnome.org/hig/principles.html
- Applies to: show every button's current action on the plate itself, and show the shifted layer's actions without making the user remember them. Players already do this in game by mirroring the 3 by 4 grid (see the MMO section).

### Direct manipulation with a device picture versus lists

- Sherugar and Budiu (NN/g, Aug 2016) define direct manipulation as acting on displayed objects with immediate results, and say it reduces learning because recognition replaces syntax. https://www.nngroup.com/articles/direct-manipulation/
- Same article, the limit: "you can act only on the small number of objects that can be seen at any given time". Same URL.
- Same article, the cost: "using direct manipulation takes a lot longer than a command-line UI" when the user needs many actions on many objects. Same URL.
- Applies to: a plate picture suits single-button edits; a compact list or table suits bulk edits such as reviewing all 24 base and shifted bindings.
- Malacria, Bailly, Harrison, Cockburn and Gutwin, "Promoting Hotkey Use through Rehearsal with ExposeHK", CHI 2013, pp. 573 to 582, doi:10.1145/2470654.2470735. https://bibtex.github.io/CHI-2013-MalacriaBHCG.html
- ExposeHK overlays all hotkeys on their on-screen controls while a modifier key is held, and participants used more hotkeys with it. Snippet only; the abstract was not fetched. https://core.ac.uk/download/162998396.pdf
- Applies to: while the user holds the real HyperShift button, the plate picture could show the shifted actions in place.

### Mode errors (layers and shift states)

- Laubheimer (NN/g, Apr 2019): "Modes are different interpretations of the user input by the system, depending on the state which is active." https://www.nngroup.com/articles/modes/
- Same article: mode slips occur "when the user is not aware of the currently active mode". Same URL.
- Same article: "we strongly recommend at least two visual indicators" of which mode is active. Same URL.
- Same article: spring-loaded modes, or quasimodes, are "active only while a modifier is engaged." Same URL.
- Same article: "Quasimodes prevent mode slips, but make it less likely that the users will discover the features associated to these modes." Same URL.
- Same article: a feature available in only one mode has much lower discoverability and findability. Same URL.
- Sellen, Kurtenbach and Buxton, "The prevention of mode errors through sensory feedback", Human-Computer Interaction 7(2), 1992, pp. 141 to 164. https://www.microsoft.com/en-us/research/?p=285995
- Their abstract: "kinesthetic was more effective than visual feedback both in terms of reducing errors" and cognitive load. Same URL.
- Their abstract: "user-maintained mode states prevent mode errors more effectively than system-maintained mode states." Same URL.
- Applies to: HyperShift in use is a held quasimode, which this research favors. The editor's "editing the HyperShift layer" toggle is a system-maintained mode, which is exactly where G HUB produced the stuck-in-G-Shift failure in pain point 4.

### Visibility of system status

- Harley (NN/g, June 2018): "systems should always keep users informed about what is going on, through appropriate feedback within reasonable time." https://www.nngroup.com/articles/visibility-system-status/
- GNOME HIG: "If something can be done automatically, do it automatically." https://developer.gnome.org/hig/principles.html
- GNOME HIG: "Allow destructive actions to be undone instead of asking for confirmation." Same URL.
- Applies to: the active profile, the window that triggered it, and whether settings are live on the mouse or only in the app.

### Visual clutter and information density

- Whitenton (NN/g, Dec 2013): "Avoid visual clutter: redundant links, irrelevant images, and meaningless typography flourishes slow users down." https://www.nngroup.com/articles/minimize-cognitive-load/
- Same article: "Offload tasks: Look for anything in your design that requires users to read text, remember information, or make a decision." Same URL.
- Rosenholtz, Li and Nakano, "Measuring visual clutter", Journal of Vision 7(2):17, 2007, doi:10.1167/7.2.17. https://persci.mit.edu/?p=459
- That work found good correlation between search time and measured clutter. Snippet only. https://news.mit.edu/2007/mits-clutter-detector-could-cut-confusion
- A later paper quotes its definition of clutter as "the state in which excess items, or their representation or organization, lead to a degradation of performance at some task". Snippet only. https://pmc.ncbi.nlm.nih.gov/articles/PMC4528410

## Unverified items in one place

- Every line marked "snippet only" above.
- The Naga factory default output (numpad or number row).
- The X-Mouse layer count (5 or 10).
- The Logi Options+ UserVoice quote; the page now returns 410 Gone.
- All iCUE forum evidence (403 on every fetch).
- RTINGS and TechPowerUp software assessments (blocked; not read).
- Any Reddit sentiment (blocked; not read).
