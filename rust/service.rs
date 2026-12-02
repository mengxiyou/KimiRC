use crate::api::{id, string, Api, Error, Result};
use crate::conversation::Snapshot;
use crate::directories::{absolute, Listing};
use crate::live::{self, Live};
use crate::options::{Options, FIELDS};
use serde_json::{json, Value};
use std::{collections::HashSet, path::PathBuf, sync::Arc, thread};
use tokio::sync::{mpsc, oneshot, watch};
use tokio::task::JoinHandle;

pub enum Job {
    Boot,
    Login,
    CancelLogin,
    Logout,
    Devices,
    Account,
    Sessions(String, Option<String>),
    Open(String, String, bool),
    Close,
    More,
    Full(String, String, crate::conversation::Key),
    Home(String),
    Browse(String, String, bool),
    Options(String, Option<String>),
    Save(String, String, Value),
    Create(String, String, Value),
    Delete(String, String),
    Send(String, String, String),
    Abort(String, String),
    Respond(String, String, Value, bool),
}
pub enum Event {
    SignedOut,
    Devices(Vec<Value>, bool),
    Account(Option<Value>),
    LoginCode(String, String),
    Sessions(String, Vec<Value>, bool),
    Opened(String, String, watch::Receiver<Snapshot>),
    Directory(Listing),
    Options(Options),
    Created(Value, bool),
    Deleted(String, String),
    Sent(String, String, &'static str),
    Done,
    Notice(String),
    Failed(Error),
}
pub struct Reply {
    pub serial: u64,
    pub event: Event,
}
struct Command {
    serial: u64,
    job: Job,
}
pub struct Service {
    tx: mpsc::Sender<Command>,
    pub rx: mpsc::Receiver<Reply>,
    stop: Option<oneshot::Sender<()>>,
    thread: Option<thread::JoinHandle<()>>,
}
impl Service {
    pub fn start(dir: PathBuf, demo: bool) -> Self {
        let (tx, mut commands) = mpsc::channel::<Command>(16);
        let (events, rx) = mpsc::channel(32);
        let (end, mut stop) = oneshot::channel();
        let thread = thread::spawn(move || {
            let rt = match tokio::runtime::Builder::new_multi_thread()
                .worker_threads(2)
                .enable_all()
                .build()
            {
                Ok(r) => r,
                Err(_) => return,
            };
            rt.block_on(async {
                let api = if demo {
                    None
                } else {
                    match Api::new(dir) {
                        Ok(api) => Some(api),
                        Err(error) => {
                            let _ = events
                                .send(Reply {
                                    serial: 0,
                                    event: Event::Failed(error),
                                })
                                .await;
                            return;
                        }
                    }
                };
                let mut worker = Worker::new(api, events);
                tokio::select! {
                    _ = &mut stop => {},
                    _ = worker.process(&mut commands) => {},
                }
                worker.stop_live();
                worker.cancel_boot().await;
                worker.cancel_login().await;
            });
            rt.shutdown_timeout(std::time::Duration::from_millis(400));
        });
        Self {
            tx,
            rx,
            stop: Some(end),
            thread: Some(thread),
        }
    }
    pub fn post(&self, serial: u64, job: Job) -> bool {
        self.tx.try_send(Command { serial, job }).is_ok()
    }
}
impl Drop for Service {
    fn drop(&mut self) {
        if let Some(tx) = self.stop.take() {
            let _ = tx.send(());
        }
        if let Some(t) = self.thread.take() {
            let _ = t.join();
        }
    }
}

fn validate_session(row: &Value) -> Result<()> {
    id(string(row, "id"))?;
    let label = |v: &Value, limit| {
        v.as_str().is_some_and(|s| {
            s.chars().count() <= limit && !s.chars().any(crate::text::path_control)
        })
    };
    let meta = &row["metadata"];
    if (!row["title"].is_null() && !label(&row["title"], 512))
        || (!meta.is_null() && !meta.is_object())
        || meta.get("cwd").is_some_and(|v| !label(v, 2048))
        || row.get("busy").is_some_and(|v| !v.is_boolean())
    {
        return Err(Error::new("会话列表格式不兼容"));
    }
    Ok(())
}
struct Worker {
    api: Option<Api>,
    events: mpsc::Sender<Reply>,
    device: String,
    sessions: Vec<Value>,
    live: Option<(String, Arc<Live>)>,
    stream: Option<JoinHandle<()>>,
    login: Option<JoinHandle<()>>,
    bootstrap: Option<JoinHandle<()>>,
    options: Option<(String, Option<String>, Options)>,
    demo_deleted: HashSet<String>,
    demo_created: Vec<Value>,
}
impl Worker {
    fn new(api: Option<Api>, events: mpsc::Sender<Reply>) -> Self {
        Self {
            api,
            events,
            device: String::new(),
            sessions: Vec::new(),
            live: None,
            stream: None,
            login: None,
            bootstrap: None,
            options: None,
            demo_deleted: HashSet::new(),
            demo_created: Vec::new(),
        }
    }
    async fn process(&mut self, commands: &mut mpsc::Receiver<Command>) {
        while let Some(Command { serial, job }) = commands.recv().await {
            let result = self
                .do_job(job, serial)
                .await
                .unwrap_or_else(|e| Some(Event::Failed(e)));
            if let Some(event) = result {
                if self.events.send(Reply { serial, event }).await.is_err() {
                    return;
                }
            }
        }
    }

    fn stop_live(&mut self) {
        if let Some(t) = self.stream.take() {
            t.abort();
        }
        self.live = None;
        self.options = None;
    }
    fn current(&self, d: &str, s: &str) -> Result<&Arc<Live>> {
        self.live
            .as_ref()
            .filter(|(sid, _)| self.device == d && sid == s)
            .map(|(_, l)| l)
            .ok_or_else(|| Error::new("会话尚未同步，请等待连接恢复"))
    }
    async fn fetch_devices(
        api: Option<&Api>,
        events: &mpsc::Sender<Reply>,
        serial: u64,
        boot: bool,
    ) -> Result<Event> {
        let Some(api) = api else {
            return Ok(Event::Devices(
                vec![
                    json!({"device_id":"demo-pc","alias":"开发电脑","status":"online","platform":"Demo"}),
                    json!({"device_id":"demo-laptop","alias":"笔记本","status":"offline","platform":"Demo"}),
                ],
                false,
            ));
        };
        if let Some(e) = &api.startup_error {
            return Err(e.clone());
        }
        if !api.signed_in().await {
            return Ok(Event::SignedOut);
        }
        if boot {
            let cached = api.cached_devices();
            if !cached.is_empty() {
                let _ = events
                    .send(Reply {
                        serial,
                        event: Event::Devices(cached, true),
                    })
                    .await;
            }
            api.exchange().await?;
        }
        let items = api.devices().await?;
        api.cache_devices(&items);
        Ok(Event::Devices(items, false))
    }
    async fn cancel_boot(&mut self) {
        if let Some(task) = self.bootstrap.take() {
            task.abort();
            let _ = task.await;
        }
    }
    async fn cancel_login(&mut self) {
        if let Some(t) = self.login.take() {
            t.abort();
            let _ = t.await;
        }
    }
    async fn options(&self, d: &str, s: Option<&str>) -> Result<Options> {
        let Some(api) = &self.api else {
            return Options::new(
                &json!({"items":[{"model":"demo","capabilities":["thinking"],"support_efforts":["low","high"]},{"model":"demo-small"}]}),
                &json!({"default_model":"demo"}),
                None,
            );
        };
        let model_path = Api::device(d, "/models")?;
        let config_path = Api::device(d, "/config")?;
        let (cat, def) = tokio::try_join!(
            api.request(&model_path, None, true),
            api.request(&config_path, None, true)
        )?;
        if let Some(sid) = s {
            match api.request(&Api::sid(d, sid, "/status")?, None, true).await {
                Ok(status) => return Options::new(&cat, &def, Some(&status)),
                Err(e) if e.code == 404 => {
                    let profile = api.request(&Api::sid(d, sid, "")?, None, true).await?;
                    let mut o = Options::new(&cat, &def, None)?;
                    let _ = o.set(0, string(&profile["agent_config"], "model"));
                    o.original = o.selected.clone();
                    return Ok(o);
                }
                Err(e) => return Err(e),
            }
        }
        Options::new(&cat, &def, None)
    }
    fn validate_options(&self, d: &str, s: Option<&str>, v: &Value) -> Result<Options> {
        let (_, _, o) = self
            .options
            .as_ref()
            .filter(|(dev, sid, _)| dev == d && sid.as_deref() == s && d == self.device)
            .ok_or_else(|| Error::new("请先读取并选择会话配置"))?;
        let mut o = o.clone();
        for (i, k) in FIELDS.iter().enumerate() {
            o.set(i, string(v, k))?;
        }
        Ok(o)
    }
    async fn configure(&self, d: &str, s: &str, patch: &Value) -> Result<()> {
        if !patch.as_object().is_some_and(|m| !m.is_empty()) {
            return Ok(());
        }
        if let Some(api) = &self.api {
            api.request(
                &Api::sid(d, s, "/profile")?,
                Some(&json!({"agent_config":patch})),
                true,
            )
            .await?;
            match api.request(&Api::sid(d, s, "/status")?, None, true).await {
                Ok(v) => {
                    let actual = crate::options::status_values(&v)?;
                    if patch
                        .as_object()
                        .unwrap()
                        .iter()
                        .any(|(k, v)| actual[k] != *v)
                    {
                        return Err(Error::new("远端实际配置与所选值不同，请重新打开配置检查"));
                    }
                }
                Err(e) if e.code == 404 => {}
                Err(e) => return Err(e),
            }
        }
        Ok(())
    }
    async fn do_job(&mut self, job: Job, serial: u64) -> Result<Option<Event>> {
        Ok(Some(match job {
            Job::Boot => {
                self.cancel_boot().await;
                let api = self.api.clone();
                let events = self.events.clone();
                self.bootstrap = Some(tokio::spawn(async move {
                    let event = Self::fetch_devices(api.as_ref(), &events, serial, true)
                        .await
                        .unwrap_or_else(Event::Failed);
                    let _ = events.send(Reply { serial, event }).await;
                }));
                return Ok(None);
            }
            Job::Devices => {
                self.cancel_boot().await;
                self.stop_live();
                Self::fetch_devices(self.api.as_ref(), &self.events, serial, false).await?
            }
            Job::Logout => {
                self.cancel_boot().await;
                self.cancel_login().await;
                self.stop_live();
                self.sessions.clear();
                self.device.clear();
                if let Some(api) = &self.api {
                    api.logout().await?;
                    self.api = Some(Api::new(crate::store::config()?)?);
                }
                Event::SignedOut
            }
            Job::CancelLogin => {
                self.cancel_login().await;
                Event::SignedOut
            }
            Job::Login => {
                self.cancel_login().await;
                if let Some(api) = self.api.clone() {
                    let tx = self.events.clone();
                    self.login = Some(tokio::spawn(async move {
                        let result: Result<Event> = async {
                            let flow = api.begin_login().await?;
                            let _ = tx
                                .send(Reply {
                                    serial,
                                    event: Event::LoginCode(
                                        string(&flow, "verification_uri_complete").into(),
                                        string(&flow, "user_code").into(),
                                    ),
                                })
                                .await;
                            api.finish_login(&flow).await?;
                            let items = api.devices().await?;
                            api.cache_devices(&items);
                            Ok(Event::Devices(items, false))
                        }
                        .await;
                        let _ = tx
                            .send(Reply {
                                serial,
                                event: result.unwrap_or_else(Event::Failed),
                            })
                            .await;
                    }));
                    return Ok(None);
                } else {
                    Self::fetch_devices(self.api.as_ref(), &self.events, serial, false).await?
                }
            }
            Job::Account => {
                if let Some(api) = &self.api {
                    let devices = api.devices().await?;
                    let mut profile = None;
                    for d in devices.iter().filter(|d| d["status"] == "online") {
                        let url = Api::device(string(d, "device_id"), "/oauth/userinfo")?;
                        match api.request(&url, None, false).await {
                            Ok(v) => {
                                let container =
                                    v.get("data").filter(|v| v.is_object()).unwrap_or(&v);
                                let user = ["userInfo", "userinfo", "user"]
                                    .iter()
                                    .find_map(|k| container.get(*k))
                                    .unwrap_or(container);
                                let mut info = json!({});
                                for (out, aliases) in [
                                    ("user_id", &["userId", "user_id"][..]),
                                    ("nickname", &["nickname", "displayName", "display_name"][..]),
                                    ("username", &["username", "login", "loginName"][..]),
                                    ("email", &["email", "mail"][..]),
                                ] {
                                    if let Some(v) =
                                        aliases.iter().find_map(|k| user.get(*k)).filter(|v| {
                                            v.is_number()
                                                || v.as_str().is_some_and(|s| {
                                                    !s.is_empty()
                                                        && s.chars().count() <= 256
                                                        && !s.chars().any(char::is_control)
                                                })
                                        })
                                    {
                                        info[out] = v.clone();
                                    }
                                }
                                if info.as_object().is_some_and(|v| !v.is_empty()) {
                                    info["device_count"] = json!(devices.len());
                                    info["online_count"] = json!(devices
                                        .iter()
                                        .filter(|x| x["status"] == "online")
                                        .count());
                                    profile = Some(info);
                                    break;
                                }
                            }
                            Err(e) if !matches!(e.code, 404 | 405 | 401 | 40101) => return Err(e),
                            _ => {}
                        }
                    }
                    Event::Account(profile)
                } else {
                    Event::Account(Some(
                        json!({"nickname":"演示账号","user_id":"demo","device_count":2,"online_count":1}),
                    ))
                }
            }
            Job::Sessions(d, before) => {
                self.stop_live();
                if self.device != d || before.is_none() {
                    self.sessions.clear();
                }
                self.device = d.clone();
                let (rows, more) = if let Some(api) = &self.api {
                    let mut tail = "/sessions?page_size=30".to_string();
                    if let Some(s) = before {
                        tail += &format!("&before_id={}", id(&s)?);
                    }
                    let data = api.request(&Api::device(&d, &tail)?, None, true).await?;
                    let rows = data["items"]
                        .as_array()
                        .filter(|a| a.len() <= 100)
                        .ok_or_else(|| Error::new("会话列表格式不兼容"))?;
                    for row in rows {
                        validate_session(row)?;
                    }
                    (
                        rows.clone(),
                        data["has_more"]
                            .as_bool()
                            .ok_or_else(|| Error::new("会话列表格式不兼容"))?,
                    )
                } else {
                    let mut rows = self.demo_created.clone();
                    rows.extend(["小屏原生客户端开发","检查键盘交互","运行测试并查看结果"].iter().enumerate().filter_map(|(i,name)|{
                    let sid=format!("demo-{i}");(!self.demo_deleted.contains(&sid)).then(||json!({"id":sid,"title":name,"metadata":{"cwd":"/demo/cardputer"},"busy":i==1}))}));
                    (rows, false)
                };
                for row in rows {
                    if !self.sessions.iter().any(|e| e["id"] == row["id"])
                        && self.sessions.len() < 1024
                    {
                        self.sessions.push(row);
                    }
                }
                Event::Sessions(d, self.sessions.clone(), more && self.sessions.len() < 1024)
            }
            Job::Open(d, s, created) => {
                self.stop_live();
                if d != self.device {
                    return Err(Error::new("会话列表已变化，请刷新后重新选择"));
                }
                let (live, rx) = Live::new(&s);
                self.live = Some((s.clone(), live.clone()));
                if let Some(api) = self.api.clone() {
                    let (device, sid, events) = (d.clone(), s.clone(), self.events.clone());
                    self.stream = Some(tokio::spawn(async move {
                        if let Err(error) = live::run(api, device, sid, live, created).await {
                            let _ = events
                                .send(Reply {
                                    serial,
                                    event: Event::Failed(error),
                                })
                                .await;
                        }
                    }));
                } else {
                    live.demo("请检查 Cardputer 客户端的显示和键盘。");
                }
                Event::Opened(d, s, rx)
            }
            Job::Close => {
                self.stop_live();
                Event::Done
            }
            Job::Full(d, s, key) => {
                let live = self.current(&d, &s)?;
                live.check(&s)?;
                live.state.lock().unwrap().timeline_detail_clear();
                live.detail.send_replace(Some(key));
                Event::Done
            }
            Job::More => {
                if let Some((_, live)) = &self.live {
                    live.more.notify_one();
                }
                Event::Done
            }
            Job::Home(d) => {
                let data = if let Some(api) = &self.api {
                    api.request(&Api::device(&d, "/fs:home")?, None, true)
                        .await?
                } else {
                    json!({"home":"/demo","recent_roots":["/demo/cardputer"]})
                };
                Event::Directory(Listing::home(&data, &self.sessions)?)
            }
            Job::Browse(d, path, hidden) => {
                let path = absolute(&path)?;
                let data = if let Some(api) = &self.api {
                    let query = url::form_urlencoded::Serializer::new(String::new())
                        .append_pair("path", &path)
                        .finish();
                    api.request(
                        &Api::device(&d, &format!("/fs:browse?{query}"))?,
                        None,
                        true,
                    )
                    .await?
                } else {
                    let p = std::path::Path::new(&path);
                    let names = if path == "/" {
                        vec!["demo"]
                    } else if path == "/demo" {
                        vec!["cardputer", ".hidden"]
                    } else {
                        vec![]
                    };
                    json!({"path":path,"parent":p.parent().map(|p|p.to_string_lossy()),"entries":names.iter().map(|n|json!({"is_dir":true,"name":n,"path":p.join(n)})).collect::<Vec<_>>()})
                };
                Event::Directory(Listing::parse(&data, hidden)?)
            }
            Job::Options(d, s) => {
                let o = self.options(&d, s.as_deref()).await?;
                self.options = Some((d, s, o.clone()));
                Event::Options(o)
            }
            Job::Save(d, s, v) => {
                self.current(&d, &s)?.check(&s)?;
                let patch = self.validate_options(&d, Some(&s), &v)?.patch();
                self.configure(&d, &s, &patch).await?;
                self.options = None;
                Event::Done
            }
            Job::Create(d, cwd, v) => {
                let options = self.validate_options(&d, None, &v)?;
                let cwd = absolute(&cwd)?;
                let row = if let Some(api) = &self.api {
                    let r = api
                        .request(
                            &Api::device(&d, "/sessions")?,
                            Some(&json!({"metadata":{"cwd":cwd}})),
                            true,
                        )
                        .await?;
                    validate_session(&r)?;
                    r
                } else {
                    let r = json!({"id":format!("demo-{}",crate::store::nonce()?),"metadata":{"cwd":cwd},"title":"新会话"});
                    self.demo_created.insert(0, r.clone());
                    r
                };
                self.options = None;
                self.sessions.insert(0, row.clone());
                let partial = self
                    .configure(&d, string(&row, "id"), &options.selected)
                    .await
                    .is_err();
                Event::Created(row, partial)
            }
            Job::Delete(d, s) => {
                if self.device != d || !self.sessions.iter().any(|v| v["id"] == s) {
                    return Err(Error::new("会话列表已变化，请刷新后重新选择"));
                }
                if let Some(api) = &self.api {
                    let v = api
                        .request(&Api::sid(&d, &s, ":delete")?, Some(&json!({})), true)
                        .await?;
                    if v["deleted"] != true {
                        return Err(Error::new("服务端未确认删除，请刷新会话列表检查"));
                    }
                }
                self.sessions.retain(|v| v["id"] != s);
                if self.api.is_none() {
                    self.demo_deleted.insert(s.clone());
                }
                self.demo_created.retain(|v| v["id"] != s);
                Event::Deleted(d, s)
            }
            Job::Send(d, s, text) => {
                let live = self.current(&d, &s)?;
                live.check(&s)?;
                if text.trim().is_empty()
                    || text.chars().count() > 8192
                    || text.chars().any(crate::text::disallowed)
                {
                    return Err(Error::new("输入应为 1–8192 个字符"));
                }
                let notice = if let Some(api) = &self.api {
                    let pid = crate::store::nonce()?;
                    let body =
                        json!({"content": [{"type": "text", "text": text}], "prompt_id": pid});
                    let receipt = api
                        .request(&Api::sid(&d, &s, "/prompts")?, Some(&body), true)
                        .await?;
                    let notice = match (receipt["prompt_id"] == pid, string(&receipt, "status")) {
                        (true, "running") => "消息已发送",
                        (true, "queued") => "消息已排队",
                        (true, "blocked") => "消息受阻，请查看电脑端",
                        (true, "failed") => return Err(Error::new("消息发送失败，草稿已保留")),
                        _ => return Err(Error::new("发送结果未确认，请先查看会话")),
                    };
                    live.submitted();
                    notice
                } else {
                    live.demo(&text);
                    "消息已发送"
                };
                Event::Sent(d, s, notice)
            }
            Job::Abort(d, s) => {
                self.current(&d, &s)?.check(&s)?;
                if let Some(api) = &self.api {
                    api.request(&Api::sid(&d, &s, ":abort")?, Some(&json!({})), true)
                        .await?;
                }
                Event::Notice("已请求中断，等待服务端更新".into())
            }
            Job::Respond(d, s, displayed, allow) => {
                let iid = string(&displayed, "interaction_id");
                let live = self.current(&d, &s)?;
                live.check_approval(&s, &displayed, allow)?;
                if let Some(api) = &self.api {
                    api.request(&Api::sid(&d,&s,&format!("/interactions/{}",id(&iid)?))?,Some(&json!({"kind":"approval","decision":if allow{"approved"}else{"rejected"}})),true).await?;
                }
                live.state
                    .lock()
                    .unwrap()
                    .model
                    .pending
                    .retain(|p| p["interaction_id"] != iid);
                live.publish();
                Event::Done
            }
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tests::Relay;

    #[tokio::test]
    async fn stopped_session_submits_once_and_checks_the_prompt_receipt() {
        for (status, accepted, notice) in [
            ("running", true, "消息已发送"),
            ("queued", true, "消息已排队"),
            ("blocked", true, "消息受阻，请查看电脑端"),
            ("failed", false, "消息发送失败，草稿已保留"),
            ("unknown", false, "发送结果未确认，请先查看会话"),
        ] {
            let relay = Relay::start(&format!("receipt-{status}"));
            relay.api.exchange().await.unwrap();
            let (events, _rx) = mpsc::channel(4);
            let mut worker = Worker::new(Some(relay.api.clone()), events);
            let (live, rx) = Live::new("s");
            live.demo("Earlier message");
            assert_eq!(rx.borrow().state, "已停止");
            worker.device = "d".into();
            worker.live = Some(("s".into(), live));
            let result = worker
                .do_job(Job::Send("d".into(), "s".into(), "demo 456".into()), 1)
                .await;
            match result {
                Ok(Some(Event::Sent(d, s, msg))) if accepted => {
                    assert_eq!((d.as_str(), s.as_str(), msg), ("d", "s", notice))
                }
                Err(error) if !accepted => assert_eq!(error.message, notice),
                _ => panic!("unexpected prompt result for {status}"),
            }
            assert_eq!(relay.prompt_count(), 1);
        }
    }
    #[tokio::test]
    async fn mutations_require_selected_targets_and_confirmation() {
        for scenario in ["unconfirmed", "partial"] {
            let relay = Relay::start(scenario);
            relay.api.exchange().await.unwrap();
            let (events, _rx) = mpsc::channel(4);
            let mut w = Worker::new(Some(relay.api.clone()), events);
            let d = String::from("d");
            let sid = String::from("s");
            assert!(w
                .do_job(Job::Delete(d.clone(), sid.clone()), 1)
                .await
                .is_err());
            assert!(matches!(
                w.do_job(Job::Sessions(d.clone(), None), 2).await.unwrap(),
                Some(Event::Sessions(..))
            ));
            assert!(w
                .do_job(Job::Send(d.clone(), sid.clone(), "demo 456".into()), 3)
                .await
                .is_err());
            assert!(w
                .do_job(Job::Delete("other".into(), sid.clone()), 4)
                .await
                .is_err());
            if scenario == "unconfirmed" {
                assert!(w
                    .do_job(Job::Delete(d.clone(), sid.clone()), 5)
                    .await
                    .is_err());
                assert_eq!(w.sessions.len(), 1);
            } else {
                let Some(Event::Options(opts)) =
                    w.do_job(Job::Options(d.clone(), None), 6).await.unwrap()
                else {
                    panic!("missing options")
                };
                let job =
                    || Job::Create(d.clone(), "/demo/项目 & test".into(), opts.selected.clone());
                let Some(Event::Created(row, true)) = w.do_job(job(), 7).await.unwrap() else {
                    panic!("must keep the created session")
                };
                assert_eq!(row["id"], "created");
                assert!(w.do_job(job(), 8).await.is_err());
            }
        }
    }
}
