import ctypes
import ctypes.util
import os
import tempfile
import unittest
from pathlib import Path


class XkbNames(ctypes.Structure):
    _fields_ = [
        ("rules", ctypes.c_char_p),
        ("model", ctypes.c_char_p),
        ("layout", ctypes.c_char_p),
        ("variant", ctypes.c_char_p),
        ("options", ctypes.c_char_p),
    ]


@unittest.skipUnless(ctypes.util.find_library("xkbcommon"), "Requires libxkbcommon")
class CardputerXkbTest(unittest.TestCase):
    def test_private_rules_compile_and_keep_pc_us_symbols(self):
        library = ctypes.CDLL(ctypes.util.find_library("xkbcommon"))
        library.xkb_context_new.argtypes = [ctypes.c_int]
        library.xkb_context_new.restype = ctypes.c_void_p
        library.xkb_context_unref.argtypes = [ctypes.c_void_p]
        library.xkb_keymap_new_from_names.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(XkbNames), ctypes.c_int]
        library.xkb_keymap_new_from_names.restype = ctypes.c_void_p
        library.xkb_keymap_unref.argtypes = [ctypes.c_void_p]
        library.xkb_keymap_key_by_name.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
        library.xkb_keymap_key_by_name.restype = ctypes.c_uint32
        library.xkb_state_new.argtypes = [ctypes.c_void_p]
        library.xkb_state_new.restype = ctypes.c_void_p
        library.xkb_state_unref.argtypes = [ctypes.c_void_p]
        library.xkb_state_key_get_one_sym.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        library.xkb_state_key_get_one_sym.restype = ctypes.c_uint32

        root = Path(__file__).resolve().parents[1] / "xkb"
        with tempfile.TemporaryDirectory() as home:
            old_environment = os.environ.copy()
            for key in ("XKB_CONFIG_ROOT", "XKB_DEFAULT_RULES", "XKB_DEFAULT_MODEL",
                        "XKB_DEFAULT_LAYOUT", "XKB_DEFAULT_VARIANT", "XKB_DEFAULT_OPTIONS"):
                os.environ.pop(key, None)
            os.environ.update({
                "HOME": home,
                "XDG_CONFIG_HOME": str(Path(home) / "config"),
                "XKB_CONFIG_EXTRA_PATH": str(root),
            })
            context = keymap = state = None
            try:
                context = library.xkb_context_new(0)
                self.assertTrue(context)
                names = XkbNames(b"kimi", b"cardputer", b"us", None, None)
                keymap = library.xkb_keymap_new_from_names(context, ctypes.byref(names), 0)
                self.assertTrue(keymap)
                self.assertEqual(library.xkb_keymap_key_by_name(keymap, b"I093"), 93)
                self.assertEqual(library.xkb_keymap_key_by_name(keymap, b"AB11"), 97)
                state = library.xkb_state_new(keymap)
                self.assertTrue(state)
                self.assertEqual(library.xkb_state_key_get_one_sym(state, 93), ord(">"))
                self.assertEqual(library.xkb_state_key_get_one_sym(state, 97), ord("|"))
                self.assertEqual(library.xkb_state_key_get_one_sym(state, 51), ord("\\"))
                self.assertEqual(library.xkb_state_key_get_one_sym(state, 24), ord("q"))
                self.assertEqual(library.xkb_state_key_get_one_sym(state, 10), ord("1"))
            finally:
                if state:
                    library.xkb_state_unref(state)
                if keymap:
                    library.xkb_keymap_unref(keymap)
                if context:
                    library.xkb_context_unref(context)
                os.environ.clear()
                os.environ.update(old_environment)


if __name__ == "__main__":
    unittest.main()
