# Operating Gillete

How to install, upgrade, roll back, release and troubleshoot Gillete. The
commands below are single commands that run as written in bash, zsh and fish.
In nushell, prefix external commands with `^` (for example `^cp -a`).

## Where things live

| What | Where |
|---|---|
| Profiles and settings | `~/.config/gillete/profiles.json` (`$XDG_CONFIG_HOME/gillete`) |
| Saved macros | `~/.config/gillete/macros.json` (missing until one is saved) |
| DPI to put back, per-profile tuning, notification and HyperShift switches | `~/.config/gillete/devices.json` (missing until one is set) |
| Recovery journals and save receipts | `~/.local/state/gillete/` (`$XDG_STATE_HOME/gillete`) |
| Start with desktop entry | `~/.config/autostart/org.gillete.Gillete.desktop` |
| Background service | user unit `gillete.service` (`/usr/lib/systemd/user/gillete.service`) |
| Service log | `journalctl --user -u gillete.service` |
| Built releases | `dist/` in the checkout, with `dist/build-manifest.json` |

The editor (`gillete gui`, the launcher or the tray) and the background service
are separate processes. Quitting the editor leaves the service running, and the
service keeps driving the mice. The editor starts the service with
`systemctl --user start gillete.service` when the packaged unit is installed.

Two commands show what is running:

```bash
gillete --version
gillete control status
```

`gillete --version` names the installed build as version, package release and
commit. `gillete control status` prints the service's state as JSON, including
`build`, `pid` and `started_at`, each mouse's `requested`, `active`, `error`
and `retry_in_ms`, and `configuration_error`. With no service running, every
command that needs one says so and names the command that starts it.

## Back up before every upgrade

Back up both folders, into a new folder named after the release you are
replacing (`gillete --version` shows it), for example `0.1.0-4`:

```bash
mkdir -p ~/gillete-backup/0.1.0-4
cp -aL -T ~/.config/gillete ~/gillete-backup/0.1.0-4/config
cp -aL -T ~/.local/state/gillete ~/gillete-backup/0.1.0-4/state
```

`-L` copies the profiles themselves when `profiles.json` is a link into a folder of
dotfiles. `-T` updates a backup that is already there; without it a second copy would
end up inside the first.

Keep the package you are replacing too. `tools/build_arch.py` leaves earlier
packages in `dist/`, and refuses to replace one that has the same release number
but was built from another commit.

## Install a new release

1. Get the new release (`git pull`), then build and check it from a clean checkout.
   The README's [Install](../README.md#install) section has the packages this needs (to make a
   release, see [Make a release](#make-a-release) first):

   ```bash
   python tools/build_arch.py
   python tools/check_package.py
   ```

   The check refuses to run unless `dist/build-manifest.json` was written by a
   build of the current commit with the recipe's version and `pkgrel`, and
   every file in it is the one that was built.
2. Back up (above).
3. Quit the editor: **Quit editor** in the tray menu.
4. Stop the service. Stopping it releases the mice and puts them back in their
   normal mode:

   ```bash
   systemctl --user stop gillete.service
   ```

   If `gillete control status` still answers, the service was started some
   other way. Stop it with `gillete control shutdown`.
5. Install the package the build printed. `VERSION-PKGREL` stands for its release,
   such as `0.1.0-23`:

   ```bash
   sudo pacman -U dist/gillete-VERSION-PKGREL-any.pkg.tar.zst
   ```

6. Start the service and confirm the new build is the one running:

   ```bash
   systemctl --user start gillete.service
   gillete control status
   ```

   `build` must name the new `pkgrel` and commit, and each mouse you use
   should show `"active": true` once it is connected and the desktop is ready.
7. Open the editor again (`gillete gui` or the launcher).

## Roll back

1. Run `gillete recover --list`. If it lists an interrupted save, deal with it
   first (see [Interrupted saves](#interrupted-saves)).
2. Quit the editor (**Quit editor** in the tray menu) and stop the service:

   ```bash
   systemctl --user stop gillete.service
   ```

3. Install the previous package from `dist/` (or the copy you kept). `VERSION-PKGREL`
   stands for its release, such as `0.1.0-22`:

   ```bash
   sudo pacman -U dist/gillete-VERSION-PKGREL-any.pkg.tar.zst
   ```

4. Restore the profiles backed up before the upgrade. A newer release may have
   written settings the older one does not read, and the older one then
   refuses the whole file:

   ```bash
   mv -T ~/.config/gillete ~/.config/gillete.0.1.0-5
   cp -a -T ~/gillete-backup/0.1.0-4/config ~/.config/gillete
   ```

   Name the folder you put aside after the release you are leaving. If `mv` says it
   is not empty, it is left from an earlier roll back: use another name. A
   `profiles.json` that was a link is an ordinary file after this; link it again if
   you want that.

   Restore the state folder the same way only if step 1 listed nothing you
   still need.
5. Start the service and confirm the old build is running:

   ```bash
   systemctl --user start gillete.service
   gillete control status
   ```

## Make a release

The version is written only in `pyproject.toml` and has been 0.1.0 so far; each
release of it raises `pkgrel` in `PKGBUILD`.

1. On a branch: raise `pkgrel`, and in `CHANGELOG.md` turn **Unreleased** into
   the new release with its date. Say what was not tried on real hardware.
2. Open a pull request, wait for CI on both Python versions, and merge it. If the
   unit file or how programs are launched changed, also run the one test CI skips.
   It starts a throwaway user unit, not `gillete.service`:

   ```bash
   env GILLETE_SYSTEMD_TESTS=1 python -m pytest tests/test_systemd_unit.py
   ```

3. From a clean checkout of `main`, build and check:

   ```bash
   python tools/build_arch.py
   python tools/check_package.py
   ```

   The builder refuses uncommitted or untracked files, builds only the committed
   tree with the hash-pinned tools of `requirements-build.txt`, and writes the
   source archive, wheel, package and `dist/build-manifest.json` (commit, file
   hashes, build date and runtime versions). The check runs the whole suite from
   the built source archive and smoke-tests the package and the wheel. Neither
   installs anything. A second build of the same commit gives the same wheel, but the
   source archive and the package differ in details such as times: compare the commit
   there, not the hashes.
4. Install it (above) and use both mice for a while: a wake, a suspend, a profile
   switch and a macro.
5. Tag the commit the package was built from, so the build can be found again:

   ```bash
   git tag -a v0.1.0-23 -m "Release 23" <commit>
   git push origin v0.1.0-23
   ```

Releases up to 22 have no tags. Their commits are in the build that
`gillete --version` prints, and in the history of `PKGBUILD`.

## Recreate a release's runtime

`dist/build-manifest.json` records the `build_date` and, under
`runtime_dependencies`, the installed Arch package version of every runtime
dependency the release was built against (Python, PySide6, python-evdev,
python-gobject, GLib, Hyprland, libxkbcommon and the rest). It is about the last
build only. For an older release, read the versions from its package, in the
`installed` lines of

```bash
bsdtar -xOf dist/gillete-0.1.0-22-any.pkg.tar.zst .BUILDINFO
```

The `builddate` there (in seconds since 1970, which `date -d @SECONDS` turns into a
date) is when the release was committed, not when it was built. Start with the archive
snapshot of that day (below), and take a later one while its versions are older than
the `installed` ones.

### On plain Arch

Point pacman at the [Arch Linux Archive](https://archive.archlinux.org/)
snapshot for the date: set the only `Server` line in
`/etc/pacman.d/mirrorlist` to
`https://archive.archlinux.org/repos/YYYY/MM/DD/$repo/os/$arch`, run
`sudo pacman -Syyuu`, check the versions against the manifest with `pacman -Q`,
and restore your normal mirror list afterwards.

### On CachyOS

The steps above do not work there. CachyOS puts repositories of its own before Arch's,
each with its own mirror list, and rebuilds many packages: a version such as
`6.12.1-2.1` is not in the Arch archive. Keep the package files with the release
instead. Right after a build they are still in pacman's cache (about 80 MB; the
example is for release 23, in bash):

```bash
mkdir -p dist/runtime-23
python -c 'import json
for item in json.load(open("dist/build-manifest.json"))["runtime_dependencies"].items(): print(*item, sep="-")' |
  while read -r name; do cp /var/cache/pacman/pkg/"$name"-*.pkg.tar.zst dist/runtime-23/; done
```

To go back to them, run `sudo pacman -U dist/runtime-23/*.pkg.tar.zst`. The files are the
packages Gillete depends on itself. When pacman refuses because one of those needs
another version of something else, such as `qt6-base` for `pyside6`, add that version
from the cache to the command. A full upgrade (`sudo pacman -Syu`) brings the
current versions back.

## Python minor upgrade

The package depends on the exact Python minor version it was built with
(for example `python>=3.14` and `python<3.15`), so pacman refuses a Python
minor upgrade while Gillete is installed. Upgrade in one sitting:

1. Back up (above), quit the editor and stop the service:

   ```bash
   systemctl --user stop gillete.service
   ```

2. Remove Gillete without removing anything else, then upgrade the system:

   ```bash
   sudo pacman -Rdd gillete
   sudo pacman -Syu
   ```

3. Rebuild against the new interpreter, check, and install the package the build
   printed (`VERSION-PKGREL` stands for its release, such as `0.1.0-23`):

   ```bash
   python tools/build_arch.py
   python tools/check_package.py
   sudo pacman -U dist/gillete-VERSION-PKGREL-any.pkg.tar.zst
   ```

4. Start the service and confirm with `gillete control status`.

## The service does not start

The editor says so when a service it started does not answer. To see why:

1. `systemctl --user status gillete.service` shows whether it runs, failed or was
   stopped.
2. `journalctl --user -u gillete.service -n 50` shows its last lines. The last
   error before it stopped is the reason, for example another Gillete service that
   is already running (`gillete control shutdown` stops one started another way) or
   a missing package. A damaged `profiles.json` is not a reason: the service then
   starts, takes no mouse over, and `gillete control status` says what is wrong.
   One that is damaged, moved or deleted while the service runs changes nothing
   for the mice either: they keep the profiles that were loaded last. Only a start
   without the file begins with an empty default profile.
3. After five failed starts in five minutes systemd stops trying. Fix the cause,
   then allow it again:

   ```bash
   systemctl --user reset-failed gillete.service
   systemctl --user start gillete.service
   ```

   **Start service** in the editor does both.

## A mouse is not working

1. `gillete control status`: read that mouse's `error`, `active` and
   `retry_in_ms`, and the top-level `configuration_error`, `emergency_error`,
   `focus_error` (what keeps the service from following Hyprland) and
   `session_active`.
2. **Power and battery.** `Device timeout` means the receiver could not reach
   the mouse: it is off, asleep, out of range or out of battery. Switch it on,
   move it to wake it, or charge it. When a wireless mouse sleeps, its session
   stays parked (`sleeping: true`) and sends no radio traffic until real input
   wakes it. For a moment after that (`waking: true`) the pointer moves but new
   presses are held back until the mouse confirms its mode. If a session ended
   while the mouse was asleep, `retry_on_input` is true and the service waits passively for real wake input or a link-up notice
   instead of polling on a short timer. The log line `session ready again after N s`
   gives how long a reconnect took. `mouse answered again after waking` marks a
   wake the session rode out, and `driver mode resumed after waking in N ms` one
   where the mouse had gone back to its normal mode and was switched in place.
3. **Receiver placement.** Use a front port or the extension cable, away from
   USB 3 ports and hubs, which interfere with 2.4 GHz receivers.
4. **Another program owns the mouse.** Stop other remappers and Razer tools
   (input-remapper, OpenRazer's daemon) for that mouse. OpenRazer's battery
   notifier also polls sleeping `razermouse`-bound wireless mice every 10
   seconds when its hourly check receives 0%, so disabling `battery_notifier`
   or stopping `openrazer-daemon` avoids external battery drain on the V2.
   That daemon also writes a DPI and a polling rate of its own to the V2 (1800 DPI
   and 500 Hz if it remembers none) whenever it starts or the receiver connects.
   Polychromatic's autostart starts it. It does not know the V3.
   `Connect exactly one transport for this mouse` means it is connected two
   ways at once, for example by receiver and cable.
5. **Keymap lost.** A Hyprland reload removes the virtual keyboard's keymap.
   The service rebuilds the mouse's session by itself, after every reload. If the
   rebuilt one loses its keymap within two seconds, four times in a row, the error
   ends with `(repeated N times in M minutes)` and the mouse is dropped: a desktop
   notification says so, unless notifications are off on **Settings**. Enable it
   again in the editor or with
   `gillete control enable --model v2` (or `v3`).
6. **After a suspend.** The service asks logind to wait until the mice are back
   in normal mode; `systemd-inhibit --list` shows that lock as `Gillete`. The
   log line `A suspend will not wait for the mice to be released` means it could
   not be taken: suspend still works, but a mouse may stay in driver mode until
   the service takes it over again. `N of M mice were not released within 4 s`
   names the same outcome for a mouse that did not answer in time.
   When the service itself stops, it tries a few times to release a mouse and then
   logs `may still be in driver mode`. Starting it again returns the mouse to normal.
7. **Emergency shortcut.** `emergency_error` says why the shortcut is not bound.
   Presses are held back meanwhile, and after three tries in a row the mice are given
   back. `is already bound in Hyprland` means that another program or your Hyprland
   configuration has it: `hyprctl binds` lists who. The mice stay off until you free it
   or choose another shortcut and enable them again. After any other error they come back
   by themselves, once the shortcut can be bound.
8. **The log.** `journalctl --user -u gillete.service -b` shows why sessions
   stopped, retried or were dropped. Add `-p warning` for only what went wrong. An
   unexpected error is logged with its traceback; include that and
   `gillete control status` when reporting a problem.
9. **Stop runaway actions.** The emergency stop (Ctrl+Alt+Pause unless you
   chose another in Settings, under **Startup and emergency stop**),
   **Stop all software actions** in the tray, and `gillete control stop-actions`
   all stop every running macro and repeat.

## Interrupted saves

A write to a mouse's saved (onboard) memory keeps a recovery journal under
`~/.local/state/gillete/` until it finishes. If one was interrupted (unplugged
receiver, crash), list them:

```bash
gillete recover --list
```

The list includes interrupted settings restores and native profile Undo.
For native Undo, follow the parent profile receipt listed even if a binding
record in the same folder already shows verified bindings. Keep the entire
folder until verification and cleanup finish.

The command names each journal and its next step, and restores nothing. Restoring with
`gillete recover --product <product> <journal>`, where the product is the
receiver's or mouse's USB product ID in hex (such as `00b4`), writes to the
mouse's saved memory, so run it only after reading what `--list` says. Disable
software control for that mouse first: while the service has it, the restore is refused.

What was changed again after the interrupted write keeps its value, and the command names it. When
that is everything, it writes nothing, says `changed-since-nothing-restored`, and the
journal is no longer listed. The same command once more overwrites these values, too: a journal
that is not listed is restored completely.

There are two exceptions. If a restore is itself cut off after it put the original DPI stages back, and
you then pick exactly the DPI of the active stage, the next restore brings back the DPI you had picked
before that. The mouse looks the same in both cases. Pick the DPI once more after the restore.

The same goes for the V3's lift-off distance after a change of Smart Tracking was cut off. The mouse goes to
High by itself when Smart Tracking is turned off, so the restore does not take High for a choice of yours.
It takes separate distances of 1 and 1 for none either: that is what a mouse has that was not told any.
Nor does it take the wheel mode for one, after a change of the modes the wheel button uses was cut off.

On the V2 a restore can leave Smart Tracking on where it was off before. Switch the mouse off and on to turn
it off.

A change the service makes by itself (a saved DPI or sensor settings put back, a profile's polling rate)
is not listed when the mouse goes away in the middle: the next session makes it again.

## Development-install leftovers

If you once ran Gillete from a checkout with the development install, two
leftovers can shadow the package:

- `~/.local/bin/gillete`, a link into the checkout's `.venv`. If
  `~/.local/bin` comes first on your PATH, `gillete` runs the checkout instead
  of `/usr/bin/gillete`. Check with `type -a gillete`, then remove it:
  `rm ~/.local/bin/gillete`.
- `/etc/udev/rules.d/70-gillete.rules`, an older copy of the rule the package
  installs in `/usr/lib/udev/rules.d/`, which it overrides. Remove it, reload
  the rules and replug the receivers:

  ```bash
  sudo rm /etc/udev/rules.d/70-gillete.rules
  sudo udevadm control --reload
  ```

## Uninstall

1. Turn off **Start with desktop** in Settings. That removes
   `~/.config/autostart/org.gillete.Gillete.desktop`.
2. Quit the editor and stop the service:

   ```bash
   systemctl --user stop gillete.service
   ```

3. Remove the package:

   ```bash
   sudo pacman -R gillete
   ```

   The rule that gives the `input` group access to `/dev/uinput` goes with it, from the
   next restart on.

4. Undo what you set up by hand, if nothing else needs it: your place in the `input`
   group (log in again afterwards) and the link to the bar widget.

   ```bash
   sudo gpasswd -d "$USER" input
   rm ~/.local/share/noctalia/plugins/gillete-battery
   ```

Profiles, state and the downloaded pictures stay in `~/.config/gillete`,
`~/.local/state/gillete` and `~/.cache/gillete`. Delete them if you do not want
them. The mice keep whatever is in their saved
memory.
