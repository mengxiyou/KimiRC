"""Prepare the final client while the Launcher hands over the internal display."""
import os
from pathlib import Path

from startup_trace import client_started, mark


def parse_options():
    import argparse
    parser = argparse.ArgumentParser(description="Run the native KimiRC client")
    parser.add_argument("--demo", action="store_true", help="Offline synthetic data; no account or network")
    parser.add_argument("--fullscreen", action="store_true")
    return parser.parse_args()


def prepare_imports():
    mark("preload_start")
    try:
        # Gtk/Gdk's Python overrides initialize the default display on import.
        # Their shared library and these display-independent bindings do not.
        import ctypes
        from gi.repository import GLib, GObject, Gio
        ctypes.CDLL("libgtk-3.so.0")
        mark("backend_import_start")
        from controller import Controller
        mark("backend_import_ready")
    except Exception:
        # The visible startup window handles unavailable dependencies normally.
        mark("preload_failed")
        return None
    mark("preload_ready")
    return Controller


def accept_display(directory):
    with (directory / "display").open("rb", buffering=0) as stream:
        line = stream.readline(108)
    name = os.fsdecode(line.removesuffix(b"\n"))
    if not line.endswith(b"\n") or not name or "/" in name or name in (".", "..") or "\0" in name:
        raise RuntimeError("Invalid compositor display name")
    socket = Path(os.environ["XDG_RUNTIME_DIR"]) / name
    if not socket.is_socket() or socket.stat().st_uid != os.getuid():
        raise RuntimeError("Compositor display socket unavailable")
    backdrop = (directory / "backdrop").open("wb", buffering=0)
    os.environ["WAYLAND_DISPLAY"] = name
    return backdrop


def main():
    from contextlib import ExitStack
    from functools import partial
    options = parse_options()
    directory = Path(os.environ.pop("KIMI_REMOTE_HANDOFF"))
    controller_type = prepare_imports()
    with ExitStack() as cleanup:
        backdrop = cleanup.enter_context(accept_display(directory))
        client_started()
        # The framebuffer already shows Loading and this session owns the
        # display. The one network worker can now run alongside GTK startup.
        controller = None
        failed = False
        if controller_type:
            from i18n import set_language
            from preferences import Preferences
            set_language(Preferences().resolved_language)
            try:
                controller = controller_type(demo=options.demo)
            except Exception:
                failed = True
            else:
                cleanup.callback(controller.close)
        from startup import create_client, run_window

        def failed_factory(**_options):
            raise RuntimeError("Client initialization failed")

        factory = failed_factory if failed else partial(create_client, controller=controller)
        run_window(options, client_factory=factory, backdrop=backdrop, panel_painted=True)


if __name__ == "__main__":
    main()
