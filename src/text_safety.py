"""Small, shared input safety rules for user-visible and remote prompt text."""
import unicodedata


# Keep ZWJ/ZWNJ usable in scripts and emoji, but reject all other Unicode
# format characters, including direction overrides, tags, soft hyphens and
# invisible separators that can make displayed text misleading.
FORMAT_CONTROLS = frozenset()


def is_disallowed_control(char):
    if char in "\n\t":
        return False
    return (unicodedata.category(char) in ("Cc", "Cs", "Zl", "Zp")
            or (unicodedata.category(char) == "Cf" and char not in "\u200c\u200d")
            or char in FORMAT_CONTROLS)


def is_disallowed_path_control(char):
    return char in "\n\t" or is_disallowed_control(char)
