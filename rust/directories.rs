use crate::api::{string, Error, Result};
use serde_json::Value;
use std::collections::HashSet;

fn invalid() -> Error {
    Error::new("远端目录列表格式不兼容")
}
fn control(c: char) -> bool {
    crate::text::path_control(c)
}
fn pieces(s: &str) -> Result<(String, char, Vec<String>)> {
    if s.is_empty() || s.chars().count() > 2048 || s.chars().any(control) {
        return Err(invalid());
    }
    let drive = s.as_bytes().get(1) == Some(&b':') && s.as_bytes()[0].is_ascii_alphabetic();
    let unc = s.starts_with("\\\\");
    let (root, sep, tail) = if drive {
        if !matches!(s.as_bytes().get(2), Some(b'\\' | b'/')) {
            return Err(invalid());
        }
        (format!("{}\\", &s[..2]), '\\', s[3..].replace('/', "\\"))
    } else if unc {
        let normalized = s.replace('/', "\\");
        let mut segments = normalized[2..].splitn(3, '\\');
        let host = segments.next().unwrap_or("");
        let share = segments.next().unwrap_or("");
        if [host, share]
            .iter()
            .any(|v| v.is_empty() || matches!(*v, "." | ".."))
        {
            return Err(invalid());
        }
        (
            format!("\\\\{host}\\{share}\\"),
            '\\',
            segments.next().unwrap_or("").to_owned(),
        )
    } else if let Some(rest) = s.strip_prefix('/') {
        ("/".into(), '/', rest.into())
    } else {
        return Err(invalid());
    };
    let mut out: Vec<String> = Vec::new();
    for p in tail.split(sep) {
        match p {
            "" | "." => {}
            ".." => {
                out.pop();
            }
            part => out.push(part.into()),
        }
    }
    Ok((root, sep, out))
}
pub fn absolute(s: &str) -> Result<String> {
    let (root, sep, parts) = pieces(s)?;
    Ok(root + &parts.join(&sep.to_string()))
}
fn parent(s: &str) -> Result<Option<String>> {
    let (root, sep, mut p) = pieces(s)?;
    Ok(p.pop().map(|_| root + &p.join(&sep.to_string())))
}
fn comparable(s: &str) -> String {
    if s.starts_with('/') {
        s.into()
    } else {
        s.to_lowercase()
    }
}
#[derive(Clone, Default)]
pub struct Listing {
    pub path: String,
    pub parent: Option<String>,
    pub rows: Vec<(String, String)>,
    pub hidden: bool,
    pub truncated: bool,
}
impl Listing {
    pub fn home(data: &Value, sessions: &[Value]) -> Result<Self> {
        let home = absolute(string(data, "home"))?;
        let roots = data["recent_roots"].as_array().ok_or_else(invalid)?;
        let mut rows = Vec::new();
        let mut seen = HashSet::new();
        let mut anchors = Vec::new();
        let mut add = |path: String, label: String| {
            if rows.len() < 200 && seen.insert(comparable(&path)) {
                if let Ok((root, _, _)) = pieces(&path) {
                    if !anchors.contains(&root) {
                        anchors.push(root);
                    }
                }
                rows.push((label, path));
            }
        };
        for item in roots.iter().take(200) {
            let path = absolute(item.as_str().ok_or_else(invalid)?)?;
            let label = path
                .trim_end_matches(['\\', '/'])
                .rsplit(['\\', '/'])
                .next()
                .unwrap_or(&path);
            add(path.clone(), label.to_owned());
        }
        add(home, "电脑主目录".into());
        for session in sessions.iter().take(30) {
            if let Ok(path) = absolute(string(&session["metadata"], "cwd")) {
                add(path, "近期目录".into());
            }
        }
        for path in anchors {
            if rows.len() < 200 && seen.insert(comparable(&path)) {
                rows.push(("电脑根目录".into(), path));
            }
        }
        Ok(Self {
            rows,
            ..Self::default()
        })
    }
    pub fn parse(data: &Value, hidden: bool) -> Result<Self> {
        let path = absolute(string(data, "path"))?;
        let actual = parent(&path)?;
        let reference = data.get("parent").ok_or_else(invalid)?;
        let supplied = if reference.is_null() {
            None
        } else {
            Some(absolute(reference.as_str().ok_or_else(invalid)?)?)
        };
        if actual.as_deref().map(comparable) != supplied.as_deref().map(comparable) {
            return Err(invalid());
        }
        let mut rows = Vec::new();
        let mut seen = HashSet::new();
        let mut truncated = false;
        for e in data["entries"].as_array().ok_or_else(invalid)? {
            let name = string(e, "name");
            if e["is_dir"] != true
                || name.is_empty()
                || matches!(name, "." | "..")
                || name.contains(['/', '\\'])
                || name.chars().any(control)
            {
                return Err(invalid());
            }
            let child = absolute(string(e, "path"))?;
            let sep = if path.starts_with('/') { '/' } else { '\\' };
            let expect = format!("{}{sep}{name}", path.trim_end_matches(sep));
            if comparable(&child) != comparable(&expect) {
                return Err(invalid());
            }
            if (hidden || !name.starts_with('.')) && seen.insert(comparable(&child)) {
                if rows.len() == 200 {
                    truncated = true;
                    break;
                }
                rows.push((name.into(), child));
            }
        }
        Ok(Self {
            path,
            parent: actual,
            rows,
            hidden,
            truncated,
        })
    }
}
