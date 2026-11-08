"""Prove a loading frame is painted before importing the main app, then hand off."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
temporary = tempfile.TemporaryDirectory()
for kind in ("CONFIG", "DATA", "CACHE"):
    os.environ[f"XDG_{kind}_HOME"] = str(Path(temporary.name) / kind)
os.environ.update(LC_ALL="C.UTF-8", LANGUAGE="en")
from startup import StartupWindow, Gtk, Gdk, create_client

output = ROOT / "build/smoke"
output.mkdir(parents=True, exist_ok=True)
observed = []


def pump(seconds=.1):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        time.sleep(.005)


def factory(**options):
    assert "main" not in sys.modules and "controller" not in sys.modules
    assert splash.started and splash.get_mapped()
    pixbuf = Gdk.pixbuf_get_from_window(splash.get_window(), 0, 0, 320, 170)
    pixels = pixbuf.get_pixels()
    assert sum(value > 160 for value in pixels) > 100, "Loading text was not painted"
    pixbuf.savev(str(output / "native-loading.png"), "png", [], [])
    observed.append("loading frame before imports")
    return create_client(**options)


splash = StartupWindow(demo=True, client_factory=factory)
try:
    deadline = time.monotonic() + 10
    while not splash.closed and time.monotonic() < deadline:
        pump()
    assert observed and splash.closed, "Loading did not hand off to the home page"
    assert splash.client.page == "devices" and not splash.client.destroyed
    assert len([window for window in Gtk.Window.list_toplevels() if window.get_visible()]) == 1
    splash.close()
    assert not splash.client.controller.thread.is_alive()
    # Startup failures must remain visible and allow the usual long-ESC exit.
    def failing_factory(**options):
        raise RuntimeError("synthetic private detail must not appear")
    failed = StartupWindow(client_factory=failing_factory)
    pump(.3)
    assert failed.label.get_text().startswith("Startup failed")
    assert "private" not in failed.label.get_text()
    subprocess.run(["xdotool", "search", "--name", "KimiRC", "windowfocus"], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["xdotool", "keydown", "Escape"], check=True)
    pump(.85)
    subprocess.run(["xdotool", "keyup", "Escape"], check=True)
    assert failed.closed
    print("PASS: Loading painted before client imports, home handoff, cleanup, visible startup failure and long ESC")
finally:
    splash.close()
    for window in Gtk.Window.list_toplevels():
        window.destroy()
    temporary.cleanup()
