# SPDX-License-Identifier: GPL-3.0-or-later
"""Responsive screenshot tiles with pointer panning and circular browsing."""
import math

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango

from library_view import draw_art, image_for


CSS = b"""
    .exo-gallery { padding: 2px; }
    .exo-gallery > flowboxchild { padding: 0; }
    .exo-gallery-tile { padding: 4px; border-radius: 7px; background-image: none;
        background-color: alpha(currentColor, .045);
        border: 2px solid alpha(currentColor, .13); box-shadow: none; }
    .exo-gallery-tile:hover, .exo-gallery-tile:focus {
        border-color: alpha(@theme_selected_bg_color, .7); }
    .exo-gallery-tile:checked { border-color: @theme_selected_bg_color;
        background-color: alpha(@theme_selected_bg_color, .12); }
    .exo-gallery-caption { padding: 5px 3px 2px; font-size: 90%; }
"""


class ScreenshotGallery(Gtk.Box):
    """Tiles only select or open artwork. They never launch a game.

    Drag vertically to pan the wrapped rows. Drag beyond either edge to loop
    to the other end. A horizontal swipe browses in either direction, including
    last to first. Keyboard arrows use the same circular selection order.
    """
    def __init__(self, on_select, on_open):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.on_select = on_select
        self.on_open = on_open
        self.tiles = []
        self.images = []
        self.selected = 0
        self.columns = 1
        self.compact = False
        self._syncing = False
        self._dragging = False
        self._drag_start = 0.0
        self._drag_last = (0.0, 0.0)
        self._drag_wrapped = False
        self._reveal_source = 0
        self._layout_source = 0
        self._height = 0
        self._tile_height = 0
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.stack = Gtk.Stack()
        self.stack.set_homogeneous(False)
        self.pack_start(self.stack, True, True, 0)
        self.flow = Gtk.FlowBox()
        self.flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self.flow.set_homogeneous(True)
        self.flow.set_min_children_per_line(1)
        self.flow.set_max_children_per_line(5)
        self.flow.set_column_spacing(10)
        self.flow.set_row_spacing(10)
        self.flow.set_valign(Gtk.Align.START)
        self.flow.get_style_context().add_class("exo-gallery")
        self.flow.get_accessible().set_name("Game screenshots and artwork")
        self.flow.connect("size-allocate", self._layout)
        self.scroll = Gtk.ScrolledWindow()
        self.scroll.set_shadow_type(Gtk.ShadowType.NONE)
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroll.set_overlay_scrolling(True)
        self.scroll.add(self.flow)
        self.stack.add_named(self.scroll, "images")
        missing = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        missing.set_size_request(-1, 142)
        missing.set_halign(Gtk.Align.CENTER)
        missing.set_valign(Gtk.Align.CENTER)
        missing.add(Gtk.Image.new_from_icon_name("image-x-generic", Gtk.IconSize.DIALOG))
        label = Gtk.Label(label="Screenshots not available")
        label.get_style_context().add_class("dim-label")
        missing.add(label)
        self.stack.add_named(missing, "missing")
        self.hint = Gtk.Label(label="Drag to browse · Click to enlarge")
        self.hint.set_xalign(0)
        self.hint.get_style_context().add_class("dim-label")
        self.hint.get_style_context().add_class("exo-small")
        self.hint.set_line_wrap(True)
        self.pack_end(self.hint, False, False, 0)
        self.drag = Gtk.GestureDrag.new(self.scroll)
        self.drag.set_button(1)
        self.drag.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.drag.connect("drag-begin", self.drag_begin)
        self.drag.connect("drag-update", self.drag_update)
        self.drag.connect("drag-end", self.drag_end)
        self.connect("destroy", self._destroyed)

    def set_items(self, paths, labels):
        if self._reveal_source:
            GLib.source_remove(self._reveal_source)
            self._reveal_source = 0
        for child in self.flow.get_children():
            child.destroy()
        self.tiles = []
        self.images = []
        self.selected = 0
        for index, path in enumerate(paths):
            kind = labels[index] if index < len(labels) else "Screenshot"
            caption = f"{kind} {index + 1}" if kind == "Screenshot" else kind
            button = Gtk.ToggleButton()
            button.set_relief(Gtk.ReliefStyle.NONE)
            button.get_style_context().add_class("exo-gallery-tile")
            button.set_tooltip_text(f"{caption} · Open full size\nDrag to browse, use arrows to move between images")
            button.get_accessible().set_name(f"Open {caption.lower()}, image {index + 1} of {len(paths)}")
            body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            image = Gtk.DrawingArea()
            image.set_size_request(176, 132)
            # Tile pixels are decoded once. The full-size viewer loads the original.
            preview = image_for(path, 640, 480)
            image.connect("draw", lambda area, context, art=preview: draw_art(area, context, art))
            body.pack_start(image, True, True, 0)
            label = Gtk.Label(label=caption)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            label.get_style_context().add_class("exo-gallery-caption")
            body.pack_end(label, False, False, 0)
            button.add(body)
            button.connect("clicked", self._clicked, index)
            button.connect("focus-in-event", self._focused, index)
            button.connect("key-press-event", self.key_pressed, index)
            self.flow.add(button)
            self.tiles.append(button)
            self.images.append(image)
        self.flow.show_all()
        self.stack.set_visible_child_name("images" if self.tiles else "missing")
        self.hint.set_visible(len(self.tiles) > 1)
        self.scroll.get_vadjustment().set_value(0)
        self._tile_height = 0
        self._layout(self.flow, self.flow.get_allocation())
        self.select(0, reveal=False, notify=False)

    def set_compact(self, compact):
        self.compact = bool(compact)
        self._layout(self.flow, self.flow.get_allocation())

    def _layout(self, _flow, allocation):
        # GTK ignores some resize requests from inside size-allocate. Wait
        # until the allocation is complete and use the latest actual width.
        if not self._layout_source:
            self._layout_source = GLib.idle_add(self._apply_size)

    def _apply_size(self):
        self._layout_source = 0
        if not self.tiles:
            return GLib.SOURCE_REMOVE
        width = max(188, self.flow.get_allocated_width() - 4)
        self.columns = min(5, len(self.tiles), max(1, (width + 10) // 198))
        tile_width = (width - (self.columns - 1) * 10) / self.columns
        rows = math.ceil(len(self.tiles) / self.columns)
        # Let a five-image gallery fit one desktop row. When it wraps, keep
        # two complete rows in view, or one on a small screen.
        cap = 176 if self.compact or rows == 1 else 142
        picture_height = max(112, min(cap, round((tile_width - 12) * .75)))
        if picture_height != self._tile_height:
            self._tile_height = picture_height
            for image in self.images:
                image.set_size_request(176, picture_height)
        visible = min(rows, 1 if self.compact else 2)
        height = visible * (picture_height + 39) + (visible - 1) * 10 + 4
        if height != self._height:
            self._height = height
            self.scroll.set_size_request(-1, height)
        return GLib.SOURCE_REMOVE

    def select(self, index, *, reveal=True, focus=False, notify=True):
        if not self.tiles:
            return
        self.selected = index % len(self.tiles)
        self._syncing = True
        try:
            for i, tile in enumerate(self.tiles):
                tile.set_active(i == self.selected)
        finally:
            self._syncing = False
        if reveal:
            self._schedule_reveal()
        if focus:
            self.tiles[self.selected].grab_focus()
        if notify:
            self.on_select(self.selected)

    def step(self, direction, *, focus=False):
        self.select(self.selected + direction, focus=focus)

    def focus_selected(self):
        if self.tiles:
            self.tiles[self.selected].grab_focus()

    def _clicked(self, _button, index):
        if not self._syncing and not self._dragging:
            self.select(index)
            self.on_open(index)

    def _focused(self, _button, _event, index):
        if not self._syncing and not self._dragging and self.selected != index:
            self.select(index)
        return False

    def key_pressed(self, _button, event, index=None):
        steps = {Gdk.KEY_Left: -1, Gdk.KEY_Right: 1,
                 Gdk.KEY_Up: -self.columns, Gdk.KEY_Down: self.columns,
                 Gdk.KEY_Page_Up: -self.columns, Gdk.KEY_Page_Down: self.columns}
        if event.keyval in steps:
            self.step(steps[event.keyval], focus=True)
            return True
        if event.keyval in (Gdk.KEY_Home, Gdk.KEY_End):
            self.select(0 if event.keyval == Gdk.KEY_Home else -1, focus=True)
            return True
        return False

    def _schedule_reveal(self):
        if self._reveal_source:
            GLib.source_remove(self._reveal_source)
        self._reveal_source = GLib.idle_add(self._reveal)

    def _reveal(self):
        self._reveal_source = 0
        if self.tiles:
            child = self.tiles[self.selected].get_parent()
            bounds = child.get_allocation()
            adjustment = self.scroll.get_vadjustment()
            top = adjustment.get_value()
            if bounds.y < top:
                adjustment.set_value(bounds.y)
            elif bounds.y + bounds.height > top + adjustment.get_page_size():
                adjustment.set_value(bounds.y + bounds.height - adjustment.get_page_size())
        return GLib.SOURCE_REMOVE

    def drag_begin(self, _gesture, _x, _y):
        self._drag_start = self.scroll.get_vadjustment().get_value()
        self._drag_last = (0.0, 0.0)
        self._dragging = False
        self._drag_wrapped = False

    def drag_update(self, gesture, dx, dy):
        self._drag_last = (dx, dy)
        if not self._dragging and max(abs(dx), abs(dy)) >= 9:
            self._dragging = True
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            window = self.scroll.get_window()
            if window:
                window.set_cursor(Gdk.Cursor.new_from_name(window.get_display(), "grabbing"))
        if not self._dragging or abs(dy) < abs(dx):
            return
        adjustment = self.scroll.get_vadjustment()
        end = max(0.0, adjustment.get_upper() - adjustment.get_page_size())
        target = self._drag_start - dy
        if end > 1:
            if target < -42 or target > end + 42:
                target = target % end
                self._drag_wrapped = True
            adjustment.set_value(max(0, min(end, target)))

    def drag_end(self, _gesture, dx, dy):
        dragged = self._dragging
        if dragged and len(self.tiles) > 1:
            if abs(dx) >= 36 and abs(dx) > abs(dy) * 1.15:
                self.step(1 if dx < 0 else -1)
            elif abs(dy) >= 42 and self.scroll.get_vadjustment().get_upper() <= self.scroll.get_vadjustment().get_page_size() + 1:
                self.step(1 if dy < 0 else -1)
        window = self.scroll.get_window()
        if window:
            window.set_cursor(None)
        # GtkButton release handlers run after capture-phase gesture callbacks.
        # Keep the guard until the event has finished so panning never opens art.
        if dragged:
            GLib.idle_add(self._end_drag)

    def _end_drag(self):
        self._dragging = False
        return GLib.SOURCE_REMOVE

    def _destroyed(self, *_args):
        if self._layout_source:
            GLib.source_remove(self._layout_source)
            self._layout_source = 0
        if self._reveal_source:
            GLib.source_remove(self._reveal_source)
            self._reveal_source = 0
