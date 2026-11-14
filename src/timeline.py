"""Bounded read-only history merged with live entries; never imports approvals."""
from collections import OrderedDict

from folding import entry
from history import MAX_HISTORY, MAX_HISTORY_ITEMS
from i18n import t
from protocol import MAX_ITEMS, MAX_VIEW, ProtocolError

MORE = ("__kimi_ui__", "more")
SCREEN_ITEMS = 4


def signature(item):
    return (item["title"], item["text"])


class Timeline:
    def __init__(self):
        self.history = OrderedDict()
        self.hydrated = OrderedDict()
        self.baselines = {}
        self.live = []
        self.cursor = None
        self.has_more = True
        self.loading = True
        self.error = False
        self.full = False
        self.ready = False
        self.revision = 0

    def checkpoint(self):
        return {item["id"]: signature(item) for item in self.live}

    def update_live(self, snapshot):
        self.live = snapshot.get("entries", [])
        removed_turns = set(snapshot.get("removed_turns", []))
        removed_items = set(snapshot.get("removed_items", []))
        for key in list(self.history):
            if key[0] in removed_turns or key in removed_items:
                del self.history[key]
                self.baselines.pop(key, None)
        for key in list(self.hydrated):
            if key[0] in removed_turns or key in removed_items:
                del self.hydrated[key]

    def hydrate(self, item):
        """Replace one clipped live item with its complete REST projection."""
        key = item.get("id") if isinstance(item, dict) else None
        if key is None or not isinstance(item.get("text"), str):
            raise ProtocolError(t("历史正文格式不兼容"))
        existing = self.history.get(key) or self.hydrated.get(key)
        if existing is not None and not existing.get("clipped") and len(existing["text"]) >= len(item["text"]):
            return False
        if key in self.history:
            self.history[key] = item
        else:
            self.hydrated[key] = item
            self.hydrated.move_to_end(key)
            while len(self.hydrated) > 8:
                self.hydrated.popitem(last=False)
        live_item = next((value for value in self.live if value.get("id") == key), None)
        self.baselines[key] = signature(live_item) if live_item is not None else signature(item)
        self.ready = True
        self.revision += 1
        return True

    def prepend(self, page, checkpoint):
        if page["has_more"] and (page["cursor"] is None or page["cursor"] == self.cursor):
            raise ProtocolError(t("历史游标未前进，请刷新会话"))
        additions = {item["id"]: item for item in page["entries"] if item["id"] not in self.history}
        merged = OrderedDict((item["id"], item) for item in page["entries"])
        merged.update(self.history)
        if (len(merged) > MAX_HISTORY_ITEMS - MAX_ITEMS
                or sum(len(e["text"].encode("utf-8")) for e in merged.values()) > MAX_HISTORY - MAX_VIEW * 4):
            self.full = True
            raise ProtocolError(t("已到历史显示上限，请在电脑端查看更早内容"))
        self.history = merged
        for key in additions:
            self.baselines[key] = checkpoint.get(key)
        self.cursor, self.has_more = page["cursor"], page["has_more"]
        self.ready, self.error = True, False
        self.revision += 1

    def entries(self):
        merged = OrderedDict(self.history)
        for item in self.hydrated.values():
            merged[item["id"]] = item
        for item in self.live:
            key = item["id"]
            saved = merged.get(key)
            # Keep complete REST bodies over identical/truncated live views.
            # If live changed after a request began, it wins over that response.
            if saved is None or (signature(item) != self.baselines.get(key) and not item.get("clipped")):
                merged[key] = item
        turns = OrderedDict()
        for key, value in merged.items():
            turns.setdefault(key[0], []).append(value)
        return [item for items in turns.values() for item in items]

    def snapshot(self, runtime):
        title = (t("正在加载历史…") if self.loading else t("历史显示已达上限") if self.full else
                 t("加载失败，重试") if self.error else t("更多") if self.has_more else t("没有更早消息"))
        more = dict(entry(MORE, title, ""), action="more", enabled=not self.loading and not self.full and (self.has_more or self.error))
        entries = self.entries()
        if not entries and self.ready:
            entries = [dict(entry(("__kimi_ui__", "empty"), t("暂无消息。按 6 输入。"), ""), action="empty")]
        return dict(runtime, entries=[more] + entries, history_loading=self.loading, history_ready=self.ready,
                    history_revision=self.revision, history_error=self.error)
