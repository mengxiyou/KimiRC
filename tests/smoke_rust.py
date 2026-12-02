"""通过真实 Rust 入口验证 framebuffer、evdev、SDL 与首屏时序。所有账号和画面均为合成数据。"""
import argparse
import contextlib
import json
import os
from pathlib import Path
import re
import shlex
import signal
import socket
import statistics
import struct
import subprocess
import tempfile
import threading
import time
from PIL import Image, ImageGrab

SIZE = (320, 170)
NBYTES = 320 * 170 * 2
ROOT = Path(__file__).resolve().parents[1]
RX = re.compile(r"stage=(\w+) boot_s=([\d.]+)")
PACK = struct.Struct("=qqHHi")


def until(check, timeout=12):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = check()
        if result:
            return result
        time.sleep(.008)
    raise AssertionError(f"等待超时 {check}")


class Fixture:
    def __init__(self, base, program, language, theme, auth, demo, proxy=None):
        self.root = Path(base)
        self.fb = self.root / "panel.rgb565"
        self.fb.write_bytes(bytes(NBYTES))
        fifo = self.root / "keyboard"
        os.mkfifo(fifo)
        self.keys = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
        config = self.root / "config/kimi-remote"
        config.mkdir(parents=True)
        (self.root / "runtime").mkdir(mode=0o700)
        (config / "preferences.json").write_text(json.dumps(dict(theme=theme, language=language)))
        if auth:
            assert proxy, "合成账号只在断网命名空间内使用"
            client = "cardputer-" + "a" * 32
            (config / "native-auth.json").write_text(json.dumps(dict(client_id=client,
                access_token="synthetic-access", refresh_token="synthetic-refresh", expires_at=time.time()+7200)))
            if auth == "cached":
                (config / "device-preview.json").write_text(json.dumps(dict(client_id=client, saved_at=time.time(),
                    devices=[dict(device_id="offline-fixture", alias="Cached workstation", platform="Demo")])))
        self.env = dict(os.environ, HOME=str(self.root), XDG_CONFIG_HOME=str(config.parent),
                        XDG_RUNTIME_DIR=str(self.root/"runtime"), XDG_CACHE_HOME=str(self.root/"cache"),
                        XDG_DATA_HOME=str(self.root/"data"), XDG_STATE_HOME=str(self.root/"state"),
                        LANG="C.UTF-8", LANGUAGE=language)
        if proxy:
            self.env.update({k: proxy for k in ("ALL_PROXY","all_proxy","HTTPS_PROXY","https_proxy","HTTP_PROXY","http_proxy")})
            self.env.update(NO_PROXY="", no_proxy="")
        self.log = self.root / "stderr"
        self.launch = time.monotonic()
        args = program + ["--simulate-panel", base] + (["--demo"] if demo else [])
        with self.log.open("wb") as output:
            self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=output, env=self.env)
        self.frame_time = self.stage("input_ready")

    def stage(self, name):
        def find():
            text = self.log.read_text(errors="replace")
            for mark, elapsed in RX.findall(text):
                if name == mark:
                    return float(elapsed)
            assert self.proc.poll() is None, text
        return until(find)

    def write(self, code, value):
        os.write(self.keys, PACK.pack(0,0,1,code,value))

    def press(self, code):
        self.write(code,1)
        self.write(code,0)

    def image(self):
        return Image.frombytes("RGB", SIZE, self.fb.read_bytes(), "raw", "BGR;16")

    def change(self, action):
        before = self.fb.read_bytes()
        action()
        until(lambda: self.fb.read_bytes() != before)
        time.sleep(.025)
        return self.image()

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        os.close(self.keys)


@contextlib.contextmanager
def panel(program, lang="en", theme="dark", auth=None, demo=False, proxy=None):
    with tempfile.TemporaryDirectory(prefix="kimirc-rust-") as temp:
        instance = Fixture(temp, program, lang, theme, auth, demo, proxy)
        try:
            yield instance
        finally:
            instance.close()


def demo_pages(program, output):
    for lang in ("zh","en"):
        for theme in ("dark","light"):
            with panel(program, lang, theme, demo=True) as p:
                p.stage("devices_painted")
                suffix = f"{lang}-{theme}.png"
                p.image().save(output/("home-"+suffix))
                settings = p.change(lambda:p.press(8))
                settings.save(output/("settings-"+suffix))
                p.change(lambda:p.press(46))  # 裸 C / Z 修改、恢复同一项设置
                p.change(lambda:p.press(44))
                assert p.image().tobytes() == settings.tobytes()
                p.change(lambda:p.press(1))  # 短 ESC 后重新进入设备
                p.change(lambda:p.press(28))
                p.change(lambda:p.press(28))
                selected_color = settings.getpixel((1, 28))
                until(lambda: p.image().getpixel((1, 84)) == selected_color)
                p.image().save(output/("thread-"+suffix))
                p.change(lambda:p.press(28))
                body = (4, 51, 312, 112)
                original = p.image().crop(body).tobytes()
                p.change(lambda:p.press(46))
                assert p.image().crop(body).tobytes() != original, "裸 C 没有翻动消息正文"
                p.change(lambda:p.press(44))
                assert p.image().crop(body).tobytes() == original, "裸 Z 没有恢复消息正文"
                p.change(lambda:p.press(7))
                p.change(lambda:p.press(11))
                draft=p.image().tobytes()
                p.write(29,1); p.write(57,1); p.write(57,2); p.write(29,0); p.write(57,0)
                for code in (49,23,35,30,24):
                    p.press(code)
                time.sleep(.15)
                ime=p.image()
                assert ime.tobytes()!=draft, "候选页没有出现"
                ime.save(output/("pinyin-"+suffix))
                choices = (0, 123, 320, 145)
                first = ime.crop(choices).tobytes()
                p.change(lambda:p.press(46))
                assert p.image().crop(choices).tobytes() != first, "裸 C 没有翻动候选"
                p.change(lambda:p.press(44))
                assert p.image().crop(choices).tobytes() == first, "裸 Z 没有恢复候选"
                p.change(lambda:p.press(57))
                p.image().save(output/("draft-"+suffix))
                p.write(1,1)
                p.proc.wait(timeout=4)
                assert p.proc.returncode==0
                assert not any(p.fb.read_bytes()), "退出后遗留旧帧"


@contextlib.contextmanager
def stalled_proxy():
    # Run only inside bwrap --unshare-net. Accept CONNECT and leave it pending.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1",0))
        listener.listen(8)
        listener.settimeout(.1)
        stop, hit = threading.Event(), threading.Event()
        peers = []
        def serve():
            while not stop.is_set():
                try:
                    client, _ = listener.accept()
                except TimeoutError:
                    continue
                peers.append(client)
                hit.set()
        thread = threading.Thread(target=serve)
        thread.start()
        try:
            yield f"http://127.0.0.1:{listener.getsockname()[1]}", hit
        finally:
            stop.set()
            thread.join()
            for peer in peers:
                peer.close()


def startup(program, output, isolated, runs, language):
    rows=[]
    scenarios = ("login","uncached","cached") if isolated else ("login",)
    with (stalled_proxy() if isolated else contextlib.nullcontext((None,None))) as (proxy,hit):
        for scenario in scenarios:
            auth = None if scenario == "login" else scenario
            # Capture the resting home separately so every timed key has the same start condition.
            with panel(program, lang=language, auth=auth, proxy=proxy) as p:
                if scenario == "cached":
                    p.stage("cached_devices_painted")
                elif scenario == "login":
                    p.stage("login_painted")
                p.image().save(output / (scenario + ".png"))
                settings = p.change(lambda: p.press(8))
                settings.save(output / (scenario + "-settings.png"))
                if scenario == "cached":
                    p.change(lambda: p.press(1))
                    body = p.image().crop((0, 23, 320, 120)).tobytes()
                    p.change(lambda: p.press(28))
                    assert body == p.image().crop((0, 23, 320, 120)).tobytes(), "未刷新前打开了缓存设备"
            for index in range(runs):
                if hit: hit.clear()
                with panel(program, lang=language, auth=auth, proxy=proxy) as p:
                    frame=p.frame_time
                    started=time.monotonic()
                    p.press(8)
                    response=p.stage("first_input_painted")
                    settings=p.image()
                    assert settings.tobytes()==Image.open(output/"login-settings.png").convert("RGB").tobytes(), "按键后未画出设置页"
                    if scenario!="login":
                        assert hit.wait(5), "代理没有收到连接"
                        assert "stage=devices_painted " not in p.log.read_text()
                        time.sleep(.12)
                        assert settings.tobytes()==p.image().tobytes(), "后台任务打断设置页"
                    rows.append(dict(scenario=scenario, language=language, launch_to_frame_ms=round((frame-p.launch)*1000,3),
                                     input_to_paint_ms=round((response-started)*1000,3),
                                     launch_to_settings_ms=round((response-p.launch)*1000,3)))
                    if index==0 and scenario=="login":
                        replacement=b"\x41\x5a"*(NBYTES//2)
                        p.fb.write_bytes(replacement)
                        p.proc.terminate()
                        p.proc.wait(timeout=4)
                        assert p.fb.read_bytes()==replacement, "退出时覆盖了下一任的画面"
    (output/"timing.json").write_text(json.dumps(rows,indent=2)+"\n")
    for key in scenarios:
        values=[r["launch_to_frame_ms"] for r in rows if r["scenario"]==key]
        print(key, f"n={len(values)} min/median/max ms", min(values), statistics.median(values), max(values))


def desktop(program, output):
    with tempfile.TemporaryDirectory(prefix="kimirc-sdl-") as tmp:
        env=dict(os.environ, HOME=tmp, XDG_CONFIG_HOME=tmp, XDG_CACHE_HOME=tmp, SDL_VIDEODRIVER="x11", SDL_RENDER_DRIVER="software")
        with subprocess.Popen(program+["--desktop","--demo"],env=env,stderr=subprocess.DEVNULL) as proc:
            try:
                def window():
                    p=subprocess.run(["xdotool","search","--name","^KimiRC$"],capture_output=True,text=True)
                    return p.stdout.splitlines()[-1] if p.stdout.strip() else None
                wid=until(window)
                subprocess.run(["xdotool","windowfocus",wid],check=True)
                time.sleep(.2)
                def snap():
                    geometry=subprocess.check_output(["xdotool","getwindowgeometry","--shell",wid],text=True)
                    parts=dict(row.split("=",1) for row in geometry.splitlines() if "=" in row)
                    x,y,w,h=[int(parts[k]) for k in ("X","Y","WIDTH","HEIGHT")]
                    assert (w,h)==SIZE
                    return ImageGrab.grab((x,y,x+w,y+h),xdisplay=os.environ["DISPLAY"])
                home=snap()
                home.save(output/"desktop-home.png")
                subprocess.run(["xdotool","key","7"],check=True)
                until(lambda:snap().tobytes()!=home.tobytes())
                snap().save(output/"desktop-settings.png")
            finally:
                proc.send_signal(signal.SIGTERM)
                proc.wait(timeout=4)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary",type=Path)
    parser.add_argument("--prefix", default="", help="可选 qemu-user 程序及参数")
    parser.add_argument("--output",type=Path,default=ROOT/"build/smoke/rust")
    parser.add_argument("--timing-only",action="store_true")
    parser.add_argument("--isolated",action="store_true",help="为合成账号场景创建独立网络命名空间")
    parser.add_argument("--runs",type=int,default=3)
    parser.add_argument("--startup-lang", choices=("zh", "en"), default="zh")
    args=parser.parse_args()
    if args.isolated and "KIMIRC_SMOKE_NETNS" not in os.environ:
        import sys
        subprocess.run(["bwrap","--die-with-parent","--unshare-net","--bind","/","/","--dev","/dev","--proc","/proc","--setenv",
                        "KIMIRC_SMOKE_NETNS",os.readlink("/proc/self/ns/net"),sys.executable,*sys.argv],check=True)
        if not args.timing_only and not args.prefix and os.environ.get("DISPLAY"):
            desktop([str(args.binary.resolve())], args.output)
        raise SystemExit()
    if args.isolated:
        assert os.readlink("/proc/self/ns/net")!=os.environ["KIMIRC_SMOKE_NETNS"]
    program=shlex.split(args.prefix)+[str(args.binary.resolve(strict=True))]
    args.output.mkdir(exist_ok=True,parents=True)
    startup(program,args.output,args.isolated,args.runs,args.startup_lang)
    if not args.timing_only:
        demo_pages(program,args.output)
        if not args.isolated and not args.prefix and os.environ.get("DISPLAY"):
            desktop(program,args.output)
