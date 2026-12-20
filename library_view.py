# SPDX-License-Identifier: GPL-3.0-or-later
"""Native artwork library. One ordered list of game IDs drives both views."""
import re
import unicodedata

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango


CSS = b"""
    .exo-bar { padding: 10px 16px; border-bottom: 1px solid alpha(currentColor, 0.14); }
    .exo-title { font-size: 22px; font-weight: bold; }
    .exo-section { font-weight: bold; }
    .exo-row { padding: 9px 10px; }
    .exo-details { padding: 18px 22px; }
    .exo-small { font-size: 90%; }
    .exo-screenshot { background-color: #101014; }
    .exo-wall { padding: 14px; }
    .exo-wall > flowboxchild { padding: 0; border-radius: 9px; }
    .exo-card { padding: 0; border-radius: 9px;
        background-image: none; background-color: alpha(currentColor, 0.045);
        border: 1px solid alpha(currentColor, 0.14); box-shadow: none; }
    .exo-card:hover, .exo-card:focus { background-color: alpha(@theme_selected_bg_color, .20);
        border-color: @theme_selected_bg_color; }
    .exo-card:focus { box-shadow: inset 0 0 0 1px @theme_selected_bg_color; }
    .exo-card-copy { padding: 9px 11px 11px; }
    .exo-card-title { font-size: 105%; font-weight: bold; }
    .exo-star { color: #e6ac33; }
    .exo-card-status { font-weight: bold; }
    .exo-chip { padding: 3px 8px; border-radius: 6px; background-color: alpha(currentColor, .08); }
    .exo-cover { padding: 0; border-width: 0; }
    .exo-thumb { border-radius: 4px; padding: 2px; border: 2px solid transparent; }
    .exo-thumb:checked { border-color: @theme_selected_bg_color; }
"""


def display_name(game):
    return re.sub(r" \(\d{4}\)$", "", game.name)


def card_caption(subtitle):
    """Keep the full genre in details and the tooltip, with shorter grid labels."""
    year, divider, genre = subtitle.partition(" · ")
    if not divider:
        return subtitle
    short = {
        "Action / Vertical scrolling shooter": "Vertical shooter",
        "Action / Racing / Shooter": "Combat racing",
        "Action / Platform / Shooter": "Platform shooter",
        "Action / platform shooter": "Platform shooter",
        "Adventure / Point-and-click / Fantasy": "Point-and-click",
        "Adventure / Science fiction": "Sci-fi adventure",
        "First-person shooter total conversion": "FPS conversion",
        "Adult parody / first-person shooter": "Parody shooter",
        "Map and utility collection": "Maps & utilities",
    }.get(genre, genre.replace("First-person shooter", "FPS"))
    return year + divider + short


def search_terms(text):
    """Make 'D.C.', 'DC', curly apostrophes and obvious DOS aliases searchable."""
    clean = unicodedata.normalize("NFKD", text.casefold())
    clean = "".join(c for c in clean if not unicodedata.combining(c))
    return re.sub(r"[^\w]+", " ", re.sub(r"[.’']", "", clean)).split()


def draw_art(area, context, pixbuf, *, rounded=False):
    """Scale directly on the device surface, including on a HiDPI display."""
    width, height = area.get_allocated_width(), area.get_allocated_height()
    if min(width, height) < 1:
        return False
    context.save()
    if rounded:
        radius = min(8, width / 2, height / 2)
        context.arc(width - radius, radius, radius, -1.5708, 0)
        context.line_to(width, height)
        context.line_to(0, height)
        context.arc(radius, radius, radius, 3.14159, 4.71239)
        context.close_path()
        context.clip()
    context.set_source_rgb(.055, .055, .067)
    context.paint()
    if pixbuf:
        w, h = pixbuf.get_width(), pixbuf.get_height()
        scale = min(width / w, height / h)
        context.translate((width - w * scale) / 2, (height - h * scale) / 2)
        context.scale(scale, scale)
        Gdk.cairo_set_source_pixbuf(context, pixbuf, 0, 0)
        pattern = context.get_source()
        import cairo
        pattern.set_extend(cairo.EXTEND_PAD)
        # Keep original DOS pixels sharp at large magnifications.
        pattern.set_filter(cairo.FILTER_NEAREST if scale * area.get_scale_factor() >= 2 and w <= 400
                           else cairo.FILTER_BILINEAR)
        context.rectangle(0, 0, w, h)
        context.fill()
    context.restore()
    return False


def image_for(path, width, height):
    if path:
        try:
            return GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), width, height, True)
        except (GLib.Error, OSError):
            pass
    return None


class GameShelf(Gtk.Stack):
    """A keyboard-navigable shelf whose buttons only open game information."""
    def __init__(self, show_details, reset, select_card, context_menu=None):
        super().__init__()
        self.show_details = show_details
        self.select_card = select_card
        self.context_menu = context_menu
        self.buttons = {}
        self.order = []
        self.flow = Gtk.FlowBox()
        self.flow.set_homogeneous(True)
        self.flow.set_min_children_per_line(1)
        self.flow.set_max_children_per_line(9)
        self.flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self.flow.set_column_spacing(16)
        self.flow.set_row_spacing(16)
        self.flow.set_valign(Gtk.Align.START)
        self.flow.get_style_context().add_class("exo-wall")
        self.flow.get_accessible().set_name("Installed games")
        self.scroll = Gtk.ScrolledWindow()
        self.scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.scroll.add(self.flow)
        self.add_named(self.scroll, "games")
        blank = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        blank.set_halign(Gtk.Align.CENTER)
        blank.set_valign(Gtk.Align.CENTER)
        blank.pack_start(Gtk.Image.new_from_icon_name("edit-find-symbolic", Gtk.IconSize.DIALOG), False, False, 0)
        self.empty_title = Gtk.Label()
        self.empty_title.get_style_context().add_class("exo-title")
        blank.pack_start(self.empty_title, False, False, 0)
        self.hint = Gtk.Label()
        self.hint.set_line_wrap(True)
        self.hint.set_max_width_chars(56)
        self.hint.set_justify(Gtk.Justification.CENTER)
        blank.pack_start(self.hint, False, False, 0)
        action = Gtk.Button(label="Show all games")
        action.connect("clicked", lambda *_: reset())
        action.set_halign(Gtk.Align.CENTER)
        blank.pack_start(action, False, False, 0)
        self.add_named(blank, "empty")
        self.set_homogeneous(False)

    def reset(self, rows):
        self.flow.set_sort_func(None)
        self.flow.set_filter_func(None)
        for child in self.flow.get_children():
            child.destroy()
        self.buttons = {}
        self.order = []
        for row in rows:
            self._add_card(row)
        self.flow.show_all()

    def _add_card(self, row):
        game = row.game
        button = Gtk.Button()
        button.get_style_context().add_class("exo-card")
        button.get_accessible().set_name("Show details for " + game.name)
        button.set_tooltip_text(game.name + "\n" + row.subtitle)
        button.connect("clicked", lambda *_: self.show_details(game.id))
        button.connect("focus-in-event", lambda *_: self.select_card(game.id) or False)
        button.connect("key-press-event", self.navigate, game.id)
        button.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        button.connect("button-press-event", self.context_clicked, game.id)
        button.connect("popup-menu", self.context_keyboard, game.id)
        button.get_accessible().set_description("Right-click or press Menu or Shift+F10 for game actions")
        button.set_size_request(190, -1)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        art = Gtk.DrawingArea()
        art.set_size_request(1, 126)
        art.connect("draw", lambda area, ctx: draw_art(area, ctx, row.preview, rounded=True))
        art.connect("size-allocate", self._fit_image)
        content.pack_start(art, False, False, 0)
        copy = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        copy.get_style_context().add_class("exo-card-copy")
        line = Gtk.Box(spacing=6)
        title = Gtk.Label(label=display_name(game), xalign=0, yalign=0)
        title.set_line_wrap(True)
        title.set_lines(2)
        title.set_max_width_chars(14)
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.get_style_context().add_class("exo-card-title")
        line.pack_start(title, True, True, 0)
        button.star = Gtk.Image.new_from_icon_name("starred-symbolic", Gtk.IconSize.MENU)
        button.star.get_style_context().add_class("exo-star")
        button.star.set_valign(Gtk.Align.START)
        button.star.set_no_show_all(True)
        line.pack_end(button.star, False, False, 0)
        copy.pack_start(line, True, True, 0)
        button.caption = card_caption(row.subtitle)
        button.meta = Gtk.Label(label=button.caption, xalign=0)
        button.meta.set_ellipsize(Pango.EllipsizeMode.END)
        button.meta.set_max_width_chars(15)
        button.meta.get_style_context().add_class("dim-label")
        button.meta.get_style_context().add_class("exo-small")
        copy.pack_end(button.meta, False, False, 0)
        content.pack_start(copy, True, True, 0)
        button.add(content)
        child = Gtk.FlowBoxChild()
        child.ident = game.id
        child.set_can_focus(False)
        child.add(button)
        self.flow.add(child)
        self.buttons[game.id] = button

    def context_clicked(self, widget, event, ident):
        if event.type != Gdk.EventType.BUTTON_PRESS:
            return False
        trigger = event.triggers_context_menu() if hasattr(event, "triggers_context_menu") else event.button == 3
        if not trigger or self.context_menu is None:
            return False
        self.context_menu(ident, widget, event)
        return True

    def context_keyboard(self, widget, ident):
        if self.context_menu is None:
            return False
        self.context_menu(ident, widget, None)
        return True

    @staticmethod
    def _fit_image(area, allocation):
        if allocation.width < 2:
            return
        height = min(235, max(112, round(allocation.width * .64)))
        if area.get_size_request()[1] != height:
            area.set_size_request(1, height)

    def navigate(self, _widget, event, ident):
        if ident not in self.order or event.state & (Gdk.ModifierType.MOD1_MASK | Gdk.ModifierType.CONTROL_MASK):
            return False
        first_y = self.buttons[self.order[0]].get_parent().get_allocation().y
        columns = sum(self.buttons[name].get_parent().get_allocation().y == first_y for name in self.order)
        move = {Gdk.KEY_Left: -1, Gdk.KEY_Right: 1, Gdk.KEY_Up: -columns, Gdk.KEY_Down: columns}
        if event.keyval not in move:
            return False
        i = self.order.index(ident) + move[event.keyval]
        if 0 <= i < len(self.order):
            target = self.buttons[self.order[i]]
            target.grab_focus()
            bounds = target.get_parent().get_allocation()
            self.scroll.get_vadjustment().clamp_page(bounds.y, bounds.y + bounds.height)
        return True

    def sync(self, visible, empty_title="", hint=""):
        self.empty_title.set_text(empty_title)
        self.hint.set_text(hint)
        self.set_visible_child_name("games" if visible else "empty")
        if self.order == visible:
            return
        self.order = list(visible)
        ranks = {ident: pos for pos, ident in enumerate(visible)}
        self.flow.set_filter_func(lambda child: child.ident in ranks)
        self.flow.set_sort_func(lambda a, b: ranks.get(a.ident, len(ranks)) - ranks.get(b.ident, len(ranks)))
        self.scroll.get_vadjustment().set_value(0)

    def mark(self, row, favorite, running, detail):
        button = self.buttons.get(row.game.id)
        if button:
            button.star.set_visible(favorite)
            button.meta.set_text("▶  Playing in DOSBox" if running else detail or button.caption)
