import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from cardputer_keyboard import CARDPUTER_SYM_KEYVALS, CARDPUTER_SYM_TEXT, symbol_for_hardware_keycode

EXPECTED_SYM_TEXT = {
    26: "!", 27: "@", 39: "#", 40: "$", 41: "%", 43: "^",
    51: "&", 52: "*", 53: "(", 94: ")", 55: "~", 69: "`",
    70: "_", 71: "-", 72: "+", 73: "=", 74: "[", 75: "]",
    76: "{", 77: "}", 79: ";", 80: ":", 81: "'", 82: '"',
    83: "<", 85: ">", 86: "\\", 89: "|", 90: ",", 91: ".",
    92: "/", 93: "?",
}
EXPECTED_SYM_KEYVALS = {
    26: {91}, 27: {93}, 39: {59}, 40: {39}, 41: {96}, 43: {92},
    51: {44}, 52: {46}, 53: {47}, 94: {65314}, 55: {65450},
    69: {65407}, 70: {65300}, 71: {65463, 65429},
    72: {65464, 65431}, 73: {65465, 65434}, 74: {65453},
    75: {65460, 65430}, 76: {65461, 65437}, 77: {65462, 65432},
    79: {65457, 65436}, 80: {65458, 65433}, 81: {65459, 65435},
    82: {65456, 65438}, 83: {65454, 65439}, 85: {62, 0, 0xFFFFFF},
    86: {60}, 89: {124, 0, 0xFFFFFF}, 90: {65318}, 91: {65317},
    92: {65315}, 93: {65319},
}


class CardputerKeyboardTest(unittest.TestCase):
    def test_table_matches_independent_cardputer_fixture(self):
        self.assertEqual(CARDPUTER_SYM_TEXT, EXPECTED_SYM_TEXT)
        self.assertEqual(CARDPUTER_SYM_KEYVALS, EXPECTED_SYM_KEYVALS)

    def test_sym_table_uses_cardputer_symbols(self):
        self.assertEqual(symbol_for_hardware_keycode(26, 91), "!")
        self.assertEqual(symbol_for_hardware_keycode(34, 91), "!")  # XKB code
        self.assertEqual(symbol_for_hardware_keycode(59, 44), "&")
        self.assertEqual(symbol_for_hardware_keycode(60, 46), "*")
        self.assertEqual(symbol_for_hardware_keycode(61, 47), "(")
        self.assertEqual(symbol_for_hardware_keycode(93, 0), ">")
        self.assertEqual(symbol_for_hardware_keycode(93, 62), ">")
        self.assertEqual(symbol_for_hardware_keycode(97, 124), "|")
        self.assertEqual(symbol_for_hardware_keycode(101, 65319), "?")

    def test_all_sym_entries_work_with_numlock_on_or_off(self):
        for raw, expected in CARDPUTER_SYM_TEXT.items():
            for keyval in CARDPUTER_SYM_KEYVALS[raw]:
                self.assertEqual(symbol_for_hardware_keycode(raw, keyval), expected,
                                 (raw, keyval, "native"))
                self.assertEqual(symbol_for_hardware_keycode(raw + 8, keyval), expected,
                                 (raw, keyval, "xkb"))

    def test_xkb_code_does_not_capture_a_base_layer_letter(self):
        self.assertIsNone(symbol_for_hardware_keycode(55, ord("v")))
        self.assertEqual(symbol_for_hardware_keycode(55, 65450), "~")
        self.assertIsNone(symbol_for_hardware_keycode(43, ord("h")))

    def test_keypad_symbols_ignore_numlock_state(self):
        self.assertEqual(symbol_for_hardware_keycode(71, 65463), "-")
        self.assertEqual(symbol_for_hardware_keycode(79, 65429), "-")

    def test_missing_keyval_fails_closed(self):
        self.assertIsNone(symbol_for_hardware_keycode(26, None))
        self.assertIsNone(symbol_for_hardware_keycode(34, None))
        self.assertIsNone(symbol_for_hardware_keycode(93, None))

    def test_unknown_key_is_left_for_gtk(self):
        self.assertIsNone(symbol_for_hardware_keycode(28, 0))


if __name__ == "__main__":
    unittest.main()
