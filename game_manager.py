# SPDX-License-Identifier: GPL-3.0-or-later
"""Recoverable per-title library management. No permanent game deletion.

Unknown save formats are handled by retaining the complete writable game and
launcher folders by default. Explicit all-data removal moves those folders and
the title's state to the user's native Trash. Only validated paths in this
library/state are eligible; import sources are independent of the installed copy.
"""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
from datetime import datetime
import copy
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import stat
import tempfile
import threading
import time
from urllib.parse import quote
import uuid
import zipfile

import core
import library_state

_PROCESS_LOCK = threading.RLock()
_ID = core.GAME_ID
_TOKEN = re.compile(r"[0-9a-f]{32}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")


class ManagementError(RuntimeError):
    """An operation could not be completed safely; no permanent delete occurs."""


class BusyError(ManagementError): pass
class ConflictError(ManagementError): pass


def _json(data):
    return (json.dumps(data,ensure_ascii=False,sort_keys=True,indent=2)+"\n").encode("utf-8")


def _atomic(path, data):
    fd, temporary = tempfile.mkstemp(prefix=".manage-",dir=path.parent)
    try:
        with os.fdopen(fd,"wb") as stream:
            stream.write(data); stream.flush(); os.fsync(stream.fileno())
        if path.exists(): os.chmod(temporary,path.stat().st_mode & 0o777)
        os.replace(temporary,path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _identifier(value):
    if not isinstance(value,str) or not _ID.fullmatch(value) or value in {".",".."}:
        raise ManagementError("This game has an unsafe library identifier.")
    return value


def _flat_name(value, suffix):
    if (not isinstance(value,str) or not value or value in {".",".."} or any(c in value for c in "/\\\r\n\0")
        or Path(value).name!=value or not value.endswith(suffix)):
        raise ManagementError("Unsafe recovery filename.")
    return value


def _object(path, *, optional=False):
    try: data = path.read_bytes()
    except FileNotFoundError:
        if optional: return None, None
        raise ManagementError("Required library information is missing: "+str(path)) from None
    try:
        value = json.loads(data.decode("utf-8"))
        if not isinstance(value,dict): raise ValueError()
    except (ValueError,UnicodeError):
        raise ManagementError("Library information is damaged; restore it before managing games: "+str(path)) from None
    return value, data


def _exists(path):
    return path.exists() or path.is_symlink()


def _same_definition(first, second):
    return {k:v for k,v in first.items() if k != "users"} == {k:v for k,v in second.items() if k != "users"}


def _file_sha(path):
    value=hashlib.sha256()
    with path.open("rb") as stream:
        while block:=stream.read(1024*1024): value.update(block)
    return value.hexdigest()


def _usage(paths):
    seen = set(); total = 0; stamps = []
    for base in paths:
        if not _exists(base): continue
        values = [base,*sorted(base.rglob("*"))] if base.is_dir() else [base]
        for path in values:
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                raise ManagementError("A library path contains a link or special file: "+str(path))
            if os.name=="posix" and info.st_uid!=os.getuid():
                raise ManagementError("A library item belongs to another user: "+str(path))
            key = info.st_dev, info.st_ino
            if key not in seen:
                seen.add(key)
                total += info.st_blocks*512 if hasattr(info,"st_blocks") else info.st_size
            stamps.append((str(path),info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns,info.st_mode))
    return total, stamps


@contextmanager
def _flock(path, *, nonblocking=False, create=True):
    flags = os.O_RDWR | getattr(os,"O_CLOEXEC",0) | getattr(os,"O_NOFOLLOW",0)
    if create: flags |= os.O_CREAT
    fd = os.open(path,flags,0o600)
    with os.fdopen(fd,"a+b") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ManagementError("Unexpected lock file.")
        if os.name == "posix":
            import fcntl
            try: fcntl.flock(stream.fileno(),fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0))
            except BlockingIOError: raise BusyError("This game is running or another library operation is in progress.") from None
            try: yield
            finally: fcntl.flock(stream.fileno(),fcntl.LOCK_UN)
        else:
            import msvcrt
            if stream.seek(0,os.SEEK_END)==0: stream.write(b"\0"); stream.flush()
            stream.seek(0)
            try: msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK if nonblocking else msvcrt.LK_LOCK,1)
            except OSError: raise BusyError("Another library operation is in progress.") from None
            try: yield
            finally: stream.seek(0); msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)


class GameManager:
    def __init__(self, home=None, state_dir=None):
        self.home = Path(home) if home is not None else Path.home()
        self.library = core.library_root(home)
        self.state = Path(state_dir) if state_dir is not None else core._state_dir()
        if home is not None and state_dir is None:
            self.state = self.home/".local/state/exodos-launcher"
        data_home = Path(os.environ.get("XDG_DATA_HOME",self.home/".local/share")) if home is None else self.home/".local/share"
        self.trash = data_home/"Trash"
        self.records = self.state/"removed-games"
        self.index_path = self.library/"storage/index.json"
        for path in (self.library,self.state,self.trash):
            if not path.absolute().is_relative_to(self.home.absolute()):
                raise ManagementError("Game management only supports paths inside the game owner's home.")
            self._check(path)
        if (self.state.is_relative_to(self.library) or self.library.is_relative_to(self.state)
            or self.trash.is_relative_to(self.library) or self.library.is_relative_to(self.trash)):
            raise ManagementError("Library, state and Trash folders must have separate scopes.")

    def _check(self, path, *, tree=False):
        path = Path(path)
        if ".." in path.parts:
            raise ManagementError("Parent traversal is not an associated library path.")
        if not path.absolute().is_relative_to(self.home.absolute()):
            raise ManagementError("A path leaves the game owner's home: "+str(path))
        for candidate in (path,*path.parents):
            if candidate == self.home.parent: break
            if candidate.is_symlink() or (hasattr(candidate,"is_junction") and candidate.is_junction()):
                raise ManagementError("Linked library paths cannot be managed automatically: "+str(candidate))
            if _exists(candidate) and os.name == "posix" and candidate.stat().st_uid != os.getuid():
                raise ManagementError("A library path belongs to another user: "+str(candidate))
            if candidate == self.home: break
        if tree and _exists(path): _usage([path])
        return path

    def _mkdir(self, path, *, private=False):
        self._check(path)
        path.mkdir(parents=True,exist_ok=True,mode=0o700)
        self._check(path)
        if private and os.name=="posix" and path.stat().st_mode & 0o077:
            raise ManagementError("Recovery/Trash folder is not private: "+str(path))

    def _key(self, directory):
        return hashlib.sha256(str(directory.resolve()).encode()).hexdigest()

    def _game_lock(self, directory):
        return self.state/"locks"/(self._key(directory)+".lock")

    @contextmanager
    def _locked(self, directory):
        with _PROCESS_LOCK:
            self._mkdir(self.state); self._mkdir(self.state/"locks")
            for path in (self.state/"management.lock",self._game_lock(directory),self.state/"library.lock",self.state/"preferences.lock"):
                self._check(path)
            with ExitStack() as stack:
                stack.enter_context(_flock(self.state/"management.lock",nonblocking=True))
                stack.enter_context(_flock(self._game_lock(directory),nonblocking=True))
                stack.enter_context(library_state._PROCESS_LOCK)
                stack.enter_context(_flock(self.state/"library.lock"))
                stack.enter_context(_flock(self.state/"preferences.lock"))
                yield

    def _running(self, game):
        lock = self._game_lock(game.directory)
        self._check(lock)
        if lock.exists():
            try:
                with _flock(lock,nonblocking=True,create=False): pass
            except BusyError: return True
        return core.LaunchManager(self.state)._externally_running(game)

    def _index(self):
        self._check(self.index_path)
        index, data = _object(self.index_path,optional=True)
        if index is None: return None, None
        if index.get("version") != 1 or not isinstance(index.get("games"),dict) or not isinstance(index.get("packages"),dict):
            raise ManagementError("Unsupported or damaged storage index.")
        files = set()
        for ident, entry in index["games"].items():
            _identifier(ident)
            if not isinstance(entry,dict): raise ManagementError("Damaged game association in storage index.")
            if entry.get("profile") not in {"local","installed","folder","disc"}:
                raise ManagementError("Unsupported storage profile.")
            if "archive_name" in entry: _flat_name(entry["archive_name"],".zip")
        for ident, pack in index["packages"].items():
            _identifier(ident)
            if (not isinstance(pack,dict) or pack.get("file") != ident+".zip"
                or not isinstance(pack.get("size"),int) or isinstance(pack["size"],bool) or pack["size"]<0
                or not isinstance(pack.get("sha256"),str) or not _SHA.fullmatch(pack["sha256"])
                or not isinstance(pack.get("users"),list)
                or not all(isinstance(user,str) and _ID.fullmatch(user) for user in pack["users"])
                or len(set(pack["users"]))!=len(pack["users"])):
                raise ManagementError("Unsafe or damaged disc package association.")
            if pack["file"] in files: raise ManagementError("A disc package is associated twice.")
            files.add(pack["file"])
            for user in pack["users"]:
                _identifier(user)
                if user not in index["games"] or index["games"][user].get("package") != ident:
                    raise ManagementError("Disc users do not match the installed game associations.")
        for ident, entry in index["games"].items():
            package = entry.get("package")
            if (package is not None and (not isinstance(package,str) or not _ID.fullmatch(package))
                or entry["profile"]!="local" and package is None):
                raise ManagementError("A game's disc association is invalid.")
            if package is not None and (package not in index["packages"] or ident not in index["packages"][package]["users"]):
                raise ManagementError("A game's shared disc association is incomplete.")
        return index, data

    def _shared_state(self, ident):
        values = {}
        for name in ("preferences.json","library.json"):
            path = self._check(self.state/name)
            value, data = _object(path,optional=True)
            if value is None: value = {} if name=="preferences.json" else library_state._empty()
            values[name] = (value,data)
        prefs = values["preferences.json"][0]; lib = values["library.json"][0]
        if (lib.get("version") != 1 or not isinstance(lib.get("favorites"),list)
            or not isinstance(lib.get("history"),list) or not all(isinstance(row,dict) for row in lib["history"])
            or not isinstance(lib.get("totals"),dict) or not isinstance(lib.get("ui"),dict)):
            raise ManagementError("Play history must be repaired before removing all associated data.")
        fragment = {"preference":copy.deepcopy(prefs.get(ident)),"has_preference":ident in prefs,
            "favorite":ident in lib["favorites"],"totals":copy.deepcopy(lib["totals"].get(ident)),
            "history":[copy.deepcopy(row) for row in lib["history"] if row.get("game_id")==ident],
            "last_selected":lib["ui"].get("last_selected")==ident}
        return values, fragment

    def _state_paths(self, game):
        ident = game.id
        digest = hashlib.sha256(ident.encode("utf-8")).hexdigest()
        paths = [self.state/"backups"/ident,self.state/"applied-sound"/(self._key(game.directory)+".json"),
                 self.state/"last-runs"/(digest+".json"),self.library/"storage/options"/(ident+".original")]
        record = paths[2]
        if record.exists():
            value, _ = _object(self._check(record))
            if value.get("game_id") != ident: raise ManagementError("The game's log record has an unexpected identity.")
        runs = self.state/"runs"
        self._check(runs)
        if runs.is_dir():
            for directory in sorted(runs.iterdir()):
                self._check(directory)
                if not directory.is_dir(): continue
                matched = False; other = False
                for name in ("dosbox.conf","media.conf"):
                    config = self._check(directory/name)
                    if not config.is_file(): continue
                    if config.stat().st_size > 1024*1024: raise ManagementError("Unexpectedly large run configuration.")
                    for line in config.read_text(encoding="utf-8",errors="replace").splitlines():
                        if re.match(r"(?i)^\s*@?mount\s+c\s+",line):
                            try: parts=shlex.split(line)
                            except ValueError: raise ManagementError("A saved run configuration is malformed.") from None
                            if len(parts)<3: raise ManagementError("A saved run configuration has no game directory.")
                            if Path(parts[2]).resolve()==game.directory.resolve(): matched=True
                            else: other=True
                if matched:
                    if other: raise ManagementError("A run directory contains configurations for different games.")
                    paths.append(directory)
        return [self._check(path,tree=True) for path in paths if _exists(path)]

    def _inspect(self, game, *, check_running=True):
        ident = _identifier(game.id)
        directory = self.library/"eXoDOS"/ident
        launcher = self.library/"launchers"/ident
        if (game.directory.absolute()!=directory.absolute() or game.config.absolute()!=(launcher/"dosbox.conf").absolute()
            or game.working_directory.absolute()!=self.library.absolute()):
            raise ManagementError("Only validated per-title eXoDOS installations can be managed. Open legacy or external folders manually.")
        for path in (directory,launcher):
            self._check(path,tree=True)
            if not path.is_dir(): raise ManagementError("The game or launcher folder is missing; refresh the library.")
        receipt, receipt_bytes = _object(launcher/"installation.json")
        if (receipt.get("id")!=ident or receipt.get("name")!=game.name or not isinstance(game.name,str)
            or not game.name or any(c in game.name for c in "/\\") or any(not c.isprintable() for c in game.name)
            or receipt.get("game_directory")!=str(directory)
            or receipt.get("launcher")!=str(launcher/"launch.sh")):
            raise ManagementError("The installation receipt does not match this game and its exact folders.")
        if not (launcher/"dosbox.conf").is_file() or not (launcher/"launch.sh").is_file():
            raise ManagementError("The game's launcher files are incomplete.")
        desktop = self.library/(game.name+".desktop")
        if receipt.get("desktop_launcher")!=str(desktop): raise ManagementError("The desktop shortcut path in the receipt is unexpected.")
        self._check(desktop)
        if desktop.exists():
            commands=[line[5:] for line in desktop.read_text(encoding="utf-8",errors="replace").splitlines() if line.startswith("Exec=")]
            try: commands=[shlex.split(command) for command in commands]
            except ValueError: raise ManagementError("The desktop shortcut command is malformed.") from None
            if len(commands)!=1 or not commands[0] or commands[0][0]!=str(launcher/"launch.sh"):
                raise ManagementError("The desktop shortcut belongs to another launcher.")
        index, index_bytes = self._index()
        entry = index["games"].get(ident) if index else None
        if (launcher/"managed-media").exists() and entry is None:
            raise ManagementError("The managed storage entry is missing; restore the index first.")
        if entry and entry.get("source_sha") and entry["source_sha"] != receipt.get("sha256"):
            raise ManagementError("The storage index and installation receipt identify different source games.")
        package_id = entry.get("package") if entry else None
        pack = copy.deepcopy(index["packages"][package_id]) if package_id else None
        package_path = self.library/"storage"/pack["file"] if pack else None
        if package_path is not None:
            self._check(package_path,tree=True)
            if not package_path.is_file() or package_path.stat().st_size!=pack["size"]:
                raise ManagementError("The game's local disc package is missing or incomplete.")
        archive = None
        if receipt.get("archive"):
            archive = Path(receipt["archive"])
            expected_name = entry.get("archive_name") if entry else game.name+".zip"
            if archive.absolute()!=(self.library/"archives"/expected_name).absolute():
                raise ManagementError("The source archive path is outside this game's local archive folder.")
            self._check(archive)
            if archive.exists():
                with zipfile.ZipFile(archive) as bundle:
                    if any(PurePosixPath(row.filename).parts[0]!=ident for row in bundle.infolist() if row.filename):
                        raise ManagementError("The local archive contains a different game.")
            else: archive=None
        state_values, fragment = self._shared_state(ident)
        state_paths = self._state_paths(game)
        desktop_paths = [desktop] if desktop.exists() else []
        trash_paths = desktop_paths+([package_path] if pack and pack["users"]==[ident] else [])+([archive] if archive else [])
        all_paths = [directory,launcher,*state_paths,*trash_paths]
        # De-duplicate paths while retaining stable preview order.
        all_paths = list(dict.fromkeys(all_paths))
        all_bytes, stamps = _usage(all_paths)
        game_bytes = _usage([directory])[0]; launcher_bytes = _usage([launcher])[0]
        state_bytes = _usage(state_paths)[0]; trash_bytes = _usage(trash_paths)[0]
        relevant = {"receipt":hashlib.sha256(receipt_bytes).hexdigest(),"entry":entry,"package":pack,
                    "state":fragment,"files":stamps}
        token = hashlib.sha256(_json(relevant)).hexdigest()
        running = self._running(game) if check_running else False
        public = dict(id=ident,name=game.name,token=token,paths=[str(p) for p in all_paths],game_bytes=game_bytes,
            launcher_bytes=launcher_bytes,state_bytes=state_bytes,state_json_bytes=len(_json(fragment)),
            retained_bytes=_usage([directory,launcher,*state_paths])[0],trash_bytes=trash_bytes,
            all_trash_bytes=all_bytes,total_associated_bytes=all_bytes,reclaimed_bytes=0,
            shared_bytes=_usage([package_path])[0] if pack and len(pack["users"])>1 else 0,
            disc_bytes=_usage([package_path])[0] if pack else 0,
            shared_count=len(pack["users"]) if pack else 0,package_users=list(pack["users"]) if pack else [],
            running=running,warning="Save formats vary. Keeping settings preserves the whole writable game folder, launcher settings and per-game state. Moving files to Trash does not free disk space until Trash is emptied.")
        return dict(public=public,directory=directory,launcher=launcher,desktop=desktop,state_paths=state_paths,
            trash_paths=trash_paths,index=index,index_bytes=index_bytes,entry=copy.deepcopy(entry),
            package=pack,package_id=package_id,receipt=receipt,state_values=state_values,fragment=fragment)

    def preview(self, game):
        """Read-only measurements. Pass its token back to remove after review."""
        return self._inspect(game)["public"]

    def _move_row(self, path, kind, bucket, number):
        area = "library" if path.is_relative_to(self.library) else "state"
        anchor = self.library if area=="library" else self.state
        info = path.lstat()
        return dict(area=area,relative=path.relative_to(anchor).as_posix(),kind=kind,bucket=bucket,
                    slot="item-"+str(number).zfill(4),done=False,device=info.st_dev,inode=info.st_ino)

    def _origin(self, row, record):
        relative = row.get("relative")
        if not isinstance(relative,str) or "\\" in relative:
            raise ManagementError("Unsafe recovery path.")
        part = PurePosixPath(relative)
        if part.is_absolute() or ".." in part.parts or part.as_posix()!=relative:
            raise ManagementError("Unsafe recovery path.")
        ident=record["id"]; kind=row.get("kind"); area=row.get("area")
        allowed=False
        if area=="library":
            allowed = ((kind=="game" and relative=="eXoDOS/"+ident)
                or (kind=="launcher" and relative=="launchers/"+ident)
                or (kind=="desktop" and relative==record["name"]+".desktop")
                or (kind=="media" and record.get("package") and relative=="storage/"+record["package"]["file"])
                or (kind=="archive" and relative=="archives/"+record["archive_name"])
                or (kind=="state" and relative=="storage/options/"+ident+".original"))
            anchor=self.library
        elif area=="state":
            digest=hashlib.sha256(ident.encode()).hexdigest()
            allowed = kind=="state" and (relative in {"backups/"+ident,"applied-sound/"+record["lock_key"]+".json","last-runs/"+digest+".json"}
                or (len(part.parts)==2 and part.parts[0]=="runs" and re.fullmatch(r"[A-Za-z0-9_-]+",part.parts[1])))
            anchor=self.state
        if not allowed: raise ManagementError("Recovery path is not associated with this title.")
        return self._check(anchor/Path(relative))

    def _record_dir(self, token):
        if not isinstance(token,str) or not _TOKEN.fullmatch(token): raise ManagementError("Invalid recovery identifier.")
        return self._check(self.records/token)

    def _bundle(self, record):
        trash=self._check(self.trash/"files"/record["trash_name"])
        original=self._check(self._record_dir(record["token"])/"bundle")
        if _exists(trash) and _exists(original): raise ConflictError("Two recovery bundles exist; no automatic restore is safe.")
        return trash if _exists(trash) else original

    def _payload(self, record, row):
        if row.get("bucket") not in {"retained","trash"} or not re.fullmatch(r"item-\d{4}",str(row.get("slot",""))):
            raise ManagementError("Invalid recovery item.")
        base=self._record_dir(record["token"])/"retained" if row["bucket"]=="retained" else self._bundle(record)/"payload"
        return self._check(base/row["slot"])

    def _save_record(self, record):
        _atomic(self._record_dir(record["token"])/"record.json",_json(record))

    def _load_record(self, token):
        record,_=_object(self._check(self._record_dir(token)/"record.json"))
        _identifier(record.get("id"))
        if (record.get("version")!=1 or record.get("token")!=token or not isinstance(record.get("name"),str)
            or any(c in record["name"] for c in "/\\\r\n") or not isinstance(record.get("moves"),list)
            or record.get("trash_name")!="exodos-"+record.get("id","")+"-"+token
            or record.get("lock_key")!=self._key(self.library/"eXoDOS"/record.get("id",""))):
            raise ManagementError("The recovery record is invalid or belongs to another library.")
        _identifier(record["id"])
        _flat_name(record.get("archive_name"),".zip")
        package=record.get("package")
        if package is not None:
            package_id=_identifier(record.get("package_id"))
            if (not isinstance(package,dict) or package.get("file")!=package_id+".zip"
                or not isinstance(package.get("sha256"),str) or not _SHA.fullmatch(package["sha256"])
                or not isinstance(package.get("size"),int) or isinstance(package["size"],bool) or package["size"]<0
                or not isinstance(package.get("users"),list) or any(not isinstance(user,str) or not _ID.fullmatch(user) for user in package["users"])):
                raise ManagementError("The saved package definition is unsafe.")
        entry=record.get("entry")
        if entry is not None and (not isinstance(entry,dict) or entry.get("package")!=record.get("package_id")):
            raise ManagementError("The saved game/package association is invalid.")
        if entry is not None:
            if entry.get("profile") not in {"local","installed","folder","disc"}:
                raise ManagementError("The saved storage profile is invalid.")
            if "archive_name" in entry and _flat_name(entry["archive_name"],".zip")!=record["archive_name"]:
                raise ManagementError("The saved archive association is inconsistent.")
        slots=set()
        for row in record["moves"]:
            if not isinstance(row,dict): raise ManagementError("Invalid recovery item.")
            self._origin(row,record); self._payload(record,row)
            if row["slot"] in slots: raise ManagementError("Duplicate recovery item.")
            slots.add(row["slot"])
        return record

    def _clear_state(self, details, ident):
        values=details["state_values"]
        prefs=copy.deepcopy(values["preferences.json"][0]); prefs.pop(ident,None)
        lib=copy.deepcopy(values["library.json"][0])
        lib["favorites"]=[x for x in lib["favorites"] if x!=ident]
        lib["totals"].pop(ident,None)
        lib["history"]=[x for x in lib["history"] if x.get("game_id")!=ident]
        if lib["ui"].get("last_selected")==ident: lib["ui"].pop("last_selected")
        return {"preferences.json":_json(prefs),"library.json":_json(lib)}

    def remove(self, game, keep_settings=True, expected_token=None):
        if not isinstance(keep_settings,bool): raise ManagementError("Choose whether to keep this game's settings.")
        with self._locked(game.directory):
            details=self._inspect(game,check_running=False)
            if expected_token is None or expected_token!=details["public"]["token"]:
                raise ConflictError("The game or its data changed. Review a fresh removal preview.")
            if core.LaunchManager(self.state)._externally_running(game): raise BusyError("Close this game's DOSBox window before removing it.")
            token=uuid.uuid4().hex
            record_dir=self._record_dir(token)
            for path in (self.records,record_dir,record_dir/"retained",record_dir/"bundle",record_dir/"bundle/payload",self.trash,self.trash/"files",self.trash/"info"):
                self._mkdir(path,private=path in (self.records,record_dir,self.trash,self.trash/"files",self.trash/"info"))
            if record_dir.stat().st_dev!=details["directory"].stat().st_dev or (self.trash/"files").stat().st_dev!=record_dir.stat().st_dev:
                raise ManagementError("Recoverable removal requires game, recovery and Trash folders on the same filesystem.")
            record=dict(version=1,token=token,id=game.id,name=game.name,removed_at=time.time(),keep_settings=keep_settings,
                status="preparing",trash_name="exodos-"+game.id+"-"+token,lock_key=self._key(game.directory),
                entry=details["entry"],package=details["package"],package_id=details["package_id"],
                archive_name=Path(details["receipt"].get("archive",game.name+".zip")).name,moves=[],
                retained_bytes=details["public"]["retained_bytes"] if keep_settings else 0,
                trash_bytes=details["public"]["trash_bytes"] if keep_settings else details["public"]["all_trash_bytes"])
            rows=[(details["directory"],"game"),(details["launcher"],"launcher")]
            rows += [(p,"media" if p==self.library/"storage"/details["package"]["file"] else "archive" if p.parent==self.library/"archives" else "desktop") for p in details["trash_paths"]] if details["package"] else [(p,"archive" if p.parent==self.library/"archives" else "desktop") for p in details["trash_paths"]]
            if not keep_settings: rows += [(p,"state") for p in details["state_paths"]]
            for number,(path,kind) in enumerate(rows):
                record["moves"].append(self._move_row(path,kind,"retained" if keep_settings and kind in {"game","launcher"} else "trash",number))
            self._save_record(record)
            if not keep_settings: _atomic(record_dir/"bundle/state-fragment.json",_json(details["fragment"]))
            written={}; info_path=self.trash/"info"/(record["trash_name"]+".trashinfo")
            try:
                for row in record["moves"]:
                    source=self._origin(row,record); target=self._payload(record,row)
                    self._check(source,tree=True)
                    if (source.stat().st_dev,source.stat().st_ino)!=(row["device"],row["inode"]):
                        raise ConflictError("A selected game path changed during removal.")
                    source.rename(target); row["done"]=True; self._save_record(record)
                if details["index"] is not None:
                    index=copy.deepcopy(details["index"]); index["games"].pop(game.id,None)
                    package_id=details["package_id"]
                    if package_id:
                        users=index["packages"][package_id]["users"]
                        users.remove(game.id)
                        if not users: index["packages"].pop(package_id)
                    payload=_json(index); _atomic(self.index_path,payload); written[self.index_path]=(details["index_bytes"],payload)
                if not keep_settings:
                    for name,payload in self._clear_state(details,game.id).items():
                        path=self.state/name; _atomic(path,payload); written[path]=(details["state_values"][name][1],payload)
                if _exists(info_path): raise ConflictError("A Trash record already exists for this operation.")
                info=("[Trash Info]\nPath="+quote(str(record_dir/"bundle"),safe="/")+"\nDeletionDate="+datetime.now().strftime("%Y-%m-%dT%H:%M:%S")+"\n").encode("utf-8")
                _atomic(info_path,info)
                (record_dir/"bundle").rename(self.trash/"files"/record["trash_name"])
                record["status"]="removed"; self._save_record(record)
            except BaseException as error:
                problems=[]
                for path,(old,new) in reversed(list(written.items())):
                    try:
                        if path.read_bytes()!=new: raise ConflictError("State changed externally")
                        if old is None: path.unlink()
                        else: _atomic(path,old)
                    except Exception as issue: problems.append(str(path)+": "+str(issue))
                for row in reversed(record["moves"]):
                    source=self._payload(record,row); target=self._origin(row,record)
                    if not source.exists(): continue
                    try:
                        if _exists(target): raise ConflictError("Original location is occupied")
                        source.rename(target); row["done"]=False
                    except Exception as issue: problems.append(str(target)+": "+str(issue))
                record["status"]="recovery_required" if problems else "rolled_back"
                record["error"]=str(error); record["rollback_errors"]=problems
                try: self._save_record(record)
                except Exception: pass
                if problems: raise ManagementError("Removal stopped. Recovery data remains at "+str(record_dir)+". "+"; ".join(problems)) from error
                self._cleanup_bundle(record)
                raise ManagementError("Removal was rolled back; the game remains installed. "+str(error)) from error
            return self._public_record(record)

    def _package_source(self, record, index):
        package=record.get("package"); ident=record.get("package_id")
        if package is None: return None, False
        active=index["packages"].get(ident) if index else None
        target=self._check(self.library/"storage"/package["file"])
        if active is not None:
            if not _same_definition(active,package): raise ConflictError("The shared disc package has been replaced by a different version.")
            if not target.is_file() or target.stat().st_size!=package["size"]: raise ManagementError("The shared disc package is missing or incomplete.")
            return target, False
        if _exists(target): raise ConflictError("An unrecorded disc package occupies the restore location.")
        for row in record["moves"]:
            if row["kind"]=="media":
                source=self._payload(record,row)
                if source.is_file() and source.stat().st_size==package["size"]: return source, False
        # Another removal may own the last shared package. Copy from it, never
        # take or delete that removal's recovery copy.
        if self.records.is_dir():
            for folder in sorted(self.records.iterdir()):
                if folder.name==record["token"] or not _TOKEN.fullmatch(folder.name): continue
                other=self._load_record(folder.name)
                if other.get("status") not in {"removed","recovery_required"} or other.get("package_id")!=ident:
                    continue
                if not _same_definition(other.get("package",{}),package): continue
                for row in other["moves"]:
                    if row["kind"]=="media":
                        source=self._payload(other,row)
                        if source.is_file() and source.stat().st_size==package["size"]: return source, True
        raise ManagementError("The required disc package is no longer in Trash or another recoverable removal.")

    def _restore_state(self, record, *, recovering=False):
        current, _=self._shared_state(record["id"])
        fragment,_=_object(self._bundle(record)/"state-fragment.json")
        ident=record["id"]; prefs=copy.deepcopy(current["preferences.json"][0]); lib=copy.deepcopy(current["library.json"][0])
        old_rows=[row for row in lib["history"] if row.get("game_id")==ident]
        if recovering:
            if ((ident in prefs and (not fragment.get("has_preference") or prefs[ident]!=fragment.get("preference")))
                or (ident in lib["totals"] and lib["totals"][ident]!=fragment.get("totals"))
                or any(row not in fragment.get("history",[]) for row in old_rows)):
                raise ConflictError("New per-game state conflicts with the interrupted operation.")
        elif ident in prefs or ident in lib["totals"] or old_rows:
            raise ConflictError("New per-game state exists for this title; restoring it would overwrite newer data.")
        if fragment.get("has_preference"): prefs[ident]=fragment["preference"]
        if fragment.get("totals") is not None: lib["totals"][ident]=fragment["totals"]
        if fragment.get("favorite") and ident not in lib["favorites"]: lib["favorites"].append(ident)
        history=fragment.get("history",[])
        if not isinstance(history,list) or not all(isinstance(row,dict) and row.get("game_id")==ident for row in history):
            raise ManagementError("The saved play-history fragment is damaged.")
        tokens={row.get("token") for row in lib["history"]}
        old_tokens={row.get("token") for row in old_rows}
        if any(row.get("token") in tokens-old_tokens for row in history): raise ConflictError("A saved session token conflicts with another game's history.")
        history=[row for row in history if row.get("token") not in old_tokens]
        available=max(0,library_state.HISTORY_LIMIT-len(lib["history"]))
        lib["history"]+=history[-available:] if available else []
        lib["history"].sort(key=lambda row:row.get("started_at",0))
        if fragment.get("last_selected") and not lib["ui"].get("last_selected"): lib["ui"]["last_selected"]=ident
        return current,{"preferences.json":_json(prefs),"library.json":_json(lib)}

    def restore(self, token):
        record=self._load_record(token)
        if record.get("status") in {"preparing","recovery_required"}:
            return self.recover(token)
        directory=self.library/"eXoDOS"/record["id"]
        with self._locked(directory):
            record=self._load_record(token)
            if record.get("status")!="removed": raise ConflictError("This recovery entry has already been restored or needs manual transaction recovery.")
            index,index_bytes=self._index()
            if directory.exists() or (self.library/"launchers"/record["id"]).exists() or (index and record["id"] in index["games"]):
                raise ConflictError("This title has been reinstalled or its original location is occupied. No existing game will be replaced.")
            if record.get("entry") is not None and index is None: raise ManagementError("Restore the storage index before restoring this game.")
            state_before,state_after=({}, {}) if record["keep_settings"] else self._restore_state(record)
            package_source,copy_package=self._package_source(record,index)
            package_target=self.library/"storage"/record["package"]["file"] if record.get("package") else None
            if package_source is not None:
                self._check(package_source,tree=True)
                if _file_sha(package_source)!=record["package"]["sha256"]:
                    raise ManagementError("The recovery disc package failed its checksum.")
            actions=[]; warnings=[]
            for row in record["moves"]:
                if row["kind"]=="media": continue
                source=self._payload(record,row); target=self._origin(row,record)
                if _exists(target): raise ConflictError("A restore location is occupied: "+str(target))
                if not source.exists():
                    if row["kind"] in {"desktop","archive"}: warnings.append("The original "+row["kind"]+" is no longer in Trash."); continue
                    raise ManagementError("Recovery data is missing, possibly because Trash was emptied: "+str(source))
                self._check(source,tree=True); actions.append((source,target))
            # Validate the restored receipt before reattaching an installation.
            launcher_row=next(row for row in record["moves"] if row["kind"]=="launcher")
            saved_receipt,_=_object(self._payload(record,launcher_row)/"installation.json")
            if (saved_receipt.get("id")!=record["id"] or saved_receipt.get("name")!=record["name"]
                or saved_receipt.get("game_directory")!=str(directory)
                or saved_receipt.get("launcher")!=str(self.library/"launchers"/record["id"]/"launch.sh")):
                raise ManagementError("The saved installation receipt has changed.")
            moved=[]; written={}; created_package=False
            try:
                if package_source is not None and package_source!=package_target:
                    self._mkdir(package_target.parent)
                    if copy_package:
                        with package_source.open("rb") as source,package_target.open("xb") as output:
                            created_package=True
                            import shutil
                            shutil.copyfileobj(source,output,1024*1024); output.flush(); os.fsync(output.fileno())
                        if _file_sha(package_target)!=record["package"]["sha256"]:
                            raise ManagementError("The copied shared disc package failed verification.")
                    else:
                        package_source.rename(package_target); moved.append((package_source,package_target))
                for source,target in actions:
                    self._mkdir(target.parent)
                    source.rename(target); moved.append((source,target))
                if record.get("entry") is not None:
                    updated=copy.deepcopy(index); updated["games"][record["id"]]=record["entry"]
                    if record.get("package"):
                        pack=copy.deepcopy(updated["packages"].get(record["package_id"],record["package"]))
                        pack["users"]=[user for user in pack["users"] if user in updated["games"] and updated["games"][user].get("package")==record["package_id"]]
                        if record["id"] not in pack["users"]: pack["users"].append(record["id"])
                        pack["users"]=sorted(set(pack["users"]))
                        updated["packages"][record["package_id"]]=pack
                    payload=_json(updated); _atomic(self.index_path,payload); written[self.index_path]=(index_bytes,payload)
                for name,payload in state_after.items():
                    path=self.state/name; _atomic(path,payload); written[path]=(state_before[name][1],payload)
                record["status"]="restored"; record["restored_at"]=time.time(); self._save_record(record)
            except BaseException as error:
                problems=[]
                for path,(old,new) in reversed(list(written.items())):
                    try:
                        if path.read_bytes()!=new: raise ConflictError("State changed externally")
                        if old is None: path.unlink()
                        else: _atomic(path,old)
                    except Exception as issue: problems.append(str(issue))
                for source,target in reversed(moved):
                    try:
                        if _exists(source): raise ConflictError("Recovery location is occupied")
                        target.rename(source)
                    except Exception as issue: problems.append(str(issue))
                if created_package:
                    try: package_target.unlink()
                    except OSError as issue: problems.append(str(issue))
                if problems: raise ManagementError("Restore needs recovery at "+str(self._record_dir(token))+": "+"; ".join(problems)) from error
                raise ManagementError("Restore was rolled back. "+str(error)) from error
            warnings += self._cleanup_bundle(record)
            return {**self._public_record(record),"warning":" ".join(warnings)}

    def _cleanup_bundle(self, record):
        """Remove only our empty directories/Trash info, preserving extra data."""
        warnings=[]
        try:
            bundle=self._bundle(record)
            if record.get("status")=="restored" and record.get("package"):
                index,_=self._index()
                active=index["packages"].get(record["package_id"]) if index else None
                if active and record["id"] in active["users"] and _same_definition(active,record["package"]):
                    target=self._check(self.library/"storage"/active["file"])
                    for row in record["moves"]:
                        if row["kind"]!="media": continue
                        duplicate=self._payload(record,row)
                        if not duplicate.is_file(): continue
                        # Only this now-restored receipt's known duplicate is
                        # disposable. Other removals retain their own copies.
                        valid=True
                        for path in (target,duplicate):
                            self._check(path,tree=True)
                            if path.stat().st_size!=active["size"]: valid=False; break
                            if _file_sha(path)!=active["sha256"]: valid=False; break
                        if valid and duplicate!=target: duplicate.unlink()
            fragment=bundle/"state-fragment.json"
            saved=self._record_dir(record["token"])/"restored-state-fragment.json"
            if fragment.is_file() and not saved.exists(): fragment.rename(saved)
            payload=bundle/"payload"
            if payload.is_dir() and not any(payload.iterdir()): payload.rmdir()
            if bundle.is_dir() and not any(bundle.iterdir()): bundle.rmdir()
            if bundle.exists():
                warnings.append("Additional recovery files remain in system Trash; they were preserved.")
            else:
                info=self._check(self.trash/"info"/(record["trash_name"]+".trashinfo"))
                if info.is_file():
                    expected="Path="+quote(str(self._record_dir(record["token"])/"bundle"),safe="/")
                    if expected in info.read_text(encoding="utf-8").splitlines(): info.unlink()
                    else: warnings.append("An unexpected Trash information file was preserved.")
        except (OSError,ManagementError) as error:
            warnings.append("Recovery completed; some Trash metadata remains: "+str(error))
        return warnings

    def recover(self, token):
        """Roll an interrupted removal back, without replacing new installations."""
        record=self._load_record(token)
        directory=self.library/"eXoDOS"/record["id"]
        with self._locked(directory):
            record=self._load_record(token)
            if record.get("status") not in {"preparing","recovery_required"}:
                raise ConflictError("This operation does not require interrupted-removal recovery.")
            index,_=self._index()
            if record.get("entry") is not None and index is None:
                raise ManagementError("Restore the storage index before recovering this operation.")
            if index and record["id"] in index["games"] and index["games"][record["id"]]!=record.get("entry"):
                raise ConflictError("A different installation now uses this game identifier.")
            if record.get("package") and index:
                active=index["packages"].get(record["package_id"])
                if active is not None and not _same_definition(active,record["package"]):
                    raise ConflictError("A different shared package is now installed.")
            actions=[]
            for row in record["moves"]:
                source=self._payload(record,row); target=self._origin(row,record)
                if _exists(target):
                    info=target.stat()
                    if _exists(source) or (info.st_dev,info.st_ino)!=(row["device"],row["inode"]):
                        raise ConflictError("A newer object occupies a recovery location: "+str(target))
                elif source.exists():
                    self._check(source,tree=True); actions.append((source,target))
                else:
                    raise ManagementError("Interrupted-operation recovery data is missing: "+str(source))
            state_before,state_after=({}, {})
            if not record["keep_settings"] and (self._bundle(record)/"state-fragment.json").exists():
                state_before,state_after=self._restore_state(record,recovering=True)
            for source,target in actions:
                self._mkdir(target.parent); source.rename(target)
            if record.get("entry") is not None:
                updated=copy.deepcopy(index); updated["games"][record["id"]]=record["entry"]
                if record.get("package"):
                    active=updated["packages"].get(record["package_id"])
                    pack=copy.deepcopy(active or record["package"])
                    associated=[user for user in updated["games"] if updated["games"][user].get("package")==record["package_id"]]
                    pack["users"]=sorted(set(associated))
                    updated["packages"][record["package_id"]]=pack
                _atomic(self.index_path,_json(updated))
            for name,payload in state_after.items(): _atomic(self.state/name,payload)
            record["status"]="rolled_back"; record["recovered_at"]=time.time(); self._save_record(record)
            warnings=self._cleanup_bundle(record)
            return {**self._public_record(record),"warning":"Interrupted removal recovered. "+" ".join(warnings)}

    def _public_record(self, record):
        available=False; warning=""
        try:
            if record.get("status") in {"preparing","recovery_required"}:
                available=True
                warning="Interrupted removal. Restore will recover its original locations without replacing newer data."
            if record.get("status")=="removed":
                index,_=self._index()
                if (self.library/"eXoDOS"/record["id"]).exists() or (self.library/"launchers"/record["id"]).exists() or (index and record["id"] in index["games"]):
                    raise ConflictError("A reinstalled title occupies the restore location.")
                self._package_source(record,index)
                for row in record["moves"]:
                    if row["kind"] not in {"media","desktop","archive"} and not self._payload(record,row).exists():
                        raise ManagementError("Recovery data is no longer available in Trash.")
                available=True
        except (OSError,ManagementError,ValueError,KeyError,TypeError) as error: warning=str(error)
        return dict(token=record["token"],id=record["id"],name=record["name"],removed_at=record["removed_at"],
            keep_settings=record["keep_settings"],retained_bytes=record.get("retained_bytes",0),
            trash_bytes=record.get("trash_bytes",0),reclaimed_bytes=0,
            retained_path=str(self._record_dir(record["token"])/"retained") if record["keep_settings"] else None,
            trash_path=str(self._bundle(record)),restore_available=available,status=record.get("status"),warning=warning)

    def list_removed(self):
        self._check(self.records)
        if not self.records.is_dir(): return []
        result=[]
        for folder in self.records.iterdir():
            if not _TOKEN.fullmatch(folder.name): continue
            record=self._load_record(folder.name)
            if record.get("status") not in {"restored","rolled_back"}: result.append(self._public_record(record))
        return sorted(result,key=lambda row:row["removed_at"],reverse=True)
