mod draw;
mod keys;
use crate::{
    api::{string, Error},
    conversation::{Entry, Key as RowKey, Snapshot},
    directories::Listing,
    editor::Editor,
    options::Options,
    render::Canvas,
    service::{Event, Job, Reply, Service},
    store::{Preferences, SETTINGS},
    text::tr,
    voice::{Voice, VoiceEvent, VoiceKind},
};
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    time::{Duration, Instant},
};
use tokio::sync::watch;

#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Page {
    Devices,
    Login,
    Auth,
    Account,
    Settings,
    Choice,
    About,
    Sessions,
    Thread,
    Compose,
    Directories,
    Path,
    Options,
    Delete,
    Abort,
    Approval,
    Logout,
    Voice,
    Pair,
    RemoveVoice,
}
pub struct Ui {
    pub prefs: Preferences,
    pub page: Page,
    pub quit: bool,
    pub dirty: bool,
    pub demo: bool,
    pub desktop: bool,
    pub trace: Option<&'static str>,
    status: String,
    hint: String,
    hint_until: Option<Instant>,
    devices: Vec<Value>,
    sessions: Vec<Value>,
    device: String,
    sid: String,
    stale: bool,
    has_more: bool,
    account: Option<Value>,
    account_supported: bool,
    serial: u64,
    pending: bool,
    boot_received: bool,
    pending_save: bool,
    selected: usize,
    scroll: usize,
    list_start: usize,
    home: Page,
    choice_index: usize,
    settings_index: usize,
    choice_which: usize,
    logout_return: Page,
    live: Option<watch::Receiver<Snapshot>>,
    snap: Snapshot,
    visible: Vec<Entry>,
    expanded: HashSet<RowKey>,
    offsets: HashMap<RowKey, usize>,
    follow: bool,
    more_requested: bool,
    requested_entry: Option<RowKey>,
    drafts: std::collections::VecDeque<((String, String), String)>,
    editor: Editor,
    dirs: Listing,
    opts: Option<Options>,
    edit_opts: bool,
    mode: String,
    approval: Option<Value>,
    approved: bool,
    last_line: usize,
    delete_target: Option<Value>,
    delete_index: usize,
    qr: Option<qrcodegen::QrCode>,
    qr_text: String,
    pub voice: Voice,
    voice_state: String,
    voice_held: bool,
    mute_space: bool,
    space: Option<Instant>,
    esc: Option<Instant>,
    nav: Option<(bool, Instant)>,
    pub row_y: Vec<(usize, usize)>,
    pub fonts: Canvas,
    notice: String,
}
impl Ui {
    pub fn new(prefs: Preferences, demo: bool, desktop: bool, has_login: bool) -> Self {
        let page = if demo || has_login {
            Page::Devices
        } else {
            Page::Login
        };
        Self {
            prefs,
            page,
            quit: false,
            dirty: true,
            demo,
            desktop,
            trace: None,
            status: if page == Page::Login {
                "未登录".into()
            } else {
                "加载中…".into()
            },
            hint: String::new(),
            hint_until: None,
            devices: vec![],
            sessions: vec![],
            device: String::new(),
            sid: String::new(),
            stale: true,
            has_more: false,
            account: None,
            account_supported: true,
            serial: 0,
            pending: false,
            boot_received: false,
            pending_save: false,
            selected: 0,
            scroll: 0,
            list_start: 0,
            home: page,
            choice_index: 0,
            settings_index: 0,
            choice_which: 0,
            logout_return: Page::Settings,
            live: None,
            snap: Snapshot::default(),
            visible: vec![],
            expanded: HashSet::new(),
            offsets: HashMap::new(),
            follow: true,
            more_requested: false,
            requested_entry: None,
            drafts: std::collections::VecDeque::new(),
            editor: Editor::default(),
            dirs: Listing::default(),
            opts: None,
            edit_opts: false,
            mode: "compact".into(),
            approval: None,
            approved: false,
            last_line: 0,
            delete_target: None,
            delete_index: 0,
            qr: None,
            qr_text: String::new(),
            voice: Voice::default(),
            voice_state: String::new(),
            voice_held: false,
            mute_space: false,
            space: None,
            esc: None,
            nav: None,
            row_y: vec![],
            fonts: Canvas::new(),
            notice: String::new(),
        }
    }
    fn t(&self, s: &str) -> String {
        tr(self.prefs.zh(), s).into_owned()
    }
    fn go(&mut self, page: Page) {
        let editing_thread = matches!(
            (self.page, page),
            (Page::Thread, Page::Compose) | (Page::Compose, Page::Thread)
        );
        self.page = page;
        if !editing_thread {
            self.selected = 0;
            self.list_start = 0;
        }
        self.scroll = 0;
        self.hint.clear();
        self.hint_until = None;
        self.dirty = true;
    }
    fn tell(&mut self, s: &str) {
        self.hint = self.t(s);
        self.hint_until = Some(Instant::now() + Duration::from_secs(3));
        self.dirty = true;
    }
    pub fn boot(&mut self, worker: &Service) {
        worker.post(0, Job::Boot);
    }
    fn request(&mut self, worker: &Service, job: Job) {
        if self.pending {
            return;
        }
        self.serial = self.serial.wrapping_add(1);
        if worker.post(self.serial, job) {
            self.pending = true;
        } else {
            self.tell("操作队列已满，请按 5 刷新");
        }
    }
    fn session_mode(&self) -> String {
        let key = json!([self.device, self.sid]).to_string();
        self.prefs.data["session_modes"][&key]
            .as_str()
            .or_else(|| self.prefs.data["display_mode"].as_str())
            .unwrap_or("compact")
            .into()
    }
    fn save_mode(&mut self) {
        if self.sid.is_empty() {
            return;
        }
        let mut map = self.prefs.data["session_modes"]
            .as_object()
            .cloned()
            .unwrap_or_default();
        let key = json!([self.device, self.sid]).to_string();
        map.shift_remove(&key);
        map.insert(key, json!(self.mode));
        while map.len() > 64 {
            let oldest = map.keys().next().cloned().unwrap();
            map.shift_remove(&oldest);
        }
        if self.prefs.set("session_modes", Value::Object(map)).is_err() {
            self.tell("设置保存失败");
        }
    }
    fn open_session(&mut self, worker: &Service, sid: String, created: bool) {
        self.sid = sid;
        self.live = None;
        self.snap = Snapshot::default();
        self.visible.clear();
        self.expanded.clear();
        self.offsets.clear();
        self.follow = true;
        self.more_requested = false;
        self.requested_entry = None;
        self.mode = self.session_mode();
        self.go(Page::Thread);
        self.request(
            worker,
            Job::Open(self.device.clone(), self.sid.clone(), created),
        );
    }
    fn update_visible(&mut self, read_latest: bool) {
        let selection = self
            .selected
            .checked_sub(1)
            .and_then(|i| self.visible.get(i))
            .map(|e| e.key.clone());
        self.visible = self
            .snap
            .rows
            .iter()
            .filter(|e| self.mode == "detailed" || e.simple())
            .cloned()
            .collect();
        if self.follow || read_latest {
            self.selected = self.visible.len();
        } else if let Some(id) = selection {
            self.selected = self
                .visible
                .iter()
                .position(|e| e.key == id)
                .map(|i| i + 1)
                .unwrap_or(self.selected.min(self.visible.len()));
        }
        self.dirty = true;
    }
    fn latest(&mut self) {
        self.follow = true;
        self.more_requested = false;
        self.update_visible(true);
    }
    fn save_draft(&mut self) {
        if self.page != Page::Compose {
            return;
        }
        let key = (self.device.clone(), self.sid.clone());
        self.drafts.retain(|(id, _)| id != &key);
        if !self.editor.body.is_empty() {
            self.drafts.push_back((key, self.editor.body.clone()));
            if self.drafts.len() > 8 {
                self.drafts.pop_front();
            }
        }
    }
    fn edit(&mut self, path: bool) {
        let text = if path {
            self.dirs.path.clone()
        } else {
            self.drafts
                .iter()
                .find(|((d, s), _)| d == &self.device && s == &self.sid)
                .map(|(_, text)| text.clone())
                .unwrap_or_default()
        };
        self.editor.set(text);
        self.editor.active = self.prefs.data["input_method"] == "pinyin";
        self.go(if path { Page::Path } else { Page::Compose });
    }
    fn set_qr(&mut self, url: &str, hint: String) {
        self.qr = qrcodegen::QrCode::encode_text(url, qrcodegen::QrCodeEcc::Low).ok();
        self.qr_text = hint;
        self.dirty = true;
    }
    fn memory_options(&mut self) {
        if let Some(o) = &self.opts {
            let mut v = o.selected.clone();
            v["display_mode"] = json!(self.mode);
            if self.prefs.set("last_session_config", v).is_err() {
                self.tell("设置保存失败");
            }
        }
    }
    pub fn reply(&mut self, reply: Reply, worker: &Service) {
        if reply.serial != 0 && reply.serial != self.serial {
            return;
        }
        if reply.serial != 0 {
            self.pending = false;
        }
        match reply.event {
            Event::SignedOut => {
                let was_signed_in = self.home == Page::Devices || self.page == Page::Logout;
                self.home = Page::Login;
                self.status = "未登录".into();
                self.live = None;
                self.devices.clear();
                self.sessions.clear();
                self.drafts.clear();
                self.sid.clear();
                self.account = None;
                self.account_supported = true;
                self.device.clear();
                self.stale = true;
                self.boot_received = false;
                self.notice.clear();
                if was_signed_in
                    && (self.prefs.data["session_modes"]
                        .as_object()
                        .is_some_and(|m| !m.is_empty())
                        || self.prefs.data["last_session_config"]
                            .as_object()
                            .is_some_and(|m| !m.is_empty()))
                {
                    let _ = self.prefs.set("session_modes", json!({}));
                    let _ = self.prefs.set("last_session_config", json!({}));
                }
                if !matches!(
                    self.page,
                    Page::Settings | Page::Choice | Page::About | Page::Voice | Page::Pair
                ) {
                    self.go(Page::Login);
                }
                if self.page == Page::Login {
                    self.trace = Some("login_painted");
                }
            }
            Event::Devices(rows, stale) => {
                self.notice.clear();
                self.devices = rows;
                self.stale = stale;
                self.home = Page::Devices;
                self.boot_received |= !stale;
                if matches!(self.page, Page::Devices | Page::Auth | Page::Login) {
                    self.go(Page::Devices);
                }
                if self.page == Page::Devices {
                    self.trace = Some(if stale {
                        "cached_devices_painted"
                    } else {
                        "devices_painted"
                    });
                }
                self.status = if stale {
                    "正在刷新…".into()
                } else if self.demo {
                    "演示".into()
                } else {
                    format!("{}", self.devices.len())
                };
            }
            Event::LoginCode(url, code) => {
                self.go(Page::Auth);
                self.set_qr(&url, format!("{}\n\n{code}", self.t("手机扫码授权")));
            }
            Event::Account(data) => {
                self.account_supported = data.is_some();
                self.account = data;
                if self.account_supported {
                    self.go(Page::Account);
                } else {
                    self.go(Page::Devices);
                    self.tell("账号资料不可用，请在设置中退出登录");
                }
            }
            Event::Sessions(d, rows, more) => {
                if d != self.device {
                    return;
                }
                let sel = self.selected;
                let existing = self.page == Page::Sessions;
                self.sessions = rows;
                self.has_more = more;
                self.go(Page::Sessions);
                if existing {
                    self.selected = sel.min(self.sessions.len().saturating_sub(1));
                }
            }
            Event::Opened(d, s, mut live) => {
                if d == self.device && s == self.sid {
                    self.snap = live.borrow_and_update().clone();
                    self.live = Some(live);
                    self.update_visible(true);
                }
            }
            Event::Directory(list) => {
                self.dirs = list;
                self.go(Page::Directories);
                if self.dirs.truncated {
                    self.tell("仅显示前 200 个目录");
                }
            }
            Event::Options(mut opts) => {
                if !self.edit_opts {
                    opts.apply(&self.prefs.data["last_session_config"]);
                    self.mode = self.prefs.data["last_session_config"]["display_mode"]
                        .as_str()
                        .or_else(|| self.prefs.data["display_mode"].as_str())
                        .unwrap_or("compact")
                        .into();
                }
                self.opts = Some(opts);
                self.go(Page::Options);
            }
            Event::Created(row, partial) => {
                self.memory_options();
                let sid = string(&row, "id").to_string();
                self.sessions.insert(0, row);
                let mode = self.mode.clone();
                self.open_session(worker, sid, true);
                self.mode = mode;
                self.save_mode();
                if partial {
                    self.tell("会话已创建，配置未确认");
                }
            }
            Event::Deleted(d, s) => {
                self.drafts
                    .retain(|((device, sid), _)| device != &d || sid != &s);
                if let Some(modes) = self.prefs.data["session_modes"].as_object() {
                    let mut modes = modes.clone();
                    if modes.shift_remove(&json!([d, s]).to_string()).is_some() {
                        let _ = self.prefs.set("session_modes", Value::Object(modes));
                    }
                }
                self.sessions.retain(|v| v["id"] != s);
                self.delete_target = None;
                self.go(Page::Sessions);
                self.selected = self.delete_index.min(self.sessions.len().saturating_sub(1));
            }
            Event::Sent(d, s, notice) => {
                self.drafts
                    .retain(|((device, sid), _)| device != &d || sid != &s);
                if self.device == d && self.sid == s && self.page == Page::Compose {
                    self.editor.set(String::new());
                    self.go(Page::Thread);
                    self.latest();
                    self.tell(notice);
                }
            }
            Event::Done if self.pending_save => {
                self.pending_save = false;
                self.memory_options();
                self.save_mode();
                self.go(Page::Thread);
                self.update_visible(true);
            }
            Event::Notice(msg) => self.tell(&msg),
            Event::Done => {}
            Event::Failed(Error {
                message,
                signed_out,
                ..
            }) => {
                self.pending_save = false;
                if signed_out {
                    self.reply(
                        Reply {
                            serial: self.serial,
                            event: Event::SignedOut,
                        },
                        worker,
                    );
                }
                self.notice = message.clone();
                self.tell(&message);
                if self.page == Page::Devices {
                    self.status = "连接失败".into();
                    self.trace = Some("notice_painted");
                }
            }
        }
        self.dirty = true;
    }
    pub fn tick(&mut self, worker: &Service) {
        while let Some(event) = self.voice.poll() {
            match event {
                VoiceEvent::Pair(url, fp) => {
                    if self.page == Page::Pair {
                        self.set_qr(&url, format!("{}\n\nSHA-256\n{fp}", self.t("手机扫码授权")));
                    }
                }
                VoiceEvent::State(s) => {
                    self.voice_state = s;
                    self.dirty = true;
                }
                VoiceEvent::Text(text) => {
                    if self.page == Page::Compose {
                        self.editor.insert(&text);
                        self.save_draft();
                    }
                    self.voice_state.clear();
                    self.dirty = true;
                }
                VoiceEvent::Finished => {
                    self.voice_state.clear();
                    if self.page == Page::Pair {
                        self.voice_page();
                    }
                    self.dirty = true;
                }
                VoiceEvent::Error(e) => {
                    self.voice_state.clear();
                    self.tell(&e);
                }
            }
        }
        if self
            .esc
            .is_some_and(|t| t.elapsed() >= Duration::from_millis(700))
        {
            self.quit = true;
        }
        if let Some((end, t)) = self.nav {
            if t.elapsed() >= Duration::from_millis(700) {
                self.nav = None;
                self.follow = false;
                self.selected = if end {
                    self.row_count().saturating_sub(1)
                } else {
                    0
                };
                self.dirty = true;
            }
        }
        if self.page == Page::Compose
            && self
                .space
                .is_some_and(|t| t.elapsed() >= Duration::from_millis(400))
            && !self.voice_held
        {
            self.voice_held = true;
            self.voice_start(VoiceKind::Record);
        }
        if self.hint_until.is_some_and(|t| Instant::now() >= t) {
            self.hint_until = None;
            self.hint.clear();
            self.dirty = true;
        }
        let update = if let Some(rx) = &mut self.live {
            if rx.has_changed().unwrap_or(false) {
                Some(rx.borrow_and_update().clone())
            } else {
                None
            }
        } else {
            None
        };
        if let Some(s) = update {
            let manual = self.more_requested && s.page_number != self.snap.page_number;
            self.snap = s;
            if self.follow || manual {
                self.update_visible(false);
                if manual {
                    self.more_requested = false;
                    if self.page == Page::Thread
                        && !self.snap.history_failed
                        && !self.visible.is_empty()
                    {
                        self.selected = 1;
                    }
                }
            }
            if let (Some(request), Some((key, ok))) = (&self.requested_entry, &self.snap.detail) {
                if request == key {
                    if *ok {
                        if let (Some(old), Some(new)) = (
                            self.visible.iter_mut().find(|e| e.key == *key),
                            self.snap.rows.iter().find(|e| e.key == *key),
                        ) {
                            *old = new.clone();
                        }
                    } else {
                        self.tell("无法加载完整正文，请在电脑端查看");
                    }
                    self.requested_entry = None;
                }
            }
            self.dirty = true;
        }
        let _ = worker;
    }
    fn voice_page(&mut self) {
        self.go(Page::Voice);
        let exists = !self.demo
            && crate::store::config().is_ok_and(|p| p.join("deepseek-auth.json").is_file());
        if exists {
            self.qr = None;
            self.qr_text = self.t("已绑定，可朗读和听写。\n按 Enter 可用手机更换密钥。");
        } else {
            self.set_qr(
                crate::voice::KEY_PAGE,
                self.t("① 扫码创建并复制 Key\n\n② 按 Enter 显示手机填写码"),
            );
        }
    }
    fn voice_start(&mut self, kind: VoiceKind) {
        if self.demo {
            self.tell("离线演示不连接语音服务");
            return;
        }
        self.voice.begin(kind, self.prefs.zh());
        self.voice_state = "处理中…".into();
        self.dirty = true;
    }
    fn voice_cancel(&mut self) {
        self.voice.cancel();
        self.voice_state.clear();
        self.space = None;
        self.voice_held = false;
    }
    fn row_count(&self) -> usize {
        match self.page {
            Page::Devices => self.devices.len(),
            Page::Sessions => self.sessions.len() + self.has_more as usize,
            Page::Settings => 8,
            Page::Choice => SETTINGS[self.choice_which].1.len(),
            Page::Directories => self.dirs.rows.len(),
            Page::Options => 4,
            Page::Thread => self.visible.len() + 1,
            _ => 0,
        }
    }
}
