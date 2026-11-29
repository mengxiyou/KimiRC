import importlib.util
import ctypes
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(os.name == "posix" and shutil.which("dpkg-deb"), "Requires Linux dpkg-deb")
class DevicePackageTest(unittest.TestCase):
    def test_actual_package_contents_and_permissions(self):
        path = Path(__file__).resolve().parents[1] / "scripts/package.py"
        spec = importlib.util.spec_from_file_location("device_package", path)
        package = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(package)
        with tempfile.TemporaryDirectory() as directory:
            result = package.build_package(directory)
            root = path.parents[1]
            manifest = json.loads((root / "app-builder.json").read_text())
            development_path = root / "development.json"
            development = json.loads(development_path.read_text()) if development_path.exists() else {}
            if development:
                self.assertTrue(any(row["public_version"] == manifest["version"] for row in development["release_mappings"]))
            self.assertEqual(subprocess.check_output(["dpkg-deb", "-f", str(result), "Version"], text=True).strip(), manifest["version"] + "-1")
            self.assertEqual(subprocess.check_output(["dpkg-deb", "-f", str(result), "Maintainer"], text=True).strip(), "mengxiyou <gzp16@163.com>")
            architecture = subprocess.check_output(["dpkg-deb", "-f", str(result), "Architecture"], text=True).strip()
            self.assertEqual(architecture, "arm64")
            depends = subprocess.check_output(["dpkg-deb", "-f", str(result), "Depends"], text=True)
            self.assertNotIn("webkit", depends.lower())
            self.assertIn("python3-aiohttp", depends)
            self.assertIn("swaybg", depends.split(", "))
            self.assertIn("alsa-utils", depends.split(", "))
            self.assertIn("libpulse0", depends.split(", "))
            self.assertIn("python3-cryptography", depends.split(", "))
            self.assertIs(manifest["store"]["permissions"]["microphone"], True)
            archive_bytes = subprocess.check_output(["dpkg-deb", "--fsys-tarfile", str(result)])
            with tarfile.open(fileobj=io.BytesIO(archive_bytes)) as archive:
                names = set()
                for item in archive:
                    name = item.name.removeprefix("./").rstrip("/")
                    names.add(name)
                    self.assertEqual((item.uid, item.gid), (0, 0))
                    expected = 0o755 if item.isdir() or name in (
                        "usr/bin/kimi-remote", "usr/share/kimi-remote/compositor/autostart") else 0o644
                    self.assertEqual(item.mode, expected, name)
                    self.assertFalse(item.issym() or item.islnk())
                    self.assertFalse("__pycache__" in name or name.endswith("connection.json"))
                    self.assertNotIn("/adapter/", name)
                    self.assertFalse(name.endswith(".html"))
                    self.assertNotIn("development.json", name)
                    self.assertNotIn("/docs/", name)
                    if development and item.isfile() and name.endswith((".py", ".json", ".md", ".desktop")):
                        self.assertNotIn(development["internal_version"].encode(), archive.extractfile(item).read(), name)
                self.assertTrue({"usr/bin/kimi-remote", "usr/share/kimi-remote/src/main.py",
                                 "usr/share/kimi-remote/src/appearance.py", "usr/share/kimi-remote/src/preferences.py",
                                 "usr/share/kimi-remote/src/i18n.py", "usr/share/kimi-remote/src/en.json",
                                 "usr/share/kimi-remote/src/folding.py", "usr/share/kimi-remote/src/folded_view.py",
                                 "usr/share/kimi-remote/src/session_options.py",
                                 "usr/share/kimi-remote/src/deepseek_voice.py",
                                 "usr/share/kimi-remote/src/phone_pairing.py",
                                 "usr/share/kimi-remote/src/voice_audio.py",
                                 "usr/share/kimi-remote/src/pulse_pcm.py",
                                 "usr/share/kimi-remote/src/voice_ui.py",
                                 "usr/share/kimi-remote/src/timeline.py",
                                 "usr/share/kimi-remote/src/startup.py",
                                 "usr/share/kimi-remote/src/client_preload.py",
                                 "usr/share/kimi-remote/src/app_info.py",
                                 "usr/share/kimi-remote/src/device_launcher.py",
                                 "usr/share/kimi-remote/src/display_startup.py",
                                 "usr/share/kimi-remote/src/startup_trace.py",
                                 "usr/share/kimi-remote/compositor/autostart",
                                 "usr/share/kimi-remote/compositor/environment",
                                 "usr/share/kimi-remote/compositor/rc.xml",
                                 "usr/share/kimi-remote/compositor/session",
                                 "usr/share/kimi-remote/xkb/keycodes/kimi",
                                 "usr/share/kimi-remote/xkb/rules/kimi",
                                 "usr/share/kimi-remote/xkb/symbols/kimi",
                                 "usr/share/APPLaunch/applications/kimi-remote.desktop",
                                 "usr/share/kimi-remote/desktop/kimi-remote.desktop"} <= names)
                for theme in ("dark", "light"):
                    for language in ("en", "zh"):
                        base = f"usr/share/kimi-remote/assets/startup-{theme}-{language}"
                        self.assertIn(base + ".png", names)
                        raw = archive.extractfile("./" + base + ".rgb565").read()
                        self.assertEqual(len(raw), 320 * 170 * 2)
                        self.assertGreater(len(set(raw)), 8)
                desktop = archive.extractfile("./usr/share/APPLaunch/applications/kimi-remote.desktop").read()
                self.assertIn(b"Exec=/usr/bin/kimi-remote --from-launcher\n", desktop)
                script = archive.extractfile("./usr/bin/kimi-remote").read().decode()
                self.assertIn("/usr/share/kimi-remote/src/device_launcher.py", script)
                self.assertNotIn("sudo", script)
                library = archive.extractfile("./usr/share/kimi-remote/lib/libkimi-seat.so").read()
                self.assertEqual(library[:4], b"\x7fELF")
                self.assertEqual(int.from_bytes(library[18:20], "little"), 183, "Input adapter must be ARM64")
                # Decode the packaged theme with the real native Xcursor loader;
                # byte-layout assertions alone would not prove it can be used.
                class Cursor(ctypes.Structure):
                    _fields_ = [(field, ctypes.c_uint32) for field in ("version", "size", "width", "height", "xhot", "yhot", "delay")] + [("pixels", ctypes.POINTER(ctypes.c_uint32))]
                loader = ctypes.CDLL("libXcursor.so.1")
                loader.XcursorFilenameLoadImage.argtypes = [ctypes.c_char_p, ctypes.c_int]
                loader.XcursorFilenameLoadImage.restype = ctypes.POINTER(Cursor)
                loader.XcursorImageDestroy.argtypes = [ctypes.POINTER(Cursor)]
                for name in ("default", "left_ptr", "left_ptr_watch", "text", "watch"):
                    data = archive.extractfile("./usr/share/kimi-remote/cursors/kimi-remote-hidden/cursors/" + name).read()
                    cursor_path = Path(directory) / name
                    cursor_path.write_bytes(data)
                    cursor = loader.XcursorFilenameLoadImage(os.fsencode(cursor_path), 16)
                    self.assertTrue(cursor, name)
                    try:
                        self.assertEqual((cursor.contents.width, cursor.contents.height), (16, 16))
                        self.assertFalse(any(cursor.contents.pixels[i] for i in range(256)))
                    finally:
                        loader.XcursorImageDestroy(cursor)


if __name__ == "__main__":
    unittest.main()
