"""Private native credentials, separate from the former WebKit profile."""
import json
import math
import os
import tempfile
import time
from pathlib import Path

from policy import private_directory


def token_response(data):
    if not isinstance(data, dict) or any(not isinstance(data.get(k), str) or not data[k] for k in ("access_token", "refresh_token")):
        raise ValueError("官方认证响应缺少令牌")
    expires = float(data.get("expires_in", 0))
    if not math.isfinite(expires) or expires <= 0:
        raise ValueError("官方认证响应有效期无效")
    return {"access_token": data["access_token"], "refresh_token": data["refresh_token"],
            "expires_at": time.time() + expires, "expires_in": expires}


class PrivateStore:
    filename = ""

    def __init__(self, directory=None):
        self.directory = Path(directory) if directory is not None else private_directory("config")
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.directory.chmod(0o700)
        self.path = self.directory / self.filename

    def read(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except FileNotFoundError:
            return None
        with os.fdopen(fd, "r", encoding="utf-8") as stream:
            if os.fstat(stream.fileno()).st_size > 16384:
                raise ValueError("本地认证文件无效，请退出登录后重试")
            os.fchmod(stream.fileno(), 0o600)
            data = json.load(stream)
            if not isinstance(data, dict):
                raise ValueError("本地认证文件格式无效")
            return data

    def save(self, token):
        fd, temporary = tempfile.mkstemp(prefix="." + self.path.stem + "-", dir=self.directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                os.fchmod(stream.fileno(), 0o600)
                json.dump(token, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def clear(self):
        self.path.unlink(missing_ok=True)


class AuthStore(PrivateStore):
    filename = "native-auth.json"

    def load(self):
        data = self.read()
        if data is None:
            return None
        if any(not isinstance(data.get(k), str) or not data[k] for k in ("access_token", "refresh_token")):
            raise ValueError("本地认证文件无效，请退出登录后重试")
        if not isinstance(data.get("expires_at"), (int, float)) or not math.isfinite(data["expires_at"]):
            raise ValueError("本地认证文件无效，请退出登录后重试")
        return data
