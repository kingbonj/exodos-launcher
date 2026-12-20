# SPDX-License-Identifier: GPL-3.0-or-later
"""Native game removal and recovery, backed by checked file transactions."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import threading

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib, Gdk, Gio, Pango

from storage_view import format_bytes


class ManagementDialog(Gtk.Dialog):
    def __init__(self, parent, games, selected=None, service=None, busy_ids=None,
                 on_changed=None, games_provider=None, read_only=False):
        super().__init__(title="Manage games", transient_for=parent, modal=True)
        if service is None:
            from game_manager import GameManager
            service = GameManager()
        self.service = service
        self.games = {game.id: game for game in games}
        self._known_games = dict(self.games)
        self.busy_ids = busy_ids or (lambda: set())
        self.on_changed = on_changed
        self.games_provider = games_provider
        self.read_only = read_only
        self._alive = True
        self._busy = False
        self.mutation_in_progress = False
        self._generation = 0
        self._loading = False
        self._plan = None
        self._removed = []
        self._receipt = None
        self._last_game_id = None
        self._pulse_source = 0
        self._guard_source = 0
        self._idle_message = "Reading local game information…"
        self._next_notice = None
        self._refresh_warning = None
        self.connect("destroy", self._destroyed)
        self.connect("delete-event", lambda *_: self.mutation_in_progress)
        self.connect("response", self._response)
        monitor = Gdk.Display.get_default().get_primary_monitor() or Gdk.Display.get_default().get_monitor(0)
        work = monitor.get_workarea()
        self.set_default_size(min(760, max(320, work.width - 64)), min(720, max(360, work.height - 64)))
        self.set_size_request(min(580, max(300, work.width - 64)), min(460, max(300, work.height - 64)))
        self.refresh_button = Gtk.Button(label="Refresh")
        self.refresh_button.connect("clicked", lambda *_: self.refresh())
        self.add_action_widget(self.refresh_button, Gtk.ResponseType.NONE)
        trash = Gtk.Button(label="Open system Trash")
        trash.set_tooltip_text("Trash still uses disk space until you empty it in the file manager")
        trash.connect("clicked", lambda *_: self.open_uri("trash:///"))
        self.add_action_widget(trash, Gtk.ResponseType.NONE)
        self.close_button = self.add_button("Close", Gtk.ResponseType.CLOSE)
        self.set_default_response(Gtk.ResponseType.CLOSE)

        content = self.get_content_area()
        content.set_margin_start(18); content.set_margin_end(18)
        content.set_margin_top(14); content.set_margin_bottom(10)
        content.set_spacing(12)
        self.info = Gtk.InfoBar(show_close_button=True)
        self.info.set_message_type(Gtk.MessageType.ERROR)
        self.info.connect("response", lambda *_: self.info.hide())
        self.info_label = self.label("")
        self.info.get_content_area().add(self.info_label)
        content.pack_start(self.info, False, False, 0)
        self.notebook = Gtk.Notebook()
        content.pack_start(self.notebook, True, True, 0)
        installed = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        installed.set_border_width(14)
        self.notebook.append_page(installed, Gtk.Label(label="Installed games"))
        self.selector = Gtk.ComboBoxText()
        self.selector.get_accessible().set_name("Game to manage")
        selection = Gtk.Box(spacing=10)
        selection.pack_start(self.selector, True, True, 0)
        installed.pack_start(selection, False, False, 0)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        installed.pack_start(scroll, True, True, 0)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        body.set_margin_end(5)
        scroll.add(body)
        self.location = self.label("")
        self.location.set_selectable(True)
        self.location.get_style_context().add_class("dim-label")
        body.pack_start(self.location, False, False, 0)
        self.open_game_button = Gtk.Button(label="Open game folder")
        self.open_game_button.set_halign(Gtk.Align.START)
        self.open_game_button.connect("clicked", self.open_game_folder)
        selection.pack_end(self.open_game_button, False, False, 0)
        sizes = Gtk.Grid(column_spacing=16, row_spacing=4, column_homogeneous=True)
        self.size_labels = {}
        for row, (key, title) in enumerate((("game_bytes", "Game files"), ("launcher_bytes", "Launcher files"),
                                            ("state_bytes", "Local backups and logs"))):
            caption = Gtk.Label(label=title, xalign=0)
            caption.get_style_context().add_class("dim-label")
            value = Gtk.Label(label="—", xalign=0)
            value.get_style_context().add_class("exo-section")
            sizes.attach(caption, row, 0, 1, 1)
            sizes.attach(value, row, 1, 1, 1)
            self.size_labels[key] = value
        body.pack_start(sizes, False, False, 0)
        self.shared_label = self.label("")
        self.shared_label.get_style_context().add_class("dim-label")
        body.pack_start(self.shared_label, False, False, 0)
        self.warning = self.label("")
        self.warning_expander = Gtk.Expander(label="Additional notes")
        self.warning_expander.add(self.warning)
        self.warning_expander.show_all()
        self.warning_expander.set_no_show_all(True)
        self.warning_expander.hide()
        body.pack_start(self.warning_expander, False, False, 0)
        paths = Gtk.Expander(label="Files and folders involved")
        self.paths_label = self.label("")
        self.paths_label.set_selectable(True)
        paths.add(self.paths_label)
        body.pack_start(paths, False, False, 0)
        installed.pack_start(Gtk.Separator(), False, False, 0)
        choices = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        installed.pack_start(choices, False, False, 0)
        self.keep_radio = Gtk.RadioButton.new_with_label_from_widget(None, "Keep saves and settings")
        self.keep_radio.set_active(True)
        self.keep_radio.connect("toggled", lambda *_: self.update_plan_copy())
        choices.pack_start(self.keep_radio, False, False, 0)
        keep_note = self.label("Keep the full writable folder to protect saves, plus launcher files, backups, settings and history.")
        keep_note.set_margin_start(24)
        keep_note.get_style_context().add_class("dim-label")
        choices.pack_start(keep_note, False, False, 0)
        self.all_radio = Gtk.RadioButton.new_with_label_from_widget(self.keep_radio, "Move all game data to Trash")
        self.all_radio.connect("toggled", lambda *_: self.update_plan_copy())
        self.all_radio.set_margin_top(6)
        choices.pack_start(self.all_radio, False, False, 0)
        all_note = self.label("Include saves, settings, backups and logs. Remove this game's favourites and play history.")
        all_note.set_margin_start(24)
        all_note.get_style_context().add_class("dim-label")
        choices.pack_start(all_note, False, False, 0)
        self.scope_label = self.label("")
        space_note = self.label("Files in Trash still use disk space. Restore them here before emptying Trash.")
        space_note.get_style_context().add_class("dim-label")
        space_note.set_margin_top(6)
        choices.pack_start(space_note, False, False, 0)
        self.remove_button = Gtk.Button(label="Remove from library…")
        self.remove_button.get_style_context().add_class("destructive-action")
        self.remove_button.set_tooltip_text("Review an exact confirmation before any files are moved")
        self.remove_button.connect("clicked", self.remove_selected)
        installed.pack_end(self.remove_button, False, False, 0)
        installed.pack_end(self.scope_label, False, False, 0)

        removed = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        removed.set_border_width(14)
        self.notebook.append_page(removed, Gtk.Label(label="Removed games"))
        self.removed_hint = self.label("Games removed here can be restored while their required files are still available.")
        self.removed_hint.get_style_context().add_class("dim-label")
        removed.pack_start(self.removed_hint, False, False, 0)
        removed_scroll = Gtk.ScrolledWindow()
        removed_scroll.set_shadow_type(Gtk.ShadowType.IN)
        removed_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        removed_scroll.set_min_content_height(160)
        self.removed_list = Gtk.ListBox()
        self.removed_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.removed_list.set_activate_on_single_click(False)
        self.removed_list.connect("row-selected", self.removed_selected)
        removed_scroll.add(self.removed_list)
        removed.pack_start(removed_scroll, True, True, 0)
        self.removed_details = self.label("Select a removed game to inspect its recovery options.")
        removed.pack_start(self.removed_details, False, False, 0)
        recovery_controls = Gtk.Box(spacing=10)
        self.open_kept_button = Gtk.Button(label="Open kept files")
        self.open_kept_button.connect("clicked", self.open_kept)
        recovery_controls.pack_start(self.open_kept_button, False, False, 0)
        self.restore_button = Gtk.Button(label="Restore selected game")
        self.restore_button.get_style_context().add_class("suggested-action")
        self.restore_button.connect("clicked", self.restore_selected)
        recovery_controls.pack_end(self.restore_button, False, False, 0)
        removed.pack_end(recovery_controls, False, False, 0)

        self.activity = self.label("Reading local game information…")
        self.activity.set_line_wrap(False)
        self.activity.set_ellipsize(Pango.EllipsizeMode.END)
        content.pack_start(self.activity, False, False, 0)
        self.progress = Gtk.ProgressBar()
        content.pack_end(self.progress, False, False, 0)
        self.show_all()
        self.info.set_no_show_all(True); self.info.hide()
        self.selector.connect("changed", lambda *_: self.selection_changed())
        self._set_games(getattr(selected, "id", selected))
        self._guard_source = GLib.timeout_add(750, self.update_action_sensitivity)
        self.refresh()
        self.present()

    @staticmethod
    def label(text):
        label = Gtk.Label(label=text, xalign=0)
        label.set_line_wrap(True)
        label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        label.set_max_width_chars(70)
        return label

    def _set_games(self, selected_id=None):
        self._loading = True
        self.selector.remove_all()
        for game in sorted(self.games.values(), key=lambda game: game.name.casefold()):
            self.selector.append(game.id, game.name)
        if selected_id not in self.games: selected_id = next(iter(self.games), None)
        if selected_id != self._last_game_id: self.keep_radio.set_active(True)
        if selected_id: self.selector.set_active_id(selected_id)
        self._loading = False

    def game(self):
        return self.games.get(self.selector.get_active_id())

    def selection_changed(self):
        if self._loading or self._busy: return
        if self.selector.get_active_id() != self._last_game_id:
            self.keep_radio.set_active(True)
        self.refresh()

    def blocked(self, game):
        try: return bool(game and game.id in self.busy_ids())
        except Exception: return True

    def _response(self, _dialog, response):
        if response in (Gtk.ResponseType.CLOSE, Gtk.ResponseType.DELETE_EVENT) and not self.mutation_in_progress:
            self.destroy()

    def _destroyed(self, *_args):
        self._alive = False
        self._generation += 1
        for source in (self._pulse_source, self._guard_source):
            if source: GLib.source_remove(source)
        self._pulse_source = self._guard_source = 0

    def _set_busy(self, text, mutation=False):
        self._busy = True
        self.mutation_in_progress = mutation
        self.activity.set_text(text)
        self.info.hide()
        self.progress.show()
        self.selector.set_sensitive(False)
        self.keep_radio.set_sensitive(False); self.all_radio.set_sensitive(False)
        self.refresh_button.set_sensitive(False)
        self.remove_button.set_sensitive(False); self.restore_button.set_sensitive(False)
        self.close_button.set_sensitive(not mutation)
        if not self._pulse_source: self._pulse_source = GLib.timeout_add(100, self._pulse)

    def _pulse(self):
        if not self._alive or not self._busy:
            self._pulse_source = 0
            return GLib.SOURCE_REMOVE
        self.progress.pulse()
        return GLib.SOURCE_CONTINUE

    def _finish(self, text):
        self._busy = False
        self.mutation_in_progress = False
        if self._pulse_source:
            GLib.source_remove(self._pulse_source); self._pulse_source = 0
        self.progress.hide()
        self._idle_message = text
        self.activity.set_text(text)
        self.selector.set_sensitive(bool(self.games))
        self.keep_radio.set_sensitive(bool(self.game()))
        self.all_radio.set_sensitive(bool(self.game()))
        self.refresh_button.set_sensitive(True)
        self.close_button.set_sensitive(True)
        self.update_action_sensitivity()

    def error(self, message):
        self.info.set_message_type(Gtk.MessageType.ERROR)
        self.info_label.set_text(str(message)); self.info_label.show(); self.info.show()

    def _worker(self, operation, complete, mutation=False):
        self._generation += 1
        generation = self._generation
        def work():
            try: result, failure = operation(), None
            except Exception as exc: result, failure = None, str(exc)
            GLib.idle_add(deliver, result, failure)
        def deliver(result, failure):
            if self._alive and generation == self._generation: complete(result, failure)
            elif mutation and failure is None: self._notify_changed()
            return GLib.SOURCE_REMOVE
        threading.Thread(target=work, name="exodos-game-management", daemon=not mutation).start()

    def refresh(self, preferred_token=None):
        if self._busy: return
        game = self.game()
        self._last_game_id = game.id if game else None
        self._plan = None
        self._set_busy("Reading game files and recovery records…")
        def read():
            try: plan, plan_error = self.service.preview(game) if game else None, None
            except Exception as exc: plan, plan_error = None, str(exc)
            return plan, plan_error, self.service.list_removed()
        def done(result, failure):
            if failure is not None:
                self._finish("Game information could not be loaded")
                self.error(failure)
                return
            plan, plan_error, removed = result
            self._plan = plan if isinstance(plan, dict) and plan.get("token") else None
            self.render_plan()
            self.render_removed(removed, preferred_token)
            self._finish(self._next_notice or ("Review the files and choose what to keep" if self.notebook.get_current_page() == 0 else
                                               "Select a removed game to review its recovery options"))
            self._next_notice = None
            problems = [text for text in (plan_error, self._refresh_warning) if text]
            self._refresh_warning = None
            if problems: self.error("\n".join(problems))
        self._worker(read, done)

    def render_plan(self):
        game = self.game()
        self.selector.set_tooltip_text(game.name if game else "No games installed")
        self.location.set_text(str(game.directory) if game else "You can restore a removed game from the other tab.")
        self.open_game_button.set_sensitive(bool(game))
        plan = self._plan or {}
        for key, label in self.size_labels.items(): label.set_text(format_bytes(plan[key]) if key in plan else "—")
        paths = plan.get("paths", [])
        self.paths_label.set_text("\n".join(str(path) for path in paths) if isinstance(paths, list) else "")
        users = plan.get("package_users", [])
        others = [ident for ident in users if game and ident != game.id] if isinstance(users, list) else []
        shared = plan.get("shared_bytes", 0)
        if shared and others:
            self.shared_label.set_text(f"{format_bytes(shared)} of media is also used by {len(others)} other game{'s' if len(others) != 1 else ''}. It stays available to them.")
        elif plan.get("disc_bytes"):
            self.shared_label.set_text(f"This game's {format_bytes(plan['disc_bytes'])} disc package will move to Trash.")
        else:
            self.shared_label.set_text("This game has no separate disc package." if plan else "")
        self.warning.set_text(str(plan.get("warning") or ""))
        self.warning_expander.set_visible(bool(plan.get("warning")))
        self.update_plan_copy()

    def update_plan_copy(self):
        if not hasattr(self, "scope_label"): return
        plan = self._plan or {}
        keep = self.keep_radio.get_active()
        if plan:
            retained = plan.get("retained_bytes", 0) if keep else 0
            moved = plan.get("trash_bytes", 0) if keep else plan.get("all_trash_bytes")
            text = f"{format_bytes(retained)} will be kept locally. " if keep else "All local game data is included. "
            if moved is not None: text += f"{format_bytes(moved)} will move to Trash."
            self.scope_label.set_text(text)
        else:
            self.scope_label.set_text("Refresh game information before choosing a removal action.")
        self.remove_button.set_label("Remove from library…" if keep else "Move all game data to Trash…")
        self.update_action_sensitivity()

    def update_action_sensitivity(self):
        if not self._alive: return GLib.SOURCE_REMOVE
        game = self.game()
        blocked = self.blocked(game) or bool(self._plan and self._plan.get("running"))
        enabled = not self._busy and not self.read_only
        self.remove_button.set_sensitive(bool(enabled and game and self._plan and not blocked))
        self.restore_button.set_sensitive(bool(enabled and self._receipt and self._receipt.get("restore_available")))
        if not self._busy and blocked: self.activity.set_text("Close this game or wait for preparation to finish before removing it")
        elif not self._busy and self.read_only: self.activity.set_text("Management is read-only during this check")
        elif not self._busy: self.activity.set_text(self._idle_message)
        return GLib.SOURCE_CONTINUE

    def confirm_removal(self, game, keep, plan):
        title = f"Remove {game.name} from the library?" if keep else f"Move all data for {game.name} to Trash?"
        dialog = Gtk.MessageDialog(transient_for=self, modal=True, message_type=Gtk.MessageType.WARNING,
                                   buttons=Gtk.ButtonsType.NONE, text=title)
        if keep:
            scope = ("The complete writable game folder, launcher settings, local backups, logs and library history will be kept.\n\n"
                     f"{format_bytes(plan.get('retained_bytes', 0))} will remain on this computer. "
                     f"{format_bytes(plan.get('trash_bytes', 0))} will move to Trash.")
        else:
            scope = ("Saved games, game files, settings, local backups and logs are included. "
                     "This game's history and preferences are removed from the library.")
            if plan.get("all_trash_bytes") is not None: scope += f"\n\n{format_bytes(plan['all_trash_bytes'])} will move to Trash."
        scope += "\n\nMedia used by other games stays available to them. Moving files does not free space immediately. System Trash controls permanent deletion."
        dialog.format_secondary_text(scope)
        cancel = dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        proceed = dialog.add_button("Remove from library" if keep else "Move all game data to Trash", Gtk.ResponseType.ACCEPT)
        proceed.get_style_context().add_class("destructive-action")
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        cancel.grab_default(); cancel.grab_focus()
        response = dialog.run()
        dialog.destroy()
        return response == Gtk.ResponseType.ACCEPT

    def remove_selected(self, *_args):
        game, plan = self.game(), self._plan
        if self._busy or self.read_only or game is None or plan is None or self.blocked(game) or plan.get("running"): return
        keep = self.keep_radio.get_active()
        if not self.confirm_removal(game, keep, plan): return
        if self.blocked(game):
            self.error("The game is running or preparing. Close it before removing it.")
            return
        self._set_busy("Moving game files safely…", mutation=True)
        def done(result, failure):
            if failure is not None:
                self._plan = None
                self._finish("Removal did not complete. Refresh and review the game again.")
                self.error(failure)
                return
            self.games.pop(game.id, None)
            self._notify_changed()
            self._set_games()
            self._finish(f"Removed {game.name} from the library")
            self._next_notice = f"Removed {game.name} from the library" + (" and kept its saved data" if keep else " and moved its data to Trash")
            self.notebook.set_current_page(1)
            self.refresh(preferred_token=result.get("token") if isinstance(result, dict) else None)
        self._worker(lambda: self.service.remove(game, keep_settings=keep, expected_token=plan["token"]), done, mutation=True)

    def render_removed(self, records, preferred_token=None):
        for row in self.removed_list.get_children(): row.destroy()
        self._removed = [record for record in records if isinstance(record, dict)] if isinstance(records, list) else []
        self._receipt = None
        preferred = None
        for record in self._removed:
            row = Gtk.ListBoxRow(); row.receipt = record
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            box.set_border_width(10)
            title = self.label(str(record.get("name") or record.get("id") or "Removed game"))
            title.get_style_context().add_class("exo-section")
            box.pack_start(title, False, False, 0)
            when = record.get("removed_at")
            try: when = datetime.fromtimestamp(float(when)).strftime("%d %b %Y")
            except (TypeError, ValueError, OverflowError, OSError): when = str(when or "")[:10]
            label = self.label(" · ".join(part for part in (when, "Saved data kept" if record.get("keep_settings") else "All local data moved to Trash") if part))
            label.get_style_context().add_class("dim-label")
            box.pack_start(label, False, False, 0)
            row.add(box); self.removed_list.add(row)
            if record.get("token") == preferred_token: preferred = row
        self.removed_list.show_all()
        self.removed_list.select_row(preferred or next(iter(self.removed_list.get_children()), None))
        if not self._removed:
            self.removed_details.set_text("No games have been removed through this launcher.")
            self.open_kept_button.set_sensitive(False)
        self.update_action_sensitivity()

    def removed_selected(self, _list, row):
        self._receipt = row.receipt if row else None
        if not self._receipt: return
        record = self._receipt
        text = (f"{format_bytes(record.get('retained_bytes', 0))} kept locally. " if record.get("keep_settings") else "")
        text += f"{format_bytes(record.get('trash_bytes', 0))} moved to system Trash."
        if record.get("warning"): text += "\n" + str(record["warning"])
        if record.get("status") == "restored": text += "\nThis game has already been restored to the library."
        elif not record.get("restore_available"): text += "\nRestoration is not available for this entry."
        self.removed_details.set_text(text)
        self.open_kept_button.set_sensitive(bool(record.get("retained_path") and Path(record["retained_path"]).is_dir()))
        self.update_action_sensitivity()

    def restore_selected(self, *_args):
        record = self._receipt
        if self._busy or self.read_only or not record or not record.get("restore_available") or not record.get("token"): return
        self._set_busy("Restoring the selected game…", mutation=True)
        def done(result, failure):
            if failure is not None:
                self._finish("The game could not be restored")
                self.error(failure)
                return
            self._notify_changed()
            if not self.games_provider and record.get("id") in self._known_games:
                self.games[record["id"]] = self._known_games[record["id"]]
            self._set_games(record.get("id"))
            self._finish("Game restored to the library")
            self._next_notice = "Game restored to the library"
            if isinstance(result, dict) and result.get("warning"):
                self._refresh_warning = str(result["warning"])
            self.notebook.set_current_page(0)
            self.refresh()
        self._worker(lambda: self.service.restore(record["token"]), done, mutation=True)

    def _notify_changed(self):
        try:
            if self.on_changed: self.on_changed()
            if self.games_provider:
                self.games = {game.id: game for game in self.games_provider()}
                self._known_games.update(self.games)
        except Exception as exc:
            self._refresh_warning = f"Files were moved, but the library view could not refresh. {exc}"
            if self._alive: self.error(self._refresh_warning)

    def open_uri(self, uri):
        try: Gio.AppInfo.launch_default_for_uri(uri, None)
        except Exception as exc: self.error(f"Could not open this location. {exc}")

    def open_game_folder(self, *_args):
        game = self.game()
        if game: self.open_uri(Path(game.directory).resolve().as_uri())

    def open_kept(self, *_args):
        if self._receipt and self._receipt.get("retained_path"):
            self.open_uri(Path(self._receipt["retained_path"]).resolve().as_uri())
