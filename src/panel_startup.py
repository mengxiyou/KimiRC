"""Show the app's first frame on the framebuffer handed off by the Launcher."""
import fcntl
import os
from pathlib import Path
import stat
import struct


def framebuffer_node(card, sysfs=Path("/sys/class")):
    parent = (sysfs / "drm" / card.resolve().name / "device").resolve(strict=True)
    for fb in (sysfs / "graphics").glob("fb[0-9]*"):
        if (fb / "device").resolve() == parent and (fb / "stride").read_text().strip() == "640":
            major, minor = map(int, (fb / "dev").read_text().split(":"))
            return Path("/dev") / fb.name, os.makedev(major, minor)
    return None


def paint_launcher_frame(card, image, *, clear=False):
    # Only write the existing scanout format of the same internal SPI device.
    # Drivers without this fbdev interface use the ordinary Wayland splash.
    try:
        node = framebuffer_node(card)
        if node is None:
            return False
        path, device_id = node
        fd = os.open(path, os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if not stat.S_ISCHR(info.st_mode) or info.st_rdev != device_id:
                return False
            var = bytearray(160)
            fcntl.ioctl(fd, 0x4600, var)  # Linux FBIOGET_VSCREENINFO
            geometry = struct.unpack_from("=20I", var)
            if (geometry[:8] != (320, 170, 320, 170, 0, 0, 16, 0)
                    or geometry[8:17] != (11, 5, 0, 5, 6, 0, 0, 5, 0)):
                return False
            pixels = image.with_suffix(".rgb565").read_bytes()
            if len(pixels) != 320 * 170 * 2:
                return False
            if clear:
                # DRM can restore the fbdev scanout when the compositor exits.
                # Leave a newer frame from the Launcher or another owner alone.
                if os.pread(fd, len(pixels), 0) != pixels:
                    return False
                pixels = bytes(len(pixels))
            offset = 0
            while offset < len(pixels):
                written = os.pwrite(fd, pixels[offset:], offset)
                if not written:
                    return False
                offset += written
            return True
        finally:
            os.close(fd)
    except (OSError, ValueError):
        pass
    return False


def client_runtime_files():
    from importlib.machinery import PathFinder
    import site
    import sys
    lib = Path("/usr/lib") / sys.implementation._multiarch
    typelibs = lib / "girepository-1.0"
    files = [lib / "libgdk-3.so.0", lib / "libgtk-3.so.0",
             typelibs / "Gtk-3.0.typelib", typelibs / "Gdk-3.0.typelib", typelibs / "Gio-2.0.typelib"]
    # The supervisor uses -S. The regular GTK client also sees Debian's site directories.
    paths = [*sys.path, *site.getsitepackages()]
    for name in ("gi", "asyncio", "aiohttp"):
        spec = PathFinder.find_spec(name, paths)
        if spec and spec.origin:
            directory = Path(spec.origin).parent
            if directory.is_relative_to("/usr/lib"):
                files.extend(directory.glob("*.so"))
                files.extend((directory / "__pycache__").glob(f"*.{sys.implementation.cache_tag}.pyc"))
    return files


def prefetch_runtime(client_preloading=False):
    """The prepared client reads its own dependencies while the compositor waits."""
    files = [Path("/usr/bin/labwc"), Path("/usr/bin/swaybg")]
    if not client_preloading:
        files.extend(client_runtime_files())
    remaining = 20 * 1024 * 1024
    for path in files:
        try:
            with path.open("rb") as stream:
                amount = min(remaining, os.fstat(stream.fileno()).st_size)
                if amount:
                    os.posix_fadvise(stream.fileno(), 0, amount, os.POSIX_FADV_WILLNEED)
                    remaining -= amount
                if not remaining:
                    break
        except OSError:
            continue
