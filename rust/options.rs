use crate::api::{string, Error, Result};
use serde_json::{json, Value};

pub const FIELDS: [&str; 3] = ["model", "thinking", "permission_mode"];
pub const MODES: [&str; 3] = ["manual", "yolo", "auto"];
fn invalid() -> Error {
    Error::new("会话配置格式不兼容")
}
fn word(v: &Value, n: usize) -> Result<&str> {
    v.as_str()
        .filter(|s| {
            !s.is_empty() && s.chars().count() <= n && !s.chars().any(crate::text::path_control)
        })
        .ok_or_else(invalid)
}
#[derive(Clone)]
pub struct Model {
    pub id: String,
    pub label: String,
    pub efforts: Vec<String>,
    pub default: String,
}
#[derive(Clone)]
pub struct Options {
    pub models: Vec<Model>,
    pub original: Value,
    pub selected: Value,
}
pub fn status_values(v: &Value) -> Result<Value> {
    let vals = json!({"model":word(&v["model"],256)?,"thinking":word(&v["thinking_level"],64)?,"permission_mode":word(&v["permission"],64)?});
    if !MODES.contains(&string(&vals, "permission_mode")) {
        return Err(invalid());
    }
    Ok(vals)
}
impl Options {
    pub fn new(catalog: &Value, default: &Value, status: Option<&Value>) -> Result<Self> {
        let items = catalog["items"]
            .as_array()
            .filter(|a| !a.is_empty() && a.len() <= 128)
            .ok_or_else(invalid)?;
        let mut models = Vec::<Model>::new();
        for item in items {
            let id = word(&item["model"], 256)?.to_owned();
            if models.iter().any(|m| m.id == id) {
                return Err(invalid());
            }
            let caps = item["capabilities"].as_array();
            let mut efforts = Vec::new();
            if let Some(raw) = item.get("support_efforts").filter(|v| !v.is_null()) {
                for v in raw
                    .as_array()
                    .filter(|a| a.len() <= 16)
                    .ok_or_else(invalid)?
                {
                    let v = word(v, 64)?.to_owned();
                    if !efforts.contains(&v) {
                        efforts.push(v);
                    }
                }
            }
            if caps.is_some_and(|c| c.len() > 64) {
                return Err(invalid());
            }
            let has = |feature: &str| caps.is_some_and(|c| c.iter().any(|v| v == feature));
            let always = has("always_thinking");
            let default_effort = if always || has("thinking") {
                if efforts.is_empty() {
                    efforts.push("on".into());
                }
                let def = efforts
                    .iter()
                    .find(|e| e.as_str() == string(item, "default_effort"))
                    .unwrap_or(&efforts[efforts.len() / 2])
                    .clone();
                if !always && !efforts.iter().any(|e| e == "off") {
                    efforts.insert(0, "off".into());
                }
                def
            } else {
                efforts = vec!["off".into()];
                "off".into()
            };
            let label = item
                .get("display_name")
                .filter(|v| !v.is_null())
                .map(|v| word(v, 256))
                .transpose()?
                .unwrap_or(&id)
                .to_owned();
            models.push(Model {
                id,
                label,
                efforts,
                default: default_effort,
            });
        }
        let selected = if let Some(status) = status {
            let v = status_values(status)?;
            let id = string(&v, "model");
            let e = string(&v, "thinking");
            if let Some(m) = models.iter_mut().find(|m| m.id == id) {
                if !m.efforts.iter().any(|s| s == e) {
                    m.efforts.insert(0, e.into());
                }
            } else {
                models.insert(
                    0,
                    Model {
                        id: id.into(),
                        label: id.into(),
                        efforts: vec![e.into()],
                        default: e.into(),
                    },
                );
            }
            v
        } else {
            let m = models
                .iter()
                .find(|m| m.id == string(default, "default_model"))
                .unwrap_or(&models[0]);
            let think = &default["thinking"];
            let effort = if think["enabled"] == false {
                "off"
            } else {
                string(think, "effort")
            };
            let mode =
                default["default_permission_mode"]
                    .as_str()
                    .unwrap_or(if default["yolo"] == true {
                        "yolo"
                    } else {
                        "manual"
                    });
            if !MODES.contains(&mode) {
                return Err(invalid());
            }
            json!({"model":m.id,"thinking":m.efforts.iter().find(|e|e.as_str()==effort).unwrap_or(&m.default),"permission_mode":mode})
        };
        Ok(Self {
            models,
            original: selected.clone(),
            selected,
        })
    }
    pub fn choices(&self, field: usize) -> Vec<String> {
        match field {
            0 => self.models.iter().map(|m| m.id.clone()).collect(),
            1 => self
                .models
                .iter()
                .find(|m| m.id == self.selected["model"])
                .map(|m| m.efforts.clone())
                .unwrap_or_default(),
            2 => MODES.iter().map(|s| s.to_string()).collect(),
            _ => Vec::new(),
        }
    }
    pub fn set(&mut self, field: usize, s: &str) -> Result<()> {
        if !self.choices(field).iter().any(|v| v == s) {
            return Err(invalid());
        }
        self.selected[FIELDS[field]] = json!(s);
        if field == 0 {
            let m = self.models.iter().find(|m| m.id == s).ok_or_else(invalid)?;
            if !m
                .efforts
                .iter()
                .any(|e| e == string(&self.selected, "thinking"))
            {
                self.selected["thinking"] = json!(m.default);
            }
        }
        Ok(())
    }
    pub fn apply(&mut self, v: &Value) {
        for (i, k) in FIELDS.iter().enumerate() {
            if let Some(s) = v[*k].as_str() {
                let _ = self.set(i, s);
            }
        }
    }
    pub fn patch(&self) -> Value {
        let mut patch = json!({});
        for k in FIELDS {
            if self.original[k] != self.selected[k] {
                patch[k] = self.selected[k].clone();
            }
        }
        if patch.get("model").is_some() {
            patch["thinking"] = self.selected["thinking"].clone();
        }
        patch
    }
}
