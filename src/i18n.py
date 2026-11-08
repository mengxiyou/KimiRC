"""Translations for application-owned text; remote content is never translated."""
import json
from pathlib import Path

from preferences import system_language

_language = system_language()
ENGLISH = json.loads((Path(__file__).with_name("en.json")).read_text(encoding="utf-8"))


def set_language(language):
    global _language
    _language = language


def t(message, **values):
    translated = ENGLISH.get(message, message) if _language == "en" else message
    return translated.format(**values) if values else translated
