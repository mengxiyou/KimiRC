use super::*;
use crate::input::{Input, Key, Stroke};

impl Ui {
    fn change(&mut self, which: usize, step: isize) {
        let (key, values) = SETTINGS[which];
        let old = values
            .iter()
            .position(|v| self.prefs.data[key] == *v)
            .unwrap_or(0);
        let n = (old as isize + step).rem_euclid(values.len() as isize) as usize;
        if self.prefs.set(key, json!(values[n])).is_err() {
            self.tell("设置保存失败");
        } else {
            self.choice_index = n;
            self.dirty = true;
        }
    }
    fn options_change(&mut self, step: isize) {
        if self.selected == 3 {
            self.mode = if self.mode == "compact" {
                "detailed"
            } else {
                "compact"
            }
            .into();
            self.dirty = true;
            return;
        }
        if let Some(o) = &mut self.opts {
            let list = o.choices(self.selected);
            if !list.is_empty() {
                let current = list
                    .iter()
                    .position(|v| o.selected[crate::options::FIELDS[self.selected]] == *v)
                    .unwrap_or(0);
                let n = (current as isize + step).rem_euclid(list.len() as isize) as usize;
                let _ = o.set(self.selected, &list[n]);
            }
        }
        self.dirty = true;
    }
    fn settings(&mut self) {
        self.settings_index = 0;
        self.go(Page::Settings);
    }
    fn open_setting(&mut self) {
        self.settings_index = self.selected;
        match self.selected {
            i @ 0..=4 => {
                self.choice_which = i;
                self.go(Page::Choice);
                self.selected = SETTINGS[i]
                    .1
                    .iter()
                    .position(|v| self.prefs.data[SETTINGS[i].0] == *v)
                    .unwrap_or(0);
            }
            5 => self.voice_page(),
            6 => {
                self.logout_return = Page::Settings;
                self.go(Page::Logout);
            }
            7 => self.go(Page::About),
            _ => {}
        }
    }
    fn invalidate(&mut self) {
        self.serial = self.serial.wrapping_add(1);
        self.pending = false;
        self.pending_save = false;
    }
    fn back(&mut self, worker: &Service) {
        let from = self.page;
        if matches!(from, Page::Compose | Page::Path) && !self.editor.raw().is_empty() {
            if let Some(p) = &mut self.editor.ime {
                p.update(String::new());
            }
            self.dirty = true;
            return;
        }
        if matches!(from, Page::Compose | Page::Thread) && self.voice.busy() {
            self.voice_cancel();
            self.dirty = true;
            return;
        }
        if self.pending
            && matches!(
                from,
                Page::Delete | Page::Abort | Page::Approval | Page::Compose | Page::Options
            )
        {
            return;
        }
        self.invalidate();
        match from {
            Page::Devices | Page::Login => {
                if from == Page::Login {
                    worker.post(self.serial, Job::CancelLogin);
                }
                self.tell("长按退出");
            }
            Page::Auth => {
                self.go(Page::Login);
                self.request(worker, Job::CancelLogin);
            }
            Page::Settings | Page::Account => self.go(self.home),
            Page::Choice | Page::About | Page::Voice => {
                self.voice_cancel();
                self.go(Page::Settings);
                self.selected = self.settings_index;
            }
            Page::Pair | Page::RemoveVoice => {
                self.voice_cancel();
                self.voice_page();
            }
            Page::Logout => {
                self.go(self.logout_return);
                if self.page == Page::Settings {
                    self.selected = self.settings_index;
                }
            }
            Page::Sessions => {
                self.go(Page::Devices);
                self.request(worker, Job::Devices);
            }
            Page::Thread => {
                self.voice_cancel();
                self.live = None;
                self.go(Page::Sessions);
                self.request(worker, Job::Close);
            }
            Page::Compose => {
                self.save_draft();
                self.go(Page::Thread);
                self.update_visible(false);
            }
            Page::Delete => {
                self.delete_target = None;
                self.go(Page::Sessions);
                self.selected = self.delete_index.min(self.sessions.len().saturating_sub(1));
            }
            Page::Approval | Page::Abort => {
                self.go(Page::Thread);
                self.update_visible(false);
            }
            Page::Path => self.go(Page::Directories),
            Page::Directories => {
                if let Some(path) = self.dirs.parent.clone() {
                    self.request(
                        worker,
                        Job::Browse(self.device.clone(), path, self.dirs.hidden),
                    );
                } else if !self.dirs.path.is_empty() {
                    self.request(worker, Job::Home(self.device.clone()));
                } else {
                    self.go(Page::Sessions);
                }
            }
            Page::Options => {
                if self.edit_opts {
                    self.mode = self.session_mode();
                    self.go(Page::Thread);
                    self.update_visible(false);
                } else {
                    self.go(Page::Directories);
                }
            }
        }
    }
    fn confirm(&mut self, worker: &Service) {
        match self.page {
            Page::Login => self.request(worker, Job::Login),
            Page::Devices => {
                if self.stale {
                    self.tell("正在刷新…");
                    return;
                }
                if let Some(row) = self.devices.get(self.selected) {
                    if row["status"] != "online" {
                        self.tell("设备离线");
                        return;
                    }
                    self.device = string(row, "device_id").into();
                    self.request(worker, Job::Sessions(self.device.clone(), None));
                }
            }
            Page::Sessions => {
                if self.selected >= self.sessions.len() && self.has_more {
                    let before = self.sessions.last().map(|r| string(r, "id").to_owned());
                    self.request(worker, Job::Sessions(self.device.clone(), before));
                } else if let Some(row) = self.sessions.get(self.selected) {
                    self.open_session(worker, string(row, "id").into(), false);
                }
            }
            Page::Settings => self.open_setting(),
            Page::Choice => {
                let (key, choices) = SETTINGS[self.choice_which];
                if let Some(val) = choices.get(self.selected) {
                    if self.prefs.set(key, json!(val)).is_err() {
                        self.tell("设置保存失败");
                        return;
                    }
                }
                self.go(Page::Settings);
                self.selected = self.settings_index;
            }
            Page::Directories => {
                if let Some((_, path)) = self.dirs.rows.get(self.selected) {
                    self.request(
                        worker,
                        Job::Browse(self.device.clone(), path.clone(), self.dirs.hidden),
                    );
                }
            }
            Page::Thread => {
                self.follow = false;
                if self.selected == 0 {
                    if self.snap.more || self.snap.history_failed {
                        self.more_requested = true;
                        self.request(worker, Job::More);
                    }
                    return;
                }
                if let Some(row) = self.visible.get(self.selected - 1) {
                    let key = row.key.clone();
                    if !self.expanded.remove(&key) {
                        self.expanded.insert(key.clone());
                        self.offsets.entry(key.clone()).or_insert(0);
                        if row.clipped && self.snap.synced {
                            self.requested_entry = Some(key.clone());
                            self.request(
                                worker,
                                Job::Full(self.device.clone(), self.sid.clone(), key),
                            );
                        }
                    }
                    self.dirty = true;
                }
            }
            Page::Options => {
                if let Some(o) = &self.opts {
                    let v = o.selected.clone();
                    if self.edit_opts {
                        self.pending_save = true;
                        self.request(worker, Job::Save(self.device.clone(), self.sid.clone(), v));
                    } else {
                        self.request(
                            worker,
                            Job::Create(self.device.clone(), self.dirs.path.clone(), v),
                        );
                    }
                }
            }
            Page::Delete => {
                if let Some(row) = &self.delete_target {
                    self.request(
                        worker,
                        Job::Delete(self.device.clone(), string(row, "id").into()),
                    );
                }
            }
            Page::Abort => {
                self.request(worker, Job::Abort(self.device.clone(), self.sid.clone()));
                self.go(Page::Thread);
            }
            Page::Approval => {
                if let Some(a) = &self.approval {
                    if !self.snap.synced || !self.snap.pending.iter().any(|p| p == a) {
                        self.tell("审批已失效，请刷新");
                        return;
                    }
                    if a["kind"] != "approval"
                        || self.approved && a["request"]["tool_name"] == "ExitPlanMode"
                    {
                        self.tell("请在电脑端选择计划选项");
                        return;
                    }
                    if self.approved && self.scroll < self.last_line {
                        self.tell("先向下阅读完整内容");
                        return;
                    }
                    self.request(
                        worker,
                        Job::Respond(
                            self.device.clone(),
                            self.sid.clone(),
                            a.clone(),
                            self.approved,
                        ),
                    );
                    self.go(Page::Thread);
                }
            }
            Page::Logout => self.request(worker, Job::Logout),
            Page::Voice | Page::Pair if !self.voice.busy() => {
                self.qr = None;
                self.qr_text.clear();
                self.go(Page::Pair);
                self.voice_start(VoiceKind::Pair);
            }
            Page::RemoveVoice => {
                if self.demo {
                    self.voice_page();
                    self.tell("离线演示不连接语音服务");
                    return;
                }
                if let Ok(dir) = crate::store::config() {
                    let file = dir.join("deepseek-auth.json");
                    if file.exists() && std::fs::remove_file(file).is_err() {
                        self.tell("设置保存失败");
                        return;
                    }
                }
                self.voice_page();
            }
            _ => {}
        }
    }
    fn thread_scroll(&mut self, direction: isize) {
        self.follow = false;
        if let Some(row) = self
            .selected
            .checked_sub(1)
            .and_then(|i| self.visible.get(i))
        {
            if self.expanded.contains(&row.key) {
                let old = self.offsets.get(&row.key).copied().unwrap_or(0);
                let end = self.last_line;
                let next = old.saturating_add_signed(direction * 4).min(end);
                self.offsets.insert(row.key.clone(), next);
                self.tell(if next == old {
                    if direction < 0 {
                        "已到开头"
                    } else {
                        "已到末尾"
                    }
                } else if direction < 0 {
                    "向前翻页"
                } else {
                    "向后翻页"
                });
                return;
            }
        }
        self.tell("先展开消息");
    }
    fn option_start(&mut self, worker: &Service, edit: bool) {
        self.edit_opts = edit;
        self.request(
            worker,
            Job::Options(self.device.clone(), edit.then(|| self.sid.clone())),
        );
    }
    fn numeric(&mut self, worker: &Service, c: char) {
        match (self.page, c) {
            (Page::Devices, '4') if self.account_supported && !self.stale => {
                self.request(worker, Job::Account)
            }
            (_, '4') => self.back(worker),
            (Page::Devices, '5') => {
                self.stale = true;
                self.status = "正在刷新…".into();
                self.request(worker, Job::Devices);
                self.dirty = true;
            }
            (Page::Sessions, '5') => self.request(worker, Job::Sessions(self.device.clone(), None)),
            (Page::Account, '5') => self.request(worker, Job::Account),
            (Page::Thread, '5') => self.latest(),
            (Page::Approval, '5') => {
                self.approved = false;
                self.dirty = true;
            }
            (Page::Directories, '5') if !self.dirs.path.is_empty() => self.request(
                worker,
                Job::Browse(
                    self.device.clone(),
                    self.dirs.path.clone(),
                    !self.dirs.hidden,
                ),
            ),
            (Page::Login, '6') => self.confirm(worker),
            (Page::Sessions, '6') => {
                self.dirs = Listing::default();
                self.request(worker, Job::Home(self.device.clone()));
            }
            (Page::Thread, '6') => self.edit(false),
            (Page::Directories, '6') if !self.dirs.path.is_empty() => {
                self.option_start(worker, false)
            }
            (Page::Options | Page::Logout, '6') => self.confirm(worker),
            (Page::Account, '6') => {
                self.logout_return = Page::Account;
                self.go(Page::Logout);
            }
            (Page::Approval, '6') => {
                if self.approval.as_ref().is_some_and(|p| {
                    p["kind"] == "approval" && p["request"]["tool_name"] != "ExitPlanMode"
                }) {
                    self.approved = true;
                    self.dirty = true;
                }
            }
            (Page::Devices | Page::Login, '7') => {
                if self.page == Page::Login && self.pending {
                    self.invalidate();
                    worker.post(self.serial, Job::CancelLogin);
                }
                self.settings();
            }
            (Page::Directories, '7') => self.edit(true),
            (Page::Thread, '7') => {
                if self.snap.synced {
                    if let Some(a) = self.snap.pending.first().cloned() {
                        self.approval = Some(a);
                        self.approved = false;
                        self.go(Page::Approval);
                        return;
                    }
                }
                self.tell("暂无待处理审批");
            }
            (Page::Thread, '8') if self.snap.synced => self.go(Page::Abort),
            (Page::Sessions, '8') => {
                if let Some(r) = self.sessions.get(self.selected).cloned() {
                    self.delete_index = self.selected;
                    self.delete_target = Some(r);
                    self.go(Page::Delete);
                }
            }
            (Page::Thread, '9') if self.snap.synced => self.option_start(worker, true),
            (Page::Thread, '0') => {
                if self.voice.busy() {
                    self.voice_cancel();
                } else if let Some(row) = self
                    .selected
                    .checked_sub(1)
                    .and_then(|i| self.visible.get(i))
                {
                    self.voice_start(VoiceKind::Speak(row.body.clone()));
                }
            }
            _ => {}
        }
    }
    fn type_text(&mut self, c: char) {
        if !self.editor.raw().is_empty() {
            if matches!(c, 'z' | 'Z' | 'c' | 'C') {
                if let Some(p) = &mut self.editor.ime {
                    p.change_page(matches!(c, 'c' | 'C'), &mut self.fonts.fonts);
                }
                return;
            }
            if let Some(n) = c.to_digit(10) {
                self.editor
                    .choose((n as usize + 9) % 10, &mut self.fonts.fonts);
                return;
            }
        }
        match self.editor.letter(c) {
            Ok(true) => return,
            Err(e) => {
                self.editor.active = false;
                self.tell(&e);
            }
            _ => {}
        }
        self.editor.literal();
        self.editor.insert(&c.to_string());
    }
    fn editor_key(&mut self, worker: &Service, s: Stroke) {
        if s.key == Key::Space {
            if s.down && !s.repeat {
                if s.ctrl {
                    self.mute_space = true;
                    self.space = None;
                    if let Err(e) = self.editor.toggle() {
                        self.tell(&e);
                    }
                } else if !self.mute_space {
                    self.space = Some(Instant::now());
                    self.voice_held = false;
                }
            } else if !s.down {
                if self.mute_space {
                    self.mute_space = false;
                } else if self.voice_held {
                    self.voice.finish();
                    self.voice_held = false;
                } else if self.space.is_some() {
                    if self.editor.raw().is_empty() {
                        self.editor.insert(" ");
                    } else if self.editor.ime.as_ref().is_some_and(|p| p.count > 0) {
                        self.editor.choose(0, &mut self.fonts.fonts);
                    } else {
                        self.editor.literal();
                    }
                }
                self.space = None;
            }
            self.dirty = true;
            return;
        }
        if !s.down {
            return;
        }
        match s.key {
            Key::Enter if !s.repeat => {
                if !self.editor.raw().is_empty() {
                    if !s.ctrl {
                        self.editor.literal();
                    } else {
                        self.tell("请先确认拼音");
                    }
                } else if self.page == Page::Path {
                    match crate::directories::absolute(&self.editor.body) {
                        Ok(path) => self.request(
                            worker,
                            Job::Browse(self.device.clone(), path, self.dirs.hidden),
                        ),
                        Err(e) => self.tell(&e.message),
                    }
                } else if s.ctrl == (self.prefs.data["send_key"] == "ctrl_enter") {
                    if !self.snap.synced {
                        self.tell("会话尚未同步，请等待连接恢复");
                    } else if !self.editor.body.trim().is_empty() && !self.pending {
                        self.save_draft();
                        self.request(
                            worker,
                            Job::Send(
                                self.device.clone(),
                                self.sid.clone(),
                                self.editor.body.clone(),
                            ),
                        );
                    }
                } else {
                    self.editor.insert("\n");
                }
            }
            Key::Backspace if !self.editor.raw().is_empty() => {
                let p = self.editor.ime.as_mut().unwrap();
                let mut s = p.raw.clone();
                s.pop();
                p.update(s);
            }
            Key::Backspace => self.editor.erase(true),
            Key::Delete => self.editor.erase(false),
            Key::Left | Key::Right | Key::PageUp | Key::PageDown
                if !self.editor.raw().is_empty() =>
            {
                self.editor.ime.as_mut().unwrap().change_page(
                    matches!(s.key, Key::Right | Key::PageDown),
                    &mut self.fonts.fonts,
                );
            }
            Key::Left => self.editor.left(),
            Key::Right => self.editor.right(),
            Key::Home => self.editor.cursor = 0,
            Key::End => self.editor.cursor = self.editor.body.len(),
            Key::Char(c) if !s.ctrl && !self.desktop => self.type_text(c),
            _ => {}
        }
        self.save_draft();
        self.dirty = true;
    }
    pub fn input(&mut self, worker: &Service, k: Input) {
        let s = match k {
            Input::Quit => {
                self.quit = true;
                return;
            }
            Input::Blur => {
                self.esc = None;
                self.nav = None;
                self.space = None;
                self.mute_space = false;
                if self.voice_held {
                    self.voice_cancel();
                }
                return;
            }
            Input::Text(text) => {
                if matches!(self.page, Page::Compose | Page::Path) {
                    for c in text.chars().filter(|c| *c != ' ' && !c.is_control()) {
                        self.type_text(c);
                    }
                    self.dirty = true;
                    self.save_draft();
                }
                return;
            }
            Input::Click(_x, y) => {
                if let Some((i, _)) = self.row_y.iter().find(|(_, top)| y >= *top && y < top + 23) {
                    self.selected = *i;
                    self.follow = false;
                    if self.page == Page::Thread && self.selected == 0 {
                        self.confirm(worker);
                    }
                    self.dirty = true;
                }
                return;
            }
            Input::Key(s) => s,
        };
        if s.key == Key::Escape {
            if s.down && !s.repeat {
                self.esc = Some(Instant::now());
            } else if !s.down && self.esc.take().is_some() {
                self.back(worker);
            }
            return;
        }
        if matches!(self.page, Page::Compose | Page::Path) {
            self.editor_key(worker, s);
            return;
        }
        if !s.down {
            if matches!(
                s.key,
                Key::Up | Key::Down | Key::Char('x' | 'X' | 'f' | 'F')
            ) {
                self.nav = None;
            }
            return;
        }
        if s.repeat {
            return;
        }
        let key = match s.key {
            Key::Char('x' | 'X') => Key::Down,
            Key::Char('f' | 'F') => Key::Up,
            Key::Char('z' | 'Z') => Key::Left,
            Key::Char('c' | 'C') => Key::Right,
            k => k,
        };
        if self.page == Page::Voice && s.ctrl && matches!(key, Key::Char('d' | 'D')) {
            self.go(Page::RemoveVoice);
            return;
        }
        match key {
            Key::Enter => self.confirm(worker),
            Key::Char(c) if c.is_ascii_digit() => self.numeric(worker, c),
            Key::Left | Key::Right if self.page == Page::Settings && self.selected < 5 => {
                self.change(self.selected, if key == Key::Right { 1 } else { -1 })
            }
            Key::Left | Key::Right if self.page == Page::Choice => {
                self.change(self.choice_which, if key == Key::Right { 1 } else { -1 });
                self.selected = self.choice_index;
            }
            Key::Left | Key::Right if self.page == Page::Options => {
                self.options_change(if key == Key::Right { 1 } else { -1 })
            }
            Key::Left if self.page == Page::Directories => self.back(worker),
            Key::Right if self.page == Page::Directories => self.confirm(worker),
            Key::Left | Key::Right | Key::PageUp | Key::PageDown if self.page == Page::Thread => {
                self.thread_scroll(if matches!(key, Key::Left | Key::PageUp) {
                    -1
                } else {
                    1
                })
            }
            Key::Up | Key::Down | Key::PageUp | Key::PageDown => {
                let end = matches!(key, Key::Down | Key::PageDown);
                let step = if end { 1 } else { -1 };
                if self.row_count() > 0 {
                    if self.page == Page::Thread {
                        self.follow = false;
                        self.update_visible(false);
                        self.nav = Some((end, Instant::now()));
                    }
                    self.selected = self
                        .selected
                        .saturating_add_signed(step)
                        .min(self.row_count() - 1);
                } else {
                    self.scroll = self
                        .scroll
                        .saturating_add_signed(
                            step * if matches!(key, Key::PageUp | Key::PageDown) {
                                5
                            } else {
                                1
                            },
                        )
                        .min(self.last_line);
                }
                self.dirty = true;
            }
            _ => {}
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sending_resumes_latest_for_replies_on_either_side_of_the_receipt() {
        let path = std::env::temp_dir().join(crate::store::nonce().unwrap());
        let prefs = Preferences::load(path.join("preferences.json"));
        let worker = Service::start(path, true);
        let mut ui = Ui::new(prefs, true, false, false);
        ui.device = "d".into();
        ui.sid = "s".into();
        let (live, rx) = crate::live::Live::new("s");
        live.demo("Earlier message");
        ui.go(Page::Thread);
        ui.reply(
            Reply {
                serial: 0,
                event: Event::Opened("d".into(), "s".into(), rx),
            },
            &worker,
        );
        ui.selected = 1;
        ui.follow = false;
        ui.edit(false);
        ui.back(&worker);
        assert_eq!(ui.selected, 1);
        assert!(!ui.follow);

        ui.edit(false);
        ui.editor.set("First prompt".into());
        ui.save_draft();
        live.demo("First prompt");
        ui.tick(&worker);
        assert!(ui.page == Page::Compose);
        assert_eq!(ui.visible[0].body, "Earlier message");
        ui.reply(
            Reply {
                serial: 0,
                event: Event::Sent("d".into(), "s".into(), "消息已发送"),
            },
            &worker,
        );
        assert!(ui.page == Page::Thread && ui.follow);
        assert_eq!(ui.selected, ui.visible.len());
        assert_eq!(ui.visible[0].body, "First prompt");
        assert!(ui.drafts.is_empty());

        ui.selected = 1;
        ui.follow = false;
        ui.edit(false);
        ui.reply(
            Reply {
                serial: 0,
                event: Event::Sent("d".into(), "s".into(), "消息已排队"),
            },
            &worker,
        );
        live.demo("Later prompt");
        ui.tick(&worker);
        assert_eq!(ui.selected, ui.visible.len());
        assert_eq!(ui.visible[0].body, "Later prompt");
    }

    #[test]
    fn cancelling_logout_restores_its_settings_row_or_account_page() {
        let path = std::env::temp_dir().join(crate::store::nonce().unwrap());
        let prefs = Preferences::load(path.join("preferences.json"));
        let mut ui = Ui::new(prefs, false, true, false);
        let worker = Service::start(path, true);

        ui.settings();
        ui.selected = 6;
        ui.open_setting();
        assert!(ui.page == Page::Logout);
        ui.back(&worker);
        assert!(ui.page == Page::Settings);
        assert_eq!(ui.selected, 6);

        ui.go(Page::Account);
        ui.numeric(&worker, '6');
        ui.back(&worker);
        assert!(ui.page == Page::Account);
    }
}
