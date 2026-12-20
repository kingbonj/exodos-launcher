# SPDX-License-Identifier: GPL-3.0-or-later
"""Local library favourites, recency and observed playtime.

Only game IDs, timestamps, counters and UI settings are stored. Preferences for
sound/fullscreen remain in core.py's separate preferences.json. Call
record_launch only after DOSBox has successfully started, then record_exit
when that process finishes. Call record_detach when quitting while a game is
left running: elapsed time observed so far counts, but the session is explicitly
marked detached. Unobserved time is never guessed when the launcher is reopened.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import tempfile
import threading
import time
import uuid

HISTORY_LIMIT = 200
_PROCESS_LOCK = threading.RLock()
_UNCHANGED = object()


def _default_dir():
    return Path(os.environ.get("XDG_STATE_HOME", Path.home()/".local/state"))/"exodos-launcher"


def _game_id(value):
    if not isinstance(value, str) or not value or len(value) > 200:
        raise ValueError("A non-empty game ID is required")
    if any(not c.isprintable() for c in value) or any(c in value for c in "/\\"):
        raise ValueError("A game ID cannot contain paths or control characters")
    return value


def _valid_id(value):
    try:
        return _game_id(value)
    except ValueError:
        return None


def _number(value, default=0.0):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    try:
        value = float(value)
    except (ValueError, TypeError, OverflowError):
        return default
    if not math.isfinite(value) or value < 0:
        return default
    return float(value)


def _timestamp(value):
    number = _number(value, None)
    return number if number is not None and number <= 253402300799 else None


def _empty():
    return {"version": 1, "favorites": [], "ui": {}, "totals": {}, "history": []}


def _summary(values=None):
    totals = dict(values) if values is not None else {"launches":0,"playtime_seconds":0.0,"last_played":None}
    stamp = totals["last_played"]
    totals["last_played_iso"] = datetime.fromtimestamp(stamp,timezone.utc).isoformat() if stamp is not None else None
    return totals


def _normalise(raw):
    """Recover usable values without trusting malformed JSON fields."""
    state = _empty()
    favorites = raw.get("favorites", [])
    if isinstance(favorites, list):
        state["favorites"] = sorted({item for item in favorites if _valid_id(item)})
    ui = raw.get("ui", {})
    if isinstance(ui, dict):
        for key, value in ui.items():
            if isinstance(key, str) and key and len(key) <= 80 and all(c.isprintable() for c in key):
                try:
                    state["ui"][key] = json.loads(json.dumps(value, allow_nan=False))
                except (ValueError, TypeError, OverflowError, RecursionError):
                    pass
    if not _valid_id(state["ui"].get("last_selected")):
        state["ui"].pop("last_selected", None)
    totals = raw.get("totals", {})
    if isinstance(totals, dict):
        for ident, values in totals.items():
            if not _valid_id(ident) or not isinstance(values, dict):
                continue
            launches = values.get("launches", 0)
            state["totals"][ident] = {
                "launches": launches if isinstance(launches, int) and not isinstance(launches, bool) and launches >= 0 else 0,
                "playtime_seconds": _number(values.get("playtime_seconds")),
                "last_played": _timestamp(values.get("last_played")),
            }
    history = raw.get("history", [])
    if isinstance(history, list):
        seen = set()
        for row in reversed(history):
            if not isinstance(row, dict) or not _valid_id(row.get("game_id")):
                continue
            token = row.get("token")
            start = _timestamp(row.get("started_at"))
            status = row.get("status")
            if not isinstance(token, str) or not token or len(token) > 80 or token in seen:
                continue
            if start is None or not isinstance(status,str) or status not in {"running", "finished", "interrupted", "detached"}:
                continue
            seen.add(token)
            code = row.get("returncode")
            state["history"].append({
                "token": token, "game_id": row["game_id"], "started_at": start,
                "ended_at": _timestamp(row.get("ended_at")),
                "observed_until": _timestamp(row.get("observed_until")),
                "duration_seconds": _number(row.get("duration_seconds")),
                "returncode": code if isinstance(code, int) and not isinstance(code, bool) else None,
                "status": status,
            })
            if len(state["history"]) == HISTORY_LIMIT:
                break
        state["history"].reverse()
    return state


def _atomic_write(path, data):
    """Replace the JSON only after a complete, flushed temporary write."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".library-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if os.name == "posix":
            directory = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


@contextmanager
def _file_lock(path):
    """Serialize read/modify/write across instances as well as threads."""
    with path.open("a+b") as lock:
        if os.name == "posix":
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        elif os.name == "nt":
            import msvcrt
            if lock.seek(0, os.SEEK_END) == 0:
                lock.write(b"\0"); lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            yield


class LibraryState:
    def __init__(self, state_dir=None, clock=None):
        self.state_dir = Path(state_dir) if state_dir is not None else _default_dir()
        self.path = self.state_dir/"library.json"
        self.clock = clock if clock is not None else time.time

    def _read(self, *, strict=False):
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            return _empty(), None
        except OSError:
            if strict:
                raise
            return _empty(), None
        try:
            raw = json.loads(data.decode("utf-8"))
            if not isinstance(raw, dict) or raw.get("version") != 1:
                return _empty(), data
            return _normalise(raw), None
        except (ValueError, UnicodeError, TypeError, RecursionError):
            return _empty(), data

    def _change(self, change):
        with _PROCESS_LOCK:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            with _file_lock(self.state_dir/"library.lock"):
                state, damaged = self._read(strict=True)
                result = change(state)
                if result is _UNCHANGED and damaged is None:
                    return None
                data = (json.dumps(state, ensure_ascii=False, allow_nan=False, indent=2)+"\n").encode("utf-8")
                if damaged is not None:
                    # Preserve an unreadable/future-format file before the first
                    # intentional mutation. A read by itself never replaces it.
                    recovery = self.state_dir/("library-recovered-"+uuid.uuid4().hex+".json")
                    _atomic_write(recovery, damaged)
                _atomic_write(self.path, data)
                return None if result is _UNCHANGED else result

    def snapshot(self):
        """Read favourites, all saved summaries and UI settings together.

        Each call reads the state file once and returns independent values.
        Games without saved totals are absent from summaries; summary(game_id)
        still provides their default zero counts. Reading never creates a state
        directory, lock, recovery copy or other file.
        """
        state, _damaged = self._read()
        return {"favorites":set(state["favorites"]),
                "summaries":{ident:_summary(values) for ident,values in state["totals"].items()},
                "ui":state["ui"]}

    @property
    def favorites(self):
        return set(self._read()[0]["favorites"])

    def is_favorite(self, game_id):
        return _game_id(game_id) in self.favorites

    def set_favorite(self, game_id, favorite):
        ident = _game_id(game_id)
        if not isinstance(favorite, bool):
            raise ValueError("Favorite must be true or false")
        def change(state):
            values = set(state["favorites"])
            values.add(ident) if favorite else values.discard(ident)
            state["favorites"] = sorted(values)
            return favorite
        return self._change(change)

    def toggle_favorite(self, game_id):
        ident = _game_id(game_id)
        def change(state):
            values = set(state["favorites"])
            selected = ident not in values
            values.add(ident) if selected else values.discard(ident)
            state["favorites"] = sorted(values)
            return selected
        return self._change(change)

    def get_ui(self, key, default=None):
        value = self._read()[0]["ui"].get(key, default)
        return json.loads(json.dumps(value))

    def set_ui(self, key, value):
        if not isinstance(key, str) or not key or len(key) > 80 or any(not c.isprintable() for c in key):
            raise ValueError("Invalid UI setting name")
        if key == "last_selected" and value is not None:
            _game_id(value)
        try:
            value = json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
        except (ValueError, TypeError, OverflowError, RecursionError) as exc:
            raise ValueError("UI settings must be finite JSON values") from exc
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True)
        def change(state):
            # Compare the freshly read value under the mutation lock, including
            # JSON types: Python equality alone conflates True, 1 and 1.0.
            if key in state["ui"] and json.dumps(state["ui"][key], ensure_ascii=False, allow_nan=False, sort_keys=True) == encoded:
                return _UNCHANGED
            state["ui"][key] = value
        return self._change(change)

    @property
    def last_selected(self):
        return self.get_ui("last_selected")

    @last_selected.setter
    def last_selected(self, game_id):
        self.set_ui("last_selected", game_id)

    def record_launch(self, game_id):
        ident = _game_id(game_id)
        started = _timestamp(self.clock())
        if started is None:
            raise ValueError("Invalid launch timestamp")
        token = uuid.uuid4().hex
        def change(state):
            # A previous unobserved session may belong to a launcher that was
            # closed. Do not invent its end time or count offline elapsed time.
            for row in state["history"]:
                if row["game_id"] == ident and row["status"] == "running":
                    row["status"] = "interrupted"
            state["history"].append({"token":token,"game_id":ident,"started_at":started,"ended_at":None,"observed_until":None,"duration_seconds":0.0,"returncode":None,"status":"running"})
            state["history"] = state["history"][-HISTORY_LIMIT:]
            totals = state["totals"].setdefault(ident,{"launches":0,"playtime_seconds":0.0,"last_played":None})
            totals["launches"] += 1
            totals["last_played"] = started
            return token
        return self._change(change)

    def record_exit(self, game_id, returncode=0, duration_seconds=None):
        """Finish one running session; repeated completion is a no-op."""
        return self._complete(game_id,returncode,duration_seconds,"finished")

    def record_detach(self, game_id, duration_seconds=None):
        """Stop observing a live game without claiming that the game ended."""
        return self._complete(game_id,None,duration_seconds,"detached")

    def _complete(self, game_id, returncode, duration_seconds, status):
        ident = _game_id(game_id)
        ended = _timestamp(self.clock())
        if ended is None:
            raise ValueError("Invalid completion timestamp")
        if returncode is not None and (not isinstance(returncode, int) or isinstance(returncode, bool)):
            raise ValueError("Return code must be an integer or None")
        if duration_seconds is not None and _number(duration_seconds, None) is None:
            raise ValueError("Playtime must be a finite non-negative number")
        def change(state):
            row = next((r for r in reversed(state["history"]) if r["game_id"]==ident and r["status"]=="running"),None)
            if row is None:
                return None
            duration = float(duration_seconds) if duration_seconds is not None else max(0.0,ended-row["started_at"])
            observed_until=max(ended,row["started_at"])
            row.update(ended_at=observed_until if status=="finished" else None,observed_until=observed_until,duration_seconds=duration,returncode=returncode,status=status)
            totals = state["totals"].setdefault(ident,{"launches":1,"playtime_seconds":0.0,"last_played":row["started_at"]})
            totals["playtime_seconds"] += duration
            return dict(row)
        return self._change(change)

    def summary(self, game_id):
        ident = _game_id(game_id)
        return _summary(self._read()[0]["totals"].get(ident))

    def recent_ids(self, limit=12):
        if not isinstance(limit,int) or isinstance(limit,bool) or limit<0:
            raise ValueError("Limit must be a non-negative integer")
        state = self._read()[0]
        values = []
        for row in reversed(state["history"]):
            if row["game_id"] not in values:
                values.append(row["game_id"])
        for ident,totals in sorted(state["totals"].items(),key=lambda pair:(pair[1]["last_played"] or 0,pair[0]),reverse=True):
            if totals["last_played"] is not None and ident not in values:
                values.append(ident)
        return values[:limit]

    def history(self, limit=50):
        if not isinstance(limit,int) or isinstance(limit,bool) or limit<0:
            raise ValueError("Limit must be a non-negative integer")
        return [dict(row) for row in reversed(self._read()[0]["history"])][:limit]

    def completed_history(self, limit=50):
        """Return actual observed completions, excluding live/detached sessions."""
        if not isinstance(limit,int) or isinstance(limit,bool) or limit<0:
            raise ValueError("Limit must be a non-negative integer")
        return [dict(row) for row in reversed(self._read()[0]["history"]) if row["status"]=="finished"][:limit]
