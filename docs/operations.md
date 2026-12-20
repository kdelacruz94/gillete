# Operating Gillete

How to install, upgrade, roll back and troubleshoot an installed Gillete. The
commands below are single commands that run as written in bash, zsh and fish.
In nushell, prefix external commands with `^` (for example `^cp -a`).

## Where things live

| What | Where |
|---|---|
| Profiles and settings | `~/.config/gillete/profiles.json` (`$XDG_CONFIG_HOME/gillete`) |
| DPI to put back on reconnect | `~/.config/gillete/devices.json` (missing until a DPI is set through Gillete) |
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
and `retry_in_ms`, and `configuration_error`. With no service running it fails
with `No such file or directory` or `Connection refused`.

## Back up before every upgrade

Back up both folders, into a new folder named after the release you are
replacing (`gillete --version` shows it), for example `0.1.0-4`:

```bash
mkdir -p ~/gillete-backup/0.1.0-4
cp -a ~/.config/gillete ~/gillete-backup/0.1.0-4/config
cp -a ~/.local/state/gillete ~/gillete-backup/0.1.0-4/state
```

Keep the package you are replacing too. `tools/build_arch.py` leaves earlier
packages in `dist/`.

## Install a new release

1. Build and check it from a clean checkout:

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
5. Install the package the build printed:

   ```bash
   sudo pacman -U dist/gillete-0.1.0-5-any.pkg.tar.zst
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

3. Install the previous package from `dist/` (or the copy you kept):

   ```bash
   sudo pacman -U dist/gillete-0.1.0-4-any.pkg.tar.zst
   ```

4. Restore the profiles backed up before the upgrade. A newer release may have
   written settings the older one does not read, and the older one then
   refuses the whole file:

   ```bash
   mv ~/.config/gillete ~/.config/gillete.newer
   cp -a ~/gillete-backup/0.1.0-4/config ~/.config/gillete
   ```

   Restore the state folder the same way only if step 1 listed nothing you
   still need.
5. Start the service and confirm the old build is running:

   ```bash
   systemctl --user start gillete.service
   gillete control status
   ```

## Recreate a release's runtime

`dist/build-manifest.json` records the `build_date` and, under
`runtime_dependencies`, the installed Arch package version of every runtime
dependency the release was built against (Python, PySide6, python-evdev,
python-gobject, GLib, Hyprland, libxkbcommon and the rest). To get that
runtime back, point pacman at the [Arch Linux Archive](https://archive.archlinux.org/)
snapshot for that date: set the only `Server` line in
`/etc/pacman.d/mirrorlist` to
`https://archive.archlinux.org/repos/YYYY/MM/DD/$repo/os/$arch`, run
`sudo pacman -Syyuu`, check the versions against the manifest with `pacman -Q`,
and restore your normal mirror list afterwards.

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

3. Rebuild against the new interpreter, check and install:

   ```bash
   python tools/build_arch.py
   python tools/check_package.py
   sudo pacman -U dist/gillete-0.1.0-5-any.pkg.tar.zst
   ```

4. Start the service and confirm with `gillete control status`.

## A mouse is not working

1. `gillete control status`: read that mouse's `error`, `active` and
   `retry_in_ms`, and the top-level `configuration_error`, `emergency_error`
   and `session_active`.
2. **Power and battery.** `Device timeout` means the receiver could not reach
   the mouse: it is off, asleep, out of range or out of battery. Switch it on,
   move it to wake it, or charge it. When a wireless mouse sleeps, its session
   stays parked (`sleeping: true`) and sends no radio traffic until real input
   wakes it. If a session ended while the mouse was asleep, `retry_on_input` is
   true and the service waits passively for real wake input or a link-up notice
   instead of polling on a short timer. The log line `session ready again after N s`
   gives how long a reconnect took, and `mouse answered again after waking`
   marks a wake the session rode out without reconnecting.
3. **Receiver placement.** Use a front port or the extension cable, away from
   USB 3 ports and hubs, which interfere with 2.4 GHz receivers.
4. **Another program owns the mouse.** Stop other remappers and Razer tools
   (input-remapper, OpenRazer's daemon) for that mouse. OpenRazer's battery
   notifier also polls sleeping `razermouse`-bound wireless mice every 10
   seconds when its hourly check receives 0%, so disabling `battery_notifier`
   or stopping `openrazer-daemon` avoids external battery drain on the V2.
   `Connect exactly one transport for this mouse` means it is connected two
   ways at once, for example by receiver and cable.
5. **Keymap lost.** A Hyprland reload removes the virtual keyboard's keymap.
   The service rebuilds the mouse's session by itself. If that keeps failing,
   the error ends with `(repeated N times in M minutes)` and the mouse is
   dropped: enable it again in the editor or with
   `gillete control enable --model v2` (or `v3`).
6. **The log.** `journalctl --user -u gillete.service -b` shows why sessions
   stopped, retried or were dropped.
7. **Stop runaway actions.** The emergency stop (Ctrl+Alt+Pause unless you
   chose another in Settings, under **Startup and emergency stop**),
   **Stop all** in the tray, and `gillete control stop-actions` all stop every
   running macro and repeat.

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
mouse's saved memory, so run it only after reading what `--list` says.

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

Profiles and state stay in `~/.config/gillete` and `~/.local/state/gillete`.
Delete them if you do not want them. The mice keep whatever is in their saved
memory.
