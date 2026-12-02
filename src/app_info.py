"""Public application identity. Development versions are not shipped."""
from pathlib import Path

VERSION = "1.1.0"
AUTHOR_NAMES = {"zh": "梦西游啊游", "en": "mengxiyou"}
EMAIL = "gzp16@163.com"
PROJECT_URL = "https://github.com/mengxiyou/KimiRC"
MAINTAINER = f"{AUTHOR_NAMES['en']} <{EMAIL}>"


def startup_image(theme, language):
    return Path(__file__).resolve().parents[1] / "assets" / f"startup-{theme}-{language}.png"
