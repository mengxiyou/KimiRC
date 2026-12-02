use super::*;
use crate::render::{Colors, HEIGHT, LINE, WIDTH};
const TOP: usize = 23;
const ROW: usize = 25;

impl Ui {
    fn menu(&self) -> Vec<(&'static str, &'static str)> {
        match self.page {
            Page::Devices => {
                if self.account_supported && !self.stale {
                    vec![("4", "账号"), ("5", "刷新"), ("7", "设置")]
                } else {
                    vec![("5", "刷新"), ("7", "设置")]
                }
            }
            Page::Login => vec![("6", "登录"), ("7", "设置"), ("ESC", "长按退出")],
            Page::Auth => vec![("", "手机扫码授权")],
            Page::Account => vec![("6", "退出登录")],
            Page::Sessions => vec![("5", "刷新"), ("6", "新建"), ("8", "删除")],
            Page::Settings => vec![("↑↓", "选择"), ("←→/ZC", "修改"), ("Enter", "进入")],
            Page::Choice => vec![("ESC", "返回"), ("←→/ZC", "选择"), ("Enter", "选择")],
            Page::Thread => vec![
                ("5", "最新"),
                ("6", "输入"),
                ("7", "审批"),
                ("8", "停止"),
                ("9", "配置"),
                (
                    "0",
                    if self.voice.busy() {
                        "停止朗读"
                    } else {
                        "朗读"
                    },
                ),
            ],
            Page::Compose | Page::Path if !self.editor.raw().is_empty() => vec![
                ("1–9/0", "选词"),
                ("←→/ZC", "翻页"),
                ("Space", "首选"),
                ("ESC", "清除"),
            ],
            Page::Compose if self.voice_held => vec![("", "松开空格停止录音"), ("ESC", "取消")],
            Page::Compose => {
                let send = self.prefs.data["send_key"] != "ctrl_enter";
                vec![
                    (if send { "Enter" } else { "Ctrl+Enter" }, "发送"),
                    (if send { "Ctrl+Enter" } else { "Enter" }, "换行"),
                    ("Ctrl+Space", "中/英"),
                    ("", "长按空格听写"),
                ]
            }
            Page::Path => vec![("Ctrl+Space", "中/英")],
            Page::Directories if self.dirs.path.is_empty() => vec![("7", "手输路径")],
            Page::Directories => vec![("5", "隐藏项"), ("6", "选定"), ("7", "手输路径")],
            Page::Options => vec![
                ("←→/ZC", "修改"),
                ("Enter", if self.edit_opts { "保存" } else { "创建" }),
            ],
            Page::Delete => vec![("ESC", "取消"), ("Enter", "删除")],
            Page::Abort => vec![("ESC", "取消"), ("Enter", "中断")],
            Page::Logout => vec![("ESC", "取消"), ("Enter", "退出登录")],
            Page::Approval => vec![
                ("5", "拒绝"),
                ("6", "允许"),
                ("Enter", "确认"),
                ("ESC", "返回"),
            ],
            Page::Voice if self.qr.is_some() => vec![("Enter", "手机填写")],
            Page::Voice => vec![("Enter", "更换密钥"), ("Ctrl+D", "移除密钥")],
            Page::Pair if !self.voice.busy() => vec![("Enter", "重试"), ("ESC", "取消")],
            Page::Pair => vec![("ESC", "取消")],
            Page::RemoveVoice => vec![("ESC", "取消"), ("Enter", "移除密钥")],
            Page::About => Vec::new(),
        }
    }
    fn title(&self) -> &'static str {
        match self.page {
            Page::Devices => "设备",
            Page::Login | Page::Auth => "登录",
            Page::Account => "账号",
            Page::Settings | Page::Choice => "设置",
            Page::About => "关于",
            Page::Sessions => "会话",
            Page::Thread => "会话详情",
            Page::Compose => "输入",
            Page::Directories => "选择目录",
            Page::Path => "手输路径",
            Page::Options => "会话配置",
            Page::Delete => "删除会话",
            Page::Abort => "中断任务",
            Page::Approval => "操作审批 · 请完整阅读",
            Page::Logout => "退出登录",
            Page::Voice | Page::Pair | Page::RemoveVoice => "DeepSeek 语音",
        }
    }
    fn setting_str(&self, i: usize, raw: &str) -> String {
        match raw {
            "zh" => "中文".into(),
            "en" => "English".into(),
            "system" => format!(
                "{} · {}",
                self.t("跟随系统"),
                if self.prefs.zh() { "中文" } else { "English" }
            ),
            "dark" => self.t("深灰"),
            "light" => self.t("白色"),
            "enter" => "Enter".into(),
            "ctrl_enter" => "Ctrl+Enter".into(),
            "pinyin" => self.t("中文拼音"),
            "english" => self.t("英文"),
            "compact" => self.t("精简"),
            "detailed" => self.t("详细"),
            _ if i == 2 => raw.into(),
            _ => self.t(raw),
        }
    }
    fn entry_title(&self, e: &Entry) -> String {
        if let Some(name) = e.title.strip_prefix("工具 · ") {
            format!("{} · {name}", self.t("工具"))
        } else {
            self.t(&e.title)
        }
    }
    fn line(&self, index: usize) -> (String, String) {
        match self.page {
            Page::Devices => {
                let d = &self.devices[index];
                let alias = d["alias"]
                    .as_str()
                    .filter(|s| !s.is_empty())
                    .unwrap_or_else(|| string(d, "device_id"));
                (
                    if self.demo {
                        self.t(alias)
                    } else {
                        alias.into()
                    },
                    self.t(if self.stale {
                        "等待刷新"
                    } else if d["status"] == "online" {
                        "● 在线"
                    } else {
                        "● 离线"
                    }),
                )
            }
            Page::Sessions if index < self.sessions.len() => {
                let s = &self.sessions[index];
                (
                    s["title"]
                        .as_str()
                        .filter(|s| !s.is_empty())
                        .unwrap_or_else(|| string(&s["metadata"], "cwd"))
                        .into(),
                    self.t(if s["busy"] == true { "工作中" } else { "" }),
                )
            }
            Page::Sessions => (self.t("更多"), String::new()),
            Page::Settings => {
                let name = [
                    "语言",
                    "主题",
                    "发送按键",
                    "默认输入法",
                    "显示模式",
                    "DeepSeek 语音",
                    "退出登录",
                    "关于",
                ][index];
                (
                    self.t(name),
                    if index < 5 {
                        self.setting_str(index, string(&self.prefs.data, SETTINGS[index].0))
                    } else {
                        String::new()
                    },
                )
            }
            Page::Choice => (
                self.setting_str(self.choice_which, SETTINGS[self.choice_which].1[index]),
                String::new(),
            ),
            Page::Directories => {
                let (label, path) = &self.dirs.rows[index];
                (
                    if matches!(label.as_str(), "电脑主目录" | "电脑根目录" | "近期目录")
                    {
                        self.t(label)
                    } else {
                        label.clone()
                    },
                    if self.dirs.path.is_empty() && label != path {
                        path.clone()
                    } else {
                        String::new()
                    },
                )
            }
            Page::Options => {
                let label = self.t(["模型", "思考强度", "权限", "显示模式"][index]);
                let value = if index == 3 {
                    self.setting_str(4, &self.mode)
                } else {
                    self.opts
                        .as_ref()
                        .map(|o| {
                            let raw = string(&o.selected, crate::options::FIELDS[index]);
                            if index == 0 {
                                o.models
                                    .iter()
                                    .find(|m| m.id == raw)
                                    .map(|m| m.label.clone())
                                    .unwrap_or_else(|| raw.into())
                            } else {
                                raw.into()
                            }
                        })
                        .unwrap_or_default()
                };
                (label, value)
            }
            Page::Thread if index == 0 => (
                self.t(if self.snap.history_failed {
                    "加载失败，重试"
                } else if self.snap.more {
                    "更多"
                } else {
                    "没有更早消息"
                }),
                String::new(),
            ),
            Page::Thread => {
                let e = &self.visible[index - 1];
                (
                    format!(
                        "{} {}  {}",
                        if self.expanded.contains(&e.key) {
                            "▼"
                        } else {
                            "▶"
                        },
                        self.entry_title(e),
                        e.body.lines().next().unwrap_or("")
                    ),
                    String::new(),
                )
            }
            _ => (String::new(), String::new()),
        }
    }
    fn copy(&self) -> String {
        match self.page {
            Page::Login => {
                self.t("KimiRC\n\n在手机或电脑上完成官方授权。\n此屏幕不需要输入账号或网址。")
            }
            Page::Devices if !self.notice.is_empty() && self.devices.is_empty() => {
                self.t(&self.notice)
            }
            Page::Devices if !self.boot_received => self.t("加载中…"),
            Page::Devices => self.t("还没有在线设备。\n请在电脑上登录同一账号并启动 kimi rc。"),
            Page::Sessions => self.t("暂无会话。\n按 6，在远端工作目录创建会话。"),
            Page::About => format!(
                "KimiRC {}\n\n{}  {}\n{}\ngithub.com/mengxiyou/KimiRC",
                env!("CARGO_PKG_VERSION"),
                self.t("作者"),
                if self.prefs.zh() {
                    "梦西游啊游"
                } else {
                    "mengxiyou"
                },
                "gzp16@163.com"
            ),
            Page::Account => self
                .account
                .as_ref()
                .map(|v| {
                    [
                        "nickname",
                        "user_id",
                        "username",
                        "email",
                        "device_count",
                        "online_count",
                    ]
                    .iter()
                    .filter_map(|k| {
                        v.get(*k).map(|v| {
                            format!(
                                "{k}  {}",
                                v.as_str()
                                    .map(str::to_owned)
                                    .unwrap_or_else(|| v.to_string())
                            )
                        })
                    })
                    .collect::<Vec<_>>()
                    .join("\n")
                })
                .unwrap_or_default(),
            Page::Directories => self.t("没有子目录"),
            Page::Delete => {
                let r = self.delete_target.as_ref().unwrap_or(&Value::Null);
                format!(
                    "{}\n{}\n\n{}",
                    r["title"]
                        .as_str()
                        .filter(|v| !v.is_empty())
                        .unwrap_or_else(|| string(r, "id")),
                    string(&r["metadata"], "cwd"),
                    self.t("删除会关闭此会话并删除历史。按 Enter 确认删除。")
                )
            }
            Page::Abort => self.t("中断当前会话的运行？\n\n按 Enter 确认中断，ESC 返回。"),
            Page::Logout => self.t("退出当前 Kimi 账号？"),
            Page::RemoveVoice => self.t("移除本机保存的 DeepSeek 密钥？"),
            Page::Approval => self
                .approval
                .as_ref()
                .map(|a| {
                    let r = &a["request"];
                    if !r.is_object() || a["kind"] != "approval" {
                        return format!(
                            "{}\n{}",
                            self.t("此交互格式不支持，请在电脑端处理。\n\n"),
                            serde_json::to_string_pretty(r).unwrap_or_default()
                        );
                    }
                    format!(
                        "{}\n{}\n\n{}",
                        string(r, "tool_name"),
                        string(r, "action"),
                        serde_json::to_string_pretty(r).unwrap_or_default()
                    )
                })
                .unwrap_or_default(),
            _ => String::new(),
        }
    }
    fn footer_lines(&mut self) -> Vec<String> {
        let mut out = vec![String::new()];
        for (key, label) in self.menu() {
            let label = self.t(label);
            let item = if key.is_empty() {
                label
            } else {
                format!("{key} {label}")
            };
            let last = out.last_mut().unwrap();
            let next = if last.is_empty() {
                item.clone()
            } else {
                format!("{last}   {item}")
            };
            if self.fonts.fonts.measure(&next) > 312 && !last.is_empty() {
                out.push(item);
            } else {
                *last = next;
            }
        }
        out
    }
    pub fn paint(&mut self) {
        let c = Colors::new(self.prefs.data["theme"] == "light");
        self.fonts.pixels.fill(c.bg);
        self.row_y.clear();
        self.fonts.rect(0, 0, WIDTH, TOP - 1, c.panel);
        self.fonts.rect(0, TOP - 1, WIDTH, 1, c.line);
        let title = self.t(self.title());
        let status = if self.page == Page::Thread {
            self.t(self.snap.state)
        } else if !self.voice_state.is_empty()
            && matches!(self.page, Page::Voice | Page::Compose | Page::Pair)
        {
            self.t(&self.voice_state)
        } else if self.page == Page::Approval {
            self.t(if self.approved { "允许" } else { "拒绝" })
        } else if self.pending {
            self.t("处理中…")
        } else if self.page == Page::Devices || self.page == Page::Login {
            self.t(&self.status)
        } else {
            String::new()
        };
        let w = self.fonts.fonts.measure(&status).min(126);
        self.fonts.text(4, 2, "KimiRC", c.brand, 55);
        self.fonts
            .text(54, 2, &format!("› {title}"), c.fg, WIDTH - w - 8);
        self.fonts.text(
            WIDTH - w - 4,
            2,
            &status,
            if self.page == Page::Devices && self.status == "连接失败" {
                c.error
            } else if self.page == Page::Thread {
                c.accent
            } else {
                c.dim
            },
            WIDTH - 2,
        );
        let footer = if !self.hint.is_empty() {
            vec![self.hint.clone()]
        } else {
            self.footer_lines()
        };
        let foot = HEIGHT - (footer.len() * LINE + 4).min(HEIGHT - TOP);
        self.fonts.rect(0, foot, WIDTH, HEIGHT - foot, c.panel);
        self.fonts.rect(0, foot, WIDTH, 1, c.line);
        for (i, line) in footer.iter().enumerate() {
            self.fonts
                .text(4, foot + 2 + i * LINE, line, c.fg, WIDTH - 4);
        }
        if matches!(self.page, Page::Auth | Page::Voice | Page::Pair) {
            let mut left = 5;
            if let Some(q) = &self.qr {
                let size = (foot - TOP - 5).min(118);
                self.fonts.qr(3, TOP + 2, size, q);
                left += size;
            }
            let lines = self.fonts.fonts.wrap(&self.qr_text, WIDTH - left - 4);
            for (i, l) in lines.iter().take((foot - TOP) / LINE).enumerate() {
                self.fonts
                    .text(left, TOP + 2 + i * LINE, l, c.fg, WIDTH - 4);
            }
        } else if matches!(self.page, Page::Compose | Page::Path) {
            let mut bottom = foot;
            let raw = self.editor.raw().to_owned();
            if !raw.is_empty() {
                bottom = bottom.saturating_sub(LINE * 2);
                self.fonts.rect(0, bottom, WIDTH, LINE * 2, c.panel);
                self.fonts.text(4, bottom, &raw, c.accent, WIDTH - 4);
                if let Some(p) = &mut self.editor.ime {
                    let (start, words) = p.current(&mut self.fonts.fonts);
                    let label = format!(
                        "{}{}{}",
                        if start > 0 { "◀ " } else { "" },
                        words.join("  "),
                        if start + words.len() < p.count {
                            " ▶"
                        } else {
                            ""
                        }
                    );
                    self.fonts.text(4, bottom + LINE, &label, c.fg, WIDTH - 4);
                }
            }
            let all = self.fonts.fonts.wrap(&self.editor.body, 310);
            let prefix = self
                .fonts
                .fonts
                .wrap(&self.editor.body[..self.editor.cursor], 310);
            let row = prefix.len() - 1;
            let max = (bottom - TOP - 3) / LINE;
            let first = (row + 1).saturating_sub(max);
            for (i, l) in all.iter().skip(first).take(max).enumerate() {
                self.fonts.text(5, TOP + 3 + i * LINE, l, c.fg, WIDTH - 4);
            }
            let caret = self
                .fonts
                .fonts
                .measure(prefix.last().map(String::as_str).unwrap_or(""));
            self.fonts.rect(
                (5 + caret).min(WIDTH - 2),
                TOP + 4 + (row - first) * LINE,
                1,
                15,
                c.accent,
            );
        } else if self.page == Page::Thread
            && self
                .selected
                .checked_sub(1)
                .and_then(|i| self.visible.get(i))
                .is_some_and(|e| self.expanded.contains(&e.key))
        {
            let e = &self.visible[self.selected - 1];
            let title = self.entry_title(e);
            self.fonts.rect(0, TOP, WIDTH, ROW, c.selected);
            self.fonts
                .text(5, TOP + 3, &format!("▼ {title}"), c.accent, WIDTH - 4);
            let max = (foot - TOP - ROW) / LINE;
            let lines = self.fonts.fonts.wrap(&e.body, 310);
            self.last_line = lines.len().saturating_sub(max);
            let first = self
                .offsets
                .get(&e.key)
                .copied()
                .unwrap_or(0)
                .min(self.last_line);
            for (i, l) in lines.iter().skip(first).take(max).enumerate() {
                self.fonts
                    .text(5, TOP + ROW + 2 + i * LINE, l, c.fg, WIDTH - 4);
            }
        } else if self.row_count() > 0 {
            let n = self.row_count();
            self.selected = self.selected.min(n - 1);
            let cap = ((foot - TOP) / ROW).max(1);
            self.list_start = self
                .list_start
                .min(self.selected)
                .max((self.selected + 1).saturating_sub(cap));
            for (i, index) in (self.list_start..n).take(cap).enumerate() {
                let y = TOP + i * ROW;
                let (l, r) = self.line(index);
                if index == self.selected {
                    self.fonts.rect(0, y, WIDTH, ROW, c.selected);
                }
                let rw = self.fonts.fonts.measure(&r).min(142);
                self.fonts.text(5, y + 3, &l, c.fg, WIDTH - rw - 9);
                let color = if self.page == Page::Devices
                    && !self.stale
                    && self.devices[index]["status"] == "online"
                {
                    c.ok
                } else {
                    c.dim
                };
                self.fonts.text(WIDTH - rw - 5, y + 3, &r, color, WIDTH - 3);
                self.fonts.rect(0, y + ROW - 1, WIDTH, 1, c.line);
                self.row_y.push((index, y));
            }
            if self.page == Page::Thread && self.visible.is_empty() {
                let t = self.t("暂无消息。按 6 输入。");
                self.fonts.text(5, TOP + ROW + 4, &t, c.dim, WIDTH - 4);
            }
        } else {
            let s = self.copy();
            let lines = self.fonts.fonts.wrap(&s, 310);
            let max = (foot - TOP - 3) / LINE;
            self.last_line = lines.len().saturating_sub(max);
            self.scroll = self.scroll.min(self.last_line);
            for (i, l) in lines.iter().skip(self.scroll).take(max).enumerate() {
                self.fonts.text(5, TOP + 3 + i * LINE, l, c.fg, WIDTH - 4);
            }
        }
        self.dirty = false;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn first_session_frame_draws_the_actual_title_glyphs() {
        let prefs = Preferences::load("/nonexistent/kimirc-test-prefs".into());
        let mut ui = Ui::new(prefs, false, false, false);
        ui.paint();
        assert!(!ui.fonts.fonts.requested_system_font());

        // Escapes keep these two CJK characters out of the build-time UI atlas.
        ui.sessions = vec![json!({"title":"\u{971c}"}), json!({"title":"\u{9e6d}"})];
        ui.go(Page::Sessions);
        ui.paint();
        assert!(ui.fonts.fonts.requested_system_font());

        let ink = |row: usize| {
            let mut mask = Vec::new();
            for y in TOP + row * ROW + 3..TOP + row * ROW + 3 + LINE {
                let line = &ui.fonts.pixels[y * WIDTH..(y + 1) * WIDTH];
                mask.extend(line[5..21].iter().map(|pixel| *pixel != line[0]));
            }
            mask
        };
        let (first, second) = (ink(0), ink(1));
        assert!(first.contains(&true) && second.contains(&true));
        assert_ne!(first, second, "distinct titles drew the same placeholder");
        let initial = ui.fonts.pixels.clone();
        ui.paint();
        assert_eq!(initial, ui.fonts.pixels);
    }

    #[test]
    fn menus_fit_and_startup_uses_the_embedded_font() {
        let mut prefs = Preferences::load("/nonexistent/kimirc-test-prefs".into());
        prefs.memory_only = true;
        let mut ui = Ui::new(prefs, false, false, false);
        for lang in ["en", "zh"] {
            for theme in ["light", "dark"] {
                ui.prefs.set("language", json!(lang)).unwrap();
                ui.prefs.set("theme", json!(theme)).unwrap();
                for page in [
                    Page::Devices,
                    Page::Login,
                    Page::Account,
                    Page::Settings,
                    Page::Thread,
                    Page::Compose,
                    Page::Directories,
                    Page::Options,
                    Page::Approval,
                    Page::Delete,
                    Page::Voice,
                    Page::Pair,
                ] {
                    ui.page = page;
                    let lines = ui.footer_lines();
                    assert!(lines.len() <= 2, "{lang} {lines:?}");
                    assert!(lines.iter().all(|l| ui.fonts.fonts.measure(l) <= 312));
                    ui.paint();
                    assert_eq!(ui.fonts.pixels.len(), 320 * 170);
                }
            }
        }
        assert!(
            !ui.fonts.fonts.requested_system_font(),
            "startup labels must render without reading the CJK font"
        );
    }
}
