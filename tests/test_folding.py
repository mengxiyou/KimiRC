from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from folding import FoldState, CHUNK, VISIBLE_ITEMS, entry
from protocol import Conversation, MAX_ITEMS, MAX_VIEW
from history import history_page, MAX_HISTORY_ITEMS, ProtocolError


class FoldingTest(unittest.TestCase):
    def test_live_follows_latest_initial_new_item_and_stream_delta_only(self):
        state = FoldState(follow_latest=True)
        items = [entry('a', 'You', 'question'), entry('b', 'Kimi', 'x' * (CHUNK + 20))]
        self.assertTrue(state.replace(items))
        self.assertEqual(state.selected, 'b')
        self.assertFalse(state.expanded)
        self.assertEqual(state.parts['b'], 0)
        state.move(-1)
        state.offsets['a'] = 12
        self.assertFalse(state.replace(items))  # Connection/status-only refresh.
        self.assertEqual(state.selected, 'a')
        self.assertEqual(state.offsets['a'], 12)
        state.replace(items + [entry('c', 'Kimi', 'stream')])
        self.assertEqual(state.selected, 'c')
        self.assertFalse(state.replace(items + [entry('c', 'Kimi', 'stream')]))
        self.assertNotIn('c', state.expanded)
        self.assertTrue(state.replace(items + [entry('c', 'Kimi', 'stream delta')]))
        self.assertNotIn('c', state.expanded)
        state.toggle()
        state.replace(items + [entry('c', 'Kimi', 'stream delta again')])
        self.assertIn('c', state.expanded)  # Explicit expansion survives updates.
        self.assertFalse(state.replace(items))  # Removing an item is not new content.
        state.replace([])
        self.assertTrue(state.replace(items))
        self.assertEqual(state.selected, 'b')

    def test_new_entries_collapsed_focus_and_expansion_survive_updates(self):
        state = FoldState()
        state.replace([entry(("t", "a"), "You", "same"), entry(("t", "b"), "Kimi", "same")])
        self.assertEqual(state.index, 1)
        self.assertFalse(state.expanded)
        state.move(-1)
        state.toggle()
        state.offsets[state.selected] = 24
        state.replace([entry(("t", "a"), "You", "changed"), entry(("t", "b"), "Kimi", "same"), entry(("t", "c"), "Kimi", "new")])
        self.assertEqual(state.selected, ("t", "a"))
        self.assertEqual(state.expanded, {("t", "a")})
        self.assertEqual(state.offsets[state.selected], 24)
        state.toggle()
        self.assertFalse(state.expanded)

    def test_removed_entries_prune_state_and_choose_nearest(self):
        state = FoldState()
        state.replace([entry(str(i), "Kimi", "reply") for i in range(5)])
        state.move(-1)
        state.toggle()
        state.parts["3"], state.offsets["3"] = 1, 40
        state.replace([entry(str(i), "Kimi", "reply") for i in (0, 1, 2, 4)])
        self.assertEqual(state.selected, "4")
        self.assertFalse(state.expanded)
        self.assertNotIn("3", state.parts)
        self.assertNotIn("3", state.offsets)
        state.replace([])
        state.move(-1)
        state.toggle()
        self.assertIsNone(state.selected)

    def test_many_entries_windowed_and_long_body_parts_clamped(self):
        state = FoldState()
        state.replace([entry(str(i), "Kimi", "x" * (CHUNK + 1)) for i in range(100)])
        self.assertLessEqual(len(state.visible()), VISIBLE_ITEMS)
        self.assertEqual(state.part_count(state.entries[-1]), 2)
        state.parts["99"] = 1
        state.replace([entry("99", "Kimi", "short")])
        self.assertEqual(state.parts["99"], 0)
        for _ in range(110):
            state.move(-1)
        self.assertEqual(state.index, 0)

    def test_boundary_jumps(self):
        state = FoldState()
        state.replace([entry(str(i), "Kimi", "reply") for i in range(4)])
        state.move_to_boundary(-1)
        self.assertEqual(state.selected, "0")
        state.move_to_boundary(1)
        self.assertEqual(state.selected, "3")

    def test_boundary_jumps_skip_action_rows(self):
        state = FoldState()
        state.replace([dict(id=("ui", "more"), title="More", text="", action="more"),
                       entry("first", "You", "question"), entry("last", "Kimi", "reply")])
        state.move_to_boundary(-1)
        self.assertEqual(state.selected, "first")
        state.move_to_boundary(1)
        self.assertEqual(state.selected, "last")

    def test_live_entries_keep_ids_types_and_total_text_bound(self):
        model = Conversation("s")
        for i in range(MAX_ITEMS):
            model.put("turn", dict(item_id=str(i), type="assistant_message", text=str(i) + "x" * 8100))
        snapshot = model.snapshot()
        self.assertEqual(len(snapshot["entries"]), MAX_ITEMS)
        self.assertLessEqual(len(snapshot["text"]), MAX_VIEW)
        self.assertFalse(snapshot["entries"][0]["clipped"])
        self.assertGreater(sum(len(item["text"]) for item in snapshot["entries"]), MAX_VIEW)
        self.assertFalse(snapshot["entries"][-1]["clipped"])
        self.assertEqual(snapshot["entries"][-1]["id"], ("turn", str(MAX_ITEMS - 1)))

    def test_history_structured_items_preserve_full_bodies_and_bound_count(self):
        body = "你好" * 9000
        data = dict(has_more=False, turns=[dict(ordinal=3, items=[dict(type="assistant_message", text=body), dict(type="tool_call", name="Shell", output="done")])])
        result = history_page(data, "conversation")
        self.assertEqual(result["entries"][0]["text"], body)
        self.assertIn("Shell", result["entries"][1]["title"])
        self.assertNotEqual(result["entries"][0]["id"], result["entries"][1]["id"])
        data["turns"][0]["items"] = [dict(type="assistant_message", text="x")] * (MAX_HISTORY_ITEMS + 1)
        with self.assertRaises(ProtocolError):
            history_page(data, "conversation")
