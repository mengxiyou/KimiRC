use crate::api::{id, string, Error, Result};
use crate::text::clean;
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet, VecDeque};

const LIVE_ITEMS: usize = 96;
const LIVE_TEXT: usize = 8192;
const HISTORY_BUDGET: usize = 4 * 1024 * 1024;
pub type Key = (String, String);
#[derive(Clone, PartialEq)]
pub struct Entry {
    pub key: Key,
    pub kind: String,
    pub title: String,
    pub body: String,
    pub clipped: bool,
}
impl Entry {
    pub fn simple(&self) -> bool {
        matches!(self.kind.as_str(), "user_message" | "assistant_message")
    }
}
#[derive(Clone, Copy, PartialEq)]
pub enum Dialect {
    Transcript,
    Conversation,
}
#[derive(Clone, Default)]
pub struct Snapshot {
    pub rows: Vec<Entry>,
    pub synced: bool,
    pub state: &'static str,
    pub pending: Vec<Value>,
    pub more: bool,
    pub history_failed: bool,
    pub page_number: u64,
    pub detail: Option<(Key, bool)>,
}
fn invalid() -> Error {
    Error::new("会话帧格式不兼容")
}
fn arr<'a>(v: &'a Value, k: &str) -> Result<&'a Vec<Value>> {
    v[k].as_array().ok_or_else(invalid)
}
fn required<'a>(v: &'a Value, k: &str) -> Result<&'a str> {
    v[k].as_str()
        .filter(|s| !s.is_empty() && s.len() <= 2048 && !s.chars().any(crate::text::path_control))
        .ok_or_else(invalid)
}
fn repr(v: &Value) -> String {
    if v.is_null() {
        String::new()
    } else if let Some(s) = v.as_str() {
        s.into()
    } else {
        v.to_string()
    }
}
fn frame_key(step: &str, frame: &str) -> String {
    json!([step, frame]).to_string()
}
fn fields(v: &Value, keys: &[&str]) -> String {
    keys.iter()
        .map(|k| repr(&v[*k]))
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join("\n")
}
fn projected(tid: &str, iid: &str, kind: &str, v: &Value, full: bool) -> Option<Entry> {
    let (title, text) = match kind {
        "user_message" => ("你".into(), repr(&v["text"])),
        "assistant_message" => ("Kimi".into(), repr(&v["text"])),
        "reasoning" => ("思考".into(), repr(&v["text"])),
        "tool_call" => (
            format!("工具 · {}", string(v, "name")),
            fields(
                v,
                &[
                    "stage",
                    "state",
                    "input",
                    "inputText",
                    "input_text",
                    "output",
                    "error",
                ],
            ),
        ),
        _ => return None,
    };
    let clipped = !full && text.chars().count() > LIVE_TEXT;
    let body = clean(&text, if full { HISTORY_BUDGET } else { LIVE_TEXT });
    Some(Entry {
        key: (tid.into(), iid.into()),
        kind: kind.into(),
        title,
        body,
        clipped,
    })
}
fn transcript_kind(v: &Value) -> Result<&'static str> {
    match string(v, "kind") {
        "text" => Ok(if v["role"] == "user" {
            "user_message"
        } else {
            "assistant_message"
        }),
        "thinking" => Ok("reasoning"),
        "tool" => Ok("tool_call"),
        "notice" => Ok("notification"),
        _ => Err(invalid()),
    }
}
fn insert(rows: &mut Vec<Entry>, row: Entry) {
    if let Some(existing) = rows.iter_mut().find(|e| e.key == row.key) {
        *existing = row;
    } else {
        rows.push(row);
    }
}
pub struct History {
    pub rows: Vec<Entry>,
    pub cursor: Option<Value>,
    pub more: bool,
}
pub fn history_page(v: &Value, dialect: Dialect) -> Result<History> {
    let more = v["has_more"].as_bool().ok_or_else(invalid)?;
    let mut rows = Vec::new();
    let mut cursor = None;
    match dialect {
        Dialect::Conversation => {
            let mut turns: Vec<_> = arr(v, "turns")?.iter().collect();
            turns.sort_by_key(|t| t["ordinal"].as_u64());
            for t in turns {
                let ordinal = t["ordinal"].as_u64().ok_or_else(invalid)?;
                cursor.get_or_insert(json!(ordinal));
                if t["kind"] == "system" {
                    continue;
                }
                let tid = t["turn_id"]
                    .as_str()
                    .map(String::from)
                    .unwrap_or_else(|| format!("ordinal:{ordinal}"));
                for (i, item) in arr(t, "items")?.iter().enumerate() {
                    let key = item["item_id"]
                        .as_str()
                        .map(String::from)
                        .unwrap_or_else(|| i.to_string());
                    if let Some(row) = projected(&tid, &key, string(item, "type"), item, true) {
                        rows.push(row);
                    }
                }
            }
        }
        Dialect::Transcript => {
            if v["agent_id"] != "main" {
                return Err(invalid());
            }
            for t in arr(v, "items")? {
                if t["kind"] != "turn" {
                    continue;
                }
                let tid = required(t, "turnId")?;
                id(tid)?;
                cursor.get_or_insert(json!(tid));
                let mut frames = Vec::new();
                for (si, step) in t["steps"].as_array().into_iter().flatten().enumerate() {
                    for (fi, frame) in step["frames"].as_array().into_iter().flatten().enumerate() {
                        if frame["role"]
                            .as_str()
                            .is_some_and(|r| !["user", "assistant"].contains(&r))
                        {
                            continue;
                        }
                        let key = frame_key(
                            step["stepId"].as_str().unwrap_or(&si.to_string()),
                            frame["frameId"].as_str().unwrap_or(&fi.to_string()),
                        );
                        if let Ok(kind) = transcript_kind(frame) {
                            if let Some(row) = projected(tid, &key, kind, frame, true) {
                                frames.push(row);
                            }
                        }
                    }
                }
                let prompt = string(t, "prompt");
                if !prompt.is_empty()
                    && !frames
                        .iter()
                        .any(|r| r.kind == "user_message" && r.body == prompt)
                {
                    rows.push(
                        projected(tid, "prompt", "user_message", &json!({"text":prompt}), true)
                            .unwrap(),
                    );
                }
                rows.extend(frames);
            }
        }
    }
    if more && cursor.is_none()
        || rows.len() > 2048
        || rows.iter().map(|r| r.body.len()).sum::<usize>() > HISTORY_BUDGET
    {
        return Err(Error::new("历史分页格式不兼容"));
    }
    Ok(History { rows, cursor, more })
}

#[derive(Default)]
pub struct Timeline {
    history: Vec<Entry>,
    complete: VecDeque<Entry>,
    pub page_number: u64,
    pub detail: Option<(Key, bool)>,
    baseline: HashMap<Key, Option<String>>,
    pub cursor: Option<Value>,
    pub more: bool,
    pub ready: bool,
    pub failed: bool,
}
impl Timeline {
    pub fn page(&mut self, page: History, checkpoint: &HashMap<Key, String>) -> Result<()> {
        if self.ready && self.cursor.is_some() && page.more && page.cursor == self.cursor {
            return Err(Error::new("历史分页游标未前进"));
        }
        let mut merged = page.rows;
        for e in &self.history {
            insert(&mut merged, e.clone());
        }
        self.replace_history(merged)
            .inspect_err(|_| self.more = false)?;
        for e in &self.history {
            self.baseline
                .entry(e.key.clone())
                .or_insert_with(|| checkpoint.get(&e.key).cloned());
        }
        self.cursor = page.cursor;
        self.more = page.more;
        self.ready = true;
        self.failed = false;
        Ok(())
    }
    pub fn refresh_latest(
        &mut self,
        page: History,
        checkpoint: &HashMap<Key, String>,
    ) -> Result<()> {
        let mut merged = self.history.clone();
        let mut refreshed = Vec::new();
        // Insert missing items before their next known neighbour in the server's order.
        let mut next = merged.len();
        for row in page.rows.into_iter().rev() {
            let existing = merged.iter().position(|e| e.key == row.key);
            if let Some(index) = existing {
                next = index;
            }
            let shorter_prefix =
                |text: &str| text.len() > row.body.len() && text.starts_with(&row.body);
            if checkpoint.get(&row.key).is_some_and(|s| shorter_prefix(s))
                || existing.is_some_and(|i| shorter_prefix(&merged[i].body))
            {
                continue;
            }
            refreshed.push(row.key.clone());
            if let Some(index) = existing {
                merged[index] = row;
            } else {
                merged.insert(next, row);
            }
        }
        self.replace_history(merged)?;
        for key in refreshed {
            let seen = checkpoint.get(&key).cloned();
            self.baseline.insert(key, seen);
        }
        Ok(())
    }
    fn replace_history(&mut self, rows: Vec<Entry>) -> Result<()> {
        if rows.len() > 2048
            || rows.iter().map(|e| e.body.len()).sum::<usize>() > HISTORY_BUDGET - 192_000
        {
            return Err(Error::new("已到历史显示上限，请在电脑端查看更早内容"));
        }
        self.history = rows;
        self.complete.retain(|r| {
            !self
                .history
                .iter()
                .any(|e| e.key == r.key && e.body.len() >= r.body.len())
        });
        while self
            .history
            .iter()
            .chain(self.complete.iter())
            .map(|r| r.body.len())
            .sum::<usize>()
            > HISTORY_BUDGET
        {
            self.complete.pop_front();
        }
        Ok(())
    }
    pub fn hydrate(&mut self, entry: Entry) -> bool {
        self.complete.retain(|r| r.key != entry.key);
        let remaining =
            HISTORY_BUDGET.saturating_sub(self.history.iter().map(|r| r.body.len()).sum::<usize>());
        if entry.body.len() > remaining {
            return false;
        }
        self.complete.push_back(entry);
        while self.complete.len() > 8
            || self.complete.iter().map(|r| r.body.len()).sum::<usize>() > remaining
        {
            self.complete.pop_front();
        }
        true
    }
    pub fn merged(&self, live: &Conversation) -> Vec<Entry> {
        let mut out = self.history.clone();
        out.retain(|e| !live.removed_turns.contains(&e.key.0) && !live.removed.contains(&e.key));
        for e in &live.rows {
            if e.clipped {
                if let Some(full) = self.complete.iter().find(|r| r.key == e.key) {
                    if !out
                        .iter()
                        .any(|row| row.key == e.key && row.body.len() >= full.body.len())
                    {
                        insert(&mut out, full.clone());
                    }
                    continue;
                }
            }
            let present = out.iter().any(|h| h.key == e.key);
            if !present
                || (!e.clipped
                    && self.baseline.get(&e.key).and_then(Option::as_ref) != Some(&e.body))
            {
                insert(&mut out, e.clone());
            }
        }
        let mut turn_order = HashMap::new();
        for e in &self.history {
            let n = turn_order.len();
            turn_order.entry(e.key.0.as_str()).or_insert((n, true));
        }
        // Live-only turns precede the next shared turn, including a newly fetched tail.
        let mut next = turn_order.len();
        for e in live.rows.iter().rev() {
            let position = turn_order.entry(e.key.0.as_str()).or_insert((next, false));
            if position.1 {
                next = position.0;
            }
        }
        out.sort_by_key(|e| turn_order[e.key.0.as_str()]);
        out
    }
}
#[derive(Default)]
pub struct Conversation {
    pub sid: String,
    pub rows: Vec<Entry>,
    raw: HashMap<Key, Value>,
    lengths: HashMap<Key, usize>,
    seq: Option<u64>,
    pub pending: Vec<Value>,
    pub synced: bool,
    pub running: bool,
    known: bool,
    thinking: bool,
    compacting: bool,
    busy: Option<bool>,
    pub revision: u64,
    systems: VecDeque<String>,
    removed_turns: HashSet<String>,
    removed: HashSet<Key>,
    pub cut: bool,
}
impl Conversation {
    pub fn new(sid: &str) -> Self {
        Self {
            sid: sid.into(),
            ..Self::default()
        }
    }
    pub fn checkpoint(&self) -> HashMap<Key, String> {
        self.rows
            .iter()
            .map(|e| (e.key.clone(), e.body.clone()))
            .collect()
    }
    pub fn offline(&mut self) {
        self.synced = false;
        self.pending.clear();
        self.running = false;
        self.known = false;
        self.thinking = false;
        self.compacting = false;
        self.busy = None;
        self.revision += 1;
    }
    fn activity(&mut self, running: bool, thinking: bool) {
        self.running = running;
        self.thinking = running && thinking;
        self.known = true;
        self.busy = None;
        self.revision += 1;
    }
    pub fn needs_status(&self) -> bool {
        self.running || self.busy != Some(false)
    }
    pub fn working(&self) -> bool {
        self.running || self.busy == Some(true) || self.compacting
    }
    pub fn status(&mut self, busy: bool) {
        self.busy = Some(busy);
        self.known = true;
        if !busy {
            self.running = false;
            self.thinking = false;
            self.compacting = false;
        }
    }
    pub fn snapshot(&self, timeline: &Timeline) -> Snapshot {
        let state = if !self.synced {
            "未同步"
        } else if !self.pending.is_empty() {
            "待确认"
        } else if self.thinking && self.running {
            "思考中"
        } else if self.working() {
            "工作中"
        } else if self.known {
            "已停止"
        } else {
            "状态未知"
        };
        Snapshot {
            state,
            synced: self.synced,
            pending: self.pending.clone(),
            rows: timeline.merged(self),
            more: !timeline.ready || timeline.more,
            history_failed: timeline.failed,
            page_number: timeline.page_number,
            detail: timeline.detail.clone(),
        }
    }
    fn clear(&mut self) {
        self.offline();
        self.rows.clear();
        self.raw.clear();
        self.lengths.clear();
        self.systems.clear();
        self.cut = false;
        self.seq = None;
    }
    fn put(&mut self, tid: &str, iid: &str, kind: &str, v: &Value) {
        let Some(row) = projected(tid, iid, kind, v, false) else {
            return;
        };
        let key = row.key.clone();
        let mut raw = json!({"type":kind});
        for k in [
            "text",
            "output",
            "input",
            "input_text",
            "inputText",
            "name",
            "stage",
            "state",
            "error",
        ] {
            if !v[k].is_null() {
                // Preserve UTF-16 offsets in the wire text even when display controls are removed.
                raw[k] = json!(repr(&v[k]).chars().take(LIVE_TEXT).collect::<String>());
            }
        }
        self.raw.insert(key.clone(), raw);
        if v["text"].is_string() {
            self.lengths
                .insert(key.clone(), string(v, "text").encode_utf16().count());
        }
        self.removed.remove(&key);
        self.removed_turns.remove(tid);
        insert(&mut self.rows, row);
        if self.rows.len() > LIVE_ITEMS {
            let first = self.rows.remove(0);
            self.raw.remove(&first.key);
            self.lengths.remove(&first.key);
            self.cut = true;
        }
    }
    fn pending(&mut self, iid: &str, status: &str, kind: &str, request: &Value) -> Result<()> {
        self.pending.retain(|p| p["interaction_id"] != iid);
        if status == "pending" {
            if self.pending.len() >= 16 || request.to_string().len() > 32000 {
                return Err(Error::new("待处理交互过大，请在电脑端查看"));
            }
            self.pending
                .push(json!({"interaction_id":iid,"kind":kind,"request":request}));
        }
        Ok(())
    }
    fn remove_turn(&mut self, tid: &str) -> Result<()> {
        if tid.len() > 2048 || self.removed_turns.len() >= 2048 && !self.removed_turns.contains(tid)
        {
            return Err(invalid());
        }
        self.rows.retain(|e| e.key.0 != tid);
        self.raw.retain(|k, _| k.0 != tid);
        self.lengths.retain(|k, _| k.0 != tid);
        self.removed_turns.insert(tid.into());
        Ok(())
    }
    fn meta(&mut self, v: &Value) {
        match string(&v["agent"]["phase"], "kind") {
            "idle" | "ended" | "interrupted" => self.activity(false, false),
            "running" | "tool_call" | "retrying" | "awaiting_approval" => {
                self.activity(true, false)
            }
            _ => {}
        }
    }
    fn turn(&mut self, t: &Value) -> Result<()> {
        let tid = required(t, "turnId")?;
        let prompt = string(t, "prompt");
        if !prompt.is_empty()
            && !self
                .rows
                .iter()
                .any(|e| e.key.0 == tid && e.kind == "user_message" && e.body == prompt)
        {
            self.put(tid, "prompt", "user_message", &json!({"text":prompt}));
        }
        self.activity(t["state"] == "running", false);
        Ok(())
    }
    fn frame(&mut self, tid: &str, step: &str, v: &Value) -> Result<()> {
        let kind = transcript_kind(v)?;
        let key = frame_key(step, required(v, "frameId")?);
        if kind == "user_message" {
            if let Some(pos) = self
                .rows
                .iter()
                .position(|e| e.key.0 == tid && e.key.1 == "prompt" && e.body == string(v, "text"))
            {
                let old = self.rows.remove(pos);
                self.raw.remove(&old.key);
                self.lengths.remove(&old.key);
            }
        }
        self.put(tid, &key, kind, v);
        Ok(())
    }
    pub fn reset(&mut self, snapshot: &Value) -> Result<()> {
        self.clear();
        self.cut = snapshot["hasMoreOlder"].as_bool().unwrap_or(false);
        for t in arr(snapshot, "items")? {
            if t["kind"] == "turn" {
                self.turn(t)?;
                for s in t["steps"].as_array().into_iter().flatten() {
                    for f in s["frames"].as_array().into_iter().flatten() {
                        self.frame(required(t, "turnId")?, required(s, "stepId")?, f)?;
                    }
                }
            }
        }
        for p in snapshot["interactions"].as_array().into_iter().flatten() {
            self.pending(
                required(p, "interactionId")?,
                string(p, "state"),
                string(p, "interactionKind"),
                &p["request"],
            )?;
        }
        self.meta(&snapshot["meta"]);
        self.synced = true;
        Ok(())
    }
    fn append(&mut self, op: &Value) -> Result<()> {
        let t = &op["target"];
        if t["type"] == "task" {
            return Ok(());
        }
        let key = (
            required(t, "turnId")?.to_owned(),
            frame_key(required(t, "stepId")?, required(t, "frameId")?),
        );
        let Some(row) = self.rows.iter_mut().find(|e| e.key == key) else {
            if self.cut {
                return Ok(());
            }
            return Err(invalid());
        };
        let length = *self.lengths.get(&key).unwrap_or(&0);
        let offset = op["offset"]
            .as_u64()
            .and_then(|x| usize::try_from(x).ok())
            .ok_or_else(invalid)?;
        if offset > length {
            return Err(invalid());
        }
        let delta: Vec<u16> = op["text"]
            .as_str()
            .ok_or_else(invalid)?
            .encode_utf16()
            .collect();
        if !row.clipped {
            let mut current: Vec<u16> = self
                .raw
                .get(&key)
                .and_then(|v| v["text"].as_str())
                .unwrap_or("")
                .encode_utf16()
                .collect();
            if offset > current.len() {
                return Err(invalid());
            }
            let overlap = (current.len() - offset).min(delta.len());
            if current[offset..offset + overlap] != delta[..overlap] {
                return Err(invalid());
            }
            if overlap == delta.len() {
                return Ok(());
            }
            current.extend_from_slice(&delta[overlap..]);
            let next = String::from_utf16(&current).map_err(|_| invalid())?;
            row.clipped = next.chars().count() > LIVE_TEXT;
            row.body = clean(&next, LIVE_TEXT);
            if let Some(v) = self.raw.get_mut(&key) {
                v["text"] = json!(next.chars().take(LIVE_TEXT).collect::<String>());
            }
        }
        self.lengths.insert(key, length.max(offset + delta.len()));
        let thinking = row.kind == "reasoning";
        self.activity(true, thinking);
        Ok(())
    }
    pub fn apply(&mut self, f: &Value) -> Result<bool> {
        if f["session_id"] != self.sid || f["agent_id"].as_str().is_some_and(|s| s != "main") {
            return Ok(false);
        }
        let kind = required(f, "type")?;
        let p = &f["payload"];
        if kind.starts_with("transcript.") {
            if p["agent_id"] != "main" {
                return Ok(false);
            }
            match kind {
                "transcript.reset" => {
                    self.reset(&p["snapshot"])?;
                    self.cut |= p["has_more_older"] == true;
                }
                "transcript.ops" => {
                    if !self.synced {
                        return Err(invalid());
                    }
                    if let (Some(old), Some(new)) = (self.seq, p["seq"].as_u64()) {
                        if new <= old {
                            return Ok(false);
                        }
                    }
                    for op in arr(p, "ops")? {
                        match required(op, "op")? {
                            "reset" => self.reset(&op["snapshot"])?,
                            "turn.upsert" => self.turn(&op["turn"])?,
                            "frame.upsert" => {
                                self.frame(
                                    required(op, "turnId")?,
                                    required(op, "stepId")?,
                                    &op["frame"],
                                )?;
                                if self.running {
                                    self.thinking = op["frame"]["kind"] == "thinking";
                                    self.revision += 1;
                                }
                            }
                            "append" => self.append(op)?,
                            "items.remove" => {
                                for x in arr(op, "ids")? {
                                    self.remove_turn(x.as_str().ok_or_else(invalid)?)?;
                                }
                                if !self.pending.is_empty() {
                                    return Err(invalid());
                                }
                            }
                            "interaction.upsert" => {
                                let x = &op["interaction"];
                                let iid = required(x, "interactionId")?;
                                if x["state"] == "pending"
                                    && self.pending.iter().any(|p| p["interaction_id"] == iid)
                                {
                                    continue;
                                }
                                self.pending(
                                    iid,
                                    string(x, "state"),
                                    string(x, "interactionKind"),
                                    &x["request"],
                                )?;
                            }
                            "meta.merge" => self.meta(&op["meta"]),
                            "marker.upsert" | "step.upsert" | "taskref.upsert" | "task.upsert"
                            | "attachment.upsert" | "todo.upsert" | "prompt.upsert" => {}
                            _ => return Err(invalid()),
                        }
                    }
                }
                _ => return Err(invalid()),
            }
            self.seq = p["seq"].as_u64();
            return Ok(true);
        }
        let tid = string(f, "turn_id");
        let turn = &f["turn"];
        if kind == "turn.started" && turn["kind"] == "system" {
            self.systems.push_back(required(turn, "turn_id")?.into());
            if self.systems.len() > LIVE_ITEMS {
                self.systems.pop_front();
            }
            return Ok(false);
        }
        if self
            .systems
            .iter()
            .any(|s| s == tid || s == string(turn, "turn_id"))
        {
            return Ok(false);
        }
        match kind {
            "turns" => {
                self.clear();
                let mut turns: Vec<_> = arr(f, "turns")?.iter().collect();
                turns.sort_by_key(|t| t["ordinal"].as_u64());
                for t in turns {
                    let tid = required(t, "turn_id")?;
                    if t["kind"] == "system" {
                        self.systems.push_back(tid.into());
                        continue;
                    }
                    if matches!(string(t, "status"), "running" | "ended") {
                        self.activity(t["status"] == "running", false);
                    }
                    for i in t["items"].as_array().into_iter().flatten() {
                        self.put(tid, required(i, "item_id")?, string(i, "type"), i);
                    }
                }
                self.cut |= f["has_more"] == true;
                self.synced = true;
            }
            "item.started" | "item.ended" => {
                let i = &f["item"];
                self.put(
                    required(f, "turn_id")?,
                    required(i, "item_id")?,
                    string(i, "type"),
                    i,
                );
                if kind == "item.started" {
                    self.activity(true, i["type"] == "reasoning");
                } else if self.thinking {
                    self.thinking = false;
                    self.revision += 1;
                }
            }
            "item.delta" | "item.updated" => {
                let key = (
                    required(f, "turn_id")?.into(),
                    required(f, "item_id")?.into(),
                );
                let Some(mut i) = self.raw.get(&key).cloned() else {
                    return Ok(false);
                };
                if kind == "item.delta" {
                    let field = required(f, "field")?;
                    if !["text", "output", "input_text"].contains(&field) {
                        return Err(invalid());
                    }
                    i[field] = json!(format!(
                        "{}{}",
                        string(&i, field),
                        f["delta"].as_str().ok_or_else(invalid)?
                    ));
                    self.activity(true, i["type"] == "reasoning");
                } else {
                    for (k, v) in f["set"].as_object().ok_or_else(invalid)? {
                        i[k] = v.clone();
                    }
                }
                let clipped = self.rows.iter().any(|e| e.key == key && e.clipped);
                self.put(&key.0, &key.1, string(&i, "type"), &i);
                if clipped {
                    if let Some(e) = self.rows.iter_mut().find(|e| e.key == key) {
                        e.clipped = true;
                    }
                }
            }
            "turns.removed" => {
                for x in arr(f, "turn_ids")? {
                    self.remove_turn(x.as_str().ok_or_else(invalid)?)?;
                }
            }
            "item.removed" => {
                let key = (tid.into(), required(f, "item_id")?.into());
                self.rows.retain(|e| e.key != key);
                self.raw.remove(&key);
                self.lengths.remove(&key);
                if self.removed.len() >= 2048 && !self.removed.contains(&key) {
                    return Err(invalid());
                }
                self.removed.insert(key);
            }
            "interaction" => self.pending(
                required(f, "interaction_id")?,
                string(f, "status"),
                string(f, "kind"),
                &f["request"],
            )?,
            "agent" => {
                self.activity(f["status"] == "running", false);
                self.compacting = f["compacting"] == true;
            }
            "turn.started" => self.activity(true, false),
            "turn.ended" => self.activity(false, false),
            "turns.failed" => return Err(Error::new("服务端无法同步会话历史")),
            _ => return Ok(false),
        }
        Ok(true)
    }
}
