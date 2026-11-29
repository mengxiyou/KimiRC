import asyncio
import io
import os
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from deepseek_voice import DeepSeekKeyStore, VoiceSession
from auth_store import AuthStore


class LocalVoiceTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.calls = []
        self.events = []
        self.status = 200
        self.audio = b"\x01\x00" * 240
        self.recorded = None
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self.respond)
        self.server = TestServer(app, host="127.0.0.1")
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        self.enterContext(patch("deepseek_voice.API", str(self.server.make_url("")).rstrip("/")))
        self.store = DeepSeekKeyStore(self.root / "config")
        self.voice = VoiceSession(lambda kind, **ev: self.events.append(ev), store=self.store)
        self.addAsyncCleanup(self.voice.close)
        self.enterContext(patch("voice_audio.pulse_server", return_value=None))
        self.enterContext(patch("voice_audio.alsa_device", return_value="default"))
        self.enterContext(patch.dict(os.environ, {"PATH": str(self.root) + os.pathsep + os.environ["PATH"],
                                                  "VOICE_TEST_DIRECTORY": str(self.root)}))
        self.executable("aplay", """
import sys, os
from pathlib import Path
assert sys.argv[1:] == ['-q','-N','-D','default','-t','raw','-f','S16_LE','-c','1','-r','24000']
Path(os.environ['VOICE_TEST_DIRECTORY'], 'played').write_bytes(sys.stdin.buffer.read())
""")
        self.executable("arecord", """
import os, sys, signal, time
from pathlib import Path
assert sys.argv[1:] == ['-q','-N','-D','default','-t','raw','-f','S16_LE','-c','1','-r','16000','-d','120']
signal.signal(signal.SIGINT, lambda *_: sys.exit(0))
sys.stdout.buffer.write(b'\\x02\\x00' * 1600)
sys.stdout.buffer.flush()
Path(os.environ['VOICE_TEST_DIRECTORY'], 'mic').write_text(str(os.getpid()))
time.sleep(20)
""")

    def executable(self, name, body):
        path = self.root / name
        path.write_text("#!" + sys.executable + "\n" + body)
        path.chmod(0o700)

    async def respond(self, request):
        self.calls.append((request.path, request.headers.get("Authorization")))
        if self.status == 302:
            raise web.HTTPFound("/unexpected")
        if self.status != 200:
            return web.Response(status=self.status, text="private synthetic server detail")
        if request.path == "/models":
            return web.json_response({"object": "list", "data": []})
        if request.path == "/v1/tools/tts":
            body = await request.json()
            self.assertEqual(set(body), {"text", "format", "filter_markdown"})
            self.assertEqual(body["format"], "pcm")
            self.parts.append(body["text"])
            return web.Response(body=self.audio, content_type="audio/pcm")
        if request.path == "/v1/tools/asr":
            reader = await request.multipart()
            part = await reader.next()
            self.assertEqual((part.name, part.filename), ("file", "dictation.wav"))
            self.recorded = bytes(await part.read())
            self.assertIsNone(await reader.next())
            return web.json_response({"text": " 合成听写 ", "duration_ms": 100, "request_id": "fixture"})
        self.fail("Unexpected API path")

    async def action(self, name, value=None):
        self.voice.command(name, len(self.events) + 1, value)
        await asyncio.wait_for(self.voice.task, 5)
        return self.events[-1]

    async def wait_mic(self):
        async with asyncio.timeout(3):
            while not (self.root / "mic").is_file():
                await asyncio.sleep(.01)

    async def test_verify_atomic_save_clear_and_no_redirects(self):
        kimi = AuthStore(self.store.directory)
        kimi.save({"access_token": "kimi-demo", "refresh_token": "refresh-demo", "expires_at": 100})
        self.assertEqual((await self.action("verify", "test-local-only"))["state"], "verified")
        self.assertEqual(self.store.key(), "test-local-only")
        self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.store.directory.stat().st_mode & 0o777, 0o700)
        for status in (401, 302):
            self.status = status
            result = await self.action("verify", "local-replacement")
            self.assertEqual(result["state"], "error")
            self.assertNotIn("private synthetic", result["message"])
            self.assertEqual(self.store.key(), "test-local-only")
        self.assertEqual([path for path, _ in self.calls], ["/models"] * 3)
        self.store.clear()
        self.assertEqual(kimi.load()["access_token"], "kimi-demo")
        self.assertEqual((await self.action("record"))["state"], "error")
        self.assertFalse((self.root / "mic").exists())

    async def test_selected_text_to_contiguous_pcm_and_invalid_audio(self):
        self.store.save({"api_key": "test-local-only"})
        self.parts = []
        text = "合成消息。" * 1600
        self.assertEqual((await self.action("speak", text))["state"], "done")
        self.assertEqual("".join(self.parts), text)
        self.assertGreater(len(self.parts), 1)
        self.assertTrue(all(len(p) <= 6000 for p in self.parts))
        self.assertEqual((self.root / "played").read_bytes(), self.audio * len(self.parts))
        self.assertTrue(all(c == ("/v1/tools/tts", "Bearer test-local-only") for c in self.calls))
        self.audio = b"x"
        self.assertEqual((await self.action("speak", "fixture"))["state"], "error")

    async def test_finish_uploads_one_wav_and_returns_text(self):
        self.store.save({"api_key": "test-local-only"})
        self.voice.command("record", 13)
        # Release after the app receives samples, as signalled to the editor.
        async with asyncio.timeout(5):
            while not any(e["state"] == "recording" for e in self.events):
                await asyncio.sleep(.01)
        self.voice.command("finish", 13)
        await asyncio.wait_for(self.voice.task, 5)
        self.assertEqual(self.calls, [("/v1/tools/asr", "Bearer test-local-only")])
        with wave.open(io.BytesIO(self.recorded)) as wav:
            self.assertEqual((wav.getframerate(), wav.getnchannels(), wav.getsampwidth()), (16000, 1, 2))
            self.assertEqual(wav.readframes(1600), b"\x02\x00" * 1600)
        self.assertEqual([e["state"] for e in self.events], ["recording", "recognizing", "text"])
        self.assertEqual(self.events[-1]["text"], "合成听写")

    async def test_cancel_reaps_microphone_without_uploading(self):
        self.store.save({"api_key": "test-local-only"})
        self.voice.command("record", 7)
        await self.wait_mic()
        pid = int((self.root / "mic").read_text())
        self.voice.command("cancel", 6)
        self.assertFalse(self.voice.task.done())
        self.voice.command("cancel", 7)
        await self.voice.close()
        self.assertFalse(self.calls)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    async def test_unreachable_session_uses_alsa_without_repeating_tts(self):
        self.store.save({"api_key": "test-local-only"})
        self.parts = []
        with patch("voice_audio.pulse_server", return_value="unix:" + str(self.root / "absent")):
            result = await self.action("speak", "合成测试")
        self.assertEqual(result["state"], "done")
        self.assertEqual((self.root / "played").read_bytes(), self.audio)
        self.assertEqual(len(self.calls), 1)

    async def test_audio_open_errors_identify_direction_without_upload(self):
        self.store.save({"api_key": "test-local-only"})
        self.parts = []
        self.executable("arecord", "import sys\nsys.stderr.write('Device or resource busy\\n'); sys.exit(1)")
        self.assertIn("麦克风被占用", (await self.action("record"))["message"])
        self.assertFalse(self.calls)
        self.executable("aplay", "import sys\nsys.stderr.write('Permission denied\\n'); sys.exit(1)")
        self.assertEqual((await self.action("speak", "合成测试"))["message"], "没有扬声器访问权限")

    async def test_demo_never_uses_credentials_audio_or_network(self):
        self.voice.demo = True
        for action in ("pair", "verify", "speak", "record"):
            self.assertEqual((await self.action(action, "synthetic"))["state"], "error")
        self.assertEqual(self.calls, [])
        self.assertFalse(self.store.path.exists())
        self.assertFalse((self.root / "mic").exists())

    async def start_pair(self):
        self.enterContext(patch("phone_pairing.lan_address", return_value="127.0.0.1"))
        self.voice.command("pair", 21, "zh")
        async with asyncio.timeout(5):
            while not self.events:
                await asyncio.sleep(.01)
        ready = self.events[-1]
        self.assertEqual(ready["state"], "pair_ready")
        pin = aiohttp.Fingerprint(bytes.fromhex(ready["fingerprint"]))
        http = await self.enterAsyncContext(aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=pin)))
        return ready["url"], http

    async def test_phone_form_retry_then_save_and_close(self):
        self.store.save({"api_key": "old-local-only"})
        url, phone = await self.start_pair()
        origin = "https://" + urlsplit(url).netloc
        async with phone.get(url) as r:
            html = await r.text()
            self.assertEqual(r.headers["Cache-Control"], "no-store")
            self.assertIn('type="password"', html)
            self.assertIn('method="post"', html)
            self.assertIn("https://platform.deepseek.com/api_keys", html)
            self.assertNotIn("old-local-only", html)
        async with phone.get(origin + "/other") as r:
            self.assertEqual(r.status, 404)
        async with phone.post(url, data={"key": "fixture"}, headers={"Origin": "https://example.invalid"}) as r:
            self.assertEqual(r.status, 403)
        async with phone.post(url, data={"key": "x" * 5000}) as r:
            self.assertEqual(r.status, 413)
        self.assertFalse(self.calls)
        self.status = 401
        async with phone.post(url, data={"key": "wrong-fixture"}) as r:
            self.assertEqual(r.status, 422)
            self.assertIn('name="key"', await r.text())
        self.assertEqual(self.store.key(), "old-local-only")
        self.status = 200
        async with phone.post(url, data={"key": "new-local-only"}, headers={"Origin": origin}) as r:
            html = await r.text()
            self.assertEqual(r.status, 200)
            self.assertNotIn('name="key"', html)
            self.assertNotIn("new-local-only", html)
        await asyncio.wait_for(self.voice.task, 5)
        self.assertEqual(self.store.key(), "new-local-only")
        self.assertEqual(self.events[-1]["state"], "verified")
        self.assertNotIn("new-local-only", repr(self.events))
        with self.assertRaises(aiohttp.ClientConnectionError):
            await phone.get(url)

    async def test_cancel_during_phone_verification_preserves_key(self):
        self.store.save({"api_key": "previous-fixture"})
        entered = asyncio.Event()
        async def verifying(value):
            entered.set()
            await asyncio.sleep(60)
            self.fail("Cancelled verification reached save")
        self.enterContext(patch.object(self.voice, "verify", verifying))
        url, phone = await self.start_pair()
        async def submit():
            async with phone.post(url, data={"key": "test-fixture"}) as r:
                return r.status
        request = asyncio.create_task(submit())
        await asyncio.wait_for(entered.wait(), 3)
        async with phone.post(url, data={"key": "another-fixture"}) as r:
            self.assertEqual(r.status, 409)
        self.voice.command("cancel", 21)
        await self.voice.close()
        await asyncio.wait_for(asyncio.gather(request, return_exceptions=True), 3)
        self.assertEqual(self.store.key(), "previous-fixture")
        self.assertNotIn("verified", [e["state"] for e in self.events])
        with self.assertRaises(aiohttp.ClientConnectionError):
            await phone.get(url)

    async def test_expired_phone_qr_closes_listener(self):
        self.enterContext(patch("phone_pairing.PAIR_SECONDS", .25))
        url, phone = await self.start_pair()
        await asyncio.wait_for(self.voice.task, 3)
        self.assertIn("过期", self.events[-1]["message"])
        with self.assertRaises(aiohttp.ClientConnectionError):
            await phone.get(url)
        self.assertFalse(self.store.path.exists())

    async def test_controller_dispatch_and_shutdown_with_active_recording(self):
        from controller import Controller
        controller = Controller(demo=True)
        try:
            self.assertTrue(await asyncio.to_thread(controller.ready.wait, 2))
            def install_local_voice():
                controller.voice = VoiceSession(controller.emit, store=self.store)
            controller.loop.call_soon_threadsafe(install_local_voice)
            self.assertTrue(controller.voice_command("verify", 1, "test-local-only"))
            async with asyncio.timeout(4):
                while not any(e["kind"] == "speech" and e["state"] == "verified"
                              for e in controller.mail.drain()):
                    await asyncio.sleep(.01)
            self.assertTrue(controller.voice_command("record", 2))
            await self.wait_mic()
            pid = int((self.root / "mic").read_text())
        finally:
            await asyncio.to_thread(controller.close)
        self.assertFalse(controller.thread.is_alive())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        self.assertEqual(self.calls, [("/models", "Bearer test-local-only")])
