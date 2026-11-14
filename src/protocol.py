"""Bounded, pure model for the pinned official conversation WebSocket protocol."""
from i18n import t
from folding import entry
from collections import OrderedDict
import copy
import json
import re
from urllib.parse import quote

MAX_ITEMS = 96
MAX_TEXT = 8192
MAX_VIEW = 48000
VISIBLE_TYPES = {"user_message", "assistant_message", "reasoning", "tool_call"}


class ProtocolError(Exception):
    pass


def path_id(value):
    if not isinstance(value, str) or not value or len(value) > 256 or value in (".", ".."):
        raise ProtocolError(t("服务端返回无效标识"))
    return quote(value, safe="")


def plain(value, limit=MAX_TEXT):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)
    return text if len(text) <= limit else text[:limit] + t("\n[内容过长，已截断]")


def bounded_item(item):
    if not isinstance(item, dict) or not isinstance(item.get("item_id"), str):
        raise ProtocolError(t("会话条目格式不兼容"))
    result = {k: plain(item[k]) for k in ("text", "output", "input_text", "name", "error", "title", "body") if k in item}
    result["clipped"] = any(isinstance(item.get(k), str) and len(item[k]) > MAX_TEXT for k in ("text", "output", "input_text"))
    result.update({k: item[k] for k in ("item_id", "type", "status", "stage") if k in item})
    if "input" in item:
        result["input_text"] = plain(item["input"])
    return result


class Conversation:
    def __init__(self, session_id, created=False):
        self.session_id = session_id
        self.created = bool(created)
        self.agent_id = None
        self.items = OrderedDict()
        self.interactions = OrderedDict()
        self.synced = False
        self.running = False
        self.activity_known = False
        self.busy = None
        self.phase = None
        self.compacting = False
        self.activity_revision = 0
        self.removed_turns = set()
        self.removed_items = set()
        self.system_turns = set()
        self.has_more = False
        self.notice = ""
        self.dialect = None

    def disconnected(self):
        self.synced = False
        self.interactions.clear()
        self.running = False
        self.activity_known = False
        self.busy = None
        self.phase = None
        self.compacting = False
        self.activity_revision += 1

    def running_state(self, running, phase=None):
        self.running, self.activity_known, self.busy = running, True, None
        self.phase = phase if running else None
        self.activity_revision += 1

    def runtime_status(self, data):
        if not isinstance(data, dict) or type(data.get("busy")) is not bool:
            raise ProtocolError(t("会话运行状态格式不兼容"))
        self.busy, self.activity_known = data["busy"], True
        if not self.busy:
            self.running, self.phase, self.compacting = False, None, False

    def activity(self):
        if not self.synced:
            return "disconnected"
        if self.interactions:
            return "waiting"
        if self.compacting:
            return "working"
        if self.busy is True or self.running:
            return "thinking" if self.running and self.phase == "thinking" else "working"
        return "stopped" if self.activity_known else "unknown"

    def put(self, turn_id, item):
        item = bounded_item(item)
        self.items[(turn_id, item["item_id"])] = item
        while len(self.items) > MAX_ITEMS:
            self.items.popitem(last=False)
            self.has_more = True

    def apply(self, frame):
        if not isinstance(frame, dict):
            raise ProtocolError(t("会话帧格式不兼容"))
        kind = frame.get("type", "")
        if frame.get("session_id") != self.session_id:
            return False
        if kind.startswith("transcript."):
            raise ProtocolError(t("该服务端使用另一种 transcript 协议；请先适配其版本"))
        agent = frame.get("agent_id")
        if self.agent_id is None and kind == "turns":
            self.agent_id = agent
        if self.agent_id is not None and agent not in (None, self.agent_id):
            return False
        if kind == "turn.started" and frame.get("turn", {}).get("kind") == "system":
            self.system_turns.add(frame["turn"]["turn_id"])
            self.system_turns = set(list(self.system_turns)[-MAX_ITEMS:])
            return False
        if frame.get("turn_id", frame.get("turn", {}).get("turn_id")) in self.system_turns and kind != "turns.removed":
            return False
        if kind == "turns":
            if not isinstance(frame.get("turns"), list):
                raise ProtocolError(t("缺少会话历史"))
            self.items.clear()
            # A turns frame is an authoritative baseline. Do not carry an
            # approval or runtime state from the previous baseline into it.
            self.interactions.clear()
            self.running = False
            self.activity_known = False
            self.busy = None
            self.phase = None
            self.compacting = False
            self.activity_revision += 1
            self.system_turns = {turn["turn_id"] for turn in frame["turns"] if turn.get("kind") == "system"}
            self.has_more = bool(frame.get("has_more"))
            for turn in sorted(frame["turns"], key=lambda value: value.get("ordinal", 0)):
                if turn.get("status") in ("running", "ended"):
                    self.running_state(turn["status"] == "running")
                for item in turn.get("items", []):
                    if turn.get("kind") != "system":
                        self.put(turn["turn_id"], item)
            self.synced = True
        elif kind in ("item.started", "item.ended"):
            self.put(frame["turn_id"], frame["item"])
            if kind == "item.started":
                self.running_state(True, "thinking" if frame["item"].get("type") == "reasoning" else "working")
            elif self.phase == "thinking":
                self.phase = "working"
        elif kind in ("item.delta", "item.updated"):
            item = self.items.get((frame["turn_id"], frame["item_id"]))
            if item is None:
                return False
            if kind == "item.delta":
                self.running_state(True, "thinking" if item.get("type") == "reasoning" else "working")
                field = frame["field"]
                if field not in ("text", "input_text", "output"):
                    raise ProtocolError(t("不支持的增量字段"))
                joined = item.get(field, "") + frame["delta"]
                item["clipped"] = item.get("clipped", False) or len(joined) > MAX_TEXT
                item[field] = plain(joined)
            else:
                item.update(bounded_item({**item, **frame["set"]}))
        elif kind == "item.removed":
            key = (frame["turn_id"], frame["item_id"])
            self.items.pop(key, None)
            self.removed_items.add(key)
        elif kind == "turns.removed":
            removed = set(frame["turn_ids"])
            self.removed_turns.update(removed)
            self.items = OrderedDict((k, v) for k, v in self.items.items() if k[0] not in removed)
        elif kind == "interaction":
            iid = frame["interaction_id"]
            if frame.get("status") == "ended":
                self.interactions.pop(iid, None)
            elif frame.get("status") == "pending":
                if len(json.dumps(frame, ensure_ascii=False)) > 32000 or (len(self.interactions) >= 16 and iid not in self.interactions):
                    raise ProtocolError(t("待处理交互过大，请在电脑端查看"))
                self.interactions[iid] = copy.deepcopy(frame)
        elif kind == "agent":
            self.running_state(frame.get("status") == "running")
            self.compacting = frame.get("compacting") is True
        elif kind == "turn.started":
            self.running_state(True)
        elif kind == "turn.ended":
            self.running_state(False)
        elif kind == "notice":
            self.notice = plain(frame.get("title", ""), 200)
        elif kind == "turns.failed":
            raise ProtocolError(t("服务端无法同步会话历史"))
        else:
            return False
        return True

    def snapshot(self):
        blocks = []
        entries = []
        roles = {"user_message": t("你"), "assistant_message": "Kimi", "reasoning": t("思考"), "tool_call": t("工具"), "notification": t("通知"), "system": t("系统")}
        for key, item in self.items.items():
            kind = item.get("type", "unknown")
            if kind not in VISIBLE_TYPES:
                continue
            title = roles.get(kind, t("未知条目"))
            text = item.get("text", "")
            if kind == "tool_call":
                title += " · " + item.get("name", "")
                text = "\n".join(filter(None, [item.get("stage"), item.get("input_text"), item.get("output"), item.get("error")]))
            elif kind == "notification":
                text = item.get("title", "") + "\n" + item.get("body", "")
            blocks.append(title + "\n" + (text or "…"))
            entries.append(entry(key, title, text, item.get("clipped", False), role=kind))
        text = "\n\n".join(blocks)
        clipped = len(text) > MAX_VIEW
        if clipped:
            text = text[-MAX_VIEW:]
        # Keep each bounded item intact. The GTK view already renders only a
        # 32-row window and one selected body at a time; truncating the
        # aggregate snapshot used to turn older entries into an empty `…`.
        # `text` remains bounded for diagnostics and compatibility, while
        # `entries` are the lazy, per-message view consumed by the UI.
        return dict(text=text, entries=entries, has_more=self.has_more, synced=self.synced, running=self.running,
                    activity=self.activity(), removed_turns=list(self.removed_turns), removed_items=list(self.removed_items),
                    interactions=copy.deepcopy(list(self.interactions.values())), notice=self.notice)
