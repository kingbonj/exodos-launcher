#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Copy one trusted DOS directory or ZIP into a private launcher library."""

from __future__ import annotations

import argparse
from contextlib import nullcontext
from dataclasses import dataclass
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import shutil
import stat
import tempfile
import zipfile
import zlib

import core
import game_manager as gm


MAX_MEMBERS = 100_000
MAX_BYTES = 16 * 1024**3
DOS_NAME = re.compile(r"[A-Za-z0-9!$#_~@'-]{1,8}(?:\.[A-Za-z0-9!$#_~@'-]{1,3})?\Z")
EXTENSIONS = {".bat", ".com", ".exe"}


@dataclass(frozen=True)
class Member:
    path: PurePosixPath
    size: int
    directory: bool
    info: zipfile.ZipInfo | None = None


def safe_path(name):
    """Reject ambiguous paths before PurePosixPath can normalise them."""
    parts = name.split("/")
    if (len(parts) > 64 or any(p in ("", ".", "..") or not p.isprintable()
                              or any(c in p for c in '\\:"') for p in parts)):
        raise ValueError(f"Unsafe or ambiguous path: {name!r}")
    return PurePosixPath(*parts)


def zip_members(archive):
    for info in archive.infolist():
        name = info.orig_filename.replace("\\", "/")
        directory = name.endswith("/")
        path = safe_path(name.removesuffix("/"))
        mode = stat.S_IFMT(info.external_attr >> 16)
        if mode not in (0, stat.S_IFDIR if directory else stat.S_IFREG):
            raise ValueError(f"Links and special files are unsupported: {path}")
        if info.flag_bits & 1:
            raise ValueError(f"Encrypted ZIP member: {path}")
        yield Member(path, info.file_size, directory, info)


def folder_members(source):
    pending = [source]
    while pending:
        folder = pending.pop()
        for file in folder.iterdir():
            path = safe_path(file.relative_to(source).as_posix())
            status = file.lstat()
            directory = stat.S_ISDIR(status.st_mode)
            if directory:
                pending.append(file)
            elif not stat.S_ISREG(status.st_mode):
                raise ValueError(f"Links and special files are unsupported: {path}")
            yield Member(path, 0 if directory else status.st_size, directory)


def inventory(source, archive):
    """Use DOS case folding for both explicit entries and implicit parents."""
    rows = []
    paths = {}
    explicit = set()
    size = 0
    for item in zip_members(archive) if archive else folder_members(source):
        size += item.size
        if len(rows) >= MAX_MEMBERS or size > MAX_BYTES:
            raise ValueError("One import can contain up to 100,000 entries and 16 GiB")
        path = item.path
        if path in explicit:
            raise ValueError(f"Duplicate source entry: {path}")
        explicit.add(path)
        for part in (path, *path.parents[:-1]):
            key = part.as_posix().casefold()
            value = (part, part != path or item.directory)
            if paths.setdefault(key, value) != value:
                raise ValueError(f"Conflicting DOS paths in source: {path}")
        rows.append(item)
    if not any(not item.directory for item in rows):
        raise ValueError("The source contains no files")
    return rows, size


def open_local(source, item):
    """Open each component without following symlinks after preflight."""
    flags = os.O_RDONLY | os.O_NOFOLLOW
    parent = os.open(source, flags | os.O_DIRECTORY)
    try:
        for part in item.path.parts[:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
            os.close(parent)
            parent = child
        stream = os.fdopen(os.open(item.path.name, flags | os.O_NONBLOCK, dir_fd=parent), "rb")
    finally:
        os.close(parent)
    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
        stream.close()
        raise ValueError(f"Source file changed: {item.path}")
    return stream


def unpack(source, archive, rows, target, skip):
    for item in rows:
        dest = target.joinpath(*item.path.parts[skip:])
        if item.directory:
            dest.mkdir(parents=True, exist_ok=True)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        reader = archive.open(item.info) if archive else open_local(source, item)
        with reader as src, dest.open("xb") as out:
            remaining = item.size
            while remaining:
                data = src.read(min(1024**2, remaining))
                if not data:
                    raise ValueError(f"Incomplete source file: {item.path}")
                out.write(data)
                remaining -= len(data)
            if src.read(1):
                raise ValueError(f"Source grew during copy: {item.path}")


def configuration(directory, entry, config):
    if any(c in str(directory) for c in '"%\\') or not str(directory).isprintable():
        raise ValueError("The library path contains a character unsafe for DOSBox")
    if config:
        # A config can run arbitrary DOS commands. Read only an explicit,
        # trusted template, never discover or enable one from an archive.
        if not config.is_file() or config.stat().st_size > 1024**2:
            raise ValueError("Choose an existing --config file up to 1 MiB")
        text = config.read_text(encoding="utf-8-sig")
        sections = re.split(r"(?im)^\[autoexec\][ \t]*$", text)
        if len(sections) != 2 or "\0" in text:
            raise ValueError("--config requires one [autoexec] section in a UTF-8 file")
        mounts = re.findall(r"(?im)^[ \t]*@?(?:img)?mount[ \t]+c\b[^\n]*", sections[1])
        if len(mounts) != 1 or not re.fullmatch(
                r'(?i)[ \t]*@?mount[ \t]+c[ \t]+"(?-i:\{game_dir\})"[ \t]*', mounts[0]):
            raise ValueError('In [autoexec], use exactly one C mount: mount c "{game_dir}"')
        text = text.replace("{game_dir}", str(directory))
        if len(text.encode("utf-8")) > 1024**2:
            raise ValueError("The expanded configuration exceeds 1 MiB")
        return text

    if any(not DOS_NAME.fullmatch(part) for part in entry.parts):
        raise ValueError("Use a DOS 8.3 entry path or provide a trusted --config with DOS aliases")
    lines = [
        "[sdl]", "fullscreen=false", "fullresolution=desktop", "output=openglnb",
        "", "[render]", "aspect=true", "", "[cpu]", "cycles=auto",
        "", "[sblaster]", "sbtype=sb16", "sbbase=220", "irq=7", "dma=1", "hdma=5",
        "", "[autoexec]", "@echo off", f'mount c "{directory}"', "c:",
    ]
    lines.extend("cd " + p for p in entry.parts[:-1])
    lines.append(("call " if entry.suffix.casefold() == ".bat" else "") + entry.name)
    return "\n".join(lines + ["exit", ""])


def vacant(manager, ident, name):
    """Check again under the same locks used for removal and recovery."""
    root = manager.library
    legacy = manager.home / "Games/Duke Nukem 3D"
    if (ident.casefold() == "duke3d" and root == manager.home / "Games/eXoDOS"
            and (legacy / "dosbox.conf").is_file() and (legacy / "Duke3D").is_dir()):
        raise ValueError("The legacy installation already uses the ID Duke3D")
    for folder in ("eXoDOS", "launchers"):
        parent = manager._check(root / folder)
        if parent.exists() and any(p.name.casefold() == ident.casefold() for p in parent.iterdir()):
            raise ValueError(f"Already installed or reserved: {parent / ident}")
    shortcut = manager._check(root / (name + ".desktop"))
    if shortcut.exists():
        raise ValueError(f"A shortcut already exists for {name!r}")
    for row in manager.list_removed():
        if row["id"].casefold() == ident.casefold() and (row["restore_available"] or row["keep_settings"]):
            raise ValueError(f"Restore {ident} under Removed games or choose a different ID")
    index, _ = manager._index()
    if index is None:
        index = {"version": 1, "before": None, "games": {}, "packages": {}}
    if any(key.casefold() == ident.casefold() for key in index["games"]):
        raise ValueError(f"The storage index already contains {ident}")
    if any(game.get("title") == name for game in index["games"].values()):
        raise ValueError(f"The library already contains a title named {name!r}")
    return index


def launcher_files(dest, root, ident, name, text):
    launcher = root / "launchers" / ident
    receipt = {
        "id": ident, "name": name, "game_directory": str(root / "eXoDOS" / ident),
        "launcher": str(launcher / "launch.sh"), "desktop_launcher": str(root / (name + ".desktop")),
        "default_sound": "original",
    }
    helper = Path(__file__).resolve().with_name("storage.py")
    script = f"""#!/bin/sh
set -eu
export EXODOS_LIBRARY={shlex.quote(str(root))}
helper="$HOME/.local/share/exodos-launcher/current/storage.py"
if [ ! -f "$helper" ]; then helper={shlex.quote(str(helper))}; fi
exec /usr/bin/python3 "$helper" --direct {shlex.quote(ident)} "$@"
"""
    (dest / "launch.sh").write_text(script, encoding="utf-8")
    (dest / "launch.sh").chmod(0o700)
    (dest / "dosbox.conf").write_text(text, encoding="utf-8")
    (dest / "managed-media").touch()
    (dest / "installation.json").write_bytes(gm._json(receipt))


def install(manager, args, archive, rows, skip, text, entry):
    root = manager.library
    directory = root / "eXoDOS" / args.id
    launcher = root / "launchers" / args.id
    manager._mkdir(root)
    with tempfile.TemporaryDirectory(prefix=".import-", dir=root) as temp:
        data = Path(temp) / "data"
        files = Path(temp) / "launcher"
        data.mkdir(mode=0o700)
        files.mkdir(mode=0o700)
        unpack(args.source, archive, rows, data, skip)
        launcher_files(files, root, args.id, args.name, text)
        # Discovery also checks the game folder and sound menu. A bad CD
        # command in a custom config must not leave an invisible installation.
        test_game = core.Game(args.id, args.name, data, files / "dosbox.conf", root, ("original",))
        core._supported(test_game)
        # Keep the potentially long decompression outside the library lock.
        with manager._locked(directory):
            index = vacant(manager, args.id, args.name)
            for parent in (directory.parent, launcher.parent, manager.index_path.parent):
                manager._mkdir(parent)
            index["games"][args.id] = {
                "title": args.name, "profile": "local",
                "entrypoints": [entry.as_posix()] if entry else [],
            }
            moved = []
            try:
                for src, dest in ((data, directory), (files, launcher)):
                    if gm._exists(dest):
                        raise ValueError(f"Import destination in use: {dest}")
                    src.rename(dest)
                    moved.append((src, dest))
                gm._atomic(manager.index_path, gm._json(index))
            except BaseException:
                for src, dest in reversed(moved):
                    dest.rename(src)
                raise


def run(args):
    source = args.source
    if source.is_symlink() or not (source.is_dir() or source.is_file()):
        raise ValueError("Choose an existing DOS directory or ZIP, not a symbolic link")
    with (nullcontext(None) if source.is_dir() else zipfile.ZipFile(source)) as archive:
        rows, size = inventory(source, archive)
        candidates = {str(r.path).casefold(): r.path for r in rows
                      if not r.directory and r.path.suffix.casefold() in EXTENSIONS}
        if args.list:
            for key in sorted(candidates):
                print(candidates[key])
            if not candidates:
                print("No .EXE, .COM or .BAT found. Check the source or use --config.")
            return
        gm._identifier(args.id)
        if not args.name.strip() or not args.name.isprintable() or any(c in args.name for c in "/\\"):
            raise ValueError("Choose a nonempty, printable title without slashes")
        manager = gm.GameManager()
        root = manager.library
        if root.resolve().is_relative_to(source.resolve()):
            raise ValueError("Choose a source that does not contain the library")
        vacant(manager, args.id, args.name)
        tops = {r.path.parts[0] for r in rows}
        skip = int(len(tops) == 1 and next(iter(tops)).casefold() == args.id.casefold()
                   and any(len(r.path.parts) > 1 for r in rows))
        entry = None
        if args.entry:
            match = candidates.get(args.entry.replace("\\", "/").casefold())
            if match is None:
                raise ValueError("No matching .EXE, .COM or .BAT. Use SOURCE --list to see entry paths")
            entry = PurePosixPath(*match.parts[skip:])
        directory = root / "eXoDOS" / args.id
        text = configuration(directory, entry, args.config)
        base = next(p for p in (root, *root.parents) if p.exists())
        if shutil.disk_usage(base).free < size + 32 * 1024**2:
            raise ValueError("Insufficient free space for this copy plus 32 MiB")
        print(f"{args.name} ({args.id})  {size:,} bytes\nDestination: {directory}")
        if args.dry_run:
            print("Dry run. No files copied. Proposed dosbox.conf follows.\n\n" + text)
            return
        install(manager, args, archive, rows, skip, text, entry)
        print("Imported. Open the launcher or press Ctrl+R to refresh the library.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("source", type=Path, metavar="SOURCE")
    parser.add_argument("--id", help="Unique library ID, e.g. MyGame")
    parser.add_argument("--name", help="Display title")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--list", action="store_true", help="Show relative DOS entry paths without importing")
    modes.add_argument("--entry", help="One relative 8.3 .EXE, .COM or .BAT path from --list")
    modes.add_argument("--config", type=Path, help='Trusted UTF-8 DOSBox file with mount c "{game_dir}"')
    parser.add_argument("--dry-run", action="store_true", help="Inspect the proposed import without writing files")
    args = parser.parse_args(argv)
    if not args.list and not (args.id and args.name and (args.entry or args.config)):
        parser.error("Import requires --id, --name and either --entry or --config")
    try:
        run(args)
    except (ValueError, OSError, RuntimeError, zipfile.BadZipFile, zlib.error, EOFError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
