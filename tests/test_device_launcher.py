import importlib.util
import os
import unittest
from pathlib import Path
from unittest.mock import patch


@unittest.skipUnless(os.name == "posix", "Device launcher uses Linux file locking")
class DeviceDisplayTest(unittest.TestCase):
    def test_own_screen_does_not_inherit_remote_desktop(self):
        path = Path(__file__).resolve().parents[1] / "src/device_launcher.py"
        spec = importlib.util.spec_from_file_location("device_launcher", path)
        module = importlib.util.module_from_spec(spec)
        import sys
        sys.path.insert(0, str(path.parent))
        spec.loader.exec_module(module)
        source = {"DISPLAY": ":1", "WAYLAND_DISPLAY": "wayland-1", "WAYLAND_SOCKET": "5", "HOME": "/home/demo",
                  "XCURSOR_THEME": "Adwaita", "XCURSOR_PATH": "/usr/share/icons",
                  "XKB_CONFIG_ROOT": "/tmp/xkb", "XKB_DEFAULT_VARIANT": "intl",
                  "XKB_DEFAULT_OPTIONS": "compose:ralt"}
        environment = module.compositor_environment(source, "/dev/dri/card1", "/run/user/1000", 1000, "seat1")
        self.assertFalse(set(("DISPLAY", "WAYLAND_DISPLAY", "WAYLAND_SOCKET")) & environment.keys())
        self.assertFalse(set(("XKB_CONFIG_ROOT", "XKB_DEFAULT_VARIANT", "XKB_DEFAULT_OPTIONS")) & environment.keys())
        self.assertEqual(environment["WLR_DRM_DEVICES"], "/dev/dri/card1")
        self.assertEqual(environment["HOME"], "/home/demo")
        self.assertEqual(source["WAYLAND_DISPLAY"], "wayland-1")
        self.assertEqual(environment["KIMI_REMOTE_INPUT_SEAT"], "seat1")
        self.assertEqual(environment["XCURSOR_THEME"], "kimi-remote-hidden")
        self.assertEqual(environment["XCURSOR_PATH"], str(module.ROOT / "cursors"))
        self.assertEqual(environment["XKB_CONFIG_EXTRA_PATH"], str(module.ROOT / "xkb"))
        self.assertEqual(environment["XKB_DEFAULT_RULES"], "kimi")
        self.assertEqual(environment["XKB_DEFAULT_MODEL"], "cardputer")
        self.assertEqual(environment["XKB_DEFAULT_LAYOUT"], "us")
        self.assertEqual(source["XCURSOR_THEME"], "Adwaita")
        self.assertTrue(environment["LD_PRELOAD"].endswith("lib/libkimi-seat.so"))
        with patch.object(module.Path, "exists", return_value=True), patch.object(module.os, "access", return_value=True):
            with patch.object(module.subprocess, "check_output", return_value="ID_INPUT=1\nID_SEAT=seat1\n"):
                self.assertEqual(module.internal_input_seat(), "seat1")
            with patch.object(module.subprocess, "check_output", return_value="ID_INPUT=1\n"):
                self.assertEqual(module.internal_input_seat(), "seat0")


if __name__ == "__main__":
    unittest.main()
