use crate::{
    api::{self, Api},
    conversation::{self, Conversation, Dialect, Timeline},
    directories,
    editor::Editor,
    input::{Key, Keyboard},
    live::{self, Live},
    options::Options,
    store, text,
};
use serde_json::{json, Value};
use std::{
    fs,
    io::{BufRead, BufReader, Write},
    os::unix::fs::PermissionsExt,
    path::PathBuf,
    process::{Child, ChildStdout, Command, Stdio},
    time::Duration,
};

struct Directory(PathBuf);
impl Directory {
    fn new() -> Self {
        let p = std::env::temp_dir().join(format!("kimirc-test-{}", store::nonce().unwrap()));
        fs::create_dir(&p).unwrap();
        Self(p)
    }
}
impl Drop for Directory {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}
pub(crate) struct Relay {
    child: Child,
    out: BufReader<ChildStdout>,
    _dir: Directory,
    pub(crate) api: Api,
}
impl Relay {
    pub(crate) fn start(mode: &str) -> Self {
        let mut child = Command::new("python3")
            .args(["tests/rust_relay.py", mode])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .unwrap();
        let mut out = BufReader::new(child.stdout.take().unwrap());
        let mut origin = String::new();
        out.read_line(&mut origin).unwrap();
        let url = url::Url::parse(origin.trim()).expect("synthetic server URL");
        assert_eq!(url.host_str(), Some("localhost"));
        let dir = Directory::new();
        store::write(&dir.0.join("native-auth.json"), &json!({"access_token":"synthetic-access","refresh_token":"synthetic-refresh","expires_at":api::now()+300.}), 16384).unwrap();
        let api = Api::new(dir.0.clone()).unwrap().loopback(url);
        Self {
            child,
            out,
            _dir: dir,
            api,
        }
    }
    pub(crate) fn prompt_count(mut self) -> usize {
        self.child.stdin.take().unwrap().write_all(b"\n").unwrap();
        let mut n = String::new();
        self.out.read_line(&mut n).unwrap();
        assert!(self.child.wait().unwrap().success());
        n.trim().parse().unwrap()
    }
}
impl Drop for Relay {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}
#[test]
fn storage_and_legacy_preferences() {
    let dir = Directory::new();
    let file = dir.0.join("preferences.json");
    let old = json!({"theme":"light","language":"zh","send_key":"ctrl_enter","input_method":"pinyin","display_mode":"detailed","session_modes":{"[\"d\",\"s\"]":"compact"}});
    store::write(&file, &old, 32768).unwrap();
    let mut prefs = store::Preferences::load(file.clone());
    assert!(prefs.zh());
    assert_eq!(prefs.data, old);
    prefs.set("language", json!("en")).unwrap();
    assert!(!prefs.zh());
    assert_eq!(file.metadata().unwrap().permissions().mode() & 0o777, 0o600);
    assert!(store::write(&file, &json!({"x":"a".repeat(50)}), 20).is_err());
    assert_eq!(
        store::read(&file, 32768).unwrap().unwrap()["theme"],
        "light"
    );
}
#[test]
fn official_oauth_paths_and_text() {
    assert!(api::verify_url("https://auth.kimi.com/device?code=DEMO").is_ok());
    for url in [
        "https://kimi.com.example.invalid/",
        "https://name@kimi.com/",
        "https://kimi.com:444/",
        "http://kimi.com/",
    ] {
        assert!(api::verify_url(url).is_err());
    }
    assert!(api::id("..").is_err());
    assert_eq!(api::id("a/b").unwrap(), "a%2Fb");
    assert_eq!(
        text::clean("Hi\u{202e}\u{00ad}\u{2060}世\u{200d}界\n", 32),
        "Hi世\u{200d}界\n"
    );
    assert!(directories::absolute("/x\u{2068}/y").is_err());
    assert_eq!(
        directories::absolute(r"C:\dir\..\Project").unwrap(),
        r"C:\Project"
    );
    assert_eq!(
        directories::absolute(r"\\host\share\aa\..\bb").unwrap(),
        r"\\host\share\bb"
    );
    let listing = json!({"path":"/d","parent":"/","entries":[{"is_dir":true,"name":".hide","path":"/d/.hide"},{"is_dir":true,"name":"src","path":"/d/src"}]});
    assert_eq!(
        directories::Listing::parse(&listing, false)
            .unwrap()
            .rows
            .len(),
        1
    );
    assert_eq!(
        directories::Listing::parse(&listing, true)
            .unwrap()
            .rows
            .len(),
        2
    );
}
#[test]
fn editing_and_physical_matrix() {
    let mut keys = Keyboard::default();
    keys.decode(42, 1);
    assert_eq!(keys.decode(44, 1).unwrap().key, Key::Char('Z'));
    keys.decode(42, 0);
    assert_eq!(keys.decode(46, 1).unwrap().key, Key::Char('c'));
    assert_eq!(keys.decode(86, 1).unwrap().key, Key::Char('\\'));
    keys.decode(29, 1);
    assert!(keys.decode(57, 2).unwrap().ctrl);
    keys.decode(29, 0);
    assert!(!keys.decode(57, 0).unwrap().ctrl);
    let mut ed = Editor::default();
    ed.set("你😀".into());
    ed.left();
    ed.insert("好");
    ed.erase(false);
    assert_eq!(ed.body, "你好");
}
#[test]
fn history_and_live_overlap() {
    let mut c = Conversation::new("s");
    let t = "turn";
    let base = json!({"type":"transcript.reset","session_id":"s","payload":{"agent_id":"main","seq":10,"snapshot":{"items":[{"kind":"turn","turnId":t,"steps":[{"stepId":"p","frames":[{"kind":"text","role":"assistant","frameId":"i","text":"你😀"}]}]}]}}});
    c.apply(&base).unwrap();
    let checkpoint = c.checkpoint();
    let mut history = Timeline::default();
    let mut v = base["payload"]["snapshot"].clone();
    v["agent_id"] = json!("main");
    v["has_more"] = json!(false);
    history
        .page(
            conversation::history_page(&v, Dialect::Transcript).unwrap(),
            &checkpoint,
        )
        .unwrap();
    let append = |seq, offset, tail| json!({"session_id":"s","type":"transcript.ops","payload":{"agent_id":"main","seq":seq,"ops":[{"op":"append","target":{"type":"frame","turnId":t,"stepId":"p","frameId":"i"},"offset":offset,"text":tail}]}});
    c.apply(&append(11, 3, "好")).unwrap();
    c.apply(&append(12, 3, "好")).unwrap();
    assert_eq!(history.merged(&c)[0].body, "你😀好");
    assert!(c.apply(&append(13, 7, "x")).is_err());
    c.offline();
    assert!(!c.synced && c.pending.is_empty());
}
#[test]
fn latest_read_repairs_a_partial_reply_without_rewinding_live_text_or_history() {
    let mut live = Conversation::new("s");
    let turn = |id: &str, ordinal, text: &str| {
        json!({
            "turn_id":id, "ordinal":ordinal, "status":"ended",
            "items":[{"type":"assistant_message","item_id":"a","text":text}]
        })
    };
    let page = |turns: Value, more| {
        conversation::history_page(
            &json!({"turns":turns,"has_more":more}),
            Dialect::Conversation,
        )
        .unwrap()
    };
    let mut history = Timeline::default();
    history
        .page(
            page(json!([turn("old", 1, "old")]), true),
            &live.checkpoint(),
        )
        .unwrap();
    live.apply(&json!({"type":"turns","session_id":"s","turns":[turn("middle", 2, "middle"),turn("new", 3, "start")]})).unwrap();
    let checkpoint = live.checkpoint();
    let complete = || page(json!([turn("new", 3, "start finish")]), false);
    history.refresh_latest(complete(), &checkpoint).unwrap();
    history.refresh_latest(complete(), &checkpoint).unwrap();
    let contents = |h: &Timeline, c: &Conversation| {
        h.merged(c).into_iter().map(|e| e.body).collect::<Vec<_>>()
    };
    assert_eq!(contents(&history, &live), ["old", "middle", "start finish"]);
    assert!(history.more);
    assert_eq!(history.cursor, Some(json!(1)));
    live.apply(&json!({"type":"item.delta","session_id":"s","turn_id":"new","item_id":"a","field":"text","delta":" a new update"})).unwrap();
    history.refresh_latest(complete(), &checkpoint).unwrap();
    assert_eq!(contents(&history, &live)[2], "start a new update");
    let mut with_reasoning = turn("new", 3, "start finish");
    with_reasoning["items"].as_array_mut().unwrap().insert(
        0,
        json!({"type":"reasoning","item_id":"r","text":"a missed middle item"}),
    );
    history
        .refresh_latest(page(json!([with_reasoning]), false), &checkpoint)
        .unwrap();
    assert_eq!(
        contents(&history, &live),
        [
            "old",
            "middle",
            "a missed middle item",
            "start a new update"
        ]
    );
    live.offline();
    assert!(!live.snapshot(&history).synced);
}
#[test]
fn model_configuration_preserves_unknown_and_patches_only_changes() {
    let cat = json!({"items":[{"model":"known","capabilities":["thinking"],"support_efforts":["low","high"]}]});
    let status = json!({"model":"legacy","thinking_level":"custom","permission":"manual"});
    let mut o = Options::new(&cat, &json!({}), Some(&status)).unwrap();
    assert!(o.patch().as_object().unwrap().is_empty());
    o.set(2, "auto").unwrap();
    assert_eq!(o.patch(), json!({"permission_mode":"auto"}));
    o.set(0, "known").unwrap();
    assert!(o.patch()["thinking"].is_string());
    assert!(o.set(1, "invalid").is_err());
}
async fn streamed(mode: &str, expected: &str) {
    let server = Relay::start(mode);
    server.api.exchange().await.unwrap();
    let (live, mut rx) = Live::new("s");
    let handle = tokio::spawn(live::run(
        server.api.clone(),
        "d".into(),
        "s".into(),
        live.clone(),
        false,
    ));
    tokio::time::timeout(Duration::from_secs(8), async {
        loop {
            rx.changed().await.unwrap();
            let snap = rx.borrow_and_update();
            if snap.synced
                && snap.rows.iter().any(|e| e.body.contains(expected))
                && snap.rows.iter().any(|e| e.body == "answer 3")
            {
                break;
            }
        }
    })
    .await
    .expect("reconnected stream and REST page");
    assert!(live.check("s").is_ok());
    assert!(live.check("another").is_err());
    handle.abort();
    let _ = handle.await;
}
#[tokio::test]
async fn modern_ws_reconnect_and_history() {
    streamed("modern", "你好世界2").await;
}
#[tokio::test]
async fn transcript_ws_reconnect_and_history() {
    streamed("transcript", "你好😀世界2").await;
}
#[tokio::test]
async fn fallback_ws_subscription() {
    streamed("fallback", "你好😀世界2").await;
}
#[tokio::test]
async fn legacy_ws_subscription() {
    streamed("legacy", "你好世界2").await;
}
#[tokio::test]
async fn flat_heartbeat_and_missing_reply_recover_in_the_open_session() {
    let server = Relay::start("flat-gap");
    server.api.exchange().await.unwrap();
    let (live, mut rx) = Live::new("s");
    let task = tokio::spawn(live::run(
        server.api.clone(),
        "d".into(),
        "s".into(),
        live.clone(),
        false,
    ));
    tokio::time::timeout(Duration::from_secs(6), async {
        while !rx.borrow_and_update().synced {
            rx.changed().await.unwrap();
        }
    })
    .await
    .unwrap();
    server
        .api
        .request(
            &Api::sid("d", "s", "/prompts").unwrap(),
            Some(&json!({"content":[{"type":"text","text":"demo 456"}],"prompt_id":"fixture"})),
            true,
        )
        .await
        .unwrap();
    live.submitted();
    let mut saw_working = false;
    tokio::time::timeout(Duration::from_secs(28), async {
        loop {
            rx.changed().await.unwrap();
            let snap = rx.borrow_and_update();
            saw_working |= snap.state == "工作中";
            if snap.state == "已停止"
                && snap
                    .rows
                    .last()
                    .is_some_and(|r| r.body == "recovered answer")
            {
                break;
            }
        }
    })
    .await
    .unwrap();
    assert!(saw_working);
    task.abort();
    let _ = task.await;
    assert_eq!(server.prompt_count(), 1);
}
#[tokio::test]
async fn empty_session_requires_accepted_subscription_and_empty_rest() {
    for mode in ["refused", "pending", "empty"] {
        let server = Relay::start(mode);
        server.api.exchange().await.unwrap();
        let (live, mut rx) = Live::new("s");
        let handle = tokio::spawn(live::run(
            server.api.clone(),
            "d".into(),
            "s".into(),
            live.clone(),
            false,
        ));
        if mode == "empty" {
            tokio::time::timeout(Duration::from_secs(4), async {
                while !rx.borrow_and_update().synced {
                    rx.changed().await.unwrap();
                }
            })
            .await
            .unwrap();
            live.check("s").unwrap();
            server
                .api
                .request(
                    &Api::sid("d", "s", "/prompts").unwrap(),
                    Some(&json!({"content":[{"type":"text","text":"demo 456"}]})),
                    true,
                )
                .await
                .unwrap();
            tokio::time::timeout(Duration::from_secs(4), async {
                while !rx
                    .borrow_and_update()
                    .rows
                    .iter()
                    .any(|e| e.body.contains("first reply"))
                {
                    rx.changed().await.unwrap();
                }
            })
            .await
            .unwrap();
        } else {
            tokio::time::sleep(Duration::from_millis(400)).await;
            assert!(live.check("s").is_err());
            if mode == "refused" {
                assert!(handle.is_finished());
            }
        }
        handle.abort();
        let _ = handle.await;
    }
}
#[tokio::test]
async fn device_code_exchange_and_no_write_replay() {
    let server = Relay::start("unauthorized");
    let api = &server.api;
    let flow = api.begin_login().await.unwrap();
    assert_eq!(flow["user_code"], "DEMO-ONLY");
    api.finish_login(&flow).await.unwrap();
    assert_eq!(api.devices().await.unwrap()[0]["alias"], "Demo");
    assert!(api.request("/redirect", None, false).await.is_err());
    let v: Value = json!({"content":[{"type":"text","text":"demo 456"}]});
    assert!(api
        .request(&Api::sid("d", "s", "/prompts").unwrap(), Some(&v), true)
        .await
        .is_err());
    api.logout().await.unwrap();
    assert!(!api.signed_in().await);
    assert_eq!(server.prompt_count(), 1);
}

#[test]
fn approval_must_still_match_the_displayed_request() {
    let (live, _) = Live::new("s");
    let shown = json!({"interaction_id":"demo","kind":"approval","request":{"tool_name":"Demo","action":"Synthetic example","expires_at":"2099-01-01T00:00:00Z"}});
    let mut changed = shown.clone();
    changed["request"]["action"] = json!("different");
    let mut st = live.state.lock().unwrap();
    st.model.synced = true;
    st.model.pending = vec![shown.clone()];
    drop(st);
    assert!(live.check_approval("s", &shown, true).is_ok());
    assert!(live.check_approval("s", &changed, true).is_err());
    let mut old = shown.clone();
    old["request"]["expires_at"] = json!("2000-01-01T00:00:00Z");
    live.state.lock().unwrap().model.pending = vec![old.clone()];
    assert!(live.check_approval("s", &old, true).is_err());
    live.state.lock().unwrap().model.offline();
    assert!(live.check_approval("s", &shown, true).is_err());
}
