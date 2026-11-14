import ast
import json
from pathlib import Path
import re
import stat
import sys
import tempfile
from string import Formatter
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from preferences import Preferences, system_language, session_key
from i18n import ENGLISH, set_language, t
from protocol import Conversation
from history import history_page


class PreferenceTest(unittest.TestCase):
    def tearDown(self):
        set_language(system_language())

    def test_system_locale_precedence_and_fallback(self):
        for env, expected in [({}, "en"), ({"LANG": "zh_CN.UTF-8"}, "zh"),
                              ({"LANG": "zh-TW.UTF-8"}, "zh"), ({"LANG": "de_DE.UTF-8"}, "en"),
                              ({"LANG": "zh_CN.UTF-8", "LC_MESSAGES": "en_US.UTF-8"}, "en"),
                              ({"LANG": "en_US.UTF-8", "LANGUAGE": "zh_CN:en"}, "zh"),
                              ({"LANG": "zh_CN.UTF-8", "LC_ALL": "C", "LANGUAGE": "zh"}, "en")]:
            self.assertEqual(system_language(env), expected, env)

    def test_preferences_round_trip_corrupt_file_and_private_modes(self):
        with tempfile.TemporaryDirectory() as directory:
            prefs = Preferences(directory)
            self.assertEqual((prefs.language, prefs.theme), ("system", "dark"))
            prefs.save("en", "light")
            loaded = Preferences(directory)
            self.assertEqual((loaded.language, loaded.theme), ("en", "light"))
            self.assertEqual(stat.S_IMODE(prefs.path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(Path(directory).stat().st_mode), 0o700)
            prefs.path.write_text('{"language":"unsupported", "theme":{}}')
            self.assertEqual((Preferences(directory).language, Preferences(directory).theme), ("system", "dark"))
            prefs.path.write_text("broken")
            self.assertEqual(Preferences(directory).resolved_language, system_language())
            with self.assertRaises(ValueError):
                prefs.save("unknown", "dark")

    def test_failed_save_preserves_preferences_and_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            prefs = Preferences(directory)
            prefs.save("zh", "dark", "ctrl_enter")
            account = Path(directory) / "native-auth.json"
            account.write_text("synthetic account marker")
            with patch("preferences.os.replace", side_effect=OSError("synthetic read-only filesystem")):
                with self.assertRaises(OSError):
                    prefs.save("en", "light", "enter")
            self.assertEqual((prefs.language, prefs.theme), ("zh", "dark"))
            self.assertEqual(Preferences(directory).language, "zh")
            self.assertEqual(prefs.send_key, "ctrl_enter")
            self.assertEqual(Preferences(directory).send_key, "ctrl_enter")
            self.assertEqual(account.read_text(), "synthetic account marker")
            self.assertFalse(list(Path(directory).glob(".preferences-*")))

    def test_send_key_default_upgrade_and_persistence(self):
        with tempfile.TemporaryDirectory() as directory:
            prefs = Preferences(directory)
            self.assertEqual(prefs.send_key, "enter")
            for old in ({"language": "zh", "theme": "light"},
                        {"language": "zh", "theme": "light", "send_key": []}):
                prefs.path.write_text(json.dumps(old))
                prefs = Preferences(directory)
                self.assertEqual((prefs.language, prefs.theme, prefs.send_key), ("zh", "light", "enter"))
            prefs.save("zh", "light", "ctrl_enter")
            self.assertEqual(Preferences(directory).send_key, "ctrl_enter")
            prefs.save("en", "dark")  # Changing appearance preserves the send preference.
            self.assertEqual(Preferences(directory).send_key, "ctrl_enter")
            with self.assertRaises(ValueError):
                prefs.save("en", "dark", "unknown")

    def test_input_display_and_session_defaults_round_trip(self):
        with tempfile.TemporaryDirectory() as directory:
            prefs = Preferences(directory)
            self.assertEqual((prefs.input_method, prefs.display_mode), ("english", "compact"))
            prefs.save("zh", "dark", "enter", "pinyin", "detailed")
            prefs.save_session_mode("device", "session", "compact")
            prefs.save_last_session_config(dict(model="kimi", thinking="high",
                                                permission_mode="manual", display_mode="detailed"))
            loaded = Preferences(directory)
            self.assertEqual((loaded.input_method, loaded.display_mode), ("pinyin", "detailed"))
            self.assertEqual(loaded.session_display_mode("device", "session"), "compact")
            self.assertEqual(loaded.session_display_mode("other", "session"), "detailed")
            self.assertEqual(loaded.last_session_config["model"], "kimi")
            stored = json.loads(loaded.path.read_text(encoding="utf-8"))
            self.assertIn(session_key("device", "session"), stored["session_modes"])

    def test_session_modes_are_bounded_lru_and_deleted_sessions_are_pruned(self):
        with tempfile.TemporaryDirectory() as directory:
            prefs = Preferences(directory)
            for index in range(65):
                prefs.save_session_mode("device", "session-" + str(index), "compact")
            loaded = Preferences(directory)
            self.assertEqual(len(loaded.session_modes), 64)
            self.assertNotIn(session_key("device", "session-0"), loaded.session_modes)
            self.assertIn(session_key("device", "session-64"), loaded.session_modes)
            loaded.save_session_mode("device", "session-1", "detailed")
            self.assertIn(session_key("device", "session-1"), loaded.session_modes)
            loaded.forget_session_mode("device", "session-1")
            self.assertNotIn(session_key("device", "session-1"), loaded.session_modes)

    def test_app_translation_coverage_and_template_fields(self):
        messages = set()
        for name in ("main", "startup", "controller", "remote", "protocol", "history", "transcript", "directories", "appearance", "folded_view", "session_options", "timeline"):
            tree = ast.parse((ROOT / "src" / (name + ".py")).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.search("[\u4e00-\u9fff]", node.value):
                    if node.value != "中文":  # Native name remains recognizable in either UI language.
                        messages.add(node.value)
        self.assertFalse(messages - ENGLISH.keys(), messages - ENGLISH.keys())
        formatter = Formatter()
        fields = lambda value: {field for _, field, _, _ in formatter.parse(value) if field is not None}
        for source in messages:
            self.assertEqual(fields(source), fields(ENGLISH[source]), source)
            self.assertFalse(re.search("[\u4e00-\u9fff]", ENGLISH[source]), source)

    def test_translated_roles_leave_remote_text_unchanged(self):
        set_language("en")
        model = Conversation("synthetic")
        model.put("turn", dict(item_id="item", type="user_message", text="在线 / 你好 {name}"))
        self.assertEqual(model.snapshot()["text"], "You\n在线 / 你好 {name}")
        page = history_page(dict(has_more=False, turns=[dict(ordinal=1, items=[dict(type="user_message", text="在线 / 你好 {name}")])]), "conversation")
        self.assertEqual(page["text"], "You\n在线 / 你好 {name}")
        self.assertEqual(t("{count}项", count=12), "12 folders")
