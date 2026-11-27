"""Official OAuth + public relay transport. No browser or model API key."""
from i18n import t
from app_info import VERSION
from startup_trace import mark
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
from text_safety import is_disallowed_control, is_disallowed_path_control

RELAY = "https://code-rc.kimi.com"
OAUTH = "https://auth.kimi.com"
CLIENT_ID = "17e5f671-d194-4dfb-9706-5516cb48c098"
MAX_RESPONSE = 4 * 1024 * 1024
SYNC_TIMEOUT = 20
CREATE_SYNC_GRACE = 15


class APIError(Exception):
    def __init__(self, message, code=None, auth_invalid=None):
        super().__init__(message)
        self.code = code
        self.auth_invalid = (str(code) in ("401", "40101")) if auth_invalid is None else bool(auth_invalid)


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

    def _clear_auth(self):
        self.token = None
        try:
            self.store.clear()
        except OSError:
            pass
        if self.http is not None:
            self.http.cookie_jar.clear()

    @staticmethod
    def _auth_rejection(status, data):
        if status == 401:
            return True
        if not isinstance(data, dict):
            return False
        error = data.get("error")
        if isinstance(error, str) and error.lower() in {
                "invalid_grant", "invalid_token", "unauthorized_client"}:
            return True
        # Numeric API codes are route-specific; a 403/400 code must not be
        # promoted to a global logout signal without an OAuth error marker.
        return False

    async def start(self):
        trace = aiohttp.TraceConfig()
        async def reject_redirect(*_):
            raise APIError(t("官方接口发生重定向，请重新登录或更新客户端"))
        trace.on_request_redirect.append(reject_redirect)
        self.http = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=20, connect=10),
            trace_configs=[trace],
            headers={"User-Agent": f"Cardputer-Kimi-Remote/{VERSION}", "Accept": "application/json"})
        mark("auth_load")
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

    async def raw(self, method, url, *, allow_nonjson_auth=False, **kwargs):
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
                # The normal authenticated API treats a non-JSON 401 as an
                # invalid session. Optional account probes opt out and fall
                # back to the device page instead of logging the user out.
                raise APIError(t("接口未返回 JSON（HTTP {v0}），可能需要更新客户端", v0=response.status),
                               response.status,
                               auth_invalid=(response.status == 401 and not allow_nonjson_auth)) from None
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
                mark("oauth_refresh")
                status, data = await self.auth_form("/api/oauth/token", {
                    "grant_type": "refresh_token", "refresh_token": self.token["refresh_token"]})
                if status != 200:
                    auth_invalid = self._auth_rejection(status, data)
                    if auth_invalid:
                        self._clear_auth()
                    raise APIError(t("登录已失效，请重新登录") if auth_invalid else t("认证服务暂不可用，请稍后重试"), status,
                                   auth_invalid=auth_invalid)
                self.token = token_response(data)
                self.token["client_id"] = self.client_id
                self.store.save(self.token)
                mark("oauth_refreshed")
            mark("relay_exchange")
            status, data = await self.raw("POST", self.relay + "/auth/exchange", json={
                "access_token": self.token["access_token"], "refresh_token": self.token["refresh_token"],
                "expires_in": max(1, int(self.token["expires_at"] - time.time()))})
            if status != 204:
                auth_invalid = self._auth_rejection(status, data)
                if auth_invalid:
                    self._clear_auth()
                raise APIError(t("远控认证失败（HTTP {v0}），请重新登录", v0=status), status,
                               auth_invalid=auth_invalid)
            if not self.http.cookie_jar.filter_cookies(self.relay):
                raise APIError(t("官方远控未返回登录会话"))
            mark("relay_exchanged")

    async def request(self, method, path, *, payload=None, envelope=True, auth_failure_is_global=True):
        status, data = await self.raw(
            method, self.relay + path, allow_nonjson_auth=not auth_failure_is_global,
            **({"json": payload} if payload is not None else {}))
        if status == 401:
            await self.exchange()
            if method == "GET":
                status, data = await self.raw(method, self.relay + path,
                                              allow_nonjson_auth=not auth_failure_is_global)
            else:
                # Refresh credentials but never replay a non-idempotent
                # request.  The controller keeps the write-unconfirmed hint.
                raise APIError(t("登录会话已刷新；本次写操作未自动重试"))
        if status < 200 or status >= 300:
            raise APIError(t("远控请求失败（HTTP {v0}）", v0=status), status,
                           # A generic device/permission 403 must not erase
                           # the account. Ordinary relay routes use HTTP 401
                           # as the global session signal; OAuth exchange
                           # handles its explicit invalid_grant response
                           # separately above.
                           auth_invalid=(auth_failure_is_global and status == 401))
        if not envelope and isinstance(data, dict):
            code = data.get("code")
            if code is not None and code != 0:
                messages = {40101: t("登录已失效，请重新登录")}
                raise APIError(messages.get(code, t("官方接口返回错误（{v0}）", v0=code)), code)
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
        if not isinstance(data, dict) or not isinstance(data.get("devices"), list):
            raise ProtocolError(t("设备列表格式不兼容"))
        if len(data["devices"]) > 100:
            raise ProtocolError(t("设备列表格式不兼容"))
        for item in data["devices"]:
            if (not isinstance(item, dict)
                    or not isinstance(item.get("device_id"), str)
                    or not 0 < len(item["device_id"]) <= 256
                    or not isinstance(item.get("status"), str)):
                raise ProtocolError(t("设备列表格式不兼容"))
            for key in ("alias", "platform"):
                if (key in item and (not isinstance(item[key], str)
                                     or len(item[key]) > 256)):
                    raise ProtocolError(t("设备列表格式不兼容"))
        return data["devices"]

    def account_info(self, devices=None):
        devices = list(devices or [])
        return dict(client_id=self.client_id,
                    device_count=len(devices),
                    online_count=sum(1 for item in devices if item.get("status") == "online"))

    async def account_profile(self, device_id, devices=None):
        """Read the signed-in identity from an online Kimi Code device.

        The local Kimi Code API has used both a direct ``userInfo`` response
        and an envelope around it, so parse only the small, bounded identity
        fields we display and reject every other shape.
        """
        previous_device_id = self.device_id
        self.device_id = device_id
        try:
            data = await self.request("GET", self.device_path("/oauth/userinfo"), envelope=False,
                                      auth_failure_is_global=False)
        finally:
            self.device_id = previous_device_id
        if not isinstance(data, dict):
            raise ProtocolError(t("账号资料格式不兼容"))
        if isinstance(data.get("code"), int):
            code = data["code"]
            if code != 0:
                message = t("登录已失效，请重新登录") if code == 40101 else t("官方接口返回错误（{v0}）", v0=code)
                raise APIError(message, code)
        container = data.get("data") if isinstance(data.get("data"), dict) else data
        profile = (container.get("userInfo") or container.get("userinfo")
                   or container.get("user") or container)
        if not isinstance(profile, dict):
            raise ProtocolError(t("账号资料格式不兼容"))

        def text(*keys):
            for key in keys:
                value = profile.get(key)
                if (isinstance(value, str) and 0 < len(value) <= 256
                        and all(char.isprintable() for char in value)):
                    return value
                if isinstance(value, int) and not isinstance(value, bool):
                    value = str(value)
                    if 0 < len(value) <= 256:
                        return value
            return ""

        info = self.account_info(devices)
        info.update(user_id=text("userId", "user_id"),
                    nickname=text("nickname", "displayName", "display_name"),
                    username=text("username", "login", "loginName", "login_name"),
                    email=text("email", "mail"))
        if not any(info[key] for key in ("user_id", "nickname", "username", "email")):
            raise ProtocolError(t("账号资料格式不兼容"))
        return info

    async def sessions(self, before=None):
        tail = "/sessions?page_size=30" + ("&before_id=" + path_id(before) if before else "")
        data = await self.request("GET", self.device_path(tail))
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise ProtocolError(t("会话列表格式不兼容"))
        if len(data["items"]) > 100:
            raise ProtocolError(t("会话列表格式不兼容"))
        for item in data["items"]:
            if (not isinstance(item, dict)
                    or not isinstance(item.get("id"), str)
                    or not 0 < len(item["id"]) <= 256):
                raise ProtocolError(t("会话列表格式不兼容"))
            for key in ("title",):
                if (key in item and item[key] is not None
                        and (not isinstance(item[key], str) or len(item[key]) > 512
                             or any(is_disallowed_path_control(char) for char in item[key]))):
                    raise ProtocolError(t("会话列表格式不兼容"))
            metadata = item.get("metadata")
            if metadata is None:
                item["metadata"] = {}
                metadata = item["metadata"]
            if (not isinstance(metadata, dict)
                    or ("cwd" in metadata and (not isinstance(metadata["cwd"], str)
                                                or len(metadata["cwd"]) > 2048
                                                or any(is_disallowed_path_control(char) for char in metadata["cwd"])))):
                raise ProtocolError(t("会话列表格式不兼容"))
            if "busy" in item and type(item["busy"]) is not bool:
                raise ProtocolError(t("会话列表格式不兼容"))
        if type(data.get("has_more")) is not bool:
            raise ProtocolError(t("会话列表格式不兼容"))
        return data

    async def create_session(self, cwd):
        cwd = absolute_directory(cwd)
        data = await self.request("POST", self.device_path("/sessions"), payload={"metadata": {"cwd": cwd}})
        if (not isinstance(data, dict) or not isinstance(data.get("id"), str)
                or not 0 < len(data["id"]) <= 256):
            raise ProtocolError(t("新建会话响应格式不兼容"))
        path_id(data["id"])
        if ("title" in data and data["title"] is not None
                and (not isinstance(data["title"], str) or len(data["title"]) > 512
                     or any(is_disallowed_path_control(char) for char in data["title"]))):
            raise ProtocolError(t("新建会话响应格式不兼容"))
        metadata = data.get("metadata")
        if metadata is None:
            data["metadata"] = {}
            metadata = data["metadata"]
        if (not isinstance(metadata, dict)
                or ("cwd" in metadata and (not isinstance(metadata["cwd"], str)
                                            or len(metadata["cwd"]) > 2048
                                            or any(is_disallowed_path_control(char) for char in metadata["cwd"])))):
            raise ProtocolError(t("新建会话响应格式不兼容"))
        return data

    async def session_options(self, session_id=None):
        catalog, defaults = await asyncio.gather(
            self.request("GET", self.device_path("/models")),
            self.request("GET", self.device_path("/config")),
        )
        if session_id is None:
            return options_data(catalog, defaults)
        base = self.device_path("/sessions/" + path_id(session_id))
        try:
            status = await self.request("GET", base + "/status")
            return options_data(catalog, defaults, status)
        except APIError as error:
            if str(error.code) != "404":
                raise
        # Older Kimi Code servers expose the session/profile document but not
        # /status. Keep the server's model when available and use the normal
        # new-session defaults for fields that this protocol does not expose.
        profile = await self.request("GET", base)
        if not isinstance(profile, dict):
            raise ProtocolError(t("会话配置格式不兼容"))
        result = options_data(catalog, defaults)
        agent_config = profile.get("agent_config")
        if isinstance(agent_config, dict) and isinstance(agent_config.get("model"), str):
            model = agent_config["model"]
            models = {item["id"]: item for item in result["models"]}
            if model in models:
                result["values"]["model"] = model
                efforts = models[model]["efforts"]
                if result["values"]["thinking"] not in efforts:
                    result["values"]["thinking"] = models[model]["default"]
        return result

    async def configure_session(self, session_id, values):
        patch = config_patch(values)
        base = self.device_path("/sessions/" + path_id(session_id))
        if not patch:
            return dict(values)
        await self.request("POST", base + "/profile", payload={"agent_config": patch})
        # /profile's response only carries model on 2.4.1; status is the
        # authoritative effective thinking/permission source for both versions.
        try:
            actual = status_values(await self.request("GET", base + "/status"))
        except APIError as error:
            if str(error.code) != "404":
                raise
            # Legacy servers apply /profile but do not expose /status. The
            # successful profile write is the only authoritative result they
            # provide; return the validated selection so creation can proceed.
            return dict(values)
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
        if any(is_disallowed_control(char) for char in text):
            raise APIError(t("输入包含不支持的控制字符"))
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
        handshake_failures = 0
        startup_deadline = time.monotonic() + CREATE_SYNC_GRACE if model.created else None
        while True:
            model.disconnected()
            publish(model.snapshot())
            status(t("连接会话…") if not attempt else t("网络断开，正在重连…"))
            try:
                url = self.relay.replace("https://", "wss://").replace("http://", "ws://") + self.device_path("/ws")
                async with self.http.ws_connect(url, params={"client_id": self.client_id},
                                                max_msg_size=MAX_RESPONSE, receive_timeout=65,
                                                heartbeat=25, compress=0) as ws:
                    handshake_failures = 0
                    hello = False
                    dialect = "conversation"
                    subscription_id = "sub"
                    transcript_fallback = False
                    legacy_subscription_sent = False
                    legacy_deadline = time.monotonic() + 1.0
                    transcript = TranscriptAdapter(model)
                    deadline = time.monotonic() + SYNC_TIMEOUT
                    last_publish = 0
                    dirty = False

                    async def send_legacy_subscription():
                        nonlocal legacy_subscription_sent
                        if legacy_subscription_sent or hello:
                            return
                        legacy_subscription_sent = True
                        await ws.send_json({
                            "type": "subscribe", "request_id": "legacy-sub",
                            "session_id": model.session_id, "agent_ids": ["main"],
                        })

                    while True:
                        try:
                            message = await asyncio.wait_for(ws.receive(), timeout=0.1)
                        except asyncio.TimeoutError:
                            message = None
                        now = time.monotonic()
                        if not model.synced and now > deadline:
                            raise ProtocolError(t("会话同步超时，请刷新重试或检查远端连接"))
                        if not hello and now >= legacy_deadline:
                            await send_legacy_subscription()
                        if message is not None:
                            if message.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.ERROR):
                                raise ConnectionError()
                            if message.type != aiohttp.WSMsgType.TEXT:
                                continue
                            try:
                                frame = json.loads(message.data)
                                if not isinstance(frame, dict):
                                    raise ProtocolError(t("会话帧格式不兼容"))
                                kind = frame.get("type")
                                if kind == "server_hello":
                                    payload = frame.get("payload")
                                    if not isinstance(payload, dict):
                                        if not hello and not legacy_subscription_sent:
                                            await send_legacy_subscription()
                                            continue
                                        raise ProtocolError(t("远端 WebSocket 协议版本不兼容"))
                                    if hello or payload.get("protocol_version") != 2:
                                        raise ProtocolError(t("远端 WebSocket 协议版本不兼容"))
                                    hello = True
                                    dialect = "transcript" if "max_event_buffer_size" in frame["payload"] else "conversation"
                                    # A hello without the transcript marker is
                                    # only a provisional conversation guess. Do
                                    # not let the history task choose its REST
                                    # endpoint until the subscription ACK confirms
                                    # that choice (or the fallback selects
                                    # transcript explicitly).
                                    if dialect == "transcript":
                                        model.dialect = dialect
                                    model.agent_id = "main"
                                    await ws.send_json({"type": "client_hello", "id": "hello", "payload": {"client_id": self.client_id}})
                                    subscription = {"session_id": model.session_id}
                                    if dialect == "transcript":
                                        subscription["transcript"] = {"main": "delta", "*": "off"}
                                    else:
                                        subscription["agent_ids"] = ["main"]
                                    await ws.send_json({"type": "subscribe_v2", "id": subscription_id, "payload": subscription})
                                elif kind == "ping":
                                    payload = frame.get("payload")
                                    if isinstance(payload, dict) and "nonce" in payload and payload["nonce"] is not None:
                                        await ws.send_json({"type": "pong", "payload": {"nonce": payload["nonce"]}})
                                elif kind == "response":
                                    # Older Kimi Code servers do not send
                                    # server_hello and use a flat `subscribe`
                                    # command. Its response request_id is a
                                    # server-generated number, so the pending
                                    # command flag—not the echoed id—identifies it.
                                    if legacy_subscription_sent and not hello:
                                        code = frame.get("code")
                                        if code != 0:
                                            detail = frame.get("msg")
                                            if not isinstance(detail, str) or not detail:
                                                detail = code
                                            if isinstance(detail, str):
                                                detail = detail[:160]
                                            raise APIError(t("服务端拒绝会话订阅（{v0}）", v0=detail), code)
                                        hello = True
                                        dialect = "conversation"
                                        model.dialect = dialect
                                        model.agent_id = "main"
                                elif kind == "ack":
                                    if frame.get("code") != 0:
                                        # Kimi Code 2.5 servers can omit the old
                                        # transcript hello marker while still
                                        # requiring the transcript subscription.
                                        # Retry once with that schema when the
                                        # conversation-shaped payload is rejected;
                                        # an invalid payload has no subscription
                                        # side effect, so this is safe on the same
                                        # WebSocket.
                                        invalid_payload = (
                                            hello and frame.get("id") == subscription_id
                                            and dialect == "conversation"
                                            and not transcript_fallback
                                            and frame.get("code") == 1
                                            and str(frame.get("msg", "")).lower() == "invalid subscribe_v2 payload"
                                        )
                                        if invalid_payload:
                                            transcript_fallback = True
                                            dialect = "transcript"
                                            model.dialect = dialect
                                            subscription_id = "sub-transcript"
                                            await ws.send_json({
                                                "type": "subscribe_v2", "id": subscription_id,
                                                "payload": {"session_id": model.session_id,
                                                            "transcript": {"main": "delta", "*": "off"}},
                                            })
                                            continue
                                        detail = frame.get("msg")
                                        if not isinstance(detail, str) or not detail:
                                            detail = frame.get("code")
                                        if isinstance(detail, str):
                                            detail = detail[:160]
                                        raise APIError(t("服务端拒绝会话订阅（{v0}）", v0=detail), frame.get("code"))
                                    if hello and frame.get("id") == subscription_id:
                                        payload = frame.get("payload", {})
                                        if not isinstance(payload, dict):
                                            raise ProtocolError(t("会话帧格式不兼容"))
                                        if (model.session_id not in payload.get("accepted", [])
                                                or model.session_id in payload.get("not_found", [])):
                                            raise APIError(t("服务端未接受此会话订阅，请刷新会话列表"))
                                        model.dialect = dialect
                                        if model.session_id in payload.get("resync_required", []):
                                            raise ResyncRequired()
                                        if dialect == "transcript" and not model.synced:
                                            # Bound REST latency below the heartbeat tolerance;
                                            # queued WS updates are applied after this baseline.
                                            if await asyncio.wait_for(self.empty_transcript(model.session_id), timeout=5):
                                                transcript.reset({"items": []})
                                                dirty = True
                                elif kind == "error":
                                    payload = frame.get("payload", {})
                                    if not isinstance(payload, dict):
                                        raise ProtocolError(t("会话帧格式不兼容"))
                                    raise APIError(t("服务端报告会话流错误"), payload.get("code"))
                                elif kind == "resync_required":
                                    raise ResyncRequired()
                                elif hello and kind and kind.startswith("transcript."):
                                    if frame.get("session_id") != model.session_id:
                                        continue
                                    # A few 2.5 servers advertise only the common
                                    # protocol version and capabilities. Seeing a
                                    # transcript frame is authoritative and also
                                    # covers a successful subscription fallback.
                                    if dialect != "transcript":
                                        if not transcript_fallback:
                                            raise ProtocolError(t("服务端握手与会话格式不一致，请更新客户端"))
                                        dialect = "transcript"
                                        model.dialect = dialect
                                    dirty = transcript.apply(frame) or dirty
                                elif (hello and dialect == "transcript"
                                      and (kind in ("turns", "turns.removed")
                                           or (isinstance(kind, str) and kind.startswith("item.")))):
                                    # These are the explicit conversation dialect
                                    # frames. Other global/session notifications
                                    # are valid on a transcript subscription and
                                    # must not tear down the live connection.
                                    raise ProtocolError(t("服务端握手与会话格式不一致，请更新客户端"))
                                elif (hello and dialect == "transcript"
                                      and isinstance(kind, str)
                                      and (kind.startswith("event.") or kind.startswith("session."))):
                                    continue
                                elif hello:
                                    dirty = model.apply(frame) or dirty
                            except (ValueError, TypeError, KeyError, AttributeError, IndexError):
                                raise ProtocolError(t("会话帧格式不兼容")) from None
                        if dirty and now - last_publish >= 0.1:
                            publish(model.snapshot())
                            last_publish, dirty = now, False
                            if model.synced:
                                model.created = False
                                status(t("在线"))
                                attempt = 0
            except asyncio.CancelledError:
                raise
            except (ProtocolError, APIError) as error:
                if (startup_deadline is not None and not model.synced
                        and time.monotonic() < startup_deadline
                        and not (isinstance(error, APIError) and error.auth_invalid)):
                    model.disconnected()
                    publish(model.snapshot())
                    attempt += 1
                    status(t("正在同步新会话…"))
                    await asyncio.sleep(.5)
                    continue
                model.disconnected()
                publish(model.snapshot())
                raise
            except aiohttp.WSServerHandshakeError as error:
                if error.status in (401, 403):
                    handshake_failures += 1
                    if error.status == 401 and handshake_failures >= 2:
                        raise APIError(t("远端会话认证失败，请重新登录"), error.status, auth_invalid=True) from None
                    if error.status == 403 and handshake_failures >= 2:
                        raise APIError(t("远端会话被拒绝，请检查电脑端连接"), error.status,
                                       auth_invalid=False) from None
                    try:
                        await self.exchange()
                    except APIError as exchange_error:
                        if exchange_error.auth_invalid:
                            raise
                        status(str(exchange_error))
                elif error.status in (404, 400):
                    raise ProtocolError(t("远端会话接口不可用，请确认 Kimi Code 版本")) from None
            except (aiohttp.ClientError, OSError, asyncio.TimeoutError, ResyncRequired):
                pass
            model.disconnected()
            publish(model.snapshot())
            attempt += 1
            status(t("网络断开，正在重连…"))
            await asyncio.sleep(min(30, 2 ** min(attempt - 1, 5)))
