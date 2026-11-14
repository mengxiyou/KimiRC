"""Read-only REST history projected with the same stable IDs as the live stream."""
from i18n import t
import json
import re

from protocol import ProtocolError, path_id
from folding import CHUNK, entry
from transcript import frame_key

MAX_HISTORY = 4 * 1024 * 1024
MAX_HISTORY_ITEMS = 2048


def text(value):
    value = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", value)


def history_path(session_id, dialect, before=None, page_size=1):
    base = "/sessions/" + path_id(session_id)
    if type(page_size) is not int or not 1 <= page_size <= 10:
        raise ProtocolError(t("历史分页大小无效"))
    if dialect == "transcript":
        return base + "/transcript?agent_id=main&page_size=" + str(page_size) + ("&before_turn=" + path_id(before) if before is not None else "")
    if dialect == "conversation":
        if before is not None and (type(before) is not int or before < 0):
            raise ProtocolError(t("历史游标无效"))
        return base + "/agents/main/turns?page_size=" + str(page_size) + ("&before_ordinal=" + str(before) if before is not None else "")
    raise ProtocolError(t("请等待会话协议同步后再查看历史"))


def history_page(data, dialect):
    """Project complete text without the live model's item/text truncation."""
    if not isinstance(data, dict) or type(data.get("has_more")) is not bool:
        raise ProtocolError(t("历史分页格式不兼容"))
    blocks = []
    entries = []
    cursor = None
    ordinal = None
    total = 0

    def add(key, role, value, role_kind=None):
        nonlocal total
        body = text(value)
        block = role + "\n" + (body or "…")
        total += len(block.encode("utf-8")) + 2
        if total > MAX_HISTORY:
            raise ProtocolError(t("单轮历史超过 4 MiB 阅读容量，请在电脑端查看"))
        blocks.append(block)
        if len(entries) == MAX_HISTORY_ITEMS:
            raise ProtocolError(t("单轮历史条目过多，请在电脑端查看"))
        entries.append(entry(key, role, body, role=role_kind))

    if dialect == "transcript":
        if data.get("agent_id") != "main" or not isinstance(data.get("items"), list):
            raise ProtocolError(t("历史正文格式不兼容"))
        for turn in data["items"]:
            if turn.get("kind") == "marker":
                continue
            if turn.get("kind") != "turn":
                continue
            if cursor is None:
                cursor, ordinal = turn["turnId"], turn.get("ordinal")
                path_id(cursor)
            tid = turn["turnId"]
            prompt_frame = any(f.get("kind") == "text" and f.get("role") == "user" and f.get("text") == turn.get("prompt")
                               for step in turn.get("steps", []) for f in step.get("frames", []))
            if turn.get("prompt") and not prompt_frame:
                add((tid, "prompt"), t("你"), turn["prompt"], "user_message")
            for si, step in enumerate(turn.get("steps", [])):
                for fi, frame in enumerate(step.get("frames", [])):
                    kind = frame.get("kind")
                    key = (tid, frame_key(step.get("stepId", str(si)), frame.get("frameId", str(fi))))
                    if kind in ("text", "thinking"):
                        if frame.get("role") not in (None, "user", "assistant"):
                            continue
                        role_kind = "reasoning" if kind == "thinking" else "user_message" if frame.get("role") == "user" else "assistant_message"
                        add(key, t("思考") if kind == "thinking" else t("你") if frame.get("role") == "user" else "Kimi", frame.get("text", ""), role_kind)
                    elif kind == "tool":
                        add(key, t("工具 · ") + text(frame.get("name", "")), "\n".join(text(frame[k]) for k in ("state", "input", "inputText", "output", "error") if k in frame), "tool_call")
    elif dialect == "conversation":
        if not isinstance(data.get("turns"), list):
            raise ProtocolError(t("历史正文格式不兼容"))
        for turn in sorted(data["turns"], key=lambda t: t["ordinal"]):
            if cursor is None:
                cursor = ordinal = turn["ordinal"]
                if type(cursor) is not int or cursor < 0:
                    raise ProtocolError(t("历史序号无效"))
            if turn.get("kind") == "system":
                continue
            tid = turn.get("turn_id", "ordinal:" + str(turn["ordinal"]))
            for index, item in enumerate(turn["items"]):
                kind = item.get("type")
                key = (tid, item.get("item_id", str(index)))
                if kind in ("user_message", "assistant_message", "reasoning"):
                    add(key, {"user_message": t("你"), "assistant_message": "Kimi", "reasoning": t("思考")}[kind], item.get("text", ""), kind)
                elif kind == "tool_call":
                    add(key, t("工具 · ") + text(item.get("name", "")), "\n".join(text(item[k]) for k in ("stage", "input", "input_text", "output", "error") if k in item), "tool_call")
    else:
        raise ProtocolError(t("历史协议不兼容"))
    if data["has_more"] and cursor is None:
        raise ProtocolError(t("历史分页缺少游标"))
    body = "\n\n".join(blocks) or t("此轮没有文字消息。")
    return dict(text=body, entries=entries, cursor=cursor, ordinal=ordinal, has_more=data["has_more"])
