"""Small, allowlisted startup timings; never accept URLs or exception text."""
import math
import os
import sys
import time

STAGES = frozenset((
    "exec_entry", "python_entry", "launch", "display_wait", "display_ready", "display_timeout", "host_exec",
    "compositor_start", "compositor_retry", "compositor_exit",
    "client_start", "gtk_ready", "loading_painted", "handoff_painted", "client_import",
    "client_created", "client_failed", "client_timeout", "devices_painted",
    "panel_frame_written", "backend_import_start", "backend_import_ready",
    "preload_start", "preload_ready", "preload_failed",
    "login_painted", "notice_painted", "auth_load",
    "oauth_refresh", "oauth_refreshed", "relay_exchange", "relay_exchanged",
    "devices_request", "devices_received", "network_failed", "cancelled",
))
IMPORTED_AT = time.monotonic()


def begin(python_entry=None):
    os.environ["KIMI_REMOTE_DEVICE"] = "1"
    now = time.monotonic()
    first = python_entry if python_entry is not None else now
    try:
        # /proc/uptime includes suspend time, unlike CLOCK_MONOTONIC.
        uptime = float(os.environ.pop("KIMI_REMOTE_ENTRY_UPTIME", ""))
        entry = now + (uptime - time.clock_gettime(time.CLOCK_BOOTTIME))
    except (ValueError, OSError, AttributeError):
        entry = None
    if entry is not None and not max(0, first - 120) <= entry <= first:
        entry = None
    os.environ["KIMI_REMOTE_START_TIME"] = str(first if entry is None else entry)
    if entry is not None:
        mark("exec_entry", at=entry)
    if python_entry is not None:
        mark("python_entry", at=python_entry)
    mark("launch")


def mark(stage, *, attempt=None, code=None, at=None):
    if stage not in STAGES:
        raise ValueError("Unknown startup stage")
    if any(value is not None and type(value) is not int for value in (attempt, code)):
        raise ValueError("Startup metrics must be integers")
    if at is not None and (type(at) not in (float, int) or not math.isfinite(at) or at < 0):
        raise ValueError("Invalid startup timestamp")
    if os.environ.get("KIMI_REMOTE_DEVICE") != "1":
        return
    now = time.monotonic() if at is None else at
    try:
        started = float(os.environ.get("KIMI_REMOTE_START_TIME", IMPORTED_AT))
        if not math.isfinite(started) or not 0 <= started <= now:
            started = IMPORTED_AT
    except ValueError:
        started = IMPORTED_AT
    line = f"[startup] stage={stage} boot_s={now:.3f} elapsed_s={now - started:.3f}"
    for name, value in (("attempt", attempt), ("code", code)):
        if value is not None:
            line += f" {name}={value}"
    try:
        print(line, file=sys.stderr, flush=True)
    except OSError:
        # A full log filesystem must not turn a successful launch into a failure.
        pass


def client_started():
    # Written before opening GTK's display or starting account work. The launcher
    # must never replay a client that might already have performed user actions.
    marker = os.environ.pop("KIMI_REMOTE_START_MARKER", None)
    if marker:
        descriptor = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                             os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        os.close(descriptor)
    mark("client_start")
