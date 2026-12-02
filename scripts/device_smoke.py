"""通过当前 Rust 进程持有的内屏和内置 evdev，测量真实绘制、按键和退出。"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import struct
import tempfile
import time

FRAME = 320*170*2
SERVICE = "APPLaunch.service"
TRACE = re.compile(r"\[startup\] stage=(\w+) boot_s=([\d.]+)")


def systemctl(*args, check=True):
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, timeout=20, check=check)


def wait_for(check, proc):
    deadline=time.monotonic()+15
    while time.monotonic()<deadline:
        result=check()
        if result:
            return result
        if proc.poll() is not None:
            raise RuntimeError("客户端提前退出")
        time.sleep(.012)
    raise RuntimeError("等待内屏状态超时")


def key_event(keyboard, code, hold=.08):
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


def one(binary, output, number, startup_only):
    with tempfile.TemporaryDirectory(prefix="kimirc-panel-") as tmp:
        base=Path(tmp)
        config=base/"config/kimi-remote"
        config.mkdir(mode=0o700, parents=True)
        (config/"preferences.json").write_text('{"language":"zh","theme":"dark"}')
        env=dict(os.environ, HOME=tmp, XDG_CONFIG_HOME=str(config.parent), XDG_CACHE_HOME=str(base/"cache"),
                 XDG_STATE_HOME=str(base/"state"), XDG_DATA_HOME=str(base/"data"))
        log=base/"stderr"
        with log.open("wb") as stream:
            launch=time.monotonic()
            proc=subprocess.Popen([binary,"--from-launcher","--demo"], env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=stream, start_new_session=True)
        def stage(tag):
            return wait_for(lambda:next((float(t) for k,t in TRACE.findall(log.read_text(errors="replace"))
                                         if k==tag),None),proc)
        try:
            painted=stage("input_ready")
            ready=stage("devices_painted")
            nodes=[]
            for fd in Path(f"/proc/{proc.pid}/fd").iterdir():
                try:
                    nodes.append(fd.resolve(strict=True))
                except OSError:
                    pass
            keyboard=Path(env.get("APPLAUNCH_LINUX_KEYBOARD_DEVICE") or "/dev/input/cardputer-zero-internal").resolve(strict=True)
            fb=next((p for p in nodes if p.parent==Path("/dev") and re.fullmatch(r"fb\d+",p.name)),None)
            if keyboard not in nodes or fb is None:
                raise RuntimeError("进程未同时持有内屏和内置键盘")
            def frame():
                with fb.open("rb", buffering=0) as stream:
                    value=stream.read(FRAME)
                if len(value)!=FRAME:
                    raise RuntimeError("内屏画面尺寸不符")
                return value
            home=frame()
            if len(set(home))<12:
                raise RuntimeError("首页缺少内容")
            key_time=time.monotonic()
            key_event(keyboard,8)
            response=stage("first_input_painted")
            settings=wait_for(lambda:(pixels if (pixels:=frame())!=home else None),proc)
            if number==0:
                (output/"home.rgb565").write_bytes(home)
                (output/"settings.rgb565").write_bytes(settings)
            if not startup_only:
                key_event(keyboard,1)
                wait_for(lambda:frame()==home,proc)
                key_event(keyboard,28)
                sessions=wait_for(lambda:(pixels if (pixels:=frame())!=home else None),proc)
                key_event(keyboard,28)
                wait_for(lambda:frame()!=sessions,proc)
                key_event(keyboard,7)
            key_event(keyboard,1,.85)
            if proc.wait(timeout=4)!=0:
                raise RuntimeError("长 ESC 未正常退出")
            return dict(process_to_frame_ms=round((painted-launch)*1000,3),
                        process_to_demo_devices_ms=round((ready-launch)*1000,3),
                        injected_key_to_settings_ms=round((response-key_time)*1000,3))
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary",type=Path,default=Path("/usr/bin/kimi-remote"))
    parser.add_argument("--output",type=Path,default=Path(os.getenv("XDG_CACHE_HOME") or Path.home()/".cache")/"kimi-remote-deploy/rust-verification")
    parser.add_argument("--runs",type=int,choices=range(1,11),default=3)
    parser.add_argument("--startup-only",action="store_true")
    args=parser.parse_args()
    if os.getuid()==0:
        raise SystemExit("请用运行启动器的普通用户执行")
    binary=args.binary.resolve(strict=True)
    with binary.open("rb") as f:
        elf=f.read(20)
    if elf[:6]!=b"\x7fELF\x02\x01" or int.from_bytes(elf[18:20],"little")!=183:
        raise SystemExit("需要 ARM64 Rust 可执行文件")
    os.umask(0o077)
    args.output.mkdir(mode=0o700, parents=True, exist_ok=True)
    active=systemctl("is-active","--quiet",SERVICE,check=False).returncode==0
    try:
        if active:
            systemctl("stop",SERVICE)
        timings=[one(binary,args.output,i,args.startup_only) for i in range(args.runs)]
    finally:
        if active:
            systemctl("start",SERVICE)
            systemctl("is-active","--quiet",SERVICE)
    (args.output/"timing.json").write_text(json.dumps(timings,indent=2)+"\n")
    print(json.dumps(dict(timings=timings,launcher_restored=active,mode="isolated_demo_evdev"),indent=2))


if __name__=="__main__":
    main()
