"""Keyboard controls for DeepSeek setup, reading a message and draft dictation."""
from gi.repository import Gdk, Gtk, Pango

from appearance import qr_widget
from i18n import t
from text_safety import is_disallowed_control


class VoiceControls:
    def __init__(self, window):
        self.window = window
        self.serial = 0
        self.action = None
        self.context = None
        self.held = False

    def key_store(self):
        from deepseek_voice import DeepSeekKeyStore
        return DeepSeekKeyStore()

    def show_setup(self):
        from deepseek_voice import KEY_PAGE
        w = self.window
        try:
            connected = not w.demo and self.key_store().path.is_file()
        except (OSError, RuntimeError):
            connected = False
        w.clear("deepseek", t("DeepSeek 语音"), "voice_connected" if connected else "voice_setup")
        w.set_status(t("已配置") if connected else t("未配置"), "online" if connected else "accent")
        if connected:
            self.setup_body(None, t("已绑定，可朗读和听写。\n按 Enter 可用手机更换密钥。"))
        else:
            self.setup_body(KEY_PAGE, t("① 扫码创建并复制 Key\n\n② 按 Enter 显示手机填写码"))

    def setup_body(self, url, text):
        w = self.window
        for child in w.body.get_children():
            child.destroy()
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        if url:
            row.pack_start(qr_widget(url, 123), False, False, 0)
        hint = Gtk.Label(label=text)
        hint.set_xalign(0)
        hint.set_line_wrap(True)
        hint.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        hint.set_width_chars(1)
        hint.set_max_width_chars(18 if url else 32)
        row.pack_start(hint, True, True, 0)
        w.body.pack_start(row, True, True, 0)
        w.body.show_all()

    def begin(self, action, value=None):
        w = self.window
        self.serial += 1
        self.context = w.draft_key() if action in ("speak", "record") else None
        if not w.controller.voice_command(action, self.serial, value):
            w.set_status(t("语音服务未就绪"), "error")
            return
        self.action = action
        if action == "speak":
            w.footer.set_menu("thread_voice")
        elif action == "record":
            w.editor.set_editable(False)
            w.set_status(t("准备录音"), "warning")
            w.footer.set_menu("dictating")
        elif action == "pair":
            w.set_status(t("正在生成二维码"), "accent")
            w.footer.set_menu("voice_pair")
            self.setup_body(None, t("正在生成二维码"))

    def cancel(self, restore=True):
        if not self.action:
            return
        self.window.controller.voice_command("cancel", self.serial)
        self.serial += 1
        self.end(restore)

    def end(self, restore=True):
        w = self.window
        self.action = self.context = None
        if not restore:
            return
        if w.page == "thread":
            w.footer.set_menu("thread")
        elif w.page == "compose" and w.editor:
            w.editor.set_editable(True)
            w.editor.grab_focus()
            w.update_ime_label()

    def leaving(self, page):
        if self.action and not (page == self.window.page == "thread" and self.action == "speak"
                                and self.window.session and self.window.device
                                and self.context == self.window.draft_key()):
            self.cancel(restore=False)

    def read_selected(self):
        w = self.window
        if self.action:
            self.cancel()
            return
        folds = w.live_folds
        item = folds.entries[folds.index] if folds.entries else None
        if not item or item.get("action") or not item.get("text", "").strip():
            w.footer.show_hint(t("请先选中一条消息"))
            return
        if item.get("clipped") and item["id"] not in folds.expanded:
            w.footer.show_hint(t("请先展开并加载正文"))
            return
        w.manual_reading()
        self.begin("speak", item["text"])

    def finish_record(self):
        if self.window.controller.voice_command("finish", self.serial):
            self.recognizing()
        else:
            self.end()
            self.window.set_status(t("语音服务未就绪"), "error")

    def handle_key(self, key, ctrl):
        w = self.window
        enter = key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter)
        if w.page == "deepseek":
            if not ctrl and key == Gdk.KEY_4:
                w.back()
                return True
            if self.action:
                return True
            if enter:
                self.begin("pair", w.preferences.resolved_language)
            elif ctrl and key in (Gdk.KEY_d, Gdk.KEY_D):
                w.show_text(t("删除本机保存的 DeepSeek 密钥？"), "voice_remove", "deepseek_remove", t("移除密钥"))
            return True
        if w.page == "deepseek_remove" and enter:
            try:
                if not w.demo:
                    self.key_store().clear()
                self.show_setup()
            except (OSError, RuntimeError):
                w.set_status(t("密钥移除失败"), "error")
            return True
        if w.page == "thread" and key == Gdk.KEY_0 and not ctrl:
            if not self.held:
                self.held = True
                self.read_selected()
            return True
        return True if self.action and w.page == "compose" else None

    def recognizing(self):
        self.action = "recognizing"
        self.window.set_status(t("正在识别"), "warning")
        self.window.footer.set_menu("recognizing")

    def event(self, event):
        w = self.window
        if not self.action or event["token"] != self.serial:
            return
        if self.context and (not w.device or not w.session or self.context != w.draft_key()):
            self.cancel(restore=False)
            return
        state = event["state"]
        if state == "pair_ready":
            pin = event["fingerprint"][:16]
            grouped = " ".join(pin[i:i + 4] for i in range(0, len(pin), 4))
            self.setup_body(event["url"], t("同一 Wi-Fi 扫码粘贴 Key\n5 分钟内有效\n\n证书 SHA-256 开头") + "\n" + grouped)
            w.set_status(t("等手机填写"), "accent")
            return
        if state == "pair_verifying":
            w.set_status(t("正在验证"), "warning")
            return
        if state == "pair_retry":
            w.set_status(t("请在手机重试"), "error")
            w.footer.show_hint(t(event["message"]), duration=4500)
            return
        if state == "recording":
            if self.action == "record":
                w.set_status(t("正在录音"), "warning")
            return
        if state == "recognizing":
            self.recognizing()
            return
        pairing = self.action == "pair"
        self.end()
        if state == "verified":
            self.show_setup()
            w.set_status(t("已验证"), "online")
        elif state == "error":
            if pairing:
                w.clear("deepseek", t("DeepSeek 语音"), "voice_setup")
                self.setup_body(None, t(event["message"]))
                w.set_status(t("绑定已结束"), "error")
                return
            w.set_status(t("语音提示"), "error")
            w.footer.show_hint(t(event["message"]), duration=4500)
        elif state == "text" and w.page == "compose" and w.editor:
            text = "".join(c for c in event["text"] if not is_disallowed_control(c))
            buffer = w.editor.get_buffer()
            selection = buffer.get_selection_bounds()
            replaced = selection[1].get_offset() - selection[0].get_offset() if selection else 0
            # Inserting text also commits any unfinished pinyin literally ahead of it.
            preedit = len(w.ime.raw) if w.ime else 0
            space = 8192 - buffer.get_char_count() + replaced - preedit
            if not text or space <= 0:
                w.footer.show_hint(t("草稿未插入新文字"))
                return
            w.insert_editor_text(text[:space])
            w.footer.show_hint(t("听写已插入") if len(text) <= space else t("草稿已满，听写已截短"))
