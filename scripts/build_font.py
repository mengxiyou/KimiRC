"""为 320×170 的启动界面预生成应用文案字形，动态正文由系统字体补全。"""
import json
import os
import struct
import sys
import unicodedata
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def rust_string(value):
    escapes = {'"': '\\"', "\\": "\\\\", "\n": "\\n", "\r": "\\r", "\t": "\\t"}
    return '"' + ''.join(escapes.get(c, c if ord(c) >= 32 else f"\\u{{{ord(c):x}}}") for c in value) + '"'


def build(destination):
    root = Path(__file__).resolve().parents[1]
    catalog = json.loads((root / "src/en.json").read_text(encoding="utf-8"))
    pairs = [f"    ({rust_string(k)}, {rust_string(v)})," for k, v in sorted(catalog.items())]
    destination.with_name("translations.rs").write_text("&[\n" + "\n".join(pairs) + "\n]\n", encoding="utf-8")
    font = ImageFont.truetype(os.getenv("KIMIRC_BUILD_FONT",
                                       "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
                              size=13, index=2)
    characters = set(chr(i) for i in range(32, 127))
    for path in [root / "src/en.json", *sorted((root / "rust").rglob("*.rs"))]:
        characters.update(c for c in path.read_text(encoding="utf-8") if c.isprintable())
    # Use the same Unicode categories for display, editing and remote writes.
    ranges = []
    for code in range(0x110000):
        category = unicodedata.category(chr(code))
        if category in ("Cc", "Cf", "Zl", "Zp") and code not in (9, 10, 0x200c, 0x200d):
            if ranges and ranges[-1][1] + 1 == code:
                ranges[-1][1] = code
            else:
                ranges.append([code, code])
    arms = " | ".join(f"0x{lo:x}..=0x{hi:x}" for lo, hi in ranges)
    destination.with_name("text-controls.rs").write_text(f"matches!(code, {arms})")
    with destination.open("wb") as out:
        for char in sorted(characters):
            image = Image.new("L", (16, 18))
            ImageDraw.Draw(image).text((0, 13), char, font=font, anchor="ls", fill=255)
            width = min(16, max(1, round(font.getlength(char))))
            out.write(struct.pack("<IB", ord(char), width))
            out.write(image.tobytes())


if __name__ == "__main__":
    build(Path(sys.argv[1]))
