#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Install a local source checkout for the current Linux desktop user."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import uuid

from app import VERSION

SOURCE = Path(__file__).resolve().parent
# Copy only the application. Never enumerate the checkout, user media or game data.
FILES = (
    "app.py", "art_view.py", "artwork.py", "core.py", "gallery_view.py",
    "game_manager.py", "gus_setup.py", "import_game.py", "library_catalogue.py",
    "library_state.py", "library_view.py", "manage_view.py", "native_sound.py",
    "session_window.py", "storage.py", "storage_view.py", "catalogue.json",
    "top100.json", "exodos-launcher.desktop", "exodos-launcher.png",
    "media/nightfall-panels.png", "media/exodos-panels.png",
    "media/gruvbox-panels.png", "media/srcery-panels.png", "side_art.c",
    "LICENSE", "README.md",
)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def atomic_write(path, data, mode=0o644):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temporary = Path(f.name)
        try:
            f.write(data)
            f.close()
            temporary.chmod(mode)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def switch(link, target):
    temporary = link.with_name(".current-" + uuid.uuid4().hex)
    try:
        temporary.symlink_to(target)
        os.replace(temporary, link)
    finally:
        temporary.unlink(missing_ok=True)


def compile_panels(stage, mode):
    if mode == "no":
        return
    output = stage / "side_art.so"
    try:
        if any(c.isspace() or c == ":" for c in str(stage)):
            raise ValueError("The LD_PRELOAD path contains whitespace or a colon")
        flags = subprocess.check_output(
            ["pkg-config", "--cflags", "--libs", "sdl", "gl", "gdk-pixbuf-2.0"],
            text=True, stderr=subprocess.STDOUT,
        )
        subprocess.check_output(
            ["cc", "-std=c11", "-shared", "-fPIC", "-O2", "-Wl,-z,relro,-z,now,-z,defs",
             "side_art.c", "-o", output.name, *shlex.split(flags), "-ldl", "-lm"],
            cwd=stage, text=True, stderr=subprocess.STDOUT,
        )
        output.chmod(0o644)
    except (subprocess.CalledProcessError, OSError, ValueError) as exc:
        output.unlink(missing_ok=True)
        reason = getattr(exc, "output", None) or str(exc)
        if mode == "yes":
            raise RuntimeError("Cannot build fullscreen side art\n" + reason) from exc
        print("Installing without fullscreen side art.\n" + reason, file=sys.stderr)


def release_from_source(source, releases, side_art):
    stage = Path(tempfile.mkdtemp(dir=releases, prefix=".build-"))
    try:
        for name in FILES:
            src, dst = source / name, stage / name
            if src.is_symlink() or not src.is_file() or src.resolve() != src:
                raise ValueError(f"Expected a regular file at {src}")
            dst.parent.mkdir(exist_ok=True)
            shutil.copyfile(src, dst)
            dst.chmod(0o644)
        compile_panels(stage, side_art)
        files = {p.relative_to(stage).as_posix(): sha(p.read_bytes())
                 for p in stage.rglob("*") if p.is_file()}
        digest = sha(json.dumps(files, sort_keys=True).encode())
        release = releases / (VERSION + "-" + digest[:12])
        if release.is_symlink():
            raise ValueError(f"Unexpected release link at {release}")
        if release.exists():
            for name, expected in files.items():
                p = release / name
                if p.resolve() != p or sha(p.read_bytes()) != expected:
                    raise ValueError(f"Previous installation changed at {p}")
            if any(p.is_symlink() or (p.is_file() and p.relative_to(release).as_posix() not in files
                                     and "__pycache__" not in p.parts) for p in release.rglob("*")):
                raise ValueError(f"Unexpected file in {release}")
        else:
            stage.rename(release)
        return release, files
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def desktop_entry(template, binary, icon):
    # Escape the desktop file's Exec field at both parser levels.
    cmd = "".join("\\" + c if c in '"\x60$\\' else c for c in str(binary))
    cmd = cmd.replace("\\", "\\\\").replace("%", "%%")
    return (template.replace("Exec=exodos-launcher", f'Exec="{cmd}"')
            .replace("Icon=exodos-launcher", "Icon=" + str(icon).replace("\\", "\\\\"))).encode()


def wrapper(script):
    return ("#!/bin/sh\nexport PYTHONDONTWRITEBYTECODE=1\n"
            f'exec /usr/bin/python3 {shlex.quote(str(script))} "$@"\n').encode()


def publish(root, previous, receipt, outputs):
    """Switch versions after installing the commands. Restore them on failure."""
    current = root / "current"
    target = "releases/" + receipt["release"]
    records = root / "installation.json"
    old = {}
    if records.is_symlink() or (records.exists() and not records.is_file()):
        raise ValueError(f"Unsafe receipt path {records}")
    if records.exists():
        old = json.loads(records.read_text())
        if not isinstance(old, dict) or previous != "releases/" + str(old.get("release")):
            raise ValueError("Previous installation and current link disagree")
        if previous == target:
            receipt["previous_release"] = old.get("previous_release")
    elif previous:
        raise ValueError("Missing receipt for the current release")
    receipt["outputs"] = {str(p): sha(data) for p, (data, _) in outputs.items()}
    saved = {}
    for p in [*outputs, records]:
        if p.is_symlink() or (p.exists() and not p.is_file()):
            raise ValueError(f"Unsafe destination {p}")
        if p.exists():
            data = p.read_bytes()
            # A legacy receipt knows the command, desktop file and icon by path.
            if p != records and old.get("outputs", {}).get(str(p)) != sha(data):
                legacy = "outputs" not in old and str(p) in [old.get(k) for k in ("command", "desktop", "icon")]
                if not legacy and receipt["outputs"][str(p)] != sha(data):
                    raise ValueError(f"Refusing to overwrite an unrelated or edited file at {p}")
            saved[p] = (data, p.stat().st_mode & 0o777)
        else:
            saved[p] = None
    changed = []
    try:
        for path, (data, mode) in outputs.items():
            atomic_write(path, data, mode)
            changed.append(path)
        atomic_write(records, (json.dumps(receipt, indent=2) + "\n").encode())
        changed.append(records)
        switch(current, target)
    except BaseException:
        for path in reversed(changed):
            if saved[path] is None:
                path.unlink(missing_ok=True)
            else:
                atomic_write(path, *saved[path])
        raise


def install(home, source, side_art):
    import fcntl

    validator = shutil.which("desktop-file-validate")
    if not validator:
        raise RuntimeError("Install desktop-file-utils and run install.py again")
    if any(ord(c) < 32 for c in str(home)):
        raise ValueError("HOME contains a control character")
    local = home / ".local"
    root = local / "share/exodos-launcher"
    releases = root / "releases"
    current = root / "current"
    binary = local / "bin/exodos-launcher"
    importer = local / "bin/exodos-import"
    desktop = local / "share/applications/exodos-launcher.desktop"
    icon = local / "share/icons/hicolor/512x512/apps/exodos-launcher.png"
    if root.is_symlink() or releases.is_symlink() or (current.exists() and not current.is_symlink()):
        raise ValueError(f"Unexpected installation layout in {root}")
    releases.mkdir(parents=True, exist_ok=True)
    with (root / "install.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = os.readlink(current) if current.is_symlink() else None
        release, files = release_from_source(source.resolve(), releases.resolve(), side_art)
        text = desktop_entry((release / desktop.name).read_text(), binary, icon)
        with tempfile.NamedTemporaryFile(suffix=".desktop", dir=root) as validation:
            validation.write(text)
            validation.flush()
            subprocess.run([validator, validation.name], check=True)
        outputs = {
            binary: (wrapper(current / "app.py"), 0o755),
            importer: (wrapper(current / "import_game.py"), 0o755),
            desktop: (text, 0o644),
            icon: ((release / icon.name).read_bytes(), 0o644),
        }
        for path in outputs:
            path.parent.mkdir(parents=True, exist_ok=True)
        receipt = dict(version=VERSION, release=release.name, previous_release=previous,
                       current=str(current), command=str(binary), importer=str(importer),
                       desktop=str(desktop), icon=str(icon), files=files)
        publish(root, previous, receipt, outputs)
    updater = shutil.which("update-desktop-database")
    if updater:
        try:
            subprocess.run([updater, desktop.parent], check=True)
        except (OSError, subprocess.CalledProcessError) as exc:
            print(f"Could not refresh the desktop menu. {exc}", file=sys.stderr)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument("--side-art", choices=("auto", "yes", "no"), default="auto",
                        help="Build fullscreen panels if possible (auto), require them (yes) or skip them (no)")
    args = parser.parse_args()
    if not sys.platform.startswith("linux") or os.getuid() == 0:
        parser.error("Run this on Linux as your normal desktop user, without sudo")
    try:
        result = install(Path.home(), SOURCE, args.side_art)
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Installation failed. {exc}\n")
    print(f"Installed eXoDOS Launcher {VERSION}\n{result['command']}\n{result['importer']}")
    print("Fullscreen side art " + ("enabled" if "side_art.so" in result["files"] else "disabled"))


if __name__ == "__main__":
    main()
