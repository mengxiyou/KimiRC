"""One network thread; bounded commands and coalesced immutable UI snapshots."""
from i18n import t
import asyncio
import concurrent.futures
from collections import OrderedDict
import threading

import aiohttp

from protocol import Conversation, ProtocolError
from remote import APIError, RemoteClient
from directories import home_choices, absolute_directory, parent_directory
from folding import entry
from session_options import SessionOptions, options_data
from timeline import Timeline, SCREEN_ITEMS
from startup_trace import mark


class Mailbox:
    def __init__(self):
        self.lock = threading.Lock()
        self.messages = OrderedDict()

    def put(self, kind, **data):
        with self.lock:
            # At most one snapshot per kind; streaming cannot flood GTK's event queue.
            if kind == "signed_out" and kind in self.messages:
                previous = self.messages[kind]
                # Coalescing must retain an explicit logout scope, while a
                # later cancel-login event must not inherit an old failed
                # write and report a false recovery warning.
                if previous.get("logout"):
                    data["logout"] = True
                if previous.get("clear_preferences"):
                    data["clear_preferences"] = True
                reason = data.get("reason") or previous.get("reason")
                if reason is None and (data.get("auth_invalid") or previous.get("auth_invalid")):
                    reason = "auth_invalid"
                if reason:
                    data["reason"] = reason
                if reason == "auth_invalid":
                    preserve_write = previous.get("unconfirmed_write") and not data.get("unconfirmed_write")
                    if preserve_write:
                        data["unconfirmed_write"] = True
                    for key in ("unconfirmed_write", "failed_action", "draft_text",
                                "session_id", "created_session"):
                        if previous.get(key) and (preserve_write or not data.get(key)):
                            data[key] = previous[key]
                else:
                    for key in ("unconfirmed_write", "failed_action", "draft_text",
                                "session_id", "created_session"):
                        data.pop(key, None)
            self.messages[kind] = dict(kind=kind, **data)

    def drain(self):
        with self.lock:
            result = list(self.messages.values())
            self.messages.clear()
            return result


class Controller:
    WRITE_ACTIONS = frozenset(("send", "create", "delete", "configure", "respond", "abort"))

    @staticmethod
    def _post_timeout_result(result, gate, abandoned):
        with gate:
            if result.done():
                return result.result()
            abandoned[0] = True
        return False

    def __init__(self, demo=False, client_factory=RemoteClient):
        self.mail = Mailbox()
        self.demo = demo
        self.client_factory = client_factory
        self.voice = None
        self.ready = threading.Event()
        self.stopped = False
        self.thread = threading.Thread(target=self._thread, name="kimi-network", daemon=True)
        self.thread.start()

    def _thread(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.commands = asyncio.Queue(maxsize=16)
        self.ready.set()
        try:
            self.loop.run_until_complete(self._serve())
        except asyncio.CancelledError:
            pass
        finally:
            self.stopped = True
            self.ready.clear()
            self.loop.run_until_complete(self.loop.shutdown_asyncgens())
            self.loop.close()

    def post(self, action, **data):
        if self.stopped or not self.ready.wait(0.2):
            return False
        result = concurrent.futures.Future()
        gate = threading.Lock()
        abandoned = [False]
        def enqueue():
            with gate:
                if abandoned[0] or self.stopped or self.loop.is_closed():
                    result.set_result(False)
                    return
                if self.commands.full():
                    result.set_result(False)
                    return
                self.commands.put_nowait((action, data))
                result.set_result(True)
        try:
            self.loop.call_soon_threadsafe(enqueue)
        except RuntimeError:
            return False
        try:
            return result.result(timeout=0.2)
        except concurrent.futures.TimeoutError:
            return self._post_timeout_result(result, gate, abandoned)

    def emit(self, kind, **data):
        generation = getattr(self, "event_generation", None)
        if generation is not None:
            data.setdefault("event_generation", generation)
        self.mail.put(kind, **data)

    def voice_command(self, action, token, value=None):
        # Microphone stop/cancel must also work while a Kimi request is waiting.
        if self.stopped or not self.ready.is_set():
            return False
        def dispatch():
            try:
                if self.voice is None:
                    if action == "cancel":
                        return
                    from deepseek_voice import VoiceSession
                    self.voice = VoiceSession(self.emit, demo=self.demo)
                self.voice.command(action, token, value)
            except (OSError, RuntimeError, ValueError):
                self.emit("speech", token=token, state="error", message="语音设备或本地密钥不可用")
        try:
            self.loop.call_soon_threadsafe(dispatch)
        except RuntimeError:
            return False
        return True

    async def _cancel(self, name):
        task = getattr(self, name, None)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            setattr(self, name, None)

    async def _cancel_session_except(self, current):
        # Capture the old session tasks before yielding. Looking up mutable
        # attributes after each await can cancel a newly opened session.
        targets = [(name, getattr(self, name, None))
                   for name in ("history_task", "status_task", "stream_task")]
        for name, task in targets:
            if task is not None and task is not current:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                if getattr(self, name, None) is task:
                    setattr(self, name, None)

    def _schedule_auth_cleanup(self):
        loop = getattr(self, "loop", None)
        if loop is None or loop.is_closed():
            return
        cleanup = getattr(self, "auth_cleanup_task", None)
        if cleanup is not None and not cleanup.done():
            return
        try:
            current = asyncio.current_task(loop=loop)
        except RuntimeError:
            current = None
        self.auth_cleanup_task = loop.create_task(self._cancel_session_except(current))

    async def cancel_session(self):
        for name in ("history_task", "status_task", "stream_task"):
            await self._cancel(name)

    def error(self, action, error, **context):
        if isinstance(error, APIError) and error.auth_invalid:
            error_epoch = context.pop("auth_epoch", getattr(self, "auth_epoch", 0))
            if error_epoch != getattr(self, "auth_epoch", error_epoch):
                # A cancelled session task from before a new login must not
                # invalidate the new token or repaint the new UI epoch.
                return
            self.auth_invalidated = True
            if hasattr(self, "event_generation"):
                self.event_generation += 1
            client = getattr(self, "client", None)
            if client is not None:
                client.token = None
                try:
                    client.store.clear()
                except OSError:
                    pass
                http = getattr(client, "http", None)
                if http is not None:
                    http.cookie_jar.clear()
            self._schedule_auth_cleanup()
            pending = getattr(self, "pending_write_context", None)
            if pending and not context.get("unconfirmed_write"):
                context.update(pending)
            context.setdefault("failed_action", action)
            context.setdefault("unconfirmed_write", action in self.WRITE_ACTIONS)
            self.emit("signed_out", auth_invalid=True, reason="auth_invalid", **context)
            return
        if isinstance(error, (APIError, ProtocolError)):
            message = str(error)
        elif isinstance(error, (aiohttp.ClientError, OSError, asyncio.TimeoutError)):
            message = t("网络或本地存储不可用，请检查连接后重试")
        else:
            message = t("响应或本地资料格式不兼容，请更新客户端或重新登录")
        if action in ("send", "create", "delete", "configure", "respond", "abort"):
            message += t("；结果未确认，请先刷新，勿重复提交")
        self.emit("error", action=action, message=message)

    async def _serve(self):
        self.client = None
        self.model = None
        self.device_id = None
        self.stream_task = self.login_task = None
        self.history_task = self.status_task = None
        self.auth_cleanup_task = None
        self.timeline = None
        self.last_sessions = []
        self.last_devices = []
        self.demo_empty = set()
        self.demo_deleted = set()
        self.option_data = None
        self.option_session_id = None
        self.option_device_id = None
        self.demo_configs = {}
        self.auth_invalidated = False
        self.event_generation = 0
        self.auth_epoch = 0
        self.pending_write_context = None
        try:
            try:
                self.client = None if self.demo else self.client_factory()
            except Exception as error:
                self.error("start", error)
                return
            if self.demo:
                self.emit("devices", items=self.demo_devices())
            else:
                try:
                    if await self.client.start():
                        mark("devices_request")
                        self.last_devices = await self.client.devices()
                        mark("devices_received")
                        self.emit("devices", items=self.last_devices)
                    else:
                        self.emit("signed_out", reason="missing_auth")
                except (APIError, ValueError) as error:
                    mark("network_failed")
                    if isinstance(error, APIError) and error.auth_invalid:
                        self.auth_invalidated = True
                        try:
                            self.client.store.clear()
                        except OSError:
                            pass
                        self.emit("signed_out", auth_invalid=True, reason="auth_invalid")
                    else:
                        self.error("start", error)
                except Exception as error:
                    mark("network_failed")
                    self.error("start", error)
            while True:
                action, data = await self.commands.get()
                if action == "close":
                    break
                if action in self.WRITE_ACTIONS:
                    self.pending_write_context = dict(
                        failed_action=action,
                        unconfirmed_write=True,
                        session_id=data.get("session_id"),
                        draft_text=data.get("text"))
                try:
                    await self.execute(action, data)
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    context = {}
                    if action == "send":
                        context.update(session_id=data.get("session_id"), draft_text=data.get("text"))
                    elif action in self.WRITE_ACTIONS:
                        context["session_id"] = data.get("session_id")
                    context["auth_epoch"] = self.auth_epoch
                    self.error(action, error, **context)
                finally:
                    if action in self.WRITE_ACTIONS:
                        self.pending_write_context = None
                    self.emit("done", action=action)
        finally:
            if self.voice is not None:
                await self.voice.close()
            await self._cancel("login_task")
            if self.auth_cleanup_task is not None:
                await asyncio.gather(self.auth_cleanup_task, return_exceptions=True)
            await self.cancel_session()
            if self.client:
                await self.client.close()

    async def login(self):
        try:
            self.auth_invalidated = False
            flow = await self.client.begin_login()
            self.emit("login", code=flow["user_code"], url=flow["verification_uri_complete"],
                          uri=flow.get("verification_uri", ""))
            await self.client.finish_login(flow)
            self.last_devices = await self.client.devices()
            self.emit("devices", items=self.last_devices)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self.error("login", error)

    async def run_stream(self, model):
        auth_epoch = getattr(self, "auth_epoch", 0)
        try:
            if self.demo:
                if model.session_id in self.demo_empty:
                    model.dialect = "conversation"
                    model.apply(dict(type="turns", session_id=model.session_id, agent_id="main", turns=[], has_more=False))
                else:
                    self.populate_demo(model)
                self.publish(model)
            else:
                await self.client.stream(model, lambda data: self.publish(model, data),
                                         lambda value: self.emit("status", text=value))
        except asyncio.CancelledError:
            raise
        except Exception as error:
            model.disconnected()
            self.publish(model)
            self.error("stream", error, auth_epoch=auth_epoch)

    def publish(self, model, snapshot=None):
        if model is not self.model:
            return
        snapshot = model.snapshot() if snapshot is None else snapshot
        if self.timeline is not None:
            self.timeline.update_live(snapshot)
            snapshot = self.timeline.snapshot(snapshot)
        model.removed_turns.clear()
        model.removed_items.clear()
        self.emit("conversation", session_id=model.session_id, **snapshot)

    @staticmethod
    def history_visible_count(entries, display_mode="detailed"):
        if display_mode == "detailed":
            return len(entries)
        count = 0
        for item in entries:
            if item.get("action"):
                count += 1
                continue
            role = item.get("role")
            if role in ("user_message", "assistant_message"):
                count += 1
            elif role is None and item.get("title") in (t("你"), "You", "Kimi"):
                count += 1
        return count

    async def read_history(self, model, display_mode="detailed"):
        auth_epoch = getattr(self, "auth_epoch", 0)
        timeline = self.timeline
        timeline.loading, timeline.error = True, False
        self.publish(model)
        try:
            deadline = self.loop.time() + 20
            while model.dialect is None:
                if self.loop.time() > deadline:
                    raise APIError(t("请等待会话协议同步后再查看历史"))
                await asyncio.sleep(.05)
            visible = 0
            # Skip pages containing only internal events; bound work per action.
            for _ in range(8):
                checkpoint = timeline.checkpoint()
                if self.demo:
                    number = 3 if timeline.cursor is None else int(timeline.cursor) - 1
                    entries = [entry(("demo-history-" + str(number), "user"), t("你"), t("第 {number} 轮历史问题", number=number), role="user_message"),
                               entry(("demo-history-" + str(number), "reply"), "Kimi", (t("这是可滚动的合成历史正文。\n") * 22) + t("第 {v0} 轮结束。", v0=number), role="assistant_message")]
                    page = dict(entries=entries, cursor=number, has_more=number > 1)
                    if model.session_id in self.demo_empty:
                        page = dict(entries=[], cursor=None, has_more=False)
                else:
                    page = await self.client.history(model.session_id, model.dialect, timeline.cursor, page_size=2)
                if model is not self.model:
                    return
                timeline.prepend(page, checkpoint)
                visible += self.history_visible_count(page["entries"], display_mode)
                if visible >= SCREEN_ITEMS or not timeline.has_more:
                    break
        except asyncio.CancelledError:
            raise
        except APIError as error:
            if error.auth_invalid:
                self.error("history", error, auth_epoch=auth_epoch)
            timeline.error = True
        except Exception:
            timeline.error = True  # Keep messages and a retry row, never an empty replacement page.
        finally:
            timeline.loading = False
            if model is self.model:
                self.publish(model)

    async def watch_status(self, model):
        auth_epoch = getattr(self, "auth_epoch", 0)
        while model is self.model and not self.auth_invalidated:
            try:
                revision = model.activity_revision
                data = dict(busy=False) if self.demo else await self.client.runtime_status(model.session_id)
                if revision == model.activity_revision:
                    model.runtime_status(data)
                    self.publish(model)
            except asyncio.CancelledError:
                raise
            except APIError as error:
                if error.auth_invalid:
                    self.error("status", error, auth_epoch=auth_epoch)
                    return
            except Exception:
                pass  # WS state/connection remains visible; a status read cannot enable writes.
            if self.demo:
                return
            await asyncio.sleep(3)

    async def execute(self, action, data):
        if action in ("logout", "devices", "sessions", "open"):
            self.option_data = None
        if action in ("login", "cancel_login", "logout") and hasattr(self, "event_generation"):
            self.event_generation += 1
            self.auth_epoch = getattr(self, "auth_epoch", 0) + 1
        if action == "login":
            await self._cancel("login_task")
            await self._cancel("auth_cleanup_task")
            await self.cancel_session()
            self.login_task = asyncio.create_task(self.login())
        elif action == "cancel_login":
            await self._cancel("login_task")
            self.emit("signed_out", reason="cancel_login")
        elif action == "logout":
            await self._cancel("login_task")
            await self.cancel_session()
            try:
                if self.client:
                    await self.client.logout()
            finally:
                self.model = None
                self.emit("signed_out", logout=True, reason="logout")
        elif action == "devices":
            await self.cancel_session()
            self.model = None
            self.last_devices = self.demo_devices() if self.demo else await self.client.devices()
            self.emit("devices", items=self.last_devices)
        elif action == "account":
            await self.cancel_session()
            if self.demo:
                devices = self.demo_devices()
                info = dict(client_id="demo-client", device_count=len(devices),
                            online_count=sum(1 for item in devices if item.get("status") == "online"),
                            user_id="demo-user", nickname=t("Kimi 演示账号"), username="demo")
                self.emit("account", info=info, devices=devices)
            else:
                loop = getattr(self, "loop", asyncio.get_running_loop())
                deadline = loop.time() + 20
                try:
                    devices = await asyncio.wait_for(self.client.devices(), max(0.01, deadline - loop.time()))
                except APIError as error:
                    if error.auth_invalid:
                        raise
                    self.emit("account_unavailable", devices=list(getattr(self, "last_devices", [])),
                              hide_account=False, message=t("账号资料暂时不可用，请按 5 重试"))
                    return
                except (ProtocolError, aiohttp.ClientError, OSError, asyncio.TimeoutError):
                    self.emit("account_unavailable", devices=list(getattr(self, "last_devices", [])), hide_account=False,
                              message=t("账号资料暂时不可用，请按 5 重试"))
                    return
                self.last_devices = devices
                online = [item for item in devices
                          if item.get("status") == "online" and item.get("device_id")]
                if not online:
                    self.emit("account_unavailable", devices=devices,
                                  hide_account=True,
                                  message=t("账号资料不可用，请在设置中退出登录"))
                else:
                    account_info = None
                    hide_account = True
                    for item in online:
                        remaining = deadline - loop.time()
                        if remaining <= 0:
                            hide_account = False
                            break
                        try:
                            info = await asyncio.wait_for(
                                self.client.account_profile(item["device_id"], devices), remaining)
                        except APIError as error:
                            if error.auth_invalid:
                                # The optional profile route can report an
                                # account-scoped auth error while the device
                                # session remains valid. Revalidate the
                                # required device route before signing out.
                                try:
                                    remaining = deadline - loop.time()
                                    if remaining <= 0:
                                        hide_account = False
                                        continue
                                    await asyncio.wait_for(self.client.devices(), remaining)
                                except APIError as verify:
                                    if verify.auth_invalid:
                                        raise
                                    hide_account = False
                                except (aiohttp.ClientError, OSError, asyncio.TimeoutError):
                                    hide_account = False
                                continue
                            if str(error.code) not in ("404", "405"):
                                hide_account = False
                            continue
                        except ProtocolError:
                            # A stable but unsupported identity shape is
                            # different from a transient network failure:
                            # after all online devices fail this way, hide
                            # the optional entry and keep the retry path for
                            # explicit network errors.
                            continue
                        except (aiohttp.ClientError, OSError, asyncio.TimeoutError):
                            hide_account = False
                            continue
                        account_info = info
                        break
                    if account_info is not None:
                        self.emit("account", info=account_info, devices=devices)
                    else:
                        self.emit("account_unavailable", devices=devices,
                                      hide_account=hide_account,
                                      message=t("账号资料不可用，请在设置中退出登录"))
        elif action == "sessions":
            await self.cancel_session()
            self.model = None
            self.device_id = data["device_id"]
            if self.demo:
                result = {"items": [s for s in self.demo_sessions() if s["id"] not in self.demo_deleted], "has_more": False}
            else:
                self.client.device_id = self.device_id
                result = await self.client.sessions(data.get("before"))
            self.emit("sessions", **result)
            self.last_sessions = result["items"]
        elif action == "options":
            if data["device_id"] != self.device_id:
                raise APIError(t("请重新打开会话"))
            sid = data.get("session_id")
            if sid is not None and (self.model is None or not self.model.synced or self.model.session_id != sid):
                raise APIError(t("会话尚未同步，请等待连接恢复"))
            self.option_data = None
            if self.demo:
                catalog = dict(items=[dict(model="demo/kimi", display_name="Kimi Demo", capabilities=["thinking", "always_thinking"], support_efforts=["low", "high", "max"], default_effort="high"),
                                      dict(model="demo/basic", display_name="Basic Demo", capabilities=[]),
                                      dict(model="demo/flexible", display_name="Flexible Demo", capabilities=["thinking"], support_efforts=["low", "high"], default_effort="high")])
                defaults = dict(default_model="demo/kimi", thinking=dict(enabled=True, effort="high"), default_permission_mode="manual")
                current = self.demo_configs.get(sid, dict(model="demo/kimi", thinking="high", permission_mode="manual"))
                status = dict(model=current["model"], thinking_level=current["thinking"], permission=current["permission_mode"]) if sid is not None else None
                result = options_data(catalog, defaults, status)
            else:
                result = await self.client.session_options(sid)
            self.option_data, self.option_session_id, self.option_device_id = result, sid, self.device_id
            self.emit("options", session_id=sid, data=result)
        elif action == "directory_home":
            home = dict(home="/demo", recent_roots=["/demo/cardputer", "/demo/keyboard"]) if self.demo else await self.client.directory_home()
            self.emit("directory_home", items=home_choices(home, self.last_sessions))
        elif action == "directory":
            path = absolute_directory(data["path"])
            if self.demo:
                children = {"/demo/cardputer": ["apps", "frame", ".config"], "/demo/cardputer/apps": ["kimi-remote"], "/demo": ["cardputer", "keyboard"], "/": ["demo"]}
                names = [n for n in children.get(path, []) if data.get("show_hidden") or not n.startswith(".")]
                result = dict(path=path, parent=parent_directory(path), items=[dict(path=path.rstrip("/") + "/" + name, name=name) for name in names],
                              truncated=False, show_hidden=bool(data.get("show_hidden")))
            else:
                result = await self.client.directory(path, data.get("show_hidden", False))
            self.emit("directory", **result)
        elif action == "open":
            await self.cancel_session()
            self.model = Conversation(data["session_id"], created=data.get("created", False))
            self.timeline = Timeline()
            self.publish(self.model)
            self.stream_task = asyncio.create_task(self.run_stream(self.model))
            self.history_task = asyncio.create_task(self.read_history(self.model, data.get("display_mode", "detailed")))
            self.status_task = asyncio.create_task(self.watch_status(self.model))
        elif action == "more":
            if self.model is None or data["session_id"] != self.model.session_id or data["device_id"] != self.device_id:
                raise APIError(t("请重新打开会话"))
            if (self.timeline.loading or self.timeline.full
                    or (not self.timeline.has_more and not self.timeline.error)):
                return
            await self._cancel("history_task")
            self.history_task = asyncio.create_task(self.read_history(self.model, data.get("display_mode", "detailed")))
        elif action == "load_entry":
            if (self.model is None or self.timeline is None
                    or data.get("session_id") != self.model.session_id
                    or data.get("device_id") != self.device_id
                    or not self.model.synced):
                raise APIError(t("会话尚未同步，请等待连接恢复"))
            target = data.get("entry_id")
            if not isinstance(target, tuple) or len(target) != 2:
                raise ProtocolError(t("会话条目标识格式不兼容"))
            if self.demo:
                source = next((item for item in self.model.snapshot()["entries"] if item["id"] == target), None)
                if source is None:
                    raise APIError(t("无法加载完整正文，请在电脑端查看"))
                self.timeline.hydrate(source)
                self.publish(self.model)
            else:
                cursor = None
                for _ in range(8):
                    page = await self.client.history(self.model.session_id, self.model.dialect, cursor, page_size=1)
                    source = next((item for item in page["entries"] if item["id"] == target), None)
                    if source is not None:
                        self.timeline.hydrate(source)
                        self.publish(self.model)
                        break
                    if not page["has_more"] or page["cursor"] is None or page["cursor"] == cursor:
                        raise APIError(t("无法加载完整正文，请在电脑端查看"))
                    cursor = page["cursor"]
                else:
                    raise APIError(t("无法加载完整正文，请在电脑端查看"))
        elif action == "create":
            if (self.option_data is None or self.option_session_id is not None
                    or self.option_device_id != self.device_id or data["device_id"] != self.device_id):
                raise APIError(t("请先读取并选择会话配置"))
            selected = SessionOptions(self.option_data).validate(data["agent_config"])
            self.option_data = None
            result = {"id": "demo-new", "title": t("新会话"), "metadata": {"cwd": data["cwd"]}} if self.demo else await self.client.create_session(data["cwd"])
            if self.demo:
                self.demo_empty.add(result["id"])
                self.demo_configs[result["id"]] = selected
            else:
                try:
                    await self.client.configure_session(result["id"], selected)
                except APIError as error:
                    if error.auth_invalid:
                        self.error("create", error, created_session=result, configuration_error=True)
                        return
                    # Creation is already confirmed. Keep that identity and do
                    # not retry create, roll back, or disguise a partial result.
                    self.emit("created", session=result, display_mode=data.get("display_mode"), created=True,
                                  agent_config=selected, configuration_error=True)
                    return
                except Exception:
                    # Creation is already confirmed. Keep that identity and do
                    # not retry create, roll back, or disguise a partial result.
                    self.emit("created", session=result, display_mode=data.get("display_mode"), created=True,
                                  agent_config=selected, configuration_error=True)
                    return
            self.emit("created", session=result, display_mode=data.get("display_mode"), created=True,
                      agent_config=selected)
        elif action == "configure":
            sid = data["session_id"]
            if (data["device_id"] != self.device_id or self.model is None or not self.model.synced
                    or self.model.session_id != sid or self.option_session_id != sid or self.option_data is None
                    or self.option_device_id != self.device_id):
                raise APIError(t("会话尚未同步，请等待连接恢复"))
            patch = SessionOptions(self.option_data).patch(data["agent_config"])
            original = self.option_data["values"]
            self.option_data = None
            if self.demo:
                actual = dict(original, **patch)
                self.demo_configs[sid] = actual
            else:
                actual = await self.client.configure_session(sid, patch)
            self.option_data = None
            self.emit("configured", session_id=sid, values=actual, display_mode=data.get("display_mode"))
        elif action == "delete":
            if data["device_id"] != self.device_id or not any(s["id"] == data["session_id"] for s in self.last_sessions):
                raise APIError(t("会话列表已变化，请刷新后重新选择"))
            if self.demo:
                self.demo_deleted.add(data["session_id"])
                self.demo_empty.discard(data["session_id"])
            else:
                await self.client.delete_session(data["session_id"])
            self.last_sessions = [s for s in self.last_sessions if s["id"] != data["session_id"]]
            self.emit("deleted", session_id=data["session_id"], device_id=data["device_id"])
        elif action in ("send", "abort", "respond"):
            if self.model is None or not self.model.synced or self.model.session_id != data["session_id"]:
                raise APIError(t("会话尚未同步，请等待连接恢复"))
            if action == "send":
                if self.demo:
                    self.demo_empty.discard(self.model.session_id)
                    self.populate_demo(self.model, data["text"])
                    self.publish(self.model)
                else:
                    await self.client.prompt(self.model.session_id, data["text"])
                self.emit("sent", session_id=self.model.session_id)
            elif action == "abort":
                if not self.demo:
                    await self.client.abort(self.model.session_id)
                self.emit("notice", text=t("已请求中断，等待服务端更新"))
            else:
                interaction = self.model.interactions.get(data["interaction_id"])
                if interaction is None or interaction.get("kind") != "approval":
                    raise APIError(t("审批已失效或不支持此类型，请刷新"))
                if data["decision"] not in ("approved", "rejected"):
                    raise APIError(t("审批选择无效"))
                if interaction.get("request", {}).get("tool_name") == "ExitPlanMode" and data["decision"] == "approved":
                    raise APIError(t("计划选项请在电脑端确认"))
                if not self.demo:
                    await self.client.respond(self.model.session_id, data["interaction_id"],
                                              {"kind": "approval", "decision": data["decision"]})
                self.model.interactions.pop(data["interaction_id"], None)
                self.publish(self.model)
                self.emit("responded")

    def close(self):
        if self.stopped:
            return
        self.stopped = True
        if self.ready.wait(0.2):
            def cancel_all():
                for task in asyncio.all_tasks(self.loop):
                    task.cancel()
            self.loop.call_soon_threadsafe(cancel_all)
        self.thread.join(timeout=3)

    @staticmethod
    def demo_devices():
        return [dict(device_id="demo-workstation", alias=t("开发电脑 · 演示"), status="online", platform="linux"),
                dict(device_id="demo-laptop", alias=t("笔记本 · 演示"), status="offline", platform="darwin")]

    @staticmethod
    def demo_sessions():
        return [dict(id="demo-session", title=t("原生客户端开发"), busy=False, metadata={"cwd": "/demo/cardputer"}),
                dict(id="demo-review", title=t("检查键盘交互"), busy=True, metadata={"cwd": "/demo/keyboard"}),
                dict(id="demo-tests", title=t("运行测试并查看结果"), busy=False, metadata={"cwd": "/demo/tests"})]

    @staticmethod
    def populate_demo(model, prompt=None):
        model.dialect = "conversation"
        base = dict(session_id=model.session_id, agent_id="main", event_created_at="2026-11-07T00:00:00Z")
        model.apply({**base, "type": "turns", "has_more": False, "turns": [{"turn_id": "demo-turn", "items": [
            dict(item_id="user", type="user_message", text=prompt or t("请检查 Cardputer 客户端的显示和键盘。")),
            dict(item_id="thinking", type="reasoning", text=t("检查小屏布局、键盘焦点和历史阅读。")),
            dict(item_id="tool", type="tool_call", name="Shell", stage="completed", input_text="python3 -m unittest discover", output="Demo only: all tests passed."),
            dict(item_id="reply", type="assistant_message", text=t("已改用原生界面。\n\n中文会自动换行，阅读与输入各占一屏。数字 456 在输入时就是普通文字。\n\n这是离线合成数据，没有连接账号或执行命令。\n\n向下滚动可继续阅读。")),
            dict(item_id="internal", type="notification", title="Synthetic internal event", body="Hidden from message list"),
        ]}]})
        model.apply({**base, "type": "interaction", "interaction_id": "demo-approval", "status": "pending", "kind": "approval",
                     "request": {"tool_name": "Shell", "action": t("运行测试（离线演示）"), "tool_input_display": {"command": "python3 -m unittest discover"}, "expires_at": "2099-01-01T00:00:00Z"}})
