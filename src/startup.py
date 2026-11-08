#!/usr/bin/env python3
"""Paint a small loading window before importing the network client and IME."""
import argparse
import os
import signal

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk

from preferences import Preferences
from i18n import set_language, t


def create_client(**options):
    # Importing aiohttp and the rest of the app happens after the first paint.
    from main import ClientWindow
    return ClientWindow(**options)


class StartupWindow(Gtk.Window):
    def __init__(self, demo=False, fullscreen=False, client_factory=create_client):
        super().__init__(title="KimiRC")
        self.client = None
        self.closed = False
        self.start_timer = self.escape_timer = self.handoff_timer = None
        self.started = False
        self.options = dict(demo=demo, fullscreen=fullscreen)
        self.client_factory = client_factory
        self.set_name("kimi-startup")
        self.set_default_size(320, 170)
        self.set_resizable(False)
        self.set_keep_above(True)
        if os.environ.get("KIMI_REMOTE_DEVICE") == "1":
            self.set_decorated(False)
            self.connect("realize", lambda widget: widget.get_window().set_cursor(
                Gdk.Cursor.new_for_display(widget.get_display(), Gdk.CursorType.BLANK_CURSOR)))
        preferences = Preferences()
        set_language(preferences.resolved_language)
        bg, fg, brand = ("#25282c", "#e8eaed", "#fdd663") if preferences.theme == "dark" else ("#ffffff", "#202124", "#875600")
        self.css = Gtk.CssProvider()
        self.css.load_from_data((
            "#kimi-startup, #kimi-startup * { background: %s; color: %s; font-family: monospace; font-size: 14px; }"
            "#kimi-startup #startup-brand { color: %s; font-weight: bold; font-size: 18px; }" % (bg, fg, brand)
        ).encode())
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), self.css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        column.set_valign(Gtk.Align.CENTER)
        column.set_halign(Gtk.Align.CENTER)
        brand_label = Gtk.Label(label="KimiRC")
        brand_label.set_name("startup-brand")
        column.pack_start(brand_label, False, False, 0)
        self.label = Gtk.Label(label=t("加载中…"))
        column.pack_start(self.label, False, False, 0)
        self.add(column)
        self.connect_after("draw", self.first_draw)
        self.connect("key-press-event", self.key_press)
        self.connect("key-release-event", self.cancel_escape)
        self.connect("focus-out-event", self.cancel_escape)
        self.connect("destroy", self.on_destroy)
        if fullscreen:
            self.fullscreen()
        self.show_all()

    def first_draw(self, *_):
        if not self.started:
            self.started = True
            # Allow the initial frame to reach the compositor before imports.
            self.start_timer = GLib.timeout_add(40, self.start_client)
        return False

    def start_client(self):
        self.start_timer = None
        try:
            self.client = self.client_factory(**self.options)
        except Exception:
            # No raw exception strings: import/storage failures may contain
            # private paths. Keep a visible, dismissible failure screen.
            self.label.set_text(t("启动失败\n请重新安装，长按 ESC 退出"))
            return False
        self.client.connect_after("draw", self.client_drawn)
        return False

    def client_drawn(self, *_):
        if not self.closed and self.client.page != "loading" and self.handoff_timer is None:
            self.handoff_timer = GLib.idle_add(self.handoff)
        return False

    def handoff(self):
        self.handoff_timer = None
        self.destroy()
        if self.client and not self.client.destroyed:
            self.client.present()
        return False

    def key_press(self, _, event):
        if event.keyval == Gdk.KEY_Escape and self.escape_timer is None:
            self.escape_timer = GLib.timeout_add(700, self.close)
        return True

    def cancel_escape(self, *_):
        if self.escape_timer is not None:
            GLib.source_remove(self.escape_timer)
            self.escape_timer = None
        return False

    def close(self):
        self.cancel_escape()
        if self.client and not self.client.destroyed:
            self.client.destroy()
        if not self.closed:
            self.destroy()
        return False

    def on_destroy(self, *_):
        self.closed = True
        self.cancel_escape()
        for name in ("start_timer", "handoff_timer"):
            timer = getattr(self, name)
            if timer is not None:
                GLib.source_remove(timer)
                setattr(self, name, None)
        Gtk.StyleContext.remove_provider_for_screen(Gdk.Screen.get_default(), self.css)
        if self.client is None and Gtk.main_level():
            Gtk.main_quit()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Offline synthetic data; no account or network")
    parser.add_argument("--fullscreen", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    window = StartupWindow(demo=args.demo, fullscreen=args.fullscreen)
    for sig in (signal.SIGTERM, signal.SIGINT):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, window.close)
    try:
        Gtk.main()
    finally:
        window.close()


if __name__ == "__main__":
    main()
