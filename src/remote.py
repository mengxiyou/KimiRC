"""Official OAuth + public relay transport. No browser or model API key."""
from i18n import t
from app_info import VERSION
import asyncio
import json
import math
import re
import time
import uuid
from urllib.parse import urlencode

import aiohttp

from auth_store import AuthStore, token_response
from protocol import Conversation, ProtocolError, path_id
from policy import verification_url
from transcript import TranscriptAdapter, ResyncRequired
from history import history_path, history_page
from directories import absolute_directory, directory_listing
from session_options import config_patch, options_data, status_values

RELAY = "https://code-rc.kimi.com"
OAUTH = "https://auth.kimi.com"
CLIENT_ID = "17e5f671-d194-4dfb-9706-5516cb48c098"
MAX_RESPONSE = 4 * 1024 * 1024
SYNC_TIMEOUT = 20


class APIError(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class RemoteClient:
    def __init__(self, store=None):
        self.store = store if store is not None else AuthStore()
        self.token = None
        self.http = None
        self.client_id = "cardputer-" + uuid.uuid4().hex
        self.device_id = None
        self.auth_lock = asyncio.Lock()
        self.relay = RELAY
        self.oauth = OAUTH

    async def start(self):
        trace = aiohttp.TraceConfig()
        async def reject_redirect(*_):
            raise APIError(t("官方接口发生重定向，请重新登录或更新客户端"))
        trace.on_request_redirect.append(reject_redirect)
        self.http = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=20, connect=10),
            trace_configs=[trace],
            headers={"User-Agent": f"Cardputer-Kimi-Remote/{VERSION}", "Accept": "application/json"})
        self.token = self.store.load()
        if self.token:
            stored_id = self.token.get("client_id", "")
            if re.fullmatch(r"cardputer-[0-9a-f]{32}", stored_id):
                self.client_id = stored_id
            await self.exchange()
        return bool(self.token)

    async def close(self):
        if self.http:
            await self.http.close()

    async def raw(self, method, url, **kwargs):
        # No redirects: never send credentials to a login page or another origin.
        async with self.http.request(method, url, allow_redirects=False, **kwargs) as response:
            body = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                body.extend(chunk)
                if len(body) > MAX_RESPONSE:
                    raise APIError(t("响应超过小屏客户端容量，请在电脑端查看"))
            if response.status == 204:
                return response.status, {}
            try:
                data = json.loads(body)
            except (ValueError, UnicodeError):
                raise APIError(t("接口未返回 JSON（HTTP {v0}），可能需要更新客户端", v0=response.status), response.status) from None
            if not isinstance(data, dict):
                raise ProtocolError(t("接口响应结构不兼容"))
            return response.status, data

    async def auth_form(self, path, data):
        return await self.raw("POST", self.oauth + path, data={"client_id": CLIENT_ID, **data},
                              headers={"X-Msh-Device-Id": self.client_id})

    async def begin_login(self):
        status, data = await self.auth_form("/api/oauth/device_authorization", {})
        if status != 200:
            raise APIError(t("无法获取官方授权码（HTTP {v0}）", v0=status), status)
        for key in ("user_code", "device_code", "verification_uri_complete"):
            if not isinstance(data.get(key), str) or not data[key]:
                raise ProtocolError(t("授权响应不完整"))
        for key in ("verification_uri_complete", "verification_uri"):
            if key not in data:
                continue
            try:
                verification_url(data[key])
            except ValueError:
                raise ProtocolError(t("官方授权地址校验失败")) from None
        interval = float(data.get("interval", 5))
        expires = float(data.get("expires_in") or 1800)
        if not math.isfinite(interval) or not math.isfinite(expires) or expires <= 0:
            raise ProtocolError(t("授权有效期不兼容"))
        data["interval"] = max(1, min(interval, 60))
        data["deadline"] = time.monotonic() + min(expires, 1800)
        return data

    async def finish_login(self, flow):
        interval = flow["interval"]
        while time.monotonic() < flow["deadline"]:
            await asyncio.sleep(interval)
            status, data = await self.auth_form("/api/oauth/token", {
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code", "device_code": flow["device_code"]})
            if status == 200 and "access_token" in data:
                self.token = token_response(data)
                self.token["client_id"] = self.client_id
                self.store.save(self.token)
                await self.exchange()
                return
            error = data.get("error")
            if error == "slow_down":
                interval = min(60, interval + 5)
            elif error == "authorization_pending":
                continue
            elif error in ("expired_token", "access_denied"):
                raise APIError(t("授权已过期或被拒绝，请重新登录"))
            else:
                raise APIError(t("官方授权暂不可用（HTTP {v0}），请重试", v0=status), status)
        raise APIError(t("授权码已过期，请重新登录"))

    async def exchange(self):
        async with self.auth_lock:
            if not self.token:
                raise APIError(t("请先登录 Kimi 账号"), 401)
            if self.token["expires_at"] <= time.time() + 60:
                status, data = await self.auth_form("/api/oauth/token", {
                    "grant_type": "refresh_token", "refresh_token": self.token["refresh_token"]})
                if status != 200:
                    raise APIError(t("登录已失效，请重新登录") if status in (400, 401, 403) else t("认证服务暂不可用，请稍后重试"), status)
                self.token = token_response(data)
                self.token["client_id"] = self.client_id
                self.store.save(self.token)
            status, _ = await self.raw("POST", self.relay + "/auth/exchange", json={
                "access_token": self.token["access_token"], "refresh_token": self.token["refresh_token"],
                "expires_in": max(1, int(self.token["expires_at"] - time.time()))})
            if status != 204:
                raise APIError(t("远控认证失败（HTTP {v0}），请重新登录", v0=status), status)
            if not self.http.cookie_jar.filter_cookies(self.relay):
                raise APIError(t("官方远控未返回登录会话"))

    async def request(self, method, path, *, payload=None, envelope=True):
        status, data = await self.raw(method, self.relay + path, **({"json": payload} if payload is not None else {}))
        if status == 401 and method == "GET":
            await self.exchange()
            status, data = await self.raw(method, self.relay + path)
        if status < 200 or status >= 300:
            raise APIError(t("远控请求失败（HTTP {v0}）", v0=status), status)
        if not envelope:
            return data
        code = data.get("code")
        if code != 0:
            messages = {40101: t("登录已失效，请重新登录"), 40901: t("会话忙，请稍后重试"), 40931: t("会话正由另一个客户端控制"), 40902: t("该操作已由其他客户端处理"), 41001: t("审批已过期"), 40409: t("该电脑目录不存在，请选择其他目录"), 40411: t("电脑上的 Kimi 无权读取该目录，请选择其他目录")}
            raise APIError(messages.get(code, t("官方接口返回错误（{v0}）", v0=code)), code)
        return data.get("data")

    def device_path(self, tail):
        return "/devices/" + path_id(self.device_id) + "/api/v1" + tail

    async def devices(self):
        data = await self.request("GET", "/v1/remote/devices", envelope=False)
        if not isinstance(data.get("devices"), list):
            raise ProtocolError(t("设备列表格式不兼容"))
        return data["devices"][:100]

    async def sessions(self, before=None):
        tail = "/sessions?page_size=30" + ("&before_id=" + path_id(before) if before else "")
        data = await self.request("GET", self.device_path(tail))
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise ProtocolError(t("会话列表格式不兼容"))
        return data

    async def create_session(self, cwd):
        cwd = absolute_directory(cwd)
        return await self.request("POST", self.device_path("/sessions"), payload={"metadata": {"cwd": cwd}})

    async def session_options(self, session_id=None):
        requests = [self.request("GET", self.device_path("/models")), self.request("GET", self.device_path("/config"))]
        if session_id is not None:
            requests.append(self.request("GET", self.device_path("/sessions/" + path_id(session_id) + "/status")))
        results = await asyncio.gather(*requests)
        return options_data(results[0], results[1], results[2] if session_id is not None else None)

    async def configure_session(self, session_id, values):
        patch = config_patch(values)
        base = self.device_path("/sessions/" + path_id(session_id))
        if patch:
            await self.request("POST", base + "/profile", payload={"agent_config": patch})
        # /profile's response only carries model on 2.4.1; status is the
        # authoritative effective thinking/permission source for both versions.
        actual = status_values(await self.request("GET", base + "/status"))
        if any(actual[key] != value for key, value in patch.items()):
            raise APIError(t("远端实际配置与所选值不同，请重新打开配置检查"))
        return actual

    async def delete_session(self, session_id):
        result = await self.request("POST", self.device_path("/sessions/" + path_id(session_id) + ":delete"), payload={})
        if not isinstance(result, dict) or result.get("deleted") is not True:
            raise APIError(t("服务端未确认删除，请刷新会话列表检查"))

    async def empty_transcript(self, session_id):
        # 2.4.1 sends no reset until an agent transcript exists. An accepted
        # subscription alone is insufficient: confirm an authoritative empty
        # REST history, never infer emptiness from timeouts/message_count.
        data = await self.request("GET", self.device_path(history_path(session_id, "transcript")))
        history_page(data, "transcript")
        return (data["items"] == [] and data["has_more"] is False
                and data.get("interactions", []) == [] and data.get("pending_interactions", []) == [])

    async def directory_home(self):
        return await self.request("GET", self.device_path("/fs:home"))

    async def directory(self, path, show_hidden=False):
        path = absolute_directory(path)
        # The same read-only folder picker backend used by the official UI.
        data = await self.request("GET", self.device_path("/fs:browse?" + urlencode({"path": path})))
        return directory_listing(data, show_hidden)

    async def history(self, session_id, dialect, before=None, page_size=1):
        data = await self.request("GET", self.device_path(history_path(session_id, dialect, before, page_size)))
        return history_page(data, dialect)

    async def runtime_status(self, session_id):
        return await self.request("GET", self.device_path("/sessions/" + path_id(session_id) + "/status"))

    async def prompt(self, session_id, text):
        if not text.strip() or len(text) > 8192:
            raise APIError(t("输入应为 1–8192 个字符"))
        return await self.request("POST", self.device_path("/sessions/" + path_id(session_id) + "/prompts"),
                                  payload={"content": [{"type": "text", "text": text}], "prompt_id": uuid.uuid4().hex})

    async def abort(self, session_id):
        return await self.request("POST", self.device_path("/sessions/" + path_id(session_id) + ":abort"), payload={})

    async def respond(self, session_id, interaction_id, body):
        return await self.request("POST", self.device_path("/sessions/" + path_id(session_id) + "/interactions/" + path_id(interaction_id)), payload=body)

    async def logout(self):
        try:
            await self.raw("POST", self.relay + "/auth/logout")
        finally:
            self.http.cookie_jar.clear()
            self.token = None
            self.store.clear()

    async def stream(self, model, publish, status):
        attempt = 0
        while True:
            model.disconnected()
            publish(model.snapshot())
            status(t("连接会话…") if not attempt else t("网络断开，正在重连…"))
            try:
                url = self.relay.replace("https://", "wss://").replace("http://", "ws://") + self.device_path("/ws")
                async with self.http.ws_connect(url, params={"client_id": self.client_id},
                                                max_msg_size=MAX_RESPONSE, receive_timeout=65,
                                                heartbeat=25, compress=0) as ws:
                    hello = False
                    dialect = "conversation"
                    transcript = TranscriptAdapter(model)
                    deadline = time.monotonic() + SYNC_TIMEOUT
                    last_publish = 0
                    dirty = False
                    while True:
                        try:
                            message = await asyncio.wait_for(ws.receive(), timeout=0.1)
                        except asyncio.TimeoutError:
                            message = None
                        now = time.monotonic()
                        if not model.synced and now > deadline:
                            raise ProtocolError(t("会话同步超时，请刷新重试或检查远端连接"))
                        if message is not None:
                            if message.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR):
                                raise ConnectionError()
                            if message.type != aiohttp.WSMsgType.TEXT:
                                continue
                            frame = json.loads(message.data)
                            kind = frame.get("type")
                            if kind == "server_hello":
                                if hello or frame.get("payload", {}).get("protocol_version") != 2:
                                    raise ProtocolError(t("远端 WebSocket 协议版本不兼容"))
                                hello = True
                                dialect = "transcript" if "max_event_buffer_size" in frame["payload"] else "conversation"
                                model.dialect = dialect
                                model.agent_id = "main"
                                await ws.send_json({"type": "client_hello", "id": "hello", "payload": {"client_id": self.client_id}})
                                subscription = {"session_id": model.session_id}
                                if dialect == "transcript":
                                    subscription["transcript"] = {"main": "delta", "*": "off"}
                                else:
                                    subscription["agent_ids"] = ["main"]
                                await ws.send_json({"type": "subscribe_v2", "id": "sub", "payload": subscription})
                            elif kind == "ping":
                                await ws.send_json({"type": "pong", "payload": {"nonce": frame["payload"]["nonce"]}})
                            elif kind == "ack":
                                if frame.get("code") != 0:
                                    raise APIError(t("服务端拒绝会话订阅"), frame.get("code"))
                                if hello and frame.get("id") == "sub":
                                    payload = frame.get("payload", {})
                                    if (model.session_id not in payload.get("accepted", [])
                                            or model.session_id in payload.get("not_found", [])):
                                        raise APIError(t("服务端未接受此会话订阅，请刷新会话列表"))
                                    if model.session_id in payload.get("resync_required", []):
                                        raise ResyncRequired()
                                    if dialect == "transcript" and not model.synced:
                                        # Bound REST latency below the heartbeat tolerance;
                                        # queued WS updates are applied after this baseline.
                                        if await asyncio.wait_for(self.empty_transcript(model.session_id), timeout=5):
                                            transcript.reset({"items": []})
                                            dirty = True
                            elif kind == "error":
                                raise APIError(t("服务端报告会话流错误"), frame.get("payload", {}).get("code"))
                            elif kind == "resync_required":
                                raise ResyncRequired()
                            elif hello and kind and kind.startswith("transcript."):
                                if frame.get("session_id") != model.session_id:
                                    continue
                                if dialect != "transcript":
                                    raise ProtocolError(t("服务端握手与会话格式不一致，请更新客户端"))
                                dirty = transcript.apply(frame) or dirty
                            elif hello:
                                dirty = model.apply(frame) or dirty
                        if dirty and now - last_publish >= 0.1:
                            publish(model.snapshot())
                            last_publish, dirty = now, False
                            if model.synced:
                                status(t("在线"))
                                attempt = 0
            except asyncio.CancelledError:
                raise
            except (ProtocolError, APIError):
                model.disconnected()
                publish(model.snapshot())
                raise
            except aiohttp.WSServerHandshakeError as error:
                if error.status in (401, 403):
                    await self.exchange()
                elif error.status in (404, 400):
                    raise ProtocolError(t("远端会话接口不可用，请确认 Kimi Code 版本")) from None
            except (aiohttp.ClientError, OSError, asyncio.TimeoutError, ResyncRequired):
                pass
            model.disconnected()
            publish(model.snapshot())
            attempt += 1
            status(t("网络断开，正在重连…"))
            await asyncio.sleep(min(30, 2 ** min(attempt - 1, 5)))
