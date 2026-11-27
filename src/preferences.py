"""Small, atomic UI preferences; independent of account credentials."""
import json
import os
from pathlib import Path

from policy import private_directory

LANGUAGES = ("system", "zh", "en")
THEMES = ("dark", "light")
SEND_KEYS = ("enter", "ctrl_enter")
INPUT_METHODS = ("english", "pinyin")
DISPLAY_MODES = ("compact", "detailed")
MAX_SESSION_MODES = 64
MAX_PREFERENCES_BYTES = 32768


def session_key(device_id, session_id):
    """Return a bounded, collision-resistant local preference key."""
    return json.dumps([device_id, session_id], ensure_ascii=False, separators=(",", ":"))


def _session_modes(value):
    if not isinstance(value, dict):
        return {}
    valid = []
    for key, mode in value.items():
        if (isinstance(key, str) and 0 < len(key) <= 600
                and mode in DISPLAY_MODES):
            valid.append((key, mode))
    return dict(valid[-MAX_SESSION_MODES:])


def _last_session_config(value):
    if not isinstance(value, dict):
        return {}
    result = {}
    for key, limit in (("model", 256), ("thinking", 64), ("permission_mode", 64)):
        item = value.get(key)
        if isinstance(item, str) and 0 < len(item) <= limit and "\x00" not in item:
            result[key] = item
    if value.get("display_mode") in DISPLAY_MODES:
        result["display_mode"] = value["display_mode"]
    return result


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
        self.input_method, self.display_mode = "english", "compact"
        self.session_modes = {}
        self.last_session_config = {}
        try:
            with self.path.open("r", encoding="utf-8") as stream:
                raw = stream.read(MAX_PREFERENCES_BYTES + 1)
                if len(raw) > MAX_PREFERENCES_BYTES:
                    raise ValueError("Preferences file is too large")
                data = json.loads(raw)
            if isinstance(data, dict):
                self.language = data.get("language") if data.get("language") in LANGUAGES else "system"
                self.theme = data.get("theme") if data.get("theme") in THEMES else "dark"
                self.send_key = data.get("send_key") if data.get("send_key") in SEND_KEYS else "enter"
                self.input_method = data.get("input_method") if data.get("input_method") in INPUT_METHODS else "english"
                self.display_mode = data.get("display_mode") if data.get("display_mode") in DISPLAY_MODES else "compact"
                self.session_modes = _session_modes(data.get("session_modes", {}))
                self.last_session_config = _last_session_config(data.get("last_session_config", {}))
        except (OSError, ValueError):
            pass

    @property
    def resolved_language(self):
        return system_language() if self.language == "system" else self.language

    def save(self, language, theme, send_key=None, input_method=None, display_mode=None,
             session_modes=None, last_session_config=None):
        import tempfile
        send_key = self.send_key if send_key is None else send_key
        input_method = self.input_method if input_method is None else input_method
        display_mode = self.display_mode if display_mode is None else display_mode
        session_modes = self.session_modes if session_modes is None else _session_modes(session_modes)
        last_session_config = (self.last_session_config if last_session_config is None
                               else _last_session_config(last_session_config))
        if (language not in LANGUAGES or theme not in THEMES or send_key not in SEND_KEYS
                or input_method not in INPUT_METHODS or display_mode not in DISPLAY_MODES
                or len(session_modes) > MAX_SESSION_MODES):
            raise ValueError("Invalid UI preference")
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.directory.chmod(0o700)
        payload = dict(language=language, theme=theme, send_key=send_key,
                       input_method=input_method, display_mode=display_mode,
                       session_modes=session_modes, last_session_config=last_session_config)
        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(serialized.encode("utf-8")) > MAX_PREFERENCES_BYTES:
            raise ValueError("Preferences file is too large")
        fd, temporary = tempfile.mkstemp(prefix=".preferences-", dir=self.directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(serialized)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            Path(temporary).unlink(missing_ok=True)
        self.language, self.theme, self.send_key = language, theme, send_key
        self.input_method, self.display_mode = input_method, display_mode
        self.session_modes = dict(session_modes)
        self.last_session_config = dict(last_session_config)

    def session_display_mode(self, device_id, session_id):
        return self.session_modes.get(session_key(device_id, session_id), self.display_mode)

    def save_session_mode(self, device_id, session_id, mode):
        if mode not in DISPLAY_MODES:
            raise ValueError("Invalid display mode")
        modes = dict(self.session_modes)
        key = session_key(device_id, session_id)
        modes.pop(key, None)
        modes[key] = mode
        self.save(self.language, self.theme, self.send_key, self.input_method, self.display_mode,
                  session_modes=modes)

    def forget_session_mode(self, device_id, session_id):
        key = session_key(device_id, session_id)
        if key not in self.session_modes:
            return
        modes = dict(self.session_modes)
        del modes[key]
        self.save(self.language, self.theme, self.send_key, self.input_method, self.display_mode,
                  session_modes=modes)

    def save_last_session_config(self, values):
        values = _last_session_config(values)
        if set(values) - {"model", "thinking", "permission_mode", "display_mode"}:
            raise ValueError("Invalid session configuration")
        self.save(self.language, self.theme, self.send_key, self.input_method, self.display_mode,
                  last_session_config=values)

    def clear_last_session_config(self):
        self.save_last_session_config({})

    def clear_session_modes(self):
        """Do not carry per-session display choices across accounts."""
        if not self.session_modes:
            return
        self.save(self.language, self.theme, self.send_key, self.input_method, self.display_mode,
                  session_modes={})
