import errno
import fcntl
import io
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager, redirect_stderr
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))
import display_startup as display
import startup_trace


class DisplayStartupTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.log = self.root / "device.log"
        self.log.touch()
        self.lock = os.open(self.root / "app.lock", os.O_CREAT | os.O_RDWR, 0o600)
        self.addCleanup(os.close, self.lock)
        fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.env = {**os.environ, "PYTHONPATH": str(SRC), "PROBE_ROOT": str(self.root)}
        self.fake = self.root / "compositor.py"
        self.fake.write_text('''import fcntl, json, os, signal, sys, time
from pathlib import Path
root = Path(os.environ['PROBE_ROOT'])
count = root / 'attempts'
attempt = int(count.read_text()) + 1 if count.exists() else 1
count.write_text(str(attempt))
fd = os.open(root / 'app.lock', os.O_RDWR)
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    pass
else:
    raise RuntimeError('single instance lock lost')
finally:
    os.close(fd)
assert not any(path.resolve() == root / 'app.lock' for path in Path('/proc/self/fd').iterdir())
mode = os.environ.get('PROBE_MODE', 'race')
if 'KIMI_REMOTE_SEAT_FD' in os.environ:
    gate = int(os.environ.pop('KIMI_REMOTE_SEAT_FD'))
    (root / 'seat-wait').write_text(str(os.getpid()))
    if mode == 'host_failure': sys.exit(6)
    if os.read(gate, 1) != b'G': sys.exit(3)
    os.close(gate)
    (root / 'seat-open').touch()
if mode == 'hang':
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
(root / 'child.tmp').write_text(json.dumps(dict(pid=os.getpid(), pgid=os.getpgrp())))
(root / 'child.tmp').replace(root / 'child.json')
if mode == 'offered':
    (Path(os.environ['KIMI_REMOTE_HANDOFF']) / 'offered').write_text('wayland-test')
    mode = 'busy'
if mode == 'started':
    from startup_trace import client_started
    client_started()
if mode == 'late_conflict':
    time.sleep(.5)
    mode = 'busy'
if mode in ('race', 'busy', 'started', 'signal') and (attempt == 1 or mode != 'race'):
    print('Could not make device fd drm master: Permission denied', flush=True)
    print('unable to create allocator', flush=True)
    if mode == 'signal':
        os.kill(os.getpid(), signal.SIGTERM)
    sys.exit(1)
if mode == 'unknown':
    print('configuration error', flush=True)
    sys.exit(2)
if mode == 'orphan' and os.fork() == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    (root / 'session.tmp').write_text(str(os.getpid()))
    (root / 'session.tmp').replace(root / 'session.pid')
if mode in ('hang', 'orphan'):
    while True:
        signal.pause()
if mode == 'slow_start':
    time.sleep(.5)
if mode == 'handoff' or (mode == 'race' and 'KIMI_REMOTE_HANDOFF' in os.environ):
    import socket
    sock = socket.socket(socket.AF_UNIX)
    sock.bind(str(root / 'wayland-test'))
    directory = Path(os.environ['KIMI_REMOTE_HANDOFF'])
    (directory / 'offered').write_text('wayland-test')
    (directory / 'display').write_bytes(b'wayland-test\\n')
    with (directory / 'backdrop').open('rb') as stream:
        assert stream.read() == b''
    (root / 'released').touch()
    while True:
        signal.pause()
from startup_trace import client_started
client_started()
if mode == 'slow_exit':
    time.sleep(.5)
sys.exit(0)
''')

    def launch(self, probe=lambda _: True, timeout=2, mode="race", client_timeout=2, early_client=None,
               prepare_host=False, release_panel=None):
        return display.run_compositor(
            [sys.executable, str(self.fake)], {**self.env, "PROBE_MODE": mode, "XDG_RUNTIME_DIR": str(self.root)},
            "/synthetic/card", self.root, self.log, timeout=timeout, client_timeout=client_timeout,
            probe=probe, early_client=early_client, prepare_host=prepare_host, release_panel=release_panel)

    def test_host_preparation_waits_before_opening_seat_and_allocator_retry_reuses_client(self):
        def ready(_):
            self.assertFalse((self.root / 'business').exists())
            return (self.root / 'seat-wait').exists() and (self.root / 'prepared').exists()
        self.assertEqual(self.launch(ready, early_client=self.prepared_client(), prepare_host=True), 0)
        self.assertTrue((self.root / 'seat-open').exists())
        self.assertTrue((self.root / 'business').exists())
        self.assertEqual((self.root / 'attempts').read_text(), '2')

    def test_timeout_and_cancel_reap_host_blocked_before_seat_open(self):
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                (self.root / 'seat-wait').unlink(missing_ok=True)
                def busy(_):
                    if cancel and (self.root / 'seat-wait').exists():
                        os.kill(os.getpid(), signal.SIGTERM)
                    return False
                result = self.launch(busy, mode='ready', timeout=.9, prepare_host=True)
                self.assertEqual(result, 128 + signal.SIGTERM if cancel else 1)
                self.assertFalse((self.root / 'seat-open').exists())
                with self.assertRaises(ProcessLookupError):
                    os.kill(int((self.root / 'seat-wait').read_text()), 0)
        self.assertEqual(self.launch(mode='ready'), 0)

    def test_host_failure_while_drm_is_busy_returns_its_error(self):
        self.assertEqual(self.launch(lambda _: False, mode='host_failure', prepare_host=True), 6)
        self.assertFalse((self.root / 'seat-open').exists())

    def prepared_client(self):
        return [sys.executable, "-c", """import os, time
from pathlib import Path
from client_preload import accept_display
from startup_trace import client_started
root = Path(os.environ['PROBE_ROOT'])
assert not Path(os.environ['WAYLAND_DISPLAY']).exists()
with (root / 'prepared').open('x') as trace:
    trace.write(str(os.getpid()))
with accept_display(Path(os.environ['KIMI_REMOTE_HANDOFF'])):
    assert os.environ['WAYLAND_DISPLAY'] == 'wayland-test'
    client_started()
    (root / 'business').touch(exist_ok=False)
while not (root / 'released').exists():
    time.sleep(.01)
"""]

    def test_prepared_client_survives_allocator_retry_and_owns_one_handoff(self):
        def release_after_preparation(_):
            self.assertFalse((self.root / 'business').exists())
            return (self.root / 'prepared').exists()
        self.assertEqual(self.launch(release_after_preparation, early_client=self.prepared_client()), 0)
        self.assertEqual((self.root / 'attempts').read_text(), '2')
        self.assertTrue((self.root / 'released').exists())
        self.assertTrue((self.root / 'business').exists())
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.root / 'prepared').read_text()), 0)

    def test_panel_is_cleared_while_the_accepted_display_is_still_running(self):
        panel_cleared = self.root / 'panel-cleared'
        client = self.prepared_client()
        client[-1] += """
deadline = time.monotonic() + 3
while not (root / 'panel-cleared').exists():
    if time.monotonic() >= deadline:
        raise RuntimeError('Panel was not cleared before exit')
    time.sleep(.01)
"""
        def clear():
            self.assertTrue(list(self.root.glob('kimi-remote-start-*/client-started')))
            host = json.loads((self.root / 'child.json').read_text())['pid']
            os.kill(host, 0)
            with panel_cleared.open('x'):
                pass
        self.assertEqual(self.launch(early_client=client, release_panel=clear), 0)
        self.assertTrue(panel_cleared.exists())

    def test_offered_display_is_never_replayed_and_unattached_client_is_reaped(self):
        self.assertEqual(self.launch(lambda _: (self.root / 'prepared').exists(), mode="offered",
                                     early_client=self.prepared_client()), 1)
        self.assertEqual((self.root / 'attempts').read_text(), '1')
        self.assertFalse((self.root / 'business').exists())
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.root / 'prepared').read_text()), 0)

    def test_prepared_client_failure_wakes_display_wait(self):
        self.assertEqual(self.launch(lambda _: False, early_client=[sys.executable, "-c", "raise SystemExit(7)"]), 7)
        self.assertFalse((self.root / 'attempts').exists())

    def test_display_offer_must_name_a_local_socket(self):
        from client_preload import accept_display
        for name in (b'/tmp/wayland-0\n', b'../wayland-1\n', b'not-a-socket\n', b'truncated'):
            with self.subTest(name=name), patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.root)}):
                (self.root / 'display').write_bytes(name)
                with self.assertRaises(RuntimeError):
                    accept_display(self.root)

    def test_busy_probe_reopens_and_closes_before_launch(self):
        with patch.object(display.os, "open", side_effect=[31, 32]), \
                patch.object(display.os, "close") as close, \
                patch.object(display.fcntl, "ioctl", side_effect=[PermissionError(errno.EPERM, "busy"), 0, 0]):
            self.assertFalse(display.display_available("/synthetic/card"))
            self.assertTrue(display.display_available("/synthetic/card"))
            self.assertEqual([call.args[0] for call in close.call_args_list], [31, 32])

    def test_real_access_or_device_errors_are_not_hidden_as_contention(self):
        with patch.object(display.os, "open", side_effect=PermissionError(errno.EACCES, "denied")):
            with self.assertRaises(PermissionError):
                display.display_available("/synthetic/card")
        with patch.object(display.os, "open", return_value=31), \
                patch.object(display.os, "close") as close, \
                patch.object(display.fcntl, "ioctl", side_effect=OSError(errno.ENOTTY, "not DRM")):
            with self.assertRaises(OSError):
                display.display_available("/synthetic/card")
            close.assert_called_once_with(31)

    def test_busy_display_then_ready_launches_only_once(self):
        checks = []
        def probe(_):
            checks.append(1)
            self.assertFalse((self.root / "attempts").exists())
            return len(checks) == 3
        self.assertEqual(self.launch(probe, mode="ready"), 0)
        self.assertEqual((self.root / "attempts").read_text(), "1")
        self.assertFalse(list(self.root.glob("kimi-remote-start-*")))

    def test_probe_to_compositor_race_retries_in_same_process_group(self):
        self.assertEqual(self.launch(), 0)
        self.assertEqual((self.root / "attempts").read_text(), "2")
        self.assertEqual(json.loads((self.root / "child.json").read_text())["pgid"], os.getpgrp())

    def test_started_client_is_never_replayed_even_with_matching_errors(self):
        self.assertEqual(self.launch(mode="started"), 1)
        self.assertEqual((self.root / "attempts").read_text(), "1")

    def test_terminated_compositor_is_not_restarted(self):
        self.assertEqual(self.launch(mode="signal"), 128 + signal.SIGTERM)
        self.assertEqual((self.root / "attempts").read_text(), "1")

    def test_unrelated_error_and_stale_log_do_not_retry(self):
        self.log.write_text("Could not make device fd drm master\nunable to create allocator\n")
        self.assertEqual(self.launch(mode="unknown"), 2)
        self.assertEqual((self.root / "attempts").read_text(), "1")

    def test_display_timeout_is_bounded_and_does_not_spawn(self):
        started = time.monotonic()
        self.assertEqual(self.launch(lambda _: False, timeout=.1), 1)
        self.assertLess(time.monotonic() - started, 1)
        self.assertFalse((self.root / "attempts").exists())

    def test_repeated_allocator_failure_shares_one_deadline(self):
        started = time.monotonic()
        self.assertEqual(self.launch(mode="busy", timeout=.4), 1)
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertGreaterEqual(int((self.root / "attempts").read_text()), 1)

    def test_late_display_release_gives_the_started_host_its_own_deadline(self):
        ready_at = time.monotonic() + .17
        self.assertEqual(self.launch(lambda _: time.monotonic() >= ready_at, timeout=.35, mode="slow_start"), 0)
        self.assertEqual((self.root / "attempts").read_text(), "1")

    def test_a_started_client_can_outlive_the_handoff_deadline(self):
        start_host = display.compositor_process

        @contextmanager
        def after_client_started(command, environment, output):
            with start_host(command, environment, output) as child:
                self.wait_for_file(child, environment["KIMI_REMOTE_START_MARKER"])
                yield child

        with patch.object(display, "compositor_process", after_client_started):
            self.assertEqual(self.launch(client_timeout=0, mode="slow_exit"), 0)

    def test_late_allocator_failure_cannot_open_a_new_retry_window(self):
        self.assertEqual(self.launch(timeout=.2, mode="late_conflict"), 1)
        self.assertEqual((self.root / "attempts").read_text(), "1")

    def test_cancellation_stops_wait_and_never_launches(self):
        old_handler = signal.getsignal(signal.SIGTERM)
        def probe(_):
            os.kill(os.getpid(), signal.SIGTERM)
            return False
        self.assertEqual(self.launch(probe), 128 + signal.SIGTERM)
        self.assertFalse((self.root / "attempts").exists())
        self.assertIs(signal.getsignal(signal.SIGTERM), old_handler)

    def start_supervisor(self, mode, client_timeout=3):
        fcntl.flock(self.lock, fcntl.LOCK_UN)
        runner = self.root / "runner.py"
        runner.write_text('''import fcntl, os, sys
from pathlib import Path
from display_startup import run_compositor
root = Path(os.environ['PROBE_ROOT'])
with (root / 'app.lock').open('r+b') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    sys.exit(run_compositor([sys.executable, str(root / 'compositor.py')], os.environ,
        '/synthetic/card', root, root / 'device.log', client_timeout=float(sys.argv[1]), probe=lambda _: True))
''')
        process = subprocess.Popen([sys.executable, str(runner), str(client_timeout)],
                                   env={**self.env, "PROBE_MODE": mode}, start_new_session=True)
        self.addCleanup(self.stop_test_group, process)
        return process

    @staticmethod
    def stop_test_group(process):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()

    def wait_for_file(self, process, filename):
        path = self.root / filename
        deadline = time.monotonic() + 3
        while not path.exists():
            if process.poll() is not None or time.monotonic() >= deadline:
                self.fail(f"synthetic process did not produce {filename}")
            time.sleep(.01)
        return path.read_text()

    def test_cancellation_terminates_and_reaps_only_owned_compositor(self):
        process = self.start_supervisor("hang")
        pid = json.loads(self.wait_for_file(process, "child.json"))["pid"]
        process.terminate()
        self.assertEqual(process.wait(timeout=5), 128 + signal.SIGTERM)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        self.assertFalse(list(self.root.glob("kimi-remote-start-*")))

    def test_stalled_session_is_reaped_and_lock_is_immediately_reusable(self):
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                (self.root / "session.pid").unlink(missing_ok=True)
                process = self.start_supervisor("orphan", client_timeout=1)
                pid = int(self.wait_for_file(process, "session.pid"))
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if cancel:
                    process.terminate()
                self.assertEqual(process.wait(timeout=5), 128 + signal.SIGTERM if cancel else 1)
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)
                fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertEqual(self.launch(mode="ready"), 0)

    def test_preexisting_child_in_the_same_process_group_is_preserved(self):
        with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(15)"]) as peer:
            try:
                self.assertEqual(self.launch(mode="orphan", client_timeout=.5), 1)
                self.assertIsNone(peer.poll())
                with self.assertRaises(ProcessLookupError):
                    os.kill(int((self.root / "session.pid").read_text()), 0)
            finally:
                peer.terminate()


@unittest.skipUnless(shutil.which("cc"), "native seat adapter requires a C compiler")
class NativeSeatGateTest(unittest.TestCase):
    def test_real_adapter_opens_only_after_grant_and_exits_on_eof(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter, fake = root / "adapter.so", root / "fake.so"
            compile_so = ["cc", "-shared", "-fPIC", "-Wall", "-Wextra", "-Werror"]
            subprocess.run([*compile_so, str(SRC.parent / "native/input_seat.c"), "-ldl", "-o", adapter], check=True)
            subprocess.run([*compile_so, "-x", "c", "-", "-o", fake], check=True, input=b"""
void *libseat_open_seat(const void *listener, void *data) {
    return (!listener && !data) ? (void *)1 : (void *)0;
}
""")
            child_code = """import ctypes, os, sys
assert 'KIMI_REMOTE_SEAT_FD' not in os.environ and not os.get_inheritable(int(sys.argv[1]))
fn = ctypes.CDLL(None).libseat_open_seat
fn.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
fn.restype = ctypes.c_void_p
assert fn(None, None) == 1
print('opened')
"""
            for grant in (False, True):
                with self.subTest(grant=grant):
                    reader, writer = os.pipe()
                    with os.fdopen(reader, "rb") as seat, os.fdopen(writer, "wb", buffering=0) as release:
                        env = {**os.environ, "KIMI_REMOTE_SEAT_FD": str(reader), "LD_PRELOAD": f"{adapter}:{fake}"}
                        with subprocess.Popen([sys.executable, "-c", child_code, str(reader)], env=env, pass_fds=(reader,),
                                              bufsize=0, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
                            try:
                                seat.close()
                                for stage in (b"host_loaded", b"seat_wait"):
                                    self.assertTrue(select.select([child.stderr], [], [], 5)[0])
                                    self.assertIn(b"stage=" + stage + b" ", child.stderr.readline())
                                self.assertIsNone(child.poll())
                                if grant:
                                    release.write(b"G")
                                release.close()
                                output, timing = child.communicate(timeout=5)
                                self.assertEqual((child.returncode, output), (0, b"opened\n") if grant else (1, b""))
                                self.assertEqual(b"stage=seat_open " in timing, grant)
                            finally:
                                release.close()
                                display.stop_child(child)


class StartupTraceTest(unittest.TestCase):
    def test_entry_time_uses_monotonic_clock_and_discards_stale_uptime(self):
        for uptime, origin, includes_exec in (("105.0", 5.0, True), ("1.0", 6.0, False), ("nan", 6.0, False)):
            with self.subTest(uptime=uptime), patch.dict(os.environ, {"KIMI_REMOTE_ENTRY_UPTIME": uptime}), \
                    patch.object(time, "monotonic", return_value=7.0), \
                    patch.object(time, "clock_gettime", return_value=107.0), redirect_stderr(io.StringIO()) as log:
                startup_trace.begin(6.0)
                self.assertEqual(float(os.environ["KIMI_REMOTE_START_TIME"]), origin)
                self.assertNotIn("KIMI_REMOTE_ENTRY_UPTIME", os.environ)
                self.assertEqual("stage=exec_entry " in log.getvalue(), includes_exec)
                self.assertIn("stage=python_entry boot_s=6.000", log.getvalue())

    def test_metrics_accept_only_known_stages_and_numeric_fields(self):
        output = io.StringIO()
        with patch.dict(os.environ, {"KIMI_REMOTE_DEVICE": "1", "KIMI_REMOTE_START_TIME": "nan"}), redirect_stderr(output):
            startup_trace.mark("display_ready", attempt=2)
            with self.assertRaises(ValueError):
                startup_trace.mark("https://synthetic.invalid/private")
            with self.assertRaises(ValueError):
                startup_trace.mark("client_failed", code="private token")
            with self.assertRaises(ValueError):
                startup_trace.mark("exec_entry", at=float("inf"))
        self.assertIn("stage=display_ready", output.getvalue())
        self.assertNotIn("private", output.getvalue())
        self.assertNotIn("nan", output.getvalue())


if __name__ == "__main__":
    unittest.main()
