<p align="center">
  <img src="exodos-launcher.png" alt="eXoDOS Launcher" width="112">
</p>

# eXoDOS Launcher

A native **Python and GTK 3** frontend for classic DOSBox on Linux. Browse your DOS collection, inspect a game's screenshots, choose its sound hardware and launch it from the desktop or system tray.

**Bring your own games.** A fresh installation opens with an empty library. This repository includes the launcher, its icon, four side-art themes and an offline title index. There are no game archives, executables, disc images, sound banks, manuals or bundled emulator. The pictures below show the application with an example local collection.

![Dark GTK library showing twelve DOS titles, favourites, search and filters](docs/screenshots/library.png)

[Install](#install) · [First import](#import-your-first-game) · [eXoDOS ZIPs](#import-an-exodos-zip) · [Custom DOSBox setup](#configure-dosbox-and-cds) · [Artwork](#add-descriptions-and-screenshots) · [Sound](#choose-sound-hardware) · [Saves](#protect-saves-and-restore-games) · [Troubleshooting](#troubleshooting)

## Install

Use a Linux desktop with Python 3.10 or newer, GTK 3 and classic DOSBox at `/usr/bin/dosbox`. X11 provides the most complete support for switching to a running game, tray controls and fullscreen artwork. On Wayland these features depend on XWayland and the desktop shell. The launcher runs locally without a web server or account.

### Debian and Ubuntu

Install the system packages first. Use the distribution's Python so it sees the GTK bindings.

```bash
sudo apt update
sudo apt install git dosbox desktop-file-utils xdg-utils python3 python3-gi \
  python3-cairo python3-gi-cairo gir1.2-gtk-3.0 python3-xlib
```

For the optional fullscreen side art, install the build dependencies **before** running the installer. You can also add these later and rerun the installer.

```bash
sudo apt install build-essential pkg-config libsdl1.2-dev libgl-dev libgdk-pixbuf-2.0-dev
```

For tray integration, install `gir1.2-xapp-1.0` on Cinnamon or `gir1.2-ayatanaappindicator3-0.1` on a desktop that supports indicators. The launcher tries XApp, Ayatana and finally the GTK status icon. Some shells need a tray extension.

Clone the project and install it **as your desktop user**. Quit any earlier version first. Only the package commands above require administrator privileges.

```bash
git clone https://github.com/kingbonj/exodos-launcher.git
cd exodos-launcher
/usr/bin/python3 install.py
"$HOME/.local/bin/exodos-launcher" --version
"$HOME/.local/bin/exodos-launcher"
```

The installer adds **eXoDOS Launcher** to the desktop's Games menu and installs two commands under `$HOME/.local/bin`. For the examples below, add that directory to your current shell's search path.

```bash
export PATH="$HOME/.local/bin:$PATH"
exodos-import --help
exodos-launcher --list
```

The default `--side-art auto` builds the optional graphics helper when possible. Pass `--side-art yes` to make compilation mandatory or `--side-art no` to skip it. An installation without the helper still launches games. For a source-only session run `/usr/bin/python3 app.py` and use `/usr/bin/python3 import_game.py` in place of `exodos-import`. The source checkout needs its own compiled helper to draw panels.

## Import your first game

The importer is a **terminal command**. Use one trusted DOS game folder or one ZIP at a time. It copies the contents to a writable installation, creates a DOSBox configuration and registers the game with the launcher. It leaves the source alone and never starts a game during import.

Suppose your folder is `$HOME/Downloads/Orbit`. Choose the program that normally starts the game. If the game needs its batch menu, use that menu instead of launching the executable directly.

```bash
exodos-import "$HOME/Downloads/Orbit" --list
```

For example, if the list shows `BIN/START.BAT` and `BIN/SETUP.EXE`, preview the first one. Check the destination and the commands in `[autoexec]`. Remove `--dry-run` when ready.

```bash
exodos-import "$HOME/Downloads/Orbit" \
  --id Orbit --name "Orbit (1994)" --entry "BIN/START.BAT" --dry-run

exodos-import "$HOME/Downloads/Orbit" \
  --id Orbit --name "Orbit (1994)" --entry "BIN/START.BAT"

exodos-launcher --list --json
```

Open the launcher or press **Ctrl+R** in an existing window. Select the new card to see **Details**. Review **Sound hardware** and **Fullscreen**, then click **Launch game**. Selecting an item or pressing Enter on its name only opens its details.

| Argument | How to choose it |
| --- | --- |
| `SOURCE` | Path to a readable folder or ZIP. Quote paths that contain spaces. |
| `--list` | List relative `.EXE`, `.COM` and `.BAT` paths without installing anything. |
| `--id` | A unique, stable ID. Start with an ASCII letter or digit and use up to 128 characters from `A–Z`, `a–z`, `0–9`, `!+._-`. This ID connects settings, history, metadata and certain sound profiles. |
| `--name` | A unique display title without slashes. The release year in parentheses is optional. |
| `--entry` | A relative path from `--list`. Matching is case-insensitive. The generated startup commands use DOS 8.3 names. |
| `--config` | Supply your own trusted UTF-8 DOSBox template instead of `--entry`. See the [CD example](#configure-dosbox-and-cds). |
| `--dry-run` | Inspect the plan without copying files. This does not test execution or decompress the full archive. |

<details>
<summary>Try the whole workflow without a game</summary>

Create a tiny DOS batch file that prints a message and waits for a key. This also tests that DOSBox can write inside the imported copy.

```bash
sample="$(mktemp -d)"
printf '@echo off\r\necho DOSBox works\r\necho OK>RESULT.TXT\r\npause\r\n' > "$sample/CHECK.BAT"
exodos-import "$sample" --id DosCheck --name "DOSBox check" --entry CHECK.BAT
```

Refresh the launcher, launch **DOSBox check**, then press a key to exit. Right-click the card and choose **Open folder**. The new `RESULT.TXT` should contain `OK`. You can remove the check from **Manage game**. The original temporary folder remains separate.

</details>

## Import an eXoDOS ZIP

Start with a single complete game archive from your collection, often under `eXo/eXoDOS/`. A catalogue entry, a download placeholder or a ZIP containing only an installer may be insufficient. The launcher does not fetch any missing files.

```bash
archive="$HOME/Downloads/Orbit (1994).zip"
exodos-import "$archive" --list
```

If the list includes `Orbit/RUN.BAT`, use the **full path shown** and match the ID to the DOS folder.

```bash
exodos-import "$archive" \
  --id Orbit --name "Orbit (1994)" --entry "Orbit/RUN.BAT" --dry-run
```

Repeat without `--dry-run` to install. The folder and ZIP examples are alternatives for the same title. The importer refuses to overwrite an existing title, ID or retained installation.

* A single top-level directory matching the ID, ignoring case, is removed during copying. In this example DOS sees `C:\RUN.BAT`. Other directory layouts are preserved.
* If `RUN.BAT` is inside another directory, keep the subdirectory in `--entry`. For instance `Orbit/BIN/RUN.BAT` starts in `C:\BIN`.
* Use a DOS startup program, not a Windows collection installer. Windows paths, LaunchBox scripts, special emulator builds, multi-disc menus and external patch banks can require manual preparation. Review the title's own configuration and adapt it to Linux.
* The importer rejects duplicate or case-conflicting paths, links, encrypted ZIPs and unsafe archive names. Limits are 100,000 entries, 16 GiB unpacked and 32 MiB of free space beyond the estimated copy size per import.
* A local import expands the archive once. It does not automatically shrink or convert disc images. Keep a copy of the source ZIP on separate storage.

## Choose a library folder

The default library is `$HOME/Games/eXoDOS`. To use a different location for both the desktop launcher and the terminal importer, **choose it before importing**, quit the launcher and write an absolute path on one line.

```bash
cfg="${XDG_CONFIG_HOME:-$HOME/.config}/exodos-launcher"
mkdir -p "$cfg"
printf '%s\n' "$HOME/Games/My DOS Library" > "$cfg/library-path"
exodos-launcher --list
```

For a temporary override, run `export EXODOS_LIBRARY="$HOME/Games/My DOS Library"` in the shell that starts **both** commands. The environment wins over the file. Use `unset EXODOS_LIBRARY` to return to the file's setting. To return to the default, also rename `library-path`. Quit a running tray instance with **Ctrl+Q** before switching.

Choose a dedicated directory under your home folder, owned by your user, without symlinks. Keep it separate from Trash and launcher state. Management uses safe moves within a filesystem. An external drive, network share or symlink may prevent import or recovery. Changing the path does not move existing files or rewrite absolute paths in receipts and DOSBox configs. State is keyed by game ID, so use distinct IDs for unrelated installations.

After importing, a typical library looks like this.

```text
$HOME/Games/eXoDOS/
├── eXoDOS/Orbit/                 writable DOS files and saves
├── launchers/Orbit/
│   ├── dosbox.conf               editable startup configuration
│   ├── installation.json         generated registration
│   ├── launch.sh                 optional direct launch command
│   └── managed-media             storage index marker
├── storage/index.json            managed installations and media associations
├── catalogue.json                optional local descriptions and artwork paths
└── media/Orbit/                  optional pictures you supply
```

The launcher discovers `launchers/*/installation.json` on refresh. Copying a ZIP into the library alone will not register it. Use the importer to create a matching set of files. Keep `storage/index.json` and the receipts together when backing up.

## Configure DOSBox and CDs

The generated `dosbox.conf` mounts a game's private writable folder as `C:`, changes to the entry directory and starts the selected program. It requests OpenGL, aspect correction, automatic CPU cycles and Sound Blaster 16 defaults. To adjust a title, quit its DOSBox session, back up `launchers/Orbit/dosbox.conf` and edit it in a text editor. Keep mounted folders as narrow as possible. **DOSBox programs can read and write mounted files.** Never mount your whole home directory or the Linux filesystem.

For a CD game, use a trusted UTF-8 template. This example assumes that the imported folder will contain `GAME/PLAY.EXE` and `CD/DISC1.ISO`. Save it outside the game folder as `$HOME/Downloads/orbit-cd.conf`.

```ini
[sdl]
output=openglnb
fullresolution=desktop
fullscreen=false

[render]
aspect=true

[cpu]
cycles=auto

[sblaster]
sbtype=sb16
sbbase=220
irq=7
dma=1
hdma=5

[autoexec]
@echo off
mount c "{game_dir}"
imgmount d "{game_dir}/CD/DISC1.ISO" -t iso
c:
cd GAME
PLAY.EXE
exit
```

```bash
exodos-import "$HOME/Downloads/OrbitCD" \
  --id OrbitCD --name "Orbit CD" \
  --config "$HOME/Downloads/orbit-cd.conf" --dry-run
```

Check the expanded paths and repeat without `--dry-run`. The template must contain exactly one `[autoexec]` and one `mount c "{game_dir}"` line as shown. The importer replaces every `{game_dir}` with the absolute **installed** path. Do not include the placeholder when editing a configuration that is already installed. Imported templates are limited to 1 MiB.

* **Two discs** — Use `imgmount d "{game_dir}/CD/DISC1.ISO" "{game_dir}/CD/DISC2.ISO" -t iso`. Press **Ctrl+F4** when the game requests the next disc.
* **CD audio** — Mount the `.cue` with its matching audio and data tracks in place. Linux filenames are case-sensitive. An extracted CD directory may lose audio tracks, volume information or layout checks.
* **First-time setup** — Temporarily change the startup command to `SETUP.EXE` or the game's own configuration program. Choose sound and controls, exit, and put the normal launch command back. Keep the working directory correct.
* **An immediate exit** — Temporarily remove the last `exit` so you can see a DOS error. Check **Launch log** and the actual mounted paths. Use `cycles=fixed 6000` as a starting point if a timing-sensitive game runs too fast, then tune it for that game.

## Add descriptions and screenshots

![Game details with local screenshots, cover art, sound settings and a separate launch button](docs/screenshots/details.png)

Create `catalogue.json` in the **library root**. The empty JSON object in the source checkout is a release default. Keep personal data outside the checkout so it survives updates and cannot be committed accidentally. The key must match the exact installation ID from `exodos-launcher --list`.

```bash
mkdir -p "$HOME/Games/eXoDOS/media/Orbit"
```

Place your own pictures in that folder and add an entry like the one below. If you already have a catalogue, add the new key inside its existing outer braces. Save as UTF-8 JSON with double quotes and no trailing commas.

```json
{
  "Orbit": {
    "year": 1994,
    "genre": "Space simulation",
    "players": "Single player",
    "developer": "Example Studio",
    "publisher": "Example Press",
    "description": "Use the navigation console to plot a route home.",
    "title_image": "media/Orbit/title.png",
    "boxart": "media/Orbit/cover.jpg",
    "screenshots": [
      "media/Orbit/flight.png",
      "media/Orbit/map.png"
    ]
  }
}
```

Every field is optional. Use relative image paths inside the library. PNG and JPEG work with standard GTK installations. WebP needs a compatible GdkPixbuf loader. Optional `source_url` and `screenshots_url` fields accept HTTP or HTTPS links and open in a browser when clicked. Pictures themselves are read locally. The gallery never downloads missing artwork.

Press **Ctrl+R** after changing metadata. The grid prefers a title image, then screenshots or a cover. A card without local images uses the launcher icon. Drag horizontally through the gallery to wrap, drag vertically to scroll, or click a thumbnail to enlarge it.

### Match the Top 100 view

The offline [title index](top100.json) records ranks, titles, years and matching IDs from the [PlayClassic DOS chart](https://playclassic.games/top-100-dos-games/). Use an edition's exact ID when importing to make it appear in **Top 100**. For instance, the chart uses `DOOM` in uppercase. **All 100 ranks** also shows unavailable entries. Multiple ranks may point to one package with an expansion menu. A blank ID has no mapped DOS installation. Chart membership never installs or downloads software.

## Choose sound hardware

Right-click a game and choose **Settings**, or use the controls on **Details**. A search filter only changes the games shown. It never switches the card used to play a game.

| Choice | What the launcher does |
| --- | --- |
| **Original game settings** | Runs the installed configuration and original menu. Use this when a game manages its own setup. |
| **Creative Sound Blaster** | Selects a recognised Sound Blaster preset or batch branch. The standard SB16 configuration uses base `220`, IRQ `7`, DMA `1` and high DMA `5`. |
| **Gravis Ultrasound** | Selects a supported native driver or setup route. The usual defaults are base `240`, IRQ `5` and DMA `3`. A title can override them or combine Gravis music with Sound Blaster effects. |

Only profiles the launcher recognises appear. A common eXoDOS layout has `call RUN.BAT` in `[autoexec]` and `:SB16` and `:GUS` labels in the installed DOS batch menu. Keep the accompanying data and preset directories. Some title-specific routes also depend on the original installation ID and directory layout. A choice in the launcher cannot add a missing game driver or patch bank.

If only **Original game settings** appears, use the game's own setup program. To enable emulation manually for a compatible game, install your own required patch files under the game's `ULTRASND` folder, add the following section **before** `[autoexec]` and configure the game to match.

```ini
[gus]
gus=true
gusbase=240
gusirq=5
gusdma=3
ultradir=C:\ULTRASND
```

When required, add `set ULTRADIR=C:\ULTRASND` after the `c:` line. Start with the game's documented settings if they differ. A hand-edited configuration can use Gravis through **Original game settings** even when no additional dropdown entry is detected.

Some presets include controls and video settings. The launcher keeps initial and recent recovery copies of files it replaces under `backups/` in its state directory. **Original game settings** uses the game's current files. It does not undo previous edits made by a game or its installer.

## Fullscreen and side art

<p align="center">
  <img src="docs/screenshots/settings.png" width="480" alt="Game settings showing the Gravis profile, fullscreen switch and Retro Gruvbox side art preview">
</p>

Open **Side art** or right-click a game and choose **Settings**. Select **Nightfall**, **eXoDOS**, **Retro Gruvbox**, **Srcery**, **Plain colour** or **Local image**, then **Save**. The setting applies on the next launch. Enter a six-digit colour such as `#282828` or choose `#000000` for plain black margins. A custom PNG or JPEG remains linked at its original location.

The optional `side_art.so` helper is built locally from [side_art.c](side_art.c). The launcher sets `LD_PRELOAD` for its DOSBox child only. It draws in the spare left and right margins of an SDL 1.2 OpenGL fullscreen view. Windowed mode and pictures without spare margins have no panels. Use `output=opengl` or `output=openglnb`, enable aspect correction and keep `DISPLAY` available. A helper path containing whitespace or a colon disables loading. The preview is available even if the graphics helper was skipped.

## Daily use

| Action | Shortcut or menu |
| --- | --- |
| Browse the library or open details | **Ctrl+1** or **Alt+Left**, **Ctrl+2** |
| Search names, years, genres, studios or hardware | **Ctrl+F** |
| Pick a title from the filtered results | **Ctrl+G** |
| Toggle favourite | **Ctrl+D** |
| Open the selected game's menu | **Right-click**, **Menu** or **Shift+F10** |
| Refresh or display shortcut help | **Ctrl+R**, **F1** |
| Open the picture viewer | **Ctrl+I**, then **←** and **→**, **Home**, **End** or **Esc** |
| Toggle DOSBox fullscreen or release the mouse | **Alt+Enter**, **Ctrl+F10** |
| Cycle mounted discs | **Ctrl+F4** |
| Quit the launcher completely | **Ctrl+Q** |

Closing the main window leaves the app in the tray when supported. Use the tray to browse favourites, recent games and running sessions. Start hidden with `exodos-launcher --tray`. Run `exodos-launcher` again to bring the window back, or `exodos-launcher --quit` to close it. You can add the absolute path to the command with `--tray` to your desktop's Startup Applications list. There is no automatic login installation.

The launcher tracks sessions it starts while it remains open. Quitting while a game runs stops tracking that session. The direct `launchers/Orbit/launch.sh` shortcut honours saved sound, edition and fullscreen preferences but runs outside the graphical session tracker.

For compatible early Ultima installations, add a second complete `dosbox_cga.conf` alongside `dosbox.conf` under the matching ID `ultima0`, `Ultima1`, `Ultima2` or `Ultima3`. The **Edition** selector appears only when the companion configuration is present. It expects the necessary game files to exist in that installation.

## Protect saves and restore games

Back up the full library and launcher state before changing a game, moving your library or replacing a disk. Close DOSBox first so the game can finish writing. Many DOS programs store saves, controls and high scores in files with unexpected names.

| Default location | Contents |
| --- | --- |
| `$HOME/Games/eXoDOS/eXoDOS/<id>/` | Writable installed game, in-game settings, saves and scores |
| `$HOME/Games/eXoDOS/launchers/<id>/` | DOSBox configuration, launch script and receipt |
| `$HOME/Games/eXoDOS/storage/` | Managed index and any separately prepared disc packages |
| `$HOME/.local/state/exodos-launcher/` | Preferences, favourites, history, sound backups, logs and recovery records |
| `$HOME/.local/share/exodos-launcher/` | Versioned application releases, current link and installation receipt |

`XDG_STATE_HOME` changes the state base. The system Trash is under `XDG_DATA_HOME/Trash` or `$HOME/.local/share/Trash`. For managed removal, keep the library, state and Trash in real directories you own under your home on the same filesystem.

1. Close the game and open **Manage game** on Details or **Manage games** from the menu.
2. Check the preview. **Keep saves and settings** retains the entire writable folder, launcher files and history. This can keep most of the space occupied for a local import. **Move all game data to Trash** includes the installation, saves, settings and logs, and removes the game's favourites and history.
3. To undo a removal, open **Manage games → Removed games** and choose **Restore** before emptying Trash. **Open kept files** shows retained data. Recovery stops if it would overwrite a new installation.

Files in Trash still occupy space. The original folder or ZIP supplied to `exodos-import` is independent of the installed copy. Custom catalogue entries, artwork stored separately in `media/` and linked side images are also independent. Keep your own backups, especially before emptying Trash.

**Library storage → Verify** checks managed directories, configurations and recorded entry points. It also checks package hashes and CD mount strings for compatible libraries with prebuilt compressed media. A custom configuration has no automatically inferred executable to verify. The normal importer creates **Local install** entries. A missing historical storage baseline is expected. Shared disc packages and **Use original disc** appear only for previously prepared layouts that support them.

## Update or remove the launcher

Close the application with **Ctrl+Q** and return to your checkout. If you changed the source, commit your work locally or save it elsewhere before updating.

```bash
cd exodos-launcher
git pull --ff-only
/usr/bin/python3 install.py
"$HOME/.local/bin/exodos-launcher" --version
```

The installer switches a `current` symlink after validating the new files. Previous releases stay in `releases/`. To return to a previous source version, check out its Git commit and rerun the installer. This keeps the commands, desktop entry and receipt consistent. Game imports are separate.

To uninstall just the frontend, quit it and review `$HOME/.local/share/exodos-launcher/installation.json`. Remove only the following launcher-owned paths with your file manager.

* `$HOME/.local/bin/exodos-launcher` and `$HOME/.local/bin/exodos-import`
* `$HOME/.local/share/applications/exodos-launcher.desktop`
* `$HOME/.local/share/icons/hicolor/512x512/apps/exodos-launcher.png`
* `$HOME/.local/share/exodos-launcher/` after checking for any backups you want to retain

Keep the game library, the state directory and `library-path` if you plan to reinstall. Removing the launcher also removes the helper used by imported `launch.sh` shortcuts unless a source fallback is still available.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| The launcher opens with no titles | Run `exodos-launcher --list --json` in the same environment. Verify the chosen library path, then use **Ctrl+R** and clear filters. The launcher skips installations whose IDs, folder names and receipt paths disagree. |
| A game disappears after moving it | Receipts and mounts use absolute paths. Restore the original path or make a fresh import under a different ID and carefully copy your backed-up saves. |
| An import reports an existing or reserved ID | Check **Removed games** for recoverable data. Restore it or use a distinct ID and display name. Avoid manually deleting index entries. |
| The gallery is empty | Validate the local catalogue with `/usr/bin/python3 -m json.tool "$HOME/Games/eXoDOS/catalogue.json"`. Check letter case, relative image paths and image formats. |
| A window opens and immediately closes | Check the working directory, DOS entry filename, CD mount and **Launch log**. Remove the final `exit` temporarily. Confirm `/usr/bin/dosbox` is installed. |
| GTK or Cairo fails to import | Use `/usr/bin/python3` with the distribution packages. A separate virtual environment may hide PyGObject. |
| No tray icon or **Return to game** fails | Reopen the launcher from the Games menu. Check the tray backend, `python3-xlib`, X11 session and desktop extensions. A Wayland compositor may restrict activation. |
| Fullscreen has black margins | Check the installer's build message, rerun with `--side-art yes`, use the classic SDL 1.2 DOSBox build and check OpenGL, aspect ratio and the selected colour. |
| The game runs silently | Match in-game sound setup to DOSBox. Check driver and patch files. Try **Original game settings** and the game's own setup utility. |
| Removal or restore is blocked | Close all DOSBox sessions for the game. Check folder ownership, symlinks, filesystem boundaries, free space and the original paths. Review a fresh preview. |

## Test and contribute

Run the test suite from the checkout. It uses temporary fixtures and requires no commercial game files. The GTK smoke test needs a graphical session and intercepts launch requests.

```bash
/usr/bin/python3 -B -m unittest discover
/usr/bin/python3 app.py --list --json
/usr/bin/python3 app.py --smoke
```

For bug reports include the launcher version, Linux distribution, desktop session, DOSBox version and relevant error text. Redact personal paths and usernames. Do not upload games, archives, save files, commercial artwork, patch banks or complete private logs to issues or pull requests.

## Licence and credits

Copyright © 2026 eXoDOS Launcher contributors.

This program is free software. You can redistribute it and modify it under the terms of the **GNU General Public License** as published by the Free Software Foundation, either version 3 of the License or, at your option, any later version (**GPL-3.0-or-later**). It is distributed without any warranty, including the implied warranties of merchantability or fitness for a particular purpose. See the full [GNU GPL](LICENSE).

This independent frontend uses the separately installed [DOSBox](https://www.dosbox.com/) emulator. It is unaffiliated with the eXoDOS project, DOSBox, PlayClassic and the game publishers. Names and game imagery visible in application screenshots belong to their respective owners. The program's licence grants no rights to those games or their artwork.
