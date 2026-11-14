"""Kimi Code 2.4.1 transcript projection into the bounded native conversation.

Wire reference: 2c73f3f50af4fa7f2540ca0d2e33b07a1408e3a7,
packages/transcript/{contract/schema,ops/apply}.ts. Offsets count UTF-16 units.
"""
from i18n import t
import json

from protocol import MAX_TEXT, ProtocolError, plain


class ResyncRequired(Exception):
    pass


def units(text):
    return len(text.encode("utf-16-le")) // 2


def frame_key(step, frame):
    return json.dumps([step, frame], separators=(",", ":"))


class TranscriptAdapter:
    def __init__(self, model):
        self.model = model
        self.lengths = {}
        self.clipped = set()
        self.raw_text = {}
        self.seq = None

    def upsert_frame(self, turn, step, frame):
        key = frame_key(step, frame["frameId"])
        kind = frame["kind"]
        item = dict(item_id=key)
        if kind in ("text", "thinking"):
            text = frame["text"]
            item.update(type="reasoning" if kind == "thinking" else "user_message" if frame.get("role") == "user" else "assistant_message", text=text)
            self.lengths[(turn, key)] = units(text)
            self.raw_text[(turn, key)] = text[:MAX_TEXT]
            if len(text) > MAX_TEXT:
                self.clipped.add((turn, key))
            else:
                self.clipped.discard((turn, key))
            if frame.get("role") == "user":
                prompt = self.model.items.get((turn, "prompt"))
                if prompt and prompt.get("text") == plain(text):
                    self.model.items.pop((turn, "prompt"), None)
        elif kind == "tool":
            item.update(type="tool_call", name=frame.get("name", ""), stage=frame.get("state", ""))
            for source, target in (("input", "input"), ("inputText", "input_text"), ("output", "output"), ("error", "error")):
                if source in frame:
                    item[target] = frame[source]
        elif kind == "notice":
            item.update(type="notification", title=frame.get("message", ""), body=plain(frame.get("detail", "")))
        else:
            raise ProtocolError(t("不支持的 transcript 正文类型"))
        self.model.put(turn, item)
        self.lengths = {k: v for k, v in self.lengths.items() if k in self.model.items}
        self.clipped.intersection_update(self.model.items)
        self.raw_text = {k: v for k, v in self.raw_text.items() if k in self.model.items}

    def upsert_turn(self, turn):
        already_present = any(k[0] == turn["turnId"] and k[1] != "prompt" and v.get("type") == "user_message" and v.get("text") == plain(turn.get("prompt", "")) for k, v in self.model.items.items())
        if turn.get("prompt") and not already_present:
            self.model.put(turn["turnId"], dict(item_id="prompt", type="user_message", text=turn["prompt"]))
        self.model.running_state(turn.get("state") == "running")

    def interaction(self, value):
        iid = value["interactionId"]
        if value.get("state") != "pending":
            self.model.interactions.pop(iid, None)
        elif iid not in self.model.interactions:
            # Flat interaction frames carry the authoritative actionable request.
            # An opaque transcript request is displayed but cannot bypass expiry checks.
            self.model.apply(dict(type="interaction", session_id=self.model.session_id,
                                  agent_id=self.model.agent_id, interaction_id=iid,
                                  status="pending", kind=value["interactionKind"],
                                  request=value.get("request") or {}))

    def reset(self, snapshot, has_more=False):
        self.model.items.clear()
        # A reset replaces the authoritative live baseline. Any interaction
        # absent from its snapshot is stale and must not remain actionable.
        self.model.interactions.clear()
        self.lengths.clear()
        self.clipped.clear()
        self.raw_text.clear()
        self.model.has_more = has_more or bool(snapshot.get("hasMoreOlder"))
        self.model.running = False
        self.model.activity_known = False
        self.model.busy = None
        self.model.phase = None
        self.model.compacting = False
        self.model.activity_revision += 1
        for item in snapshot["items"]:
            if item.get("kind") == "turn":
                self.upsert_turn(item)
                for step in item.get("steps", []):
                    for frame in step.get("frames", []):
                        self.upsert_frame(item["turnId"], step["stepId"], frame)
            elif item.get("kind") == "marker":
                self.marker(item)
        for value in snapshot.get("interactions", []):
            self.interaction(value)
        self.apply_meta(snapshot.get("meta", {}))
        self.model.synced = True

    def apply_meta(self, meta):
        phase = ((meta or {}).get("agent") or {}).get("phase") or {}
        kind = phase.get("kind")
        if kind in ("idle", "ended", "interrupted"):
            self.model.running_state(False)
        elif kind in ("running", "tool_call", "retrying", "awaiting_approval"):
            self.model.running_state(True, "working")

    def marker(self, item):
        self.model.put(item["markerId"], dict(item_id="marker", type="notification", title=item.get("marker", t("系统事件")), body=plain(item.get("payload", ""))))

    def append(self, op):
        target = op["target"]
        if target["type"] == "task":
            return  # Background task tails are outside this client's main transcript.
        key = (target["turnId"], frame_key(target["stepId"], target["frameId"]))
        item = self.model.items.get(key)
        if item is None:
            if self.model.has_more:
                return
            raise ResyncRequired()
        offset, chunk = op["offset"], op["text"]
        length = self.lengths.get(key, 0)
        if not isinstance(offset, int) or offset < 0 or offset > length:
            raise ResyncRequired()
        raw = chunk.encode("utf-16-le")
        current = self.raw_text.get(key, "").encode("utf-16-le")
        if key not in self.clipped:
            local_part = current[2 * offset:2 * offset + len(raw)]
            if local_part == raw:
                return  # Duplicate, including an append contained in an existing snapshot.
            overlap = 2 * (length - offset)
            if current[2 * offset:] != raw[:overlap]:
                raise ResyncRequired()
            joined = (current[:2 * offset] + raw).decode("utf-16-le")
            item["text"] = plain(joined)
            self.raw_text[key] = joined[:MAX_TEXT]
            if len(joined) > MAX_TEXT:
                self.clipped.add(key)
        self.lengths[key] = max(length, offset + len(raw) // 2)
        self.model.running_state(True, "thinking" if item.get("type") == "reasoning" else "working")

    def apply(self, frame):
        payload = frame.get("payload", {})
        if payload.get("agent_id") != "main":
            return False
        self.model.agent_id = "main"
        seq = payload.get("seq")
        kind = frame["type"]
        if kind == "transcript.reset":
            self.reset(payload["snapshot"], payload.get("has_more_older", False))
        elif kind == "transcript.ops":
            if not self.model.synced:
                raise ResyncRequired()
            if seq is not None and self.seq is not None and seq <= self.seq:
                return False
            for op in payload["ops"]:
                name = op["op"]
                if name == "reset":
                    self.reset(op["snapshot"])
                elif name == "turn.upsert":
                    self.upsert_turn(op["turn"])
                elif name == "frame.upsert":
                    self.upsert_frame(op["turnId"], op["stepId"], op["frame"])
                    if self.model.running:
                        self.model.phase = "thinking" if op["frame"]["kind"] == "thinking" else "working"
                elif name == "append":
                    self.append(op)
                elif name == "items.remove":
                    removed = set(op["ids"])
                    self.model.removed_turns.update(removed)
                    self.model.items = type(self.model.items)((k, v) for k, v in self.model.items.items() if k[0] not in removed)
                    self.lengths = {k: v for k, v in self.lengths.items() if k in self.model.items}
                    self.clipped.intersection_update(self.model.items)
                    self.raw_text = {k: v for k, v in self.raw_text.items() if k in self.model.items}
                    # A removed turn can own an approval. Wait for authoritative replay.
                    if self.model.interactions:
                        raise ResyncRequired()
                elif name == "interaction.upsert":
                    self.interaction(op["interaction"])
                elif name == "marker.upsert":
                    self.marker(op["item"])
                elif name == "meta.merge":
                    self.apply_meta(op["meta"])
                elif name not in ("step.upsert", "taskref.upsert", "task.upsert", "attachment.upsert", "todo.upsert", "prompt.upsert"):
                    raise ProtocolError(t("不支持的 transcript 更新类型"))
        else:
            raise ProtocolError(t("不支持的 transcript 消息类型"))
        self.seq = seq
        return True
