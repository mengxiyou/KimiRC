import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from history import history_path, history_page, CHUNK
from protocol import ProtocolError


class HistoryTest(unittest.TestCase):
    def test_full_old_history_preserves_long_text_tools_and_prompt_once(self):
        long = "历史正文🙂" * 4000
        page = history_page(dict(agent_id="main", has_more=True, items=[dict(
            kind="turn", turnId="turn:2", ordinal=2, prompt="问题", steps=[dict(frames=[
                dict(kind="text", role="user", text="问题"),
                dict(kind="text", role="assistant", text=long),
                dict(kind="tool", name="Read", input={"path": "demo.py"}, output="完整输出尾部"),
            ])])]), "transcript")
        self.assertEqual(page["text"].count("问题"), 1)
        self.assertIn(long, page["text"])
        self.assertIn("完整输出尾部", page["text"])
        parts = [page["text"][i:i+CHUNK] for i in range(0, len(page["text"]), CHUNK)]
        self.assertEqual("".join(parts), page["text"])
        self.assertGreater(len(parts), 1)
        self.assertEqual(page["cursor"], "turn:2")

    def test_new_page_ordinal_zero_order_and_unknown_content(self):
        page = history_page(dict(has_more=False, turns=[
            dict(ordinal=1, items=[dict(type="assistant_message", text="第二轮")]),
            dict(ordinal=0, items=[dict(type="user_message", text="第一轮"), dict(type="compaction", summary="摘要")])]), "conversation")
        self.assertEqual(page["cursor"], 0)
        self.assertLess(page["text"].index("第一轮"), page["text"].index("第二轮"))
        self.assertNotIn("摘要", page["text"])

    def test_official_cursors_and_incompatible_shapes(self):
        self.assertEqual(history_path("s", "transcript", "turn:2"), "/sessions/s/transcript?agent_id=main&page_size=1&before_turn=turn%3A2")
        self.assertEqual(history_path("s", "conversation", 0), "/sessions/s/agents/main/turns?page_size=1&before_ordinal=0")
        for cursor in (-1, "2", True):
            with self.assertRaises(ProtocolError):
                history_path("s", "conversation", cursor)
        for data in ({"has_more": True, "turns": []}, {"has_more": "false", "turns": []}):
            with self.assertRaises(ProtocolError):
                history_page(data, "conversation")
