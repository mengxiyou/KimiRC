"""Remote directory paths: never resolve them on the Cardputer filesystem."""
from i18n import t
import ntpath
import posixpath
import re

from protocol import ProtocolError, plain
from text_safety import is_disallowed_path_control

MAX_DIRECTORIES = 200


def path_module(path):
    return ntpath if re.match(r"^[A-Za-z]:", path) or path.startswith("\\\\") else posixpath


def absolute_directory(value):
    if (not isinstance(value, str) or not value or len(value) > 2048
            or any(is_disallowed_path_control(char) for char in value)):
        raise ProtocolError(t("目录路径无效，请填写电脑上的绝对路径"))
    module = path_module(value)
    drive, tail = module.splitdrive(value)
    if not module.isabs(value) or (module is ntpath and not drive):
        raise ProtocolError(t("需要电脑上的绝对路径，例如 /home/user/project 或 D:\\code\\project"))
    if module is posixpath and value.startswith("\\"):
        raise ProtocolError(t("Windows 路径需要盘符或完整网络共享路径"))
    return module.normpath(value)


def parent_directory(value):
    value = absolute_directory(value)
    module = path_module(value)
    parent = module.dirname(value)
    return parent if parent and parent != value else None


def child_directory(root, name):
    root = absolute_directory(root)
    if (not isinstance(name, str) or name in ("", ".", "..") or "/" in name or "\\" in name
            or any(is_disallowed_path_control(char) for char in name)):
        raise ProtocolError(t("目录列表包含无效名称"))
    module = path_module(root)
    result = absolute_directory(module.join(root, name))
    if module.normcase(module.dirname(result)) != module.normcase(root):
        raise ProtocolError(t("目录列表包含无效子路径"))
    return result


def directory_listing(data, show_hidden=False):
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list) or "parent" not in data:
        raise ProtocolError(t("远端目录列表格式不兼容"))
    root = absolute_directory(data.get("path"))
    parent = None if data["parent"] is None else absolute_directory(data["parent"])
    module = path_module(root)
    if parent != parent_directory(root):
        raise ProtocolError(t("远端目录的父路径不兼容"))
    result, seen = [], set()
    truncated = False
    for entry in data["entries"]:
        if not isinstance(entry, dict):
            raise ProtocolError(t("目录条目格式不兼容"))
        if entry.get("is_dir") is not True:
            raise ProtocolError(t("目录选择器返回了非目录条目"))
        name = entry.get("name")
        path = child_directory(root, name)
        if module.normcase(absolute_directory(entry.get("path"))) != module.normcase(path):
            raise ProtocolError(t("远端返回了非当前目录的条目"))
        if not show_hidden and name.startswith("."):
            continue
        key = module.normcase(path)
        if key not in seen:
            if len(result) == MAX_DIRECTORIES:
                truncated = True
                break
            result.append(dict(path=path, name=name))
            seen.add(key)
    return dict(path=root, parent=parent, items=result, truncated=truncated, show_hidden=bool(show_hidden))


def home_choices(data, sessions=()):
    if not isinstance(data, dict) or not isinstance(data.get("recent_roots"), list):
        raise ProtocolError(t("远端常用目录格式不兼容"))
    home = absolute_directory(data.get("home"))
    result, seen, anchors = [], set(), set()

    def add(path, label):
        try:
            path = absolute_directory(path)
        except ProtocolError:
            return
        module = path_module(path)
        key = module.normcase(path)
        if key not in seen and len(result) < MAX_DIRECTORIES:
            result.append(dict(path=path, name=plain(label or path, 100)))
            seen.add(key)
        drive = module.splitdrive(path)[0]
        anchors.add(drive + "\\" if module is ntpath else "/")

    for root in data["recent_roots"][:MAX_DIRECTORIES]:
        root = absolute_directory(root)
        add(root, path_module(root).basename(root) or root)
    add(home, t("电脑主目录"))
    for session in sessions[:30]:
        metadata = session.get("metadata") or {}
        if isinstance(metadata, dict) and metadata.get("cwd"):
            add(metadata["cwd"], t("近期目录"))
    for root in sorted(anchors):
        add(root, t("电脑根目录") if root == "/" else t("磁盘 / 共享根目录"))
    return result
