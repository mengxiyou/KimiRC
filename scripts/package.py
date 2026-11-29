#!/usr/bin/env python3
"""Build a root-owned Debian package on a native Linux temporary filesystem."""
import argparse
from array import array
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cursor_theme import write_theme

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from app_info import VERSION, MAINTAINER


def install_startup_images(assets):
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf
    for theme in ("dark", "light"):
        for language in ("en", "zh"):
            name = f"startup-{theme}-{language}.png"
            path = assets / name
            shutil.copyfile(ROOT / "assets" / name, path)
            pix = GdkPixbuf.Pixbuf.new_from_file(str(path))
            channels = pix.get_n_channels()
            if (pix.get_width(), pix.get_height(), pix.get_rowstride()) != (320, 170, 320 * channels):
                raise ValueError(f"Invalid 320×170 startup image: {name}")
            rgb = pix.get_pixels()
            packed = array("H", ((r >> 3) << 11 | (g >> 2) << 5 | b >> 3
                                 for r, g, b in zip(rgb[0::channels], rgb[1::channels], rgb[2::channels])))
            if sys.byteorder != "little":
                packed.byteswap()
            path.with_suffix(".rgb565").write_bytes(packed.tobytes())


def build_package(output, maintainer=MAINTAINER):
    if os.name != "posix" or not shutil.which("dpkg-deb"):
        raise RuntimeError("Run packaging inside Linux/WSL with dpkg-deb")
    manifest = json.loads((ROOT / "app-builder.json").read_text(encoding="utf-8"))
    package, version = manifest["package_name"], manifest["version"]
    if version != VERSION:
        raise ValueError("Manifest and public application version must match")
    if package != "kimi-remote" or manifest["bin_name"] != package:
        raise ValueError("This package layout is specific to kimi-remote")
    if not re.fullmatch(r"\d+\.\d+\.\d+", version) or any(c in maintainer for c in "\r\n"):
        raise ValueError("Invalid version or maintainer")
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    name = f"{package}_{version}-1_arm64.deb"
    with tempfile.TemporaryDirectory(prefix="kimi-remote-deb-", dir="/tmp") as temp:
        temp = Path(temp)
        stage = temp / "root"
        share = stage / "usr/share/kimi-remote"

        def write(path, data, mode=0o644):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data, encoding="utf-8")
            path.chmod(mode)

        for directory in ("src", "compositor", "xkb"):
            shutil.copytree(ROOT / directory, share / directory,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        write_theme(share / "cursors")
        compiler = "gcc" if platform.machine() in ("aarch64", "arm64") else "aarch64-linux-gnu-gcc"
        if not shutil.which(compiler):
            raise RuntimeError(f"Missing ARM64 compiler: {compiler}; run scripts/dev.sh setup")
        library = share / "lib/libkimi-seat.so"
        library.parent.mkdir(parents=True)
        subprocess.run([compiler, "-shared", "-fPIC", "-O2", "-Wall", "-Wextra", "-Werror",
                        "-Wl,-z,relro,-z,now", "-o", str(library), str(ROOT / "native/input_seat.c"), "-ldl"], check=True)
        icon = share / "assets/app-icon.png"
        icon.parent.mkdir(parents=True)
        shutil.copyfile(ROOT / "assets/app-icon.png", icon)
        install_startup_images(icon.parent)
        launcher_icon = stage / "usr/share/APPLaunch/share/images/kimi-remote.png"
        launcher_icon.parent.mkdir(parents=True)
        shutil.copyfile(ROOT / "assets/app-icon.png", launcher_icon)
        write(stage / "usr/bin/kimi-remote", """#!/bin/sh
if read -r KIMI_REMOTE_ENTRY_UPTIME _ < /proc/uptime; then
    export KIMI_REMOTE_ENTRY_UPTIME
fi
exec /usr/bin/python3 -S /usr/share/kimi-remote/src/device_launcher.py "$@"
""", 0o755)
        write(stage / "usr/share/APPLaunch/applications/kimi-remote.desktop", """[Desktop Entry]
Type=Application
Name=KimiRC
Comment=Native Kimi Remote Control client
Exec=/usr/bin/kimi-remote --from-launcher
Icon=share/images/kimi-remote.png
Terminal=false
Categories=Development;
StartupNotify=false
""")
        write(share / "desktop/kimi-remote.desktop", """[Desktop Entry]
Type=Application
Name=KimiRC
Comment=Native Kimi Remote Control client
Exec=/usr/bin/kimi-remote --desktop
Icon=/usr/share/kimi-remote/assets/app-icon.png
Terminal=false
Categories=Development;
StartupNotify=false
""")
        # Ship the public guide only. Internal version mappings, development
        # logs, test evidence and old screenshots belong in the source workspace.
        for source, name_in_package in (("LICENSE", "LICENSE"), ("docs/USER_GUIDE.md", "README.md")):
            destination = stage / "usr/share/doc/kimi-remote" / name_in_package
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / source, destination)
        installed_size = sum((path.stat().st_size + 1023) // 1024 for path in stage.rglob("*") if path.is_file())
        # The seat adapter is compiled for the ARM64 Cardputer image.
        write(stage / "DEBIAN/control", f"""Package: {package}
Version: {version}-1
Architecture: arm64
Maintainer: {maintainer}
Section: utils
Priority: optional
Installed-Size: {installed_size}
Depends: python3 (>= 3.11), python3-gi, python3-gi-cairo, gir1.2-gtk-3.0, python3-aiohttp, python3-qrcode, python3-cryptography, libpulse0, alsa-utils, fonts-noto-cjk, libpinyin15 (>= 2.8), labwc, swaybg, udev, libc6 (>= 2.34)
Description: Compact Kimi Remote Control client for CardputerZero
 Native GTK UI with official OAuth and Remote Control REST/WebSocket.
 Uses a per-app compositor on the internal screen and keeps user data
 in XDG directories. Device-code login completes on a phone or computer.
""")
        write(stage / "DEBIAN/postinst", """#!/bin/sh
set -e
if [ "$1" = configure ]; then
    py3compile -f -p kimi-remote /usr/share/kimi-remote/src
fi
""")
        write(stage / "DEBIAN/prerm", """#!/bin/sh
set -e
case "$1" in
    remove|upgrade|deconfigure)
        if command -v py3clean >/dev/null; then
            py3clean -p kimi-remote /usr/share/kimi-remote/src
        fi
        ;;
esac
""")
        for path in stage.rglob("*"):
            path.chmod(0o755 if path.is_dir() or path == stage / "usr/bin/kimi-remote" else 0o644)
        (share / "compositor/autostart").chmod(0o755)
        for name_in_control in ("postinst", "prerm"):
            (stage / "DEBIAN" / name_in_control).chmod(0o755)
        built = temp / name
        subprocess.run(["dpkg-deb", "--build", "--root-owner-group", "-Zxz", str(stage), str(built)], check=True)
        destination = output / name
        shutil.copyfile(built, destination)
        print(f"Package: {destination}")
        print(f"SHA256: {hashlib.sha256(destination.read_bytes()).hexdigest()}")
        return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument("--maintainer", default=MAINTAINER)
    args = parser.parse_args()
    build_package(args.output, args.maintainer)


if __name__ == "__main__":
    main()
