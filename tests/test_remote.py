"""Exercise real HTTP/WS transports against an isolated synthetic official-shaped server."""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from auth_store import AuthStore
from remote import RemoteClient, APIError
from protocol import Conversation, ProtocolError
from controller import Controller, Mailbox
from session_options import SessionOptions
from test_session_options import CATALOG
from timeline import Timeline, MORE


class RemoteTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.calls = []
        self.polls = 0
        self.ws_count = 0
        self.prompt_status = 200
        self.prompt_state = "running"
        self.protocol = 2
        self.transcript = False
        self.reject_legacy_subscription = False
        self.legacy_protocol = False
        self.retry_initial_subscription = False
        self.legacy_config = False
        self.mismatched_dialect = False
        self.malformed_frame = False
        self.empty_subscription = False
        self.accept_subscription = True
        self.empty_rest = dict(agent_id="main", items=[], has_more=False, interactions=[], pending_interactions=[])
        self.first_prompt = asyncio.Event()
        self.created_id = "created"
        self.delete_status = 200
        self.delete_result = True
        self.settings = dict(model='reasoner', thinking='high', permission_mode='auto')
        self.profile_status, self.ignore_profile = 200, False
        self.profile_bodies = []
        self.history_status = 200
        self.app = web.Application()
        self.app.router.add_route("*", "/{path:.*}", self.handle)
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await self.site.start()
        port = self.site._server.sockets[0].getsockname()[1]
        self.origin = f"http://localhost:{port}"
        self.client = RemoteClient(AuthStore(self.temp.name))
        self.client.relay = self.client.oauth = self.origin
        self.assertFalse(await self.client.start())

    async def asyncTearDown(self):
        await self.client.close()
        await self.runner.cleanup()
        self.temp.cleanup()

    async def handle(self, request):
        path = request.path
        self.calls.append((request.method, path))
        if path == "/api/oauth/device_authorization":
            return web.json_response(dict(user_code="DEMO-ONLY", device_code="synthetic-secret", verification_uri_complete="https://auth.kimi.com/demo?code=DEMO", expires_in=60, interval=1))
        if path == "/api/oauth/token":
            self.polls += 1
            if self.polls == 1:
                return web.json_response(dict(error="authorization_pending"), status=400)
            return web.json_response(dict(access_token="synthetic-access", refresh_token="synthetic-refresh", expires_in=300))
        if path == "/auth/exchange":
            body = await request.json()
            self.assertEqual(body["access_token"], "synthetic-access")
            response = web.Response(status=204)
            response.set_cookie("rc_session", "synthetic-cookie", httponly=True)
            return response
        if path == "/auth/logout":
            return web.Response(status=204)
        if path == "/redirect":
            raise web.HTTPFound("/should-not-follow")
        self.assertEqual(request.cookies.get("rc_session"), "synthetic-cookie")
        if path == "/v1/remote/devices":
            return web.json_response(dict(devices=[dict(device_id="d", alias="Demo", status="online")]))
        if path.endswith("/oauth/userinfo"):
            self.assertEqual(request.method, "GET")
            return web.json_response(dict(kind="ok", userInfo=dict(userId="user-123", nickname="Demo User",
                                                                    username="demo", email="demo@example.com")))
        if path.endswith('/models'):
            self.assertEqual(request.method, 'GET')
            return web.json_response(dict(code=0, data=CATALOG))
        if path.endswith('/config'):
            self.assertEqual(request.method, 'GET')
            return web.json_response(dict(code=0, data=dict(default_model='reasoner')))
        if path.endswith('/status'):
            self.assertEqual(request.method, 'GET')
            if self.legacy_config:
                return web.json_response(dict(code=40401, data={}), status=404)
            return web.json_response(dict(code=0, data=dict(busy=False, model=self.settings['model'],
                thinking_level=self.settings['thinking'], permission=self.settings['permission_mode'])))
        if path.endswith('/profile'):
            self.assertEqual(request.method, 'POST')
            body = await request.json()
            self.profile_bodies.append(body)
            if self.profile_status == 200 and not self.ignore_profile:
                self.settings.update(body['agent_config'])
            # Official response only exposes model; status is authoritative.
            return web.json_response(dict(code=0, data=dict(agent_config=dict(model=self.settings['model']))), status=self.profile_status)
        if path.endswith("/fs:home"):
            self.assertEqual(request.method, "GET")
            return web.json_response(dict(code=0, data=dict(home='/demo', recent_roots=['/demo/项目 & test'])))
        if path.endswith("/fs:browse"):
            self.assertEqual(request.method, "GET")
            folder = request.query['path']
            self.assertEqual(folder, '/demo/项目 & test')
            return web.json_response(dict(code=0, data=dict(path=folder, parent='/demo', entries=[dict(name='src', path=folder + '/src', is_dir=True)])))
        if path.endswith("/sessions"):
            if request.method == "POST":
                body = await request.json()
                self.assertEqual(body, dict(metadata=dict(cwd='/demo/项目 & test')))
                return web.json_response(dict(code=0, data=dict(id=self.created_id, metadata=body['metadata'])))
            return web.json_response(dict(code=0, data=dict(items=[dict(id="s", title="Synthetic")], has_more=False)))
        if path.endswith("/sessions/s") and request.method == "GET":
            return web.json_response(dict(code=0, data=dict(agent_config=dict(model=self.settings['model']))))
        if path.endswith("/transcript") or path.endswith("/agents/main/turns"):
            if request.query['page_size'] == '2':
                before = request.query.get('before_turn', request.query.get('before_ordinal'))
                end = int(before.split(':')[-1]) if before is not None else 4
                ordinals = list(range(max(0, end - 2), end))
                if path.endswith('/transcript'):
                    data = dict(agent_id='main', has_more=end > 2, items=[dict(kind='turn', turnId='turn:' + str(i),
                        ordinal=i, prompt='question ' + str(i), steps=[dict(stepId='s', frames=[
                            dict(frameId='a', kind='text', role='assistant', text='answer ' + str(i)),
                            dict(frameId='n', kind='notice', message='internal')])]) for i in ordinals])
                else:
                    data = dict(has_more=end > 2, turns=[dict(turn_id='turn:' + str(i), ordinal=i, items=[
                        dict(item_id='u', type='user_message', text='question ' + str(i)),
                        dict(item_id='a', type='assistant_message', text='answer ' + str(i))]) for i in ordinals])
                return web.json_response(dict(code=0, data=data), status=self.history_status)
            self.assertEqual(request.query["page_size"], "1")
            if path.endswith("/transcript"):
                self.assertEqual(request.query["agent_id"], "main")
                if "before_turn" not in request.query:
                    return web.json_response(dict(code=0, data=self.empty_rest))
                self.assertEqual(request.query["before_turn"], "turn:9")
                data = dict(agent_id="main", has_more=True, items=[dict(kind="turn", turnId="turn:8", ordinal=8, prompt="合成旧历史", steps=[])])
            else:
                self.assertEqual(request.query["before_ordinal"], "9")
                data = dict(has_more=True, turns=[dict(ordinal=8, items=[dict(type="assistant_message", text="合成新历史")])])
            return web.json_response(dict(code=0, data=data))
        if path.endswith("/prompts"):
            body = await request.json()
            self.assertEqual(body["content"], [dict(type="text", text="demo 456")])
            self.assertNotIn("permission_mode", body)
            self.first_prompt.set()
            receipt = dict(prompt_id=body.get("prompt_id", "generated"), user_message_id="user-1",
                           status=self.prompt_state, content=body["content"], created_at="2026-01-01T00:00:00Z")
            return web.json_response(dict(code=0 if self.prompt_status == 200 else 50001,
                                          data=receipt if self.prompt_status == 200 else {}), status=self.prompt_status)
        if path.endswith(":delete"):
            self.assertEqual(request.method, "POST")
            self.assertEqual(await request.json(), {})
            return web.json_response(dict(code=0, data=dict(deleted=self.delete_result)), status=self.delete_status)
        if path.endswith("/ws"):
            self.ws_count += 1
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            hello_payload = dict(protocol_version=self.protocol)
            if self.transcript:
                hello_payload["max_event_buffer_size"] = 1000
            if self.legacy_protocol:
                subscribe = await ws.receive_json()
                self.assertEqual(subscribe, dict(type="subscribe", request_id="legacy-sub",
                                                 session_id="s", agent_ids=["main"]))
                await ws.send_json(dict(type="ping"))
                await ws.send_json(dict(type="response", request_id=10, code=0))
                base = dict(session_id="s", agent_id="main")
                await ws.send_json(dict(**base, type="turns", turns=[dict(turn_id="t", items=[dict(item_id="i", type="assistant_message", text="你好")])], has_more=False))
                await ws.send_json(dict(**base, type="item.delta", turn_id="t", item_id="i", field="text", delta=f"世界{self.ws_count}"))
                await ws.send_json(dict(type="ping", payload=dict(nonce="test")))
                pong = await ws.receive_json()
                self.assertEqual(pong, dict(type="pong", payload=dict(nonce="test")))
                if self.ws_count == 1:
                    await asyncio.sleep(0.15)
                    await ws.close()
                else:
                    await ws.receive()
                return ws
            await ws.send_json(dict(type="server_hello", payload=hello_payload))
            if self.protocol != 2:
                await ws.receive()
                return ws
            hello = await ws.receive_json()
            subscribe = await ws.receive_json()
            self.assertEqual(hello["type"], "client_hello")
            expected = dict(session_id="s", transcript={"main": "delta", "*": "off"}) if self.transcript else dict(session_id="s", agent_ids=["main"])
            self.assertEqual(subscribe, dict(type="subscribe_v2", id="sub", payload=expected))
            if self.malformed_frame:
                await ws.send_str("{")
                await ws.receive()
                return ws
            wire_transcript = self.transcript
            subscription_id = "sub"
            if self.reject_legacy_subscription:
                await ws.send_json(dict(type="ack", id="sub", code=1, msg="invalid subscribe_v2 payload", payload={}))
                subscribe = await ws.receive_json()
                self.assertEqual(subscribe, dict(type="subscribe_v2", id="sub-transcript",
                                                 payload=dict(session_id="s", transcript={"main": "delta", "*": "off"})))
                wire_transcript = True
                subscription_id = "sub-transcript"
            ack = dict(type="ack", id=subscription_id, code=0, payload=dict(accepted=["s"] if self.accept_subscription else [], not_found=[] if self.accept_subscription else ["s"]))
            if not self.accept_subscription:
                await ws.send_json(ack)
                await ws.receive()
                return ws
            if self.retry_initial_subscription and self.ws_count == 1:
                await ws.send_json(dict(type="ack", id=subscription_id, code=0,
                                         payload=dict(accepted=[], not_found=["s"])))
                await ws.close()
                return ws
            if self.empty_subscription:
                await ws.send_json(ack)
                if not wire_transcript:
                    await ws.send_json(dict(type="turns", session_id="s", agent_id="main", turns=[], has_more=False))
                receiving = asyncio.create_task(ws.receive())
                prompted = asyncio.create_task(self.first_prompt.wait())
                try:
                    done, _ = await asyncio.wait([receiving, prompted], return_when=asyncio.FIRST_COMPLETED)
                    if prompted not in done:
                        return ws
                finally:
                    for task in (receiving, prompted):
                        task.cancel()
                    await asyncio.gather(receiving, prompted, return_exceptions=True)
                if wire_transcript:
                    from test_transcript import reset, append
                    await ws.send_json(reset())
                    await ws.send_json(append(4, "first reply", 11))
                else:
                    await ws.send_json(dict(type="item.started", session_id="s", agent_id="main", turn_id="t", item=dict(item_id="i", type="assistant_message", text="first reply")))
                await ws.receive()
                return ws
            if self.mismatched_dialect:
                await ws.send_json(ack)
                from test_transcript import reset
                await ws.send_json(reset())
                await ws.receive()
                return ws
            base = dict(session_id="s", agent_id="main")
            if wire_transcript:
                from test_transcript import reset, append
                await ws.send_json(reset())
                await ws.send_json(ack)
                await ws.send_json(dict(type="event.session.work_changed", session_id="s", payload={}))
                await ws.send_json(dict(type="session.meta.updated", session_id="s", payload={}))
                await ws.send_json(dict(type="interaction", session_id="s", interaction_id="approval-1",
                                         status="pending", kind="approval", question="Confirm"))
                await ws.send_json(append(4, f"世界{self.ws_count}", 11))
            else:
                await ws.send_json(ack)
                await ws.send_json(dict(**base, type="turns", turns=[dict(turn_id="t", items=[dict(item_id="i", type="assistant_message", text="你好")])], has_more=False))
                await ws.send_json(dict(**base, type="item.delta", turn_id="t", item_id="i", field="text", delta=f"世界{self.ws_count}"))
            await ws.send_json(dict(type="ping", payload=dict(nonce="test")))
            pong = await ws.receive_json()
            self.assertEqual(pong, dict(type="pong", payload=dict(nonce="test")))
            if self.ws_count == 1:
                await asyncio.sleep(0.15)
                await ws.close()
            else:
                await ws.receive()
            return ws
        return web.json_response(dict(code=40902, data={"resolved": False}))

    async def login(self):
        flow = await self.client.begin_login()
        flow["interval"] = 0.001
        await self.client.finish_login(flow)
        self.client.device_id = "d"

    async def test_official_flow_cookie_paths_and_no_write_retry(self):
        await self.login()
        self.assertEqual((await self.client.devices())[0]["device_id"], "d")
        self.assertEqual((await self.client.sessions())["items"][0]["id"], "s")
        await self.client.prompt("s", "demo 456")
        self.prompt_status = 500
        with self.assertRaises(APIError):
            await self.client.prompt("s", "demo 456")
        self.assertEqual(self.calls.count(("POST", "/devices/d/api/v1/sessions/s/prompts")), 2)
        with self.assertRaises(APIError):
            await self.client.respond("s", "expired", {"kind": "approval", "decision": "approved"})
        with self.assertRaises(APIError):
            await self.client.request("GET", "/redirect")
        self.assertNotIn(("GET", "/should-not-follow"), self.calls)
        await self.client.logout()
        self.assertIsNone(self.client.store.load())

    async def test_account_profile_reads_remote_identity(self):
        await self.login()
        self.client.device_id = "current"
        info = await self.client.account_profile("d", [dict(device_id="d", status="online")])
        self.assertEqual(info["user_id"], "user-123")
        self.assertEqual(info["nickname"], "Demo User")
        self.assertEqual(info["username"], "demo")
        self.assertIn(("GET", "/devices/d/api/v1/oauth/userinfo"), self.calls)
        self.assertEqual(self.client.device_id, "current")

    async def test_sessions_rejects_non_boolean_has_more(self):
        async def malformed(method, path, **kwargs):
            return dict(items=[], has_more="false")
        self.client.request = malformed
        with self.assertRaises(ProtocolError):
            await self.client.sessions()

    async def test_prompt_rejects_directional_format_controls_but_keeps_punctuation(self):
        self.client.device_id = "d"
        async def accepted(method, path, **kwargs):
            return {}
        self.client.request = accepted
        await self.client.prompt("s", "你好，世界！")
        with self.assertRaises(APIError):
            await self.client.prompt("s", "hello\u202e.txt")

    async def test_auth_rejection_requires_explicit_invalid_token_signal(self):
        self.assertFalse(RemoteClient._auth_rejection(400, {"error": "invalid_request"}))
        self.assertFalse(RemoteClient._auth_rejection(403, {"error": "forbidden"}))
        self.assertFalse(RemoteClient._auth_rejection(403, {"error": "unauthorized"}))
        self.assertFalse(RemoteClient._auth_rejection(403, {"message": "unauthorized by policy"}))
        self.assertTrue(RemoteClient._auth_rejection(400, {"error": "invalid_grant"}))
        self.assertFalse(RemoteClient._auth_rejection(403, {"code": 40101}))

    async def test_explicit_auth_override_keeps_endpoint_error_non_auth(self):
        self.assertFalse(APIError("endpoint", 401, auth_invalid=False).auth_invalid)
        self.assertTrue(APIError("expired", "40101").auth_invalid)

    async def test_generic_403_does_not_become_global_auth_failure(self):
        async def forbidden(method, url, **kwargs):
            return 403, {"error": "unauthorized"}
        self.client.raw = forbidden
        with self.assertRaises(APIError) as raised:
            await self.client.request("GET", "/devices/d/api/v1/sessions")
        self.assertFalse(raised.exception.auth_invalid)

    async def test_account_profile_validates_envelopes_and_identity_fields(self):
        async def auth_error(method, path, **kwargs):
            return dict(code=40101)
        self.client.request = auth_error
        with self.assertRaises(APIError) as raised:
            await self.client.account_profile("d")
        self.assertTrue(raised.exception.auth_invalid)

        async def request_id(method, path, **kwargs):
            return dict(id="request-123")
        self.client.request = request_id
        with self.assertRaises(ProtocolError):
            await self.client.account_profile("d")

    async def test_ws_reconnect_snapshot_replacement_and_heartbeat(self):
        await self.login()
        model = Conversation("s")
        snapshots = []
        done = asyncio.Event()
        def publish(snapshot):
            snapshots.append(snapshot)
            if "世界2" in snapshot["text"]:
                done.set()
        task = asyncio.create_task(self.client.stream(model, publish, lambda _: None))
        try:
            await asyncio.wait_for(done.wait(), timeout=5)
            self.assertNotIn("世界1", snapshots[-1]["text"])
            self.assertTrue(any(not s["synced"] for s in snapshots))
            if self.transcript:
                self.assertIn("approval-1", model.interactions)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_ws_falls_back_when_server_hello_omits_transcript_marker(self):
        await self.login()
        self.reject_legacy_subscription = True
        model = Conversation("s")
        done = asyncio.Event()

        def publish(snapshot):
            if "世界2" in snapshot["text"]:
                done.set()

        task = asyncio.create_task(self.client.stream(model, publish, lambda _: None))
        try:
            await asyncio.wait_for(done.wait(), timeout=5)
            self.assertEqual(model.dialect, "transcript")
            self.assertIn("世界2", model.snapshot()["text"])
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_ws_supports_legacy_flat_subscribe_without_server_hello(self):
        await self.login()
        self.legacy_protocol = True
        model = Conversation("s")
        done = asyncio.Event()
        snapshots = []

        def publish(snapshot):
            snapshots.append(snapshot)
            if "世界2" in snapshot["text"]:
                done.set()

        task = asyncio.create_task(self.client.stream(model, publish, lambda _: None))
        try:
            await asyncio.wait_for(done.wait(), timeout=6)
            self.assertEqual(model.dialect, "conversation")
            self.assertNotIn("世界1", snapshots[-1]["text"])
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_ws_malformed_frame_becomes_protocol_error(self):
        await self.login()
        self.malformed_frame = True
        model = Conversation("s")
        with self.assertRaises(ProtocolError):
            await asyncio.wait_for(self.client.stream(model, lambda _: None, lambda _: None), timeout=5)

    async def test_new_session_retries_transient_subscription_until_synced(self):
        await self.login()
        self.retry_initial_subscription = True
        model = Conversation("s", created=True)
        done = asyncio.Event()

        def publish(snapshot):
            if snapshot["synced"] and "世界2" in snapshot["text"]:
                done.set()

        task = asyncio.create_task(self.client.stream(model, publish, lambda _: None))
        try:
            await asyncio.wait_for(done.wait(), timeout=6)
            self.assertTrue(model.synced)
            self.assertFalse(model.created)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_read_only_history_for_both_official_dialects(self):
        await self.login()
        old = await self.client.history("s", "transcript", "turn:9")
        new = await self.client.history("s", "conversation", 9)
        self.assertIn("合成旧历史", old["text"])
        self.assertIn("合成新历史", new["text"])
        self.assertEqual(old["cursor"], "turn:8")
        self.assertEqual(new["cursor"], 8)
        self.assertFalse(any(method != "GET" for method, path in self.calls if path.startswith("/devices/")))

    async def test_folder_picker_reads_only_until_explicit_create(self):
        await self.login()
        home = await self.client.directory_home()
        path = home['recent_roots'][0]
        listing = await self.client.directory(path)
        self.assertEqual(listing['items'][0]['path'], path + '/src')
        self.assertFalse(any(method != 'GET' for method, route in self.calls if route.startswith('/devices/')))
        result = await self.client.create_session(listing['path'])
        self.assertEqual(result['metadata']['cwd'], path)
        self.assertEqual(self.calls.count(('POST', '/devices/d/api/v1/sessions')), 1)

    async def test_create_session_rejects_malformed_title_and_path_metadata(self):
        self.client.device_id = "d"
        async def malformed_title(method, path, **kwargs):
            return dict(id="new", title=123, metadata=dict(cwd="/demo"))
        self.client.request = malformed_title
        with self.assertRaises(ProtocolError):
            await self.client.create_session("/demo")

        async def malformed_path(method, path, **kwargs):
            return dict(id="new", title="New", metadata=dict(cwd="/demo\u202e"))
        self.client.request = malformed_path
        with self.assertRaises(ProtocolError):
            await self.client.create_session("/demo")

        async def null_metadata(method, path, **kwargs):
            return dict(id="new", title=None, metadata=None)
        self.client.request = null_metadata
        result = await self.client.create_session("/demo")
        self.assertEqual(result["metadata"], {})

    async def test_incompatible_protocol_fails_closed(self):
        await self.login()
        self.protocol = 999
        model = Conversation("s")
        with self.assertRaises(ProtocolError):
            await asyncio.wait_for(self.client.stream(model, lambda _: None, lambda _: None), timeout=2)
        self.assertFalse(model.synced)

    async def test_session_options_read_only_and_save_only_changed_fields_with_readback(self):
        await self.login()
        options = SessionOptions(await self.client.session_options('s'))
        self.assertEqual(options.values, self.settings)
        self.assertFalse(any(method != 'GET' for method, route in self.calls if route.startswith('/devices/')))
        await self.client.configure_session('s', options.patch())
        self.assertFalse(self.profile_bodies)
        options.select('thinking', 'max')
        actual = await self.client.configure_session('s', options.patch())
        self.assertEqual(self.profile_bodies, [dict(agent_config=dict(thinking='max'))])
        self.assertEqual(actual['permission_mode'], 'auto')
        self.assertEqual(actual['thinking'], 'max')

    async def test_legacy_server_without_status_uses_profile_and_defaults(self):
        await self.login()
        self.legacy_config = True
        options = SessionOptions(await self.client.session_options('s'))
        self.assertEqual(options.values['model'], self.settings['model'])
        actual = await self.client.configure_session(
            's', dict(model='reasoner', thinking='max', permission_mode='auto'))
        self.assertEqual(actual, dict(model='reasoner', thinking='max', permission_mode='auto'))
        self.assertEqual(self.profile_bodies[-1], dict(agent_config=dict(model='reasoner', thinking='max', permission_mode='auto')))

    async def test_initial_rest_history_despite_empty_live_then_more_for_both_dialects(self):
        await self.login()
        for dialect in ('transcript', 'conversation'):
            controller = self.settings_controller()
            controller.loop = asyncio.get_running_loop()
            controller.timeline = Timeline()
            controller.model.dialect = dialect
            self.assertFalse(controller.model.items)
            await controller.read_history(controller.model)
            first = controller.mail.drain()[-1]
            self.assertEqual(len([e for e in first['entries'] if not e.get('action')]), 4)
            self.assertEqual(first['entries'][0]['id'], MORE)
            self.assertTrue(first['entries'][0]['enabled'])
            self.assertNotIn('internal', str(first['entries']))
            await controller.execute('more', dict(device_id='d', session_id='s'))
            await controller.history_task
            second = controller.mail.drain()[-1]
            self.assertEqual(len(second['entries']), 9)
            self.assertFalse(second['entries'][0]['enabled'])
            self.assertEqual(second['entries'][1]['text'], 'question 0')
            self.assertEqual(second['entries'][-1]['text'], 'answer 3')
        self.assertTrue(all(method == 'GET' for method, path in self.calls if path.startswith('/devices/')))

    async def test_history_retry_keeps_existing_messages_and_target_guard(self):
        await self.login()
        controller = self.settings_controller()
        controller.loop = asyncio.get_running_loop()
        controller.timeline = Timeline()
        controller.model.dialect = 'transcript'
        await controller.read_history(controller.model)
        before = controller.timeline.entries()
        self.history_status = 503
        await controller.read_history(controller.model)
        self.assertTrue(controller.timeline.error)
        self.assertEqual(controller.timeline.entries(), before)
        self.assertEqual(controller.timeline.cursor, 'turn:2')
        with self.assertRaises(APIError):
            await controller.execute('more', dict(device_id='wrong', session_id='s'))
        self.history_status = 200
        await controller.read_history(controller.model)
        self.assertFalse(controller.timeline.error)
        self.assertEqual(len(controller.timeline.entries()), 8)

    async def test_config_http_failure_and_ignored_patch_are_not_retried(self):
        await self.login()
        self.ignore_profile = True
        with self.assertRaises(APIError):
            await self.client.configure_session('s', dict(permission_mode='manual'))
        self.profile_status = 503
        with self.assertRaises(APIError):
            await self.client.configure_session('s', dict(thinking='max'))
        self.assertEqual(len(self.profile_bodies), 2)

    def settings_controller(self):
        controller = object.__new__(Controller)
        controller.demo, controller.device_id = False, 'd'
        controller.client, controller.mail = self.client, Mailbox()
        controller.model = Conversation('s')
        controller.model.synced = True
        controller.option_data = None
        return controller

    async def test_create_then_configure_partial_failure_keeps_identity_without_retry(self):
        await self.login()
        controller = self.settings_controller()
        await controller.execute('options', dict(device_id='d'))
        selected = controller.option_data['values']
        controller.mail.drain()
        self.profile_status = 503
        command = dict(device_id='d', cwd='/demo/项目 & test', agent_config=selected)
        await controller.execute('create', command)
        events = controller.mail.drain()
        self.assertEqual(events[0]['kind'], 'created')
        self.assertEqual(events[0]['session']['id'], 'created')
        self.assertTrue(events[0]['configuration_error'])
        with self.assertRaises(APIError):
            await controller.execute('create', command)
        self.assertEqual(self.calls.count(('POST', '/devices/d/api/v1/sessions')), 1)
        self.assertEqual(self.profile_bodies, [dict(agent_config=selected)])
        self.assertFalse(any(route.endswith(':delete') for _, route in self.calls))

    async def test_configuration_controller_rejects_stale_device_session_and_unsynced(self):
        await self.login()
        controller = self.settings_controller()
        await controller.execute('options', dict(device_id='d', session_id='s'))
        selected = dict(controller.option_data['values'], permission_mode='yolo')
        for device, sid in [('other', 's'), ('d', 'other')]:
            with self.assertRaises(APIError):
                await controller.execute('configure', dict(device_id=device, session_id=sid, agent_config=selected))
        controller.model.synced = False
        with self.assertRaises(APIError):
            await controller.execute('configure', dict(device_id='d', session_id='s', agent_config=selected))
        self.assertFalse(self.profile_bodies)
        controller.model.synced = True
        await controller.execute('configure', dict(device_id='d', session_id='s', agent_config=selected))
        self.assertEqual(self.profile_bodies, [dict(agent_config=dict(permission_mode='yolo'))])
        with self.assertRaises(APIError):
            await controller.execute('configure', dict(device_id='d', session_id='s', agent_config=selected))

    async def test_241_subscription_reset_delta_and_reconnect(self):
        self.transcript = True
        await self.test_ws_reconnect_snapshot_replacement_and_heartbeat()

    async def test_handshake_dialect_mismatch_fails_closed(self):
        await self.login()
        self.mismatched_dialect = True
        model = Conversation("s")
        with self.assertRaises(ProtocolError):
            await asyncio.wait_for(self.client.stream(model, lambda _: None, lambda _: None), timeout=2)
        self.assertFalse(model.synced)

    async def empty_session_flow(self, transcript):
        self.transcript, self.empty_subscription, self.created_id = transcript, True, "s"
        await self.login()
        session = await self.client.create_session('/demo/项目 & test')
        model = Conversation(session['id'])
        # Reconnecting to an empty session must also clear a stale local view.
        model.put('stale', dict(item_id='stale', type='assistant_message', text='stale'))
        empty, replied = asyncio.Event(), asyncio.Event()
        def publish(snapshot):
            if snapshot['synced'] and not snapshot['entries']:
                empty.set()
            if 'first reply' in snapshot['text']:
                replied.set()
        task = asyncio.create_task(self.client.stream(model, publish, lambda _: None))
        try:
            await asyncio.wait_for(empty.wait(), 2)
            self.assertTrue(model.synced)
            self.assertFalse(model.items)
            self.assertFalse(self.first_prompt.is_set())
            await self.client.prompt(session['id'], 'demo 456')
            await asyncio.wait_for(replied.wait(), 2)
            self.assertTrue(model.synced)
            self.assertEqual(self.ws_count, 1)
            self.assertEqual(self.calls.count(('POST', '/devices/d/api/v1/sessions')), 1)
            self.assertEqual(self.calls.count(('POST', '/devices/d/api/v1/sessions/s/prompts')), 1)
            self.assertEqual(self.calls.count(('GET', '/devices/d/api/v1/sessions/s/transcript')), int(transcript))
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_241_empty_created_session_ack_rest_then_first_prompt(self):
        await self.empty_session_flow(True)

    async def test_252_empty_turns_then_first_prompt(self):
        await self.empty_session_flow(False)

    async def test_ack_cannot_make_unknown_nonempty_or_pending_history_writable(self):
        self.transcript, self.empty_subscription = True, True
        await self.login()
        cases = [dict(has_more=False, items=[]),
                 dict(agent_id='main', has_more=False, items=[dict(kind='unknown')]),
                 dict(agent_id='main', has_more=False, items=[], pending_interactions=[dict(kind='approval')])]
        for data in cases:
            with self.subTest(data=data):
                self.empty_rest = data
                model = Conversation('s')
                with patch('remote.SYNC_TIMEOUT', .3), self.assertRaises(ProtocolError):
                    await asyncio.wait_for(self.client.stream(model, lambda _: None, lambda _: None), 2)
                self.assertFalse(model.synced)
        self.assertFalse(self.first_prompt.is_set())

    async def test_zero_code_ack_must_accept_the_selected_session(self):
        self.transcript, self.accept_subscription = True, False
        await self.login()
        model = Conversation('s')
        with self.assertRaises(APIError):
            await asyncio.wait_for(self.client.stream(model, lambda _: None, lambda _: None), 2)
        self.assertFalse(model.synced)
        self.assertNotIn(('GET', '/devices/d/api/v1/sessions/s/transcript'), self.calls)

    async def test_delete_official_action_requires_confirmed_result_and_never_retries(self):
        await self.login()
        await self.client.delete_session('s')
        self.delete_result = False
        with self.assertRaises(APIError):
            await self.client.delete_session('s')
        for status in (503, 401):
            self.delete_status = status
            with self.assertRaises(APIError):
                await self.client.delete_session('s')
        self.assertEqual(self.calls.count(('POST', '/devices/d/api/v1/sessions/s:delete')), 4)

    async def test_delete_controller_rejects_wrong_device_and_stale_selection(self):
        await self.login()
        controller = object.__new__(Controller)
        controller.demo, controller.device_id = False, 'd'
        controller.client, controller.mail = self.client, Mailbox()
        controller.last_sessions = [dict(id='s')]
        for device, session in [('different', 's'), ('d', 'not-selected')]:
            with self.assertRaises(APIError):
                await controller.execute('delete', dict(device_id=device, session_id=session))
        self.assertFalse(any(path.endswith(':delete') for _, path in self.calls))
        await controller.execute('delete', dict(device_id='d', session_id='s'))
        self.assertEqual(controller.last_sessions, [])
        self.assertEqual(controller.mail.drain(), [dict(kind='deleted', device_id='d', session_id='s')])
        with self.assertRaises(APIError):
            await controller.execute('delete', dict(device_id='d', session_id='s'))
        self.assertEqual(self.calls.count(('POST', '/devices/d/api/v1/sessions/s:delete')), 1)


if __name__ == "__main__":
    unittest.main()
