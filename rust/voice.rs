mod audio;
mod pair;
pub(crate) mod pulse;

use crate::store;
use futures_util::StreamExt;
use reqwest::{Client, Response};
use serde_json::{json, Value};
use std::{sync::mpsc, time::Duration};
use tokio::sync::oneshot;

pub const KEY_PAGE: &str = "https://platform.deepseek.com/api_keys";
const API: &str = "https://api.deepseek.com";
const NETWORK: &str = "语音连接中断，请重试";
const BAD_DATA: &str = "DeepSeek 响应格式异常";
type Result<T> = std::result::Result<T, &'static str>;
pub enum VoiceKind {
    Speak(String),
    Record,
    Pair,
}
pub enum VoiceEvent {
    Pair(String, String),
    State(String),
    Text(String),
    Finished,
    Error(String),
}

struct Task {
    events: mpsc::Receiver<VoiceEvent>,
    cancel: oneshot::Sender<()>,
    finish: Option<oneshot::Sender<()>>,
}
#[derive(Default)]
pub struct Voice {
    task: Option<Task>,
}
impl Voice {
    pub fn busy(&self) -> bool {
        self.task.is_some()
    }
    pub fn cancel(&mut self) {
        if let Some(task) = self.task.take() {
            let _ = task.cancel.send(());
        }
    }
    pub fn finish(&mut self) {
        if let Some(signal) = self.task.as_mut().and_then(|t| t.finish.take()) {
            let _ = signal.send(());
        }
    }
    pub fn begin(&mut self, kind: VoiceKind, zh: bool) {
        self.cancel();
        let (send, events) = mpsc::sync_channel(8);
        let (cancel, stop) = oneshot::channel();
        let (end, finish) = oneshot::channel();
        self.task = Some(Task {
            events,
            cancel,
            finish: Some(end),
        });
        std::thread::spawn(move || {
            let result = tokio::runtime::Builder::new_current_thread()
                .enable_all()
                .build();
            let Ok(rt) = result else {
                let _ = send.try_send(VoiceEvent::Error(NETWORK.into()));
                return;
            };
            let outcome = rt.block_on(async {
                tokio::select! { biased;
                    _ = stop => return None,
                    outcome = run(kind, zh, &send, finish) => Some(outcome),
                }
            });
            if let Some(result) = outcome {
                let event = match result {
                    Ok(()) => VoiceEvent::Finished,
                    Err(e) => VoiceEvent::Error(e.into()),
                };
                let _ = send.send(event);
            }
        });
    }
    pub fn poll(&mut self) -> Option<VoiceEvent> {
        let task = self.task.as_ref()?;
        match task.events.try_recv() {
            Ok(e) => {
                if matches!(e, VoiceEvent::Finished | VoiceEvent::Error(_)) {
                    self.task.take();
                }
                Some(e)
            }
            Err(mpsc::TryRecvError::Disconnected) => {
                self.task.take();
                None
            }
            Err(mpsc::TryRecvError::Empty) => None,
        }
    }
}
impl Drop for Voice {
    fn drop(&mut self) {
        self.cancel();
    }
}

fn checked_key(s: &str) -> Result<&str> {
    let s = s.trim();
    if s.is_empty() || s.len() > 512 || !s.bytes().all(|b| b.is_ascii_graphic()) {
        return Err("请输入有效的 API Key");
    }
    Ok(s)
}
fn client() -> Result<Client> {
    Client::builder()
        .https_only(true)
        .redirect(reqwest::redirect::Policy::none())
        .retry(reqwest::retry::never())
        .connect_timeout(Duration::from_secs(12))
        .read_timeout(Duration::from_secs(75))
        .timeout(Duration::from_secs(1860))
        .build()
        .map_err(|_| NETWORK)
}
fn check(r: Response) -> Result<Response> {
    match r.status().as_u16() {
        200 => Ok(r),
        400 => Err("DeepSeek 无法处理这段内容"),
        401 => Err("DeepSeek 密钥无效，请在设置中更新"),
        402 => Err("DeepSeek 账户余额不足"),
        403 => Err("DeepSeek 拒绝访问，请检查密钥权限"),
        413 => Err("语音请求过长"),
        429 => Err("DeepSeek 请求过于频繁，请稍后重试"),
        _ => Err("DeepSeek 服务不可用，请稍后重试"),
    }
}
async fn json_body(r: Response) -> Result<Value> {
    let mut stream = check(r)?.bytes_stream();
    let mut bytes = Vec::new();
    while let Some(part) = stream.next().await {
        let part = part.map_err(|_| NETWORK)?;
        if bytes.len() + part.len() > 131072 {
            return Err(BAD_DATA);
        }
        bytes.extend_from_slice(&part);
    }
    let data: Value = serde_json::from_slice(&bytes).map_err(|_| BAD_DATA)?;
    if !data.is_object() {
        return Err(BAD_DATA);
    }
    Ok(data)
}
async fn verify(key: &str) -> Result<()> {
    let key = checked_key(key)?;
    let r = client()?
        .get(format!("{API}/models"))
        .bearer_auth(key)
        .timeout(Duration::from_secs(15))
        .send()
        .await
        .map_err(|_| NETWORK)?;
    let data = json_body(r).await?;
    if data["object"] != "list" || !data["data"].is_array() {
        return Err(BAD_DATA);
    }
    let path = store::config()
        .map_err(|_| "语音设备或本地密钥不可用")?
        .join("deepseek-auth.json");
    store::write(&path, &json!({"api_key":key}), 8192).map_err(|_| "语音设备或本地密钥不可用")
}
fn segments(mut text: &str) -> impl Iterator<Item = &str> {
    std::iter::from_fn(move || {
        if text.is_empty() {
            return None;
        }
        let mut end = text
            .char_indices()
            .nth(6000)
            .map(|p| p.0)
            .unwrap_or(text.len());
        if end < text.len() {
            if let Some((i, c)) = text[..end]
                .char_indices()
                .skip(3000)
                .filter(|(_, c)| "\n。！？.!? ".contains(*c))
                .last()
            {
                end = i + c.len_utf8();
            }
        }
        let (head, tail) = text.split_at(end);
        text = tail;
        Some(head)
    })
}
async fn run(
    kind: VoiceKind,
    zh: bool,
    events: &mpsc::SyncSender<VoiceEvent>,
    finish: oneshot::Receiver<()>,
) -> Result<()> {
    if matches!(kind, VoiceKind::Pair) {
        return pair::listen(zh, events).await;
    }
    let dir = store::config().map_err(|_| "语音设备或本地密钥不可用")?;
    let data = store::read(&dir.join("deepseek-auth.json"), 8192)
        .map_err(|_| "语音设备或本地密钥不可用")?
        .ok_or("请先在设置中连接 DeepSeek")?;
    let key = checked_key(data["api_key"].as_str().unwrap_or_default())?;
    let http = client()?;
    match kind {
        VoiceKind::Speak(text) => {
            let mut out = audio::Playback::open().await?;
            for part in segments(&text).filter(|p| !p.trim().is_empty()) {
                let r = http
                    .post(format!("{API}/v1/tools/tts"))
                    .bearer_auth(key)
                    .json(&json!({"text":part,"format":"pcm","filter_markdown":true}))
                    .send()
                    .await
                    .map_err(|_| NETWORK)?;
                let r = check(r)?;
                if r.headers()
                    .get("content-type")
                    .and_then(|h| h.to_str().ok())
                    .and_then(|h| h.split(';').next())
                    != Some("audio/pcm")
                {
                    return Err("DeepSeek 返回的音频格式异常");
                }
                let mut stream = r.bytes_stream();
                let mut size = 0;
                while let Some(chunk) = stream.next().await {
                    let bytes = chunk.map_err(|_| NETWORK)?;
                    size += bytes.len();
                    if size > 24000 * 2 * 1800 {
                        return Err("DeepSeek 返回的音频过长");
                    }
                    out.write(&bytes).await?;
                }
                if size == 0 || size % 2 != 0 {
                    return Err("语音播放中断，请重试");
                }
            }
            out.close().await
        }
        VoiceKind::Record => {
            let wav = audio::capture(finish, events).await?;
            let _ = events.try_send(VoiceEvent::State("正在识别".into()));
            let file = reqwest::multipart::Part::bytes(wav)
                .file_name("dictation.wav")
                .mime_str("audio/wav")
                .map_err(|_| BAD_DATA)?;
            let r = http
                .post(format!("{API}/v1/tools/asr"))
                .bearer_auth(key)
                .multipart(reqwest::multipart::Form::new().part("file", file))
                .send()
                .await
                .map_err(|_| NETWORK)?;
            let data = json_body(r).await?;
            let text = data["text"].as_str().ok_or(BAD_DATA)?.trim();
            if text.is_empty() {
                return Err("没有识别到文字");
            }
            events
                .try_send(VoiceEvent::Text(text.into()))
                .map_err(|_| NETWORK)
        }
        VoiceKind::Pair => unreachable!(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn key_and_unicode_speech_segments() {
        assert!(checked_key("token\nnext").is_err());
        assert_eq!(checked_key("  demo-key  ").unwrap(), "demo-key");
        assert!(checked_key(&"a".repeat(513)).is_err());
        let s = format!("{}。{}", "你".repeat(3900), "好".repeat(7000));
        let chunks: Vec<_> = segments(&s).collect();
        assert!(chunks.iter().all(|s| s.chars().count() <= 6000));
        assert!(chunks[0].ends_with('。'));
        assert_eq!(chunks.concat(), s);
    }
}
