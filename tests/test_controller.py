from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import asyncio
import concurrent.futures
import threading
from types import SimpleNamespace
from controller import Controller, Mailbox
from remote import APIError
from protocol import Conversation, ProtocolError
from timeline import Timeline
from folding import entry
from session_options import options_data
from test_session_options import CATALOG


class ControllerAuthTest(unittest.TestCase):
    def test_mailbox_preserves_write_context_across_auth_failures(self):
        mailbox = Mailbox()
        mailbox.put("signed_out", auth_invalid=True, failed_action="send",
                    unconfirmed_write=True, session_id="session", draft_text="draft")
        mailbox.put("signed_out", auth_invalid=True, failed_action="status",
                    unconfirmed_write=False)
        event = mailbox.drain()[0]
        self.assertTrue(event["unconfirmed_write"])
        self.assertEqual(event["failed_action"], "send")
        self.assertEqual(event["draft_text"], "draft")

    def test_mailbox_logout_scope_survives_later_auth_snapshot_without_stale_context(self):
        mailbox = Mailbox()
        mailbox.put("signed_out", logout=True, reason="logout")
        mailbox.put("signed_out", reason="auth_invalid", unconfirmed_write=True,
                    failed_action="send", draft_text="stale")
        event = mailbox.drain()[0]
        self.assertTrue(event["logout"])
        self.assertEqual(event["reason"], "auth_invalid")
        self.assertTrue(event["unconfirmed_write"])

        mailbox.put("signed_out", auth_invalid=True, reason="auth_invalid",
                    unconfirmed_write=True, failed_action="send", draft_text="old")
        mailbox.put("signed_out", reason="cancel_login")
        event = mailbox.drain()[0]
        self.assertEqual(event["reason"], "cancel_login")
        self.assertNotIn("unconfirmed_write", event)

    def test_post_timeout_rechecks_completed_enqueue(self):
        result = concurrent.futures.Future()
        result.set_result(True)
        abandoned = [False]
        self.assertTrue(Controller._post_timeout_result(result, threading.Lock(), abandoned))
        self.assertFalse(abandoned[0])

        result = concurrent.futures.Future()
        abandoned = [False]
        self.assertFalse(Controller._post_timeout_result(result, threading.Lock(), abandoned))
        self.assertTrue(abandoned[0])

    def test_auth_failure_emits_signed_out_without_error_page(self):
        controller = Controller.__new__(Controller)
        controller.mail = Mailbox()
        controller.error("open", APIError("expired", 401))
        events = controller.mail.drain()
        self.assertEqual([event["kind"] for event in events], ["signed_out"])
        self.assertTrue(events[0]["auth_invalid"])

    def test_auth_failure_marks_write_result_unconfirmed_and_keeps_draft_context(self):
        controller = Controller.__new__(Controller)
        controller.mail = Mailbox()
        controller.error("send", APIError("expired", 401), session_id="session", draft_text="你好，世界！")
        event = controller.mail.drain()[0]
        self.assertTrue(event["unconfirmed_write"])
        self.assertEqual(event["failed_action"], "send")
        self.assertEqual(event["draft_text"], "你好，世界！")

    def test_generic_http_error_does_not_clear_auth(self):
        controller = Controller.__new__(Controller)
        controller.mail = Mailbox()
        controller.error("open", APIError("forbidden by endpoint", 403))
        events = controller.mail.drain()
        self.assertEqual([event["kind"] for event in events], ["error"])

    def test_compact_history_counts_only_displayed_roles(self):
        entries = [dict(role="tool_call"), dict(role="thinking"),
                   dict(role="user_message"), dict(role="assistant_message")]
        self.assertEqual(Controller.history_visible_count(entries, "compact"), 2)
        self.assertEqual(Controller.history_visible_count(entries, "detailed"), 4)


class ControllerHistoryAuthTest(unittest.IsolatedAsyncioTestCase):
    async def test_load_entry_hydrates_clipped_live_body_from_history(self):
        controller = Controller.__new__(Controller)
        controller.mail = Mailbox()
        controller.demo = False
        controller.device_id = "device"
        controller.auth_invalidated = False
        controller.model = Conversation("session")
        controller.model.dialect = "conversation"
        controller.model.apply(dict(type="turns", session_id="session", agent_id="main", turns=[]))
        controller.model.put("turn", dict(item_id="item", type="assistant_message", text="prefix"))
        controller.timeline = Timeline()
        controller.timeline.update_live(controller.model.snapshot())
        full = entry(("turn", "item"), "Kimi", "complete body from REST", role="assistant_message")
        calls = []

        class Client:
            async def history(self, session_id, dialect, before, page_size):
                calls.append((session_id, dialect, before, page_size))
                return dict(entries=[full], cursor=None, has_more=False)

        controller.client = Client()
        await controller.execute("load_entry", dict(device_id="device", session_id="session",
                                                       entry_id=("turn", "item")))
        self.assertEqual(controller.timeline.entries()[0]["text"], "complete body from REST")
        self.assertEqual(calls, [("session", "conversation", None, 1)])
        self.assertEqual(controller.mail.drain()[0]["kind"], "conversation")

    async def test_background_history_auth_failure_returns_to_login(self):
        controller = Controller.__new__(Controller)
        controller.mail = Mailbox()
        controller.loop = asyncio.get_running_loop()
        controller.timeline = Timeline()
        controller.auth_invalidated = False
        controller.demo = False
        controller.model = Conversation("session")
        controller.model.dialect = "conversation"

        class FailingClient:
            token = "token"
            store = SimpleNamespace(clear=lambda: None)

            async def history(self, *args, **kwargs):
                raise APIError("expired", 401)

        controller.client = FailingClient()
        await controller.read_history(controller.model)
        events = controller.mail.drain()
        self.assertIn("signed_out", [event["kind"] for event in events])
        self.assertTrue(controller.auth_invalidated)

    async def test_auth_failure_cancels_sibling_session_tasks(self):
        controller = Controller.__new__(Controller)
        controller.mail = Mailbox()
        controller.loop = asyncio.get_running_loop()
        controller.auth_invalidated = False
        controller.auth_cleanup_task = None
        controller.client = SimpleNamespace(token="token", store=SimpleNamespace(clear=lambda: None), http=None)
        gate = asyncio.Event()

        async def waiting():
            await gate.wait()

        tasks = tuple(asyncio.create_task(waiting()) for _ in range(3))
        controller.history_task, controller.status_task, controller.stream_task = tasks
        controller.error("stream", APIError("expired", 401))
        await controller.auth_cleanup_task
        self.assertTrue(all(task.cancelled() for task in tasks))
        self.assertIsNone(controller.history_task)
        self.assertIsNone(controller.status_task)
        self.assertIsNone(controller.stream_task)

    async def test_create_auth_failure_goes_to_login_instead_of_partial_config_page(self):
        controller = Controller.__new__(Controller)
        controller.mail = Mailbox()
        controller.demo = False
        controller.device_id = "device"
        controller.option_device_id = "device"
        controller.option_session_id = None
        controller.option_data = options_data(CATALOG, dict(default_model="reasoner"))
        controller.auth_invalidated = False
        controller.loop = asyncio.get_running_loop()
        controller.auth_cleanup_task = None

        class FailingClient:
            token = "token"
            store = SimpleNamespace(clear=lambda: None)
            http = None

            async def create_session(self, _cwd):
                return dict(id="created")

            async def configure_session(self, _session_id, _values):
                raise APIError("expired", 401)

        controller.client = FailingClient()
        await controller.execute("create", dict(device_id="device", cwd="/demo",
                                                  agent_config=dict(model="reasoner", thinking="high",
                                                                    permission_mode="manual"),
                                                  display_mode="compact"))
        events = controller.mail.drain()
        self.assertEqual([event["kind"] for event in events], ["signed_out"])
        self.assertTrue(controller.auth_invalidated)
        self.assertEqual(events[0]["created_session"]["id"], "created")

    async def test_account_probe_tries_all_online_devices_before_hiding_item(self):
        controller = Controller.__new__(Controller)
        controller.mail = Mailbox()
        controller.demo = False
        calls = []

        class Client:
            async def devices(self):
                return [dict(device_id="first", status="online"), dict(device_id="second", status="online")]

            async def account_profile(self, device_id, _devices):
                calls.append(device_id)
                if device_id == "first":
                    raise ProtocolError("unsupported")
                return dict(client_id="client", user_id="user-2", device_count=2, online_count=2)

        controller.client = Client()
        await controller.execute("account", {})
        events = controller.mail.drain()
        self.assertEqual(calls, ["first", "second"])
        self.assertEqual(events[0]["kind"], "account")

    async def test_account_transient_failure_keeps_retry_entry(self):
        controller = Controller.__new__(Controller)
        controller.mail = Mailbox()
        controller.demo = False

        class Client:
            async def devices(self):
                return [dict(device_id="first", status="online")]

            async def account_profile(self, _device_id, _devices):
                raise OSError("temporary network failure")

        controller.client = Client()
        await controller.execute("account", {})
        event = controller.mail.drain()[0]
        self.assertEqual(event["kind"], "account_unavailable")
        self.assertFalse(event["hide_account"])

    async def test_account_unsupported_identity_hides_optional_entry(self):
        controller = Controller.__new__(Controller)
        controller.mail = Mailbox()
        controller.demo = False

        class Client:
            async def devices(self):
                return [dict(device_id="first", status="online")]

            async def account_profile(self, _device_id, _devices):
                raise ProtocolError("unsupported identity shape")

        controller.client = Client()
        await controller.execute("account", {})
        event = controller.mail.drain()[0]
        self.assertEqual(event["kind"], "account_unavailable")
        self.assertTrue(event["hide_account"])


if __name__ == "__main__":
    unittest.main()
