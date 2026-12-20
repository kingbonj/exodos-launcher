# SPDX-License-Identifier: GPL-3.0-or-later
"""Native per-game settings and a live preview of the six fullscreen options."""
from pathlib import Path
import re

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango

import artwork
from core import SOUND_LABELS

OPTIONS = (
    ("nightfall", "Nightfall"), ("exodos", "eXoDOS"), ("gruvbox", "Retro Gruvbox"),
    ("srcery", "Srcery"), ("colour", "Plain colour"), ("custom", "Local image"),
)


def colour_code(text):
    """Allow paste with or without the hash. Store one canonical representation."""
    if not isinstance(text, str):
        return None
    match = re.fullmatch(r"#?([a-fA-F0-9]{6})", text.strip())
    return "#" + match[1].upper() if match else None


def option_name(value):
    if value in artwork.THEMES:
        return dict(OPTIONS)[value]
    return "Plain colour · " + value if colour_code(value) else Path(value).name


class ArtDialog(Gtk.Dialog):
    def __init__(self, parent, title, screenshot, settings, sounds=("original",)):
        super().__init__(title="Game settings", transient_for=parent, modal=True)
        self.set_resizable(False)
        self.add_button("Cancel", Gtk.ResponseType.CANCEL)
        self.add_button("Save", Gtk.ResponseType.OK).get_style_context().add_class("suggested-action")
        self.set_default_response(Gtk.ResponseType.OK)
        settings = settings if isinstance(settings, dict) else {}
        current = artwork.choice(settings)
        current_colour = colour_code(current)
        self.custom = current if current not in artwork.THEMES and not current_colour else settings.get("side_image")
        if not isinstance(self.custom, str) or artwork.choice({"artwork": self.custom}) in artwork.THEMES or colour_code(self.custom):
            self.custom = None
        self.last_colour = current_colour or colour_code(settings.get("side_colour")) or artwork.BLACK
        self.selected = current if current in artwork.THEMES else "colour" if current_colour else "custom"
        self._pixmaps = {}
        self.value = current
        monitor = Gdk.Display.get_default().get_primary_monitor() or Gdk.Display.get_default().get_monitor(0)
        compact = monitor.get_workarea().height < 730
        self.bar_width = 48 if compact else 64
        self.height = self.bar_width * 9 // 2
        box = self.get_content_area()
        box.set_spacing(8 if compact else 12)
        box.set_border_width(14 if compact else 18)
        name = Gtk.Label(label=title, xalign=0)
        name.set_max_width_chars(44)
        name.set_ellipsize(Pango.EllipsizeMode.END)
        name.get_style_context().add_class("exo-section")
        box.add(name)

        row = Gtk.Box(spacing=10)
        row.add(Gtk.Label(label="Sound"))
        self.sound = Gtk.ComboBoxText()
        self.sound.get_accessible().set_name("Sound hardware")
        for profile in sounds:
            self.sound.append(profile, SOUND_LABELS.get(profile, profile))
        self.sound.set_active_id(settings.get("sound") if settings.get("sound") in sounds else sounds[0])
        row.pack_start(self.sound, True, True, 0)
        row.add(Gtk.Label(label="Fullscreen"))
        self.fullscreen = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.fullscreen.set_active(settings.get("fullscreen") is True)
        self.fullscreen.get_accessible().set_name("Start fullscreen")
        self.fullscreen.set_tooltip_text("Alt+Enter switches between a window and fullscreen")
        row.add(self.fullscreen)
        box.add(row)
        box.add(Gtk.Separator())

        heading = Gtk.Box(spacing=8)
        heading.add(Gtk.Label(label="Fullscreen side art", xalign=0))
        self.caption = Gtk.Label(xalign=1)
        self.caption.set_max_width_chars(30)
        self.caption.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.caption.get_style_context().add_class("dim-label")
        heading.pack_end(self.caption, False, False, 0)
        box.add(heading)
        preview = Gtk.Box(spacing=0, halign=Gtk.Align.CENTER)
        self.left, self.right = Gtk.Image(), Gtk.Image()
        preview.add(self.left)
        width = self.bar_width * 6
        try:
            if not screenshot:
                raise ValueError
            center = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(screenshot), width, self.height, False)
        except (GLib.Error, ValueError):
            center = self.filled(width, self.height, "#24242A")
        preview.add(Gtk.Image.new_from_pixbuf(center))
        preview.add(self.right)
        box.pack_start(preview, False, False, 0)

        grid = Gtk.Grid(column_spacing=8, row_spacing=7, column_homogeneous=True)
        self.options = {}
        style = Gtk.CssProvider()
        style.load_from_data(b"""
            .exo-art-option:checked {
                background-image: none;
                background-color: alpha(@theme_selected_bg_color, 0.14);
                border-color: @theme_selected_bg_color;
                box-shadow: inset 0 0 0 1px @theme_selected_bg_color;
            }
        """)
        group = None
        for index, (key, text) in enumerate(OPTIONS):
            button = Gtk.RadioButton.new_from_widget(group)
            if group is None:
                group = button
            button.set_mode(False)
            button.get_style_context().add_class("exo-art-option")
            button.get_style_context().add_provider(style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            line = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
            if key in artwork.THEMES:
                thumb = Gtk.Image()
                try:
                    thumb.set_from_pixbuf(GdkPixbuf.Pixbuf.new_from_file_at_scale(
                        str(artwork.image_path(key)), 22, 30 if not compact else 22, False))
                except GLib.Error:
                    thumb.set_from_icon_name("image-missing", Gtk.IconSize.BUTTON)
                line.add(thumb)
            else:
                icon = "color-select-symbolic" if key == "colour" else "folder-open-symbolic"
                line.add(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))
            line.add(Gtk.Label(label=text))
            button.add(line)
            button.get_accessible().set_name(text)
            button.set_tooltip_text("Nightfall · Default artwork" if key == "nightfall" else text)
            grid.attach(button, index % 3, index // 3, 1, 1)
            self.options[key] = button
        box.add(grid)

        self.extra = Gtk.Stack()
        self.extra.set_transition_type(Gtk.StackTransitionType.NONE)
        self.hint = Gtk.Label(xalign=0)
        self.hint.get_style_context().add_class("dim-label")
        self.extra.add_named(self.hint, "hint")
        colour_row = Gtk.Box(spacing=9)
        colour_row.add(Gtk.Label(label="Hex colour"))
        self.hex = Gtk.Entry()
        self.hex.get_accessible().set_name("Hex colour")
        self.hex.set_width_chars(10)
        self.hex.set_placeholder_text("#282828")
        self.hex.set_text(self.last_colour)
        self.hex.set_activates_default(True)
        self.picker = Gtk.ColorButton()
        self.picker.set_use_alpha(False)
        self.picker.set_title("Choose a plain colour")
        self.picker.set_tooltip_text("Pick a colour")
        colour_row.add(self.hex)
        colour_row.add(self.picker)
        self.colour_hint = Gtk.Label(label="Enter six hex digits", xalign=0)
        self.colour_hint.get_style_context().add_class("dim-label")
        colour_row.pack_end(self.colour_hint, False, False, 0)
        self.extra.add_named(colour_row, "colour")

        local = Gtk.Box(spacing=10)
        self.file_info = Gtk.Label(xalign=0)
        self.file_info.set_max_width_chars(34)
        self.file_info.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        local.pack_start(self.file_info, True, True, 0)
        browse = Gtk.Button(label="Choose image…")
        browse.connect("clicked", self.browse)
        local.pack_end(browse, False, False, 0)
        self.extra.add_named(local, "custom")
        box.add(self.extra)

        self.options[self.selected].set_active(True)
        for key, button in self.options.items():
            button.connect("toggled", self.choose, key)
        self.hex.connect("changed", self.update_preview)
        self.picker.connect("color-set", self.picked_colour)
        self.show_all()
        self.update_preview()

    def changes(self):
        values = dict(sound=self.sound.get_active_id(), fullscreen=self.fullscreen.get_active(),
                      artwork=self.value, side_colour=self.last_colour)
        if self.custom:
            values["side_image"] = self.custom
        return values

    @staticmethod
    def filled(width, height, colour):
        pix = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, width, height)
        pix.fill(int(colour[1:]+"FF", 16))
        return pix

    def choose(self, button, key):
        if button.get_active():
            self.selected = key
            self.update_preview()
            if key == "colour":
                self.hex.grab_focus()
                self.hex.select_region(0, -1)

    def picked_colour(self, button):
        rgba = button.get_rgba()
        self.hex.set_text("#%02X%02X%02X" % tuple(round(c*255) for c in (rgba.red, rgba.green, rgba.blue)))

    def browse(self, *_):
        chooser = Gtk.FileChooserDialog(title="Choose a side image", transient_for=self,
                                        action=Gtk.FileChooserAction.OPEN)
        chooser.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Open", Gtk.ResponseType.OK)
        chooser.set_local_only(True)
        images = Gtk.FileFilter()
        images.set_name("PNG and JPEG images")
        for kind in ("image/jpeg", "image/png"):
            images.add_mime_type(kind)
        chooser.add_filter(images)
        if self.custom and Path(self.custom).is_file():
            chooser.set_filename(self.custom)
        try:
            if chooser.run() == Gtk.ResponseType.OK:
                self.custom = chooser.get_filename()
                self._pixmaps.pop("custom", None)
                self.update_preview()
        finally:
            chooser.destroy()

    def panels(self, path):
        if self.selected in self._pixmaps:
            return self._pixmaps[self.selected]
        fmt, width, height = GdkPixbuf.Pixbuf.get_file_info(str(path))
        if not fmt or fmt.get_name() not in ("png", "jpeg") or width < 2 or height < 1:
            raise ValueError
        pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), min(width, 1920), min(height, 864), True)
        w, h = pix.get_width(), pix.get_height()
        if w < 2:
            raise ValueError
        cw = max(1, min(w//2, round(h*self.bar_width/self.height)))
        ch = max(1, min(h, round(cw*self.height/self.bar_width)))
        result = []
        for x in (0, w-cw):
            part = pix.new_subpixbuf(x, (h-ch)//2, cw, ch)
            result.append(part.scale_simple(self.bar_width, self.height, GdkPixbuf.InterpType.BILINEAR))
        self._pixmaps[self.selected] = result
        return result

    def update_preview(self, *_):
        key = self.selected
        self.extra.set_visible_child_name(key if key in ("colour", "custom") else "hint")
        valid, panels, colour = True, None, artwork.BLACK
        self.hint.set_text("Alt+Enter toggles fullscreen. Artwork stays outside the game.")
        if key == "colour":
            code = colour_code(self.hex.get_text())
            valid = code is not None
            if valid:
                self.last_colour = code
                self.hex.get_style_context().remove_class("error")
            else:
                self.hex.get_style_context().add_class("error")
            self.colour_hint.set_text("Custom colour" if valid else "Use six hex digits, e.g. #282828")
            self.value = colour = self.last_colour
            rgba = Gdk.RGBA()
            rgba.parse(colour)
            self.picker.set_rgba(rgba)
        else:
            self.value = self.custom if key == "custom" else key
            try:
                if key == "custom":
                    if not self.custom or artwork.choice({"artwork": self.custom}) != self.custom:
                        raise ValueError
                    if artwork.image_path(self.custom) != Path(self.custom):
                        raise ValueError
                    self.file_info.set_text("Linked · " + Path(self.custom).name)
                panels = self.panels(artwork.image_path(self.value))
            except (GLib.Error, ValueError, TypeError, OSError):
                valid = False
                if key == "custom":
                    self.file_info.set_text("Choose a local PNG or JPEG." if not self.custom else "Image unavailable. Choose a PNG or JPEG.")
                else:
                    self.hint.set_text("This theme could not be loaded. Choose a different one.")
            self.file_info.set_tooltip_text(self.custom)
        if panels is None:
            panels = [self.filled(self.bar_width, self.height, colour)] * 2
        self.left.set_from_pixbuf(panels[0])
        self.right.set_from_pixbuf(panels[1])
        self.caption.set_text(option_name(self.value) if valid else dict(OPTIONS)[key])
        self.set_response_sensitive(Gtk.ResponseType.OK, valid)
