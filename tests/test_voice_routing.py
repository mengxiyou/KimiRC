"""Exercise PCM routing with isolated synthetic devices; never use the desktop microphone."""
from array import array
import asyncio
import io
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

from aiohttp import web
from aiohttp.test_utils import TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from deepseek_voice import DeepSeekKeyStore, VoiceSession
from voice_audio import VoiceError, alsa_device, capture, play


def tone(rate, channels, seconds):
    samples = array("h", (round(9000 * math.sin(2 * math.pi * 440 * i / rate))
                          for i in range(int(seconds * rate)) for _ in range(channels)))
    return samples.tobytes()


async def tone_blocks():
    data = tone(24000, 1, .45)
    for start in range(0, len(data), 731):
        yield data[start:start + 731]


class AudioRoutingTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.proc = self.root / "asound"
        self.proc.mkdir()
        (self.proc / "pcm").write_text("00-00: HDMI : playback 1\n"
                                      "02-03: CPU DAI : playback 1 : capture 0\n"
                                      "02-05: ES8389 HiFi : capture 1\n")
        (self.proc / "card2").mkdir()
        (self.proc / "card2/id").write_text("ES8389Audio\n")

    def test_codec_selection_by_function_and_fallback(self):
        self.assertEqual(alsa_device(False, self.proc), "plughw:2,3")
        self.assertEqual(alsa_device(True, self.proc), "plughw:2,5")
        (self.proc / "pcm").write_text("00-00: HDMI : playback 1\n")
        self.assertEqual(alsa_device(False, self.proc), "default")
        self.assertEqual(alsa_device(True, self.root / "absent"), "default")

    async def test_release_while_sound_server_is_opening_stops_immediately(self):
        endpoint = self.root / "pending"
        connected = asyncio.Event()
        clients = []
        def accepted(reader, writer):
            clients.append(writer)
            connected.set()
        server = await asyncio.start_unix_server(accepted, str(endpoint))
        async with server:
            with patch.dict(os.environ, {"PULSE_SERVER": "unix:" + str(endpoint)}):
                finish = asyncio.Event()
                recording = asyncio.create_task(capture(finish))
                try:
                    await asyncio.wait_for(connected.wait(), 2)
                    finish.set()
                    with self.assertRaisesRegex(VoiceError, "没有录到声音"):
                        await asyncio.wait_for(recording, 1)
                finally:
                    recording.cancel()
                    await asyncio.gather(recording, return_exceptions=True)
                    for client in clients:
                        client.close()
                        await client.wait_closed()

    def check_wav(self, data):
        with wave.open(io.BytesIO(data), "rb") as wav:
            self.assertEqual((wav.getframerate(), wav.getsampwidth(), wav.getnchannels()), (16000, 2, 1))
            samples = array("h", wav.readframes(wav.getnframes()))
        # The monitor can include leading/trailing silence. Count cycles only in the tone.
        loud = [i for i, sample in enumerate(samples) if abs(sample) > 1500]
        self.assertGreater(len(loud), 2000)
        signal = samples[loud[0]:loud[-1] + 1]
        frequency = sum(a < 0 <= b for a, b in zip(signal, signal[1:])) * 16000 / len(signal)
        self.assertAlmostEqual(frequency, 440, delta=12)

    @unittest.skipUnless(shutil.which("aplay") and shutil.which("arecord"), "Requires alsa-utils")
    async def test_alsa_converts_synthetic_48k_stereo_codec_both_ways(self):
        output, source = self.root / "out.raw", self.root / "in.raw"
        source.write_bytes(tone(48000, 2, 2))
        cfg = self.root / "alsa.conf"
        def config(file_args):
            return ('pcm.null { type null }\npcm.plughw { @args [ CARD DEV ] '
                    '@args.CARD { type integer } @args.DEV { type integer } type plug '
                    'slave { rate 48000 channels 2 format S16_LE pcm { type file slave.pcm "null" '
                    + file_args + ' format "raw" } } }\n')
        with patch.dict(os.environ, {"ALSA_CONFIG_PATH": str(cfg)}), \
             patch("voice_audio.pulse_server", return_value=None), \
             patch("voice_audio.alsa_device", side_effect=lambda rec: alsa_device(rec, self.proc)), \
             patch("voice_audio.MAX_SECONDS", 1):
            cfg.write_text(config(f'file "{output}"'))
            await asyncio.wait_for(play(tone_blocks()), 5)
            playback = array("h", output.read_bytes())
            self.assertGreaterEqual(len(playback), int(.44 * 48000 * 2))
            self.assertGreater(max(playback[0::2]), 2000)
            self.assertGreater(max(playback[1::2]), 2000)
            cfg.write_text(config(f'file "/dev/null" infile "{source}"'))
            self.check_wav(await asyncio.wait_for(capture(asyncio.Event()), 5))

    async def check_voice_loopback(self):
        requests, recordings = [], []
        async def speech(request):
            requests.append(request.path)
            return web.Response(body=tone(24000, 1, .45), content_type="audio/pcm")
        async def recognize(request):
            requests.append(request.path)
            part = await (await request.multipart()).next()
            recordings.append(bytes(await part.read()))
            return web.json_response({"text": "合成回环"})
        api = web.Application()
        api.router.add_post("/v1/tools/tts", speech)
        api.router.add_post("/v1/tools/asr", recognize)
        ready = asyncio.Event()
        capture_events, play_events = [], []
        def microphone_event(_, **event):
            capture_events.append(event)
            if event["state"] == "recording":
                ready.set()
        store = DeepSeekKeyStore(self.root / "isolated")
        store.save({"api_key": "synthetic-loopback"})
        # Two clients let the virtual microphone hear the very same playback stream.
        mic = VoiceSession(microphone_event, store=store)
        speaker = VoiceSession(lambda _, **event: play_events.append(event), store=store)
        async with TestServer(api, host="127.0.0.1") as fixture:
            with patch("deepseek_voice.API", str(fixture.make_url("")).rstrip("/")):
                try:
                    mic.command("record", 1)
                    await asyncio.wait_for(ready.wait(), 6)
                    speaker.command("speak", 1, "合成测试")
                    await asyncio.wait_for(speaker.task, 6)
                    self.assertEqual(play_events[-1]["state"], "done")
                    await asyncio.sleep(.2)
                    mic.command("finish", 1)
                    await asyncio.wait_for(mic.task, 4)
                    self.assertEqual(capture_events[-1].get("text"), "合成回环")
                finally:
                    await asyncio.gather(mic.close(), speaker.close())
        self.assertEqual(requests, ["/v1/tools/tts", "/v1/tools/asr"])
        self.check_wav(recordings[0])

    @unittest.skipUnless(shutil.which("pulseaudio") and shutil.which("aplay") and shutil.which("arecord"),
                         "Requires the PulseAudio test daemon and alsa-utils")
    async def test_shared_audio_plays_and_records_with_broken_alsa_default(self):
        endpoint = self.root / "native"
        cfg = self.root / "alsa.conf"
        cfg.write_text('pcm.!default { type hw card "MissingTestCard" }\n')
        env = {"HOME": str(self.root), "XDG_RUNTIME_DIR": str(self.root), "XDG_CONFIG_HOME": str(self.root / "config"),
               "PULSE_SERVER": "unix:" + str(endpoint), "PULSE_SINK": "fixture",
               "PULSE_SOURCE": "fixture.monitor", "ALSA_CONFIG_PATH": str(cfg)}
        with patch.dict(os.environ, env):
            server = await asyncio.create_subprocess_exec(
                "pulseaudio", "-n", "--daemonize=no", "--use-pid-file=no", "--exit-idle-time=-1",
                "-L", f"module-native-protocol-unix socket={endpoint} auth-anonymous=1",
                "-L", "module-null-sink sink_name=fixture rate=48000 channels=2",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            try:
                async with asyncio.timeout(5):
                    while not endpoint.is_socket():
                        self.assertIsNone(server.returncode, "Isolated sound server did not start")
                        await asyncio.sleep(.02)
                for tool, rate in (("aplay", 24000), ("arecord", 16000)):
                    old = await asyncio.create_subprocess_exec(
                        tool, "-q", "-t", "raw", "-f", "S16_LE", "-c", "1", "-r", str(rate),
                        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.DEVNULL)
                    self.assertNotEqual(await asyncio.wait_for(old.wait(), 3), 0)
                await self.check_voice_loopback()
            finally:
                if server.returncode is None:
                    server.terminate()
                await server.wait()
