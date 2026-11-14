import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from protocol import Conversation, MAX_TEXT, ProtocolError
from i18n import t
from transcript import TranscriptAdapter, ResyncRequired, units


def reset():
    return dict(type="transcript.reset", session_id="s", payload=dict(agent_id="main", seq=10, has_more_older=False,
        snapshot=dict(items=[dict(kind="turn", turnId="t", state="running", prompt="你好", steps=[dict(stepId="step", frames=[
            dict(kind="text", role="assistant", frameId="f", text="你好😀")])])], interactions=[])))


def append(offset, text, seq):
    return dict(type="transcript.ops", session_id="s", payload=dict(agent_id="main", seq=seq, ops=[dict(op="append", target=dict(type="frame", turnId="t", stepId="step", frameId="f"), offset=offset, text=text)]))


class TranscriptTest(unittest.TestCase):
    def setUp(self):
        self.model = Conversation("s")
        self.adapter = TranscriptAdapter(self.model)
        self.adapter.apply(reset())

    def test_unicode_offsets_overlap_duplicates_and_gap(self):
        self.adapter.apply(append(4, "世界", 11))
        self.assertIn("你好😀世界", self.model.snapshot()["text"])
        self.adapter.apply(append(4, "世界", 12))
        self.assertNotIn("世界世界", self.model.snapshot()["text"])
        self.adapter.apply(append(5, "界！", 13))
        self.assertIn("你好😀世界！", self.model.snapshot()["text"])
        self.assertFalse(self.adapter.apply(append(0, "ignored", 13)))
        with self.assertRaises(ResyncRequired):
            self.adapter.apply(append(99, "gap", 14))
        with self.assertRaises(ResyncRequired):
            self.adapter.apply(append(0, "wrong", 14))

    def test_reset_removal_interactions_and_unknown_ops(self):
        self.adapter.apply(append(4, "live", 11))
        self.model.interactions["stale"] = dict(kind="approval")
        self.adapter.apply(reset())
        self.assertNotIn("live", self.model.snapshot()["text"])
        self.assertNotIn("stale", self.model.interactions)
        f = append(4, "", 11)
        f["payload"]["ops"] = [dict(op="interaction.upsert", interaction=dict(interactionId="a", interactionKind="approval", state="pending", request={}))]
        self.adapter.apply(f)
        self.assertIn("a", self.model.interactions)
        f["payload"]["seq"] = 12
        f["payload"]["ops"][0]["interaction"]["state"] = "approved"
        self.adapter.apply(f)
        self.assertFalse(self.model.interactions)
        f["payload"]["seq"] = 13
        f["payload"]["ops"] = [dict(op="items.remove", ids=["t"])]
        self.adapter.apply(f)
        self.assertFalse(self.model.items)
        f["payload"]["seq"] = 14
        f["payload"]["ops"] = [dict(op="unknown.write")]
        with self.assertRaises(ProtocolError):
            self.adapter.apply(f)

    def test_large_emoji_stream_stays_bounded(self):
        self.adapter.apply(append(4, "😀" * (MAX_TEXT + 100), 11))
        length = 4 + 2 * (MAX_TEXT + 100)
        self.adapter.apply(append(length, "next", 12))
        self.assertLess(len(self.model.snapshot()["text"]), MAX_TEXT + 200)
        self.assertIn(t("\n[内容过长，已截断]").strip(), self.model.snapshot()["text"])

    def test_display_sanitization_does_not_change_wire_offsets(self):
        self.adapter.apply(append(4, "\x1bA", 11))
        self.adapter.apply(append(6, "B", 12))
        self.assertIn("你好😀AB", self.model.snapshot()["text"])


if __name__ == "__main__":
    unittest.main()
