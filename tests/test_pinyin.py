import ctypes.util
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from pinyin_input import PinyinEngine, MAX_PINYIN, PRELOAD_CANDIDATES


@unittest.skipUnless(ctypes.util.find_library("pinyin"), "Requires system libpinyin15")
class PinyinTest(unittest.TestCase):
    def setUp(self):
        self.engine = PinyinEngine()

    def tearDown(self):
        self.engine.close()

    def test_phrase_and_partial_conversion_keep_unconsumed_input(self):
        for latin, chinese in (("nihao", "你好"), ("zhongwen", "中文"), ("shurufa", "输入法"), ("xi'an", "西安")):
            self.engine.update(latin)
            index = self.engine.candidates.index(chinese)
            self.assertEqual(self.engine.choose(index), chinese)
            self.assertEqual(self.engine.raw, "")
        self.engine.update("nihao")
        self.assertEqual(self.engine.choose(self.engine.candidates.index("你")), "你")
        self.assertEqual(self.engine.raw, "hao")
        self.assertIn("好", self.engine.candidates)
        self.engine.update("nihaoz")
        self.assertEqual(self.engine.choose(self.engine.candidates.index("你好")), "你好")
        self.assertEqual(self.engine.raw, "z")

    def test_cancel_bounds_and_invalid_candidate_do_not_lose_text(self):
        self.engine.update("ni")
        self.assertEqual(self.engine.choose(999), "")
        self.assertEqual(self.engine.raw, "ni")
        self.engine.update("")
        self.assertFalse(self.engine.candidates)
        for invalid in ("a" * (MAX_PINYIN + 1), "你好", "ni hao"):
            with self.assertRaises(ValueError):
                self.engine.update(invalid)

    def test_full_candidate_count_is_lazy(self):
        self.engine.update("ni")
        self.assertGreater(len(self.engine.candidates), 60)
        self.assertEqual(len(self.engine.candidates.values), PRELOAD_CANDIDATES)
        self.assertTrue(self.engine.candidates[60])
        self.assertEqual(len(self.engine.candidates.values), PRELOAD_CANDIDATES + 1)
