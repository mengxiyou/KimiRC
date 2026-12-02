"""检查实际发布路径中的 ARM64 程序、依赖、权限、文档和启动器入口。"""
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == "posix" and shutil.which("dpkg-deb"), "Requires Linux dpkg-deb")
class DevicePackageTest(unittest.TestCase):
    def test_actual_package_contents_and_permissions(self):
        spec = importlib.util.spec_from_file_location("device_package", ROOT / "scripts/package.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            result = module.build_package(directory)
            manifest = json.loads((ROOT / "app-builder.json").read_text())
            def field(key):
                return subprocess.check_output(["dpkg-deb", "-f", result, key], text=True).strip()
            self.assertEqual(field("Version"), manifest["version"] + "-1")
            self.assertEqual(field("Architecture"), "arm64")
            self.assertEqual(field("Maintainer"), "mengxiyou <gzp16@163.com>")
            self.assertTrue(manifest["store"]["permissions"]["microphone"])
            self.assertLess(result.stat().st_size, 16 * 1024 * 1024)
            self.assertTrue({"ca-certificates", "alsa-utils", "libpulse0", "fonts-noto-cjk"} <= set(field("Depends").split(", ")))
            for name in ("python", "gtk", "labwc", "swaybg", "webkit"):
                self.assertNotIn(name, field("Depends").lower())
            with tarfile.open(fileobj=io.BytesIO(subprocess.check_output(["dpkg-deb", "--fsys-tarfile", result]))) as archive:
                files = {}
                for item in archive:
                    name = item.name.removeprefix("./")
                    self.assertEqual((item.uid, item.gid), (0, 0))
                    self.assertFalse(item.issym() or item.islnk())
                    self.assertEqual(item.mode, 0o755 if item.isdir() or name == "usr/bin/kimi-remote" else 0o644, name)
                    if item.isfile():
                        files[name] = archive.extractfile(item).read()
                self.assertEqual(set(files), {
                    "usr/bin/kimi-remote", "usr/share/kimi-remote/assets/app-icon.png",
                    "usr/share/APPLaunch/share/images/kimi-remote.png",
                    "usr/share/APPLaunch/applications/kimi-remote.desktop", "usr/share/kimi-remote/desktop/kimi-remote.desktop",
                    "usr/share/doc/kimi-remote/LICENSE", "usr/share/doc/kimi-remote/copyright", "usr/share/doc/kimi-remote/README.md"})
                binary = files["usr/bin/kimi-remote"]
                self.assertEqual(binary[:6], b"\x7fELF\x02\x01")
                self.assertEqual(int.from_bytes(binary[18:20], "little"), 183)
                self.assertIn(b"Exec=/usr/bin/kimi-remote --from-launcher\n", files["usr/share/APPLaunch/applications/kimi-remote.desktop"])
                self.assertIn(b"Exec=/usr/bin/kimi-remote --desktop\n", files["usr/share/kimi-remote/desktop/kimi-remote.desktop"])
                self.assertIn(b"SIL OPEN FONT LICENSE", files["usr/share/doc/kimi-remote/copyright"].upper())
                self.assertIn(b"rustls", files["usr/share/doc/kimi-remote/copyright"])
