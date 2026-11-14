import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from auth_store import AuthStore, token_response
from protocol import Conversation, MAX_ITEMS, MAX_TEXT, ProtocolError, path_id
from controller import Mailbox


def frame(frame_type, **fields):
    return dict(type=frame_type, session_id="s", agent_id="main", **fields)


class ConversationTest(unittest.TestCase):
    def test_reconnect_replaces_history_and_clears_stale_approval(self):
        model = Conversation("s")
        baseline = frame("turns", turns=[dict(turn_id="t", items=[dict(item_id="i", type="assistant_message", text="你好")])])
        model.apply(baseline)
        model.apply(frame("item.delta", turn_id="t", item_id="i", field="text", delta="世界"))
        self.assertIn("你好世界", model.snapshot()["text"])
        model.apply(frame("interaction", interaction_id="a", kind="approval", status="pending"))
        model.disconnected()
        self.assertFalse(model.synced)
        self.assertFalse(model.interactions)
        model.apply(baseline)
        self.assertNotIn("世界", model.snapshot()["text"])
        self.assertTrue(model.synced)

    def test_new_baseline_clears_old_approval_and_runtime_state(self):
        model = Conversation("s")
        model.apply(frame("turns", turns=[dict(turn_id="t", status="running", items=[])]))
        model.apply(frame("interaction", interaction_id="old", kind="approval", status="pending"))
        model.runtime_status(dict(busy=True))
        model.apply(frame("turns", turns=[]))
        self.assertFalse(model.interactions)
        self.assertEqual(model.activity(), "unknown")
        self.assertIsNone(model.busy)

    def test_bounds_and_agent_isolation(self):
        model = Conversation("s")
        model.apply(frame("turns", turns=[]))
        other = frame("item.started", turn_id="t", item=dict(item_id="other", type="assistant_message", text="private"))
        other["agent_id"] = "other-agent"
        self.assertFalse(model.apply(other))
        for i in range(MAX_ITEMS + 10):
            model.apply(frame("item.started", turn_id="t", item=dict(item_id=str(i), type="assistant_message", text="a" * MAX_TEXT * 2)))
        self.assertEqual(len(model.items), MAX_ITEMS)
        self.assertLess(len(model.snapshot()["text"]), 50000)
        self.assertTrue(model.has_more)
        self.assertNotIn("private", model.snapshot()["text"])

    def test_updates_removal_unknown_protocol_and_unsafe_ids(self):
        model = Conversation("s")
        model.apply(frame("item.started", turn_id="t", item=dict(item_id="i", type="tool_call", name="Shell", input={"command": "echo demo"})))
        model.apply(frame("item.updated", turn_id="t", item_id="i", set={"output": "done"}))
        self.assertIn("echo demo", model.snapshot()["text"])
        self.assertIn("done", model.snapshot()["text"])
        model.apply(frame("turns.removed", turn_ids=["t"]))
        self.assertFalse(model.items)
        with self.assertRaises(ProtocolError):
            model.apply(frame("transcript.reset"))
        with self.assertRaises(ProtocolError):
            path_id("..")
        self.assertEqual(path_id("x/y?#"), "x%2Fy%3F%23")

    def test_mailbox_coalesces_stream_without_losing_errors(self):
        mailbox = Mailbox()
        mailbox.put("error", message="offline")
        for i in range(10000):
            mailbox.put("conversation", text=str(i))
        result = mailbox.drain()
        self.assertEqual(len(result), 2)
        self.assertEqual(result[-1]["text"], "9999")
        self.assertFalse(mailbox.drain())

    def test_turns_are_displayed_in_chronological_order(self):
        model = Conversation("s")
        model.apply(frame("turns", turns=[dict(turn_id="new", ordinal=2, items=[dict(item_id="b", type="assistant_message", text="second")]), dict(turn_id="old", ordinal=1, items=[dict(item_id="a", type="assistant_message", text="first")])]))
        text = model.snapshot()["text"]
        self.assertLess(text.index("first"), text.index("second"))

    def test_snapshot_entries_keep_message_roles_for_filtered_views(self):
        model = Conversation("s")
        model.apply(frame("turns", turns=[dict(turn_id="t", items=[
            dict(item_id="u", type="user_message", text="question"),
            dict(item_id="r", type="reasoning", text="thinking"),
            dict(item_id="tool", type="tool_call", name="Shell", output="done"),
            dict(item_id="a", type="assistant_message", text="answer")])]))
        self.assertEqual([item["role"] for item in model.snapshot()["entries"]],
                         ["user_message", "reasoning", "tool_call", "assistant_message"])


@unittest.skipUnless(os.name == "posix", "POSIX credentials")
class CredentialTest(unittest.TestCase):
    def test_atomic_private_storage_and_separate_browser_profile(self):
        with tempfile.TemporaryDirectory() as root:
            store = AuthStore(root)
            token = token_response(dict(access_token="synthetic-access", refresh_token="synthetic-refresh", expires_in=120))
            store.save(token)
            self.assertEqual(store.load(), token)
            self.assertEqual(store.path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(Path(root).stat().st_mode & 0o777, 0o700)
            self.assertEqual(list(Path(root).iterdir()), [store.path])
            store.clear()
            self.assertIsNone(store.load())
            for expires in (0, float("nan"), -1):
                with self.assertRaises(ValueError):
                    token_response(dict(access_token="a", refresh_token="b", expires_in=expires))


if __name__ == "__main__":
    unittest.main()
