#!/usr/bin/env python3
"""Paint a small loading window before importing the network client and IME."""
import os
import signal

from startup_trace import client_started, mark
if __name__ == "__main__" or "KIMI_REMOTE_START_MARKER" in os.environ:
    client_started()

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk

from app_info import startup_image
from preferences import Preferences
from i18n import set_language, t
mark("gtk_ready")


def create_client(controller=None, **options):
    from controller import Controller
    if controller is None:
        controller = Controller(demo=options["demo"])
    try:
        from main import ClientWindow
        return ClientWindow(controller=controller, **options)
    except BaseException:
        controller.close()
        raise


def release_backdrop():
    # The session shell execs this client, so its swaybg is our direct child.
    value = os.environ.pop("KIMI_REMOTE_BACKDROP_PID", None)
    if value is None:
        return
    try:
        pid = int(value)
        if pid > 1 and os.waitpid(pid, os.WNOHANG)[0] == 0:
            os.kill(pid, signal.SIGTERM)
            GLib.child_watch_add(GLib.PRIORITY_DEFAULT, pid, lambda *_: None)
    except (ValueError, OverflowError, ChildProcessError, ProcessLookupError):
        pass


class StartupWindow(Gtk.Window):
    def __init__(self, demo=False, fullscreen=False, client_factory=create_client, backdrop=None, panel_painted=False):
        super().__init__(title="KimiRC")
        self.client = None
        self.closed = False
        self.start_timer = self.escape_timer = self.handoff_timer = None
        self.started = False
        self.options = dict(demo=demo, fullscreen=fullscreen, wait_for_page=True)
        self.client_factory = client_factory
        self.backdrop = backdrop
        self.panel_painted = panel_painted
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
        bg, fg = ("#25282c", "#e8eaed") if preferences.theme == "dark" else ("#ffffff", "#202124")
        if panel_painted:
            bg, fg = "#000000", "#ffffff"
        self.css = Gtk.CssProvider()
        self.css.load_from_data((
            "#kimi-startup { background: %s; }"
            "#kimi-startup label { background: %s; color: %s; font-family: monospace; font-size: 14px; }" % (bg, bg, fg)
        ).encode())
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), self.css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.overlay = Gtk.Overlay()
        if not panel_painted:
            self.overlay.add(Gtk.Image.new_from_file(str(startup_image(preferences.theme, preferences.resolved_language))))
        self.add(self.overlay)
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
            if self.panel_painted:
                mark("handoff_painted")
                self.start_timer = GLib.idle_add(self.start_client)
            else:
                mark("loading_painted")
                # Allow the initial logo to reach the compositor before imports.
                self.start_timer = GLib.timeout_add(40, self.start_client)
        return False

    def start_client(self):
        self.start_timer = None
        try:
            mark("client_import")
            self.client = self.client_factory(**self.options)
            mark("client_created")
        except Exception:
            mark("client_failed")
            # No raw exception strings: import/storage failures may contain
            # private paths. Keep a visible, dismissible failure screen.
            self.label = Gtk.Label(label=t("启动失败\n请重新安装，长按 ESC 退出"))
            self.label.set_margin_top(100)
            self.label.set_yalign(.1)
            self.label.set_justify(Gtk.Justification.CENTER)
            self.overlay.add_overlay(self.label)
            self.label.show()
            return False
        self.client.connect_after("draw", self.client_drawn)
        return False

    def client_drawn(self, *_):
        if not self.closed and self.client.page != "loading" and self.handoff_timer is None:
            self.handoff_timer = GLib.idle_add(self.handoff, self.client.page)
        return False

    def handoff(self, drawn_page):
        self.handoff_timer = None
        if self.client.destroyed:
            return False
        if self.client.page != drawn_page:
            self.client.queue_draw()
            return False
        stage = {"devices": "devices_painted", "login": "login_painted", "message": "notice_painted"}.get(drawn_page)
        if stage:
            mark(stage)
        self.client.present()
        self.destroy()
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
        if self.backdrop is None:
            release_backdrop()
        else:
            self.backdrop.close()
        self.cancel_escape()
        for name in ("start_timer", "handoff_timer"):
            timer = getattr(self, name)
            if timer is not None:
                GLib.source_remove(timer)
                setattr(self, name, None)
        Gtk.StyleContext.remove_provider_for_screen(Gdk.Screen.get_default(), self.css)
        if self.client is None and Gtk.main_level():
            Gtk.main_quit()


def run_window(options, **kwargs):
    os.umask(0o077)
    window = StartupWindow(demo=options.demo, fullscreen=options.fullscreen, **kwargs)
    for sig in (signal.SIGTERM, signal.SIGINT):
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, window.close)
    try:
        Gtk.main()
    finally:
        window.close()


if __name__ == "__main__":
    from client_preload import parse_options
    run_window(parse_options())
