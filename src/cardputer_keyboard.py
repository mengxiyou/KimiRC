"""CardputerZero hardware-key corrections for the native text editor.

The CardputerZero firmware exposes the Sym table as ordinary Linux evdev
keycodes.  Those keycodes describe a desktop keyboard's punctuation keys and
are therefore translated again by the ``us`` XKB layout (for example,
Sym+1 becomes ``[``).  Keep the correction local to the Cardputer app and
return the characters printed on the Cardputer key table.
"""

# Linux input-event-codes.h values emitted by the v5 CardputerZero Sym table.
# The values are deliberately kept numeric so this module remains usable by
# the small unit-test suite without importing GTK.
CARDPUTER_SYM_TEXT = {
    26: "!", 27: "@", 39: "#", 40: "$", 41: "%",
    43: "^", 51: "&", 52: "*", 53: "(", 94: ")",
    55: "~", 69: "`", 70: "_", 71: "-", 72: "+",
    73: "=", 74: "[", 75: "]", 76: "{", 77: "}",
    79: ";", 80: ":", 81: "'", 82: '"', 83: "<",
    85: ">", 86: "\\", 89: "|", 90: ",", 91: ".",
    92: "/", 93: "?",
}

# Keyvals produced by the app-private ``us + kimi`` layout for the same
# emitted evdev codes.  Keypad entries include both NumLock-on and NumLock-off
# values.  The
# v5 CardputerZero base table contains letters, digits and modifiers but no
# punctuation keys, so a matching keyval identifies a Sym-table event while
# still rejecting an XKB-code event for a normal base-layer letter.
CARDPUTER_SYM_KEYVALS = {
    26: {91}, 27: {93}, 39: {59}, 40: {39}, 41: {96}, 43: {92},
    51: {44}, 52: {46}, 53: {47}, 94: {65314}, 55: {65450},
    69: {65407}, 70: {65300}, 71: {65463, 65429},
    72: {65464, 65431}, 73: {65465, 65434}, 74: {65453},
    75: {65460, 65430}, 76: {65461, 65437}, 77: {65462, 65432},
    79: {65457, 65436}, 80: {65458, 65433}, 81: {65459, 65435},
    82: {65456, 65438}, 83: {65454, 65439},
    # The app-private XKB map emits GDK_KEY_greater (62); 0 and VoidSymbol
    # retain compatibility with older stock-us traces.  The same applies to
    # the bar key below.
    85: {62, 0, 0xFFFFFF},
    86: {60}, 89: {124, 0, 0xFFFFFF}, 90: {65318}, 91: {65317}, 92: {65315},
    93: {65319},
}


def symbol_for_hardware_keycode(hardware_keycode, keyval):
    """Return the intended Sym character for a GTK hardware key event.

    GTK backends differ on whether ``hardware_keycode`` is the native evdev
    code or the XKB code (evdev + 8).  Accept either form, but require the
    current keyval to disambiguate them.  The keyval is required because the
    same number can otherwise be a normal base-layer letter/function key.
    """
    try:
        code = int(hardware_keycode)
    except (TypeError, ValueError):
        return None
    if keyval is None:
        return None

    candidates = []
    for raw in (code, code - 8):
        if raw in CARDPUTER_SYM_TEXT and raw not in candidates:
            candidates.append(raw)
    if not candidates:
        return None

    # A normal base-layer key can collide with the native-code candidate when
    # a backend reports XKB codes.  The Cardputer Sym event's keyval is still
    # the layout result for the emitted evdev symbol, so reject candidates
    # whose current keyval does not match that result.
    candidates = [raw for raw in candidates
                  if keyval in CARDPUTER_SYM_KEYVALS.get(raw, ())]
    if not candidates:
        return None
    return CARDPUTER_SYM_TEXT[candidates[0]]
