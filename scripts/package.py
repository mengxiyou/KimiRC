#!/usr/bin/env python3
"""构建用于 CardputerZero 内屏启动器的 Rust ARM64 Debian 包。"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from app_info import MAINTAINER, VERSION

TARGET = "aarch64-unknown-linux-gnu"
CARGO = ["bash", str(ROOT / "scripts/rust-cargo.sh")]
BUILD = ROOT / "build/cargo-arm64"


def compile_binary():
    subprocess.run([*CARGO, "build", "--release", "--locked", "--target", TARGET,
                    "--target-dir", str(BUILD)], cwd=ROOT, check=True)
    binary = BUILD / TARGET / "release/kimi-remote"
    with binary.open("rb") as stream:
        header = stream.read(20)
    if header[:6] != b"\x7fELF\x02\x01" or int.from_bytes(header[18:20], "little") != 183:
        raise ValueError("编译输出必须为小端 ARM64 ELF64")
    versions = subprocess.check_output(["readelf", "--version-info", binary], text=True)
    glibc = max(tuple(map(int, match.split("."))) for match in re.findall(r"\bGLIBC_([\d.]+)", versions))
    return binary, ".".join(map(str, glibc))


def license_notices():
    meta = json.loads(subprocess.check_output(
        [*CARGO, "metadata", "--format-version=1", "--locked", "--offline", "--filter-platform", TARGET], cwd=ROOT))
    texts = {}
    inventory = []
    for crate in sorted(meta["packages"], key=lambda p: (p["name"], p["version"])):
        if not crate["source"]:
            continue
        folder = Path(crate["manifest_path"]).parent
        candidates = set()
        if crate.get("license_file"):
            candidates.add(folder / crate["license_file"])
        for pattern in ("LICENSE*", "LICENCE*", "COPYING*", "NOTICE*", "license*", "licenses/*"):
            candidates.update(p for p in folder.glob(pattern) if p.is_file())
        indices = []
        for file in sorted(candidates):
            data = file.read_text(encoding="utf-8", errors="replace").strip()
            if data:
                indices.append(str(texts.setdefault(data, len(texts) + 1)))
        inventory.append(f"{crate['name']} {crate['version']}  {crate['license'] or ''}  [{', '.join(indices)}]")
    font = Path("/usr/share/doc/fonts-noto-cjk/copyright").read_text(encoding="utf-8")
    return "\n".join(inventory) + "\n\n" + "\n\n".join(f"[{i}]\n{data}" for data, i in texts.items()) + "\n\nNoto Sans CJK\n" + font


def build_package(output, maintainer=MAINTAINER):
    if os.name != "posix" or not shutil.which("dpkg-deb"):
        raise RuntimeError("请在安装了 dpkg-deb 的 Linux 或 WSL 下构建")
    manifest = json.loads((ROOT / "app-builder.json").read_text(encoding="utf-8"))
    version = manifest["version"]
    rust = tomllib.loads((ROOT / "Cargo.toml").read_text())["package"]
    if ([manifest["package_name"], manifest["bin_name"], rust["name"]] != ["kimi-remote"] * 3
            or version != VERSION or version != rust["version"] or not re.fullmatch(r"\d+\.\d+\.\d+", version)
            or any(c in maintainer for c in "\r\n")):
        raise ValueError("项目标识或版本不一致")
    binary, glibc = compile_binary()
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    name = f"kimi-remote_{version}-1_arm64.deb"
    with tempfile.TemporaryDirectory(prefix="kimirc-rust-deb-") as temp:
        stage = Path(temp) / "root"
        def write(rel, data, mode=0o644):
            path = stage / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(data, encoding="utf-8")
            path.chmod(mode)

        def copy(rel, source, mode=0o644):
            path = stage / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, path)
            path.chmod(mode)

        copy("usr/bin/kimi-remote", binary, 0o755)
        for rel in ("usr/share/APPLaunch/share/images/kimi-remote.png", "usr/share/kimi-remote/assets/app-icon.png"):
            copy(rel, ROOT / "assets/app-icon.png")
        desktop = ("[Desktop Entry]\nType=Application\nName=KimiRC\nComment=Native Kimi Remote Control client\n"
                   "Exec=/usr/bin/kimi-remote {args}\nIcon={icon}\nTerminal=false\nCategories=Development;\nStartupNotify=false\n")
        write("usr/share/APPLaunch/applications/kimi-remote.desktop",
              desktop.format(args="--from-launcher", icon="share/images/kimi-remote.png"))
        write("usr/share/kimi-remote/desktop/kimi-remote.desktop",
              desktop.format(args="--desktop", icon="/usr/share/kimi-remote/assets/app-icon.png"))
        copy("usr/share/doc/kimi-remote/LICENSE", ROOT / "LICENSE")
        copy("usr/share/doc/kimi-remote/README.md", ROOT / "docs/USER_GUIDE.md")
        write("usr/share/doc/kimi-remote/copyright", license_notices())
        size = sum((p.stat().st_size + 1023) // 1024 for p in stage.rglob("*") if p.is_file())
        write("DEBIAN/control", f"""Package: kimi-remote
Version: {version}-1
Architecture: arm64
Maintainer: {maintainer}
Section: utils
Priority: optional
Installed-Size: {size}
Depends: libc6 (>= {glibc}), libgcc-s1, ca-certificates, libpulse0, alsa-utils, fonts-noto-cjk, libpinyin15 (>= 2.8)
Recommends: libsdl2-2.0-0
Description: Native Rust Kimi Remote Control client for CardputerZero
 Draws directly to the internal RGB565 framebuffer, with keyboard input,
 official device-code login and streamed session updates.
""")
        for path in stage.rglob("*"):
            if path.is_dir():
                path.chmod(0o755)
        stage.chmod(0o755)
        packed = Path(temp) / name
        env = dict(os.environ, SOURCE_DATE_EPOCH=os.environ.get("SOURCE_DATE_EPOCH", "0"))
        subprocess.run(["dpkg-deb", "--build", "--root-owner-group", "-Zxz", str(stage), str(packed)],
                       check=True, env=env)
        destination = output / name
        shutil.copyfile(packed, destination)
        print(f"{destination}\nSHA256 {hashlib.sha256(destination.read_bytes()).hexdigest()}")
        return destination


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    parser.add_argument("--maintainer", default=MAINTAINER)
    args = parser.parse_args()
    build_package(args.output, args.maintainer)
