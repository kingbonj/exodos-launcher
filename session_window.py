# SPDX-License-Identifier: GPL-3.0-or-later
"""Targeted Cinnamon/X11 window controls for managed native DOSBox processes.

No window-title matching, keyboard injection, or fallback to another game's
window. Python Xlib is imported only when one of these actions is requested.
"""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import time


class FocusError(RuntimeError):
    """A managed DOSBox window could not be safely identified or controlled."""


def _verify_process(process):
    try:
        pid = process.pid
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
            raise FocusError("This game has no valid managed process.")
        if process.poll() is not None:
            raise FocusError("This game has already closed.")
        proc = Path("/proc")/str(pid)
        if proc.stat().st_uid != os.getuid():
            raise FocusError("The game's process belongs to another user.")
        executable = str((proc/"exe").readlink()).removesuffix(" (deleted)")
        if Path(executable).resolve() != Path("/usr/bin/dosbox").resolve():
            raise FocusError("The running process is not the managed DOSBox executable.")
        return pid
    except FocusError:
        raise
    except (AttributeError, OSError, ValueError, RuntimeError) as error:
        raise FocusError("The DOSBox process is no longer available.") from error


def _load_xlib():
    try:
        from Xlib import X, display, error, protocol
    except ImportError as problem:
        raise FocusError("Window controls need Python Xlib on the Cinnamon X11 desktop.") from problem
    return X, display, error, protocol


def _property(window, atom, X):
    value = window.get_full_property(atom, X.AnyPropertyType)
    if value is None or value.format != 32:
        return []
    return list(value.value)


def _matches(window, pid, connection, X):
    value = _property(window, connection.intern_atom("_NET_WM_PID"), X)
    if len(value) != 1 or value[0] != pid:
        return False
    classes = window.get_wm_class() or ()
    names = [(item.decode(errors="replace") if isinstance(item, bytes) else str(item)).casefold() for item in classes]
    return "dosbox" in names and not window.get_attributes().override_redirect


def _find_window(connection, root, pid, X, errors):
    clients = _property(root, connection.intern_atom("_NET_CLIENT_LIST"), X)
    if not clients:
        raise FocusError("The desktop window manager has no ready game windows yet.")
    matches = []
    for identifier in dict.fromkeys(clients):
        try:
            candidate = connection.create_resource_object("window", int(identifier))
            if _matches(candidate, pid, connection, X):
                matches.append(candidate)
        except errors.XError:
            continue  # A different application may have closed during the scan.
    if not matches:
        raise FocusError("This game's DOSBox window is not ready or has already closed.")
    if len(matches) != 1:
        raise FocusError("This game has several DOSBox windows. Select its window from the desktop panel.")
    return matches[0]


@contextmanager
def _target(process, display_name):
    pid = _verify_process(process)
    if not display_name and not os.environ.get("DISPLAY"):
        raise FocusError("Window controls require the Cinnamon X11 desktop.")
    X, display, errors, protocol = _load_xlib()
    connection = None
    try:
        connection = display.Display(display_name)
        root = connection.screen().root
        window = _find_window(connection, root, pid, X, errors)
        # Recheck the live child and window immediately before any request.
        if _verify_process(process) != pid or not _matches(window, pid, connection, X):
            raise FocusError("The game window changed. Try the action again.")
        yield connection, root, window, X, errors, protocol
    except FocusError:
        raise
    except (errors.XError, errors.DisplayError, errors.ConnectionClosedError, OSError, ValueError, RuntimeError) as problem:
        raise FocusError("The DOSBox window is no longer available on this desktop.") from problem
    finally:
        if connection is not None:
            try:
                connection.close()
            except (OSError, errors.XError, errors.DisplayError, errors.ConnectionClosedError):
                pass


def _on_error(issues):
    def remember(error, request):
        issues.append(error)
        return True
    return remember


def _request(root, window, message, data, connection, X, protocol, onerror):
    root.send_event(protocol.event.ClientMessage(
        window=window, client_type=connection.intern_atom(message), data=(32, data)
    ), event_mask=X.SubstructureRedirectMask|X.SubstructureNotifyMask, onerror=onerror)


def _contains_focus(connection, window, root, errors):
    focused = connection.get_input_focus().focus
    for _ in range(24):
        identifier = getattr(focused, "id", focused)
        if identifier == window.id:
            return True
        if identifier in (0, 1, root.id) or not hasattr(focused, "query_tree"):
            return False
        try:
            focused = focused.query_tree().parent
        except errors.XError:
            return False
    return False


def focus_process(process, *, display_name=None, timestamp=0, timeout=0.65):
    """Unminimize and activate exactly this managed process's DOSBox window.

    Returns its X window ID after confirming focus. ``timestamp`` may be the
    current GTK event timestamp. This function never forces focus to another
    process when the target is absent, ambiguous, or exits during the request.
    """
    with _target(process, display_name) as (connection, root, window, X, errors, protocol):
        issues = []
        remember = _on_error(issues)
        stamp = int(timestamp) & 0xFFFFFFFF
        desktop = _property(window, connection.intern_atom("_NET_WM_DESKTOP"), X)
        current = _property(root, connection.intern_atom("_NET_CURRENT_DESKTOP"), X)
        if len(desktop) == 1 and desktop[0] != 0xFFFFFFFF and desktop != current:
            _request(root, root, "_NET_CURRENT_DESKTOP", [desktop[0], stamp, 0, 0, 0], connection, X, protocol, remember)
        # ICCCM MapWindow requests deiconification; the WM retains control of
        # placement and decorations. _NET_ACTIVE_WINDOW is a user desktop action.
        window.map(onerror=remember)
        active = _property(root, connection.intern_atom("_NET_ACTIVE_WINDOW"), X)
        _request(root, window, "_NET_ACTIVE_WINDOW", [2, stamp, active[0] if active else 0, 0, 0], connection, X, protocol, remember)
        connection.sync()
        deadline = time.monotonic()+max(0.0, min(float(timeout), 1.0))
        while True:
            if issues:
                raise FocusError("The game window closed before it could be activated.")
            if process.poll() is not None:
                raise FocusError("This game closed before its window could be activated.")
            active = _property(root, connection.intern_atom("_NET_ACTIVE_WINDOW"), X)
            if active == [window.id] and _contains_focus(connection, window, root, errors):
                return window.id
            if time.monotonic() >= deadline:
                raise FocusError("The desktop did not activate this game's window. Try again from the tray.")
            time.sleep(0.025)


def request_close(process, *, display_name=None, timestamp=0):
    """Send WM_DELETE_WINDOW only to the verified managed DOSBox client.

    Returns the targeted X window ID. This requests normal SDL window closure;
    it does not wait for process exit or send signals to other applications.
    """
    with _target(process, display_name) as (connection, root, window, X, errors, protocol):
        delete = connection.intern_atom("WM_DELETE_WINDOW")
        if delete not in (window.get_wm_protocols() or []):
            raise FocusError("This DOSBox window does not support normal window closing.")
        issues = []
        window.send_event(protocol.event.ClientMessage(
            window=window, client_type=connection.intern_atom("WM_PROTOCOLS"),
            data=(32, [delete, int(timestamp) & 0xFFFFFFFF, 0, 0, 0])
        ), event_mask=0, onerror=_on_error(issues))
        connection.sync()
        if issues:
            raise FocusError("The game window closed before it received the close request.")
        return window.id
