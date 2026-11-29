"""Shared system audio, with an ALSA fallback for the Cardputer codec."""
import asyncio
from contextlib import asynccontextmanager
import errno
import io
import os
from pathlib import Path
import re
import signal
import sys
import wave


CAPTURE_RATE = 16000
PLAYBACK_RATE = 24000
MAX_SECONDS = 120
MAX_PCM = CAPTURE_RATE * 2 * MAX_SECONDS


class VoiceError(Exception):
    """An application-owned message safe to show on the device."""


async def reap(process, diagnostics=None):
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    if process.stdin:
        process.stdin.close()
    drains = [process.wait()]
    if process.stdout:
        drains.append(process.stdout.read())
    if diagnostics is not None:
        async def finish_diagnostic():
            await asyncio.gather(diagnostics, return_exceptions=True)
            if diagnostics.cancelled():
                await process.stderr.read()
        drains.append(finish_diagnostic())
    # Controller shutdown may already have cancelled the diagnostic reader.
    # Still wait for the child and drain stdout before the network loop closes.
    await asyncio.gather(*drains, return_exceptions=True)


def pulse_server():
    if os.environ.get("PULSE_SERVER"):
        return os.environ["PULSE_SERVER"]
    user_runtime = Path("/run/user") / str(os.getuid())
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR") or user_runtime)
    pulse = Path(os.environ.get("PULSE_RUNTIME_PATH") or runtime / "pulse")
    for endpoint in (pulse / "native", user_runtime / "pulse/native"):
        if endpoint.is_socket():
            return "unix:" + str(endpoint)
    return None


def alsa_device(record, proc=Path("/proc/asound")):
    direction = "capture" if record else "playback"
    try:
        lines = (proc / "pcm").read_text().splitlines()
    except OSError:
        return "default"
    for line in lines:
        pcm = re.match(r"(\d+)-(\d+):", line)
        if not pcm or not re.search(rf"\b{direction}\s+[1-9]\d*\b", line):
            continue
        card, device = map(int, pcm.groups())
        try:
            name = (proc / f"card{card}" / "id").read_text()
        except OSError:
            name = ""
        if "es8389" in (name + line).lower():
            return f"plughw:{card},{device}"
    return "default"


def audio_error(record, reason):
    messages = {
        errno.EBUSY: ("扬声器被占用，请稍后重试", "麦克风被占用，请稍后重试"),
        errno.EACCES: ("没有扬声器访问权限", "没有麦克风访问权限"),
        errno.ENODEV: ("未找到播放设备", "未找到录音设备"),
        errno.EINVAL: ("播放设备不支持音频格式", "录音设备不支持音频格式"),
        errno.ETIMEDOUT: ("播放设备超时", "录音设备超时"),
        errno.ENOTCONN: ("系统音频服务已断开", "系统音频服务已断开"),
    }
    return VoiceError(messages.get(reason, ("扬声器不可用，请检查音频设备",
                                            "麦克风不可用，请检查音频设备"))[record])


async def read_diagnostic(stream):
    # Drain warnings even during a long stream. Only fixed categories leave this module.
    tail = b""
    while block := await stream.read(2048):
        tail = (tail + block)[-4096:]
    return tail.lower()


def alsa_reason(detail):
    for reason, markers in (
        (errno.EACCES, (b"permission denied", b"operation not permitted")),
        (errno.EBUSY, (b"device or resource busy",)),
        (errno.ENODEV, (b"no such file or directory", b"no such device", b"cannot find card", b"unknown pcm")),
        (errno.EINVAL, (b"not available", b"invalid argument", b"unable to install hw params")),
        (errno.ENOTCONN, (b"connection refused", b"connection terminated")),
    ):
        if any(marker in detail for marker in markers):
            return reason
    return errno.EIO


async def pulse_open_reason(process, finish):
    marker = asyncio.create_task(process.stdout.read(1))
    released = asyncio.create_task(finish.wait()) if finish is not None else None
    waiting = (marker, released) if released else (marker,)
    try:
        async with asyncio.timeout(4):
            done, _ = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
            if released in done:
                raise VoiceError("没有录到声音，请重试")
            if marker.result() == b"R":
                return 0
            return await process.wait() or errno.EIO
    except TimeoutError:
        return errno.ETIMEDOUT
    finally:
        for task in waiting:
            task.cancel()
        await asyncio.gather(*waiting, return_exceptions=True)


@asynccontextmanager
async def audio_stream(record, finish=None):
    direction = "record" if record else "play"
    rate = CAPTURE_RATE if record else PLAYBACK_RATE
    stdin = asyncio.subprocess.DEVNULL if record else asyncio.subprocess.PIPE
    process = diagnostics = None
    try:
        if finish is not None and finish.is_set():
            raise VoiceError("没有录到声音，请重试")
        server = pulse_server()
        if server:
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-I", str(Path(__file__).with_name("pulse_pcm.py")), direction,
                str(rate), str(MAX_SECONDS), stdin=stdin, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, env={**os.environ, "PULSE_SERVER": server})
            reason = await pulse_open_reason(process, finish)
            if not reason:
                print(f"[voice] {direction} backend=pulse", file=sys.stderr, flush=True)
                yield process, None
                return
            print(f"[voice] {direction} pulse open errno={reason}", file=sys.stderr, flush=True)
            if reason not in (errno.ENOSYS, errno.ENOTCONN, errno.ENODEV, errno.ETIMEDOUT):
                raise audio_error(record, reason)
            await reap(process)
            process = None
        if finish is not None and finish.is_set():
            raise VoiceError("没有录到声音，请重试")
        device = alsa_device(record)
        print(f"[voice] {direction} backend=alsa pcm={device}", file=sys.stderr, flush=True)
        command = ["arecord" if record else "aplay", "-q", "-N", "-D", device, "-t", "raw",
                   "-f", "S16_LE", "-c", "1", "-r", str(rate)]
        if record:
            command.extend(["-d", str(MAX_SECONDS)])
        process = await asyncio.create_subprocess_exec(
            *command, stdin=stdin, stdout=asyncio.subprocess.PIPE if record else asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE, env={**os.environ, "LC_ALL": "C"})
        diagnostics = asyncio.create_task(read_diagnostic(process.stderr))
        yield process, diagnostics
    finally:
        if process is not None:
            await reap(process, diagnostics)


async def check_exit(process, diagnostics, record, stopped=False):
    try:
        code = await asyncio.wait_for(process.wait(), 3 if record else 10)
    except TimeoutError:
        raise audio_error(record, errno.ETIMEDOUT) from None
    if not code:
        return
    backend = "alsa" if diagnostics is not None else "pulse"
    reason = alsa_reason(await diagnostics) if diagnostics is not None else code
    if stopped and (code in (-signal.SIGINT, 128 + signal.SIGINT) or
                    (backend == "alsa" and code == 1 and reason == errno.EIO)):
        return
    print(f"[voice] {'record' if record else 'play'} {backend} exit={code} errno={reason}",
          file=sys.stderr, flush=True)
    raise audio_error(record, reason)


async def capture(finish, on_ready=None):
    async with audio_stream(True, finish) as (process, diagnostics):
        if finish.is_set():
            raise VoiceError("没有录到声音，请重试")
        pcm = bytearray()
        async def collect():
            while block := await asyncio.wait_for(process.stdout.read(32768), 4):
                if not pcm and on_ready is not None:
                    on_ready()
                if len(pcm) + len(block) > MAX_PCM:
                    raise VoiceError("录音超出时长限制")
                pcm.extend(block)

        reader = asyncio.create_task(collect())
        stop = asyncio.create_task(finish.wait())
        try:
            done, _ = await asyncio.wait((reader, stop), timeout=MAX_SECONDS + 5,
                                         return_when=asyncio.FIRST_COMPLETED)
            if not done:
                raise VoiceError("录音设备超时")
            stopped = stop in done and not reader.done()
            if stopped and process.returncode is None:
                try:
                    process.send_signal(signal.SIGINT)
                except ProcessLookupError:
                    pass
            await asyncio.wait_for(reader, 3)
            await check_exit(process, diagnostics, True, stopped)
        except TimeoutError:
            raise VoiceError("录音设备超时") from None
        finally:
            reader.cancel()
            stop.cancel()
            await asyncio.gather(reader, stop, return_exceptions=True)
    if not pcm or len(pcm) % 2:
        raise VoiceError("没有录到声音，请重试")
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, CAPTURE_RATE, 0, "NONE", ""))
        wav.writeframes(pcm)
    return output.getvalue()


async def play(blocks):
    try:
        async with audio_stream(False) as (process, diagnostics):
            async for block in blocks:
                try:
                    process.stdin.write(block)
                    await asyncio.wait_for(process.stdin.drain(), 10)
                except (BrokenPipeError, ConnectionResetError):
                    await check_exit(process, diagnostics, False)
                    raise audio_error(False, errno.EPIPE) from None
                except TimeoutError:
                    raise audio_error(False, errno.ETIMEDOUT) from None
            process.stdin.close()
            await check_exit(process, diagnostics, False)
    finally:
        await blocks.aclose()
