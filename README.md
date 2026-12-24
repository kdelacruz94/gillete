# Gillete

Native Linux profiles, macros and onboard programming for the Razer Naga V2
HyperSpeed and the Naga V3 Pro, built for Hyprland on Arch-based systems
(developed on CachyOS).

- **Every button, twice.** All 21 V2 and 25 V3 controls can be remapped on a
  normal and a HyperShift layer, with macros, turbo, text snippets, media keys,
  program launches and DPI control.
- **Profiles that follow the program.** Rules switch each mouse's profile when
  the focused window changes; a pin overrides them.
- **The mouse's own settings.** DPI stages, polling rate, sleep and low-power
  timers, V3 lighting and the V3's scroll wheel, without Windows or Synapse.
- **Saving to the mouse.** Assignments can also be stored on the mouse for use
  without Gillete. Every write is journaled, read back and reversible.

Gillete is not affiliated with Razer.

## What works on which mouse

| | V2 receiver | V3 receiver | V3 on its cable |
| --- | --- | --- | --- |
| Remapping, macros, profiles | yes | yes | yes, with firmware 1.1 |
| DPI, polling, power, sensor settings | yes | yes | shown, not changed |
| Saving assignments to the mouse | yes | yes | no |
| Saving macros to the mouse | no | keyboard sequences and counted keys, firmware 1.1 | no |

It has been in daily use with both mice since 28 November 2026. Bluetooth,
desktops other than Hyprland, pointer-motion macros and lighting synchronized
with other devices are not supported. The [changelog](CHANGELOG.md) lists what
each release changed and what has not been tried on real hardware yet.

## Install

There is no prebuilt package. Install what the build, its check and Gillete itself
need, then build and check a package from a clean checkout and install it:

```bash
sudo pacman -S --needed git uv base-devel python python-pytest lua python-evdev pyside6 qt6-imageformats qt6-wayland python-gobject glib2 dbus hyprland libxkbcommon xkeyboard-config xdg-utils
git clone https://github.com/kdelacruz94/gillete.git
cd gillete
python tools/build_arch.py
python tools/check_package.py
sudo pacman -U dist/gillete-VERSION-PKGREL-any.pkg.tar.zst
```

The last line takes the package file that the build printed, so put its version and release number there. A build from between two releases has the
number of the last one; `gillete --version` shows the commit it was made from. Installing enables
nothing. The package provides the `gillete` command, a desktop launcher, the user service
`gillete.service` and udev rules. They give the active desktop user access to
the settings nodes of the three supported USB product IDs, and the `input` group
access to `/dev/uinput`.

**Software input needs the `input` group.** Remapping and macro recording read
`/dev/input/event*` and write `/dev/uinput`, and nobody is in that group by default.
Its membership is broad: any program you run can then read every keystroke and
inject input, not only Gillete and not only for these mice. If you accept that, join
the group and restart the computer:

```bash
sudo usermod -aG input $USER
```

After that, `id -nG` must list `input`, and `ls -l /dev/uinput` must start with
`crw-rw----` and name the group `input`.

Upgrades, rollback, backups and Python upgrades are in
[Operating Gillete](docs/operations.md).

## First steps

1. Open the editor: `gillete gui`, or **Gillete** in the launcher. Opening it
   takes over nothing and writes nothing.
2. Stop other remappers for the same mouse (input-remapper, OpenRazer's daemon).
3. In **Settings**, choose **Start service**.
4. On the mouse's tab, open **Status** and choose **Enable software control**.
   Buttons without an assignment keep doing what is stored on the mouse.
5. On **Customize**, click a button and choose what it does. Changes apply at once.
6. Optional: in **Settings**, choose the mice to enable at startup, choose **Save
   startup mouse choices** and turn on **Start with desktop**.

**Stop all** in the window, **Stop all software actions** in the tray, or
Ctrl+Alt+Pause anywhere, stops every running macro. **Release mouse…** gives a mouse back; so does stopping the service.

The [user guide](docs/user-guide.md) explains each feature.

## Command line

| Command | What it does |
| --- | --- |
| `gillete --version` | version, package release and commit |
| `gillete gui` | opens the editor |
| `gillete control status` | what the service is doing, as JSON |
| `gillete control enable --model v3` | takes a mouse over; also `disable`, `pin`, `stop-actions`, `shutdown` |
| `gillete battery` | last reported levels, without waking a mouse |
| `gillete power` | sleep, low-power, polling and lighting settings |
| `gillete extras` | scroll wheel and sensor settings |
| `gillete recover --list` | interrupted writes and what to do about them |

`gillete <command> --help` lists every option. `--config FILE` before the
command uses another profile file.

## Your files

| What | Where |
| --- | --- |
| Profiles, rules and startup choices | `~/.config/gillete/profiles.json` |
| Saved macros | `~/.config/gillete/macros.json` |
| DPI to put back, per-profile tuning, switches | `~/.config/gillete/devices.json` |
| Recovery journals | `~/.local/state/gillete/` |
| Product pictures, downloaded from Razer once | `~/.cache/gillete/devices/` |
| Service log | `journalctl --user -u gillete.service` |

Text snippets and macros are plain text in these files: do not put a password in
one. Nothing is sent anywhere; the picture download is the only network access,
and `GILLETE_DOWNLOAD_IMAGES=0` turns it off.

## Develop

Requires Python 3.11 or newer. From the repository root:

```bash
PYTHONPATH=src python -m gillete.cli gui
```

Only one editor runs per profile file, so quit the installed one first (**Quit
editor** in the tray menu), or pass `--config` with another file.

That editor talks to whichever service is running for the same profile file, and its **Start service** button
starts the installed one (or, with `--config`, one from the checkout for that file).
To run the service from the checkout, stop the installed one first and start it in a terminal; Ctrl+C stops it and hands the mice back:

```bash
systemctl --user stop gillete.service
PYTHONPATH=src python -m gillete.cli daemon
```

`gillete control status` shows the `build` that is running, so you can tell which one it is.
Afterwards, `systemctl --user start gillete.service` starts the installed one again.

### Tests

On Arch, Gillete's dependencies plus python-pytest and uv are enough. Elsewhere,
the suite needs libxkbcommon 1.11 or newer with xkb-data, the GLib and Gio
introspection data, cairo and dbus-daemon from the system (the exact package
names are in `.github/workflows/test.yml`), and the pinned Python packages in a
virtual environment:

```bash
python -m pip install -r requirements-dev.txt -r requirements-build.txt
python -m pip install --no-deps --no-build-isolation -e .
```

One command runs the lint, type and test steps of CI. Ruff and ty have the versions
CI uses; pytest and PySide6 are the ones installed here. CI also builds the source
archive and the wheel, as `tools/build_arch.py` does:

```bash
python tools/check.py
```

To run it before every commit, once per clone:
`git config core.hooksPath .githooks`. The hook runs the whole suite on what is
staged, so a commit takes about as long as the command above. CI repeats it on Python 3.11 and 3.14 for
every pull request and every push to `main`.

`tests/conftest.py` gives every test a temporary home, offscreen Qt and no
session bus, compositor or downloads. The suite never touches the running
service, your profiles or a mouse. That holds in `tests/` only: do not run a copy of a
test file from somewhere else. Two tests are skipped unless you ask for them or
have what they need: the Noctalia widget needs `lua`, and the test with a real
systemd unit runs with `GILLETE_SYSTEMD_TESTS=1`.

### Where to read on

| Document | For |
| --- | --- |
| [User guide](docs/user-guide.md) | what each feature does |
| [Operating Gillete](docs/operations.md) | install, upgrade, roll back, release, troubleshoot |
| [Architecture](docs/architecture.md) | how the code is put together and where to change what |
| [Changelog](CHANGELOG.md) | what each release changed |
| [Specification](docs/specification.md) | what was agreed to be built, and its limits |
| [Hands-on hardware checks](docs/hardware-checks.md) | the probes, and which of them write to a mouse |
| [Hardware reference](docs/hardware-reference.md) | the two mice themselves: buttons, side plates, switches, lights |
| [Feasibility](docs/feasibility.md) and [protocol research](docs/remaining-protocol-research.md) | the mice's commands, reports and stored bytes, and how each was found |
| [Native storage](docs/native-storage.md) | macros stored on the V3 |
| [Noctalia widget](docs/noctalia.md) | mouse batteries on the bar |
| [Development log](docs/progress.md) | the dated record of tests and decisions |

The other files in `docs/` are the research behind single decisions. Each script in
`tools/` says at its top what it is for. `layout_a_screens.py` renders the window
without a mouse, to look at a change; it needs a profiles file and the pictures the editor downloaded to
`~/.cache/gillete/devices`.

## License

No license has been chosen yet. Until one is added, the source is public to read
and all rights are reserved.
