#!/usr/bin/env python3
"""Run the native client on Cardputer's internal DRM screen as the current user."""
import time
PYTHON_ENTRY = time.monotonic()

import fcntl
import os
import sys
from pathlib import Path

from app_info import startup_image
from policy import private_directory
from preferences import Preferences
from panel_startup import paint_launcher_frame, prefetch_runtime
from startup_trace import begin, mark

ROOT = Path(__file__).resolve().parents[1]


def internal_drm_device():
    preferred = Path("/dev/dri/cardputer-zero-internal")
    if preferred.exists():
        return preferred
    for connector in Path("/sys/class/drm").glob("card*-SPI-*"):
        try:
            if (connector / "status").read_text().strip() == "connected" and "320x170" in (connector / "modes").read_text():
                return Path("/dev/dri") / connector.name.split("-", 1)[0]
        except OSError:
            continue
    raise RuntimeError("未找到 Cardputer 内置屏幕；桌面调试请使用 --desktop")


def internal_input_seat():
    import re
    import subprocess
    keyboard = Path("/dev/input/cardputer-zero-internal")
    if not keyboard.exists() or not os.access(keyboard, os.R_OK):
        raise RuntimeError("无法访问内置键盘，请检查 input 组和设备节点")
    try:
        properties = subprocess.check_output(
            ["udevadm", "info", "--query=property", f"--name={keyboard}"], text=True, timeout=5)
    except subprocess.SubprocessError as error:
        raise RuntimeError("无法读取内置键盘的输入席位") from error
    values = dict(line.split("=", 1) for line in properties.splitlines() if "=" in line)
    seat = values.get("ID_SEAT", "seat0")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", seat):
        raise RuntimeError("内置键盘的输入席位无效")
    return seat


def compositor_environment(base, device, runtime, uid, input_seat):
    environment = dict(base)
    for key in ("DISPLAY", "WAYLAND_DISPLAY", "WAYLAND_SOCKET", "KIMI_REMOTE_HANDOFF", "KIMI_REMOTE_BACKDROP_PID",
                "KIMI_REMOTE_SEAT_FD", "XKB_CONFIG_ROOT", "XKB_DEFAULT_VARIANT", "XKB_DEFAULT_OPTIONS"):
        environment.pop(key, None)
    environment.update(
        XDG_RUNTIME_DIR=str(runtime),
        WLR_DRM_DEVICES=str(device),
        WLR_BACKENDS="drm,libinput",
        WLR_RENDERER="pixman",
        LIBSEAT_BACKEND="builtin",
        SEATD_VTBOUND="0",
        GDK_BACKEND="wayland",
        GDK_SCALE="1",
        GDK_DPI_SCALE="1",
        XCURSOR_SIZE="16",
        XCURSOR_THEME="kimi-remote-hidden",
        XCURSOR_PATH=str(ROOT / "cursors"),
        # The Cardputer matrix has raw positions 85/89 (XKB 93/97) that stock
        # evdev+us leaves as NoSymbol. Keep the correction private to this
        # compositor and retain the normal PC/US map for every other key.
        XKB_CONFIG_EXTRA_PATH=str(ROOT / "xkb"),
        XKB_DEFAULT_RULES="kimi",
        XKB_DEFAULT_MODEL="cardputer",
        XKB_DEFAULT_LAYOUT="us",
        KIMI_REMOTE_DEVICE="1",
        KIMI_REMOTE_INPUT_SEAT=input_seat,
    )
    library = str(ROOT / "lib/libkimi-seat.so")
    environment["LD_PRELOAD"] = library + (":" + base["LD_PRELOAD"] if base.get("LD_PRELOAD") else "")
    environment.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{uid}/bus")
    return environment


def session_command(command, image):
    import shlex
    return shlex.join(["/bin/sh", str(ROOT / "compositor/session"), str(image), *command])


def launch_options(argv):
    # Both installed Launcher invocations can paint before loading argparse.
    if argv in (["--from-launcher"], ["--from-launcher", "--demo"]):
        return False, True, argv[1:]
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--desktop", action="store_true", help="Use the current desktop instead of the internal screen")
    parser.add_argument("--from-launcher", action="store_true", help=argparse.SUPPRESS)
    args, client_args = parser.parse_known_args(argv)
    return args.desktop, args.from_launcher, client_args


def main():
    desktop, from_launcher, client_args = launch_options(sys.argv[1:])
    python = "/usr/bin/python3"
    command = [python, str(ROOT / "src/startup.py"), *client_args]
    if desktop:
        os.environ.pop("KIMI_REMOTE_ENTRY_UPTIME", None)
        os.execv(python, command)
    from contextlib import ExitStack
    os.umask(0o077)
    try:
        runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
        if not runtime.is_absolute() or not runtime.is_dir() or runtime.stat().st_uid != os.getuid():
            raise RuntimeError("缺少有效的用户图形运行目录")
        # The supervisor owns the lock through waiting, retries and cleanup.
        with (runtime / "kimi-remote.lock").open("a+b") as lock, ExitStack() as panel:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("Kimi Remote 已在运行") from None
            logfile = private_directory("cache") / "device.log"
            if logfile.exists() and logfile.stat().st_size > 1024 * 1024:
                logfile.replace(logfile.with_suffix(".previous.log"))
            descriptor = os.open(logfile, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            os.dup2(descriptor, 1)
            os.dup2(descriptor, 2)
            if descriptor > 2:
                os.close(descriptor)
            begin(PYTHON_ENTRY)
            device = internal_drm_device()
            prefs = Preferences()
            image = startup_image(prefs.theme, prefs.resolved_language)
            painted = from_launcher and paint_launcher_frame(device, image)
            if painted:
                panel.callback(paint_launcher_frame, device, image, clear=True)
                mark("panel_frame_written")
            import threading
            import shutil
            threading.Thread(target=prefetch_runtime, args=(painted,), name="kimi-readahead", daemon=True).start()
            from display_startup import run_compositor
            compositor = shutil.which("labwc")
            if not compositor:
                raise RuntimeError("请先安装 labwc 显示组件")
            input_seat = internal_input_seat()
            if not (ROOT / "lib/libkimi-seat.so").is_file():
                raise RuntimeError("缺少键盘适配组件，请重新安装 Kimi Remote 软件包")
            for relative in ("rules/kimi", "keycodes/kimi", "symbols/kimi"):
                if not (ROOT / "xkb" / relative).is_file():
                    raise RuntimeError("缺少 XKB 配置，请重新安装 Kimi Remote 软件包")
            if not os.access(device, os.R_OK | os.W_OK):
                raise RuntimeError("当前用户没有内置屏幕权限，请检查 video/render 组")
            command.append("--fullscreen")
            environment = compositor_environment(os.environ, device, runtime, os.getuid(), input_seat)
            early_client = [python, str(ROOT / "src/client_preload.py"), *command[2:]] if painted else None
            session = session_command([] if painted else command, image)
            return run_compositor(
                [compositor, "-C", str(ROOT / "compositor"), "-s" if painted else "-S", session],
                environment, device, runtime, logfile, early_client=early_client, prepare_host=painted,
                release_panel=panel.close if painted else None)
    except (OSError, RuntimeError) as error:
        print(f"Kimi Remote: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
