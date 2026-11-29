"""Native palettes and complete, measured keyboard menus for a 320px display."""
from gi.repository import Gtk, Pango, GLib

from i18n import t

PALETTES = {
    "dark": dict(bg="#25282c", fg="#e8eaed", panel="#30343a", line="#646b75", selected="#414a56",
                 accent="#8ab4f8", online="#81c995", warning="#fdd663", offline="#aab2bd", error="#f28b82",
                 user="#81c995", assistant="#fdd663"),
    "light": dict(bg="#ffffff", fg="#202124", panel="#f0f2f5", line="#a9afb8", selected="#dce7f5",
                  accent="#1557a0", online="#176b3a", warning="#875600", offline="#59636e", error="#b3261e",
                  user="#176b3a", assistant="#875600"),
}


def theme_css(theme):
    p = PALETTES[theme]
    return ("""
* { font-family: 'Noto Sans Mono CJK SC', monospace; font-size: 13px; border-radius: 0; box-shadow: none; }
window, box, scrolledwindow, viewport, list, row { background: %(bg)s; color: %(fg)s; }
#header { background: %(panel)s; padding: 1px 5px; border-bottom: 1px solid %(line)s; }
#header label { background: transparent; }
#title { color: %(fg)s; font-weight: bold; }
#brand { color: %(warning)s; font-weight: bold; }
#status { font-size: 12px; color: %(offline)s; }
#footer { background: %(panel)s; padding: 2px 4px; font-size: 12px; color: %(fg)s; border-top: 1px solid %(line)s; }
#ime { background: %(panel)s; color: %(accent)s; padding: 1px 4px; border-top: 1px solid %(line)s; font-size: 12px; }
row { padding: 3px 6px; border-bottom: 1px solid %(line)s; }
row:selected, row:selected box, row:selected label { background: %(selected)s; color: %(fg)s; }
textview, textview text, entry { background: %(bg)s; color: %(fg)s; caret-color: %(accent)s; }
textview text selection { background: %(selected)s; color: %(fg)s; }
entry { min-height: 24px; padding: 3px; }
scrollbar { min-width: 3px; min-height: 3px; background: %(bg)s; }
scrollbar slider { min-width: 3px; min-height: 12px; background: %(line)s; }
.online, row:selected label.online, #status.online { color: %(online)s; }
.warning, row:selected label.warning, #status.warning { color: %(warning)s; }
.offline, row:selected label.offline, #status.offline { color: %(offline)s; }
.error, row:selected label.error, #status.error { color: %(error)s; }
.accent, row:selected label.accent, #status.accent { color: %(accent)s; }
.user, row:selected label.user { color: %(user)s; }
.assistant, row:selected label.assistant { color: %(assistant)s; }
""" % p).encode("utf-8")


MENUS = {
    "back": [("↑↓", "滚动")],
    "loading": [("ESC", "长按退出")],
    "login": [("6", "登录"), ("7", "设置"), ("ESC", "长按退出")],
    "auth": [("", "手机扫码授权")],
    "devices": [("4", "账号"), ("5", "刷新"), ("7", "设置")],
    "devices_no_account": [("5", "刷新"), ("7", "设置")],
    "account": [("6", "退出登录")],
    "sessions": [("5", "刷新"), ("6", "新建"), ("8", "删除")],
    "delete": [("ESC", "取消"), ("Enter", "删除")],
    "thread": [("5", "最新"), ("6", "输入"), ("7", "审批"), ("8", "停止"), ("9", "配置"), ("0", "朗读")],
    "directory_home": [("7", "手输路径")],
    "directories": [("5", "隐藏项"), ("6", "选定"), ("7", "手输路径")],
    "options_create": [("←→/ZC", "修改"), ("Enter", "创建")],
    "options_edit": [("←→/ZC", "修改"), ("Enter", "保存")],
    "option_choice": [("ESC", "返回"), ("←→/ZC", "选择"), ("Enter", "选择")],
    "create_confirm": [("ESC", "返回配置"), ("Enter", "创建")],
    "config_confirm": [("ESC", "返回配置"), ("Enter", "保存")],
    "compose": [("Enter", "发送"), ("Ctrl+Enter", "换行"), ("Ctrl+Space", "中/英"), ("", "长按空格听写")],
    "compose_ctrl": [("Ctrl+Enter", "发送"), ("Enter", "换行"), ("Ctrl+Space", "中/英"), ("", "长按空格听写")],
    "dictating": [("", "松开空格停止录音"), ("ESC", "取消")],
    "recognizing": [("ESC", "取消听写")],
    "voice_setup": [("Enter", "手机填写")],
    "voice_connected": [("Enter", "更换密钥"), ("Ctrl+D", "移除密钥")],
    "voice_pair": [("ESC", "取消")],
    "voice_remove": [("ESC", "取消"), ("Enter", "移除密钥")],
    "new": [("Ctrl+Space", "中/英")],
    "pinyin": [("1–9/0", "选词"), ("←→/ZC", "翻页"), ("Space", "首选"), ("ESC", "清除"), ("Ctrl+Space", "中/英")],
    "reject": [("5", "拒绝✓"), ("6", "允许"), ("ESC", "取消"), ("Enter", "确认")],
    "approve": [("5", "拒绝"), ("6", "允许✓"), ("ESC", "取消"), ("Enter", "确认")],
    "logout": [("ESC", "取消"), ("Enter", "退出登录")],
    "stop": [("ESC", "取消"), ("Enter", "中断")],
    "settings": [("↑↓", "选择"), ("←→/ZC", "修改"), ("Enter", "进入")],
    "setting_choice": [("ESC", "返回"), ("←→/ZC", "选择"), ("Enter", "选择")],
    "about": [],
}
MENUS["thread_voice"] = MENUS["thread"][:-1] + [("0", "停止朗读")]
MENUS["pinyin_voice"] = MENUS["pinyin"] + [("", "长按空格听写")]


def qr_widget(url, extent=108):
    import qrcode
    qr = qrcode.QRCode(border=4, error_correction=qrcode.constants.ERROR_CORRECT_L)
    qr.add_data(url)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    area = Gtk.DrawingArea()
    area.set_size_request(extent, extent)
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
    return area


class MenuBar(Gtk.Label):
    def __init__(self):
        super().__init__()
        self.set_name("footer")
        self.set_xalign(0)
        self.items = []
        self.hint_timer = None
        self.menu = None

    def set_menu(self, name):
        self.menu = name
        if self.hint_timer:
            GLib.source_remove(self.hint_timer)
            self.hint_timer = None
        self.items = [(key + " " + t(label)).strip() for key, label in MENUS[name]]
        layout = self.create_pango_layout("")
        font = layout.get_font_description() or self.get_pango_context().get_font_description().copy()
        font.set_absolute_size(12 * Pango.SCALE)
        layout.set_font_description(font)
        lines, line = [], ""
        for item in self.items:
            candidate = line + "  " + item if line else item
            layout.set_text(candidate, -1)
            if line and layout.get_pixel_size()[0] > 312:
                lines.append(line)
                line = item
            else:
                line = candidate
        self.set_text("\n".join(lines + [line]))

    def show_hint(self, text, duration=900):
        if self.hint_timer:
            GLib.source_remove(self.hint_timer)
        self.set_text(text)
        def restore():
            self.hint_timer = None
            self.set_menu(self.menu)
            return False
        self.hint_timer = GLib.timeout_add(duration, restore)


def tone(label, name):
    context = label.get_style_context()
    for value in ("online", "offline", "warning", "error", "accent", "user", "assistant"):
        context.remove_class(value)
    if name:
        context.add_class(name)
