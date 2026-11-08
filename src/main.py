#!/usr/bin/env python3
"""Native keyboard-first GTK client. No HTML renderer or browser processes."""
import argparse
from collections import OrderedDict
from datetime import datetime, timezone
import json
import os
import signal

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango

from controller import Controller
from folding import FoldState
from folded_view import FoldedView
from timeline import Timeline, MORE
from session_options import SessionOptions, FIELDS, field_label, permission_description
from pinyin_input import PinyinEngine, MAX_PINYIN
from preferences import Preferences, LANGUAGES, THEMES, SEND_KEYS
from i18n import t, set_language
from appearance import MenuBar, theme_css, tone
from app_info import VERSION, AUTHOR_NAMES, EMAIL, PROJECT_URL

class ClientWindow(Gtk.Window):
    def __init__(self, demo=False, fullscreen=False, controller=None):
        super().__init__(title="KimiRC")
        self.set_default_size(320, 170)
        self.set_size_request(320, 170)
        self.set_resizable(False)
        if os.environ.get("KIMI_REMOTE_DEVICE") == "1":
            self.set_decorated(False)
            self.connect("realize", lambda widget: widget.get_window().set_cursor(Gdk.Cursor.new_for_display(widget.get_display(), Gdk.CursorType.BLANK_CURSOR)))
        self.demo = demo
        self.preferences = Preferences()
        set_language(self.preferences.resolved_language)
        self.settings_return = "devices"
        self.controller = controller or Controller(demo=demo)
        self.page = "loading"
        self.device = self.session = None
        self.devices = []
        self.sessions = []
        self.more_sessions = False
        self.directory_catalog = []
        self.directory_data = None
        self.directory_rows = []
        self.directory_selection = 0
        self.create_path = None
        self.options = None
        self.options_session_id = None
        self.option_field = None
        self.delete_target = None
        self.delete_index = 0
        self.snapshot = dict(text="", synced=False, interactions=[], running=False)
        self.drafts = OrderedDict()
        self.ime = None
        self.chinese = False
        self.ime_page = 0
        self.ime_label = None
        self.live_folds = FoldState(follow_latest=True)
        self.history_revision = -1
        self.follow_live = True
        self.folded = None
        self.pending = None
        self.escape_timer = None
        self.escape_down = False
        self.destroyed = False
        self.scroll = self.reader = self.editor = self.listbox = None
        self.approval_id = None
        self.approval_choice = False  # Approval always opens on Reject.
        self.approval_supported = True
        self.message_return = "login"
        self.css = Gtk.CssProvider()
        self.css.load_from_data(theme_css(self.preferences.theme))
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), self.css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        settings = Gtk.Settings.get_default()
        settings.set_property("gtk-enable-animations", False)
        self.connect("destroy", self.on_destroy)
        self.connect("key-press-event", self.on_key_press)
        self.connect("key-release-event", self.on_key_release)
        self.connect("focus-out-event", self.on_focus_out)
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(root)
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        header.set_name("header")
        header.set_size_request(-1, 22)
        self.brand = Gtk.Label(label="KimiRC")
        self.brand.set_name("brand")
        header.pack_start(self.brand, False, False, 0)
        header.pack_start(Gtk.Label(label="›"), False, False, 0)
        self.title = Gtk.Label(label="KimiRC")
        self.title.set_name("title")
        self.title.set_xalign(0)
        self.title.set_ellipsize(Pango.EllipsizeMode.END)
        header.pack_start(self.title, True, True, 0)
        self.status = Gtk.Label(label=t("离线演示") if demo else t("原生客户端"))
        self.status.set_name("status")
        self.status.set_max_width_chars(13)
        self.status.set_ellipsize(Pango.EllipsizeMode.END)
        header.pack_end(self.status, False, False, 0)
        root.pack_start(header, False, False, 0)
        self.body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        root.pack_start(self.body, True, True, 0)
        self.footer = MenuBar()
        root.pack_end(self.footer, False, False, 0)
        self.show_text(t("正在连接官方远控…"), "loading", "loading")
        self.poll_timer = GLib.timeout_add(100, self.poll)
        if fullscreen:
            self.fullscreen()
        self.show_all()

    def set_status(self, text, kind=None):
        if kind is None:
            kind = "online" if text == t("在线") else "warning" if text in (t("运行中"), t("未同步"), t("等待授权"), t("处理中…")) else "offline"
        self.status.set_text(text)
        tone(self.status, kind)

    def show_settings(self, selection=0):
        self.clear("settings", t("设置"), "settings")
        self.set_status(t("即时生效"), "accent")
        language = {"zh": "中文", "en": "English"}[self.preferences.resolved_language]
        if self.preferences.language == "system":
            language = t("跟随系统 · {language}", language=language)
        theme = t("深灰") if self.preferences.theme == "dark" else t("白色")
        self.listbox = Gtk.ListBox()
        self.listbox.set_activate_on_single_click(False)
        send_key = "Enter" if self.preferences.send_key == "enter" else "Ctrl+Enter"
        for name, value in ((t("语言"), language), (t("主题"), theme), (t("发送按键"), send_key), (t("关于"), None)):
            row = Gtk.ListBoxRow()
            label = Gtk.Label(label=name + "  ·  " + value if value else name)
            label.set_xalign(0)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            row.add(label)
            self.listbox.add(row)
        self.listbox.connect("row-activated", lambda *_: self.change_setting())
        self.body.pack_start(self.listbox, False, False, 0)
        self.body.show_all()
        row = self.listbox.get_row_at_index(selection)
        self.listbox.select_row(row)
        row.grab_focus()

    def change_setting(self):
        row = self.listbox.get_selected_row()
        index = row.get_index() if row else 0
        if index == 3:
            self.show_about()
            return
        language, theme = self.preferences.language, self.preferences.theme
        send_key = self.preferences.send_key
        if index == 0:
            language = LANGUAGES[(LANGUAGES.index(language) + 1) % len(LANGUAGES)]
        elif index == 1:
            theme = THEMES[(THEMES.index(theme) + 1) % len(THEMES)]
        else:
            send_key = SEND_KEYS[(SEND_KEYS.index(send_key) + 1) % len(SEND_KEYS)]
        try:
            self.preferences.save(language, theme, send_key)
        except OSError:
            self.set_status(t("设置保存失败"), "error")
            return
        set_language(self.preferences.resolved_language)
        self.css.load_from_data(theme_css(theme))
        self.show_settings(index)

    def show_about(self):
        self.clear("about", t("关于"), "about")
        self.set_status("")
        details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=8)
        author = AUTHOR_NAMES[self.preferences.resolved_language]
        for name, value in ((t("版本"), VERSION), (t("作者"), author), (t("邮箱"), EMAIL),
                            ("GitHub", PROJECT_URL.removeprefix("https://"))):
            label = Gtk.Label(label=name + "  ·  " + value)
            label.set_xalign(0)
            details.pack_start(label, False, False, 0)
        self.body.pack_start(details, False, False, 0)
        self.body.show_all()

    def clear(self, page, title, footer):
        if self.page in ("compose", "new") and self.ime and self.ime.raw:
            self.ime.update("")
        self.page = page
        self.title.set_text(title)
        self.footer.set_menu(footer)
        self.scroll = self.reader = self.editor = self.listbox = None
        self.folded = None
        self.ime_label = None
        for widget in self.body.get_children():
            widget.destroy()

    def text_view(self, text, editable=False):
        view = Gtk.TextView()
        view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        view.set_editable(editable)
        if editable:
            # The app owns Ctrl+Space/pinyin. Avoid a desktop IM consuming it
            # before our key handler, independently of the UI/system locale.
            view.set_property("im-module", "gtk-im-context-simple")
        view.set_cursor_visible(editable)
        view.set_can_focus(editable)
        view.set_left_margin(6)
        view.set_right_margin(6)
        view.set_top_margin(4)
        view.set_bottom_margin(4)
        view.get_buffer().set_text(text)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_min_content_width(1)
        scroll.set_min_content_height(1)
        scroll.add(view)
        self.body.pack_start(scroll, True, True, 0)
        self.scroll = scroll
        self.body.show_all()
        return view

    def show_text(self, text, footer="back", page="message", title=None):
        self.clear(page, title or t("连接"), footer)
        self.reader = self.text_view(text)

    def show_login(self):
        self.pending = None
        self.set_status(t("离线演示") if self.demo else t("未登录"))
        self.show_text(t("KimiRC\n\n在手机或电脑上完成官方授权。\n此屏幕不需要输入账号或网址。"), "login", "login", t("登录"))

    def show_auth(self, event):
        import qrcode
        self.clear("auth", t("登录 Kimi"), "auth")
        if not self.demo:
            self.set_status(t("等待授权"))
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        qr = qrcode.QRCode(border=4, error_correction=qrcode.constants.ERROR_CORRECT_L)
        qr.add_data(event["url"])
        qr.make(fit=True)
        matrix = qr.get_matrix()
        area = Gtk.DrawingArea()
        area.set_size_request(108, 108)
        def draw(widget, cr):
            size = min(widget.get_allocated_width(), widget.get_allocated_height())
            scale = max(1, size // len(matrix))
            offset = (size - len(matrix) * scale) // 2
            cr.set_source_rgb(1, 1, 1)
            cr.paint()
            cr.set_source_rgb(0, 0, 0)
            for y, line in enumerate(matrix):
                for x, cell in enumerate(line):
                    if cell:
                        cr.rectangle(offset + x * scale, offset + y * scale, scale, scale)
            cr.fill()
        area.connect("draw", draw)
        row.pack_start(area, False, False, 0)
        hint = Gtk.Label(label=t("手机扫码登录\n\n授权码\n") + event["code"] + t("\n\n等待确认…"))
        hint.set_line_wrap(True)
        hint.set_max_width_chars(16)
        row.pack_start(hint, True, True, 0)
        self.body.pack_start(row, True, True, 0)
        self.body.show_all()

    def show_list(self, page, selection=0):
        devices = page == "devices"
        values = self.devices if devices else self.sessions
        self.set_status(t("演示") if self.demo else t("{count} 台", count=len(values)) if devices else t("{count} 个", count=len(values)))
        self.clear(page, t("设备") if devices else t("会话 · ") + self.device.get("alias", t("电脑")),
                   "devices" if devices else "sessions")
        if not values:
            self.reader = self.text_view(t("还没有在线设备。\n请在电脑上登录同一账号并启动 kimi rc。") if devices else t("暂无会话。\n按 6，在远端工作目录创建会话。"))
            return
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.listbox = Gtk.ListBox()
        self.listbox.set_activate_on_single_click(False)
        for item in values:
            row = Gtk.ListBoxRow()
            title = item.get("alias", item.get("device_id", t("电脑"))) if devices else (item.get("title") or t("未命名会话"))
            detail = (t("在线") if item.get("status") == "online" else t("离线")) if devices else (t("运行中") if item.get("busy") else t("空闲"))
            line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            label = Gtk.Label(label=title)
            label.set_xalign(0)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            line.pack_start(label, True, True, 0)
            state = Gtk.Label(label="● " + detail)
            tone(state, "online" if devices and item.get("status") == "online" else "offline" if devices else "warning" if item.get("busy") else "offline")
            line.pack_end(state, False, False, 0)
            row.add(line)
            self.listbox.add(row)
        if not devices and self.more_sessions:
            row = Gtk.ListBoxRow()
            row.add(Gtk.Label(label=t("下一页会话 →")))
            self.listbox.add(row)
        self.listbox.connect("row-activated", lambda *_: self.open_selected())
        scroll.add(self.listbox)
        self.body.pack_start(scroll, True, True, 0)
        self.scroll = scroll
        self.body.show_all()
        first = self.listbox.get_row_at_index(max(0, min(selection, len(values) - 1)))
        self.listbox.select_row(first)
        first.grab_focus()

    def show_delete(self):
        row = self.listbox.get_selected_row() if self.listbox else None
        if row is None or row.get_index() >= len(self.sessions):
            self.set_status(t("请先选择一个会话"))
            return
        self.delete_index = row.get_index()
        self.delete_target = dict(self.sessions[self.delete_index])
        title = self.delete_target.get("title") or t("未命名会话")
        cwd = self.delete_target.get("metadata", {}).get("cwd", "")
        body = title + ("\n" + cwd if cwd else "") + "\n\n" + t("关闭并删除远端会话及历史，无法恢复。")
        self.show_text(body, "delete", "delete", t("删除会话"))
        self.set_status(t("请确认"), "warning")

    def show_thread(self):
        self.show_activity()
        self.merge_thread()
        self.show_folded("thread", self.session.get("title") or t("会话"), self.live_folds,
                         t("暂无消息。按 6 输入。") if self.snapshot["synced"] else t("正在同步会话…"))

    def show_folded(self, page, title, state, empty):
        self.clear(page, title, page)
        if not state.entries:
            self.reader = self.text_view(empty)
            return
        self.folded = FoldedView(state, on_action=self.more_history, on_interaction=self.manual_reading)
        self.scroll = self.folded
        self.body.pack_start(self.folded, True, True, 0)
        self.body.show_all()

    def start_directory_picker(self):
        self.directory_catalog = []
        self.directory_data = None
        self.directory_selection = 0
        self.show_directories()
        self.command("directory_home")

    def show_directories(self):
        data = self.directory_data
        self.clear("directories", t("新建 · 电脑目录"),
                   "directories" if data else "directory_home")
        values = data["items"] if data else self.directory_catalog
        self.directory_rows = values
        self.set_status(t("前200项") if data and data["truncated"] else t("{count}项 含隐藏" if data["show_hidden"] else "{count}项", count=len(values)) if data else t("常用目录"))
        location = Gtk.Label(label=data["path"] if data else t("最近项目 / 电脑主目录 / 磁盘"))
        location.set_xalign(0)
        location.set_margin_start(5)
        location.set_margin_end(5)
        location.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.body.pack_start(location, False, False, 2)
        if not values:
            self.reader = self.text_view(t("没有可见子目录。\n按 6 选定当前目录。") if data else t("正在读取电脑上的常用目录…\n也可以按 7 输入完整路径。"))
            return
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.listbox = Gtk.ListBox()
        self.listbox.set_activate_on_single_click(False)
        for item in values:
            row = Gtk.ListBoxRow()
            label = Gtk.Label(label="[D] " + (item["name"] if data else item["name"] + " · " + item["path"]))
            label.set_xalign(0)
            label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            row.add(label)
            self.listbox.add(row)
        self.listbox.connect("row-activated", lambda *_: self.open_selected())
        self.listbox.connect("row-selected", lambda _, row: setattr(self, "directory_selection", row.get_index()) if row else None)
        scroll.add(self.listbox)
        self.body.pack_start(scroll, True, True, 0)
        self.scroll = scroll
        self.body.show_all()
        row = self.listbox.get_row_at_index(min(self.directory_selection, len(values) - 1))
        self.listbox.select_row(row)
        row.grab_focus()

    def browse_directory(self, path, show_hidden=None):
        if show_hidden is None:
            show_hidden = bool(self.directory_data and self.directory_data["show_hidden"])
        self.command("directory", path=path, show_hidden=show_hidden)

    def directory_up(self):
        if self.directory_data:
            if self.directory_data["parent"]:
                self.browse_directory(self.directory_data["parent"])
            else:
                self.directory_data = None
                self.directory_selection = 0
                self.show_directories()
        else:
            self.show_list("sessions")

    def confirm_directory(self):
        if not self.directory_data:
            self.set_status(t("先 Enter 进入目录"))
            return
        self.create_path = self.directory_data["path"]
        self.start_options()

    def start_options(self, session_id=None):
        if session_id is not None and not self.snapshot.get("synced"):
            self.set_status(t("会话尚未同步，请等待连接恢复"))
            return
        self.options_session_id = session_id
        self.options = None
        self.show_options()
        self.command("options", device_id=self.device["device_id"], session_id=session_id)

    def option_list(self, labels, selected, activate):
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.listbox = Gtk.ListBox()
        self.listbox.set_activate_on_single_click(False)
        for text in labels:
            row = Gtk.ListBoxRow()
            label = Gtk.Label(label=text)
            label.set_xalign(0)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            row.add(label)
            self.listbox.add(row)
        self.listbox.connect("row-activated", lambda *_: activate())
        scroll.add(self.listbox)
        self.body.pack_start(scroll, True, True, 0)
        self.scroll = scroll
        self.body.show_all()
        row = self.listbox.get_row_at_index(selected)
        self.listbox.select_row(row)
        row.grab_focus()

    def show_options(self, selected=0):
        self.clear("options", t("新建 · 会话配置") if self.options_session_id is None else t("会话配置"), "options")
        self.set_status(t("未创建") if self.options_session_id is None else t("未保存"))
        if self.options is None:
            self.reader = self.text_view(t("正在读取远端模型和会话配置…"))
            return
        self.option_list([field_label(field) + " · " + self.options.label(field) for field in FIELDS], selected, self.pick_option)

    def pick_option(self):
        if self.options is None or not self.listbox:
            return
        self.option_field = FIELDS[self.listbox.get_selected_row().get_index()]
        choices = self.options.choices(self.option_field)
        selected = choices.index(self.options.values[self.option_field])
        self.clear("option_choice", field_label(self.option_field), "option_choice")
        self.option_list([self.options.label(self.option_field, choice) for choice in choices], selected, self.choose_option)

    def choose_option(self):
        choices = self.options.choices(self.option_field)
        selected = self.listbox.get_selected_row().get_index()
        self.options.select(self.option_field, choices[selected])
        self.show_options(FIELDS.index(self.option_field))

    def confirm_options(self):
        if self.options is None:
            return
        text = self.create_path + "\n\n" if self.options_session_id is None else (self.session.get("title") or t("会话")) + "\n\n"
        text += "\n".join(field_label(field) + ": " + self.options.label(field) for field in FIELDS)
        text += "\n\n" + permission_description(self.options.values["permission_mode"])
        creating = self.options_session_id is None
        self.show_text(text, "create_confirm" if creating else "config_confirm",
                       "create_confirm" if creating else "config_confirm", t("确认新建会话") if creating else t("确认保存配置"))
        self.set_status(t("请确认"), "warning")

    def update_thread(self):
        if self.page != "thread":
            return
        follow = self.merge_thread()
        self.show_activity()
        if self.folded and self.live_folds.entries:
            self.folded.render(focus=follow)
        else:
            self.show_thread()

    def merge_thread(self):
        entries = self.snapshot.get("entries", [])
        previous = any(not item.get("action") for item in self.live_folds.entries)
        changed_page = self.snapshot.get("history_revision", 0) != self.history_revision
        selected_more = self.live_folds.selected == MORE
        follow = self.live_folds.replace(entries, allow_follow=self.follow_live and not changed_page and not selected_more and not self.snapshot.get("history_loading"))
        messages = [item for item in entries if not item.get("action")]
        if messages and (not previous or (changed_page and selected_more)):
            self.live_folds.selected = messages[-1 if not previous else 0]["id"]
            follow = True
        self.history_revision = self.snapshot.get("history_revision", 0)
        return follow

    def more_history(self):
        if self.snapshot.get("history_loading") or self.pending:
            return
        self.command("more", device_id=self.device["device_id"], session_id=self.session["id"])

    def manual_reading(self):
        self.follow_live = False

    def latest(self):
        self.follow_live = True
        messages = [item for item in self.live_folds.entries if not item.get("action")]
        if messages and self.folded:
            item = messages[-1]
            self.live_folds.selected = item["id"]
            if item["id"] in self.live_folds.expanded:
                self.live_folds.parts[item["id"]] = self.live_folds.part_count(item) - 1
                self.live_folds.offsets[item["id"]] = 1e12
            self.folded.render(focus=True)

    def show_activity(self):
        state = self.snapshot.get("activity", "unknown") if self.snapshot.get("synced") else "disconnected"
        label = {"disconnected": t("未同步"), "unknown": t("状态未知"), "thinking": t("思考中"),
                 "working": t("工作中"), "waiting": t("待确认"), "stopped": t("已停止")}[state]
        self.set_status(label, "warning" if state in ("thinking", "working", "waiting") else "online" if state == "stopped" else "offline")

    def draft_key(self):
        return (self.device["device_id"], self.session["id"])

    def remember_draft(self):
        if self.page == "compose" and self.editor:
            if self.ime and self.ime.raw:
                self.commit_ime(literal=True)
            self.drafts[self.draft_key()] = self.editor_text()
            self.drafts.move_to_end(self.draft_key())
            while len(self.drafts) > 8:
                self.drafts.popitem(last=False)

    def editor_text(self):
        buffer = self.editor.get_buffer()
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)

    def show_editor(self, create=False):
        if not create and not self.snapshot["synced"]:
            self.set_status(t("等待会话同步"))
            return
        self.clear("new" if create else "compose", t("手输电脑目录路径") if create else t("输入消息"),
                   "new" if create else self.compose_menu())
        text = (self.directory_data["path"] if self.directory_data else "") if create else self.drafts.get(self.draft_key(), "")
        self.editor = self.text_view(text, editable=True)
        self.editor.connect("key-press-event", self.on_key_press)
        self.editor.get_buffer().connect("changed", self.limit_input)
        self.editor.grab_focus()
        self.editor.get_buffer().place_cursor(self.editor.get_buffer().get_end_iter())
        self.ime_label = Gtk.Label()
        self.ime_label.set_name("ime")
        self.ime_label.set_xalign(0)
        self.ime_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.ime_label.set_no_show_all(True)
        self.body.pack_end(self.ime_label, False, False, 0)
        self.update_ime_label()

    def compose_menu(self):
        return "compose" if self.preferences.send_key == "enter" else "compose_ctrl"

    def update_ime_label(self):
        if not self.ime_label:
            return
        if self.chinese and self.ime and self.ime.raw:
            choices = self.ime.candidates[self.ime_page * 3:self.ime_page * 3 + 3]
            # Three candidates fit the physical 320px screen; longer phrases
            # stay available via the first candidate and scrolling the editor.
            labels = [f"{i + 1}:{word[:6]}" + ("…" if len(word) > 6 else "") for i, word in enumerate(choices)]
            self.ime_label.set_text(self.ime.raw + "\n" + (" ".join(labels) or t("无候选，Enter 输入拼音")))
            self.ime_label.show()
            self.footer.set_menu("pinyin")
        else:
            self.ime_label.hide()
            self.footer.set_menu("new" if self.page == "new" else self.compose_menu())
        self.set_status(t("拼音输入") if self.chinese else t("英文输入"), "accent")

    def commit_ime(self, literal=False, index=0):
        if not self.ime or not self.ime.raw:
            return
        value = self.ime.raw if literal else self.ime.choose(index)
        if literal:
            self.ime.update("")
        if value:
            buffer = self.editor.get_buffer()
            buffer.delete_selection(True, True)
            buffer.insert_at_cursor(value)
        self.ime_page = 0
        self.update_ime_label()

    def ime_key(self, key, ctrl, state):
        if key in (Gdk.KEY_Control_L, Gdk.KEY_Control_R, Gdk.KEY_Shift_L, Gdk.KEY_Shift_R,
                   Gdk.KEY_Alt_L, Gdk.KEY_Alt_R, Gdk.KEY_Super_L, Gdk.KEY_Super_R,
                   Gdk.KEY_Caps_Lock, Gdk.KEY_ISO_Level3_Shift):
            return False
        if ctrl and key == Gdk.KEY_space:
            if self.ime and self.ime.raw:
                self.commit_ime(literal=True)
            if not self.chinese:
                try:
                    self.ime = self.ime or PinyinEngine()
                except (OSError, RuntimeError):
                    self.set_status(t("拼音不可用，请更新安装包"))
                    return True
            self.chinese = not self.chinese
            self.update_ime_label()
            return True
        if not self.chinese or not self.ime:
            return False
        raw = self.ime.raw
        if raw and ctrl and key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            # A conversion keystroke must never submit a remote prompt.
            self.set_status(t("先空格选词，再发送"))
            return True
        if ctrl or state & (Gdk.ModifierType.MOD1_MASK | Gdk.ModifierType.SUPER_MASK):
            return False
        if Gdk.KEY_a <= key <= Gdk.KEY_z or key == Gdk.KEY_apostrophe and raw:
            if len(raw) < MAX_PINYIN:
                self.ime.update(raw + chr(key))
                self.ime_page = 0
                self.update_ime_label()
            return True
        if not raw:
            return False
        if key == Gdk.KEY_BackSpace:
            self.ime.update(raw[:-1])
            self.ime_page = 0
        elif key in (Gdk.KEY_Left, Gdk.KEY_Page_Up):
            self.ime_page = max(0, self.ime_page - 1)
        elif key in (Gdk.KEY_Right, Gdk.KEY_Page_Down):
            self.ime_page = min(max(0, (len(self.ime.candidates) - 1) // 3), self.ime_page + 1)
        elif key == Gdk.KEY_space:
            self.commit_ime(index=self.ime_page * 3) if self.ime.candidates else self.commit_ime(literal=True)
        elif Gdk.KEY_1 <= key <= Gdk.KEY_3:
            self.commit_ime(index=self.ime_page * 3 + key - Gdk.KEY_1)
        elif key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self.commit_ime(literal=True)
        else:
            # Preserve unfinished Latin text before ordinary punctuation/cursor movement.
            self.commit_ime(literal=True)
            return False
        self.update_ime_label()
        return True

    def limit_input(self, buffer):
        limit = 2048 if self.page == "new" else 8192
        if buffer.get_char_count() > limit:
            buffer.delete(buffer.get_iter_at_offset(limit), buffer.get_end_iter())

    def show_approval(self):
        pending = self.snapshot.get("interactions", [])
        if not pending or not self.snapshot["synced"]:
            self.set_status(t("暂无待处理审批"))
            return
        item = pending[0]
        self.approval_id = item["interaction_id"]
        self.approval_choice = False
        request = item.get("request", {})
        if not isinstance(request, dict):
            self.message_return = "thread"
            self.show_text(t("此交互格式不支持，请在电脑端处理。\n\n") + json.dumps(request, ensure_ascii=False), title=t("待处理交互"))
            return
        self.approval_supported = request.get("tool_name") != "ExitPlanMode"
        if item.get("kind") != "approval":
            self.message_return = "thread"
            self.show_text(t("此会话正在等待提问。当前版本请在电脑端回答。\n\n") + json.dumps(request, ensure_ascii=False, indent=2), title=t("等待电脑端处理"))
            return
        text = request.get("tool_name", t("工具")) + "\n" + request.get("action", "")
        if not self.approval_supported:
            text = t("此操作含计划选项，请在电脑端确认。\n\n") + text
        text += "\n\n" + json.dumps(request.get("tool_input_display", {}), ensure_ascii=False, indent=2)
        self.show_text(text, "reject", "approval", t("操作审批 · 请完整阅读"))

    def submit_approval(self):
        item = next((x for x in self.snapshot.get("interactions", []) if x["interaction_id"] == self.approval_id), None)
        if not item or not self.snapshot["synced"]:
            self.set_status(t("审批已失效，请刷新"))
            return
        try:
            expiry = datetime.fromisoformat(item["request"]["expires_at"].replace("Z", "+00:00"))
            if expiry <= datetime.now(timezone.utc):
                raise ValueError()
        except (ValueError, KeyError, TypeError, AttributeError):
            self.set_status(t("审批已过期，请刷新"))
            return
        if self.approval_choice:
            adjustment = self.scroll.get_vadjustment()
            if adjustment.get_value() < adjustment.get_upper() - adjustment.get_page_size() - 3:
                self.set_status(t("先向下阅读完整内容"))
                return
        self.command("respond", session_id=self.session["id"], interaction_id=self.approval_id,
                     decision="approved" if self.approval_choice else "rejected")

    def command(self, action, **data):
        if self.pending:
            return
        self.pending = action
        if self.page == "thread":
            self.show_activity()
        elif not self.demo:
            self.set_status(t("处理中…"))
        self.controller.post(action, **data)

    def open_selected(self):
        if self.pending or not self.listbox:
            return
        row = self.listbox.get_selected_row()
        if row is None:
            return
        index = row.get_index()
        if self.page == "devices":
            self.device = self.devices[index]
            if self.device.get("status") != "online":
                self.set_status(t("此设备离线"))
                return
            self.command("sessions", device_id=self.device["device_id"])
        elif self.page == "sessions":
            if index == len(self.sessions):
                self.command("sessions", device_id=self.device["device_id"], before=self.sessions[-1]["id"])
                return
            self.open_session(self.sessions[index])
        elif self.page == "directories":
            self.browse_directory(self.directory_rows[index]["path"])

    def open_session(self, session):
        self.session = session
        self.live_folds = FoldState(follow_latest=True)
        self.history_revision = -1
        self.follow_live = True
        self.snapshot = Timeline().snapshot(dict(text="", synced=False, interactions=[], running=False, activity="unknown"))
        self.show_thread()
        self.command("open", session_id=session["id"])

    def refresh(self):
        if self.page == "devices":
            self.command("devices")
        elif self.page == "sessions":
            self.command("sessions", device_id=self.device["device_id"])
        elif self.page == "directories":
            if self.directory_data:
                self.browse_directory(self.directory_data["path"])
            else:
                self.command("directory_home")
        elif self.session and self.page in ("thread", "approval"):
            self.command("open", session_id=self.session["id"])

    def back(self):
        if self.pending:
            return
        if self.page == "about":
            self.show_settings(3)
        elif self.page == "settings":
            if self.demo:
                self.devices = self.controller.demo_devices()
            self.show_login() if self.settings_return == "login" else self.show_list("devices")
        elif self.page in ("compose", "approval", "stop"):
            self.remember_draft()
            self.show_thread()
        elif self.page == "new":
            self.show_directories()
        elif self.page in ("create_confirm", "config_confirm"):
            self.show_options()
        elif self.page == "option_choice":
            self.show_options(FIELDS.index(self.option_field))
        elif self.page == "options":
            self.show_directories() if self.options_session_id is None else self.show_thread()
        elif self.page == "delete":
            self.delete_target = None
            self.show_list("sessions", self.delete_index)
        elif self.page == "directories":
            self.directory_up()
        elif self.page == "thread":
            self.command("sessions", device_id=self.device["device_id"])
        elif self.page == "sessions":
            self.command("devices")
        elif self.page == "auth":
            self.command("cancel_login")
        elif self.page == "message":
            if self.message_return == "options":
                self.show_options() if self.options is not None else self.show_directories()
            elif self.message_return == "directories":
                self.show_directories()
            elif self.message_return == "thread":
                self.show_thread()
            elif self.message_return in ("devices", "sessions"):
                self.show_list(self.message_return)
            else:
                self.show_login()
        elif self.page == "logout":
            self.show_list("devices")

    def scroll_by(self, amount):
        if self.scroll:
            adjustment = self.scroll.get_vadjustment()
            adjustment.set_value(max(0, min(adjustment.get_value() + amount,
                                           adjustment.get_upper() - adjustment.get_page_size())))

    def on_key_press(self, _, event):
        key = event.keyval
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if key == Gdk.KEY_Escape:
            if not self.escape_down:
                self.escape_down = True
                self.escape_timer = GLib.timeout_add(700, self.long_escape)
            return True
        if self.pending:
            return True
        if key == Gdk.KEY_7 and self.page in ("login", "devices"):
            self.settings_return = self.page
            self.show_settings()
            return True
        if self.page in ("compose", "new"):
            if self.ime_key(key, ctrl, event.state):
                return True
            if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                # Consume Return exactly once (both window and editor receive
                # key events). IME confirmation above always takes precedence.
                if event.state & (Gdk.ModifierType.MOD1_MASK | Gdk.ModifierType.SUPER_MASK):
                    return True
                send = ctrl == (self.preferences.send_key == "ctrl_enter")
                if self.page == "compose" and not send:
                    buffer = self.editor.get_buffer()
                    buffer.delete_selection(True, True)
                    buffer.insert_at_cursor("\n")
                    return True
                text = self.editor_text()
                if text.strip():
                    self.remember_draft()
                    self.browse_directory(text.strip()) if self.page == "new" else self.command("send", session_id=self.session["id"], text=text)
                return True
            return False
        if self.page == "thread" and self.folded:
            if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                self.folded.toggle()
                return True
            if key in (Gdk.KEY_Up, Gdk.KEY_f, Gdk.KEY_Down, Gdk.KEY_x):
                self.manual_reading()
                self.folded.move(-1 if key in (Gdk.KEY_Up, Gdk.KEY_f) else 1)
                return True
            if key in (Gdk.KEY_Left, Gdk.KEY_Page_Up, Gdk.KEY_z, Gdk.KEY_Z,
                       Gdk.KEY_Right, Gdk.KEY_Page_Down, Gdk.KEY_c, Gdk.KEY_C):
                feedback = self.folded.read(-1 if key in (Gdk.KEY_Left, Gdk.KEY_Page_Up, Gdk.KEY_z, Gdk.KEY_Z) else 1)
                if feedback:
                    self.footer.show_hint(feedback)
                return True
        if key in (Gdk.KEY_4,):
            if self.page == "devices":
                self.show_text(t("退出当前 Kimi 登录？\n只删除本客户端的认证资料。\n远端任务会继续运行。"), "logout", "logout", t("账号"))
            else:
                self.back()
            return True
        if key == Gdk.KEY_5 or key == Gdk.KEY_F5:
            if self.page == "delete":
                self.back()
            elif self.page == "approval" and key == Gdk.KEY_5:
                self.approval_choice = False
                self.footer.set_menu("reject")
            elif key == Gdk.KEY_5 and self.page == "thread":
                self.latest()
                return True
            elif key == Gdk.KEY_5 and self.page == "directories" and self.directory_data:
                self.browse_directory(self.directory_data["path"], not self.directory_data["show_hidden"])
            else:
                self.refresh()
            return True
        if self.page == "directories":
            if key == Gdk.KEY_Left:
                self.directory_up()
                return True
            if key == Gdk.KEY_Right:
                self.open_selected()
                return True
            if key == Gdk.KEY_7:
                self.show_editor(create=True)
                return True
        if key == Gdk.KEY_6:
            if self.page == "login":
                self.command("login")
            elif self.page == "thread":
                self.show_editor()
            elif self.page == "sessions":
                self.start_directory_picker()
            elif self.page == "directories":
                self.confirm_directory()
            elif self.page == "options":
                self.confirm_options()
            elif self.page == "approval":
                if self.approval_supported:
                    self.approval_choice = True
                    self.footer.set_menu("approve")
                else:
                    self.set_status(t("请在电脑端选择计划选项"))
            elif self.page == "logout":
                self.command("logout")
            return True
        if key == Gdk.KEY_7 and self.page == "thread":
            self.show_approval()
            return True
        if key == Gdk.KEY_8 and self.page == "thread":
            if self.snapshot["synced"]:
                self.show_text(t("中断当前会话的运行？\n\n按 Enter 确认中断，ESC 返回。"), "stop", "stop", t("中断任务"))
            return True
        if key == Gdk.KEY_8 and self.page == "sessions":
            self.show_delete()
            return True
        if key == Gdk.KEY_9 and self.page == "thread":
            self.start_options(self.session["id"])
            return True
        if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            if self.page == "settings":
                self.change_setting()
            elif self.page in ("devices", "sessions", "directories"):
                self.open_selected()
            elif self.page == "create_confirm":
                self.command("create", device_id=self.device["device_id"], cwd=self.create_path, agent_config=dict(self.options.values))
            elif self.page == "config_confirm":
                self.command("configure", session_id=self.options_session_id, device_id=self.device["device_id"],
                             agent_config=dict(self.options.values))
            elif self.page == "options":
                self.pick_option()
            elif self.page == "option_choice":
                self.choose_option()
            elif self.page == "approval":
                self.submit_approval()
            elif self.page == "stop":
                self.command("abort", session_id=self.session["id"])
                self.show_thread()
            elif self.page == "login":
                self.command("login")
            elif self.page == "delete":
                if self.delete_target:
                    self.command("delete", session_id=self.delete_target["id"], device_id=self.device["device_id"])
            elif self.page == "logout":
                self.command("logout")
            return True
        direction = -1 if key in (Gdk.KEY_Up, Gdk.KEY_f, Gdk.KEY_Page_Up) else 1 if key in (Gdk.KEY_Down, Gdk.KEY_x, Gdk.KEY_Page_Down) else 0
        if direction:
            if self.listbox:
                row = self.listbox.get_selected_row()
                index = row.get_index() if row else 0
                target = self.listbox.get_row_at_index(max(0, index + direction))
                if target:
                    self.listbox.select_row(target)
                    target.grab_focus()
            else:
                self.scroll_by(direction * (90 if key in (Gdk.KEY_Page_Up, Gdk.KEY_Page_Down) else 34))
            return True
        return False

    def on_key_release(self, _, event):
        if event.keyval == Gdk.KEY_Escape:
            pressed = self.escape_down
            self.cancel_escape()
            if pressed:
                if self.page in ("compose", "new") and self.ime and self.ime.raw:
                    self.ime.update("")
                    self.ime_page = 0
                    self.update_ime_label()
                else:
                    self.back()
            return True
        return False

    def cancel_escape(self):
        self.escape_down = False
        if self.escape_timer:
            GLib.source_remove(self.escape_timer)
            self.escape_timer = None

    def long_escape(self):
        self.escape_timer = None
        self.escape_down = False
        self.destroy()
        return False

    def on_focus_out(self, *_):
        self.cancel_escape()
        return False

    def poll(self):
        for event in self.controller.mail.drain():
            kind = event["kind"]
            if kind == "done":
                if self.pending == event["action"]:
                    self.pending = None
                continue
            if kind == "signed_out":
                self.drafts.clear()
                if self.page in ("settings", "about"):
                    self.settings_return = "login"
                else:
                    self.show_login()
            elif kind == "login":
                self.show_auth(event)
            elif kind == "devices":
                self.pending = None
                self.devices = event["items"]
                if self.page in ("settings", "about"):
                    self.settings_return = "devices"
                else:
                    self.show_list("devices")
            elif kind == "sessions":
                self.pending = None
                self.sessions = event["items"]
                self.more_sessions = event.get("has_more", False)
                self.show_list("sessions")
            elif kind == "created":
                self.pending = None
                self.open_session(event["session"])
                if event.get("configuration_error"):
                    self.message_return = "thread"
                    self.show_text(t("会话已创建，但配置未完成。\n返回会话后按 9 检查设置，请勿重复创建。"), "back", title=t("配置未完成"))
            elif kind == "options" and event["session_id"] == self.options_session_id:
                self.pending = None
                self.options = SessionOptions(event["data"])
                self.show_options()
            elif kind == "configured" and self.session and event["session_id"] == self.session["id"]:
                self.pending = None
                self.session["agent_config"] = event["values"]
                self.show_thread()
            elif kind == "deleted":
                self.pending = None
                self.drafts.pop((event["device_id"], event["session_id"]), None)
                self.sessions = [s for s in self.sessions if s["id"] != event["session_id"]]
                self.delete_target = None
                if self.session and self.session["id"] == event["session_id"]:
                    self.session = None
                    self.live_folds = FoldState(follow_latest=True)
                self.show_list("sessions", self.delete_index)
                self.command("sessions", device_id=self.device["device_id"])
            elif kind == "directory_home":
                self.pending = None
                self.directory_catalog = event["items"]
                self.directory_data = None
                self.directory_selection = 0
                self.show_directories()
            elif kind == "directory":
                self.pending = None
                self.directory_data = event
                self.directory_selection = 0
                self.show_directories()
            elif kind == "conversation" and self.session and event["session_id"] == self.session["id"]:
                self.snapshot = event
                self.update_thread()
                if self.page == "approval" and not any(x["interaction_id"] == self.approval_id for x in event["interactions"]):
                    self.show_thread()
                if not self.demo and self.page not in ("thread", "settings", "about", "compose", "new", "options", "option_choice", "create_confirm", "config_confirm", "message"):
                    self.set_status(t("待处理 {count}", count=len(event["interactions"])) if event["interactions"] else t("运行中") if event["running"] else t("在线") if event["synced"] else t("未同步"), "warning" if event["interactions"] or event["running"] or not event["synced"] else "online")
            elif kind in ("status", "notice") and self.page == "thread":
                self.show_activity()
            elif kind in ("status", "notice") and self.page not in ("settings", "about", "options", "option_choice", "create_confirm", "config_confirm", "message") and (not self.demo or kind == "notice"):
                self.set_status(event["text"])
            elif kind == "sent":
                self.pending = None
                self.drafts.pop(self.draft_key(), None)
                self.show_thread()
            elif kind == "responded":
                self.pending = None
                self.show_thread()
            elif kind == "error":
                self.pending = None
                self.remember_draft()
                self.message_return = "sessions" if self.page == "delete" else "directories" if self.page in ("directories", "new", "create_confirm") else "thread" if self.page in ("thread", "compose", "approval", "stop") else self.page if self.page in ("devices", "sessions") else "login"
                if self.page in ("options", "option_choice", "create_confirm", "config_confirm"):
                    self.message_return = "options" if self.options_session_id is None else "thread"
                if event.get("action") == "create":
                    self.message_return = "directories"
                self.delete_target = None
                self.show_text(event["message"], "back", title=t("连接提示"))
                self.set_status(t("连接提示"), "error")
        return not self.destroyed

    def on_destroy(self, *_):
        self.destroyed = True
        self.cancel_escape()
        if getattr(self, "poll_timer", None):
            GLib.source_remove(self.poll_timer)
            self.poll_timer = None
        self.controller.close()
        Gtk.StyleContext.remove_provider_for_screen(Gdk.Screen.get_default(), self.css)
        if self.ime:
            self.ime.close()
        if Gtk.main_level():
            Gtk.main_quit()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Offline synthetic data; no account or network")
    parser.add_argument("--fullscreen", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    window = ClientWindow(demo=args.demo, fullscreen=args.fullscreen)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda: (window.destroy(), False)[1])
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, lambda: (window.destroy(), False)[1])
    Gtk.main()


if __name__ == "__main__":
    main()
