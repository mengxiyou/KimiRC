"""Build an app-local transparent Xcursor theme, including pre-window cursors."""
import struct

THEME = "kimi-remote-hidden"
# Both X11 names and CSS cursor names are used by wlroots/labwc and GTK.
NAMES = ("default", "left_ptr", "arrow", "top_left_arrow", "left_ptr_watch", "progress", "watch", "wait",
         "text", "xterm", "vertical-text", "pointer", "hand1", "hand2", "crosshair", "cross", "move",
         "fleur", "grab", "grabbing", "openhand", "closedhand", "not-allowed", "no-drop", "dnd-none",
         "copy", "alias", "dnd-copy", "dnd-move", "dnd-link", "help", "question_arrow", "all-scroll",
         "size_ver", "size_hor", "size_bdiag", "size_fdiag", "row-resize", "col-resize",
         "n-resize", "s-resize", "e-resize", "w-resize", "ne-resize", "nw-resize", "se-resize", "sw-resize",
         "ns-resize", "ew-resize", "nesw-resize", "nwse-resize", "top_side", "bottom_side", "left_side",
         "right_side", "top_left_corner", "top_right_corner", "bottom_left_corner", "bottom_right_corner")


def write_theme(directory):
    theme = directory / THEME
    cursors = theme / "cursors"
    cursors.mkdir(parents=True, exist_ok=True)
    (theme / "index.theme").write_text("[Icon Theme]\nName=KimiRC hidden cursor\n", encoding="utf-8")
    # Xcursor file header, one TOC entry, image header, then 16x16 ARGB=0.
    # Format: X11/Xcursor/Xcursor.h. No fallback inheritance or global change.
    cursor = (struct.pack("<4I", 0x72756358, 16, 65536, 1)
              + struct.pack("<3I", 0xfffd0002, 16, 28)
              + struct.pack("<9I", 36, 0xfffd0002, 16, 1, 16, 16, 0, 0, 0)
              + bytes(16 * 16 * 4))
    for name in NAMES:
        (cursors / name).write_bytes(cursor)
