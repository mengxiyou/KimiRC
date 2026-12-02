use super::{Result, VoiceEvent};
use std::{
    env, fs,
    os::unix::fs::FileTypeExt,
    path::{Path, PathBuf},
    process::Stdio,
    sync::mpsc::SyncSender,
    time::Duration,
};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    process::{Child, ChildStdin, Command},
    sync::oneshot,
    time::timeout,
};

fn pulse_server() -> Option<String> {
    if let Ok(server) = env::var("PULSE_SERVER") {
        if !server.is_empty() {
            return Some(server);
        }
    }
    let user = PathBuf::from(format!("/run/user/{}", unsafe { libc::getuid() }));
    let runtime = env::var_os("XDG_RUNTIME_DIR")
        .map(PathBuf::from)
        .unwrap_or_else(|| user.clone());
    let pulse = env::var_os("PULSE_RUNTIME_PATH")
        .map(PathBuf::from)
        .unwrap_or_else(|| runtime.join("pulse"));
    [pulse.join("native"), user.join("pulse/native")]
        .into_iter()
        .find(|p| fs::metadata(p).is_ok_and(|m| m.file_type().is_socket()))
        .map(|p| format!("unix:{}", p.display()))
}
fn alsa_device(record: bool, proc: &Path) -> String {
    let direction = if record { "capture" } else { "playback" };
    for line in fs::read_to_string(proc.join("pcm"))
        .unwrap_or_default()
        .lines()
    {
        let Some((indices, rest)) = line.split_once(':') else {
            continue;
        };
        let Some((card, device)) = indices
            .split_once('-')
            .and_then(|(a, b)| Some((a.parse::<usize>().ok()?, b.parse::<usize>().ok()?)))
        else {
            continue;
        };
        if !rest
            .split_whitespace()
            .collect::<Vec<_>>()
            .windows(2)
            .any(|v| {
                v[0] == direction
                    && v[1]
                        .trim_end_matches(':')
                        .parse::<usize>()
                        .is_ok_and(|n| n > 0)
            })
        {
            continue;
        }
        let id = fs::read_to_string(proc.join(format!("card{card}/id"))).unwrap_or_default();
        if format!("{id}{line}")
            .to_ascii_lowercase()
            .contains("es8389")
        {
            return format!("plughw:{card},{device}");
        }
    }
    "default".into()
}
fn spawn(record: bool, pulse: Option<&str>) -> Result<Child> {
    let rate = if record { "16000" } else { "24000" };
    let mut cmd = if let Some(server) = pulse {
        let mut c = Command::new(env::current_exe().map_err(|_| "语音设备或本地密钥不可用")?);
        c.arg(if record {
            "--pulse-record"
        } else {
            "--pulse-play"
        })
        .env("PULSE_SERVER", server);
        c
    } else {
        let mut c = Command::new(if record { "arecord" } else { "aplay" });
        c.args([
            "-q",
            "-N",
            "-D",
            &alsa_device(record, Path::new("/proc/asound")),
            "-t",
            "raw",
            "-f",
            "S16_LE",
            "-c",
            "1",
            "-r",
            rate,
        ]);
        if record {
            c.args(["-d", "120"]);
        }
        c
    };
    cmd.kill_on_drop(true)
        .env("LC_ALL", "C")
        .stderr(Stdio::null())
        .stdin(if record {
            Stdio::null()
        } else {
            Stdio::piped()
        })
        .stdout(if record || pulse.is_some() {
            Stdio::piped()
        } else {
            Stdio::null()
        })
        .spawn()
        .map_err(|_| {
            if record {
                "麦克风不可用，请检查音频设备"
            } else {
                "扬声器不可用，请检查音频设备"
            }
        })
}
async fn open(record: bool) -> Result<Child> {
    if let Some(server) = pulse_server() {
        if let Ok(mut child) = spawn(record, Some(&server)) {
            let mut ready = [0];
            let marker = timeout(
                Duration::from_secs(4),
                child.stdout.as_mut().unwrap().read_exact(&mut ready),
            )
            .await;
            if matches!(marker, Ok(Ok(_))) && ready == *b"R" {
                return Ok(child);
            }
            let _ = child.kill().await;
        }
    }
    spawn(record, None)
}
pub struct Playback {
    child: Child,
    input: ChildStdin,
}
impl Playback {
    pub async fn open() -> Result<Self> {
        let mut child = open(false).await?;
        let input = child.stdin.take().ok_or("扬声器不可用，请检查音频设备")?;
        Ok(Self { child, input })
    }
    pub async fn write(&mut self, bytes: &[u8]) -> Result<()> {
        timeout(Duration::from_secs(10), self.input.write_all(bytes))
            .await
            .map_err(|_| "播放设备超时")?
            .map_err(|_| "扬声器不可用，请检查音频设备")
    }
    pub async fn close(mut self) -> Result<()> {
        drop(self.input);
        let status = timeout(Duration::from_secs(10), self.child.wait())
            .await
            .map_err(|_| "播放设备超时")?
            .map_err(|_| "语音播放中断，请重试")?;
        if status.success() {
            Ok(())
        } else {
            Err("语音播放中断，请重试")
        }
    }
}
fn wav(pcm: Vec<u8>) -> Result<Vec<u8>> {
    let len = pcm.len() as u32;
    if len == 0 || len % 2 != 0 {
        return Err("没有录到声音，请重试");
    }
    let mut wave = Vec::with_capacity(44 + pcm.len());
    wave.extend(b"RIFF");
    wave.extend((36 + len).to_le_bytes());
    wave.extend(b"WAVEfmt ");
    wave.extend(16u32.to_le_bytes());
    wave.extend(1u16.to_le_bytes());
    wave.extend(1u16.to_le_bytes());
    wave.extend(16000u32.to_le_bytes());
    wave.extend(32000u32.to_le_bytes());
    wave.extend(2u16.to_le_bytes());
    wave.extend(16u16.to_le_bytes());
    wave.extend(b"data");
    wave.extend(len.to_le_bytes());
    wave.extend(pcm);
    Ok(wave)
}
pub async fn capture(
    mut finish: oneshot::Receiver<()>,
    events: &SyncSender<VoiceEvent>,
) -> Result<Vec<u8>> {
    let mut pcm = Vec::new();
    let mut block = [0u8; 8192];
    let mut child = tokio::select! {
        biased;
        _ = &mut finish => return Err("没有录到声音，请重试"),
        result = open(true) => result?,
    };
    let mut output = child.stdout.take().ok_or("麦克风不可用，请检查音频设备")?;
    let limit = 16000 * 2 * 120;
    loop {
        let n = tokio::select! {
            biased;
            _ = &mut finish => { let _ = child.kill().await; break; }
            read = timeout(Duration::from_secs(4), output.read(&mut block)) =>
                read.map_err(|_| "录音设备超时")?.map_err(|_| "麦克风不可用，请检查音频设备")?
        };
        if n == 0 {
            if !child.wait().await.is_ok_and(|s| s.success()) {
                return Err("麦克风不可用，请检查音频设备");
            }
            break;
        }
        if pcm.is_empty() {
            let _ = events.try_send(VoiceEvent::State("正在录音".into()));
        }
        pcm.extend_from_slice(&block[..n.min(limit - pcm.len())]);
        if pcm.len() == limit {
            let _ = child.kill().await;
            break;
        }
    }
    wav(pcm)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn pcm_to_mono_wav() {
        assert!(wav(vec![]).is_err());
        assert!(wav(vec![1]).is_err());
        let w = wav(vec![1, 0, 2, 0]).unwrap();
        assert_eq!(&w[..4], b"RIFF");
        assert_eq!(&w[24..28], &16000u32.to_le_bytes());
        assert_eq!(&w[40..44], &4u32.to_le_bytes());
        assert_eq!(&w[44..], &[1, 0, 2, 0]);
    }
}
