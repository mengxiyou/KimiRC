"""DeepSeek speech operations on the network loop, independent of Kimi login."""
import asyncio
import json

import aiohttp

from auth_store import PrivateStore
from voice_audio import VoiceError, capture, play


KEY_PAGE = "https://platform.deepseek.com/api_keys"
API = "https://api.deepseek.com"


def checked_key(value):
    if not isinstance(value, str):
        raise VoiceError("请输入有效的 API Key")
    value = value.strip()
    if not (1 <= len(value) <= 512 and value.isascii() and value.isprintable() and " " not in value):
        raise VoiceError("请输入有效的 API Key")
    return value


class DeepSeekKeyStore(PrivateStore):
    filename = "deepseek-auth.json"

    def key(self):
        data = self.read()
        if data is None:
            raise VoiceError("请先在设置中连接 DeepSeek")
        return checked_key(data.get("api_key"))


def check_response(response):
    errors = {
        400: "DeepSeek 无法处理这段内容", 401: "DeepSeek 密钥无效，请在设置中更新",
        403: "DeepSeek 拒绝访问，请检查密钥权限", 402: "DeepSeek 账户余额不足",
        413: "语音请求过长", 429: "DeepSeek 请求过于频繁，请稍后重试",
    }
    if response.status != 200:
        raise VoiceError(errors.get(response.status, "DeepSeek 服务不可用，请稍后重试"))


async def json_body(response):
    check_response(response)
    raw = bytearray()
    async for block in response.content.iter_chunked(8192):
        raw.extend(block)
        if len(raw) > 131072:
            raise VoiceError("DeepSeek 响应格式异常")
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError):
        raise VoiceError("DeepSeek 响应格式异常") from None
    if not isinstance(data, dict):
        raise VoiceError("DeepSeek 响应格式异常")
    return data


async def speech_blocks(http, text):
    # Six thousand Unicode code points fit both the character and JSON byte limits.
    # Keep sentence boundaries when splitting a long transcript entry.
    while text:
        end = min(6000, len(text))
        if end < len(text):
            split = max(text.rfind(mark, end // 2, end) for mark in "\n。！？.!? ")
            if split >= 0:
                end = split + 1
        part, text = text[:end], text[end:]
        if not part.strip():
            continue
        body = json.dumps({"text": part, "format": "pcm", "filter_markdown": True},
                          ensure_ascii=False).encode("utf-8")
        async with http.post(API + "/v1/tools/tts", data=body, headers={"Content-Type": "application/json"},
                             allow_redirects=False) as response:
            check_response(response)
            if response.content_type != "audio/pcm":
                raise VoiceError("DeepSeek 返回的音频格式异常")
            size = 0
            async for block in response.content.iter_chunked(16384):
                size += len(block)
                if size > 24000 * 2 * 1800:
                    raise VoiceError("DeepSeek 返回的音频过长")
                yield block
            if not size or size % 2:
                raise VoiceError("语音播放中断，请重试")


async def transcribe(http, wav):
    form = aiohttp.FormData()
    form.add_field("file", wav, filename="dictation.wav", content_type="audio/wav")
    async with http.post(API + "/v1/tools/asr", data=form, allow_redirects=False) as response:
        data = await json_body(response)
    text = data.get("text")
    if not isinstance(text, str):
        raise VoiceError("DeepSeek 响应格式异常")
    if not text.strip():
        raise VoiceError("没有识别到文字")
    return text.strip()


class VoiceSession:
    def __init__(self, emit, demo=False, store=None):
        self.emit = emit
        self.demo = demo
        self.store = store or DeepSeekKeyStore()
        self.token = None
        self.task = None
        self.tasks = set()
        self.finish = None
        self.lock = asyncio.Lock()

    def command(self, action, token, value=None):
        if action == "finish":
            if self.token == token and self.finish:
                self.finish.set()
            return
        if action == "cancel" and self.token != token:
            return
        if self.task and not self.task.done() and not self.task.cancelling():
            self.task.cancel()
        self.token = token
        if action == "cancel":
            return
        self.finish = asyncio.Event()
        self.task = asyncio.create_task(self.run(action, token, value, self.finish))
        self.tasks.add(self.task)
        self.task.add_done_callback(self.tasks.discard)

    async def verify(self, value):
        key = checked_key(value)
        try:
            async with aiohttp.ClientSession(headers={"Authorization": "Bearer " + key},
                                             cookie_jar=aiohttp.DummyCookieJar(),
                                             timeout=aiohttp.ClientTimeout(total=15)) as http:
                async with http.get(API + "/models", allow_redirects=False) as response:
                    data = await json_body(response)
            if data.get("object") != "list" or not isinstance(data.get("data"), list):
                raise VoiceError("DeepSeek 响应格式异常")
            self.store.save({"api_key": key})
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise VoiceError("语音连接中断，请重试") from None
        except (OSError, RuntimeError):
            raise VoiceError("语音设备或本地密钥不可用") from None

    async def run(self, action, token, value, finish):
        def report(state, **extra):
            if token == self.token:
                self.emit("speech", token=token, state=state, **extra)
        try:
            async with self.lock:
                if self.demo:
                    raise VoiceError("离线演示不连接语音服务")
                if action in ("pair", "verify"):
                    if action == "pair":
                        from phone_pairing import receive_key
                        await receive_key(self.verify, report, value)
                    else:
                        await self.verify(value)
                    report("verified")
                    return
                key = self.store.key()
                timeout = aiohttp.ClientTimeout(total=1860, connect=12, sock_read=75)
                async with aiohttp.ClientSession(headers={"Authorization": "Bearer " + key},
                                                 cookie_jar=aiohttp.DummyCookieJar(), timeout=timeout) as http:
                    if action == "speak":
                        await play(speech_blocks(http, value))
                        report("done")
                    elif action == "record":
                        wav = await capture(finish, lambda: report("recording"))
                        report("recognizing")
                        report("text", text=await transcribe(http, wav))
        except VoiceError as error:
            report("error", message=str(error))
        except FileNotFoundError:
            report("error", message="音频工具缺失，请安装 alsa-utils")
        except (aiohttp.ClientError, asyncio.TimeoutError, ConnectionError):
            report("error", message="语音连接中断，请重试")
        except (OSError, ValueError, RuntimeError):
            report("error", message="语音设备或本地密钥不可用")

    async def close(self):
        tasks = tuple(self.tasks)
        for task in tasks:
            if not task.cancelling():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
