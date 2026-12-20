# SPDX-License-Identifier: GPL-3.0-or-later
"""Native eXoDOS catalogue, sound-profile adapter and DOSBox process manager.

Only installed, explicitly supplied sound branches are offered. Game archives,
saves and base DOSBox configs are never rewritten by this module.
"""
from __future__ import annotations

from dataclasses import dataclass, replace, field
import artwork
import storage
import native_sound
try:
    import gus_setup
except ImportError:
    gus_setup = None
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import time
import uuid

try:
    import fcntl
except ImportError:  # Allows catalogue/plan tests on the Windows build host.
    fcntl = None

SOUND_LABELS = {"original": "Original game settings", "creative": "Creative Sound Blaster", "gravis": "Gravis Ultrasound"}


@dataclass(frozen=True)
class Game:
    id: str
    name: str
    directory: Path
    config: Path
    working_directory: Path
    sounds: tuple[str, ...]
    note: str = ""


def _state_dir(value=None):
    return Path(value) if value is not None else Path(os.environ.get("XDG_STATE_HOME", Path.home()/".local/state"))/"exodos-launcher"


def _atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name+".new-"+uuid.uuid4().hex)
    try:
        temporary.write_bytes(data)
        if path.exists(): temporary.chmod(path.stat().st_mode & 0o777)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _read_object(path):
    """A truncated, malformed or wrong-shaped optional state file is empty."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError, UnicodeError):
        return {}


def load_preferences(state_dir=None):
    return _read_object(_state_dir(state_dir)/"preferences.json")


def save_preferences(values, state_dir=None, *, merge=False):
    directory = _state_dir(state_dir)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory/"preferences.lock").open("a+") as lock:
        if fcntl is not None:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        if merge:
            values = {**load_preferences(directory), **values}
        _atomic(directory/"preferences.json", (json.dumps(values, indent=2)+"\n").encode())


def _case(path):
    """Resolve DOS case-insensitive paths using their real Linux spelling."""
    path = Path(path)
    if path.exists(): return path
    if path.name in ("", "."): return path
    parent = _case(path.parent)
    if parent.is_dir():
        candidates = [p for p in parent.iterdir() if p.name.casefold() == path.name.casefold()]
        if len(candidates) == 1: return candidates[0]
    return parent/path.name


def _dos_path(current, text, root):
    text = text.strip().strip('"').replace("\\", "/")
    if re.match(r"^[A-Za-z]:", text):
        if text[0].casefold() != "c": raise ValueError("Sound profile refers to a drive other than C:")
        text = text[2:]
        current = root
    candidate = (root/text.lstrip("/")) if text.startswith("/") else current/text
    candidate = _case(candidate.resolve())
    if not candidate.resolve().is_relative_to(root.resolve()):
        raise ValueError("Sound profile leaves its installed game directory")
    return candidate


def _batch_context(game):
    """Return (run.bat, autoexec line index) for the supplied sound selector."""
    config = game.config.read_text(encoding="utf-8", errors="replace")
    parts = re.split(r"(?im)^\[autoexec\]\s*$", config, maxsplit=1)
    if len(parts) != 2: return None
    current = game.directory
    for number, line in enumerate(parts[1].splitlines()):
        command = line.strip().lstrip("@")
        cd = re.fullmatch(r"cd\s*(\.\.|\s+.+)", command, re.I)
        if cd:
            destination = _dos_path(current, cd.group(1), game.directory)
            if destination.is_dir(): current = destination
        run = re.fullmatch(r"(?:call\s+)?run(?:\.bat)?", command, re.I)
        if run:
            path = _case(current/"run.bat")
            if path.is_file(): return path, number
    return None


def _read_batch(path):
    return path.read_bytes().decode("cp437").replace("\r\r\n", "\n").replace("\r\n", "\n")


def _labels(text):
    lines = text.splitlines()
    labels = {}
    for index, line in enumerate(lines):
        label = re.fullmatch(r"\s*:([\w!]+)\s*", line)
        if label: labels[label.group(1).upper()] = index
    return lines, labels


def _direct_profiles(game):
    """The original Duke install launches EXE directly, without run.bat."""
    for parent in (game.directory, *[p for p in game.directory.iterdir() if p.is_dir()]):
        destination = _case(parent/"DUKE3D.CFG")
        if not destination.is_file(): continue
        candidates = {sound: _case(parent/folder/"DUKE3D.CFG") for sound, folder in (("creative", "SB16"), ("gravis", "GUS"))}
        return destination, {sound: path for sound, path in candidates.items() if path.is_file()}
    return None


def _supported(game):
    if native_sound.direct_supported(game) or (gus_setup is not None and game.id in gus_setup.SUPPORTED):
        return ("original", "gravis")
    context = _batch_context(game)
    if context:
        result = ["original"]
        for sound in ("creative", "gravis"):
            try:
                if native_sound.branch(game,context[0],sound) is not None:
                    result.append(sound)
            except (OSError, ValueError):
                pass
        return tuple(result)
    profiles = _direct_profiles(game)
    return ("original", *profiles[1].keys()) if profiles else ("original",)


def _sound_note(game, sounds):
    specific = native_sound.note(game.id) or (gus_setup.note(game.id) if gus_setup is not None else "")
    if specific:
        return specific
    if len(sounds) == 1: return "Uses the game's installed sound settings."
    generic_cfg = any(p.is_file() and p.suffix.casefold() == ".cfg" and p.name.casefold() != "duke3d.cfg" and any(part.casefold() in {"sb16", "gus"} for part in p.relative_to(game.directory).parts[:-1]) for p in game.directory.rglob("*"))
    if generic_cfg:
        return "Changing cards applies this game's preset and may reset its controls; Original game settings keeps your current setup. A backup is kept before switching."
    return "Sound choices use the game's supplied eXoDOS profiles. Settings are backed up before switching cards."


GAME_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9!+._-]{0,127}\Z")


def library_root(home=None):
    """Use a dedicated library under HOME. An explicit home isolates test fixtures."""
    if home is not None:
        return Path(home)/"Games/eXoDOS"
    home = Path.home()
    setting = os.environ.get("EXODOS_LIBRARY")
    if not setting:
        cfg = Path(os.environ.get("XDG_CONFIG_HOME") or home/".config")/"exodos-launcher/library-path"
        try:
            setting = cfg.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            pass
    path = Path(setting).expanduser() if setting else home/"Games/eXoDOS"
    if (not path.is_absolute() or path == home or ".." in path.parts
            or not path.is_relative_to(home) or any(c in str(path) for c in '\n\r"\x00')
            or path.resolve() != path):
        raise ValueError("Choose a dedicated absolute library path under your home directory without symlinks.")
    return path


def discover_games(home=None):
    library = library_root(home)
    home = Path(home) if home is not None else Path.home()
    found = {}
    for receipt in sorted((library/"launchers").glob("*/installation.json")):
        try:
            item = json.loads(receipt.read_text(encoding="utf-8"))
            directory = Path(item["game_directory"])
            config = receipt.parent/"dosbox.conf"
            ident, name = item["id"], item["name"]
            if (not isinstance(ident, str) or not GAME_ID.fullmatch(ident)
                    or not isinstance(name, str) or not name.strip() or not name.isprintable()
                    or ident != receipt.parent.name or directory != library/"eXoDOS"/ident
                    or not directory.is_dir() or not config.is_file()
                    or any(path.resolve() != path.absolute() for path in (directory, receipt, config))):
                continue
            game = Game(ident, name, directory, config, library, ("original",))
            sounds = _supported(game)
            note = _sound_note(game, sounds)
            found[game.id] = Game(game.id, game.name, game.directory, game.config, game.working_directory, sounds, note)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            continue
    original = home/"Games/Duke Nukem 3D"
    if (library == home/"Games/eXoDOS" and "Duke3D" not in found
            and (original/"dosbox.conf").is_file() and (original/"Duke3D").is_dir()):
        game = Game("Duke3D", "Duke Nukem 3D (1996)", original/"Duke3D", original/"dosbox.conf", original, ("original",))
        found[game.id] = Game(game.id, game.name, game.directory, game.config, game.working_directory, _supported(game), "The original Duke Nukem 3D installation.")
    return sorted(found.values(), key=lambda g: g.name.casefold())


def _set_option(config, section, key, value):
    lines = config.splitlines()
    current = None
    insertion = None
    for i, line in enumerate(lines):
        match = re.fullmatch(r"\s*\[([^]]+)\]\s*", line)
        if match:
            if current == section.casefold() and insertion is not None:
                lines.insert(i, f"{key}={value}")
                return "\n".join(lines)+"\n"
            current = match.group(1).casefold()
            if current == section.casefold(): insertion = i+1
        elif current == section.casefold() and re.match(r"\s*"+re.escape(key)+r"\s*=", line, re.I):
            lines[i] = f"{key}={value}"
            return "\n".join(lines)+"\n"
    if insertion is not None: lines.append(f"{key}={value}")
    else: lines.extend([f"[{section}]", f"{key}={value}"])
    return "\n".join(lines)+"\n"


def _merge_duke_sound(current, profile):
    """Keep bindings, video, player name and every non-audio CFG section."""
    try:
        source = profile.decode("cp437")
        existing = current.decode("cp437")
    except UnicodeError:
        return profile
    pattern = r"(?ims)^\[Sound Setup\][ \t]*\r*\n.*?(?=^\[|\Z)"
    sound = re.search(pattern, source)
    if not sound: raise ValueError("Supplied Duke sound profile has no [Sound Setup] section")
    ending = "\r\r\n" if "\r\r\n" in existing else ("\r\n" if "\r\n" in existing else "\n")
    replacement = re.sub(r"\r*\n", "\n", sound.group(0)).replace("\n", ending)
    if re.search(pattern, existing):
        return re.sub(pattern, lambda _: replacement, existing, count=1).encode("cp437")
    return (existing.rstrip()+ending+ending+replacement).encode("cp437")


@dataclass
class LaunchPlan:
    config_text: str
    batch_text: str | None
    copies: list[tuple[Path, Path]]
    deletes: list[Path]
    wrapper_drive: str | None = None
    batch_files: dict[str, str] = field(default_factory=dict)


def build_plan(game, sound="original", fullscreen=False, wrapper_directory=None):
    if sound not in game.sounds: raise ValueError("This game has no supplied "+SOUND_LABELS.get(sound, sound)+" profile")
    config = game.config.read_text(encoding="utf-8", errors="replace")
    config = _set_option(config, "sdl", "fullscreen", "true" if fullscreen else "false")
    if sound == "original": return LaunchPlan(config, None, [], [])
    setup_route = gus_setup is not None and game.id in gus_setup.SUPPORTED
    hybrid = game.id in native_sound.HYBRID or setup_route
    def configured(section,key,default):
        match=re.search(r"(?ims)^\["+re.escape(section)+r"\]\s*$(.*?)(?=^\[|\Z)",config)
        option=re.search(r"(?im)^\s*"+re.escape(key)+r"\s*=\s*([^\r\n#;]+)",match.group(1)) if match else None
        return option.group(1).strip() if option else default
    sbtype = "sb16" if sound=="creative" else configured("sblaster","sbtype","sb16") if hybrid else "none"
    for section,key,value in [("midi","mididevice","none"),("sblaster","sbtype",sbtype),("gus","gus","true" if sound=="gravis" else "false")]:
        config=_set_option(config,section,key,value)
    if sound=="creative":
        for key,value in {"sbbase":"220","irq":"7","dma":"1","hdma":"5"}.items(): config=_set_option(config,"sblaster",key,value)
    else:
        for key,value in {"gusbase":"240","gusirq":"5","gusdma":"3"}.items(): config=_set_option(config,"gus",key,configured("gus",key,value))
    bank=_case(game.directory/"ULTRASND")
    prelude=""
    if sound=="gravis" and bank.is_dir():
        config=_set_option(config,"gus","ultradir",r"C:\ULTRASND")
        prelude=r"set ULTRADIR=C:\ULTRASND"+"\n"+r"set PATH=%PATH%;C:\ULTRASND"+"\n"
    if sound=="gravis" and setup_route:
        return LaunchPlan(gus_setup.build(game,config),None,[],[])
    if sound=="gravis" and native_sound.direct_supported(game):
        return LaunchPlan(native_sound.direct_config(game,config),None,[],[])
    context=_batch_context(game)
    if context is None:
        direct=_direct_profiles(game)
        if not direct or sound not in direct[1]: raise ValueError("The supplied sound profile could not be found")
        return LaunchPlan(config,None,[(direct[1][sound],direct[0])],[])
    selection=native_sound.branch(game,context[0],sound)
    if selection is None: raise ValueError("The supplied sound branch could not be found")
    for key,value in selection.options.items():
        section="gus" if key.startswith("gus") else "sblaster"
        config=_set_option(config,section,key,value)
    lines=selection.lines
    _,labels=_labels("\n".join(lines))
    if "N" in labels:
        lines=["goto N" if re.fullmatch(r"\s*@?choice\s*",line,re.I) else line for line in lines]
    lines=[re.sub(r'(?i)mididevice=(?:default|auto|mt32|fluidsynth)',"mididevice=none",line) for line in lines]
    drives={m.group(1).upper() for m in re.finditer(r"(?im)^\s*@?(?:imgmount|mount)\s+([a-z])\s",config)}
    drive=next((letter for letter in "YXWVUTSRQPONMLKJIHGFE" if letter not in drives),None)
    if drive is None: raise ValueError("No unused DOS drive is available for the sound selector")
    if wrapper_directory is None: wrapper_directory=Path("/tmp/exodos-launcher-wrapper")
    if any(char in str(wrapper_directory) for char in '\"\r\n'): raise ValueError("Invalid runtime directory")
    wrapper="@echo off\n"+prelude+("goto "+selection.label+"\n" if selection.label else "")+"\n".join(lines)+"\n"
    extra={}
    if selection.nested:
        parent=_read_batch(context[0])
        parent,count=re.subn(r"(?im)^\s*@?(?:call\s+)?run(?:\.bat)?\s*$",lambda _:"@call "+drive+r":\SOUND1.BAT",parent)
        if count!=1: raise ValueError("Unexpected nested sound-menu layout")
        extra["SOUND1.BAT"]=wrapper
        wrapper="@echo off\n"+prelude+parent+"\n"
    parts=re.split(r"(?im)^\[autoexec\]\s*$",config,maxsplit=1)
    auto=parts[1].splitlines()
    auto[context[1]]="@call "+drive+r":\START.BAT"
    config=parts[0]+"[autoexec]\nmount "+drive+' "'+str(wrapper_directory)+'"\n'+"\n".join(auto)+"\n"
    return LaunchPlan(config,wrapper,selection.copies,selection.deletes,drive,extra)



class LaunchManager:
    def __init__(self, state_dir=None):
        self.state_dir = _state_dir(state_dir)
        self.running = {}
        self._locks = {}
        self._logs = {}
        self._records = {}
        self._finished = []
        self._media = {}

    def _record_path(self, game_id):
        key = hashlib.sha256(game_id.encode("utf-8")).hexdigest()
        return self.state_dir/"last-runs"/(key+".json")

    def _write_record(self, game_id, record):
        self._records[game_id] = record
        try:
            _atomic(self._record_path(game_id), (json.dumps(record, indent=2)+"\n").encode("utf-8"))
        except OSError:
            # Diagnostics are optional; an already launched process must remain
            # managed even if its state filesystem becomes full/read-only.
            pass

    def last_log(self, game_id):
        """Find the last managed log after restart without scanning the library."""
        path = self._logs.get(game_id)
        if path is None:
            record = _read_object(self._record_path(game_id))
            if record.get("game_id") != game_id or not isinstance(record.get("log_path"), str): return None
            path = Path(record["log_path"])
        try:
            if path.resolve().is_relative_to((self.state_dir/"runs").resolve()) and path.is_file():
                self._logs[game_id] = path
                return path
        except (OSError, ValueError, RuntimeError):
            pass
        return None

    def _backup(self, game, path):
        if not path.exists(): return
        relative = path.resolve().relative_to(game.directory.resolve())
        backup = self.state_dir/"backups"/game.id/relative
        if not backup.exists():
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, backup)
        # Keep the initial recovery copy and the user's most recent settings.
        # Binary presets can include controls, so retaining only the very first
        # copy would lose later customisations when changing cards again.
        latest = self.state_dir/"backups"/game.id/"Latest sound switch"/relative
        _atomic(latest, path.read_bytes())

    @staticmethod
    def _uses_config(argv, cwd, config):
        if not argv or not Path(argv[0]).name.casefold().startswith("dosbox"): return False
        wanted = config.resolve()
        for index, argument in enumerate(argv[:-1]):
            if argument.casefold() != "-conf": continue
            candidate = Path(argv[index+1])
            if not candidate.is_absolute(): candidate = cwd/candidate
            if candidate.resolve() == wanted: return True
        return False

    def _externally_running(self, game):
        proc = Path("/proc")
        if not proc.is_dir(): return False
        for entry in proc.glob("[0-9]*"):
            try:
                if entry.stat().st_uid != os.getuid(): continue
                argv = (entry/"cmdline").read_bytes().decode(errors="replace").split("\0")
                if self._uses_config(argv, (entry/"cwd").resolve(), game.config):
                    return True
            except (OSError, ProcessLookupError, RuntimeError): pass
        return False

    def launch(self, game, sound="original", fullscreen=False, *, prepared=None, extra_args=()):
        if prepared is not None and prepared.game != game:
            prepared.close()
            raise ValueError("Prepared media belongs to a different game")
        try:
            return self._start(game, sound, fullscreen, prepared, extra_args)
        except BaseException:
            if prepared is not None and self._media.get(game.id) is not prepared:
                prepared.close()
            raise

    def _start(self, game, sound, fullscreen, prepared, extra_args):
        self._collect_finished()
        if game.id in self.running: raise RuntimeError("This game is already running")
        if not game.directory.is_dir(): raise FileNotFoundError("The game folder is missing. Refresh the library after restoring it: "+str(game.directory))
        if not game.config.is_file(): raise FileNotFoundError("The game's DOSBox configuration is missing: "+str(game.config))
        if not game.working_directory.is_dir(): raise FileNotFoundError("The game's working folder is missing: "+str(game.working_directory))
        if self._externally_running(game): raise RuntimeError("This game is already open in DOSBox. Close it before changing its sound profile.")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        lock_dir = self.state_dir/"locks"
        lock_dir.mkdir(exist_ok=True)
        key = hashlib.sha256(str(game.directory.resolve()).encode()).hexdigest()
        lock = (lock_dir/(key+".lock")).open("a+")
        changes = {}
        started = False
        def remember(path):
            if path not in changes: changes[path] = path.read_bytes() if path.exists() else None
        try:
            if fcntl is not None:
                try: fcntl.flock(lock.fileno(), fcntl.LOCK_EX|fcntl.LOCK_NB)
                except BlockingIOError: raise RuntimeError("This game is already running in another launcher") from None
            # A removal may have completed between selecting the game and
            # taking its lock, including while a disc was being prepared.
            if not game.directory.is_dir() or not game.config.is_file():
                raise FileNotFoundError("This installation changed. Refresh the game library.")
            run_dir = self.state_dir/"runs"/(time.strftime("%Y%m%d-%H%M%S")+"-"+uuid.uuid4().hex[:8])
            drive = run_dir/"drive"
            drive.mkdir(parents=True)
            if prepared is None:
                prepared = storage.Session(game)
            session_game = game
            if prepared.text is not None:
                local_config = run_dir/"media.conf"
                local_config.write_text(prepared.text, encoding="utf-8")
                session_game = replace(game,config=local_config)
            plan = build_plan(session_game, sound, fullscreen, drive)
            applied_path = self.state_dir/"applied-sound"/(key+".json")
            applied = _read_object(applied_path)
            same_sound = applied.get("sound") == sound
            targets = {target.resolve() for source, target in plan.copies}
            for path in plan.deletes:
                # Files copied immediately below must remain available for CFG
                # merging. On repeated same-card runs retain custom settings.
                if path.resolve() not in targets:
                    self._backup(game, path)
                    remember(path)
                    path.unlink(missing_ok=True)
            for source, target in plan.copies:
                data = source.read_bytes()
                if target.name.casefold() == "duke3d.cfg" and target.exists():
                    data = _merge_duke_sound(target.read_bytes(), data)
                elif target.exists():
                    variants = native_sound.alternatives(source)
                    if variants:
                        data = native_sound.merge(target.read_bytes(),data,[path.read_bytes() for path in variants],target.name)
                    elif same_sound and target.suffix.casefold() == ".cfg":
                        continue
                if target.exists() and target.read_bytes()==data:
                    continue
                self._backup(game, target)
                remember(target)
                _atomic(target, data)
            if plan.batch_text is not None: (drive/"START.BAT").write_bytes(plan.batch_text.replace("\n", "\r\n").encode("cp437"))
            for name,text in plan.batch_files.items():
                if not re.fullmatch(r"[A-Z0-9_]{1,8}\.BAT",name): raise ValueError("Invalid runtime sound-menu filename")
                (drive/name).write_bytes(text.replace("\n","\r\n").encode("cp437"))
            config = run_dir/"dosbox.conf"
            config.write_text(plan.config_text, encoding="utf-8")
            log_path = run_dir/"dosbox.log"
            executable = "/usr/bin/dosbox"
            with log_path.open("wb") as log:
                fds = (lock.fileno(),)
                if prepared.lock is not None:
                    fds += (prepared.lock.fileno(),)
                env = artwork.environment(plan.config_text, load_preferences(self.state_dir).get(game.id))
                process = subprocess.Popen(
                    [executable, "-conf", str(config), *extra_args],
                    cwd=game.working_directory, stdin=subprocess.DEVNULL, stdout=log,
                    stderr=subprocess.STDOUT, start_new_session=True, env=env,
                    pass_fds=fds if os.name == "posix" else ())
            started = True
            self._media[game.id] = prepared
            self.running[game.id] = process
            self._locks[game.id] = lock
            self._logs[game.id] = log_path
            self._write_record(game.id, {"game_id":game.id, "name":game.name, "pid":process.pid, "started_at":time.time(), "sound":sound, "fullscreen":bool(fullscreen), "log_path":str(log_path), "config_path":str(config)})
            try:
                _atomic(applied_path, (json.dumps({"sound":sound}, indent=2)+"\n").encode())
            except OSError:
                # A launched game must remain managed even if optional remembered
                # card metadata cannot be saved (e.g. a newly full filesystem).
                pass
            return process
        except BaseException as error:
            failed_restore = []
            if not started and prepared is not None:
                prepared.close()
            try:
                if not started:
                    for path, previous in reversed(list(changes.items())):
                        try:
                            if previous is None: path.unlink(missing_ok=True)
                            else: _atomic(path, previous)
                        except OSError:
                            failed_restore.append(str(path))
            finally:
                lock.close()
            if failed_restore:
                raise RuntimeError(str(error)+". Some settings could not be restored: "+", ".join(failed_restore)+". Recovery copies are in "+str(self.state_dir/"backups"/game.id)) from error
            raise

    def _collect_finished(self):
        """Reap children without consuming events needed by UI/history callers."""
        for game_id, process in list(self.running.items()):
            code = process.poll()
            if code is not None:
                self._finished.append((game_id, code))
                del self.running[game_id]
                media = self._media.pop(game_id, None)
                if media is not None: media.close()
                lock = self._locks.pop(game_id, None)
                if lock is not None: lock.close()
                record = self._records.get(game_id)
                if record is not None:
                    self._write_record(game_id, {**record, "ended_at":time.time(), "returncode":code})

    def poll(self):
        self._collect_finished()
        ended, self._finished = self._finished, []
        return ended

    def stop(self, game_id):
        process = self.running.get(game_id)
        if process is not None and process.poll() is None:
            try: process.terminate()
            except ProcessLookupError: pass  # Exited between poll() and SIGTERM.

    def shutdown(self):
        """Leave games running. Their inherited lock descriptor stays live."""
        for ident, session in self._media.items():
            session.detach(self.running[ident])
        self._media.clear()
        for lock in self._locks.values(): lock.close()
        self._locks.clear()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path)
    parser.add_argument("--list", action="store_true")
    options = parser.parse_args()
    print(json.dumps([{"id":g.id,"name":g.name,"sounds":g.sounds,"config":str(g.config)} for g in discover_games(options.home)], indent=2))
