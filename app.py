#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Native GTK library and system-tray interface for the installed DOS games."""
from __future__ import annotations

import argparse
import library_catalogue
from dataclasses import replace
import json
from pathlib import Path
import random
import re
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit

VERSION = "1.9.0"
APP_ID = "io.github.kingbonj.ExoDOSLauncher"
ASSET_DIR = Path(__file__).resolve().parent
ICON_FILE = ASSET_DIR / "exodos-launcher.png"
CGA_EDITIONS = frozenset({"ultima0", "Ultima1", "Ultima2", "Ultima3"})


def has_cga_edition(game):
    if game.id not in CGA_EDITIONS:
        return False
    config = game.config.with_name("dosbox_cga.conf")
    return config.is_file() and not config.is_symlink()


def game_for_edition(game, edition):
    """Keep identity, saves and locks on the installed title for either edition."""
    if game.id not in CGA_EDITIONS or edition != "cga":
        return game
    if not has_cga_edition(game):
        raise FileNotFoundError("The original CGA configuration is missing. Refresh the library.")
    return replace(game, config=game.config.with_name("dosbox_cga.conf"), sounds=("original",))


def top100_ranks(metadata):
    """Valid source ranks, including packages covering several list entries."""
    if not isinstance(metadata, dict):
        return ()
    values = metadata.get("top100_ranks", [])
    if not isinstance(values, (list, tuple)):
        values = []
    values = [metadata.get("top100_rank"), *values]
    return tuple(sorted({value for value in values
                         if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 100}))


def top100_titles(metadata):
    if not isinstance(metadata, dict) or not isinstance(metadata.get("top100_titles"), (list, tuple)):
        return []
    return [title.strip() for title in metadata["top100_titles"] if isinstance(title, str) and title.strip()]


def top100_note(metadata):
    ranks = top100_ranks(metadata)
    if not ranks:
        return ""
    values, titles = metadata.get("top100_ranks", []), metadata.get("top100_titles", [])
    named = {}
    if isinstance(values, (list, tuple)) and isinstance(titles, (list, tuple)):
        for rank, title in zip(values, titles):
            if isinstance(rank, int) and not isinstance(rank, bool) and rank in ranks and isinstance(title, str) and title.strip():
                named.setdefault(rank, []).append(title.strip())
    return "PlayClassic Top 100\n" + "\n".join(
        f"#{rank}" + (" · " + " / ".join(dict.fromkeys(named[rank])) if rank in named else "") for rank in ranks)


def top100_url(value):
    if not isinstance(value, str) or "\\" in value or any(ord(char) < 33 for char in value):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme.casefold() == "https" and parsed.netloc.casefold() == "playclassic.games" and parsed.path.startswith("/games/"):
            return value
    except ValueError:
        pass
    return None


def top100_entries(data):
    """Validate the complete source ranking; local availability is separate."""
    if not isinstance(data, list):
        raise ValueError("The Top 100 catalogue must contain an ordered list")
    entries = {}
    for item in data:
        if not isinstance(item, dict):
            raise ValueError("Invalid Top 100 entry")
        rank, title = item.get("rank"), item.get("title")
        if not isinstance(rank, int) or isinstance(rank, bool) or not 1 <= rank <= 100 or rank in entries:
            raise ValueError("Invalid or duplicate Top 100 rank")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("A Top 100 title is missing")
        ident, year, note = item.get("id"), item.get("year"), item.get("note")
        entries[rank] = {"rank":rank, "title":title.strip(),
                         "id":ident if isinstance(ident, str) and ident else None,
                         "year":str(year).strip() if isinstance(year, (str, int)) and not isinstance(year, bool) else "",
                         "url":top100_url(item.get("url")),
                         "note":note.strip() if isinstance(note, str) else ""}
    if set(entries) != set(range(1, 101)):
        raise ValueError("The Top 100 catalogue must contain all 100 ranks")
    return [entries[rank] for rank in range(1, 101)]


def main() -> int:
    parser = argparse.ArgumentParser(description="Native eXoDOS game library")
    parser.add_argument("--tray", action="store_true", help="Start with the library hidden in the tray")
    parser.add_argument("--list", action="store_true", help="List installed games without opening a window")
    parser.add_argument("--json", action="store_true", help="Use JSON with --list")
    parser.add_argument("--smoke", action="store_true", help="Check the native UI, then close without launching a game")
    parser.add_argument("--quit", action="store_true", help="Quit the running launcher")
    parser.add_argument("--version", action="version", version=f"eXoDOS Launcher {VERSION}")
    args = parser.parse_args()
    from core import discover_games, SOUND_LABELS
    if args.list:
        games = discover_games()
        if args.json:
            print(json.dumps([{"id": g.id, "name": g.name, "sounds": list(g.sounds)} for g in games], indent=2))
        else:
            for game in games:
                print(f"{game.id}\t{game.name}\t" + ", ".join(SOUND_LABELS.get(s, s) for s in game.sounds))
        return 0
    return run_gui(args)


def run_gui(args) -> int:
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk, Gio, GLib, Gdk, GObject, GdkPixbuf, Pango
    from core import LaunchManager, discover_games, library_root, SOUND_LABELS, load_preferences, save_preferences
    from library_state import LibraryState
    from library_view import CSS, GameShelf, card_caption, display_name, draw_art, image_for, search_terms
    from gallery_view import ScreenshotGallery
    from session_window import FocusError, focus_process, request_close
    import storage
    from storage_view import StorageDialog
    from game_manager import GameManager
    from manage_view import ManagementDialog
    GLib.set_prgname("exodos-launcher-smoke" if args.smoke else "exodos-launcher")
    GLib.set_application_name("eXoDOS")

    class Launcher(Gtk.Application):
        def __init__(self):
            flags = Gio.ApplicationFlags.HANDLES_COMMAND_LINE
            if args.smoke:
                flags |= Gio.ApplicationFlags.NON_UNIQUE
            super().__init__(application_id=APP_ID + (".Smoke" if args.smoke else ""), flags=flags)
            self.add_main_option("tray", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE, "Start in system tray", None)
            self.add_main_option("quit", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE, "Quit launcher", None)
            self.add_main_option("smoke", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE, "Check native UI", None)
            self.window = None
            self.tray = None
            self.tray_backend = "none"
            self.games = []
            self.rows = {}
            self.selected = None
            self.loading_selection = False
            self.prefs = {}
            self.startup_error = None
            self.manager = None
            self.smoke_scheduled = False
            self.requested_stops = set()
            self.catalogue = {}
            self.screenshots = []
            self.screenshot_index = 0
            self.screenshot_pixbuf = None
            self.smoke_failed = False
            self.library_state = None
            self.smoke_state_dir = None
            self.loading_controls = True
            self.ui_ready = False
            self.geometry_source = 0
            self.window_maximized = False
            self.normal_size = None
            self.session_started = {}
            self.viewer = None
            self.last_activity = "Ready"
            self.state_summaries = {}
            self.state_favorites = set()
            self.saved_ui = {}
            self.art_labels = []
            self.cover_index = None
            self.views = None
            self.reveal_idle = 0
            self.storage_dialog = None
            self.preparing = set()
            self.management_dialog = None
            self.top100_dialog = None
            self.closing = False

        def do_startup(self):
            Gtk.Application.do_startup(self)
            self.hold()
            try:
                self.prefs = load_preferences()
            except Exception as exc:
                self.startup_error = f"Could not read saved sound choices: {exc}"
            self.manager = LaunchManager()
            if args.smoke:
                # A tester can click the window before the timed checks begin.
                # This instance must never start a real game.
                self.manager.launch = lambda *_a, **_kw: None
                self.smoke_state_dir = tempfile.TemporaryDirectory(prefix="exodos-ui-smoke-")
                self.library_state = LibraryState(state_dir=Path(self.smoke_state_dir.name))
            else:
                self.library_state = LibraryState()
            self.refresh_state_cache()
            for name, handler in [("show", self.present_library), ("quit", self.request_quit),
                                  ("refresh", self.refresh), ("search", self.focus_search),
                                  ("favorite", self.toggle_selected_favorite), ("screenshot", self.open_screenshot),
                                  ("grid", lambda: self.set_view("grid", True)), ("details", lambda: self.set_view("details", True)),
                                  ("pick", self.pick_game), ("help", self.show_help), ("about", self.show_about),
                                  ("storage", self.show_storage), ("manage", self.show_management)]:
                action = Gio.SimpleAction.new(name, None)
                action.connect("activate", lambda _action, _parameter, cb=handler: cb())
                self.add_action(action)
            self.set_accels_for_action("app.quit", ["<Primary>q"])
            self.set_accels_for_action("app.refresh", ["<Primary>r"])
            self.set_accels_for_action("app.search", ["<Primary>f"])
            self.set_accels_for_action("app.favorite", ["<Primary>d"])
            self.set_accels_for_action("app.screenshot", ["<Primary>i"])
            self.set_accels_for_action("app.help", ["F1"])
            self.set_accels_for_action("app.grid", ["<Primary>1", "<Alt>Left"])
            self.set_accels_for_action("app.details", ["<Primary>2"])
            self.set_accels_for_action("app.pick", ["<Primary>g"])
            provider = Gtk.CssProvider()
            provider.load_from_data(CSS)
            Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            self.make_tray()
            GLib.timeout_add(750, self.poll_games)

        def do_command_line(self, command_line):
            options = list(command_line.get_arguments())[1:]
            parsed = command_line.get_options_dict()
            if "--quit" in options or parsed.contains("quit"):
                self.request_quit()
                return 0
            self.ensure_window()
            if ("--tray" in options or parsed.contains("tray")) and self.tray is not None:
                self.window.hide()
            else:
                self.present_library()
            if args.smoke and not self.smoke_scheduled:
                self.smoke_scheduled = True
                GLib.timeout_add(2200, self.finish_smoke)
            return 0

        def do_activate(self):
            self.present_library()

        def do_shutdown(self):
            self.closing = True
            self.save_layout()
            if self.geometry_source:
                GLib.source_remove(self.geometry_source)
                self.geometry_source = 0
            if self.library_state is not None and self.manager is not None:
                for game_id in list(self.manager.running):
                    started = self.session_started.pop(game_id, None)
                    if started is not None:
                        self.state_call("record_detach", game_id, max(0, time.monotonic() - started))
            if self.manager is not None and hasattr(self.manager, "shutdown"):
                try:
                    self.manager.shutdown()
                except Exception as exc:
                    print(f"Could not release launcher resources: {exc}", file=sys.stderr)
            if self.tray is not None:
                try:
                    if self.tray_backend == "AyatanaAppIndicator":
                        self.tray.set_status(self.indicator_module.IndicatorStatus.PASSIVE)
                    else:
                        self.tray.set_visible(False)
                except Exception:
                    pass
            Gtk.Application.do_shutdown(self)
            if self.smoke_state_dir is not None:
                self.smoke_state_dir.cleanup()

        def state_call(self, method, *values):
            try:
                result = getattr(self.library_state, method)(*values)
                if method in {"set_favorite", "toggle_favorite", "record_launch", "record_exit", "record_detach"} and values:
                    self.refresh_state_cache()
                elif method == "set_ui":
                    self.saved_ui[values[0]] = values[1]
                return result
            except Exception as exc:
                print(f"Could not save library state: {exc}", file=sys.stderr)
                if self.window and self.ui_ready:
                    self.footer.set_text("Library changes could not be saved. Check available disk space.")
                return None

        def refresh_state_cache(self):
            state = self.library_state.snapshot()
            self.state_summaries = state["summaries"]
            self.state_favorites = state["favorites"]
            self.saved_ui = state["ui"]

        def game_summary(self, game_id):
            return self.state_summaries.get(game_id, {"launches": 0, "playtime_seconds": 0, "last_played": None})

        def is_favorite(self, game_id):
            return game_id in self.state_favorites

        def workarea(self):
            display = Gdk.Display.get_default()
            monitor = display.get_primary_monitor() or display.get_monitor(0)
            return monitor.get_workarea()

        @staticmethod
        def saved_int(values, key, default):
            try:
                value = values.get(key, default)
                return int(value) if not isinstance(value, bool) else default
            except (TypeError, ValueError, OverflowError):
                return default

        def schedule_layout_save(self, *_args):
            self.adjust_gallery_height()
            if not self.ui_ready:
                return False
            if self.geometry_source:
                GLib.source_remove(self.geometry_source)
            self.geometry_source = GLib.timeout_add(500, self.save_layout)
            return False

        def adjust_gallery_height(self):
            if self.window is None or not hasattr(self, "gallery"):
                return
            compact = self.window.get_size()[1] < 700
            if hasattr(self, "sound_heading"):
                width = self.window.get_size()[0] - self.pane.get_position()
                self.sound_heading.set_visible(width >= 735)
                self.art_label.set_visible(width >= 590)
            self.gallery.set_compact(compact)

        def window_state_changed(self, _window, event):
            self.window_maximized = bool(event.new_window_state & Gdk.WindowState.MAXIMIZED)
            self.schedule_layout_save()
            return False

        def save_layout(self):
            self.geometry_source = 0
            if self.window is None or not self.ui_ready:
                return GLib.SOURCE_REMOVE
            if not self.window_maximized:
                self.normal_size = tuple(self.window.get_size())
            width, height = self.normal_size or self.window.get_size()
            sidebar = self.pane.get_position()
            if self.views.get_visible_child_name() != "details" or sidebar < 100:
                sidebar = self.sidebar_width
            self.sidebar_width = sidebar
            self.state_call("set_ui", "window", {"width": int(width), "height": int(height),
                                                    "sidebar": sidebar,
                                                    "maximized": self.window_maximized})
            return GLib.SOURCE_REMOVE

        @staticmethod
        def playtime_text(seconds):
            minutes = max(0, int(float(seconds or 0) // 60))
            if minutes < 1:
                return "under a minute"
            if minutes < 60:
                return f"{minutes} min"
            hours, remainder = divmod(minutes, 60)
            return f"{hours} hr" + (f" {remainder} min" if remainder else "")

        @staticmethod
        def relative_time(timestamp):
            if not timestamp:
                return "Never played"
            elapsed = max(0, time.time() - float(timestamp))
            if elapsed < 60:
                return "Just now"
            if elapsed < 3600:
                return f"{int(elapsed // 60)} min ago"
            if elapsed < 86400:
                return f"{int(elapsed // 3600)} hr ago"
            if elapsed < 172800:
                return "Yesterday"
            return f"{int(elapsed // 86400)} days ago"

        def history_text(self, game_id):
            summary = self.game_summary(game_id)
            if not summary.get("launches"):
                return "Not played from this library yet"
            count = summary["launches"]
            return (f"{self.relative_time(summary.get('last_played'))} · "
                    f"{count} launch{'es' if count != 1 else ''} · "
                    f"{self.playtime_text(summary.get('playtime_seconds', 0))} tracked")

        def finish_smoke(self):
            initial_details = self.stack.get_visible_child_name() == "game"
            attempts = []
            checks = {}
            errors = []
            selection_attempts = explicit_attempts = 0
            original_launch = self.manager.launch
            original_preferences = json.loads(json.dumps(self.prefs))
            self.manager.launch = lambda *a, **kw: attempts.append((a, kw))
            try:
                self.clear_filters()
                if self.games:
                    self.set_view("grid")
                    checks["visual_library"] = len(self.shelf.order) == len(self.games) and all(
                        row.preview for row in self.rows.values())
                    sample = self.games[-1]
                    self.shelf.buttons[sample.id].emit("clicked")
                    checks["art_opens_details"] = (self.selected == sample and self.views.get_visible_child_name() == "details")
                    self.set_view("grid")
                    for profile in ("creative", "gravis", "fixed"):
                        self.hardware.set_active_id(profile)
                        expected = {g.id for g in self.games if (len(g.sounds) == 1 if profile == "fixed" else profile in g.sounds)}
                        shown = {c.ident for c in self.shelf.flow.get_children() if c.get_child_visible()}
                        checks[profile + "_filter"] = set(self.shelf.order) == expected == shown
                    self.clear_filters()
                    self.refresh()
                    checks["refresh_gallery"] = len(self.shelf.order) == len(self.games)
                    checks.update(self.smoke_top100())
                    edition_game = next((g for g in self.games if has_cga_edition(g)), None)
                    ordinary = next((g for g in self.games if not has_cga_edition(g)), None)
                    if edition_game and ordinary:
                        self.open_details(edition_game.id)
                        self.edition_combo.set_active_id("cga")
                        self.open_details(ordinary.id)
                        checks["edition_only_when_available"] = not self.edition_row.get_visible()
                        self.open_details(edition_game.id)
                        checks["edition_saved"] = (self.edition_row.get_visible() and
                            self.edition_combo.get_active_id() == "cga" and self.sound_combo.get_active_id() == "original")
                        self.edition_combo.set_active_id("enhanced")
                    self.pick_game()
                    checks["pick_details"] = self.views.get_visible_child_name() == "details" and self.selected is not None
                    cover = next((g for g in self.games if self.media_path(self.catalogue.get(g.id, {}).get("boxart"))), None)
                    if cover:
                        self.open_details(cover.id)
                        self.cover_button.emit("clicked")
                        checks["box_viewer"] = self.viewer is not None and self.art_labels[self.screenshot_index] == "Box art"
                        if self.viewer:
                            self.viewer.destroy()
                        self.gallery.tiles[0].emit("clicked")
                        checks["gallery_tiles"] = (self.screenshot_index == 0 and self.viewer is not None
                                                   and len(self.gallery.tiles) == len(self.screenshots))
                        if self.viewer:
                            self.viewer.destroy()
                        self.gallery.select(len(self.screenshots) - 1)
                        gesture = type("Gesture", (), {"set_state": lambda *_: None})()
                        self.gallery.drag_begin(gesture, 0, 0)
                        self.gallery.drag_update(gesture, -80, 0)
                        self.gallery.drag_end(gesture, -80, 0)
                        self.gallery._end_drag()
                        checks["gallery_drag_wrap"] = self.screenshot_index == 0 and self.viewer is None
                        self.gallery.step(-1)
                        checks["gallery_reverse_wrap"] = self.screenshot_index == len(self.screenshots) - 1
                for row in list(self.rows.values())[:2]:
                    self.listbox.select_row(row)
                    self.listbox.emit("row-activated", row)
                if self.games:
                    game = self.games[0]
                    self.listbox.select_row(self.rows[game.id])
                    self.favorite_button.set_active(True)
                    self.library_filter.set_active_id("favorites")
                    visible = [row for row in self.listbox.get_children() if self.row_filter(row)]
                    checks["favorites_filter"] = len(visible) == 1 and visible[0].game.id == game.id
                    self.clear_filters()
                    recent_game = self.games[-1]
                    self.state_call("record_launch", recent_game.id)
                    self.state_call("record_exit", recent_game.id, 0, 65)
                    self.library_filter.set_active_id("recent")
                    visible = [row for row in self.listbox.get_children() if self.row_filter(row)]
                    checks["recent_filter"] = len(visible) == 1 and visible[0].game.id == recent_game.id
                    checks["history"] = self.game_summary(recent_game.id).get("playtime_seconds") == 65
                    self.clear_filters()
                    self.sort_combo.set_active_id("recent")
                    checks["recent_sort"] = self.listbox.get_children()[0].game.id == recent_game.id
                    self.sort_combo.set_active_id("name")
                    names = [row.game.name.casefold() for row in self.listbox.get_children()]
                    checks["title_sort"] = names == sorted(names)
                    query = next((self.metadata_text(self.catalogue.get(g.id, {}).get("developer"))
                                  for g in self.games if self.catalogue.get(g.id, {}).get("developer")), "")
                    if query:
                        self.search.set_text(query)
                        self.filter_games()
                        checks["metadata_search"] = any(self.row_filter(row) for row in self.listbox.get_children())
                    self.search.set_text("zz__exodos_no_matching_title__zz")
                    self.filter_games()
                    checks["empty_filter_state"] = self.selected is None and self.stack.get_visible_child_name() == "empty"
                    self.clear_filters()
                    gallery = next((row for row in self.listbox.get_children()
                                    if sum(bool(self.media_path(p)) for p in
                                           self.catalogue.get(row.game.id, {}).get("screenshots", [])) > 1), None)
                    if gallery:
                        self.listbox.select_row(gallery)
                        self.gallery.select(0)
                        self.open_screenshot()
                        if self.viewer is not None:
                            count = len(self.screenshots)
                            self.viewer_key(self.viewer, type("Key", (), {"keyval": Gdk.KEY_Right})())
                            moved = self.screenshot_index == (1 % count)
                            self.viewer_key(self.viewer, type("Key", (), {"keyval": Gdk.KEY_Escape})())
                            checks["viewer_keyboard"] = moved and self.viewer is None
                        else:
                            checks["viewer_keyboard"] = False
                    self.save_layout()
                    layout = self.library_state.get_ui("window", {})
                    checks["layout_saved"] = isinstance(layout, dict) and layout.get("width", 0) > 0
                selection_attempts = len(attempts)
                if self.selected:
                    self.launch_button.emit("clicked")
                explicit_attempts = len(attempts) - selection_attempts
                if self.selected:
                    game_id = self.selected.id
                    self.session_started.pop(game_id, None)
                    before = self.game_summary(game_id).get("launches", 0)
                    def fail_launch(*_a, **_kw):
                        raise RuntimeError("Expected smoke-test launch failure")
                    self.manager.launch = fail_launch
                    self.launch_button.emit("clicked")
                    checks["failed_launch_not_counted"] = self.game_summary(game_id).get("launches", 0) == before
                    self.manager.launch = lambda *_a, **_kw: type("Exited", (), {"poll": lambda _self: 3})()
                    self.launch_button.emit("clicked")
                    completed = self.library_state.completed_history(limit=1)
                    checks["immediate_exit_recorded"] = bool(completed and completed[0].get("game_id") == game_id and
                                                              completed[0].get("returncode") == 3 and
                                                              completed[0].get("duration_seconds") == 0 and
                                                              game_id not in self.session_started and
                                                              "Playing" not in self.footer.get_text())
            except Exception as exc:
                errors.append(str(exc))
            finally:
                if self.viewer is not None:
                    self.viewer.destroy()
                self.manager.launch = original_launch
                self.prefs = original_preferences
            if not self.games:
                checks["empty_library"] = self.selected is None and self.stack.get_visible_child_name() == "empty"
            self.smoke_failed = ((bool(self.games) and not initial_details) or bool(errors) or not all(checks.values()) or
                                 bool(selection_attempts) or bool(self.selected and explicit_attempts != 1))
            print(json.dumps({"ui": "GTK3", "tray": self.tray_backend, "games": len(self.games),
                              "window_visible": self.window.get_visible(),
                              "selected": self.selected.id if self.selected else None,
                              "selection_launches": bool(selection_attempts),
                              "initial_details_visible": initial_details,
                              "explicit_launch_calls": explicit_attempts,
                              "catalogue_entries": len(self.catalogue),
                              "screenshots": len(self.screenshots),
                              "screenshot_loaded": self.screenshot_pixbuf is not None,
                              "has_description": bool(self.selected and self.catalogue.get(self.selected.id, {}).get("description")),
                              "isolated_library_state": self.smoke_state_dir is not None,
                              "feature_checks": checks, "errors": errors}), flush=True)
            self.quit()
            return GLib.SOURCE_REMOVE

        def smoke_top100(self):
            """Use in-memory ranks; the catalogue and real user state stay untouched."""
            if len(self.games) < 2:
                return {"top100_collection": True}
            original = self.catalogue
            previous_sort = self.sort_combo.get_active_id()
            checks = {}
            first, second = self.games[0], self.games[-1]
            try:
                self.catalogue = {ident: {key: value for key, value in data.items()
                                         if key not in {"top100_rank", "top100_ranks", "top100_titles"}}
                                  for ident, data in original.items()}
                self.catalogue.setdefault(first.id, {}).update(top100_rank=42, top100_ranks=[42, 77],
                                                               top100_titles=["Fixture base", "Fixture expansion"])
                self.catalogue.setdefault(second.id, {}).update(top100_rank=3)
                self.sort_combo.set_active_id("playtime")
                self.library_filter.set_active_id("top100")
                expected = [second.id, first.id]
                listed = [row.game.id for row in self.listbox.get_children() if self.row_filter(row)]
                checks["top100_collection"] = self.shelf.order == listed == expected
                checks["top100_rank_label"] = self.sort_controls.get_visible_child_name() == "top100"
                button = self.shelf.buttons[first.id]
                checks["top100_multiple_ranks"] = ("#77" in button.get_tooltip_text() and
                                                    "Fixture expansion" in button.get_tooltip_text() and
                                                    "ranks 42, 77" in button.get_accessible().get_name())
                self.listbox.select_row(self.rows[first.id])
                self.filter_games()
                checks["top100_keeps_selection"] = self.selected is not None and self.selected.id == first.id
                ranking = [{"rank":rank, "title":f"Fixture missing {rank}", "year":1995,
                            "url":f"https://playclassic.games/games/dos/play/fixture-{rank}/", "id":None}
                           for rank in range(1, 101)]
                ranking[0].update(title="Fixture local", id=first.id)
                ranking[1].update(title="Fixture removed", id="not-installed-fixture")
                dialog = self.show_top100(ranking)
                checks["top100_all_ranks"] = (dialog is not None and
                    [row.entry["rank"] for row in dialog.rank_rows] == list(range(1, 101)))
                if dialog is not None:
                    missing = dialog.rank_rows[1]
                    dialog.rank_list.select_row(missing)
                    dialog.rank_list.emit("row-activated", missing)
                    checks["top100_not_installed"] = (self.top100_dialog is dialog and
                        missing.status.get_text() == "Not installed" and not dialog.details_button.get_sensitive() and
                        dialog.source_link.get_uri() == ranking[1]["url"])
                    dialog.search_entry.set_text("#2")
                    dialog.refilter()
                    rank_search = [row for row in dialog.rank_rows if row.get_child_visible()] == [missing]
                    dialog.search_entry.set_text("Fixture local")
                    dialog.refilter()
                    checks["top100_all_ranks_search"] = rank_search and [row for row in dialog.rank_rows if row.get_child_visible()] == [dialog.rank_rows[0]]
                    dialog.rank_list.emit("row-activated", dialog.rank_rows[0])
                    checks["top100_rank_opens_details"] = (self.top100_dialog is None and self.selected is not None and
                        self.selected.id == first.id and self.views.get_visible_child_name() == "details")
                self.library_filter.set_active_id("all")
                checks["top100_preserves_sort"] = self.sort_combo.get_active_id() == "playtime"
            finally:
                if self.top100_dialog is not None:
                    self.top100_dialog.destroy()
                self.catalogue = original
                self.library_filter.set_active_id("all")
                self.sort_combo.set_active_id(previous_sort or "name")
                self.filter_games()
                self.update_selected_status()
            return checks

        def icon_image(self, size=64):
            try:
                pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(ICON_FILE), size, size, True)
                return Gtk.Image.new_from_pixbuf(pixbuf)
            except Exception:
                image = Gtk.Image.new_from_icon_name("utilities-terminal", Gtk.IconSize.DIALOG)
                image.set_pixel_size(size)
                return image

        def load_catalogue(self):
            self.catalogue = library_catalogue.read(self.media_root, ASSET_DIR, self.games)

        def media_path(self, relative):
            return library_catalogue.image(relative, self.media_root)

        @staticmethod
        def metadata_text(value):
            if isinstance(value, (list, tuple)):
                return ", ".join(str(item) for item in value if item is not None)
            return str(value) if value is not None else ""

        def show_game_info(self, game):
            data = self.catalogue.get(game.id, {})
            release = []
            for key in ("year", "genre"):
                text = self.metadata_text(data.get(key))
                if text:
                    release.append(text)
            players = self.metadata_text(data.get("players"))
            if players:
                release.append(players.replace("; ", " / "))
            self.release_label.set_text(" · ".join(release) or "DOS game")
            description = self.metadata_text(data.get("description")).strip()
            self.description_label.set_text(description or "No description is available for this game yet.")
            credits = []
            for key, label in (("developer", "Developer"), ("publisher", "Publisher")):
                text = self.metadata_text(data.get(key))
                if text:
                    credits.append(f"{label}: {text}")
            self.credits_label.set_text("\n".join(credits))
            game_source = self.set_source_link(self.game_source_link, data.get("source_url"))
            screenshot_source = self.set_source_link(self.screenshot_source_link, data.get("screenshots_url"))
            self.source_links.set_visible(game_source or screenshot_source)
            self.screenshots = []
            self.art_labels = []
            supplied = data.get("screenshots", [])
            if isinstance(supplied, list):
                for relative in supplied:
                    path = self.media_path(relative)
                    if path is not None and path not in self.screenshots:
                        self.screenshots.append(path)
                        self.art_labels.append("Title screen" if "-title-" in path.name else "Screenshot")
            title_path = self.media_path(data.get("title_image"))
            cover_path = self.media_path(data.get("boxart"))
            if title_path and not any("-title-" in p.name for p in self.screenshots):
                self.screenshots.append(title_path)
                self.art_labels.append("Title screen")
            if cover_path:
                self.screenshots.append(cover_path)
                self.art_labels.append("Box art")
            self.cover_index = len(self.screenshots) - 1 if cover_path else next(
                (i for i, p in enumerate(self.screenshots) if p == title_path or "-title-" in p.name), 0)
            self.cover_pixbuf = image_for(cover_path or title_path, 240, 320) or self.rows[game.id].preview
            self.cover_image.set_size_request(75, 97 if cover_path else 52)
            self.cover_image.queue_draw()
            label = "View box art" if cover_path else "View title screen"
            self.cover_button.set_tooltip_text(label)
            self.cover_button.get_accessible().set_name(label)
            self.cover_button.set_sensitive(bool(self.screenshots))
            self.gallery.set_items(self.screenshots, self.art_labels)
            self.adjust_gallery_height()
            self.screenshot_index = 0
            self.show_screenshot()

        def art_caption(self, index):
            if not self.art_labels:
                return ""
            kind = self.art_labels[index]
            return f"{kind}  ·  {index + 1} of {len(self.art_labels)}" if len(self.art_labels) > 1 else kind

        def choose_art(self, index):
            self.screenshot_index = index
            self.show_screenshot()

        def open_gallery_art(self, index):
            self.choose_art(index)
            self.open_screenshot()

        def open_cover(self, *_args):
            if self.screenshots:
                self.screenshot_index = self.cover_index
                self.show_screenshot()
                self.open_screenshot()

        @staticmethod
        def set_source_link(button, value):
            valid = False
            if isinstance(value, str) and not any(ord(char) < 32 for char in value):
                try:
                    parsed = urlsplit(value)
                    valid = parsed.scheme.casefold() in {"http", "https"} and bool(parsed.netloc)
                except ValueError:
                    pass
            button.set_visible(valid)
            if valid:
                button.set_uri(value)
                button.set_tooltip_text(value)
            return valid

        def change_screenshot(self, direction):
            if self.screenshots:
                self.screenshot_index = (self.screenshot_index + direction) % len(self.screenshots)
                self.show_screenshot()

        def open_screenshot(self):
            if not self.selected or not self.screenshots or self.screenshot_pixbuf is None:
                return
            self.set_view("details")
            if self.viewer is not None:
                self.viewer.present()
                return
            viewer = Gtk.Window(transient_for=self.window, modal=True)
            self.viewer = viewer
            viewer.set_title(f"{self.selected.name} — gallery")
            area = self.workarea()
            viewer.set_default_size(min(1080, max(320, area.width - 80)), min(760, max(300, area.height - 80)))
            viewer.set_icon_from_file(str(ICON_FILE))
            viewer.connect("destroy", self.viewer_closed)
            viewer.connect("key-press-event", self.viewer_key)
            header = Gtk.HeaderBar(title=self.selected.name, subtitle="Gallery · ← / → to browse · Esc to close")
            self.viewer_header = header
            header.set_show_close_button(True)
            viewer.set_titlebar(header)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            viewer.add(box)
            self.viewer_area = Gtk.DrawingArea()
            self.viewer_area.get_style_context().add_class("exo-screenshot")
            self.viewer_area.set_size_request(200, 150)
            self.viewer_area.connect("draw", self.draw_screenshot)
            box.pack_start(self.viewer_area, True, True, 0)
            bar = Gtk.Box(spacing=14)
            bar.set_margin_top(10)
            bar.set_margin_bottom(10)
            bar.set_margin_start(16)
            bar.set_margin_end(16)
            self.viewer_previous = Gtk.Button.new_from_icon_name("go-previous-symbolic", Gtk.IconSize.BUTTON)
            self.viewer_previous.set_tooltip_text("Previous screenshot · Left arrow")
            self.viewer_previous.get_accessible().set_name("Previous screenshot")
            self.viewer_previous.connect("clicked", lambda *_: self.change_screenshot(-1))
            bar.pack_start(self.viewer_previous, False, False, 0)
            self.viewer_count = Gtk.Label()
            bar.pack_start(self.viewer_count, True, True, 0)
            self.viewer_next = Gtk.Button.new_from_icon_name("go-next-symbolic", Gtk.IconSize.BUTTON)
            self.viewer_next.set_tooltip_text("Next screenshot · Right arrow")
            self.viewer_next.get_accessible().set_name("Next screenshot")
            self.viewer_next.connect("clicked", lambda *_: self.change_screenshot(1))
            bar.pack_end(self.viewer_next, False, False, 0)
            box.pack_end(bar, False, False, 0)
            viewer.show_all()
            self.update_viewer()
            viewer.present()

        def viewer_closed(self, *_args):
            self.viewer = None
            if self.window and hasattr(self, "gallery"):
                self.gallery.focus_selected()

        def viewer_key(self, _viewer, event):
            if event.keyval == Gdk.KEY_Escape:
                self.viewer.destroy()
                return True
            if event.keyval in (Gdk.KEY_Left, Gdk.KEY_Page_Up):
                self.change_screenshot(-1)
                return True
            if event.keyval in (Gdk.KEY_Right, Gdk.KEY_Page_Down):
                self.change_screenshot(1)
                return True
            if event.keyval == Gdk.KEY_Home and self.screenshots:
                self.screenshot_index = 0
                self.show_screenshot()
                return True
            if event.keyval == Gdk.KEY_End and self.screenshots:
                self.screenshot_index = len(self.screenshots) - 1
                self.show_screenshot()
                return True
            return False

        def update_viewer(self):
            if self.viewer is not None:
                if self.selected:
                    self.viewer.set_title(f"{self.selected.name} — gallery")
                    self.viewer_header.set_title(self.selected.name)
                self.viewer_count.set_text(self.art_caption(self.screenshot_index))
                self.viewer_previous.set_sensitive(len(self.screenshots) > 1)
                self.viewer_next.set_sensitive(len(self.screenshots) > 1)
                self.viewer_area.queue_draw()

        def show_screenshot(self):
            self.screenshot_pixbuf = None
            if self.screenshots:
                try:
                    self.screenshot_pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(self.screenshots[self.screenshot_index]))
                except Exception as exc:
                    print(f"Could not load game screenshot: {exc}", file=sys.stderr)
            available = self.screenshot_pixbuf is not None
            self.screenshot_nav.set_visible(bool(self.screenshots))
            self.view_image_button.set_sensitive(available)
            self.gallery.select(self.screenshot_index, notify=False)
            self.previous_image.set_visible(len(self.screenshots) > 1)
            self.next_image.set_visible(len(self.screenshots) > 1)
            self.screenshot_count.set_text(self.art_caption(self.screenshot_index))
            self.update_viewer()

        def draw_screenshot(self, area, context):
            return draw_art(area, context, self.screenshot_pixbuf)

        def ensure_window(self):
            if self.window is not None:
                return
            self.window = Gtk.ApplicationWindow(application=self)
            self.window.set_title("eXoDOS")
            area = self.workarea()
            max_width, max_height = max(360, area.width - 48), max(360, area.height - 48)
            saved = self.saved_ui.get("window", {})
            if not isinstance(saved, dict): saved = {}
            width = max(min(820, max_width), min(self.saved_int(saved, "width", 1120), max_width))
            height = max(min(560, max_height), min(self.saved_int(saved, "height", 760), max_height))
            self.normal_size = (width, height)
            self.window.set_default_size(width, height)
            self.window.set_size_request(min(760, max_width), min(500, max_height))
            self.window.set_wmclass("exodos-launcher", APP_ID)
            if ICON_FILE.is_file():
                self.window.set_icon_from_file(str(ICON_FILE))
            self.window.connect("delete-event", self.on_close)
            self.window.connect("configure-event", self.schedule_layout_save)
            self.window.connect("window-state-event", self.window_state_changed)
            header = Gtk.HeaderBar(title="eXoDOS")
            self.header = header
            header.set_show_close_button(True)
            self.views = Gtk.Stack()
            self.views.set_homogeneous(False)
            switch = Gtk.StackSwitcher(stack=self.views)
            switch.get_style_context().add_class("linked")
            switch.get_accessible().set_name("Library layout")
            header.pack_start(switch)
            self.pick_button = Gtk.Button.new_from_icon_name("media-playlist-shuffle-symbolic", Gtk.IconSize.BUTTON)
            self.pick_button.set_tooltip_text("Pick a game from the current results · Ctrl+G")
            self.pick_button.get_accessible().set_name("Pick a game to view")
            self.pick_button.connect("clicked", lambda *_: self.pick_game())
            header.pack_end(self.pick_button)
            refresh = Gtk.Button.new_from_icon_name("view-refresh-symbolic", Gtk.IconSize.BUTTON)
            refresh.set_tooltip_text("Refresh library (Ctrl+R)")
            refresh.get_accessible().set_name("Refresh game library")
            refresh.connect("clicked", lambda *_: self.refresh())
            header.pack_end(refresh)
            more = Gtk.MenuButton()
            more.set_image(Gtk.Image.new_from_icon_name("open-menu-symbolic", Gtk.IconSize.BUTTON))
            more.set_tooltip_text("Help, shortcuts and application information")
            more.get_accessible().set_name("Application menu")
            more_menu = Gtk.Menu()
            for text, callback in [("Manage games", self.show_management), ("Library storage", self.show_storage), ("Keyboard shortcuts", self.show_help), ("About eXoDOS", self.show_about)]:
                item = Gtk.MenuItem(label=text)
                item.connect("activate", lambda _item, cb=callback: cb())
                more_menu.append(item)
            more_menu.show_all()
            more.set_popup(more_menu)
            header.pack_end(more)
            self.window.set_titlebar(header)

            outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            self.window.add(outer)
            self.info = Gtk.InfoBar()
            self.info.set_message_type(Gtk.MessageType.ERROR)
            self.info.set_show_close_button(True)
            self.info.set_no_show_all(True)
            self.info.connect("response", lambda *_: self.info.hide())
            self.info_label = Gtk.Label(xalign=0)
            self.info_label.set_line_wrap(True)
            self.info.get_content_area().add(self.info_label)
            outer.pack_start(self.info, False, False, 0)

            pane = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
            self.pane = pane
            self.sidebar_width = max(225, min(self.saved_int(saved, "sidebar", 315), int(width * .45)))
            pane.set_position(self.sidebar_width)
            pane.connect("notify::position", self.schedule_layout_save)
            toolbar = Gtk.Box(spacing=9)
            toolbar.get_style_context().add_class("exo-bar")
            outer.pack_start(toolbar, False, False, 0)
            outer.pack_start(self.views, True, True, 0)
            self.shelf = GameShelf(self.open_details, self.clear_filters, self.select_card,
                                   context_menu=self.show_game_context)
            self.views.add_titled(self.shelf, "grid", "Library")
            self.views.add_titled(pane, "details", "Details")
            self.views.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
            self.views.set_transition_duration(120)
            self.views.connect("notify::visible-child", self.view_changed)
            self.search = Gtk.SearchEntry()
            self.search.set_placeholder_text("Search games, genres or studios")
            self.search.set_width_chars(12)
            self.search.set_tooltip_text("Search titles, genre, year, developer, publisher or sound hardware (Ctrl+F)")
            self.search.get_accessible().set_name("Search game library")
            self.search.connect("search-changed", self.filter_games)
            self.search.connect("activate", self.inspect_result)
            self.search.connect("stop-search", lambda *_: self.search.set_text(""))
            toolbar.pack_start(self.search, True, True, 0)
            library_options = Gtk.Box(spacing=8)
            self.library_filter = Gtk.ComboBoxText()
            for ident, text in [("all", "All games"), ("top100", "Top 100"), ("favorites", "Favourites"),
                                ("recent", "Recently played"), ("running", "Running")]:
                self.library_filter.append(ident, text)
            self.library_filter.set_tooltip_text("Choose which games to show · Top 100 follows PlayClassic's DOS ranking")
            self.library_filter.get_accessible().set_name("Library view")
            saved_filter = self.saved_ui.get("filter", "all")
            if saved_filter == "running" and not self.manager.running:
                saved_filter = "all"
            self.library_filter.set_active_id(saved_filter if isinstance(saved_filter, str) else "all")
            if self.library_filter.get_active() < 0: self.library_filter.set_active_id("all")
            self.library_filter.connect("changed", self.filters_changed)
            library_options.pack_start(self.library_filter, True, True, 0)
            self.hardware = Gtk.ComboBoxText()
            for code, label in [("any", "All sound cards"), ("creative", "Creative"), ("gravis", "Gravis"),
                                ("fixed", "Original only")]:
                self.hardware.append(code, label)
            self.hardware.get_accessible().set_name("Filter by supported sound card")
            self.hardware.set_tooltip_text("Show games that include this sound profile")
            hardware = self.saved_ui.get("hardware")
            if not isinstance(hardware, str) or not self.hardware.set_active_id(hardware):
                self.hardware.set_active_id("any")
            self.hardware.connect("changed", self.filters_changed)
            library_options.pack_start(self.hardware, True, True, 0)
            self.sort_combo = Gtk.ComboBoxText()
            for ident, text in [("name", "Title A–Z"), ("year", "Release year"),
                                ("recent", "Last played"), ("playtime", "Play time")]:
                self.sort_combo.append(ident, text)
            self.sort_combo.set_tooltip_text("Sort games")
            self.sort_combo.get_accessible().set_name("Sort library")
            saved_sort = self.saved_ui.get("sort", "name")
            self.sort_combo.set_active_id(saved_sort if isinstance(saved_sort, str) else "name")
            if self.sort_combo.get_active() < 0: self.sort_combo.set_active_id("name")
            self.sort_combo.connect("changed", self.filters_changed)
            self.sort_controls = Gtk.Stack()
            self.sort_controls.add_named(self.sort_combo, "usual")
            ranked = Gtk.Button(label="All 100 ranks")
            ranked.get_style_context().add_class("flat")
            ranked.set_tooltip_text("Browse the complete PlayClassic list. This collection is ordered by rank; your usual sort returns in other collections.")
            ranked.get_accessible().set_name("Browse all 100 PlayClassic ranks")
            ranked.connect("clicked", lambda *_: self.show_top100())
            self.sort_controls.add_named(ranked, "top100")
            library_options.pack_end(self.sort_controls, True, True, 0)
            toolbar.pack_end(library_options, False, False, 0)
            self.count_label = Gtk.Label(xalign=0)
            self.count_label.get_style_context().add_class("dim-label")
            scroll = Gtk.ScrolledWindow()
            self.list_scroll = scroll
            scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            scroll.set_shadow_type(Gtk.ShadowType.IN)
            self.listbox = Gtk.ListBox()
            self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
            self.listbox.set_activate_on_single_click(False)
            self.listbox.set_filter_func(self.row_filter)
            self.listbox.set_sort_func(self.row_sort)
            self.listbox.connect("row-selected", self.row_selected)
            self.listbox.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
            self.listbox.connect("button-press-event", self.list_context_clicked)
            self.listbox.connect("popup-menu", self.list_context_keyboard)
            scroll.add(self.listbox)
            scroll.set_size_request(210, -1)
            pane.pack1(scroll, False, False)

            self.stack = Gtk.Stack()
            empty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
            empty.set_halign(Gtk.Align.CENTER)
            empty.set_valign(Gtk.Align.CENTER)
            empty.pack_start(self.icon_image(72), False, False, 0)
            self.empty_label = Gtk.Label(label="Select a game to play")
            self.empty_label.get_style_context().add_class("exo-section")
            empty.pack_start(self.empty_label, False, False, 0)
            self.empty_hint = Gtk.Label()
            self.empty_hint.set_line_wrap(True)
            self.empty_hint.set_max_width_chars(44)
            self.empty_hint.set_justify(Gtk.Justification.CENTER)
            self.empty_hint.get_style_context().add_class("dim-label")
            empty.pack_start(self.empty_hint, False, False, 0)
            clear = Gtk.Button(label="Show all games")
            clear.set_halign(Gtk.Align.CENTER)
            clear.connect("clicked", lambda *_: self.clear_filters())
            empty.pack_start(clear, False, False, 0)
            self.stack.add_named(empty, "empty")
            detail_scroll = Gtk.ScrolledWindow()
            self.details_scroll = detail_scroll
            detail_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            game_view = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            game_view.pack_start(detail_scroll, True, True, 0)
            details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
            details.get_style_context().add_class("exo-details")
            detail_scroll.add(details)
            hero = Gtk.Box(spacing=18)
            self.cover_button = Gtk.Button()
            self.cover_button.get_style_context().add_class("flat")
            self.cover_button.get_style_context().add_class("exo-cover")
            self.cover_button.connect("clicked", self.open_cover)
            self.cover_image = Gtk.DrawingArea()
            self.cover_image.set_size_request(79, 104)
            self.cover_pixbuf = None
            self.cover_image.connect("draw", lambda area, ctx: draw_art(area, ctx, self.cover_pixbuf))
            self.cover_button.add(self.cover_image)
            self.cover_button.set_valign(Gtk.Align.CENTER)
            hero.pack_start(self.cover_button, False, False, 0)
            heading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            self.title_label = Gtk.Label(xalign=0)
            self.title_label.set_line_wrap(True)
            self.title_label.set_max_width_chars(32)
            self.title_label.get_style_context().add_class("exo-title")
            heading.pack_start(self.title_label, False, False, 0)
            self.game_status = Gtk.Label(xalign=0)
            self.game_status.get_style_context().add_class("dim-label")
            heading.pack_start(self.game_status, False, False, 0)
            hero.pack_start(heading, True, True, 0)
            self.favorite_button = Gtk.ToggleButton()
            self.favorite_button.set_valign(Gtk.Align.START)
            self.favorite_button.get_style_context().add_class("flat")
            self.favorite_button.connect("toggled", self.favorite_changed)
            hero.pack_end(self.favorite_button, False, False, 0)
            self.manage_button = Gtk.Button(label="Manage game")
            self.manage_button.set_valign(Gtk.Align.START)
            self.manage_button.set_tooltip_text("Review game files, saved data and recovery options before removing anything")
            self.manage_button.connect("clicked", lambda *_: self.show_management())
            hero.pack_end(self.manage_button, False, False, 0)
            details.pack_start(hero, False, False, 0)
            self.release_label = Gtk.Label(xalign=0)
            self.release_label.set_line_wrap(True)
            self.release_label.set_max_width_chars(62)
            self.release_label.get_style_context().add_class("dim-label")
            heading.pack_start(self.release_label, False, False, 0)
            self.history_label = Gtk.Label(xalign=0)
            self.history_label.set_line_wrap(True)
            self.history_label.set_max_width_chars(62)
            self.history_label.get_style_context().add_class("dim-label")
            self.history_label.get_style_context().add_class("exo-small")
            self.history_label.set_no_show_all(True)
            heading.pack_start(self.history_label, False, False, 0)

            gallery = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            self.gallery = ScreenshotGallery(self.choose_art, self.open_gallery_art)
            gallery.pack_start(self.gallery, False, False, 0)
            self.screenshot_nav = Gtk.Box(spacing=10)
            self.previous_image = Gtk.Button.new_from_icon_name("go-previous-symbolic", Gtk.IconSize.BUTTON)
            self.previous_image.set_tooltip_text("Previous image · Loops from first to last")
            self.previous_image.get_accessible().set_name("Previous screenshot")
            self.previous_image.connect("clicked", lambda *_: self.change_screenshot(-1))
            self.screenshot_nav.pack_start(self.previous_image, False, False, 0)
            self.screenshot_count = Gtk.Label()
            self.screenshot_count.get_style_context().add_class("dim-label")
            self.screenshot_nav.pack_start(self.screenshot_count, True, True, 0)
            self.next_image = Gtk.Button.new_from_icon_name("go-next-symbolic", Gtk.IconSize.BUTTON)
            self.next_image.set_tooltip_text("Next image · Loops from last to first")
            self.next_image.get_accessible().set_name("Next screenshot")
            self.next_image.connect("clicked", lambda *_: self.change_screenshot(1))
            self.screenshot_nav.pack_end(self.next_image, False, False, 0)
            self.view_image_button = Gtk.Button.new_from_icon_name("zoom-in-symbolic", Gtk.IconSize.BUTTON)
            self.view_image_button.set_tooltip_text("View larger · Ctrl+I")
            self.view_image_button.get_accessible().set_name("Open screenshot viewer")
            self.view_image_button.connect("clicked", lambda *_: self.open_screenshot())
            self.screenshot_nav.pack_end(self.view_image_button, False, False, 0)
            self.screenshot_nav.show_all()
            self.screenshot_nav.set_no_show_all(True)
            gallery.pack_start(self.screenshot_nav, False, False, 0)
            details.pack_start(gallery, False, False, 0)
            self.description_label = Gtk.Label(xalign=0)
            self.description_label.set_line_wrap(True)
            self.description_label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
            self.description_label.set_selectable(True)
            self.description_label.set_max_width_chars(65)
            details.pack_start(self.description_label, False, False, 0)
            self.credits_label = Gtk.Label(xalign=0)
            self.credits_label.set_line_wrap(True)
            self.credits_label.set_max_width_chars(65)
            self.credits_label.get_style_context().add_class("dim-label")
            self.credits_label.get_style_context().add_class("exo-small")
            details.pack_start(self.credits_label, False, False, 0)
            self.source_links = Gtk.Box(spacing=16)
            self.game_source_link = Gtk.LinkButton.new_with_label("https://example.invalid", "Game information source")
            self.screenshot_source_link = Gtk.LinkButton.new_with_label("https://example.invalid", "Online screenshots")
            self.game_source_link.set_halign(Gtk.Align.START)
            self.screenshot_source_link.set_halign(Gtk.Align.START)
            self.source_links.pack_start(self.game_source_link, False, False, 0)
            self.source_links.pack_start(self.screenshot_source_link, False, False, 0)
            self.source_links.show_all()
            self.source_links.set_no_show_all(True)
            details.pack_start(self.source_links, False, False, 0)
            self.note_label = Gtk.Label(xalign=0)
            self.note_label.set_line_wrap(True)
            self.note_label.set_max_width_chars(62)
            self.note_label.get_style_context().add_class("dim-label")
            self.note_label.get_style_context().add_class("exo-small")
            details.pack_start(self.note_label, False, False, 0)

            # Keep the explicit launch controls visible while game information
            # and the gallery scroll independently above them.
            panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            panel.set_margin_start(24)
            panel.set_margin_end(24)
            panel.set_margin_top(10)
            panel.set_margin_bottom(12)
            game_view.pack_end(panel, False, False, 0)
            panel.pack_start(Gtk.Separator(), False, False, 0)
            self.edition_row = Gtk.Box(spacing=14)
            edition_label = Gtk.Label(label="Edition", xalign=0)
            edition_label.get_style_context().add_class("exo-section")
            self.edition_row.pack_start(edition_label, False, False, 0)
            self.edition_combo = Gtk.ComboBoxText()
            self.edition_combo.get_accessible().set_name("Game edition")
            self.edition_combo.append("enhanced", "Enhanced")
            self.edition_combo.append("cga", "Original CGA")
            self.edition_combo.connect("changed", self.edition_changed)
            self.edition_row.pack_start(self.edition_combo, False, False, 0)
            self.edition_row.show_all()
            self.edition_row.hide()
            self.edition_row.set_no_show_all(True)
            panel.pack_start(self.edition_row, False, False, 0)
            sound_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            label = Gtk.Label(label="Sound hardware", xalign=0)
            self.sound_heading = label
            label.set_no_show_all(True)
            label.get_style_context().add_class("exo-section")
            sound_box.pack_start(label, False, False, 0)
            self.sound_combo = Gtk.ComboBoxText()
            self.sound_combo.get_accessible().set_name("Sound hardware")
            self.sound_combo.connect("changed", self.preferences_changed)
            sound_box.pack_start(self.sound_combo, True, True, 0)
            self.sound_combo.set_tooltip_text("Choose a supplied sound profile, or use the original game menu")
            panel.pack_start(sound_box, False, False, 0)
            fullscreen_row = Gtk.Box(spacing=8)
            fullscreen_row.pack_start(Gtk.Label(label="Fullscreen", xalign=0), False, False, 0)
            self.fullscreen = Gtk.Switch()
            self.fullscreen.set_valign(Gtk.Align.CENTER)
            self.fullscreen.set_tooltip_text("DOSBox opens fullscreen; Alt+Enter returns to a window")
            self.fullscreen.get_accessible().set_name("Start game fullscreen")
            self.fullscreen.connect("notify::active", self.preferences_changed)
            fullscreen_row.pack_end(self.fullscreen, False, False, 0)
            self.art_button = Gtk.Button()
            self.art_button.get_accessible().set_name("Fullscreen side art")
            self.art_button.connect("clicked", self.game_settings)
            art_row = Gtk.Box(spacing=6)
            art_row.add(Gtk.Image.new_from_icon_name("image-x-generic-symbolic", Gtk.IconSize.BUTTON))
            self.art_label = Gtk.Label(label="Side art")
            self.art_label.set_no_show_all(True)
            art_row.add(self.art_label)
            self.art_button.add(art_row)
            sound_box.pack_end(self.art_button, False, False, 0)
            sound_box.pack_end(fullscreen_row, False, False, 0)

            controls = Gtk.Box(spacing=10)
            self.launch_button = Gtk.Button(label="Launch game")
            self.launch_button.set_image(Gtk.Image.new_from_icon_name("media-playback-start-symbolic", Gtk.IconSize.BUTTON))
            self.launch_button.set_always_show_image(True)
            self.launch_button.get_style_context().add_class("suggested-action")
            self.launch_button.set_size_request(-1, 44)
            self.launch_button.set_tooltip_text("Start the selected game with the chosen sound hardware")
            self.launch_button.connect("clicked", lambda *_: self.play_or_return())
            controls.pack_start(self.launch_button, True, True, 0)
            self.stop_button = Gtk.Button(label="Stop game")
            self.stop_button.set_tooltip_text("Close this game's DOSBox session")
            self.stop_button.set_no_show_all(True)
            self.stop_button.connect("clicked", self.stop_selected)
            controls.pack_start(self.stop_button, False, False, 0)
            panel.pack_start(controls, False, False, 0)
            files = Gtk.Box(spacing=10)
            folder_button = Gtk.Button(label="Game folder")
            folder_button.connect("clicked", lambda *_: self.open_path(self.selected.directory if self.selected else None))
            files.pack_start(folder_button, False, False, 0)
            self.log_button = Gtk.Button(label="Launch log")
            self.log_button.connect("clicked", lambda *_: self.open_log())
            files.pack_start(self.log_button, False, False, 0)
            details.pack_start(files, False, False, 0)
            self.storage_button = Gtk.Button()
            self.storage_button.set_relief(Gtk.ReliefStyle.NONE)
            self.storage_button.set_halign(Gtk.Align.START)
            storage_row = Gtk.Box(spacing=8)
            storage_row.pack_start(Gtk.Image.new_from_icon_name("drive-harddisk-symbolic", Gtk.IconSize.MENU), False, False, 0)
            self.storage_label = Gtk.Label(label="View storage details", xalign=0)
            self.storage_label.set_ellipsize(Pango.EllipsizeMode.END)
            self.storage_label.set_max_width_chars(48)
            self.storage_label.get_style_context().add_class("dim-label")
            self.storage_label.get_style_context().add_class("exo-small")
            storage_row.pack_start(self.storage_label, True, True, 0)
            self.storage_button.add(storage_row)
            self.storage_button.get_accessible().set_name("Game storage details")
            self.storage_button.connect("clicked", lambda *_: self.show_storage())
            details.pack_start(self.storage_button, False, False, 0)
            hint = Gtk.Label(label="Close this window to keep eXoDOS in the system tray.", xalign=0)
            hint.set_line_wrap(True)
            hint.get_style_context().add_class("dim-label")
            hint.get_style_context().add_class("exo-small")
            details.pack_end(hint, False, False, 0)
            self.stack.add_named(game_view, "game")
            pane.pack2(self.stack, True, False)
            statusbar = Gtk.Box(spacing=12)
            statusbar.set_margin_start(16)
            statusbar.set_margin_end(16)
            statusbar.pack_start(self.count_label, False, False, 0)
            self.footer = Gtk.Label(label="", xalign=1)
            self.footer.set_margin_end(16)
            self.footer.set_margin_top(9)
            self.footer.set_margin_bottom(9)
            self.footer.set_ellipsize(Pango.EllipsizeMode.END)
            self.footer.get_style_context().add_class("dim-label")
            statusbar.pack_end(self.footer, True, True, 0)
            outer.pack_end(statusbar, False, False, 0)
            self.refresh()
            self.window.show_all()
            self.set_view("details" if self.saved_ui.get("view") == "details" else "grid")
            selected_row = self.listbox.get_selected_row()
            if selected_row is not None:
                self.row_selected(self.listbox, selected_row)
            self.update_selected_status()
            self.loading_controls = False
            self.ui_ready = True
            self.view_changed()
            self.adjust_gallery_height()
            if saved.get("maximized") is True:
                self.window.maximize()
            if self.startup_error:
                self.show_error(self.startup_error)

        def present_library(self):
            self.ensure_window()
            self.window.show()
            self.window.present()

        def set_view(self, name, focus=False):
            if self.views is None or self.viewer is not None:
                return
            self.views.set_visible_child_name(name)
            if focus:
                self.reveal_selected()

        def view_changed(self, *_args):
            if not self.ui_ready:
                return
            mode = self.views.get_visible_child_name()
            self.state_call("set_ui", "view", mode)
            if self.selected and mode == "details":
                self.state_call("set_ui", "last_selected", self.selected.id)
            self.update_tray_menu()
            self.reveal_selected()

        def reveal_selected(self):
            if self.selected is None or not self.ui_ready:
                return
            if self.reveal_idle:
                GLib.source_remove(self.reveal_idle)
            def reveal():
                self.reveal_idle = 0
                if self.selected and self.window.get_visible():
                    grid = self.views.get_visible_child_name() == "grid"
                    target = (self.shelf.buttons if grid else self.rows).get(self.selected.id)
                    if target and target.get_mapped():
                        if not self.search.has_focus():
                            target.grab_focus()
                        scroll = self.shelf.scroll if grid else self.list_scroll
                        item = target.get_parent() if grid else target
                        bounds = item.get_allocation()
                        scroll.get_vadjustment().clamp_page(bounds.y, bounds.y + bounds.height)
                return GLib.SOURCE_REMOVE
            self.reveal_idle = GLib.timeout_add(150, reveal)

        def open_details(self, ident):
            row = self.rows.get(ident)
            if row is None or not self.row_filter(row):
                return
            self.listbox.select_row(row)
            self.set_view("details", True)
            row.grab_focus()

        def inspect_result(self, *_args):
            self.filter_games()
            if self.selected:
                self.open_details(self.selected.id)

        def select_card(self, ident):
            if self.ui_ready and self.views.get_visible_child_name() == "grid":
                row = self.rows.get(ident)
                if row and self.row_filter(row) and row != self.listbox.get_selected_row():
                    self.listbox.select_row(row)

        def context_target(self, ident):
            """Resolve the menu's ID again, never falling back to another title."""
            row = self.rows.get(ident)
            if row is None or not any(game.id == ident for game in self.games):
                self.show_error("This game is no longer in the library. Refresh the game list.")
                return None
            self.listbox.select_row(row)
            # A running/favourites filter can hide a row while its menu is open.
            # The requested title still owns the action, even if selection moved.
            if self.selected is None or self.selected.id != ident:
                self.row_selected(self.listbox, row)
            return row.game

        def context_mutation_busy(self):
            dialog = self.management_dialog
            return bool(dialog is not None and getattr(dialog, "mutation_in_progress", False))

        def context_dialog_busy(self, dialog, ident):
            return bool(dialog is not None and getattr(dialog, "_busy", False)
                        and dialog.selector.get_active_id() != ident)

        def build_game_context_menu(self, ident):
            """Build a target-bound menu without opening it or launching a game.

            game_id/context_items are also useful to isolated GTK smoke checks.
            """
            row = self.rows.get(ident)
            if row is None:
                return None
            game = row.game
            preparing = ident in self.preparing
            running = ident in self.manager.running
            mutation = self.context_mutation_busy()
            menu = Gtk.Menu()
            menu.game_id = ident
            menu.context_items = {}
            title = Gtk.MenuItem(label=display_name(game))
            title.set_sensitive(False)
            title.get_child().set_max_width_chars(46)
            title.get_child().set_ellipsize(Pango.EllipsizeMode.END)
            menu.append(title)
            menu.append(Gtk.SeparatorMenuItem())

            def item(key, label, action, enabled=True, hint=None):
                widget = Gtk.MenuItem(label=label)
                widget.set_sensitive(enabled)
                if hint:
                    widget.set_tooltip_text(hint)
                widget.connect("activate", lambda *_: self.dispatch_game_context(ident, action))
                menu.context_items[key] = widget
                menu.append(widget)
                return widget

            item("details", "Details", "details")
            busy_hint = ("Wait for game preparation to finish" if preparing else
                         "Close this game before changing its settings" if running else
                         "Wait for game management to finish" if mutation else None)
            item("settings", "Settings…", "settings", not (preparing or running or mutation), busy_hint)
            item("play", "Return to game" if running else "Preparing game…" if preparing else "Launch game",
                 "return" if running else "launch", running or not (preparing or mutation),
                 "Wait for game preparation to finish" if preparing else None)
            favorite = Gtk.CheckMenuItem(label="Favourite")
            favorite.set_active(self.is_favorite(ident))
            favorite.connect("toggled", lambda widget: self.dispatch_game_context(
                ident, "favorite", favorite=widget.get_active()))
            menu.context_items["favorite"] = favorite
            menu.append(favorite)
            menu.append(Gtk.SeparatorMenuItem())
            manage_busy = self.context_dialog_busy(self.management_dialog, ident)
            item("manage", "Manage game…", "manage", not (preparing or running or mutation or manage_busy),
                 busy_hint or ("Wait for the current game-management operation" if manage_busy else None))
            item("folder", "Open folder", "folder")
            storage_busy = self.context_dialog_busy(self.storage_dialog, ident)
            item("storage", "Storage…", "storage", not storage_busy,
                 "Wait for the current storage check to finish" if storage_busy else None)
            menu.show_all()
            return menu

        def dispatch_game_context(self, ident, action, *, favorite=None):
            """Recheck lifecycle state and select this exact target at activation."""
            self.poll_games()
            game = self.context_target(ident)
            if game is None:
                return False
            preparing = ident in self.preparing
            running = ident in self.manager.running
            mutation = self.context_mutation_busy()
            if action == "details":
                self.set_view("details", True)
            elif action == "return":
                # An expired Return action must never start a new DOSBox session.
                self.return_to_game(ident)
            elif action == "launch":
                if running:
                    self.return_to_game(ident)
                elif not preparing and not mutation:
                    self.launch_selected()
                else:
                    return False
            elif action == "settings":
                if preparing or running or mutation:
                    return False
                self.game_settings()
            elif action == "favorite":
                desired = not self.is_favorite(ident) if favorite is None else bool(favorite)
                self.favorite_button.set_active(desired)
            elif action == "folder":
                self.open_path(game.directory)
            elif action == "manage":
                if preparing or running or mutation or self.context_dialog_busy(self.management_dialog, ident):
                    return False
                self.show_management()
                if self.management_dialog is not None:
                    self.management_dialog.selector.set_active_id(ident)
                    self.management_dialog.notebook.set_current_page(0)
            elif action == "storage":
                if self.context_dialog_busy(self.storage_dialog, ident):
                    return False
                self.show_storage()
                if self.storage_dialog is not None:
                    self.storage_dialog.selector.set_active_id(ident)
            else:
                return False
            return True

        def context_row_clicked(self, widget, event, ident):
            if event.type != Gdk.EventType.BUTTON_PRESS:
                return False
            trigger = event.triggers_context_menu() if hasattr(event, "triggers_context_menu") else event.button == 3
            if not trigger:
                return False
            return self.show_game_context(ident, widget, event)

        def context_row_keyboard(self, widget, ident):
            return self.show_game_context(ident, widget)

        def list_context_clicked(self, widget, event):
            if event.type != Gdk.EventType.BUTTON_PRESS:
                return False
            trigger = event.triggers_context_menu() if hasattr(event, "triggers_context_menu") else event.button == 3
            if not trigger:
                return False
            row = Gtk.get_event_widget(event)
            while row is not None and row is not widget and not isinstance(row, Gtk.ListBoxRow):
                row = row.get_parent()
            if not isinstance(row, Gtk.ListBoxRow):
                row = widget.get_row_at_y(int(event.y))
            return self.show_game_context(row.game.id, row, event) if row is not None else True

        def list_context_keyboard(self, widget):
            row = self.window.get_focus()
            while row is not None and row is not widget and not isinstance(row, Gtk.ListBoxRow):
                row = row.get_parent()
            if not isinstance(row, Gtk.ListBoxRow):
                row = widget.get_selected_row()
            return self.show_game_context(row.game.id, row) if row is not None else False

        def show_game_context(self, ident, anchor, event=None):
            previous = getattr(self, "game_context_menu", None)
            if previous is not None:
                previous.destroy()
            self.poll_games()
            if self.context_target(ident) is None:
                return True
            if anchor.get_can_focus():
                anchor.grab_focus()
            if self.reveal_idle:
                GLib.source_remove(self.reveal_idle)
                self.reveal_idle = 0
            menu = self.build_game_context_menu(ident)
            if menu is None:
                return True
            self.game_context_menu = menu
            menu.attach_to_widget(anchor, None)
            menu.connect("selection-done", lambda widget: widget.destroy())
            def closed(widget):
                if getattr(self, "game_context_menu", None) is widget:
                    self.game_context_menu = None
            menu.connect("destroy", closed)
            if event is not None:
                menu.popup_at_pointer(event)
            else:
                menu.popup_at_widget(anchor, Gdk.Gravity.SOUTH_WEST, Gdk.Gravity.NORTH_WEST,
                                     Gtk.get_current_event())
                menu.select_first(True)
            return True

        def pick_game(self):
            if self.views is None or self.viewer is not None:
                return
            choices = [ident for ident in self.shelf.order if not self.selected or ident != self.selected.id]
            if choices or self.shelf.order:
                self.open_details(random.choice(choices or self.shelf.order))

        def focus_search(self):
            self.present_library()
            self.search.grab_focus()

        def show_help(self):
            self.present_library()
            dialog = Gtk.MessageDialog(transient_for=self.window, modal=True, message_type=Gtk.MessageType.INFO,
                                       buttons=Gtk.ButtonsType.CLOSE, text="Keyboard shortcuts")
            dialog.format_secondary_text(
                "Library\nCtrl+1 or Alt+Left  Show library\nCtrl+2  Show details\n"
                "Ctrl+G  Pick a game from the current results\nCtrl+F  Search titles, genre, studio or sound hardware\n"
                "Ctrl+D  Add or remove the selected favourite\nCtrl+I  Open the screenshot viewer\n"
                "Menu or Shift+F10  Open the game menu and settings\n"
                "Ctrl+R  Refresh installed games\nCtrl+Q  Quit the launcher\n\n"
                "Screenshot viewer\n← / →  Previous or next image\nHome / End  First or last image\nEsc  Close viewer\n\n"
                "DOSBox\nAlt+Enter  Fullscreen or windowed\nCtrl+F10  Release or capture the mouse\n"
                "Ctrl+F4  Switch discs when a game asks\nCtrl+F9  Close DOSBox\n\n"
                "Selecting a title only opens its information. Use Launch game to start playing.")
            dialog.run()
            dialog.destroy()

        def show_about(self):
            self.present_library()
            dialog = Gtk.AboutDialog(transient_for=self.window, modal=True)
            dialog.set_program_name("eXoDOS Launcher")
            dialog.set_version(VERSION)
            dialog.set_comments("A native home for your installed DOS games.\nBrowse, choose your sound hardware and play.")
            dialog.set_authors(["eXoDOS Launcher contributors"])
            dialog.set_website("https://github.com/kingbonj/exodos-launcher")
            dialog.set_license_type(Gtk.License.GPL_3_0)
            dialog.set_documenters(["Game information and screenshot credits are linked in each game's details.",
                                    "Game archives, authors and publishers retain their original credits."])
            try:
                dialog.set_logo(GdkPixbuf.Pixbuf.new_from_file_at_scale(str(ICON_FILE), 96, 96, True))
            except Exception:
                dialog.set_logo_icon_name("utilities-terminal")
            dialog.run()
            dialog.destroy()

        def show_storage(self):
            self.present_library()
            if self.storage_dialog is not None:
                self.storage_dialog.present()
                return
            self.storage_dialog = StorageDialog(self.window, self.games, selected=self.selected,
                                                service=storage, on_changed=self.refresh_storage_status)
            self.storage_dialog.connect("destroy", self.storage_closed)

        def storage_closed(self, *_args):
            self.storage_dialog = None
            self.refresh_storage_status()

        def show_management(self):
            self.present_library()
            if self.management_dialog is not None:
                self.management_dialog.present()
                return
            self.poll_games()
            try:
                self.management_dialog = ManagementDialog(
                    self.window, self.games, selected=self.selected, service=GameManager(),
                    busy_ids=lambda: set(self.preparing) | set(self.manager.running),
                    on_changed=self.management_changed, games_provider=lambda: list(self.games),
                    read_only=args.smoke)
            except Exception as exc:
                self.show_error(f"Could not open game management. {exc}")
                return
            self.management_dialog.connect("destroy", self.management_closed)
            self.update_tray_menu()

        def management_closed(self, *_args):
            self.management_dialog = None
            self.update_tray_menu()

        def management_changed(self):
            self.prefs = load_preferences()
            self.refresh_state_cache()
            if self.storage_dialog is not None:
                self.storage_dialog.destroy()
            if self.viewer is not None:
                self.viewer.destroy()
            self.refresh()

        def refresh_storage_status(self):
            if self.selected is None or not hasattr(self, "storage_label"):
                return
            try:
                status = storage.status(self.selected)
            except Exception:
                status = ""
            self.storage_label.set_text(str(status) if status else "View storage details")
            self.storage_button.set_tooltip_text((str(status) + "\n" if status else "") +
                                                "Inspect local storage, media choices and file verification")

        def on_close(self, *_args):
            self.save_layout()
            if self.tray is not None:
                self.window.hide()
            else:
                self.request_quit()
            return True

        def show_error(self, text):
            self.ensure_window()
            self.info_label.set_text(str(text))
            self.info_label.show()
            self.info.show()
            self.footer.set_text(str(text))

        def refresh(self):
            if self.window is None:
                return
            context = getattr(self, "game_context_menu", None)
            if context is not None:
                context.destroy()
            selected_id = self.selected.id if self.selected else self.saved_ui.get("last_selected")
            if not isinstance(selected_id, str): selected_id = None
            try:
                self.media_root = library_root()
                self.games = discover_games()
                self.load_catalogue()
                if self.ui_ready:
                    self.refresh_state_cache()
            except Exception as exc:
                self.show_error(f"Could not refresh the game library: {exc}")
                return
            for row in self.listbox.get_children():
                row.destroy()
            self.rows = {}
            self.selected = None
            for game in self.games:
                row = Gtk.ListBoxRow()
                row.game = game
                row.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
                row.connect("button-press-event", self.context_row_clicked, game.id)
                row.connect("popup-menu", self.context_row_keyboard, game.id)
                data = self.catalogue.get(game.id, {})
                row.search_text = " ".join(search_terms(" ".join([game.name, game.id] +
                                           [self.metadata_text(data.get(key)) for key in ("description", "year", "genre", "developer", "publisher")] +
                                           top100_titles(data) +
                                           [SOUND_LABELS.get(code, code) for code in game.sounds] +
                                           ["gus" if "gravis" in game.sounds else "", "sb16" if "creative" in game.sounds else ""])))
                row.preview = None
                shots = data.get("screenshots", [])
                if not isinstance(shots, list):
                    shots = []
                # Some collection title captures show a DOS file selector.
                # Prefer a representative gameplay frame for those editions.
                previews = [data.get("title_image"), *shots, data.get("boxart")]
                if game.id in {"DukeAssa", "Duke!Z", "DukeCari", "DukeZH"}:
                    previews = [*shots, data.get("title_image"), data.get("boxart")]
                for relative in previews:
                    row.preview = image_for(self.media_path(relative), 640, 480)
                    if row.preview:
                        break
                if not row.preview:
                    row.preview = image_for(ICON_FILE, 160, 160)
                row_box = Gtk.Box(spacing=10)
                row_box.get_style_context().add_class("exo-row")
                preview = Gtk.DrawingArea()
                preview.set_size_request(60, 41)
                preview.set_valign(Gtk.Align.CENTER)
                preview.connect("draw", lambda area, ctx, item=row: draw_art(area, ctx, item.preview))
                row_box.pack_start(preview, False, False, 0)
                box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
                title = Gtk.Label(label=display_name(game), xalign=0)
                title.set_line_wrap(True)
                title.set_lines(2)
                title.set_max_width_chars(18)
                title.set_ellipsize(Pango.EllipsizeMode.END)
                row.set_tooltip_text(game.name)
                title_row = Gtk.Box(spacing=6)
                row.favorite_image = Gtk.Image.new_from_icon_name("starred-symbolic", Gtk.IconSize.MENU)
                row.favorite_image.set_no_show_all(True)
                row.favorite_image.get_style_context().add_class("exo-star")
                title_row.pack_start(row.favorite_image, False, False, 0)
                title_row.pack_start(title, True, True, 0)
                box.pack_start(title_row, False, False, 0)
                subtitle = " · ".join(self.metadata_text(data.get(key)) for key in ("year", "genre") if data.get(key))
                row.subtitle = subtitle or "DOS game"
                row.has_subtitle = bool(subtitle)
                row.search_text += " " + " ".join(search_terms(card_caption(row.subtitle)))
                row.subtitle_label = Gtk.Label(label=row.subtitle, xalign=0)
                row.subtitle_label.set_ellipsize(Pango.EllipsizeMode.END)
                row.subtitle_label.get_style_context().add_class("dim-label")
                row.subtitle_label.get_style_context().add_class("exo-small")
                row.subtitle_label.set_no_show_all(True)
                box.pack_start(row.subtitle_label, False, False, 0)
                row.playing_label = Gtk.Label(label="Playing", xalign=0)
                row.playing_label.get_style_context().add_class("dim-label")
                row.playing_label.set_no_show_all(True)
                box.pack_start(row.playing_label, False, False, 0)
                row_box.pack_start(box, True, True, 0)
                row.add(row_box)
                self.listbox.add(row)
                self.rows[game.id] = row
            self.listbox.show_all()
            self.shelf.reset(self.rows.values())
            self.listbox.invalidate_sort()
            self.listbox.invalidate_filter()
            visible = [row for row in self.listbox.get_children() if self.row_filter(row)]
            chosen = self.rows.get(selected_id)
            if chosen not in visible:
                chosen = next(iter(visible), None)
            if chosen:
                self.listbox.select_row(chosen)
            else:
                self.show_empty()
            self.update_counts()
            self.update_selected_status()
            self.update_tray_menu()
            if self.top100_dialog is not None:
                self.top100_dialog.update_availability()

        def top100_game(self, entry):
            ident = entry.get("id") if isinstance(entry, dict) else None
            if not isinstance(ident, str) or ident not in self.rows:
                return None
            return next((game for game in self.games if game.id == ident), None)

        def open_top100_entry(self, entry):
            game = self.top100_game(entry)
            if game is None:
                if self.top100_dialog is not None:
                    self.top100_dialog.update_availability()
                return False
            self.search.set_text("")
            self.hardware.set_active_id("any")
            self.library_filter.set_active_id("top100" if top100_ranks(self.catalogue.get(game.id)) else "all")
            self.filter_games()
            if self.top100_dialog is not None:
                self.top100_dialog.destroy()
            self.present_library()
            self.open_details(game.id)
            return True

        def show_top100(self, entries=None):
            self.ensure_window()
            if self.top100_dialog is not None:
                self.top100_dialog.present()
                return self.top100_dialog
            try:
                if entries is None:
                    entries = json.loads((ASSET_DIR/"top100.json").read_text(encoding="utf-8-sig"))
                entries = top100_entries(entries)
            except (OSError, UnicodeError, ValueError) as exc:
                self.show_error(f"Could not open the complete Top 100 list: {exc}")
                return None
            dialog = Gtk.Dialog(title="PlayClassic Top 100", transient_for=self.window,
                                modal=True, destroy_with_parent=True)
            self.top100_dialog = dialog
            area = self.workarea()
            dialog.set_default_size(min(760, max(380, area.width-64)), min(700, max(360, area.height-80)))
            dialog.add_button("Close", Gtk.ResponseType.CLOSE)
            details = dialog.add_button("Show details", Gtk.ResponseType.OK)
            details.set_sensitive(False)
            body = dialog.get_content_area()
            body.set_spacing(12)
            for side in ("top", "bottom", "start", "end"):
                getattr(body, "set_margin_"+side)(16)
            search = Gtk.SearchEntry()
            search.set_placeholder_text("Search titles, years or #rank")
            search.set_activates_default(False)
            search.get_accessible().set_name("Search all 100 ranked titles")
            body.pack_start(search, False, False, 0)
            count = Gtk.Label(xalign=0)
            count.get_style_context().add_class("dim-label")
            body.pack_start(count, False, False, 0)
            scroll = Gtk.ScrolledWindow()
            scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            scroll.set_shadow_type(Gtk.ShadowType.IN)
            listing = Gtk.ListBox()
            listing.set_selection_mode(Gtk.SelectionMode.SINGLE)
            listing.set_activate_on_single_click(False)
            listing.get_accessible().set_name("PlayClassic ranking, ordered from 1 to 100")
            listing.set_placeholder(Gtk.Label(label="No matching ranks"))
            scroll.add(listing)
            body.pack_start(scroll, True, True, 0)
            rows = []
            for entry in entries:
                row = Gtk.ListBoxRow()
                row.entry = entry
                row.search_text = " ".join(search_terms(" ".join(
                    [entry["title"], entry["year"], entry["note"], entry["id"] or "", str(entry["rank"])])))
                line = Gtk.Box(spacing=12)
                line.get_style_context().add_class("exo-row")
                number = Gtk.Label(label=str(entry["rank"]), xalign=1)
                number.set_width_chars(3)
                number.get_style_context().add_class("dim-label")
                line.pack_start(number, False, False, 0)
                copy = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
                title = Gtk.Label(label=entry["title"], xalign=0)
                title.set_ellipsize(Pango.EllipsizeMode.END)
                title.set_max_width_chars(54)
                copy.pack_start(title, False, False, 0)
                extra = " · ".join(value for value in [entry["year"], entry["id"], entry["note"]] if value)
                if extra:
                    subtitle = Gtk.Label(label=extra, xalign=0)
                    subtitle.set_line_wrap(True)
                    subtitle.set_max_width_chars(64)
                    subtitle.get_style_context().add_class("dim-label")
                    subtitle.get_style_context().add_class("exo-small")
                    copy.pack_start(subtitle, False, False, 0)
                line.pack_start(copy, True, True, 0)
                row.status = Gtk.Label(xalign=1)
                row.status.get_style_context().add_class("dim-label")
                row.status.get_style_context().add_class("exo-small")
                line.pack_end(row.status, False, False, 0)
                row.add(line)
                listing.add(row)
                rows.append(row)
            source = Gtk.LinkButton(uri="about:blank", label="View on PlayClassic")
            source.set_halign(Gtk.Align.START)
            source.set_no_show_all(True)
            body.pack_start(source, False, False, 0)

            def matches(row):
                exact = re.fullmatch(r"#(\d{1,3})", search.get_text().strip())
                if exact:
                    return row.entry["rank"] == int(exact.group(1))
                return all(token in row.search_text for token in search_terms(search.get_text()))

            def selected(*_args):
                row = listing.get_selected_row()
                game = self.top100_game(row.entry) if row is not None else None
                details.set_sensitive(game is not None)
                details.set_tooltip_text("Open game information" if game else "This entry is not installed")
                url = top100_url(row.entry.get("url")) if row is not None else None
                source.set_sensitive(url is not None)
                source.set_uri(url or "about:blank")
                source.set_tooltip_text(url)
                source.set_visible(url is not None)

            def update_availability():
                for row in rows:
                    available = self.top100_game(row.entry) is not None
                    status = "Installed" if available else "Not installed"
                    row.status.set_text(status)
                    row.get_accessible().set_name(f"Rank {row.entry['rank']}: {row.entry['title']}. {status}")
                selected()

            def refilter(*_args):
                listing.invalidate_filter()
                visible = [row for row in rows if matches(row)]
                count.set_text(f"{len(visible)} of 100 ranks · Some entries share a game package")
                if listing.get_selected_row() not in visible:
                    listing.select_row(visible[0] if visible else None)
                selected()

            def activate(_list, row):
                if self.top100_game(row.entry) is not None:
                    self.open_top100_entry(row.entry)
                else:
                    update_availability()

            def response(_dialog, ident):
                if ident == Gtk.ResponseType.OK:
                    row = listing.get_selected_row()
                    if row is not None:
                        activate(listing, row)
                else:
                    dialog.destroy()

            def closed(*_args):
                if self.top100_dialog is dialog:
                    self.top100_dialog = None

            listing.set_filter_func(matches)
            listing.connect("row-selected", selected)
            listing.connect("row-activated", activate)
            search.connect("search-changed", refilter)
            search.connect("stop-search", lambda *_: search.set_text(""))
            search.connect("activate", lambda *_: listing.get_selected_row().grab_focus()
                           if listing.get_selected_row() is not None else None)
            dialog.connect("response", response)
            dialog.connect("destroy", closed)
            dialog.rank_rows = rows
            dialog.search_entry, dialog.rank_list = search, listing
            dialog.details_button, dialog.source_link = details, source
            dialog.refilter, dialog.update_availability = refilter, update_availability
            dialog.show_all()
            update_availability()
            refilter()
            search.grab_focus()
            dialog.present()
            return dialog

        def row_filter(self, row):
            hardware = self.hardware.get_active_id() or "any"
            if hardware == "fixed" and len(row.game.sounds) != 1:
                return False
            if hardware in ("creative", "gravis") and hardware not in row.game.sounds:
                return False
            tokens = search_terms(self.search.get_text())
            if not all(token in row.search_text for token in tokens):
                return False
            mode = self.library_filter.get_active_id() or "all"
            if mode == "top100":
                return bool(top100_ranks(self.catalogue.get(row.game.id)))
            if mode == "favorites":
                return self.is_favorite(row.game.id)
            if mode == "recent":
                return self.game_summary(row.game.id).get("last_played") is not None
            if mode == "running":
                return row.game.id in self.manager.running
            return True

        def row_sort(self, left, right):
            mode = self.sort_combo.get_active_id() or "name"
            def key(row):
                name = row.game.name.casefold()
                if self.library_filter.get_active_id() == "top100":
                    ranks = top100_ranks(self.catalogue.get(row.game.id))
                    return (ranks[0] if ranks else 101, name, row.game.id)
                if mode == "recent": return (-(self.game_summary(row.game.id).get("last_played") or 0), name)
                if mode == "playtime": return (-self.game_summary(row.game.id).get("playtime_seconds", 0), name)
                if mode == "year":
                    year = self.catalogue.get(row.game.id, {}).get("year", 0)
                    try: year = int(str(year)[:4])
                    except (ValueError, TypeError): year = 0
                    return (-year, name)
                return (name,)
            a, b = key(left), key(right)
            return (a > b) - (a < b)

        def filters_changed(self, *_args):
            if self.loading_controls:
                return
            for name, widget in (("filter", self.library_filter), ("sort", self.sort_combo), ("hardware", self.hardware)):
                value = widget.get_active_id()
                if value and self.saved_ui.get(name) != value:
                    self.state_call("set_ui", name, value)
            self.filter_games()
            self.update_selected_status()

        def clear_filters(self):
            self.search.set_text("")
            self.hardware.set_active_id("any")
            self.library_filter.set_active_id("all")
            self.filter_games()
            self.search.grab_focus()

        def show_empty(self):
            self.selected = None
            self.stack.set_visible_child_name("empty")
            mode = self.library_filter.get_active_id() or "all"
            if not self.games:
                text, hint = "No installed games found", "Use exodos-import in a terminal to add your own folder or ZIP, then press Ctrl+R. See the README for examples."
            elif self.search.get_text().strip() or self.hardware.get_active_id() != "any":
                text, hint = "No matching games", "Try another search or change the library and sound filters."
            elif mode == "favorites":
                text, hint = "No favourites yet", "Choose a game in All games and select its star to add a favourite."
            elif mode == "recent":
                text, hint = "Your next adventure starts here", "Games you launch from this library will appear in Recently played."
            elif mode == "running":
                text, hint = "No games running", "Games started here appear in this view while they are playing."
            elif mode == "top100":
                text, hint = "No Top 100 games installed", "This collection shows installed titles from PlayClassic's ranked DOS list."
            else:
                text, hint = "Choose a game", "Select a title to read about it. Use Launch game when you are ready."
            self.empty_label.set_text(text)
            self.empty_hint.set_text(hint)
            self.shelf.sync([], text, hint)
            self.update_tray_menu()

        def filter_games(self, *_args):
            if not hasattr(self, "listbox"):
                return
            self.listbox.invalidate_filter()
            self.listbox.invalidate_sort()
            self.update_counts()
            row = self.listbox.get_selected_row()
            if row is None or not self.row_filter(row):
                first = next((r for r in self.listbox.get_children() if self.row_filter(r)), None)
                self.listbox.select_row(first)
                if first is None:
                    self.show_empty()

        def update_counts(self):
            ranked = self.library_filter.get_active_id() == "top100"
            self.sort_controls.set_visible_child_name("top100" if ranked else "usual")
            matches = [row.game.id for row in self.listbox.get_children() if self.row_filter(row)]
            visible = len(matches)
            self.shelf.sync(matches, self.empty_label.get_text(), self.empty_hint.get_text())
            self.pick_button.set_sensitive(bool(matches))
            if ranked:
                total = sum(bool(top100_ranks(self.catalogue.get(game.id))) for game in self.games)
                self.count_label.set_text("Top 100 · " + (f"{visible} of {total} games" if visible != total else
                                                         f"{visible} game{'s' if visible != 1 else ''}"))
            else:
                self.count_label.set_text(f"{visible} of {len(self.games)} games" if visible != len(self.games) else
                                          f"{visible} game{'s' if visible != 1 else ''} in library")

        def row_selected(self, _listbox, row):
            if row is None:
                return
            self.selected = row.game
            self.loading_selection = True
            try:
                self.title_label.set_text(display_name(self.selected))
                self.details_scroll.get_vadjustment().set_value(0)
                self.show_game_info(self.selected)
                preference = self.prefs.get(self.selected.id, {})
                if not isinstance(preference, dict): preference = {}
                available = has_cga_edition(self.selected)
                self.edition_row.set_visible(available)
                self.edition_combo.set_active_id("cga" if available and preference.get("edition") == "cga" else "enhanced")
                self.fill_sound_choices(preference)
                self.fullscreen.set_active(preference.get("fullscreen") is True)
                self.update_side_art(preference)
                self.favorite_button.set_active(self.is_favorite(self.selected.id))
                self.update_favorite_button()
                self.history_label.set_text(self.history_text(self.selected.id))
                self.note_label.set_text(self.selected.note or "Sound choices are saved separately for each game.")
                self.stack.set_visible_child_name("game")
            finally:
                self.loading_selection = False
            self.update_selected_status()
            self.update_tray_menu()
            if self.ui_ready and self.views.get_visible_child_name() == "details":
                self.state_call("set_ui", "last_selected", self.selected.id)

        def fill_sound_choices(self, preference):
            sounds = ("original",) if self.edition_combo.get_active_id() == "cga" else self.selected.sounds
            self.sound_combo.remove_all()
            for sound in sounds:
                self.sound_combo.append(sound, SOUND_LABELS.get(sound, sound))
            chosen = storage.preferred_sound(self.selected, preference)
            self.sound_combo.set_active_id(chosen if chosen in sounds else
                                           "original" if "original" in sounds else sounds[0])

        def edition_changed(self, *_args):
            if self.loading_selection or self.selected is None:
                return
            self.loading_selection = True
            try:
                self.fill_sound_choices(self.prefs.get(self.selected.id))
            finally:
                self.loading_selection = False
            self.preferences_changed()

        def update_favorite_button(self):
            favorite = self.favorite_button.get_active()
            self.favorite_button.set_image(Gtk.Image.new_from_icon_name("starred-symbolic" if favorite else "non-starred-symbolic", Gtk.IconSize.LARGE_TOOLBAR))
            text = "Remove from favourites" if favorite else "Add to favourites"
            self.favorite_button.set_tooltip_text(text + " · Ctrl+D")
            self.favorite_button.get_accessible().set_name(text)

        def favorite_changed(self, *_args):
            if self.loading_selection or self.selected is None:
                return
            if self.state_call("set_favorite", self.selected.id, self.favorite_button.get_active()) is None:
                self.loading_selection = True
                try:
                    self.favorite_button.set_active(self.is_favorite(self.selected.id))
                finally:
                    self.loading_selection = False
            self.update_favorite_button()
            self.update_selected_status()
            self.filter_games()
            self.update_tray_menu()

        def toggle_selected_favorite(self):
            if self.selected:
                self.favorite_button.set_active(not self.favorite_button.get_active())

        def update_side_art(self, settings):
            import artwork
            from art_view import option_name
            value = artwork.choice(settings)
            self.art_button.set_tooltip_text(f"Fullscreen side art · {option_name(value)}\nOpen game settings")

        def game_settings(self, *_args):
            game = self.selected
            if game is None or game.id in self.preparing or game.id in self.manager.running:
                return
            from art_view import ArtDialog
            cga = self.edition_combo.get_active_id() == "cga"
            dialog = ArtDialog(self.window, display_name(game), self.screenshots[0] if self.screenshots else None,
                               dict(self.prefs.get(game.id) or {},
                                    sound=self.sound_combo.get_active_id()), ("original",) if cga else game.sounds)
            try:
                if dialog.run() != Gtk.ResponseType.OK or self.selected != game:
                    return
                if game.id in self.preparing or game.id in self.manager.running:
                    return
                pending = dialog.changes()
            finally:
                dialog.destroy()
            if cga:
                pending.pop("sound", None)
            if self.save_game_settings(game.id, pending):
                self.loading_selection = True
                try:
                    self.sound_combo.set_active_id(pending.get("sound", "original"))
                    self.fullscreen.set_active(pending["fullscreen"])
                finally:
                    self.loading_selection = False

        def preferences_changed(self, *_args):
            if self.loading_selection or self.selected is None:
                return
            changes = {"fullscreen": self.fullscreen.get_active()}
            if self.edition_row.get_visible():
                changes["edition"] = self.edition_combo.get_active_id()
            # Akalabeth's enhanced Sound Blaster choice must survive a CGA session.
            if changes.get("edition") != "cga":
                changes["sound"] = self.sound_combo.get_active_id() or "original"
            self.save_game_settings(self.selected.id, changes)

        def save_game_settings(self, ident, changes):
            existing = self.prefs.get(ident)
            settings = dict(existing) if isinstance(existing, dict) else {}
            settings.update(changes)
            if not args.smoke:
                try:
                    save_preferences({ident: settings}, merge=True)
                except Exception as exc:
                    self.show_error(f"Could not save game preferences: {exc}")
                    return False
            self.prefs[ident] = settings
            self.update_side_art(settings)
            return True

        def play_or_return(self):
            if self.selected and self.selected.id in self.manager.running:
                self.return_to_game(self.selected.id)
            else:
                self.launch_selected()

        def return_to_game(self, ident):
            process = self.manager.running.get(ident)
            try:
                if process is None:
                    raise FocusError("This game has already closed.")
                focus_process(process, timestamp=Gtk.get_current_event_time())
            except FocusError as exc:
                self.poll_games()
                self.present_library()
                self.show_error(str(exc))

        def launch_selected(self):
            if self.selected is None or self.selected.id in self.preparing:
                return
            self.preferences_changed()
            game = self.selected
            sound = self.sound_combo.get_active_id() or "original"
            fullscreen = self.fullscreen.get_active()
            self.poll_games()
            self.footer.set_text(f"Starting {game.name}…")
            self.launch_button.set_sensitive(False)
            try:
                game = game_for_edition(game, self.edition_combo.get_active_id())
                load_media = not args.smoke and storage.needs_preparation(game)
            except Exception as error:
                self.show_error(str(error))
                self.update_selected_status()
                return
            if not load_media:
                self.start_prepared(game, sound, fullscreen)
                return
            self.preparing.add(game.id)
            self.update_selected_status()
            self.footer.set_text(f"Preparing local disc files for {game.name}…")

            def prepare():
                session = None
                try:
                    session = storage.Session(game)
                    if self.closing:
                        session.close()
                        return
                    GLib.idle_add(self.start_prepared, game, sound, fullscreen, session)
                except Exception as exc:
                    if session is not None:
                        session.close()
                    GLib.idle_add(self.start_prepared, game, sound, fullscreen, None, str(exc))

            threading.Thread(target=prepare, daemon=True, name="Prepare CD").start()

        def start_prepared(self, game, sound, fullscreen, session=None, error=None):
            self.preparing.discard(game.id)
            if self.closing:
                if session is not None:
                    session.close()
                return
            try:
                if error is not None:
                    raise RuntimeError(error)
                process = (self.manager.launch(game, sound, fullscreen, prepared=session)
                           if session is not None else self.manager.launch(game, sound, fullscreen))
            except Exception as exc:
                self.footer.set_text(f"Could not start {game.name}")
                self.show_error(f"Could not launch {game.name}: {exc}")
                self.update_selected_status()
                self.present_library()
                return
            # Core may have reaped an older session while starting this one.
            # Consume those exits before assigning this game's new timestamp.
            self.poll_games()
            self.state_call("record_launch", game.id)
            code = process.poll() if process is not None and hasattr(process, "poll") else None
            if code is None:
                self.session_started[game.id] = time.monotonic()
                self.info.hide()
                self.footer.set_text(f"Playing {game.name}")
            else:
                self.state_call("record_exit", game.id, code, 0)
                if code:
                    self.show_error(f"{game.name} closed with code {code}. Open its launch log for details.")
                else:
                    self.info.hide()
                    self.footer.set_text(f"Finished {game.name}")
            self.update_selected_status()
            self.update_tray_menu()
            self.filter_games()

        def stop_selected(self, *_args):
            if self.selected and self.selected.id in self.manager.running:
                game_id = self.selected.id
                try:
                    self.requested_stops.add(game_id)
                    process = self.manager.running[game_id]
                    try:
                        focus_process(process, timestamp=Gtk.get_current_event_time(), timeout=.3)
                    except FocusError:
                        pass
                    # SDL can suspend its event loop while in the background.
                    # Give the newly activated game a chance to process focus.
                    GLib.timeout_add(250, self.close_session, game_id, process)
                    self.footer.set_text(f"Stopping {self.selected.name}…")
                    self.stop_button.set_sensitive(False)
                except Exception as exc:
                    self.requested_stops.discard(game_id)
                    self.show_error(f"Could not stop this game: {exc}")

        def close_session(self, game_id, process):
            if self.manager.running.get(game_id) is not process or process.poll() is not None:
                return GLib.SOURCE_REMOVE
            try:
                try:
                    request_close(process)
                except FocusError:
                    self.manager.stop(game_id)
                GLib.timeout_add_seconds(4, self.check_stop, game_id, process)
            except Exception as exc:
                self.requested_stops.discard(game_id)
                self.show_error(f"Could not stop this game: {exc}")
            return GLib.SOURCE_REMOVE

        def check_stop(self, game_id, process):
            if self.manager.running.get(game_id) is process and process.poll() is None:
                self.requested_stops.discard(game_id)
                self.show_error("DOSBox is still open. Return to the game and exit from its menu.")
                self.update_selected_status()
            return GLib.SOURCE_REMOVE

        def poll_games(self):
            try:
                finished = self.manager.poll()
            except Exception as exc:
                if self.window:
                    self.show_error(f"Could not check running games: {exc}")
                return GLib.SOURCE_CONTINUE
            for game_id, code in finished:
                started = self.session_started.pop(game_id, None)
                if started is not None:
                    try:
                        self.library_state.record_exit(game_id, code, max(0, time.monotonic() - started))
                        self.refresh_state_cache()
                    except Exception as exc:
                        print(f"Could not record completed session: {exc}", file=sys.stderr)
                title = next((g.name for g in self.games if g.id == game_id), game_id)
                stopped = game_id in self.requested_stops
                self.requested_stops.discard(game_id)
                if self.window:
                    if stopped:
                        self.footer.set_text(f"Stopped {title}")
                    elif code:
                        self.show_error(f"{title} closed with code {code}. Open its launch log for details.")
                    else:
                        self.footer.set_text(f"Finished {title}")
            if self.window and (finished or self.manager.running):
                self.update_selected_status()
            if finished:
                self.update_tray_menu()
                self.filter_games()
            return GLib.SOURCE_CONTINUE

        def update_selected_status(self):
            if self.window is None:
                return
            ranked = self.library_filter.get_active_id() == "top100"
            for game_id, row in self.rows.items():
                row.playing_label.set_visible(game_id in self.manager.running)
                row.favorite_image.set_visible(self.is_favorite(game_id))
                summary = self.game_summary(game_id)
                context = self.sort_combo.get_active_id()
                detail = ""
                ranks = top100_ranks(self.catalogue.get(game_id))
                rank_text = ", ".join(f"#{rank}" for rank in ranks) if ranked else ""
                source = top100_note(self.catalogue.get(game_id))
                metadata_context = ranked, ranks, source
                if getattr(row, "top100_context", None) != metadata_context:
                    row.top100_context = metadata_context
                    row.subtitle_label.set_text((rank_text + " · " if rank_text else "") + row.subtitle)
                    row.subtitle_label.set_visible(bool(rank_text) or row.has_subtitle)
                    tooltip = row.game.name + "\n" + row.subtitle + ("\n\n" + source if source else "")
                    row.set_tooltip_text(tooltip)
                    button = self.shelf.buttons.get(game_id)
                    if button:
                        button.set_tooltip_text(tooltip)
                        button.get_accessible().set_name("Show details for " + row.game.name +
                            (", PlayClassic Top 100 " + ("rank " if len(ranks)==1 else "ranks ") +
                             ", ".join(map(str,ranks)) if ranked and ranks else ""))
                if rank_text:
                    detail = rank_text + " · " + card_caption(row.subtitle)
                elif context == "playtime" and summary.get("launches"):
                    detail = self.playtime_text(summary["playtime_seconds"]) + " tracked"
                elif (context == "recent" or self.library_filter.get_active_id() == "recent") and summary.get("last_played"):
                    detail = self.relative_time(summary["last_played"])
                self.shelf.mark(row, self.is_favorite(game_id), game_id in self.manager.running, detail)
            if self.selected is None:
                return
            self.refresh_storage_status()
            running = self.selected.id in self.manager.running
            if running and self.selected.id in self.session_started:
                elapsed = time.monotonic() - self.session_started[self.selected.id]
                self.game_status.set_text(f"Playing in DOSBox · {self.playtime_text(elapsed)} this session")
            else:
                self.game_status.set_text("Playing in DOSBox" if running else "Ready to play")
            self.history_label.set_text(self.history_text(self.selected.id))
            self.history_label.set_visible(bool(self.game_summary(self.selected.id).get("launches")))
            preparing = self.selected.id in self.preparing
            if preparing:
                self.game_status.set_text("Preparing local disc files…")
            self.launch_button.set_sensitive(not preparing)
            self.launch_button.set_label("Preparing…" if preparing else "Return to game" if running else "Launch game")
            self.launch_button.set_tooltip_text("Bring this DOSBox window to the front" if running else
                                              "Start the game with your chosen sound hardware")
            self.stop_button.set_visible(running)
            self.stop_button.set_sensitive(self.selected.id not in self.requested_stops)
            self.sound_combo.set_sensitive(not running and not preparing)
            self.edition_combo.set_sensitive(not running and not preparing)
            self.fullscreen.set_sensitive(not running and not preparing)
            self.art_button.set_sensitive(not running and not preparing)
            log = self.manager.last_log(self.selected.id)
            self.log_button.set_sensitive(bool(log and Path(log).is_file()))
            self.manage_button.set_sensitive(not running and not preparing)

        def open_path(self, path):
            if not path:
                return
            try:
                Gio.AppInfo.launch_default_for_uri(Path(path).resolve().as_uri(), None)
            except Exception as exc:
                self.show_error(f"Could not open this file or folder: {exc}")

        def open_log(self):
            if self.selected:
                self.open_path(self.manager.last_log(self.selected.id))

        def tray_menu(self):
            menu = Gtk.Menu()
            show = Gtk.MenuItem(label="Show game library")
            show.connect("activate", lambda *_: self.present_library())
            menu.append(show)
            storage_item = Gtk.MenuItem(label="Library storage")
            storage_item.connect("activate", lambda *_: self.show_storage())
            menu.append(storage_item)
            manage_item = Gtk.MenuItem(label="Manage games")
            manage_item.connect("activate", lambda *_: self.show_management())
            menu.append(manage_item)
            if self.management_dialog is None and self.selected and self.views and self.views.get_visible_child_name() == "details":
                if self.selected.id not in self.manager.running:
                    play = Gtk.MenuItem(label="Launch " + display_name(self.selected))
                    play.connect("activate", lambda *_: self.launch_selected())
                    menu.append(play)
            recent = sorted((g for g in self.games if self.game_summary(g.id).get("last_played")),
                            key=lambda g: self.game_summary(g.id)["last_played"], reverse=True)
            for label, games in [("Favourites", [g for g in self.games if self.is_favorite(g.id)]),
                                 ("Recently played", recent[:6])]:
                if not games:
                    continue
                section = Gtk.MenuItem(label=label)
                submenu = Gtk.Menu()
                for game in games:
                    link = Gtk.MenuItem(label=display_name(game))
                    link.connect("activate", lambda _, ident=game.id: self.show_game(ident))
                    submenu.append(link)
                section.set_submenu(submenu)
                menu.append(section)
            running = Gtk.MenuItem(label=f"Running games ({len(self.manager.running)})")
            running.set_sensitive(bool(self.manager.running))
            running_menu = Gtk.Menu()
            for game_id in self.manager.running:
                game = next((g for g in self.games if g.id == game_id), None)
                item = Gtk.MenuItem(label="Return to " + (display_name(game) if game else game_id))
                item.connect("activate", lambda _item, ident=game_id: self.return_to_game(ident))
                running_menu.append(item)
            running.set_submenu(running_menu)
            menu.append(running)
            menu.append(Gtk.SeparatorMenuItem())
            quit_item = Gtk.MenuItem(label="Quit eXoDOS")
            quit_item.connect("activate", lambda *_: self.request_quit())
            menu.append(quit_item)
            menu.show_all()
            return menu

        def show_game(self, game_id):
            self.present_library()
            self.clear_filters()
            if game_id in self.rows:
                self.open_details(game_id)
                self.rows[game_id].grab_focus()

        def make_tray(self):
            self.tray_menu_widget = self.tray_menu()
            try:
                gi.require_version("XApp", "1.0")
                from gi.repository import XApp
                self.tray = XApp.StatusIcon.new_with_name("exodos-launcher-smoke" if args.smoke else "exodos-launcher") if hasattr(XApp.StatusIcon, "new_with_name") else XApp.StatusIcon.new()
                self.tray.set_icon_name(str(ICON_FILE) if ICON_FILE.is_file() else "utilities-terminal")
                self.tray.set_tooltip_text("eXoDOS · DOS game library")
                self.tray.set_primary_menu(self.tray_menu_widget)
                self.tray.set_secondary_menu(self.tray_menu_widget)
                self.tray.set_visible(True)
                self.tray_backend = "XApp"
                if GObject.signal_lookup("activate", self.tray.__gtype__):
                    self.tray.connect("activate", lambda *_: self.present_library())
                return
            except Exception as exc:
                print(f"XApp tray unavailable: {exc}", file=sys.stderr)
                if self.tray:
                    try: self.tray.set_visible(False)
                    except Exception: pass
                self.tray = None
            try:
                gi.require_version("AyatanaAppIndicator3", "0.1")
                from gi.repository import AyatanaAppIndicator3
                self.indicator_module = AyatanaAppIndicator3
                self.tray = AyatanaAppIndicator3.Indicator.new("exodos-launcher", str(ICON_FILE), AyatanaAppIndicator3.IndicatorCategory.APPLICATION_STATUS)
                self.tray.set_menu(self.tray_menu_widget)
                self.tray.set_status(AyatanaAppIndicator3.IndicatorStatus.ACTIVE)
                self.tray_backend = "AyatanaAppIndicator"
                return
            except Exception as exc:
                print(f"AppIndicator tray unavailable: {exc}", file=sys.stderr)
                self.tray = None
            try:
                self.tray = Gtk.StatusIcon.new_from_file(str(ICON_FILE)) if ICON_FILE.is_file() else Gtk.StatusIcon.new_from_icon_name("utilities-terminal")
                self.tray.set_tooltip_text("eXoDOS · DOS game library")
                self.tray.connect("activate", lambda *_: self.present_library())
                self.tray.connect("popup-menu", self.popup_legacy_tray)
                self.tray.set_visible(True)
                self.tray_backend = "GtkStatusIcon"
            except Exception as exc:
                print(f"System tray unavailable: {exc}", file=sys.stderr)
                self.tray = None

        def popup_legacy_tray(self, icon, button, timestamp):
            self.tray_menu_widget.popup(None, None, Gtk.StatusIcon.position_menu, icon, button, timestamp)

        def update_tray_menu(self):
            if self.tray is None:
                return
            self.tray_menu_widget = self.tray_menu()
            if self.tray_backend == "XApp":
                self.tray.set_primary_menu(self.tray_menu_widget)
                self.tray.set_secondary_menu(self.tray_menu_widget)
            elif self.tray_backend == "AyatanaAppIndicator":
                self.tray.set_menu(self.tray_menu_widget)

        def request_quit(self):
            if self.management_dialog is not None and self.management_dialog.mutation_in_progress:
                self.management_dialog.present()
                self.footer.set_text("Wait for game management to finish before quitting")
                return
            self.poll_games()
            if self.manager.running:
                self.present_library()
                dialog = Gtk.MessageDialog(transient_for=self.window, modal=True, message_type=Gtk.MessageType.QUESTION,
                                           buttons=Gtk.ButtonsType.NONE, text="Leave your games running?")
                dialog.format_secondary_text("Quit eXoDOS while the current DOSBox games keep running. Their sound settings remain protected until they close.")
                dialog.add_button("Keep launcher open", Gtk.ResponseType.CANCEL)
                dialog.add_button("Quit launcher", Gtk.ResponseType.OK)
                dialog.set_default_response(Gtk.ResponseType.CANCEL)
                response = dialog.run()
                dialog.destroy()
                if response != Gtk.ResponseType.OK:
                    return
            self.quit()

    app = Launcher()
    forwarded = [sys.argv[0]]
    if args.tray:
        forwarded.append("--tray")
    if args.quit:
        forwarded.append("--quit")
    if args.smoke:
        forwarded.append("--smoke")
    result = app.run(forwarded)
    return 1 if args.smoke and app.smoke_failed else result


if __name__ == "__main__":
    raise SystemExit(main())
