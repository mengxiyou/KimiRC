#!/usr/bin/env python3
"""在内屏通过内置键盘 evdev 通路检查离线界面，结束时恢复启动器。"""
import json
import os
import shutil
import signal
import shlex
import struct
import subprocess
import tempfile
import time
import sys
from pathlib import Path


def report(**values):
    print(json.dumps(values, ensure_ascii=False), flush=True)


def run(command, **kwargs):
    return subprocess.run(command, check=True, text=True, capture_output=True, timeout=15, **kwargs)


def assert_internal_keyboard(process):
    keyboard = Path('/dev/input/cardputer-zero-internal').resolve(strict=True)
    opened = False
    for path in Path('/proc').iterdir():
        if not path.name.isdigit():
            continue
        try:
            if (path / 'comm').read_text().strip() != 'labwc':
                continue
            for fd in (path / 'fd').iterdir():
                try:
                    if fd.readlink() != keyboard:
                        continue
                    if os.getpgid(int(path.name)) != process.pid:
                        raise RuntimeError('Another compositor is using the internal keyboard')
                    opened = True
                except OSError:
                    continue
        except OSError:
            continue
    if not opened:
        raise RuntimeError('App compositor did not open the physical keyboard; virtual input cannot verify this')
    return keyboard


def key_event(keyboard, code, hold=.08):
    # Exercise the same evdev -> libinput -> Wayland route as hardware keys.
    # Only run with Launcher stopped and the offline app owning this keyboard.
    with keyboard.open('wb', buffering=0) as stream:
        def send(value):
            stream.write(struct.pack('@llHHi', 0, 0, 1, code, value))
            stream.write(struct.pack('@llHHi', 0, 0, 0, 0, 0))
        send(1)
        try:
            time.sleep(hold)
        finally:
            send(0)


def control_key(keyboard, code):
    with keyboard.open('wb', buffering=0) as stream:
        def send(key, value):
            stream.write(struct.pack('@llHHi', 0, 0, 1, key, value))
            stream.write(struct.pack('@llHHi', 0, 0, 0, 0, 0))
        send(29, 1)
        try:
            time.sleep(.08)
            key_event(keyboard, code)
        finally:
            send(29, 0)


def has_page_pixels(display, mode, home=False):
    pixels = subprocess.check_output(['grim', '-o', 'SPI-1', '-t', 'ppm', '-'], env=display, timeout=10)
    content = pixels.split(b'\n', 3)[-1]
    if home:
        # A centered loading label is not a ready home page. Require actual
        # header and footer text before injecting the first keyboard event.
        for start, end in ((0, 24), (145, 170)):
            region = content[start * 320 * 3:end * 320 * 3]
            if sum(min(r, g, b) > 150 for r, g, b in zip(region[0::3], region[1::3], region[2::3])) < 25:
                return False
    if mode == 'demo':
        # Both palettes need a filled background and contrasting rendered text.
        # A blank startup frame cannot satisfy both thresholds.
        dark = sum(max(r, g, b) < 80 for r, g, b in zip(content[0::3], content[1::3], content[2::3]))
        bright = sum(min(r, g, b) > 150 for r, g, b in zip(content[0::3], content[1::3], content[2::3]))
        return (dark > 20000 and bright > 100) or (bright > 20000 and dark > 100)
    return sum(value > 24 for value in content) > 320 * 170


def app_environment(process, config):
    for path in Path('/proc').iterdir():
        if not path.name.isdigit():
            continue
        try:
            if os.getpgid(int(path.name)) != process.pid:
                continue
            values = dict(item.split(b'=', 1) for item in (path / 'environ').read_bytes().split(b'\0') if b'=' in item)
            if values.get(b'XDG_CONFIG_HOME') == os.fsencode(config) and values.get(b'WAYLAND_DISPLAY'):
                return {**os.environ, 'XDG_RUNTIME_DIR': f'/run/user/{os.getuid()}',
                        'WAYLAND_DISPLAY': os.fsdecode(values[b'WAYLAND_DISPLAY'])}
        except (OSError, ProcessLookupError):
            continue
    return None


def memory_snapshot(process):
    rss = pss = 0
    names = []
    for path in Path('/proc').iterdir():
        if not path.name.isdigit():
            continue
        try:
            if os.getpgid(int(path.name)) != process.pid:
                continue
            names.append((path / 'comm').read_text().strip())
            fields = dict(line.split(':', 1) for line in (path / 'smaps_rollup').read_text().splitlines() if ':' in line)
            rss += int(fields.get('Rss', '0 kB').split()[0])
            pss += int(fields.get('Pss', '0 kB').split()[0])
        except (OSError, ProcessLookupError):
            continue
    info = dict(line.split(':', 1) for line in Path('/proc/meminfo').read_text().splitlines())
    return {'processes': names, 'rss_sum_kib': rss, 'pss_sum_kib': pss,
            'available_kib': int(info['MemAvailable'].split()[0])}


def check_startup(output):
    """Hold test-only gates before GTK and after its first frame to inspect both."""
    sys.path.insert(0, '/usr/share/kimi-remote/src')
    from device_launcher import ROOT, compositor_environment, internal_drm_device, internal_input_seat
    with tempfile.TemporaryDirectory(prefix='kimi-startup-check-') as temporary:
        base = Path(temporary)
        config = base / 'config'
        env = {**os.environ, 'XDG_CONFIG_HOME': str(config), 'XDG_DATA_HOME': str(base / 'data'),
               'XDG_CACHE_HOME': str(base / 'cache'), 'LC_ALL': 'C.UTF-8', 'LANGUAGE': 'en'}
        env = compositor_environment(env, internal_drm_device(), f'/run/user/{os.getuid()}', os.getuid(), internal_input_seat())
        probe = base / 'probe.py'
        probe.write_text('''import sys, time
from pathlib import Path
base = Path(__file__).parent
sys.path.insert(0, '/usr/share/kimi-remote/src')
def gate(name):
    (base / (name + '.ready')).touch()
    deadline = time.monotonic() + 25
    while not (base / (name + '.go')).exists():
        if time.monotonic() > deadline:
            raise RuntimeError('Startup test gate timed out')
        time.sleep(.05)
gate('before-window')
from startup import StartupWindow, Gtk, create_client
def factory(**options):
    assert 'main' not in sys.modules and 'controller' not in sys.modules
    gate('loading')
    from main import ClientWindow
    from controller import Controller
    controller = Controller(demo=True)
    original = controller.mail
    ready_at = time.monotonic() + 2
    class DelayedMailbox:
        def put(self, *args, **kwargs):
            return original.put(*args, **kwargs)
        def drain(self):
            return original.drain() if time.monotonic() >= ready_at else []
    controller.mail = DelayedMailbox()
    return ClientWindow(controller=controller, **options)
window = StartupWindow(demo=True, fullscreen=True, client_factory=factory)
try:
    Gtk.main()
finally:
    window.close()
''', encoding='utf-8')
        process = subprocess.Popen(['labwc', '-C', str(ROOT / 'compositor'), '-S',
                                    shlex.join(['/usr/bin/python3', str(probe)])],
                                   env=env, start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            display = None
            for stage in ('before-window', 'loading'):
                deadline = time.monotonic() + 25
                while not (base / (stage + '.ready')).exists():
                    if time.monotonic() >= deadline or process.poll() is not None:
                        raise RuntimeError(f'Startup did not reach {stage}')
                    time.sleep(.1)
                display = app_environment(process, config)
                if not display:
                    raise RuntimeError('Startup probe has no display')
                with_cursor = subprocess.check_output(['grim', '-c', '-o', 'SPI-1', '-t', 'ppm', '-'], env=display, timeout=10)
                without_cursor = subprocess.check_output(['grim', '-o', 'SPI-1', '-t', 'ppm', '-'], env=display, timeout=10)
                if with_cursor != without_cursor:
                    raise RuntimeError(f'Visible mouse pointer at {stage}')
                run(['grim', '-c', '-o', 'SPI-1', str(output / f'startup-{stage}.png')], env=display)
                report(startup_stage=stage, pointer_pixels=0, main_imported=False)
                (base / (stage + '.go')).touch()
            deadline = time.monotonic() + 25
            while not has_page_pixels(display, 'demo', home=True):
                if time.monotonic() >= deadline or process.poll() is not None:
                    raise RuntimeError('Startup did not hand off to the home page')
                time.sleep(.2)
            run(['grim', '-c', '-o', 'SPI-1', str(output / 'startup-home.png')], env=display)
            keyboard = assert_internal_keyboard(process)
            key_event(keyboard, 1, hold=.9)
            process.wait(timeout=8)
            if process.returncode != 0:
                raise RuntimeError('Startup handoff did not preserve normal exit')
            report(startup_handoff='passed', long_escape='passed')
        finally:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=5)


def check_mode(mode, output):
    with tempfile.TemporaryDirectory(prefix='kimi-device-check-') as temporary:
        base = Path(temporary)
        config = base / 'config'
        environment = {**os.environ, 'XDG_CONFIG_HOME': str(config),
                       'XDG_DATA_HOME': str(base / 'data'), 'XDG_CACHE_HOME': str(base / 'cache'),
                       'LC_ALL': 'C.UTF-8', 'LANGUAGE': 'en'}
        command = ['/usr/bin/kimi-remote'] + (['--demo'] if mode == 'demo' else [])
        process = subprocess.Popen(command, env=environment, start_new_session=True,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 35
            display = None
            while time.monotonic() < deadline and process.poll() is None:
                display = app_environment(process, config)
                if display:
                    break
                time.sleep(.25)
            if not display:
                raise RuntimeError(f'{mode}: app did not open a Wayland display, exit={process.poll()}')
            # Wait for actual native UI pixels, not merely a compositor socket.
            deadline = time.monotonic() + 35
            while time.monotonic() < deadline and process.poll() is None:
                if has_page_pixels(display, mode, home=True):
                    break
                time.sleep(1)
            else:
                raise RuntimeError(f'{mode}: screen stayed blank for 35 seconds')
            time.sleep(2)
            if process.poll() is not None:
                raise RuntimeError(f'{mode}: app exited during startup')
            outputs = run(['wlr-randr'], env=display).stdout
            if 'SPI-1' not in outputs or '320x170' not in outputs:
                raise RuntimeError(f'Wrong display: {outputs}')
            report(mode=mode, display=display['WAYLAND_DISPLAY'], outputs=outputs.strip(),
                   memory=memory_snapshot(process))
            keyboard = assert_internal_keyboard(process)
            report(internal_keyboard='opened by app compositor')

            def capture(name):
                deadline = time.monotonic() + 20
                while not has_page_pixels(display, mode):
                    if time.monotonic() >= deadline:
                        raise RuntimeError(f'{name}: no rendered page')
                    time.sleep(.5)
                target = output / f'{name}.png'
                # Include the pointer: screenshot QA must catch a visible cursor.
                run(['grim', '-c', '-o', 'SPI-1', str(target)], env=display)
                if struct.unpack('>II', target.read_bytes()[16:24]) != (320, 170):
                    raise RuntimeError('Screenshot dimensions are not 320x170')
                report(screenshot=str(target))

            def body_pixels():
                # Compare rendered content, excluding feedback in the header
                # and footer, so a status-only change cannot pass this check.
                ppm = subprocess.check_output(['grim', '-o', 'SPI-1', '-t', 'ppm', '-'], env=display, timeout=10)
                pixels = ppm.split(b'\n', 3)[-1]
                return b''.join(pixels[(row * 320 + 8) * 3:(row * 320 + 296) * 3] for row in range(30, 124))

            capture(f'{mode}-read')
            if mode == 'demo':
                key_left, key_right = 44, 46  # bare Z/C aliases for Cardputer left/right
                key_event(keyboard, 8)  # 7: settings on home
                time.sleep(.5)
                capture('demo-settings-system')
                key_event(keyboard, key_right)  # Settings list: direct system -> Chinese.
                time.sleep(.3)
                capture('demo-settings-direct-right')
                key_event(keyboard, key_left)  # Settings list: direct Chinese -> system.
                time.sleep(.3)
                capture('demo-settings-direct-left')
                key_event(keyboard, 28)  # Enter opens language choices.
                key_event(keyboard, key_right)  # system -> Chinese
                time.sleep(.3)
                key_event(keyboard, 28)  # Enter opens language choices again.
                key_event(keyboard, key_right)  # Chinese -> English
                time.sleep(.3)
                key_event(keyboard, 108)  # Down: theme
                key_event(keyboard, 28)  # Enter opens theme choices.
                key_event(keyboard, key_right)  # dark -> white
                time.sleep(.5)
                capture('demo-settings-en-light')
                key_event(keyboard, 108)  # Send key
                key_event(keyboard, 108)  # Default input method
                key_event(keyboard, 108)  # Display mode
                key_event(keyboard, key_right)  # compact -> detailed
                key_event(keyboard, 108)  # About
                key_event(keyboard, 28)
                time.sleep(.4)
                capture('demo-about-en-light')
                key_event(keyboard, 1)  # About -> settings, retain selection.
                time.sleep(.3)
                key_event(keyboard, 5)  # 4: home
                time.sleep(.5)
                capture('demo-home-en-light')
                key_event(keyboard, 8)  # 7: settings
                time.sleep(.3)
                key_event(keyboard, 28)  # Enter opens language choices.
                key_event(keyboard, key_right)  # English -> system
                time.sleep(.3)
                key_event(keyboard, 28)  # Enter opens language choices.
                key_event(keyboard, key_right)  # system -> Chinese
                time.sleep(.3)
                key_event(keyboard, 108)
                key_event(keyboard, key_left)  # white -> dark
                time.sleep(.5)
                capture('demo-settings-zh-dark')
                preferences = json.loads((config / 'kimi-remote/preferences.json').read_text())
                if preferences != {'language': 'zh', 'theme': 'dark', 'send_key': 'enter',
                                   'input_method': 'english', 'display_mode': 'detailed',
                                   'session_modes': {}, 'last_session_config': {}}:
                    raise RuntimeError('Keyboard settings did not persist')
                key_event(keyboard, 108)  # Down: send key
                key_event(keyboard, key_right)  # Enter -> Ctrl+Enter
                time.sleep(.3)
                if json.loads((config / 'kimi-remote/preferences.json').read_text())['send_key'] != 'ctrl_enter':
                    raise RuntimeError('Send key setting did not change')
                capture('demo-settings-send-key')
                key_event(keyboard, 28)  # Enter opens the send-key choices.
                key_event(keyboard, key_left)  # Restore default Enter sending.
                time.sleep(.3)
                key_event(keyboard, 108)  # Default input method
                key_event(keyboard, key_right)  # English -> pinyin
                key_event(keyboard, 28)  # Enter opens the input choices.
                key_event(keyboard, key_left)  # pinyin -> English
                key_event(keyboard, 108)  # Display mode
                key_event(keyboard, key_left)  # detailed -> compact
                key_event(keyboard, key_right)  # compact -> detailed
                key_event(keyboard, 108)  # About
                key_event(keyboard, 28)  # Open About.
                time.sleep(.4)
                capture('demo-about-zh-dark')
                key_event(keyboard, 1)
                time.sleep(.3)
                if json.loads((config / 'kimi-remote/preferences.json').read_text()) != preferences:
                    raise RuntimeError('About changed preferences')
                report(preferences=preferences)
                key_event(keyboard, 5)
                time.sleep(.5)
                capture('demo-home-zh-dark')
                key_event(keyboard, 1)
                time.sleep(2)
                if process.poll() is not None:
                    raise RuntimeError('Short Escape unexpectedly closed the app')
                key_event(keyboard, 28)  # Enter: device -> sessions
                time.sleep(1)
                capture('demo-sessions')
                key_event(keyboard, 108)
                key_event(keyboard, 108)  # Third synthetic session
                key_event(keyboard, 9)  # 8: delete confirmation
                time.sleep(.5)
                capture('demo-delete-confirm')
                key_event(keyboard, 1)  # ESC cancels
                time.sleep(.3)
                key_event(keyboard, 9)
                key_event(keyboard, 28)  # Delete synthetic data only
                time.sleep(1)
                capture('demo-sessions-after-delete')
                key_event(keyboard, 7)  # 6: remote folder picker
                time.sleep(1)
                capture('demo-directory-home')
                key_event(keyboard, 28)  # project
                time.sleep(1)
                capture('demo-directories')
                key_event(keyboard, 28)  # apps subdirectory
                time.sleep(1)
                key_event(keyboard, 7)  # choose, without creating a session
                time.sleep(1)
                capture('demo-session-options')
                key_event(keyboard, 28)  # Enter directly creates the synthetic session.
                time.sleep(1)
                capture('demo-empty-session')
                key_event(keyboard, 7)  # Input is available immediately
                time.sleep(.5)
                capture('demo-empty-compose')
                key_event(keyboard, 1)  # Compose -> empty session
                time.sleep(.3)
                key_event(keyboard, 1)  # Session -> list
                time.sleep(.7)
                key_event(keyboard, 28)  # Enter: session -> conversation
                time.sleep(1)
                capture('demo-thread')
                key_event(keyboard, 10)  # 9: existing session config.
                time.sleep(.7)
                key_event(keyboard, key_right)  # Options page: direct next model.
                time.sleep(.5)
                capture('demo-options-direct-right')
                key_event(keyboard, key_left)  # Restore the original model.
                time.sleep(.5)
                capture('demo-options-direct-left')
                key_event(keyboard, 108)
                key_event(keyboard, key_right)  # high -> max
                key_event(keyboard, 108)
                key_event(keyboard, key_right)  # manual -> yolo
                time.sleep(.3)
                capture('demo-permission-choice')
                key_event(keyboard, 28)  # Enter directly saves and returns to the thread.
                time.sleep(.7)
                capture('demo-config-saved')
                key_event(keyboard, 1)
                key_event(keyboard, 103)  # Up: select the tool item
                key_event(keyboard, 28)  # Expand only this item
                time.sleep(.5)
                capture('demo-tool-expanded')
                key_event(keyboard, 108)  # Down: select Kimi's reply
                key_event(keyboard, 28)
                time.sleep(.5)
                before_page = body_pixels()
                capture('demo-thread-start')
                key_event(keyboard, 46)  # Bare C: scroll expanded text forward
                time.sleep(.5)
                assert body_pixels() != before_page, 'C did not change the visible conversation body'
                capture('demo-thread-expanded')
                key_event(keyboard, 44)  # Bare Z: scroll back without Fn
                time.sleep(.5)
                assert body_pixels() == before_page, 'Z did not restore the previous conversation body'
                capture('demo-thread-back')
                report(reading_keys='bare C/Z changed and restored rendered conversation text')
                key_event(keyboard, 28)  # Collapse reply again
                for _ in range(20):
                    key_event(keyboard, 33)  # Bare F: navigate to the top More row.
                time.sleep(.5)
                capture('demo-more')
                key_event(keyboard, 28)  # Load older history inline.
                time.sleep(1)
                capture('demo-history-collapsed')
                key_event(keyboard, 45)  # Bare X: select the older reply.
                key_event(keyboard, 28)
                time.sleep(.5)
                before_page = body_pixels()
                key_event(keyboard, 46)  # Bare C also works in REST history
                time.sleep(.5)
                assert body_pixels() != before_page, 'C did not change the visible history body'
                capture('demo-history')
                key_event(keyboard, 44)
                time.sleep(.5)
                assert body_pixels() == before_page, 'Z did not restore the previous history body'
                report(history_reading_keys='bare C/Z changed and restored rendered history text')
                key_event(keyboard, 6)  # 5: latest message and resume following.
                time.sleep(1)
                capture('demo-latest')
                key_event(keyboard, 8)  # Synthetic approval, default reject.
                time.sleep(.5)
                key_event(keyboard, 28)
                time.sleep(.7)
                capture('demo-stopped')
                key_event(keyboard, 7)
                time.sleep(1)
                for code in (20, 18, 31, 20, 5, 6, 7):  # test456, synthetic data only
                    key_event(keyboard, code)
                control_key(keyboard, 28)  # Ctrl+Enter must add a line, stay in editor.
                time.sleep(1)
                capture('demo-compose')
                control_key(keyboard, 57)  # Ctrl+Space: app-local pinyin
                time.sleep(1)
                for code in (49, 23, 35, 30, 24):  # nihao
                    key_event(keyboard, code)
                    time.sleep(.1)
                time.sleep(.5)
                capture('demo-pinyin')
                key_event(keyboard, key_right)  # Dynamic candidate page: next page.
                time.sleep(.5)
                capture('demo-pinyin-next')
                key_event(keyboard, key_left)  # Return to the first page.
                time.sleep(.5)
                capture('demo-pinyin-first-again')
                key_event(keyboard, 57)  # commit first candidate, never send
                time.sleep(.5)
                capture('demo-chinese')
                key_event(keyboard, 28)  # Enter sends this synthetic demo prompt only.
                time.sleep(.7)
                capture('demo-sent')
                memory = memory_snapshot(process)
                if any('webkit' in name.lower() for name in memory['processes']):
                    raise RuntimeError('Browser process found in native client')
                report(native_memory=memory)
            key_event(keyboard, 1, hold=.9)
            process.wait(timeout=8)
            if process.returncode != 0:
                raise RuntimeError(f'Long Escape exit code: {process.returncode}')
            report(mode=mode, long_escape='passed')
        finally:
            # Kill only the process group created by this check, including any
            # child that survived its compositor. Never touch desktops.
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=5)
            log = base / 'cache/kimi-remote/device.log'
            if log.exists():
                shutil.copyfile(log, output / f'{mode}.log')


def main():
    os.umask(0o077)
    for command in ('grim', 'wlr-randr', 'kimi-remote'):
        if not shutil.which(command):
            raise RuntimeError(f'Missing test command: {command}')
    output = Path.home() / '.cache/kimi-remote-deploy/verification'
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    active = subprocess.run(['systemctl', '--user', 'is-active', '--quiet', 'APPLaunch.service']).returncode == 0
    try:
        if active:
            run(['systemctl', '--user', 'stop', 'APPLaunch.service'])
        check_startup(output)
        check_mode('demo', output)
    finally:
        if active:
            run(['systemctl', '--user', 'start', 'APPLaunch.service'])
            run(['systemctl', '--user', 'is-active', '--quiet', 'APPLaunch.service'])
        report(launcher_restored=active)


if __name__ == '__main__':
    main()
