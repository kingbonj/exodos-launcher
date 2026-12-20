# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only native storage measurements and asynchronous integrity checks."""
from __future__ import annotations

import math
from pathlib import Path
import threading

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib, Gio, Gdk, Pango


def format_bytes(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "Not measured"
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return "Not measured"
    if not math.isfinite(number) or number < 0:
        return "Not measured"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if number < 1024 or unit == "TiB":
            return f"{number:,.0f} {unit}" if unit == "B" else f"{number:,.1f} {unit}"
        number /= 1024


class StorageDialog(Gtk.Dialog):
    """The supplied service owns measurement, verification and media policy.

    All potentially expensive operations run outside GTK. Closing the dialog
    never deletes files or blocks on a read-only verification worker.
    """

    def __init__(self, parent, games, selected=None, service=None, on_changed=None):
        super().__init__(title="Library storage", transient_for=parent, modal=True)
        if service is None:
            import storage as service
        self.service = service
        self.games = {game.id: game for game in games}
        self.on_changed = on_changed
        self._alive = True
        self._busy = False
        self._managed = False
        self._loading_original = False
        self._original = False
        self._pulse_source = 0
        self._generation = 0
        self._folder = None
        self.connect("destroy", self._destroyed)
        self.connect("response", self._response)
        display = Gdk.Display.get_default()
        monitor = display.get_monitor_at_window(parent.get_window()) if parent.get_window() else display.get_primary_monitor()
        monitor = monitor or display.get_monitor(0)
        work = monitor.get_workarea()
        self.set_default_size(min(740, max(320, work.width - 64)), min(680, max(360, work.height - 64)))
        self.set_size_request(min(560, max(300, work.width - 64)), min(440, max(300, work.height - 64)))
        self.refresh_button = Gtk.Button(label="Refresh measurement")
        self.refresh_button.set_tooltip_text("Measure the files currently stored on this computer")
        self.refresh_button.connect("clicked", lambda *_: self.refresh())
        self.add_action_widget(self.refresh_button, Gtk.ResponseType.NONE)
        self.verify_button = Gtk.Button(label="Verify library files")
        self.verify_button.set_tooltip_text("Check all files covered by this library's storage records")
        self.verify_button.get_style_context().add_class("suggested-action")
        self.verify_button.connect("clicked", lambda *_: self.verify_files())
        self.add_action_widget(self.verify_button, Gtk.ResponseType.NONE)
        self.add_button("Close", Gtk.ResponseType.CLOSE)
        self.set_default_response(Gtk.ResponseType.CLOSE)

        content = self.get_content_area()
        content.set_spacing(12)
        content.set_margin_top(16)
        content.set_margin_start(18)
        content.set_margin_end(18)
        content.set_margin_bottom(12)
        self.info = Gtk.InfoBar()
        self.info.set_message_type(Gtk.MessageType.ERROR)
        self.info.set_show_close_button(True)
        self.info.connect("response", lambda *_: self.info.hide())
        self.info_label = Gtk.Label(xalign=0)
        self.info_label.set_line_wrap(True)
        self.info_label.set_max_width_chars(65)
        self.info.get_content_area().add(self.info_label)
        content.pack_start(self.info, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        self.body_scroll = scroll
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        content.pack_start(scroll, True, True, 0)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=13)
        body.set_margin_end(4)
        scroll.add(body)
        selector_row = Gtk.Box(spacing=14)
        selector_row.pack_start(Gtk.Label(label="Game", xalign=0), False, False, 0)
        self.selector = Gtk.ComboBoxText()
        for game in sorted(self.games.values(), key=lambda game: game.name.casefold()):
            self.selector.append(game.id, game.name)
        self.selector.get_accessible().set_name("Game storage information")
        self.selector.set_tooltip_text("Inspect any installed game, including games hidden by library filters")
        selector_row.pack_start(self.selector, True, True, 0)
        content.pack_start(selector_row, False, False, 0)
        content.reorder_child(selector_row, 1)
        self.title_label = self._label("Measuring local storage…")
        self.title_label.get_style_context().add_class("exo-section")
        body.pack_start(self.title_label, False, False, 0)
        self.mode_label = self._label("")
        self.mode_label.get_style_context().add_class("dim-label")
        body.pack_start(self.mode_label, False, False, 0)

        self.metrics = Gtk.Box(spacing=16, homogeneous=True)
        self.before_value, _ = self._metric("Full library baseline", "—")
        self.current_value, _ = self._metric("On disk now", "—")
        self.reduction_value, self.reduction_caption = self._metric("Space saved", "—")
        body.pack_start(self.metrics, False, False, 0)
        self.measurement_note = self._label("")
        self.measurement_note.get_style_context().add_class("dim-label")
        body.pack_start(self.measurement_note, False, False, 0)
        body.pack_start(Gtk.Separator(), False, False, 0)

        self.game_values = Gtk.Grid(column_spacing=24, row_spacing=10)
        self.local_size = self._label("—")
        self.shared_size = self._label("—")
        for row, (caption, widget) in enumerate((("This game's local files", self.local_size),
                                                ("Shared media", self.shared_size))):
            label = Gtk.Label(label=caption, xalign=0)
            label.get_style_context().add_class("dim-label")
            self.game_values.attach(label, 0, row, 1, 1)
            self.game_values.attach(widget, 1, row, 1, 1)
        body.pack_start(self.game_values, False, False, 0)
        self.detail_label = self._label("")
        body.pack_start(self.detail_label, False, False, 0)
        self.offline = self._status_row("drive-harddisk-symbolic", "Stored locally and available offline")
        body.pack_start(self.offline, False, False, 0)
        self.saves = self._status_row("document-save-symbolic", "Saves and settings stay in the writable game folder.")
        body.pack_start(self.saves, False, False, 0)
        self.folder_label = self._label("")
        self.folder_label.set_selectable(True)
        self.folder_label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.folder_label.get_style_context().add_class("dim-label")
        body.pack_start(self.folder_label, False, False, 0)
        self.open_folder_button = Gtk.Button(label="Open game folder")
        self.open_folder_button.set_halign(Gtk.Align.START)
        self.open_folder_button.connect("clicked", self.open_folder)
        body.pack_start(self.open_folder_button, False, False, 0)

        self.original_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.original_box.pack_start(Gtk.Separator(), False, False, 0)
        original_row = Gtk.Box(spacing=16)
        original_row.pack_start(Gtk.Label(label="Use original disc", xalign=0), True, True, 0)
        self.original_switch = Gtk.Switch()
        self.original_switch.set_valign(Gtk.Align.CENTER)
        self.original_switch.get_accessible().set_name("Use original disc for this game")
        self.original_switch.connect("notify::active", self.original_changed)
        original_row.pack_end(self.original_switch, False, False, 0)
        self.original_box.pack_start(original_row, False, False, 0)
        original_note = self._label("Restore and use the local original disc at launch. Both choices work offline and keep saves in place.")
        original_note.get_style_context().add_class("dim-label")
        self.original_box.pack_start(original_note, False, False, 0)
        body.pack_start(self.original_box, False, False, 0)

        self.errors_expander = Gtk.Expander(label="Verification details")
        error_scroll = Gtk.ScrolledWindow()
        error_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        error_scroll.set_size_request(-1, 140)
        self.error_view = Gtk.TextView(editable=False, cursor_visible=False)
        self.error_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.error_view.set_monospace(True)
        self.error_view.set_left_margin(8)
        self.error_view.set_right_margin(8)
        error_scroll.add(self.error_view)
        self.errors_expander.add(error_scroll)
        body.pack_start(self.errors_expander, False, False, 0)

        activity = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        self.activity_label = self._label("Measuring local files…")
        self.activity_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.activity_label.set_line_wrap(False)
        activity.pack_start(self.activity_label, False, False, 0)
        self.progress = Gtk.ProgressBar()
        self.progress.set_show_text(True)
        activity.pack_start(self.progress, False, False, 0)
        content.pack_end(activity, False, False, 0)
        self.show_all()
        for widget in (self.info, self.original_box, self.errors_expander, self.offline, self.saves):
            widget.set_no_show_all(True)
            widget.hide()
        self.selector.connect("changed", lambda *_: self.refresh())
        selected_id = getattr(selected, "id", selected)
        if selected_id not in self.games:
            selected_id = next(iter(self.games), None)
        if selected_id:
            self.selector.set_active_id(selected_id)
        else:
            self.title_label.set_text("No installed games")
            self.mode_label.set_text("Storage information appears after a game is installed.")
            self._no_measurement()
            self._finish_busy("No game selected")
        self.present()

    @staticmethod
    def _label(text):
        label = Gtk.Label(label=text, xalign=0)
        label.set_line_wrap(True)
        label.set_max_width_chars(68)
        return label

    def _metric(self, title, value):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        label = Gtk.Label(label=value, xalign=0)
        attributes = Pango.AttrList()
        attributes.insert(Pango.attr_scale_new(1.45))
        attributes.insert(Pango.attr_weight_new(Pango.Weight.BOLD))
        label.set_attributes(attributes)
        label.set_ellipsize(Pango.EllipsizeMode.END)
        label.set_tooltip_text(title)
        box.pack_start(label, False, False, 0)
        caption = Gtk.Label(label=title, xalign=0)
        caption.set_line_wrap(True)
        caption.get_style_context().add_class("dim-label")
        box.pack_start(caption, False, False, 0)
        self.metrics.pack_start(box, True, True, 0)
        return label, caption

    def _status_row(self, icon_name, text):
        box = Gtk.Box(spacing=10)
        icon = Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.BUTTON)
        icon.set_valign(Gtk.Align.START)
        box.pack_start(icon, False, False, 0)
        box.pack_start(self._label(text), True, True, 0)
        return box

    def _game(self):
        return self.games.get(self.selector.get_active_id())

    def _response(self, _dialog, response):
        if response in (Gtk.ResponseType.CLOSE, Gtk.ResponseType.DELETE_EVENT):
            self.destroy()

    def _destroyed(self, *_args):
        self._alive = False
        self._generation += 1
        if self._pulse_source:
            GLib.source_remove(self._pulse_source)
            self._pulse_source = 0

    def _set_busy(self, text):
        self._busy = True
        self.selector.set_sensitive(False)
        self.refresh_button.set_sensitive(False)
        self.verify_button.set_sensitive(False)
        self.original_switch.set_sensitive(False)
        self.info.hide()
        self.activity_label.set_text(text)
        self.progress.set_fraction(0)
        self.progress.set_text("Working…")
        self.progress.show()
        if not self._pulse_source:
            self._pulse_source = GLib.timeout_add(110, self._pulse)

    def _pulse(self):
        if not self._alive or not self._busy:
            self._pulse_source = 0
            return GLib.SOURCE_REMOVE
        self.progress.pulse()
        return GLib.SOURCE_CONTINUE

    def _finish_busy(self, text):
        self._busy = False
        if self._pulse_source:
            GLib.source_remove(self._pulse_source)
            self._pulse_source = 0
        self.selector.set_sensitive(bool(self.games))
        self.refresh_button.set_sensitive(bool(self.games))
        self.verify_button.set_sensitive(self._managed)
        self.original_switch.set_sensitive(True)
        self.activity_label.set_text(text)
        self.progress.set_fraction(0)
        self.progress.set_text("")
        self.progress.hide()

    def _error(self, message):
        self.info_label.set_text(str(message))
        self.info_label.show()
        self.info.show()

    def _worker(self, operation, complete):
        self._generation += 1
        generation = self._generation
        def work():
            try:
                result, failure = operation(), None
            except Exception as exc:
                result, failure = None, str(exc)
            GLib.idle_add(deliver, result, failure)
        def deliver(result, failure):
            if self._alive and generation == self._generation:
                complete(result, failure)
            return GLib.SOURCE_REMOVE
        threading.Thread(target=work, name="exodos-storage", daemon=True).start()

    def _read_snapshot(self, game):
        snapshot = self.service.snapshot(game)
        original = bool(snapshot is not None and self.service.has_original(game))
        return snapshot, original, bool(original and self.service.uses_original(game))

    def refresh(self):
        game = self._game()
        if self._busy or game is None:
            return
        self.errors_expander.hide()
        self.body_scroll.get_vadjustment().set_value(0)
        self._set_busy("Measuring local library files…")
        self._worker(lambda: self._read_snapshot(game), self._measurement_finished)

    def _no_measurement(self):
        self._managed = False
        self._folder = None
        for value in (self.before_value, self.current_value, self.reduction_value, self.local_size, self.shared_size):
            value.set_text("—")
        self.measurement_note.set_text("No storage migration is recorded for this game.")
        self.detail_label.set_text("Its existing game files are unchanged. Choose another game to inspect recorded storage information.")
        self.folder_label.set_text("")
        self.open_folder_button.set_sensitive(False)
        self.original_box.hide()
        self.offline.hide()
        self.saves.hide()

    def _measurement_finished(self, result, failure):
        if failure is not None:
            self._no_measurement()
            game = self._game()
            self.title_label.set_text(game.name if game else "Library storage")
            self.mode_label.set_text("Measurement unavailable")
            self.measurement_note.set_text("Current storage could not be measured.")
            self.detail_label.set_text("Refresh the measurement to try again.")
            self._finish_busy("Storage measurement did not complete")
            self._error(f"Could not measure storage: {failure}")
            return
        snapshot, has_original, original = result
        game = self._game()
        if snapshot is None:
            self.title_label.set_text(game.name if game else "Library storage")
            self.mode_label.set_text("No migration recorded")
            self._no_measurement()
            self._finish_busy("No storage records for this game")
            return
        self._managed = True
        self.title_label.set_text(str(snapshot.get("title") or (game.name if game else "Library storage")))
        self.mode_label.set_text(str(snapshot.get("mode") or "Local storage"))
        before, current = snapshot.get("before"), snapshot.get("current")
        self.before_value.set_text(format_bytes(before))
        self.current_value.set_text(format_bytes(current))
        numeric = lambda value: isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0
        if numeric(before) and numeric(current):
            saved = before - current
            self.reduction_value.set_text(format_bytes(abs(saved)))
            self.reduction_caption.set_text("Space saved" if saved >= 0 else "Additional space")
            comparison = (f"{100 * saved / before:.1f}% smaller than the recorded baseline. " if before and saved > 0 else
                          "No change from the recorded baseline. " if saved == 0 else "")
        else:
            self.reduction_value.set_text("—")
            self.reduction_caption.set_text("Space saved")
            comparison = ""
        count = snapshot.get("count")
        covered = f"{count} game{'s' if count != 1 else ''} covered. " if isinstance(count, int) and count >= 0 else ""
        self.measurement_note.set_text(covered + comparison + snapshot.get("baseline_note","") + "Current size is measured from local files.")
        self.local_size.set_text(format_bytes(snapshot.get("game_bytes")))
        shared = snapshot.get("shared_bytes", 0)
        shared_count = snapshot.get("shared_count", 0)
        shared_text = format_bytes(shared)
        if isinstance(shared_count, int) and shared_count > 1:
            shared_text += f" · used by {shared_count} games"
        self.shared_size.set_text(shared_text)
        self.detail_label.set_text(str(snapshot.get("detail") or ""))
        self._folder = str(snapshot.get("folder") or "")
        self.folder_label.set_text(self._folder)
        self.open_folder_button.set_sensitive(bool(self._folder))
        self.offline.show()
        self.saves.show()
        self._loading_original = True
        self._original = original
        self.original_switch.set_active(original)
        self._loading_original = False
        self.original_box.set_visible(has_original)
        self._finish_busy("Storage measurement updated")
        self._changed()

    def original_changed(self, *_args):
        if self._loading_original or self._busy or not self._managed:
            return
        game = self._game()
        if game is None:
            return
        requested = self.original_switch.get_active()
        self._set_busy("Updating this game's media choice…")
        def change():
            self.service.set_original(game, requested)
            return self._read_snapshot(game)
        def done(result, failure):
            if failure is not None:
                self._loading_original = True
                self.original_switch.set_active(self._original)
                self._loading_original = False
                self._finish_busy("Media choice was not changed")
                self._error(f"Could not change the media choice: {failure}")
            else:
                self._measurement_finished(result, None)
        self._worker(change, done)

    def verify_files(self):
        game = self._game()
        if self._busy or not self._managed or game is None:
            return
        self.errors_expander.hide()
        self._set_busy("Verifying library files…")
        generation = self._generation + 1
        def progress(done_bytes, total_bytes, label):
            GLib.idle_add(self._verify_progress, generation, done_bytes, total_bytes, str(label))
        self._worker(lambda: self.service.verify(game, progress=progress), self._verification_finished)

    def _verify_progress(self, generation, done, total, label):
        if not self._alive or not self._busy or generation != self._generation:
            return GLib.SOURCE_REMOVE
        if isinstance(total, (int, float)) and total > 0 and isinstance(done, (int, float)):
            if self._pulse_source:
                GLib.source_remove(self._pulse_source)
                self._pulse_source = 0
            fraction = max(0.0, min(1.0, done / total))
            self.progress.set_fraction(fraction)
            self.progress.set_text(f"{100 * fraction:.0f}% · {format_bytes(done)} of {format_bytes(total)}")
        self.activity_label.set_text(label or "Verifying library files…")
        return GLib.SOURCE_REMOVE

    def _verification_finished(self, result, failure):
        if failure is None and not isinstance(result, dict):
            failure = "The file check did not return a result."
        if failure is not None:
            self._finish_busy("Verification did not complete")
            self._error(f"Could not verify library files: {failure}")
            return
        errors = result.get("errors", [])
        files = result.get("files", 0)
        size = format_bytes(result.get("bytes", 0))
        self._finish_busy(f"Checked {files} file{'s' if files != 1 else ''} ({size}).")
        self.progress.show()
        self.progress.set_fraction(1)
        if errors:
            self.progress.set_text("Verification found issues")
            self.errors_expander.set_label(f"{len(errors)} issue{'s' if len(errors) != 1 else ''} found")
            self.error_view.get_buffer().set_text("\n\n".join(str(error) for error in errors))
            self.errors_expander.set_expanded(True)
            self.errors_expander.show()
            self._error("Some library files could not be verified. See the details below.")
            GLib.timeout_add(60, self._reveal_verification_details)
        else:
            self.progress.set_text("No problems found")
            self.errors_expander.hide()
        self._changed()

    def _reveal_verification_details(self):
        if self._alive and self.errors_expander.get_visible():
            adjustment = self.body_scroll.get_vadjustment()
            adjustment.set_value(max(adjustment.get_lower(), adjustment.get_upper() - adjustment.get_page_size()))
        return GLib.SOURCE_REMOVE

    def _changed(self):
        if self.on_changed is not None:
            try:
                self.on_changed()
            except Exception:
                pass

    def open_folder(self, *_args):
        if not self._folder:
            return
        try:
            Gio.AppInfo.launch_default_for_uri(Path(self._folder).resolve().as_uri(), None)
        except Exception as exc:
            self._error(f"Could not open the game folder: {exc}")
