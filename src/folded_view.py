"""Inline, keyboard-selectable messages with bounded GTK widgets and text."""
from gi.repository import Gtk, GLib, Pango

from folding import CHUNK
from i18n import t


class FoldedView(Gtk.ScrolledWindow):
    def __init__(self, state, on_action=None, on_interaction=None):
        super().__init__()
        self.state = state
        self.on_action = on_action
        self.on_interaction = on_interaction
        self.rows = {}
        self.order = []
        self.alive = True
        self.rebuilding = False
        self.restore_timer = None
        self.restore_reveal = False
        self.viewport_height = 0
        self.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.set_min_content_width(1)
        self.set_min_content_height(1)
        self.listbox = Gtk.ListBox()
        self.listbox.set_activate_on_single_click(True)
        self.listbox.connect("row-selected", self.on_selected)
        self.listbox.connect("row-activated", lambda *_: self.toggle())
        self.add(self.listbox)
        self.connect("destroy", self.on_destroy)
        self.connect("size-allocate", self.on_allocate)
        self.render(focus=True)

    def on_destroy(self, *_):
        self.alive = False
        if self.restore_timer:
            GLib.source_remove(self.restore_timer)
            self.restore_timer = None

    def on_selected(self, _, row):
        if row is not None and not self.rebuilding:
            self.state.selected = row.entry_key
            self.interacted()

    def interacted(self):
        if self.on_interaction:
            self.on_interaction()

    def render(self, focus=False):
        visible = self.state.visible()
        order = [item["id"] for item in visible]
        self.rebuilding = True
        rebuild = order != self.order
        if rebuild:
            for row in self.listbox.get_children():
                row.destroy()
            self.rows.clear()
            self.order = order
        for item in visible:
            key = item["id"]
            if key not in self.rows:
                row = Gtk.ListBoxRow()
                row.entry_key = key
                column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                heading = Gtk.Label()
                heading.set_xalign(0)
                heading.set_ellipsize(Pango.EllipsizeMode.END)
                column.pack_start(heading, False, False, 0)
                row.add(column)
                self.listbox.add(row)
                self.rows[key] = dict(row=row, column=column, heading=heading, body=None, scroll=None, displayed=None)
            widgets = self.rows[key]
            expanded = key in self.state.expanded
            part = self.state.parts.get(key, 0)
            count = self.state.part_count(item)
            heading = item["title"] if item.get("action") else ("▾ " if expanded else "▸ ") + item["title"]
            if not item.get("action"):
                heading += f" [{part + 1}/{count}]" if expanded and count > 1 else " · " + item["preview"]
            widgets["heading"].set_text(heading)
            if expanded and widgets["body"] is None:
                body = Gtk.TextView()
                body.set_editable(False)
                body.set_can_focus(False)
                body.set_cursor_visible(False)
                body.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
                body.set_left_margin(4)
                body.set_right_margin(4)
                scroll = Gtk.ScrolledWindow()
                scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
                scroll.set_size_request(-1, 62)
                scroll.set_min_content_width(1)
                scroll.add(body)
                widgets["column"].pack_start(scroll, False, False, 0)
                widgets.update(body=body, scroll=scroll)
            elif not expanded and widgets["body"] is not None:
                widgets["scroll"].destroy()
                widgets.update(body=None, scroll=None, displayed=None)
            if expanded:
                content = item["text"][part * CHUNK:(part + 1) * CHUNK] or "…"
                if item.get("clipped"):
                    content = t("内容超出实时显示容量。") + "\n\n" + content
                if content != widgets["displayed"]:
                    widgets["body"].get_buffer().set_text(content)
                    widgets["displayed"] = content
        self.listbox.show_all()
        if self.state.selected in self.rows:
            row = self.rows[self.state.selected]["row"]
            self.listbox.select_row(row)
            if focus or rebuild:
                row.grab_focus()
        self.rebuilding = False
        self.schedule_restore(focus or rebuild)

    def schedule_restore(self, reveal):
        self.restore_reveal = self.restore_reveal or reveal
        if self.restore_timer:
            GLib.source_remove(self.restore_timer)
        # Let GTK allocate the expanded body before restoring either scroll.
        self.restore_timer = GLib.timeout_add(20, self.restore)

    def fit_expanded(self):
        changed = False
        height = self.get_allocated_height()
        if height <= 1:
            return changed
        for key, widgets in self.rows.items():
            scroll = widgets["scroll"]
            if scroll is None:
                continue
            overhead = widgets["row"].get_allocated_height() - scroll.get_allocated_height()
            if scroll.get_allocated_height() <= 1 or overhead <= 0:
                overhead = widgets["heading"].get_preferred_height()[1] + 9
            body_height = max(20, height - overhead) if key == self.state.selected else 62
            if scroll.get_size_request().height != body_height:
                scroll.set_size_request(-1, body_height)
                changed = True
        return changed

    def on_allocate(self, *_):
        height = self.get_allocated_height()
        if height != self.viewport_height:
            self.viewport_height = height
            # Changing a child's request inside a parent allocation can lose
            # GTK's queued resize. Resize on the next main-loop iteration.
            self.schedule_restore(True)

    def restore(self):
        self.restore_timer = None
        if not self.alive:
            return False
        if self.fit_expanded():
            self.schedule_restore(self.restore_reveal)
            return False
        reveal, self.restore_reveal = self.restore_reveal, False
        for key, widgets in self.rows.items():
            if widgets["scroll"]:
                adjustment = widgets["scroll"].get_vadjustment()
                adjustment.set_value(self.state.offsets.get(key, 0))
                self.state.offsets[key] = adjustment.get_value()
        if reveal and self.state.selected in self.rows:
            row = self.rows[self.state.selected]["row"]
            allocation = row.get_allocation()
            if self.state.selected in self.state.expanded:
                self.get_vadjustment().set_value(allocation.y)
            else:
                self.get_vadjustment().clamp_page(allocation.y, allocation.y + allocation.height)
        return False

    def move(self, direction):
        self.state.move(direction)
        self.render(focus=True)

    def toggle(self):
        self.interacted()
        if self.state.entries and self.state.entries[self.state.index].get("action"):
            item = self.state.entries[self.state.index]
            if item.get("enabled") and self.on_action:
                self.on_action()
            return
        self.state.toggle()
        self.render(focus=True)

    def read(self, direction):
        self.interacted()
        key = self.state.selected
        if key not in self.rows:
            return
        if self.state.entries[self.state.index].get("action"):
            return
        if key not in self.state.expanded:
            self.toggle()
            return t("已展开")
        item = self.state.entries[self.state.index]
        adjustment = self.rows[key]["scroll"].get_vadjustment()
        value, maximum = adjustment.get_value(), max(0, adjustment.get_upper() - adjustment.get_page_size())
        part = self.state.parts.get(key, 0)
        if maximum <= 1 and self.state.part_count(item) == 1:
            return t("已全部显示")
        if direction > 0 and value >= maximum - 1 and part + 1 < self.state.part_count(item):
            self.state.parts[key], self.state.offsets[key] = part + 1, 0
            self.render()
        elif direction < 0 and value <= 1 and part > 0:
            self.state.parts[key], self.state.offsets[key] = part - 1, 1e12
            self.render()
        else:
            adjustment.set_value(max(0, min(maximum, value + direction * max(20, adjustment.get_page_size() - 12))))
            self.state.offsets[key] = adjustment.get_value()
            if abs(adjustment.get_value() - value) < 1:
                return t("已到开头") if direction < 0 else t("已到末尾")
        return t("上翻") if direction < 0 else t("下翻")
