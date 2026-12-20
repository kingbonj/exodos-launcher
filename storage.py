# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline optical media for DOSBox. Writable game files never enter a session cache."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

CHUNK = 1024 * 1024
MIB = 1024 ** 2
SHARED = "Shared CD folder"
PROFILES = {
    "installed": "Installed data",
    "local": "Local install",
    "disc": "Compressed disc",
    "folder": "Compact CD folder",
    "original": "Original disc",
}

def _root(game):
    return game.working_directory / "storage"

def _catalogue(game):
    path = _root(game) / "index.json"
    if not path.is_file():
        # Normal unmanaged installations are still supported.
        if (game.config.parent / "managed-media").exists():
            raise RuntimeError("Storage index is missing. Restore it before starting this game.")
        return None, None
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("version") != 1:
        raise ValueError("Unknown storage format. Restore the matching launcher and index.")
    entry = data["games"].get(game.id)
    if not entry and (game.config.parent / "managed-media").exists():
        raise ValueError("Game missing from the storage index.")
    return data, entry

def _safe(root, name):
    if not isinstance(name, str) or not name or "\\" in name or any(c in name for c in "\r\n\""):
        raise ValueError("Unsafe media path")
    p = Path(name)
    if p.is_absolute() or ".." in p.parts or p.as_posix() != name or name == ".":
        raise ValueError("Unsafe media path")
    value = root / p
    if value.is_symlink() or not value.resolve().is_relative_to(root.resolve()):
        raise ValueError("Media path outside its folder")
    return value

def preferred_sound(game, preference=None):
    """Keep explicit choices ahead of the installer's per-title default."""
    if isinstance(preference, dict) and preference.get("sound") in game.sounds:
        return preference["sound"]
    try:
        receipt = json.loads((game.config.parent/"installation.json").read_text(encoding="utf-8"))
        if (isinstance(receipt, dict) and receipt.get("id") == game.id
                and receipt.get("default_sound") == "gravis" and "gravis" in game.sounds):
            return "gravis"
    except (OSError, ValueError):
        pass
    return "original"

def _choice(game):
    return _safe(_root(game) / "options", game.id + ".original")

def has_original(game):
    _, entry = _catalogue(game)
    return bool(entry and entry["profile"] in ("installed", "folder"))

def uses_original(game):
    return has_original(game) and _choice(game).is_file()

def set_original(game, enabled):
    if not has_original(game):
        raise ValueError("This game does not have an alternate disc layout.")
    target = _choice(game)
    if target.parent.is_symlink():
        raise ValueError("The storage options folder has changed.")
    if enabled:
        target.parent.mkdir(mode=0o700, exist_ok=True)
        target.touch(mode=0o600, exist_ok=True)
    else:
        target.unlink(missing_ok=True)

def _mode(game, entry, original=None):
    profile = entry["profile"]
    if profile in ("installed", "folder") and (original if original is not None else _choice(game).is_file()):
        return "original"
    return profile

def _label(game, index, entry):
    mode = _mode(game, entry)
    if mode == "folder" and len(index["packages"][entry["package"]]["users"]) > 1:
        return SHARED
    return PROFILES[mode]

def status(game):
    try:
        index, entry = _catalogue(game)
        return _label(game, index, entry) if entry else ""
    except (OSError, KeyError, ValueError, RuntimeError, TypeError):
        return "Check storage"

def _usage(*paths):
    total, seen = 0, set()
    for base in paths:
        if not base.exists():
            continue
        for p in (base, *base.rglob("*")) if base.is_dir() else (base,):
            try:
                s = p.lstat()
            except FileNotFoundError:
                continue
            key = (s.st_dev, s.st_ino)
            if key in seen:
                continue
            seen.add(key)
            total += s.st_blocks * 512 if hasattr(s, "st_blocks") else s.st_size
    return total

def snapshot(game):
    index, entry = _catalogue(game)
    if not entry:
        return None
    pack = index["packages"].get(entry.get("package"))
    shared = len(pack["users"]) if pack and len(pack["users"]) > 1 else 0
    local = _usage(game.directory, game.config.parent)
    media = _usage(_safe(_root(game), pack["file"])) if pack else 0
    mode = _mode(game, entry)
    detail = {
        "local": "This game runs from its writable installation without a CD.",
        "installed": "Game data is installed locally. The full CD is available here if you need it.",
        "disc": "DOSBox mounts the original disc layout from a lossless local package.",
        "original": "The next launch uses all original disc files, including any additional tracks.",
        "folder": "DOSBox reads selected files from the CD folder. The full disc is available offline.",
    }[mode]
    if mode == "folder" and shared:
        detail = "The Duke add-ons use the same original support file. Each has its own saves and settings."
    if game.id in ("ALIENS","7thguest","Descnt2V"):
        detail = "Both original discs mount together. Press Ctrl+F4 when the game asks for the other disc."
    elif entry.get("menu_disc"):
        detail = "The original DOS menu can load the disc for each edition or soundtrack from a temporary drive."
    return dict(title=game.name, mode=_label(game,index,entry), detail=detail, before=index["before"],
                baseline_note=index.get("baseline_note",""),
                current=_usage(game.working_directory), game_bytes=local+(0 if shared else media),
                shared_bytes=media if shared else 0, shared_count=shared, count=len(index["games"]),
                folder=str(game.directory))

def _pack_path(game, pack):
    path = _safe(_root(game), pack["file"])
    if not path.is_file() or path.stat().st_size != pack["size"]:
        raise RuntimeError("Local disc package missing or incomplete. Restore " + path.name + " before playing.")
    return path

def verify(game, progress=None):
    """Check all package hashes, game entry points and config mount lines. Never hash user saves."""
    index, entry = _catalogue(game)
    if not entry:
        raise ValueError("There is no managed library here.")
    errors = []
    files = done = 0
    total = sum(p["size"] for p in index["packages"].values())
    root = game.working_directory
    for ident, item in index["games"].items():
        try:
            conf = _safe(root / "launchers", ident) / "dosbox.conf"
            directory = _safe(root / "eXoDOS", ident)
            if not directory.is_dir() or not conf.is_file():
                raise ValueError("Game folder or DOSBox configuration is missing")
            if item.get("mount") and item["mount"] not in conf.read_text().splitlines():
                raise ValueError("The CD mount in dosbox.conf has changed")
            if item.get("package") and ident not in index["packages"][item["package"]]["users"]:
                raise ValueError("Unexpected disc association")
            for name in item.get("entrypoints", []):
                if not _safe(directory,name).is_file():
                    errors.append(ident + " missing " + name)
                else:
                    files += 1
        except (OSError, ValueError, KeyError) as e:
            errors.append(ident + " — " + str(e))
    for pack in index["packages"].values():
        start = done
        try:
            src = _pack_path(game, pack)
            sha = hashlib.sha256()
            with src.open("rb") as f:
                while block := f.read(CHUNK):
                    sha.update(block)
                    done += len(block)
                    if progress and (done-start) % (8*CHUNK) == 0:
                        progress(done,total,src.name)
            if sha.hexdigest() != pack["sha256"]:
                raise ValueError("Package checksum failed")
            files += 1
        except (OSError, ValueError, RuntimeError) as e:
            errors.append(pack["file"] + " — " + str(e))
        done = start + pack["size"]
        if progress:
            progress(done,total,pack["file"])
    return dict(files=files,bytes=total,errors=errors)

def _write_stream(stream, target, size, expected, sector=2048, skip=0):
    target.parent.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256()
    left = size
    with target.open("xb") as dst:
        while left:
            count = min(left, CHUNK)
            if skip:
                width = ((count+2047)//2048)*sector
                raw = stream.read(width)
                if len(raw) != width:
                    raise ValueError("Incomplete disc sector")
                block = b"".join(raw[j+skip:j+skip+2048] for j in range(0,width,sector))[:count]
            else:
                block = stream.read(count)
            if len(block) != count:
                raise ValueError("Truncated disc data")
            dst.write(block)
            h.update(block)
            left -= count
    if h.hexdigest() != expected:
        raise ValueError("Disc data failed verification for " + target.name)
    target.chmod(0o400)

def prepare(game, workdir, *, original=None):
    """Resolve a session's D drive. Its caller owns the private scratch directory."""
    text = game.config.read_text(encoding="utf-8", errors="replace")
    index, entry = _catalogue(game)
    if not entry or entry["profile"] == "local":
        return text
    mount = entry["mount"]
    if text.splitlines().count(mount) != 1 or not mount.lower().startswith("imgmount d "):
        raise ValueError("Unexpected CD mount. Check the storage settings before starting this game.")
    mode = _mode(game,entry,original)
    if mode == "installed":
        return text.replace(mount,"",1)
    pack = index["packages"][entry["package"]]
    source = _pack_path(game, pack)
    workdir = Path(workdir)
    if any(ch in str(workdir) for ch in '"\n\r'):
        raise ValueError("Invalid temporary folder")
    folder = workdir / "disc"
    folder.mkdir(parents=True, mode=0o700)
    with zipfile.ZipFile(source) as z:
        if sorted(z.namelist()) != sorted(pack["entries"]):
            raise ValueError("Unexpected disc contents")
        if mode == "folder":
            spec = pack["folder"]
            label = spec["label"]
            if not re.fullmatch(r"[A-Za-z0-9_]{1,11}",label):
                raise ValueError("Invalid volume label")
            if (spec["sector"],spec["skip"]) not in ((2352,16),(2048,0)):
                raise ValueError("Unexpected sector layout")
            with z.open(spec["image"]) as f:
                for row in spec["files"]:
                    if row["offset"] < f.tell() or f.seek(row["offset"]) != row["offset"]:
                        raise ValueError("Invalid disc file position")
                    _write_stream(f,_safe(folder,row["path"]),row["size"],row["sha256"],spec["sector"],spec["skip"])
            replacement = f'mount d "{folder}" -t cdrom -label {label}'
        else:
            for name, info in pack["entries"].items():
                if z.getinfo(name).file_size != info["size"]:
                    raise ValueError("Unexpected image size")
                with z.open(name) as f:
                    _write_stream(f,_safe(folder,name),info["size"],info["sha256"])
            old = str(_safe(game.directory,entry["media_dir"])) + os.sep
            replacement = mount.replace(old,str(folder)+os.sep)
            if replacement == mount or not all(Path(n).is_file() and Path(n).parent == folder
                    for n in re.findall(r'"([^"]+)"',replacement)):
                raise ValueError("Could not resolve all original discs")
            # Some original DOS menus load an alternate audio CD mid-session.
            # Keep the verified images visible to those batches as a DOS drive.
            menu = entry.get("menu_disc")
            if menu is not None:
                if menu not in ("menu","swap") or re.search(r"(?im)^\s*@?(?:img)?mount\s+y\s", text):
                    raise ValueError("Invalid menu disc mapping")
                replacement = f'mount y "{folder}"' + ("\n"+replacement if menu == "swap" else "")
    return text.replace(mount,replacement,1)


def needs_preparation(game):
    _, entry = _catalogue(game)
    return bool(entry and _mode(game,entry) in ("folder","disc","original"))

def _session_parent(size):
    # Use volatile memory when there is room. On small or busy systems prefer disk.
    for base in (Path("/tmp"), Path.home()/".cache"):
        if base == Path("/tmp"):
            try:
                mem = Path("/proc/meminfo").read_text()
                available = int(re.search(r"MemAvailable:\s*(\d+)",mem).group(1))*1024
                if available < size + 768*MIB:
                    continue
            except (OSError, ValueError, AttributeError):
                continue
        parent = base / ("exodos-media-" + str(os.getuid()))
        try:
            parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            stat = parent.lstat()
            if parent.is_symlink() or not parent.is_dir() or stat.st_uid != os.getuid() or stat.st_mode & 0o077:
                continue
            if shutil.disk_usage(parent).free >= size + 96*MIB:
                return parent
        except OSError:
            continue
    raise OSError(f"Need approximately {size//MIB+96} MiB free for this session's disc files.")

def _clean_orphans(parent):
    # Only a private disposable disc directory is eligible. Its lock is held by
    # DOSBox itself so closing or restarting the launcher cannot evict live media.
    import fcntl
    for old in parent.glob("play-*"):
        if old.is_symlink() or not old.is_dir():
            continue
        try:
            with (old/".session").open("rb") as f:
                fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
                if f.read(32)==b"exodos-readonly-session":
                    shutil.rmtree(old)
        except OSError:
            continue

class Session:
    """Owns only read-only CD files. The original writable C drive stays in place."""
    def __init__(self, game):
        self.game = game
        self.path = None
        self.lock = None
        self.text = None
        index, entry = _catalogue(game)
        if not entry or entry["profile"] == "local":
            return
        mode = _mode(game,entry)
        if mode == "installed":
            self.text = prepare(game,None,original=False)
            return
        pack = index["packages"][entry["package"]]
        sizes = pack["folder"]["files"] if mode=="folder" else pack["entries"].values()
        parent = _session_parent(sum(p["size"] for p in sizes))
        _clean_orphans(parent)
        import fcntl
        self.path = Path(tempfile.mkdtemp(prefix="play-",dir=parent))
        try:
            self.lock = (self.path/".session").open("xb")
            fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            self.lock.write(b"exodos-readonly-session")
            self.lock.flush()
            self.text = prepare(game,self.path,original=mode=="original")
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.path is not None:
            shutil.rmtree(self.path,ignore_errors=True)
            self.path = None
        if self.lock is not None:
            self.lock.close()
            self.lock = None

    def detach(self, process):
        # When quitting with a game running, wait only for that child's pidfd.
        # On older kernels the next launch collects the released workspace.
        if self.lock is not None:
            try:
                with os.fdopen(os.pidfd_open(process.pid),"rb",buffering=0) as pid:
                    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--finish",
                                      str(pid.fileno()),str(self.lock.fileno()),str(self.path)],
                                     pass_fds=(pid.fileno(),self.lock.fileno()),start_new_session=True,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            except (AttributeError,OSError,ValueError):
                if process.poll() is not None:
                    self.close()
                    return
            self.lock.close()
            self.lock = None
            self.path = None

def _finish(pidfd, lockfd, folder):
    import select
    parent = "exodos-media-" + str(os.getuid())
    folder = Path(folder)
    if (folder.parent not in (Path("/tmp")/parent,Path.home()/".cache"/parent)
            or not folder.name.startswith("play-") or folder.is_symlink()
            or not os.path.samestat(os.fstat(lockfd),(folder/".session").stat())):
        raise ValueError("Unexpected session")
    poll = select.poll()
    poll.register(pidfd,select.POLLIN)
    poll.poll()
    shutil.rmtree(folder,ignore_errors=True)

def _direct(ident, arguments):
    from core import discover_games, LaunchManager, load_preferences
    game = next((g for g in discover_games() if g.id == ident),None)
    if not game:
        raise RuntimeError("This title is no longer installed.")
    from app import game_for_edition
    manager = LaunchManager()
    settings = load_preferences().get(game.id)
    settings = settings if isinstance(settings, dict) else {}
    game = game_for_edition(game, settings.get("edition"))
    fullscreen = settings.get("fullscreen")
    if not isinstance(fullscreen, bool):
        fullscreen = bool(re.search(r"(?im)^fullscreen\s*=\s*true\s*$", game.config.read_text()))
    try:
        sound = preferred_sound(game, settings)
        p = manager.launch(game,sound,fullscreen,extra_args=arguments)
        return p.wait()
    finally:
        manager.poll()
        manager.shutdown()

if __name__ == "__main__":
    if len(sys.argv)==5 and sys.argv[1]=="--finish":
        _finish(int(sys.argv[2]),int(sys.argv[3]),sys.argv[4])
    elif len(sys.argv)>=3 and sys.argv[1]=="--direct":
        try:
            sys.exit(_direct(sys.argv[2],sys.argv[3:]))
        except Exception as e:
            print(str(e),file=sys.stderr)
            if os.environ.get("DISPLAY") and shutil.which("zenity"):
                subprocess.run(["zenity","--error","--no-markup","--text",str(e)])
            sys.exit(1)
    else:
        raise SystemExit("Use the eXoDOS launcher to open a game.")
