"""让 Rust 录放进程在独立的 PulseAudio 空设备上交换合成测试音。"""
import argparse
import asyncio
from array import array
from contextlib import AsyncExitStack, asynccontextmanager
import math
import os
from pathlib import Path
import shlex
import tempfile


@asynccontextmanager
async def process(args, env, **pipes):
    child = await asyncio.create_subprocess_exec(*args, env=env, **pipes)
    try:
        yield child
    finally:
        if child.returncode is None:
            child.kill()
            await child.communicate()
        else:
            await child.wait()


async def check(program, root):
    socket = root / "native"
    env = dict(os.environ, HOME=str(root), XDG_RUNTIME_DIR=str(root),
               XDG_CONFIG_HOME=str(root), PULSE_SERVER="unix:" + str(socket),
               PULSE_RUNTIME_PATH=str(root), PULSE_STATE_PATH=str(root), PULSE_COOKIE=str(root / "cookie"),
               PULSE_SINK="fixture", PULSE_SOURCE="fixture.monitor")
    null, pipe = asyncio.subprocess.DEVNULL, asyncio.subprocess.PIPE
    async with AsyncExitStack() as stack:
        server = await stack.enter_async_context(process([
            "pulseaudio", "-n", "--daemonize=no", "--use-pid-file=no", "--exit-idle-time=-1",
            "-L", f"module-native-protocol-unix socket={socket} auth-anonymous=1",
            "-L", "module-null-sink sink_name=fixture rate=48000 channels=2",
        ], env, stdout=null, stderr=null))
        while not socket.is_socket():
            if server.returncode is not None:
                raise RuntimeError("测试用音频服务启动失败")
            await asyncio.sleep(.02)
        recorder = await stack.enter_async_context(process(
            program + ["--pulse-record"], env, stdin=null, stdout=pipe))
        assert await recorder.stdout.readexactly(1) == b"R"
        playback = await stack.enter_async_context(process(
            program + ["--pulse-play"], env, stdin=pipe, stdout=pipe))
        assert await playback.stdout.readexactly(1) == b"R"
        # 24 kHz playback and 16 kHz capture share the private 48 kHz monitor.
        frequencies = (440, 880)
        data = array("h", (round(9000 * math.sin(2 * math.pi * hz * n / 24000))
                           for hz in frequencies for n in range(12000)))
        await playback.communicate(data.tobytes())
        assert playback.returncode == 0
        await asyncio.sleep(.30)
        recorder.terminate()
        pcm, _ = await recorder.communicate()
        samples = array("h", pcm)
        active = [i for i, sample in enumerate(samples) if abs(sample) > 1500]
        assert len(active) > 10000, "录音未收到测试音"
        rates = []
        for i in range(len(frequencies)):
            start = active[0] + i * 8000 + 1200
            section = samples[start:start + 4800]
            assert len(section) == 4800
            rate = sum(a < 0 <= b for a, b in zip(section, section[1:])) * 16000 / len(section)
            assert abs(rate - frequencies[i]) < 12, (rate, frequencies[i])
            rates.append(round(rate, 1))
        print(f"24 kHz → 48 kHz → 16 kHz; {rates[0]} Hz, {rates[1]} Hz")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--prefix", default="", help="可选 qemu-user 命令及参数")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="kimirc-audio-") as tmp:
        command = shlex.split(args.prefix) + [str(args.binary.resolve(strict=True))]
        asyncio.run(asyncio.wait_for(check(command, Path(tmp)), 18))
