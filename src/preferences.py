"""Small, atomic UI preferences; independent of account credentials."""
import json
import os
from pathlib import Path
import tempfile

from policy import private_directory

LANGUAGES = ("system", "zh", "en")
THEMES = ("dark", "light")
SEND_KEYS = ("enter", "ctrl_enter")


def system_language(environment=None):
    env = os.environ if environment is None else environment
    locale = env.get("LC_ALL") or env.get("LC_MESSAGES") or env.get("LANG") or "C"
    # LANGUAGE is a preference list, except in the explicit C/POSIX locale.
    if locale not in ("C", "POSIX"):
        locale = (env.get("LANGUAGE") or locale).split(":")[0]
    return "zh" if locale.lower().replace("-", "_").split("_")[0].split(".")[0] == "zh" else "en"


class Preferences:
    def __init__(self, directory=None):
        self.directory = Path(directory) if directory is not None else private_directory("config")
        self.path = self.directory / "preferences.json"
        self.language, self.theme, self.send_key = "system", "dark", "enter"
        try:
            with self.path.open("r", encoding="utf-8") as stream:
                data = json.loads(stream.read(4097))
            if isinstance(data, dict):
                self.language = data.get("language") if data.get("language") in LANGUAGES else "system"
                self.theme = data.get("theme") if data.get("theme") in THEMES else "dark"
                self.send_key = data.get("send_key") if data.get("send_key") in SEND_KEYS else "enter"
        except (OSError, ValueError):
            pass

    @property
    def resolved_language(self):
        return system_language() if self.language == "system" else self.language

    def save(self, language, theme, send_key=None):
        send_key = self.send_key if send_key is None else send_key
        if language not in LANGUAGES or theme not in THEMES or send_key not in SEND_KEYS:
            raise ValueError("Invalid UI preference")
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.directory.chmod(0o700)
        fd, temporary = tempfile.mkstemp(prefix=".preferences-", dir=self.directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                os.fchmod(stream.fileno(), 0o600)
                json.dump(dict(language=language, theme=theme, send_key=send_key), stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            Path(temporary).unlink(missing_ok=True)
        self.language, self.theme, self.send_key = language, theme, send_key
