"""Prove a loading frame is painted before importing the main app, then hand off."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from contextlib import redirect_stderr
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
from reference_device_smoke import startup_page_visible, has_page_pixels, logo_pixels
from app_info import startup_image
temporary = tempfile.TemporaryDirectory()
for kind in ("CONFIG", "DATA", "CACHE"):
    os.environ[f"XDG_{kind}_HOME"] = str(Path(temporary.name) / kind)
os.environ.update(LC_ALL="C.UTF-8", LANGUAGE="en", KIMI_REMOTE_DEVICE="1")
marker = Path(temporary.name) / "client-started"
os.environ["KIMI_REMOTE_START_MARKER"] = str(marker)
from startup import StartupWindow, Gtk, Gdk, create_client
assert marker.is_file() and marker.stat().st_mode & 0o777 == 0o600
assert "main" not in sys.modules and "controller" not in sys.modules
assert "KIMI_REMOTE_START_MARKER" not in os.environ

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
    frame = logo_pixels(startup_image("dark", "en"))
    assert pixels == frame, "The logo and localized status must match the first frame"
    pixbuf.savev(str(output / "native-loading.png"), "png", [], [])
    observed.append("loading frame before imports")
    client = create_client(**options)
    assert not client.get_mapped(), "An empty client window covered the loading image"
    assert "folded_view" not in sys.modules and "pinyin_input" not in sys.modules
    return client


def check_handoff(window, expected_page):
    log = Path(temporary.name) / "startup.log"
    with log.open("w") as stream, redirect_stderr(stream):
        deadline = time.monotonic() + 10
        while not window.closed and time.monotonic() < deadline:
            pump()
    assert window.closed and not window.client.destroyed
    assert window.client.page == expected_page
    pixels = Gdk.pixbuf_get_from_window(window.client.get_window(), 0, 0, 320, 170)
    assert pixels.get_n_channels() == 3 and pixels.get_rowstride() == 960
    ppm = b"P6\n320 170\n255\n" + pixels.get_pixels()
    with patch("reference_device_smoke.subprocess.check_output", return_value=ppm):
        assert has_page_pixels({}, "demo", home=True), "Expected a painted 320×170 page"
        assert startup_page_visible({}, "demo", log) == (expected_page == "devices")
        assert startup_page_visible({}, "connection", log) == (expected_page == "login")
    if expected_page == "message":
        assert "stage=notice_painted " in log.read_text()


splash = StartupWindow(demo=True, client_factory=factory)
try:
    check_handoff(splash, "devices")
    assert observed
    assert len([window for window in Gtk.Window.list_toplevels() if window.get_visible()]) == 1
    splash.close()
    assert not splash.client.controller.thread.is_alive()
    signed_out = StartupWindow()
    try:
        check_handoff(signed_out, "login")
    finally:
        signed_out.close()

    from preferences import Preferences
    for theme in ("light", "dark"):
        Preferences().save("en", theme)
        captures = []
        def after_panel(**options):
            pix = Gdk.pixbuf_get_from_window(transition.get_window(), 0, 0, 320, 170)
            captures.append(pix.get_pixels())
            pix.savev(str(output / f"native-panel-handoff-{theme}.png"), "png", [], [])
            return create_client(**options)
        transition = StartupWindow(demo=True, client_factory=after_panel, panel_painted=True)
        try:
            check_handoff(transition, "devices")
            assert captures == [bytes(320 * 170 * 3)], "GTK replayed the framebuffer logo"
        finally:
            transition.close()

    from controller import Controller
    from main import ClientWindow

    class OfflineClient:
        async def start(self):
            raise OSError("synthetic offline startup")

        async def close(self):
            pass

    def offline_factory(**options):
        return ClientWindow(controller=Controller(client_factory=OfflineClient), **options)

    offline = StartupWindow(client_factory=offline_factory)
    try:
        check_handoff(offline, "message")
    finally:
        offline.close()
    # Startup failures must remain visible and allow the usual long-ESC exit.
    def failing_factory(**options):
        raise RuntimeError("synthetic private detail must not appear")
    failed = StartupWindow(client_factory=failing_factory, panel_painted=True)
    pump(.3)
    assert failed.label.get_text().startswith("Startup failed")
    assert "private" not in failed.label.get_text()
    rendered = Gdk.pixbuf_get_from_window(failed.get_window(), 0, 0, 320, 170)
    assert any(rendered.get_pixels()), "Startup errors must remain visible against black"
    subprocess.run(["xdotool", "search", "--name", "KimiRC", "windowfocus"], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(["xdotool", "keydown", "Escape"], check=True)
    pump(.85)
    subprocess.run(["xdotool", "keyup", "Escape"], check=True)
    assert failed.closed
    print("PASS: Initial logo, black panel handoff in both themes, devices/login/error pages, visible failure and long ESC")
finally:
    splash.close()
    for window in Gtk.Window.list_toplevels():
        window.destroy()
    temporary.cleanup()
