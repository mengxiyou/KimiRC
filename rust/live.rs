use crate::api::{id, string, Api, Error, Result, MAX_BODY};
use crate::conversation::{history_page, Conversation, Dialect, Key, Snapshot, Timeline};
use futures_util::{SinkExt, StreamExt};
use reqwest::cookie::CookieStore;
use serde_json::{json, Value};
use std::{
    sync::{Arc, Mutex},
    time::Duration,
};
use tokio::{
    sync::{watch, Notify},
    time::{timeout, Instant},
};
use tokio_tungstenite::{
    connect_async_with_config,
    tungstenite::{client::IntoClientRequest, protocol::WebSocketConfig, Message},
};

pub struct State {
    pub model: Conversation,
    timeline: Timeline,
    dialect: Option<Dialect>,
    connection: u64,
    submissions: u64,
}
impl State {
    pub fn timeline_detail_clear(&mut self) {
        self.timeline.detail = None;
    }
}
pub struct Live {
    pub state: Mutex<State>,
    pub more: Notify,
    pub detail: watch::Sender<Option<Key>>,
    tx: watch::Sender<Snapshot>,
}
impl Live {
    pub fn new(sid: &str) -> (Arc<Self>, watch::Receiver<Snapshot>) {
        let (tx, rx) = watch::channel(Snapshot::default());
        (
            Arc::new(Self {
                state: Mutex::new(State {
                    model: Conversation::new(sid),
                    timeline: Timeline::default(),
                    dialect: None,
                    connection: 0,
                    submissions: 0,
                }),
                more: Notify::new(),
                detail: watch::channel(None).0,
                tx,
            }),
            rx,
        )
    }
    pub fn publish(&self) {
        let s = self.state.lock().unwrap();
        self.tx.send_replace(s.model.snapshot(&s.timeline));
    }
    pub fn submitted(&self) {
        self.state.lock().unwrap().submissions += 1;
    }
    pub fn check(&self, sid: &str) -> Result<()> {
        let state = self.state.lock().unwrap();
        if !state.model.synced || state.model.sid != sid {
            return Err(Error::new("会话尚未同步，请等待连接恢复"));
        }
        Ok(())
    }
    pub fn check_approval(&self, sid: &str, shown: &Value, allow: bool) -> Result<()> {
        let state = self.state.lock().unwrap();
        if !state.model.synced || state.model.sid != sid {
            return Err(Error::new("会话尚未同步，请等待连接恢复"));
        }
        let item = state
            .model
            .pending
            .iter()
            .find(|p| *p == shown && p["kind"] == "approval")
            .ok_or_else(|| Error::new("审批已失效，请刷新"))?;
        let req = &item["request"];
        let expiry = time::OffsetDateTime::parse(
            string(req, "expires_at"),
            &time::format_description::well_known::Rfc3339,
        )
        .map_err(|_| Error::new("审批已过期，请刷新"))?;
        if expiry <= time::OffsetDateTime::now_utc() {
            return Err(Error::new("审批已过期，请刷新"));
        }
        if allow && req["tool_name"] == "ExitPlanMode" {
            return Err(Error::new("计划选项请在电脑端确认"));
        }
        Ok(())
    }
    pub fn demo(&self, text: &str) {
        let mut s = self.state.lock().unwrap();
        let sid = s.model.sid.clone();
        s.dialect = Some(Dialect::Conversation);
        s.timeline.ready = true;
        let turn = json!({"type":"turns","session_id":sid,"agent_id":"main","turns":[{"turn_id":"demo-turn","ordinal":1,"status":"ended","items":[
            {"item_id":"user","type":"user_message","text":text},
            {"item_id":"thinking","type":"reasoning","text":"检查小屏布局、键盘焦点和历史阅读。"},
            {"item_id":"reply","type":"assistant_message","text":"已改用原生界面。\n\n中文会自动换行，阅读与输入各占一屏。数字 456 在输入时就是普通文字。\n\n这是离线合成数据，没有连接账号或执行命令。"}]}]});
        let _ = s.model.apply(&turn);
        drop(s);
        self.publish()
    }
}
fn history_tail(dialect: Dialect, cursor: Option<&Value>, size: u8) -> Result<String> {
    match dialect {
        Dialect::Transcript => Ok(format!(
            "/transcript?agent_id=main&page_size={size}{}",
            match cursor {
                None => String::new(),
                Some(v) => format!(
                    "&before_turn={}",
                    id(v.as_str().ok_or_else(|| Error::new("历史游标无效"))?)?
                ),
            }
        )),
        Dialect::Conversation => Ok(format!(
            "/agents/main/turns?page_size={size}{}",
            match cursor {
                None => String::new(),
                Some(v) => format!(
                    "&before_ordinal={}",
                    v.as_u64().ok_or_else(|| Error::new("历史游标无效"))?
                ),
            }
        )),
    }
}
async fn read_page(api: &Api, d: &str, s: &str, live: &Live) -> Result<usize> {
    let (dialect, cursor, checkpoint, conn) = {
        let a = live.state.lock().unwrap();
        let Some(dialect) = a.dialect else {
            return Ok(0);
        };
        if a.timeline.ready && !a.timeline.more {
            return Ok(0);
        }
        (
            dialect,
            a.timeline.cursor.clone(),
            a.model.checkpoint(),
            a.connection,
        )
    };
    let v = api
        .request(
            &Api::sid(d, s, &history_tail(dialect, cursor.as_ref(), 2)?)?,
            None,
            true,
        )
        .await?;
    let page = history_page(&v, dialect)?;
    let mut a = live.state.lock().unwrap();
    if a.connection == conn && a.timeline.cursor == cursor {
        a.timeline.page(page, &checkpoint)?;
    }
    Ok(a.timeline
        .merged(&a.model)
        .iter()
        .filter(|e| e.simple())
        .count())
}
async fn history_loop(api: &Api, d: &str, s: &str, live: &Live) {
    loop {
        live.more.notified().await;
        for _ in 0..8 {
            let result = read_page(api, d, s, live).await;
            let go = {
                let mut a = live.state.lock().unwrap();
                a.timeline.page_number += 1;
                if result.is_err() {
                    a.timeline.failed = true;
                }
                result.is_ok_and(|n| n < 4) && a.timeline.more
            };
            live.publish();
            if !go {
                break;
            }
        }
    }
}
async fn full_entry(api: &Api, d: &str, s: &str, live: &Live, key: &Key) -> Result<bool> {
    let (dialect, conn) = {
        let a = live.state.lock().unwrap();
        if !a.model.synced {
            return Ok(false);
        }
        (a.dialect.ok_or_else(transport)?, a.connection)
    };
    let mut cursor = None;
    for _ in 0..8 {
        let path = Api::sid(d, s, &history_tail(dialect, cursor.as_ref(), 1)?)?;
        let raw = api.request(&path, None, true).await?;
        let page = history_page(&raw, dialect)?;
        if let Some(entry) = page.rows.into_iter().find(|r| &r.key == key) {
            let mut a = live.state.lock().unwrap();
            return Ok(a.connection == conn && a.model.synced && a.timeline.hydrate(entry));
        }
        if !page.more || page.cursor == cursor {
            break;
        }
        cursor = page.cursor;
    }
    Ok(false)
}
async fn details_loop(api: &Api, d: &str, s: &str, live: &Live) {
    let mut requests = live.detail.subscribe();
    while requests.changed().await.is_ok() {
        let Some(key) = requests.borrow_and_update().clone() else {
            continue;
        };
        let found = full_entry(api, d, s, live, &key).await.unwrap_or(false);
        live.state.lock().unwrap().timeline.detail = Some((key, found));
        live.publish();
    }
}
async fn read_busy(api: &Api, d: &str, s: &str, use_summary: &mut bool) -> Result<bool> {
    if !*use_summary {
        match api.request(&Api::sid(d, s, "/status")?, None, true).await {
            Ok(v) if v["busy"].is_boolean() => return Ok(v["busy"] == true),
            Ok(_) => {}
            Err(e) if matches!(e.code, 404 | 40401) => {}
            Err(e) => return Err(e),
        }
    }
    let v = api.request(&Api::sid(d, s, "")?, None, true).await?;
    let busy = match (v["id"] == s, string(&v, "activity")) {
        (true, "turn" | "background") => true,
        (true, "idle") => false,
        _ => return Err(Error::new("会话运行状态格式不兼容")),
    };
    *use_summary = true;
    Ok(busy)
}
async fn refresh_latest(api: &Api, d: &str, s: &str, live: &Live) -> Result<()> {
    let (connection, dialect, checkpoint) = {
        let a = live.state.lock().unwrap();
        if !a.model.synced {
            return Err(transport());
        }
        (
            a.connection,
            a.dialect.ok_or_else(transport)?,
            a.model.checkpoint(),
        )
    };
    let path = Api::sid(d, s, &history_tail(dialect, None, 2)?)?;
    let response = api.request(&path, None, true).await?;
    let page = history_page(&response, dialect)?;
    let mut a = live.state.lock().unwrap();
    if a.connection != connection || !a.model.synced {
        return Err(transport());
    }
    a.timeline.refresh_latest(page, &checkpoint)
}
async fn status_loop(api: &Api, d: &str, s: &str, live: &Live) {
    let mut clock = tokio::time::interval(Duration::from_secs(3));
    clock.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
    let mut use_summary = false;
    let mut checked = None;
    let mut last_seen = None;
    let mut submissions = 0;
    let mut tail_checks = 0u8;
    let mut retry_delay = Duration::ZERO;
    let mut next_tail = Instant::now();
    let mut was_working = false;
    loop {
        clock.tick().await;
        let (stamp, working) = {
            let a = live.state.lock().unwrap();
            if !a.model.synced || a.dialect.is_none() {
                continue;
            }
            if submissions != a.submissions {
                submissions = a.submissions;
                // The completed turn may be persisted just after the first idle reading.
                tail_checks = 2;
                retry_delay = Duration::ZERO;
                next_tail = Instant::now();
            }
            let stamp = (a.connection, a.model.revision, submissions);
            if tail_checks == 0 && !was_working && checked == Some(stamp) && !a.model.needs_status()
            {
                continue;
            }
            (stamp, a.model.working())
        };
        let quiet = last_seen == Some(stamp);
        last_seen = Some(stamp);
        let busy = read_busy(api, d, s, &mut use_summary).await.ok();
        {
            let mut a = live.state.lock().unwrap();
            if !a.model.synced || (a.connection, a.model.revision, a.submissions) != stamp {
                was_working |= working;
                continue;
            }
            if let Some(busy) = busy {
                a.model.status(busy);
                checked = Some(stamp);
            }
        }
        let active = busy.unwrap_or(working);
        if was_working && !active {
            tail_checks = tail_checks.max(2);
        }
        let check_tail = (working || was_working || tail_checks > 0) && (!active || quiet);
        was_working = active;
        if check_tail && Instant::now() >= next_tail {
            if refresh_latest(api, d, s, live).await.is_ok() {
                retry_delay = Duration::ZERO;
                if !active {
                    tail_checks = tail_checks.saturating_sub(1);
                }
            } else {
                retry_delay =
                    (retry_delay * 2).clamp(Duration::from_secs(3), Duration::from_secs(30));
                next_tail = Instant::now() + retry_delay;
            }
        }
        live.publish();
    }
}
pub async fn run(api: Api, d: String, s: String, live: Arc<Live>, created: bool) -> Result<()> {
    tokio::select! {
        result = connections(&api, &d, &s, &live, created) => result,
        _ = history_loop(&api, &d, &s, &live) => Ok(()),
        _ = details_loop(&api, &d, &s, &live) => Ok(()),
        _ = status_loop(&api, &d, &s, &live) => Ok(()),
    }
}
fn transport() -> Error {
    Error::status("网络断开，正在重连…", -1)
}
async fn connections(api: &Api, d: &str, s: &str, live: &Live, created: bool) -> Result<()> {
    let start = Instant::now();
    let mut delay = 1;
    let mut auth_failures = 0;
    loop {
        {
            let mut a = live.state.lock().unwrap();
            a.model.offline();
            a.dialect = None;
            a.connection += 1;
        }
        live.publish();
        let r = connection(api, d, s, live).await;
        {
            let mut a = live.state.lock().unwrap();
            if a.model.synced {
                delay = 1;
                auth_failures = 0;
            }
            a.model.offline();
        }
        live.publish();
        match r {
            Err(e) if matches!(e.code, 401 | 403) => {
                auth_failures += 1;
                if auth_failures >= 2 {
                    return Err(e);
                }
                api.exchange().await?;
            }
            Err(e) if e.code != -1 && !(created && start.elapsed() < Duration::from_secs(15)) => {
                return Err(e)
            }
            _ => {}
        }
        tokio::time::sleep(if created && start.elapsed() < Duration::from_secs(15) {
            Duration::from_millis(500)
        } else {
            Duration::from_secs(delay)
        })
        .await;
        delay = (delay * 2).min(30);
    }
}
async fn connection(api: &Api, d: &str, s: &str, live: &Live) -> Result<()> {
    let mut url = api
        .relay
        .join(&Api::device(d, "/ws")?)
        .map_err(|_| transport())?;
    url.query_pairs_mut()
        .append_pair("client_id", &api.client_id);
    let cookie = api
        .jar
        .cookies(&url)
        .ok_or_else(|| Error::status("远端会话认证失败，请重新登录", 401))?;
    url.set_scheme(if url.scheme() == "https" { "wss" } else { "ws" })
        .map_err(|_| transport())?;
    let mut req = url
        .as_str()
        .into_client_request()
        .map_err(|_| transport())?;
    req.headers_mut().insert("Cookie", cookie);
    let config = WebSocketConfig::default()
        .max_message_size(Some(MAX_BODY))
        .max_frame_size(Some(MAX_BODY));
    let (mut ws, _) = timeout(
        Duration::from_secs(10),
        connect_async_with_config(req, Some(config), false),
    )
    .await
    .map_err(|_| transport())?
    .map_err(|e| {
        if let tokio_tungstenite::tungstenite::Error::Http(r) = e {
            Error::status("远端会话连接失败", i64::from(r.status().as_u16()))
        } else {
            transport()
        }
    })?;
    let start = Instant::now();
    let mut last_rx = start;
    let mut heartbeat = start;
    let mut published = start;
    let mut tick = tokio::time::interval(Duration::from_millis(100));
    tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    let (mut hello, mut legacy, mut fallback, mut dirty) = (false, false, false, false);
    let mut dialect = Dialect::Conversation;
    let mut sub = "sub";
    let mut flat = false;
    macro_rules! send {
        ($v:expr) => {
            ws.send(Message::Text($v.to_string().into()))
                .await
                .map_err(|_| transport())?
        };
    }
    loop {
        let next = tokio::select! {v=ws.next()=>Some(v),_=tick.tick()=>None};
        if let Some(msg) = next {
            let msg = msg.ok_or_else(transport)?.map_err(|_| transport())?;
            last_rx = Instant::now();
            match msg {
                Message::Close(_) => return Err(transport()),
                Message::Ping(data) => {
                    ws.send(Message::Pong(data))
                        .await
                        .map_err(|_| transport())?;
                }
                Message::Text(text) => {
                    let f: Value =
                        serde_json::from_str(&text).map_err(|_| Error::new("会话帧格式不兼容"))?;
                    let p = &f["payload"];
                    let kind = string(&f, "type");
                    match kind {
                        "server_hello" => {
                            if !p.is_object() && !hello && !legacy {
                                send!(
                                    json!({"type":"subscribe","request_id":"legacy-sub","session_id":s,"agent_ids":["main"]})
                                );
                                legacy = true;
                                continue;
                            }
                            if hello || p["protocol_version"] != 2 {
                                return Err(Error::new("远端 WebSocket 协议版本不兼容"));
                            }
                            hello = true;
                            dialect = if p.get("max_event_buffer_size").is_some() {
                                Dialect::Transcript
                            } else {
                                Dialect::Conversation
                            };
                            send!(
                                json!({"type":"client_hello","id":"hello","payload":{"client_id":api.client_id}})
                            );
                            let payload = if dialect == Dialect::Transcript {
                                json!({"session_id":s,"transcript":{"main":"delta","*":"off"}})
                            } else {
                                json!({"session_id":s,"agent_ids":["main"]})
                            };
                            send!(json!({"type":"subscribe_v2","id":sub,"payload":payload}));
                        }
                        "ping" if !p["nonce"].is_null() => {
                            send!(json!({"type":"pong","payload":{"nonce":p["nonce"]}}));
                        }
                        "ping" if flat && f.get("payload").is_none() => {
                            send!(json!({"type":"pong"}));
                        }
                        "response" if legacy && !hello => {
                            if f["code"] != 0 {
                                return Err(Error::new("服务端拒绝会话订阅"));
                            }
                            hello = true;
                            flat = true;
                            live.state.lock().unwrap().dialect = Some(dialect);
                            live.more.notify_one();
                        }
                        "ack" if hello && f["id"] == sub => {
                            if f["code"] != 0 {
                                if dialect == Dialect::Conversation
                                    && !fallback
                                    && f["code"] == 1
                                    && string(&f, "msg")
                                        .eq_ignore_ascii_case("invalid subscribe_v2 payload")
                                {
                                    dialect = Dialect::Transcript;
                                    sub = "sub-transcript";
                                    fallback = true;
                                    send!(
                                        json!({"type":"subscribe_v2","id":sub,"payload":{"session_id":s,"transcript":{"main":"delta","*":"off"}}})
                                    );
                                    continue;
                                }
                                return Err(Error::new("服务端拒绝会话订阅"));
                            }
                            let contains =
                                |k: &str| p[k].as_array().is_some_and(|a| a.iter().any(|x| x == s));
                            if !contains("accepted") || contains("not_found") {
                                return Err(Error::new("服务端未接受此会话订阅，请刷新会话列表"));
                            }
                            if contains("resync_required") {
                                return Err(transport());
                            }
                            live.state.lock().unwrap().dialect = Some(dialect);
                            live.more.notify_one();
                            if dialect == Dialect::Transcript
                                && !live.state.lock().unwrap().model.synced
                            {
                                let path = Api::sid(d, s, &history_tail(dialect, None, 1)?)?;
                                let v =
                                    timeout(Duration::from_secs(5), api.request(&path, None, true))
                                        .await
                                        .map_err(|_| transport())??;
                                history_page(&v, dialect)?;
                                if v["items"].as_array().is_some_and(Vec::is_empty)
                                    && v["has_more"] == false
                                    && ["interactions", "pending_interactions"].iter().all(|k| {
                                        v.get(*k)
                                            .is_none_or(|v| v.as_array().is_some_and(Vec::is_empty))
                                    })
                                {
                                    live.state
                                        .lock()
                                        .unwrap()
                                        .model
                                        .reset(&json!({"items":[]}))?;
                                    dirty = true;
                                }
                            }
                        }
                        "error" => return Err(Error::new("服务端报告会话流错误")),
                        "resync_required" => return Err(transport()),
                        _ if hello => {
                            if f["session_id"] != s {
                                continue;
                            }
                            if (kind.starts_with("transcript.") && dialect != Dialect::Transcript)
                                || (dialect == Dialect::Transcript
                                    && (matches!(kind, "turns" | "turns.removed")
                                        || kind.starts_with("item.")))
                            {
                                return Err(Error::new("服务端握手与会话格式不一致，请更新客户端"));
                            }
                            let mut a = live.state.lock().unwrap();
                            dirty |= a.model.apply(&f).map_err(|e| {
                                if kind == "transcript.ops" {
                                    transport()
                                } else {
                                    e
                                }
                            })?;
                        }
                        _ => {}
                    }
                }
                _ => {}
            }
        }
        if !hello && !legacy && start.elapsed() >= Duration::from_secs(1) {
            send!(
                json!({"type":"subscribe","request_id":"legacy-sub","session_id":s,"agent_ids":["main"]})
            );
            legacy = true;
        }
        if !live.state.lock().unwrap().model.synced && start.elapsed() > Duration::from_secs(20) {
            return Err(Error::new("会话同步超时，请刷新重试或检查远端连接"));
        }
        if last_rx.elapsed() > Duration::from_secs(if flat { 25 } else { 65 }) {
            return Err(transport());
        }
        if heartbeat.elapsed() >= Duration::from_secs(25) {
            ws.send(Message::Ping(Vec::new().into()))
                .await
                .map_err(|_| transport())?;
            heartbeat = Instant::now();
        }
        if dirty && published.elapsed() >= Duration::from_millis(100) {
            live.publish();
            dirty = false;
            published = Instant::now();
        }
    }
}
