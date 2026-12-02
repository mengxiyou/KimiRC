use serde_json::{json, Value};
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};

pub const APP: &str = "kimi-remote";

pub fn directory(kind: &str, fallback: &str) -> io::Result<PathBuf> {
    let absolute = |key: &str| {
        std::env::var_os(key)
            .map(PathBuf::from)
            .filter(|p| p.is_absolute())
    };
    let base = absolute(kind)
        .or_else(|| absolute("HOME").map(|p| p.join(fallback)))
        .ok_or_else(|| io::Error::other("缺少可用的用户目录，无法保存应用资料"))?;
    let dir = base.join(APP);
    fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(&dir)?;
    if dir.metadata()?.permissions().mode() & 0o777 != 0o700 {
        fs::set_permissions(&dir, fs::Permissions::from_mode(0o700))?;
    }
    Ok(dir)
}

pub fn config() -> io::Result<PathBuf> {
    directory("XDG_CONFIG_HOME", ".config")
}

pub fn read(path: &Path, limit: usize) -> io::Result<Option<Value>> {
    let fd = match OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
    {
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
        result => result?,
    };
    let meta = fd.metadata()?;
    if !meta.is_file() || meta.len() > limit as u64 {
        return Err(io::Error::other("本地文件格式无效"));
    }
    if meta.permissions().mode() & 0o777 != 0o600 {
        fd.set_permissions(fs::Permissions::from_mode(0o600))?;
    }
    let mut buffer = Vec::new();
    fd.take(limit as u64 + 1).read_to_end(&mut buffer)?;
    if buffer.len() > limit {
        return Err(io::Error::other("本地文件过大"));
    }
    let data: Value =
        serde_json::from_slice(&buffer).map_err(|_| io::Error::other("本地文件格式无效"))?;
    if !data.is_object() {
        return Err(io::Error::other("本地文件格式无效"));
    }
    Ok(Some(data))
}

pub fn write(path: &Path, data: &Value, limit: usize) -> io::Result<()> {
    let dir = path.parent().ok_or_else(|| io::Error::other("无效路径"))?;
    let bytes = serde_json::to_vec(data)?;
    if bytes.len() > limit {
        return Err(io::Error::other("本地文件过大"));
    }
    let temp = dir.join(format!(".tmp-{}", nonce()?));
    let mut file = OpenOptions::new()
        .create_new(true)
        .write(true)
        .mode(0o600)
        .open(&temp)?;
    let result = (|| {
        file.write_all(&bytes)?;
        file.sync_all()?;
        fs::rename(&temp, path)?;
        File::open(dir)?.sync_all()
    })();
    if result.is_err() {
        let _ = fs::remove_file(&temp);
    }
    result
}

pub fn nonce() -> io::Result<String> {
    let mut raw = [0; 16];
    getrandom::getrandom(&mut raw).map_err(|_| io::Error::other("系统随机源不可用"))?;
    Ok(raw.iter().map(|b| format!("{b:02x}")).collect())
}

pub struct Preferences {
    path: PathBuf,
    pub data: Value,
    pub memory_only: bool,
}

pub const SETTINGS: [(&str, &[&str]); 5] = [
    ("language", &["system", "zh", "en"]),
    ("theme", &["dark", "light"]),
    ("send_key", &["enter", "ctrl_enter"]),
    ("input_method", &["english", "pinyin"]),
    ("display_mode", &["compact", "detailed"]),
];

impl Preferences {
    pub fn load(path: PathBuf) -> Self {
        let mut data = read(&path, 32_768)
            .ok()
            .flatten()
            .unwrap_or_else(|| json!({}));
        for (key, choices) in SETTINGS {
            if !data[key].as_str().is_some_and(|s| choices.contains(&s)) {
                data[key] = json!(choices[0]);
            }
        }
        Self {
            path,
            data,
            memory_only: false,
        }
    }
    pub fn set(&mut self, key: &str, value: Value) -> io::Result<()> {
        let mut next = self.data.clone();
        next[key] = value;
        if !self.memory_only {
            write(&self.path, &next, 32_768)?;
        }
        self.data = next;
        Ok(())
    }
    pub fn zh(&self) -> bool {
        match self.data["language"].as_str() {
            Some("zh") => true,
            Some("en") => false,
            _ => {
                let get = |key| std::env::var(key).ok().filter(|v| !v.is_empty());
                let locale = get("LC_ALL")
                    .or_else(|| get("LC_MESSAGES"))
                    .or_else(|| get("LANG"))
                    .unwrap_or_default();
                if ["C", "POSIX"].contains(&locale.as_str()) {
                    return false;
                }
                let preferred = get("LANGUAGE").unwrap_or(locale);
                preferred
                    .split([':', '_', '.', '-'])
                    .next()
                    .is_some_and(|s| s.eq_ignore_ascii_case("zh"))
            }
        }
    }
}
