"""Wait for the internal DRM display without changing system display services."""
import ctypes
import errno
import fcntl
import math
import os
import select
import signal
import subprocess
import tempfile
import time
from contextlib import contextmanager, ExitStack
from pathlib import Path

from startup_trace import mark

# Linux DRM UAPI _IO('d', 0x1e/0x1f), identical on ARM64 and x86-64.
DRM_IOCTL_SET_MASTER = 0x641E
DRM_IOCTL_DROP_MASTER = 0x641F
DISPLAY_TIMEOUT = 30.0
CLIENT_START_TIMEOUT = 30.0
POLL_INTERVAL = 0.2
LOG_TAIL_LIMIT = 16384
PR_SET_CHILD_SUBREAPER = 36
PR_GET_CHILD_SUBREAPER = 37


def display_available(device):
    # Reopen each time: an unprivileged fd opened while another master exists
    # cannot simply acquire master later. Opening a free card becomes master.
    descriptor = os.open(device, os.O_RDWR | os.O_CLOEXEC)
    try:
        try:
            fcntl.ioctl(descriptor, DRM_IOCTL_SET_MASTER)
        except OSError as error:
            if error.errno in (errno.EACCES, errno.EPERM, errno.EBUSY):
                return False
            raise
        fcntl.ioctl(descriptor, DRM_IOCTL_DROP_MASTER)
        return True
    finally:
        os.close(descriptor)


def display_conflict(logfile, offset):
    """Recognize only the known pre-client allocator failure in this attempt."""
    with Path(logfile).open("rb") as stream:
        stream.seek(0, os.SEEK_END)
        stream.seek(max(offset, stream.tell() - LOG_TAIL_LIMIT))
        tail = stream.read(LOG_TAIL_LIMIT)
    return (b"Could not make device fd drm master" in tail
            and b"unable to create allocator" in tail)


def stop_child(child):
    if child is None or child.poll() is not None:
        return
    child.terminate()
    try:
        child.wait(timeout=3)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()


def direct_children():
    # In the usual case there are no orphans and no need to scan procfs.
    try:
        os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except ChildProcessError:
        return set()
    children = set()
    parent = str(os.getpid()).encode()
    for path in Path("/proc").glob("[0-9]*/stat"):
        try:
            # comm is parenthesized and may itself contain spaces or ')'.
            state_and_ids = path.read_bytes().rsplit(b") ", 1)[1].split()
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
        if state_and_ids[1] == parent:
            children.add(int(path.parent.name))
    return children


def stop_adopted_children(existing):
    deadline = time.monotonic() + 1
    terminating = set()
    while children := direct_children() - existing:
        for pid in children:
            if os.waitpid(pid, os.WNOHANG)[0]:
                terminating.discard(pid)
            elif time.monotonic() >= deadline:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
                terminating.discard(pid)
            elif pid not in terminating:
                os.kill(pid, signal.SIGTERM)
                terminating.add(pid)
        # A reaped child can leave another generation for us to collect.
        if terminating:
            time.sleep(0.02)


@contextmanager
def compositor_process(command, environment, output, *, pass_fds=()):
    # labwc -S forks the GTK client. Keep the Launcher's process group, and
    # adopt descendants if labwc exits before they connect to Wayland.
    prctl = ctypes.CDLL(None, use_errno=True).prctl
    prctl.argtypes = (ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong)
    previous = ctypes.c_int()
    if prctl(PR_GET_CHILD_SUBREAPER, ctypes.addressof(previous), 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "Could not read child subreaper state")
    existing = direct_children()
    if prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "Could not supervise compositor descendants")
    child = None
    try:
        child = subprocess.Popen(command, env=environment, stdout=output, stderr=subprocess.STDOUT, pass_fds=pass_fds)
        yield child
    finally:
        try:
            stop_child(child)
            stop_adopted_children(existing)
        finally:
            if prctl(PR_SET_CHILD_SUBREAPER, previous.value, 0, 0, 0) != 0:
                raise OSError(ctypes.get_errno(), "Could not restore child subreaper state")


@contextmanager
def prepare_compositor(command, environment, output):
    reader, writer = os.pipe2(os.O_CLOEXEC)
    with os.fdopen(reader, "rb", buffering=0) as seat, os.fdopen(writer, "wb", buffering=0) as release:
        environment = {**environment, "KIMI_REMOTE_SEAT_FD": str(reader)}
        with compositor_process(command, environment, output, pass_fds=(reader,)) as child:
            seat.close()
            try:
                yield child, release
            finally:
                # On cancellation the gate sees EOF before we reap the host.
                release.close()


def run_compositor(command, environment, device, runtime, logfile,
                   *, early_client=None, prepare_host=False, timeout=DISPLAY_TIMEOUT, client_timeout=CLIENT_START_TIMEOUT,
                   probe=display_available, release_panel=None):
    """Bound display retries and each pre-client handoff. Never replay a started client."""
    deadline = time.monotonic() + timeout
    stopped = None

    def on_signal(signum, _frame):
        nonlocal stopped
        if signum != signal.SIGCHLD:
            stopped = signum

    reader, writer = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    events = select.poll()
    events.register(reader, select.POLLIN)
    old_wakeup = signal.set_wakeup_fd(writer, warn_on_full_buffer=False)
    previous = {sig: signal.signal(sig, on_signal) for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGCHLD)}

    def wait(seconds):
        if events.poll(None if seconds is None else math.ceil(seconds * 1000)):
            os.read(reader, 4096)

    try:
        with ExitStack() as cleanup:
            directory = Path(cleanup.enter_context(tempfile.TemporaryDirectory(prefix="kimi-remote-start-", dir=runtime)))
            marker = directory / "client-started"
            environment = {**environment, "KIMI_REMOTE_START_MARKER": str(marker)}
            output = cleanup.enter_context(Path(logfile).open("ab", buffering=0))
            client = None
            if early_client:
                for fifo in ("display", "backdrop"):
                    os.mkfifo(directory / fifo, 0o600)
                environment["KIMI_REMOTE_HANDOFF"] = str(directory)
                # Before handoff, even an accidental default display lookup cannot reach the desktop.
                client_env = {**environment, "WAYLAND_DISPLAY": str(directory / "unavailable")}
                client = subprocess.Popen(early_client, env=client_env, stdout=output, stderr=subprocess.STDOUT)
                cleanup.callback(stop_child, client)

            def client_exit():
                # Zero before the display handoff is still a failed launch.
                code = client.returncode
                if code == 0 and not marker.exists():
                    return 1
                return code if code >= 0 else 128 - code

            attempt = 0
            while not stopped:
                attempt += 1
                offset = output.seek(0, os.SEEK_END)
                with ExitStack() as host:
                    available = probe(device)
                    child = release = None
                    if not available and not stopped:
                        mark("display_wait")
                        if prepare_host:
                            child, release = host.enter_context(prepare_compositor(command, environment, output))
                            mark("host_exec", attempt=attempt)
                    while not available and not stopped:
                        if client and client.poll() is not None:
                            return client_exit()
                        if child and child.poll() is not None:
                            code = child.returncode
                            return max(1, code) if code >= 0 else 128 - code
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            mark("display_timeout")
                            return 1
                        wait(min(POLL_INTERVAL, remaining))
                        if not stopped:
                            available = probe(device)
                    if stopped:
                        break
                    mark("display_ready")
                    mark("compositor_start", attempt=attempt)
                    if release is None:
                        child = host.enter_context(compositor_process(command, environment, output))
                        mark("host_exec", attempt=attempt)
                    else:
                        try:
                            release.write(b"G")
                        except BrokenPipeError:
                            return 1
                        release.close()
                    client_deadline = time.monotonic() + client_timeout
                    while child.poll() is None and not stopped:
                        started = marker.exists()
                        if started and release_panel is not None:
                            # The prepared client has accepted this host's display.
                            # Clear the legacy scanout while Wayland owns the panel.
                            release_panel()
                            release_panel = None
                        if client and client.poll() is not None:
                            return client_exit()
                        if started:
                            wait(None)
                        else:
                            remaining = client_deadline - time.monotonic()
                            if remaining <= 0:
                                mark("client_timeout")
                                return 1
                            wait(min(POLL_INTERVAL, remaining) if release_panel is not None else remaining)
                if stopped:
                    break
                code = child.returncode
                mark("compositor_exit", attempt=attempt, code=code)
                if client and code == 0:
                    return client_exit() if client.poll() is not None else 1
                if code <= 0 or marker.exists() or (directory / "offered").exists() or not display_conflict(logfile, offset):
                    return code if code >= 0 else 128 - code
                # Another display service may acquire master between our probe
                # and labwc's open. Retry that race, within the same deadline.
                time.sleep(min(POLL_INTERVAL, max(0, deadline - time.monotonic())))
                if not stopped and time.monotonic() >= deadline:
                    mark("display_timeout")
                    return 1
                if not stopped:
                    mark("compositor_retry", attempt=attempt)
            mark("cancelled", code=stopped)
            return 128 + stopped
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        signal.set_wakeup_fd(old_wakeup)
        os.close(reader)
        os.close(writer)
