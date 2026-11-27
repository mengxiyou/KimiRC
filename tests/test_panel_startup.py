import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import panel_startup


class PanelStartupTest(unittest.TestCase):
    def test_fallback_readahead_finds_client_libraries_with_supervisor_site_disabled(self):
        env = {**os.environ, "PYTHONPATH": str(Path(panel_startup.__file__).parent)}
        probe = "from panel_startup import client_runtime_files; print(*sorted(client_runtime_files()), sep='\\n')"
        def files(flags):
            return subprocess.check_output([sys.executable, *flags, "-c", probe], env=env, text=True).splitlines()
        regular = files([])
        self.assertTrue(any("/gi/_gi." in path for path in regular))
        self.assertEqual(files(["-S"]), regular)

    def test_framebuffer_must_belong_to_the_same_card(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            panel = root / "spi-device"
            panel.mkdir()
            drm = root / "drm/card1"
            drm.mkdir(parents=True)
            (drm / "device").symlink_to(panel)
            fb = root / "graphics/fb0"
            fb.mkdir(parents=True)
            (fb / "device").symlink_to(root / "other-display")
            (fb / "stride").write_text("640")
            (fb / "dev").write_text("29:0")
            self.assertIsNone(panel_startup.framebuffer_node(drm, root))
            (fb / "device").unlink()
            (fb / "device").symlink_to(panel)
            self.assertEqual(panel_startup.framebuffer_node(drm, root), (Path("/dev/fb0"), os.makedev(29, 0)))

    def test_only_write_complete_frame_with_matching_geometry_and_colour_layout(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "startup.png"
            raw = image.with_suffix(".rgb565")
            raw.write_bytes(b"\x12\x34" * (320 * 170))
            node = Path("/dev/null")
            fmt = [320, 170, 320, 170, 0, 0, 16, 0, 11, 5, 0, 5, 6, 0, 0, 5, 0, 0, 0, 0]
            def query(fd, request, buf):
                self.assertEqual(request, 0x4600)
                struct.pack_into("=20I", buf, 0, *fmt)
            with patch.object(panel_startup, "framebuffer_node", return_value=(node, node.stat().st_rdev)), \
                    patch.object(panel_startup.fcntl, "ioctl", side_effect=query), \
                    patch.object(panel_startup.os, "pwrite", return_value=320 * 170 * 2) as write:
                self.assertTrue(panel_startup.paint_launcher_frame(node, image))
                self.assertEqual(write.call_args.args[1:], (raw.read_bytes(), 0))
                write.reset_mock()
                with patch.object(panel_startup.os, "pread", return_value=b"another frame"):
                    self.assertFalse(panel_startup.paint_launcher_frame(node, image, clear=True))
                write.assert_not_called()
                with patch.object(panel_startup.os, "pread", return_value=raw.read_bytes()):
                    self.assertTrue(panel_startup.paint_launcher_frame(node, image, clear=True))
                self.assertEqual(write.call_args.args[1:], (bytes(320 * 170 * 2), 0))
                write.reset_mock()
                fmt[8] = 0
                self.assertFalse(panel_startup.paint_launcher_frame(node, image))
                fmt[8], fmt[4] = 11, 4
                self.assertFalse(panel_startup.paint_launcher_frame(node, image))
                fmt[4] = 0
                raw.write_bytes(b"short")
                self.assertFalse(panel_startup.paint_launcher_frame(node, image))
                write.assert_not_called()
