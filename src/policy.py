"""Official verification-link policy and private native paths."""
import os
from pathlib import Path

APP_ID = "kimi-remote"


def verification_url(value):
    from urllib.parse import urlsplit
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError as error:
        raise ValueError("官方授权地址格式无效") from error
    if (url.scheme != "https" or url.hostname not in ("auth.kimi.com", "www.kimi.com", "kimi.com")
            or port not in (None, 443) or url.username is not None or url.password is not None):
        raise ValueError("官方授权地址校验失败")
    return value


def private_directory(kind):
    defaults = {"config": ".config", "data": ".local/share", "cache": ".cache"}
    configured = os.environ.get(f"XDG_{kind.upper()}_HOME", "")
    if configured and Path(configured).is_absolute():
        root = Path(configured)
    else:
        home = os.environ.get("HOME", "")
        if not home or not Path(home).is_absolute():
            raise RuntimeError("缺少可用的用户目录，无法保存应用资料")
        root = Path(home) / defaults[kind]
    directory = root / APP_ID
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory.chmod(0o700)
    return directory
