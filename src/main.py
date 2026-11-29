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
from timeline import Timeline, MORE
from session_options import SessionOptions, FIELDS, field_label, permission_description
from preferences import (Preferences, LANGUAGES, THEMES, SEND_KEYS, INPUT_METHODS,
                         DISPLAY_MODES)
from i18n import t, set_language
from appearance import MenuBar, theme_css, tone, qr_widget
from voice_ui import VoiceControls
from app_info import VERSION, AUTHOR_NAMES, EMAIL, PROJECT_URL
from text_safety import is_disallowed_control
from cardputer_keyboard import symbol_for_hardware_keycode

IME_SELECTION_LABELS = "1234567890"
IME_SELECTION_KEYS = {
    Gdk.KEY_1: 0, Gdk.KEY_2: 1, Gdk.KEY_3: 2, Gdk.KEY_4: 3, Gdk.KEY_5: 4,
    Gdk.KEY_6: 5, Gdk.KEY_7: 6, Gdk.KEY_8: 7, Gdk.KEY_9: 8, Gdk.KEY_0: 9,
}
IME_LEFT_TRIANGLE = "◀"
IME_RIGHT_TRIANGLE = "▶"
LEFT_NAV_KEYS = (Gdk.KEY_Left, Gdk.KEY_z, Gdk.KEY_Z)
RIGHT_NAV_KEYS = (Gdk.KEY_Right, Gdk.KEY_c, Gdk.KEY_C)
VOICE_SETTING, LOGOUT_SETTING, ABOUT_SETTING = range(5, 8)
DICTATION_HOLD_MS = 400

class ClientWindow(Gtk.Window):
    def __init__(self, demo=False, fullscreen=False, controller=None, wait_for_page=False):
        super().__init__(title="KimiRC")
        self.set_default_size(320, 170)
        self.set_size_request(320, 170)
        self.set_resizable(False)
        if os.environ.get("KIMI_REMOTE_DEVICE") == "1":
            self.set_decorated(False)
            self.connect("realize", lambda widget: widget.get_window().set_cursor(Gdk.Cursor.new_for_display(widget.get_display(), Gdk.CursorType.BLANK_CURSOR)))
        self.demo = demo
        self.waiting_for_first_page = wait_for_page
        self.preferences = Preferences()
        set_language(self.preferences.resolved_language)
        self.settings_return = "devices"
        self.controller = controller or Controller(demo=demo)
        self.page = "loading"
        self.voice = VoiceControls(self)
        self.device = self.session = None
        self.recovered_session = None
        self.pending_notice = None
        self.devices = []
        self.sessions = []
        self.account_info = None
        self.account_supported = True
        self.account_retry = False
        self.setting_index = 0
        self.logout_return = "devices"
        self.more_sessions = False
        self.directory_catalog = []
        self.directory_data = None
        self.directory_rows = []
        self.directory_selection = 0
        self.create_path = None
        self.options = None
        self.options_session_id = None
        self.option_display_mode = self.preferences.display_mode
        self.option_field = None
        self.delete_target = None
        self.delete_index = 0
        self.snapshot = dict(text="", synced=False, interactions=[], running=False)
        self.drafts = OrderedDict()
        self.ime = None
        self.ime_error = False
        self.chinese = False
        self.ime_page = 0
        self.ime_page_starts = [0]
        self.ime_label = None
        self.space_keycode = None
        self.space_hold_timer = None
        self.live_folds = FoldState(follow_latest=True)
        self.history_revision = -1
        self.follow_live = True
        self.thread_dirty = False
        self.history_view_pending = False
        self.lazy_entries_pending = set()
        self.folded = None
        self.pending = None
        self.event_generation = 0
        self.signed_out_generation = None
        self.escape_timer = None
        self.escape_down = False
        self.navigation_timer = None
        self.navigation_key = None
        self.navigation_long = False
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
        if not self.waiting_for_first_page:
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
        input_method = t("中文拼音") if self.preferences.input_method == "pinyin" else t("英文")
        display_mode = t("详细") if self.preferences.display_mode == "detailed" else t("精简")
        for name, value in ((t("语言"), language), (t("主题"), theme), (t("发送按键"), send_key),
                            (t("默认输入法"), input_method), (t("显示模式"), display_mode),
                            (t("DeepSeek 语音"), None), (t("退出登录"), None), (t("关于"), None)):
            row = Gtk.ListBoxRow()
            label = Gtk.Label(label=name + "  ·  " + value if value else name)
            label.set_xalign(0)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            row.add(label)
            self.listbox.add(row)
        self.listbox.connect("row-activated", lambda *_: self.open_setting_choice())
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.add(self.listbox)
        self.body.pack_start(scroll, True, True, 0)
        self.scroll = scroll
        self.body.show_all()
        row = self.listbox.get_row_at_index(selection)
        self.listbox.select_row(row)
        row.grab_focus()
        GLib.idle_add(self.reveal_settings_row, row)

    def reveal_settings_row(self, row):
        if self.page != "settings" or not self.scroll or not row:
            return False
        adjustment = self.scroll.get_vadjustment()
        allocation = row.get_allocation()
        value = adjustment.get_value()
        page = adjustment.get_page_size()
        if allocation.y < value:
            adjustment.set_value(allocation.y)
        elif allocation.y + allocation.height > value + page:
            adjustment.set_value(allocation.y + allocation.height - page)
        return False

    def change_setting(self, step=1):
        row = self.listbox.get_selected_row()
        index = row.get_index() if row else 0
        if not 0 <= index < 5:
            return
        language, theme = self.preferences.language, self.preferences.theme
        send_key = self.preferences.send_key
        input_method = self.preferences.input_method
        display_mode = self.preferences.display_mode
        if index == 0:
            language = LANGUAGES[(LANGUAGES.index(language) + step) % len(LANGUAGES)]
        elif index == 1:
            theme = THEMES[(THEMES.index(theme) + step) % len(THEMES)]
        elif index == 2:
            send_key = SEND_KEYS[(SEND_KEYS.index(send_key) + step) % len(SEND_KEYS)]
        elif index == 3:
            input_method = INPUT_METHODS[(INPUT_METHODS.index(input_method) + step) % len(INPUT_METHODS)]
        elif index == 4:
            display_mode = DISPLAY_MODES[(DISPLAY_MODES.index(display_mode) + step) % len(DISPLAY_MODES)]
        try:
            self.preferences.save(language, theme, send_key, input_method, display_mode)
        except (OSError, ValueError):
            self.set_status(t("设置保存失败"), "error")
            return
        set_language(self.preferences.resolved_language)
        self.css.load_from_data(theme_css(theme))
        self.show_settings(index)

    def setting_choices(self, index):
        if index == 0:
            return list(LANGUAGES)
        if index == 1:
            return list(THEMES)
        if index == 2:
            return list(SEND_KEYS)
        if index == 3:
            return list(INPUT_METHODS)
        if index == 4:
            return list(DISPLAY_MODES)
        return []

    def setting_value(self, index):
        return (self.preferences.language, self.preferences.theme, self.preferences.send_key,
                self.preferences.input_method, self.preferences.display_mode)[index]

    def setting_choice_label(self, index, value):
        if index == 0:
            return {"system": t("系统"), "zh": "中文", "en": "English"}[value]
        if index == 1:
            return t("深灰") if value == "dark" else t("白色")
        if index == 2:
            return "Enter" if value == "enter" else "Ctrl+Enter"
        if index == 3:
            return t("中文拼音") if value == "pinyin" else t("英文")
        return self.display_mode_label(value)

    def open_setting_choice(self):
        row = self.listbox.get_selected_row() if self.listbox else None
        index = row.get_index() if row else 0
        if index == ABOUT_SETTING:
            self.show_about()
            return
        if index == VOICE_SETTING:
            self.voice.show_setup()
            return
        if index == LOGOUT_SETTING:
            self.show_logout("settings")
            return
        choices = self.setting_choices(index)
        if not choices:
            return
        self.setting_index = index
        selected = choices.index(self.setting_value(index))
        self.clear("setting_choice", self.setting_label(index), "setting_choice")
        self.option_list([self.setting_choice_label(index, choice) for choice in choices],
                         selected, self.choose_setting)

    def setting_label(self, index):
        return (t("语言"), t("主题"), t("发送按键"), t("默认输入法"), t("显示模式"))[index]

    def choose_setting(self):
        row = self.listbox.get_selected_row() if self.listbox else None
        choices = self.setting_choices(self.setting_index)
        if row is None or not choices:
            return
        value = choices[row.get_index()]
        language, theme, send_key = self.preferences.language, self.preferences.theme, self.preferences.send_key
        input_method, display_mode = self.preferences.input_method, self.preferences.display_mode
        values = [language, theme, send_key, input_method, display_mode]
        values[self.setting_index] = value
        try:
            self.preferences.save(*values)
        except (OSError, ValueError):
            self.set_status(t("设置保存失败"), "error")
            return
        set_language(self.preferences.resolved_language)
        self.css.load_from_data(theme_css(self.preferences.theme))
        self.show_settings(self.setting_index)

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
        self.cancel_space_timer()
        self.voice.leaving(page)
        if self.page in ("compose", "new") and self.ime and self.ime.raw:
            try:
                self.ime.update("")
            except (RuntimeError, ValueError, UnicodeError):
                pass
        if self.page in ("compose", "new") and self.ime:
            self.ime.close()
            self.ime = None
        if page != "thread":
            self.history_view_pending = False
        self.page = page
        self.title.set_text(title)
        self.footer.set_menu("thread_voice" if page == "thread" and self.voice.action == "speak" else footer)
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
            # Use the app's pinyin handler for both editor languages.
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
        self.account_info = None
        self.set_status(t("离线演示") if self.demo else t("未登录"))
        self.show_text(t("KimiRC\n\n在手机或电脑上完成官方授权。\n此屏幕不需要输入账号或网址。"), "login", "login", t("登录"))
        self.restore_pending_notice()

    def restore_pending_notice(self):
        if self.pending_notice:
            self.set_status(self.pending_notice, "warning")

    def show_account(self):
        if self.account_info is None:
            self.account_retry = False
            self.clear("account", t("账号"), "account")
            self.set_status(t("加载中…"), "accent")
            self.reader = self.text_view(t("正在读取账号信息…"))
            self.command("account")
            return
        self.clear("account", t("账号"), "account")
        self.set_status(t("已登录"), "online")
        info = self.account_info
        details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5, margin=6)
        rows = [(t("状态"), t("已登录"))]
        for key, label in (("nickname", t("昵称")), ("user_id", t("账号 ID")),
                           ("username", t("用户名")), ("email", t("邮箱"))):
            if info.get(key):
                rows.append((label, str(info[key])))
        rows.extend(((t("本机客户端 ID"), info.get("client_id", t("未知"))),
                     (t("认证方式"), t("官方设备码"))))
        for name, value in rows:
            label = Gtk.Label(label=name + "  ·  " + value)
            label.set_xalign(0)
            label.set_line_wrap(True)
            label.set_line_wrap_mode(Pango.WrapMode.CHAR)
            details.pack_start(label, False, False, 0)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.add(details)
        self.body.pack_start(scroll, True, True, 0)
        self.scroll = scroll
        self.body.show_all()

    def show_logout(self, return_page=None):
        if return_page is not None:
            self.logout_return = return_page
        self.show_text(t("退出当前 Kimi 登录？\n只删除本客户端的认证资料。\n远端任务会继续运行。"),
                       "logout", "logout", t("退出登录"))

    def show_auth(self, event):
        self.clear("auth", t("登录 Kimi"), "auth")
        if not self.demo:
            self.set_status(t("等待授权"))
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        area = qr_widget(event["url"])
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
                   ("devices" if self.account_supported else "devices_no_account") if devices else "sessions")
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
        cwd = (self.delete_target.get("metadata") or {}).get("cwd", "")
        body = title + ("\n" + cwd if cwd else "") + "\n\n" + t("关闭并删除远端会话及历史，无法恢复。")
        self.show_text(body, "delete", "delete", t("删除会话"))
        self.set_status(t("请确认"), "warning")

    def show_thread(self):
        self.thread_dirty = False
        self.show_activity()
        self.merge_thread()
        self.show_folded("thread", self.session.get("title") or t("会话"), self.live_folds,
                         t("暂无消息。按 6 输入。") if self.snapshot["synced"] else t("正在同步会话…"))

    def show_folded(self, page, title, state, empty):
        self.clear(page, title, page)
        if not state.entries:
            self.reader = self.text_view(empty)
            return
        from folded_view import FoldedView
        self.folded = FoldedView(state, on_action=self.more_history, on_interaction=self.manual_reading,
                                 on_lazy_load=self.lazy_load_entry)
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
        if session_id is None:
            self.option_display_mode = self.preferences.last_session_config.get("display_mode", self.preferences.display_mode)
        else:
            self.option_display_mode = self.preferences.session_display_mode(self.device["device_id"], session_id)
        self.show_options()
        self.command("options", device_id=self.device["device_id"], session_id=session_id)

    def option_list(self, labels, selected, activate=None):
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
        if activate is not None:
            self.listbox.connect("row-activated", lambda *_: activate())
        scroll.add(self.listbox)
        self.body.pack_start(scroll, True, True, 0)
        self.scroll = scroll
        self.body.show_all()
        row = self.listbox.get_row_at_index(selected)
        self.listbox.select_row(row)
        row.grab_focus()

    def show_options(self, selected=0):
        menu = "options_create" if self.options_session_id is None else "options_edit"
        self.clear("options", t("新建 · 会话配置") if self.options_session_id is None else t("会话配置"), menu)
        self.set_status(t("未创建") if self.options_session_id is None else t("未保存"))
        if self.options is None:
            self.reader = self.text_view(t("正在读取远端模型和会话配置…"))
            return
        fields = list(FIELDS) + ["display_mode"]
        labels = []
        for field in fields:
            value = (self.options.label(field) if field != "display_mode"
                     else self.display_mode_label(self.option_display_mode))
            labels.append(field_label(field) + " · " + value)
        self.option_list(labels, selected)

    def pick_option(self):
        if self.options is None or not self.listbox:
            return
        fields = list(FIELDS) + ["display_mode"]
        self.option_field = fields[self.listbox.get_selected_row().get_index()]
        choices = self.option_choices(self.option_field)
        selected_value = (self.option_display_mode if self.option_field == "display_mode"
                          else self.options.values[self.option_field])
        selected = choices.index(selected_value)
        self.clear("option_choice", field_label(self.option_field), "option_choice")
        labels = ([self.display_mode_label(choice) for choice in choices]
                  if self.option_field == "display_mode"
                  else [self.options.label(self.option_field, choice) for choice in choices])
        self.option_list(labels, selected, self.choose_option)

    def choose_option(self):
        choices = self.option_choices(self.option_field)
        selected = self.listbox.get_selected_row().get_index()
        if self.option_field == "display_mode":
            self.option_display_mode = choices[selected]
        else:
            self.options.select(self.option_field, choices[selected])
        self.show_options((list(FIELDS) + ["display_mode"]).index(self.option_field))

    def option_choices(self, field):
        return list(DISPLAY_MODES) if field == "display_mode" else self.options.choices(field)

    def adjust_option(self, step):
        if self.options is None or not self.listbox:
            return
        row = self.listbox.get_selected_row()
        if row is None:
            return
        fields = list(FIELDS) + ["display_mode"]
        field = fields[row.get_index()]
        choices = self.option_choices(field)
        current = self.option_display_mode if field == "display_mode" else self.options.values[field]
        selected = choices.index(current)
        value = choices[(selected + step) % len(choices)]
        if field == "display_mode":
            self.option_display_mode = value
        else:
            self.options.select(field, value)
        self.show_options(row.get_index())

    @staticmethod
    def display_mode_label(mode):
        return t("详细") if mode == "detailed" else t("精简")

    def current_display_mode(self):
        if self.device and self.session:
            return self.preferences.session_display_mode(self.device["device_id"], self.session["id"])
        return self.preferences.display_mode

    def filtered_entries(self, entries):
        if self.current_display_mode() == "detailed":
            return list(entries)
        result = []
        for item in entries:
            if item.get("action"):
                result.append(item)
                continue
            role = item.get("role")
            if role in ("user_message", "assistant_message"):
                result.append(item)
                continue
            # Keep synthetic/test entries and older snapshots that predate role
            # metadata, while still hiding known thinking/tool rows.
            if role is None and item.get("title") in (t("你"), "You", "Kimi"):
                result.append(item)
        return result

    def confirm_options(self):
        if self.options is None:
            return
        text = self.create_path + "\n\n" if self.options_session_id is None else (self.session.get("title") or t("会话")) + "\n\n"
        text += "\n".join(field_label(field) + ": " + (self.options.label(field) if field != "display_mode"
                                                        else self.display_mode_label(self.option_display_mode))
                                  for field in list(FIELDS) + ["display_mode"])
        text += "\n\n" + permission_description(self.options.values["permission_mode"])
        creating = self.options_session_id is None
        self.show_text(text, "create_confirm" if creating else "config_confirm",
                       "create_confirm" if creating else "config_confirm", t("确认新建会话") if creating else t("确认保存配置"))
        self.set_status(t("请确认"), "warning")

    def apply_options(self):
        if self.options is None or self.pending:
            return
        values = dict(self.options.values)
        if self.options_session_id is None:
            self.command("create", device_id=self.device["device_id"], cwd=self.create_path,
                         agent_config=values, display_mode=self.option_display_mode)
        else:
            self.command("configure", session_id=self.options_session_id,
                         device_id=self.device["device_id"], agent_config=values,
                         display_mode=self.option_display_mode)

    def selected_session_config(self):
        values = dict(self.options.values) if self.options else {}
        values["display_mode"] = self.option_display_mode
        return values

    def remember_session_config(self):
        try:
            self.preferences.save_last_session_config(self.selected_session_config())
        except (OSError, ValueError):
            self.set_status(t("设置保存失败"), "error")

    def remember_session_mode(self, session_id, mode):
        try:
            self.preferences.save_session_mode(self.device["device_id"], session_id, mode)
        except (OSError, ValueError):
            self.set_status(t("设置保存失败"), "error")

    def update_thread(self):
        if self.page != "thread":
            return
        follow = self.merge_thread()
        self.thread_dirty = False
        self.show_activity()
        if self.folded and self.live_folds.entries:
            self.folded.render(focus=follow)
        else:
            self.show_thread()

    def merge_thread(self):
        entries = self.filtered_entries(self.snapshot.get("entries", []))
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
        self.history_view_pending = True
        self.command("more", device_id=self.device["device_id"], session_id=self.session["id"],
                     display_mode=self.current_display_mode())

    def lazy_load_entry(self, entry_id):
        if (self.pending or entry_id in self.lazy_entries_pending
                or not self.device or not self.session):
            return
        self.lazy_entries_pending.add(entry_id)
        self.history_view_pending = True
        self.command("load_entry", device_id=self.device["device_id"], session_id=self.session["id"],
                     entry_id=entry_id)
        if self.pending == "load_entry":
            self.set_status(t("正在加载完整正文…"), "warning")
        else:
            self.lazy_entries_pending.discard(entry_id)
            self.history_view_pending = False

    def manual_reading(self):
        self.follow_live = False

    def commit_thread_refresh(self):
        if self.page == "thread" and self.thread_dirty:
            self.update_thread()

    def latest(self):
        self.commit_thread_refresh()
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
            self.put_draft(self.draft_key(), self.editor_text())

    def put_draft(self, key, text):
        if not text:
            self.drafts.pop(key, None)
            return
        self.drafts[key] = text
        self.drafts.move_to_end(key)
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
        self.chinese = (not create and self.preferences.input_method == "pinyin")
        self.ime_error = False
        self.ime_page = 0
        self.ime_page_starts = [0]
        if self.chinese:
            try:
                from pinyin_input import PinyinEngine
                self.ime = PinyinEngine()
            except (OSError, RuntimeError):
                self.chinese = False
                self.ime_error = True
                self.set_status(t("拼音不可用，请更新安装包"), "error")
        text = (self.directory_data["path"] if self.directory_data else "") if create else self.drafts.get(self.draft_key(), "")
        self.editor = self.text_view(text, editable=True)
        self.editor.connect("key-press-event", self.on_key_press)
        self.editor.connect("key-release-event", self.on_key_release)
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

    def reset_ime_pages(self):
        self.ime_page = 0
        self.ime_page_starts = [0]

    def ime_text_width(self, text):
        layout = self.ime_label.create_pango_layout(text)
        layout.set_text(text, -1)
        return layout.get_pixel_size()[0]

    def ime_row_width(self):
        width = self.ime_label.get_allocated_width() if self.ime_label else 0
        if width <= 1:
            width = self.get_allocated_width()
        if width <= 1:
            width = 320
        # #ime has 4px horizontal padding on each side.
        return max(1, width - 8)

    def ime_word_label(self, word):
        return word[:6] + ("…" if len(word) > 6 else "")

    def ime_candidate_label(self, position, word):
        key = IME_SELECTION_LABELS[position] if position < len(IME_SELECTION_LABELS) else str(position + 1)
        return f"{key}:{self.ime_word_label(word)}"

    def ime_candidate_page(self):
        """Return the current width-fitted candidate range.

        Page starts are cached so moving right only decodes candidates needed
        for the next page. The row reserves only the triangle slots that the
        current page actually needs; the final page can use the freed space.
        """
        if not self.ime or not self.ime.raw:
            return 0, 0
        count = len(self.ime.candidates)
        if not count:
            return 0, 0
        if not self.ime_page_starts:
            self.ime_page_starts = [0]
        self.ime_page = min(max(0, self.ime_page), len(self.ime_page_starts) - 1)
        start = self.ime_page_starts[self.ime_page]
        left_width = self.ime_text_width(IME_LEFT_TRIANGLE + " ") if start > 0 else 0
        right_width = self.ime_text_width(" " + IME_RIGHT_TRIANGLE)
        available = max(1, self.ime_row_width() - left_width)
        separator_width = self.ime_text_width("  ")
        used = 0
        end = start
        additions = []
        while end < count:
            label = self.ime_candidate_label(end - start, self.ime.candidates[end])
            width = self.ime_text_width(label)
            addition = width if end == start else separator_width + width
            if end > start and used + addition > available:
                break
            used += addition
            additions.append(addition)
            end += 1
        # Always make progress even if one unusually long candidate exceeds
        # the available row width; Gtk's end ellipsis handles that last case.
        if end == start:
            end += 1
        # If more candidates remain, make room for the right marker. Keep one
        # candidate even when its label alone is wider than the row.
        while end > start + 1 and end < count and used + right_width > available:
            used -= additions.pop()
            end -= 1
        if end < count and len(self.ime_page_starts) <= self.ime_page + 1:
            self.ime_page_starts.append(end)
        return start, end

    def update_ime_label(self):
        if not self.ime_label:
            return
        if self.chinese and self.ime and self.ime.raw:
            start, end = self.ime_candidate_page()
            labels = [self.ime_candidate_label(i - start, self.ime.candidates[i])
                      for i in range(start, end)]
            if labels:
                left = IME_LEFT_TRIANGLE + " " if start > 0 else ""
                right = " " + IME_RIGHT_TRIANGLE if end < len(self.ime.candidates) else ""
                candidate_line = left + "  ".join(labels) + right
            else:
                candidate_line = t("无候选，Enter 输入拼音")
            self.ime_label.set_text(self.ime.raw + "\n" + candidate_line)
            self.ime_label.show()
            self.footer.set_menu("pinyin_voice" if self.page == "compose" else "pinyin")
        else:
            self.ime_label.hide()
            self.footer.set_menu("new" if self.page == "new" else self.compose_menu())
        if self.ime_error:
            self.set_status(t("拼音不可用，请更新安装包"), "error")
        else:
            self.set_status(t("拼音输入") if self.chinese else t("英文输入"), "accent")

    def commit_ime(self, literal=False, index=0):
        if not self.ime or not self.ime.raw:
            return
        try:
            value = self.ime.raw if literal else self.ime.choose(index)
        except (RuntimeError, ValueError, UnicodeError):
            self.disable_ime()
            return
        if literal:
            if not self.update_ime_raw(""):
                return
        if value:
            buffer = self.editor.get_buffer()
            buffer.delete_selection(True, True)
            buffer.insert_at_cursor(value)
        self.reset_ime_pages()
        self.update_ime_label()

    def disable_ime(self):
        if self.ime:
            self.ime.close()
        self.ime = None
        self.chinese = False
        self.ime_error = True
        self.reset_ime_pages()
        self.update_ime_label()

    def update_ime_raw(self, raw):
        try:
            self.ime.update(raw)
        except (RuntimeError, ValueError, UnicodeError):
            self.disable_ime()
            return False
        self.reset_ime_pages()
        return True

    def toggle_input_method(self):
        if self.ime and self.ime.raw:
            self.commit_ime(literal=True)
        if not self.chinese and not self.ime:
            from pinyin_input import PinyinEngine
            try:
                self.ime = PinyinEngine()
            except (OSError, RuntimeError):
                self.disable_ime()
                return
        self.ime_error = False
        self.chinese = not self.chinese
        self.update_ime_label()

    def cancel_space_timer(self):
        if self.space_hold_timer is not None:
            GLib.source_remove(self.space_hold_timer)
            self.space_hold_timer = None

    def tap_editor_space(self):
        self.cancel_space_timer()
        if not self.ime_key(Gdk.KEY_space, False, 0):
            self.insert_editor_text(" ")

    def start_dictation(self):
        self.space_hold_timer = None
        self.voice.begin("record")
        return False

    def editor_key_press(self, event):
        if self.space_hold_timer is not None:
            self.tap_editor_space()  # Keep overlapping keystrokes in order.
        if event.keyval != Gdk.KEY_space:
            return False
        modifiers = event.state & Gtk.accelerator_get_default_mod_mask()
        switch_ime = modifiers == Gdk.ModifierType.CONTROL_MASK
        if not switch_ime and (modifiers or self.page != "compose"):
            return False
        if self.space_keycode is not None:
            return True
        self.space_keycode = event.hardware_keycode
        if self.voice.action:
            return True
        if switch_ime:
            self.toggle_input_method()
        else:
            self.space_hold_timer = GLib.timeout_add(DICTATION_HOLD_MS, self.start_dictation)
        return True

    def ime_key(self, key, ctrl, state):
        from pinyin_input import MAX_PINYIN
        if key in (Gdk.KEY_Control_L, Gdk.KEY_Control_R, Gdk.KEY_Shift_L, Gdk.KEY_Shift_R,
                   Gdk.KEY_Alt_L, Gdk.KEY_Alt_R, Gdk.KEY_Super_L, Gdk.KEY_Super_R,
                   Gdk.KEY_Caps_Lock, Gdk.KEY_ISO_Level3_Shift):
            return False
        if not self.chinese or not self.ime:
            return False
        raw = self.ime.raw
        if raw and ctrl and key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            # A conversion keystroke must never submit a remote prompt.
            self.set_status(t("先空格选词，再发送"))
            return True
        extra_modifiers = ("SHIFT_MASK", "MOD1_MASK", "MOD2_MASK", "MOD3_MASK",
                           "MOD4_MASK", "MOD5_MASK", "SUPER_MASK", "HYPER_MASK", "META_MASK")
        if ctrl or any(state & getattr(Gdk.ModifierType, name, 0) for name in extra_modifiers):
            return False
        if raw and key in LEFT_NAV_KEYS:
            self.ime_page = max(0, self.ime_page - 1)
            self.update_ime_label()
            return True
        if raw and key in RIGHT_NAV_KEYS:
            _, end = self.ime_candidate_page()
            if end < len(self.ime.candidates):
                self.ime_page += 1
            self.update_ime_label()
            return True
        if Gdk.KEY_a <= key <= Gdk.KEY_z or key == Gdk.KEY_apostrophe and raw:
            if len(raw) < MAX_PINYIN:
                if not self.update_ime_raw(raw + chr(key)):
                    return True
                self.ime_page = 0
                self.update_ime_label()
            return True
        if not raw:
            return False
        if key == Gdk.KEY_BackSpace:
            if not self.update_ime_raw(raw[:-1]):
                return True
        elif key == Gdk.KEY_Page_Up:
            self.ime_page = max(0, self.ime_page - 1)
        elif key == Gdk.KEY_Page_Down:
            _, end = self.ime_candidate_page()
            if end < len(self.ime.candidates):
                self.ime_page += 1
        elif key == Gdk.KEY_space:
            if self.ime.candidates:
                start, _ = self.ime_candidate_page()
                self.commit_ime(index=start)
            else:
                self.commit_ime(literal=True)
        elif key in IME_SELECTION_KEYS:
            start, end = self.ime_candidate_page()
            index = start + IME_SELECTION_KEYS[key]
            if index < end:
                self.commit_ime(index=index)
        elif key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self.commit_ime(literal=True)
        else:
            # Preserve unfinished Latin text before ordinary punctuation/cursor movement.
            self.commit_ime(literal=True)
            return False
        self.update_ime_label()
        return True

    def cardputer_symbol(self, event):
        """Translate the device's Sym table before GTK inserts the keyval."""
        if os.environ.get("KIMI_REMOTE_DEVICE") != "1" or self.page not in ("compose", "new"):
            return None
        if event.state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.MOD1_MASK |
                          Gdk.ModifierType.SUPER_MASK):
            return None
        return symbol_for_hardware_keycode(event.hardware_keycode, event.keyval)

    def insert_editor_text(self, text):
        if self.ime and self.ime.raw:
            self.commit_ime(literal=True)
        buffer = self.editor.get_buffer()
        buffer.delete_selection(True, True)
        buffer.insert_at_cursor(text)

    def limit_input(self, buffer):
        limit = 2048 if self.page == "new" else 8192
        if buffer.get_char_count() > limit:
            buffer.delete(buffer.get_iter_at_offset(limit), buffer.get_end_iter())

    def sanitize_input(self, buffer):
        # Keep punctuation and symbols exactly as entered. Remove only
        # controls that cannot be represented in a prompt or remote path.
        start, end = buffer.get_start_iter(), buffer.get_end_iter()
        text = buffer.get_text(start, end, False)
        cleaned = "".join(char for char in text if not is_disallowed_control(char))
        if cleaned == text:
            return False
        buffer.set_text(cleaned)
        buffer.place_cursor(buffer.get_end_iter())
        return True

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
        if not self.controller.post(action, **data):
            self.pending = None
            self.set_status(t("操作队列已满，请按 5 刷新"), "error")
            return
        if action in ("login", "cancel_login", "logout"):
            self.event_generation += 1
            if action == "login":
                # A fresh login starts a new event epoch. Events from the
                # previous signed-out epoch must not be allowed to repaint it.
                self.signed_out_generation = None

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

    def open_session(self, session, created=False):
        self.voice.cancel(restore=False)
        self.session = session
        self.history_view_pending = False
        self.lazy_entries_pending.clear()
        self.live_folds = FoldState(follow_latest=True)
        self.history_revision = -1
        self.follow_live = True
        self.snapshot = Timeline().snapshot(dict(text="", synced=False, interactions=[], running=False, activity="unknown"))
        self.show_thread()
        self.command("open", session_id=session["id"], display_mode=self.current_display_mode(), created=created)
        self.restore_pending_notice()

    def refresh(self):
        if self.page == "account":
            self.account_info = None
            self.command("account")
            return
        if self.page == "devices":
            if self.account_retry or not self.account_supported:
                # Retry the optional identity probe itself; refreshing only
                # the device list would leave the hidden account entry stuck.
                self.account_supported = True
                self.account_info = None
                self.command("account")
            else:
                self.command("devices")
        elif self.page == "sessions":
            self.command("sessions", device_id=self.device["device_id"])
        elif self.page == "directories":
            if self.directory_data:
                self.browse_directory(self.directory_data["path"])
            else:
                self.command("directory_home")
        elif self.session and self.page in ("thread", "approval"):
            self.command("open", session_id=self.session["id"], display_mode=self.current_display_mode())

    def back(self):
        if self.voice.action == "pair":
            self.voice.show_setup()
            return
        if self.voice.action:
            self.voice.cancel()
            return
        if self.pending:
            return
        if self.page == "deepseek":
            self.show_settings(VOICE_SETTING)
        elif self.page == "deepseek_remove":
            self.voice.show_setup()
        elif self.page == "about":
            self.show_settings(ABOUT_SETTING)
        elif self.page == "setting_choice":
            self.show_settings(self.setting_index)
        elif self.page == "account":
            self.show_list("devices")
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
            self.show_options((list(FIELDS) + ["display_mode"]).index(self.option_field))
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
            if self.logout_return == "settings":
                self.show_settings(LOGOUT_SETTING)
            elif self.account_info:
                self.show_account()
            else:
                self.show_list("devices")

    def scroll_by(self, amount):
        if self.scroll:
            adjustment = self.scroll.get_vadjustment()
            adjustment.set_value(max(0, min(adjustment.get_value() + amount,
                                           adjustment.get_upper() - adjustment.get_page_size())))

    def on_key_press(self, _, event):
        key = event.keyval
        ctrl = bool(event.state & Gdk.ModifierType.CONTROL_MASK)
        if event.hardware_keycode == self.space_keycode:
            return True  # Releasing Ctrl first must not turn a held shortcut into dictation.
        if key == Gdk.KEY_Escape:
            self.cancel_space_timer()
            if not self.escape_down:
                self.escape_down = True
                self.escape_timer = GLib.timeout_add(700, self.long_escape)
            return True
        if self.pending and not self.voice.action:
            return True
        if self.page in ("compose", "new") and self.editor_key_press(event):
            return True
        voice_key = self.voice.handle_key(key, ctrl)
        if voice_key is not None:
            return voice_key
        if self.pending:
            return True
        if key == Gdk.KEY_7 and self.page in ("login", "devices"):
            self.settings_return = self.page
            self.show_settings()
            return True
        if self.page in ("compose", "new"):
            symbol = self.cardputer_symbol(event)
            if symbol is not None:
                self.insert_editor_text(symbol)
                return True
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
                    self.sanitize_input(buffer)
                    buffer.delete_selection(True, True)
                    buffer.insert_at_cursor("\n")
                    return True
                self.sanitize_input(self.editor.get_buffer())
                text = self.editor_text()
                if text.strip():
                    self.remember_draft()
                    self.browse_directory(text.strip()) if self.page == "new" else self.command("send", session_id=self.session["id"], text=text)
                return True
            return False
        if self.page == "thread" and self.folded:
            if key in (Gdk.KEY_Up, Gdk.KEY_Down):
                return self.navigation_press(key)
            if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                self.manual_reading()
                self.folded.toggle()
                return True
            if key in (Gdk.KEY_Up, Gdk.KEY_f, Gdk.KEY_Down, Gdk.KEY_x):
                self.commit_thread_refresh()
                self.manual_reading()
                self.folded.move(-1 if key in (Gdk.KEY_Up, Gdk.KEY_f) else 1)
                return True
            if key in (Gdk.KEY_Left, Gdk.KEY_Page_Up, Gdk.KEY_z, Gdk.KEY_Z,
                       Gdk.KEY_Right, Gdk.KEY_Page_Down, Gdk.KEY_c, Gdk.KEY_C):
                feedback = self.folded.read(-1 if key in (Gdk.KEY_Left, Gdk.KEY_Page_Up, Gdk.KEY_z, Gdk.KEY_Z) else 1)
                if feedback:
                    self.footer.show_hint(feedback)
                return True
        if self.page == "settings" and key in LEFT_NAV_KEYS + RIGHT_NAV_KEYS:
            self.change_setting(-1 if key in LEFT_NAV_KEYS else 1)
            return True
        if self.page == "setting_choice" and key in LEFT_NAV_KEYS + RIGHT_NAV_KEYS:
            row = self.listbox.get_selected_row() if self.listbox else None
            choices = self.setting_choices(self.setting_index)
            if row is not None and choices:
                index = row.get_index()
                target = self.listbox.get_row_at_index((index + (-1 if key in LEFT_NAV_KEYS else 1)) % len(choices))
                self.listbox.select_row(target)
                self.choose_setting()
            return True
        if self.page == "options" and key in LEFT_NAV_KEYS + RIGHT_NAV_KEYS:
            self.adjust_option(-1 if key in LEFT_NAV_KEYS else 1)
            return True
        if self.page == "option_choice" and key in LEFT_NAV_KEYS + RIGHT_NAV_KEYS:
            row = self.listbox.get_selected_row() if self.listbox else None
            if row is not None:
                index = row.get_index()
                count = len(self.option_choices(self.option_field))
                target = self.listbox.get_row_at_index((index + (-1 if key in LEFT_NAV_KEYS else 1)) % count)
                self.listbox.select_row(target)
                self.choose_option()
            return True
        if key in (Gdk.KEY_4,):
            if self.page == "devices":
                if self.account_supported:
                    self.show_account()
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
            if key in LEFT_NAV_KEYS:
                self.directory_up()
                return True
            if key in RIGHT_NAV_KEYS:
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
                self.apply_options()
            elif self.page == "approval":
                if self.approval_supported:
                    self.approval_choice = True
                    self.footer.set_menu("approve")
                else:
                    self.set_status(t("请在电脑端选择计划选项"))
            elif self.page == "logout":
                self.command("logout")
            elif self.page == "account":
                self.show_logout("account")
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
                self.open_setting_choice()
            elif self.page in ("devices", "sessions", "directories"):
                self.open_selected()
            elif self.page == "create_confirm":
                self.command("create", device_id=self.device["device_id"], cwd=self.create_path,
                             agent_config=dict(self.options.values), display_mode=self.option_display_mode)
            elif self.page == "config_confirm":
                self.command("configure", session_id=self.options_session_id, device_id=self.device["device_id"],
                             agent_config=dict(self.options.values), display_mode=self.option_display_mode)
            elif self.page == "options":
                self.apply_options()
            elif self.page == "option_choice":
                self.choose_option()
            elif self.page == "setting_choice":
                self.choose_setting()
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
        if event.hardware_keycode == self.space_keycode:
            self.space_keycode = None
            if self.space_hold_timer is not None:
                self.tap_editor_space()
            elif self.voice.action == "record":
                self.voice.finish_record()
            return True
        if event.keyval == Gdk.KEY_0:
            self.voice.held = False
        if event.keyval in (Gdk.KEY_Up, Gdk.KEY_Down) and self.navigation_key == event.keyval:
            self.navigation_release()
            return True
        if event.keyval == Gdk.KEY_Escape:
            pressed = self.escape_down
            self.cancel_escape()
            if pressed:
                if not self.voice.action and self.page in ("compose", "new") and self.ime and self.ime.raw:
                    if not self.update_ime_raw(""):
                        self.disable_ime()
                    else:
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

    def navigation_press(self, key):
        if self.navigation_key == key:
            return True
        self.navigation_release()
        # Freeze the live view as soon as navigation starts. Any later
        # conversation snapshots are retained for the next explicit action.
        self.commit_thread_refresh()
        self.manual_reading()
        self.navigation_key = key
        self.navigation_long = False
        direction = -1 if key == Gdk.KEY_Up else 1
        self.navigation_timer = GLib.timeout_add(700, self.long_navigation, direction)
        return True

    def long_navigation(self, direction):
        self.navigation_timer = None
        if self.navigation_key is None or self.page != "thread" or not self.folded:
            return False
        self.commit_thread_refresh()
        self.manual_reading()
        self.folded.state.move_to_boundary(direction)
        self.folded.render(focus=True)
        self.navigation_long = True
        self.footer.show_hint(t("已到第一条") if direction < 0 else t("已到最后一条"))
        return False

    def navigation_release(self):
        key = self.navigation_key
        if key is None:
            return
        if self.navigation_timer:
            GLib.source_remove(self.navigation_timer)
            self.navigation_timer = None
        was_long = self.navigation_long
        self.navigation_key = None
        self.navigation_long = False
        if (not was_long and self.page == "thread" and self.folded and key in (Gdk.KEY_Up, Gdk.KEY_Down)):
            self.commit_thread_refresh()
            self.manual_reading()
            self.folded.move(-1 if key == Gdk.KEY_Up else 1)

    def long_escape(self):
        self.escape_timer = None
        self.escape_down = False
        self.navigation_release()
        self.destroy()
        return False

    def on_focus_out(self, *_):
        self.voice.held = False
        self.cancel_space_timer()
        self.space_keycode = None
        if self.voice.action in ("record", "recognizing"):
            self.voice.cancel()
        self.cancel_escape()
        self.navigation_release()
        return False

    def poll(self):
        for event in self.controller.mail.drain():
            try:
                self._process_event(event)
            except Exception:
                # A stale/coalesced event must never remove the GLib source.
                # The next explicit refresh can rebuild the current page.
                self.pending = None
                self.set_status(t("界面事件已忽略，请按 5 刷新"), "error")
        if self.waiting_for_first_page and self.page != "loading" and not self.destroyed:
            self.waiting_for_first_page = False
            self.show_all()
        return not self.destroyed

    def _process_event(self, event):
        kind = event["kind"]
        if kind == "speech":
            self.voice.event(event)
            return
        generation = event.get("event_generation")
        if kind == "signed_out":
            if generation is not None and generation < self.event_generation:
                return
            if generation is not None:
                self.event_generation = generation
                self.signed_out_generation = generation
            else:
                self.signed_out_generation = self.event_generation
        elif (kind != "login" and self.signed_out_generation is not None
              and (generation is None or generation <= self.signed_out_generation)):
            # Controller events are coalesced by kind, so a late snapshot
            # can share the same generation as signed_out. Drop it before
            # it can dereference the cleared device/session state.
            return
        if generation is not None:
            if generation < self.event_generation:
                return
            self.event_generation = generation
        if kind == "done":
            if self.pending == event["action"]:
                self.pending = None
            if event["action"] == "load_entry":
                self.lazy_entries_pending.clear()
            return
        if kind == "signed_out":
            self.pending = None
            self.recovered_session = event.get("created_session")
            old_device, old_session = self.device, self.session
            failed_action = event.get("failed_action")
            draft_text = event.get("draft_text")
            unconfirmed = bool(event.get("unconfirmed_write"))
            if event.get("auth_invalid") and self.page in ("compose", "new"):
                self.remember_draft()
            clear_drafts = bool(event.get("logout") or event.get("clear_preferences"))
            if clear_drafts:
                self.drafts.clear()
            if (unconfirmed and failed_action == "send" and isinstance(draft_text, str)
                    and old_device and old_session):
                self.put_draft((old_device["device_id"], old_session["id"]), draft_text)
            self.device = self.session = None
            self.devices = []
            self.sessions = []
            self.account_info = None
            self.account_supported = True
            self.account_retry = False
            if event.get("logout") or event.get("clear_preferences"):
                try:
                    self.preferences.clear_last_session_config()
                    self.preferences.clear_session_modes()
                except (OSError, ValueError):
                    pass
            self.settings_return = "login"
            if self.recovered_session:
                self.pending_notice = t("会话已创建，但配置未完成；重新登录后请检查会话")
            elif unconfirmed:
                self.pending_notice = t("登录已失效，写操作结果未确认；重新登录后请先刷新")
            else:
                self.pending_notice = None
            self.show_login()
            self.restore_pending_notice()
            return
        elif kind == "login":
            self.show_auth(event)
        elif kind == "devices":
            self.pending = None
            self.devices = event["items"]
            self.account_info = None
            if self.page in ("settings", "about", "deepseek", "deepseek_remove"):
                self.settings_return = "devices"
            else:
                self.show_list("devices")
            self.restore_pending_notice()
            self.pending_notice = None
        elif kind == "account":
            self.pending = None
            self.account_info = event["info"]
            if isinstance(event.get("devices"), list) and (event["devices"] or not self.devices):
                self.devices = event["devices"]
            self.account_supported = True
            self.account_retry = False
            self.show_account()
        elif kind == "account_unavailable":
            self.pending = None
            self.account_info = None
            if isinstance(event.get("devices"), list) and (event["devices"] or not self.devices):
                self.devices = event["devices"]
            if event.get("hide_account", True):
                self.account_supported = False
                self.account_retry = False
            else:
                self.account_retry = True
            self.show_list("devices")
            self.set_status(event.get("message", t("账号资料不可用，请在设置中退出登录")), "warning")
        elif kind == "sessions":
            self.pending = None
            self.sessions = event["items"]
            self.more_sessions = event.get("has_more", False)
            self.show_list("sessions")
            self.restore_pending_notice()
            self.pending_notice = None
        elif kind == "created":
            self.pending = None
            self.remember_session_config()
            self.remember_session_mode(event["session"]["id"], event.get("display_mode", self.preferences.display_mode))
            self.open_session(event["session"], created=event.get("created", True))
            if event.get("configuration_error"):
                self.message_return = "thread"
                self.show_text(t("会话已创建，但配置未完成。\n返回会话后按 9 检查设置，请勿重复创建。"), "back", title=t("配置未完成"))
        elif kind == "options" and event["session_id"] == self.options_session_id:
            self.pending = None
            self.options = SessionOptions(event["data"])
            if self.options_session_id is None:
                self.options.apply_last(self.preferences.last_session_config)
            self.show_options()
        elif kind == "configured" and self.session and event["session_id"] == self.session["id"]:
            self.pending = None
            previous_display_mode = self.current_display_mode()
            self.session["agent_config"] = event["values"]
            self.remember_session_config()
            self.remember_session_mode(event["session_id"], event.get("display_mode", self.preferences.display_mode))
            if previous_display_mode != self.current_display_mode():
                self.open_session(self.session)
            else:
                self.show_thread()
        elif kind == "deleted":
            self.pending = None
            self.drafts.pop((event["device_id"], event["session_id"]), None)
            try:
                self.preferences.forget_session_mode(event["device_id"], event["session_id"])
            except (OSError, ValueError):
                self.set_status(t("设置保存失败"), "error")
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
            history_ready = (event.get("history_revision", 0) > self.history_revision
                             or event.get("history_error"))
            if (self.page == "thread" and self.history_view_pending
                    and not event.get("history_loading") and history_ready):
                self.update_thread()
                self.history_view_pending = False
            elif self.page == "thread" and self.follow_live:
                self.update_thread()
            elif self.page == "thread":
                self.thread_dirty = True
                self.show_activity()
            if self.page == "approval" and not any(x["interaction_id"] == self.approval_id for x in event["interactions"]):
                self.show_thread()
            if not self.demo and self.page not in ("account", "logout", "thread", "settings", "setting_choice", "about", "deepseek", "deepseek_remove", "compose", "new", "options", "option_choice", "create_confirm", "config_confirm", "message"):
                self.set_status(t("待处理 {count}", count=len(event["interactions"])) if event["interactions"] else t("运行中") if event["running"] else t("在线") if event["synced"] else t("未同步"), "warning" if event["interactions"] or event["running"] or not event["synced"] else "online")
        elif kind in ("status", "notice") and self.page == "thread":
            self.show_activity()
        elif kind in ("status", "notice") and not self.voice.action and self.page not in ("account", "logout", "settings", "setting_choice", "about", "deepseek", "deepseek_remove", "options", "option_choice", "create_confirm", "config_confirm", "message") and (not self.demo or kind == "notice"):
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
            if event.get("action") == "load_entry":
                self.lazy_entries_pending.clear()
                self.history_view_pending = False
            self.remember_draft()
            self.message_return = ("sessions" if self.page == "delete"
                                   else "directories" if self.page in ("directories", "new", "create_confirm")
                                   else "thread" if self.page in ("thread", "compose", "approval", "stop")
                                   else "devices" if self.page == "account"
                                   else self.page if self.page in ("devices", "sessions") else "login")
            if self.page in ("options", "option_choice", "create_confirm", "config_confirm"):
                self.message_return = "options" if self.options_session_id is None else "thread"
            if event.get("action") == "create":
                self.message_return = "directories"
            self.delete_target = None
            self.show_text(event["message"], "back", title=t("连接提示"))
            self.set_status(t("连接提示"), "error")

    def on_destroy(self, *_):
        self.destroyed = True
        self.cancel_space_timer()
        self.voice.cancel(restore=False)
        self.cancel_escape()
        self.navigation_release()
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
