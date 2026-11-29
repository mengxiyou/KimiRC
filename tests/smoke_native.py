"""Real GTK widgets, keyboard events and 320x170 screenshots; synthetic data only."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
temporary = tempfile.TemporaryDirectory()
for kind in ("CONFIG", "DATA", "CACHE"):
    os.environ[f"XDG_{kind}_HOME"] = str(Path(temporary.name) / kind)
os.environ.update(LC_ALL="C.UTF-8", LANGUAGE="en")

from main import ClientWindow, Gdk, Gtk
from appearance import MENUS, theme_css
from i18n import set_language, t
from preferences import Preferences
from folding import entry, CHUNK, VISIBLE_ITEMS
from timeline import MORE
from app_info import VERSION, EMAIL, AUTHOR_NAMES, PROJECT_URL

output = ROOT / "build/smoke"
output.mkdir(parents=True, exist_ok=True)
window = ClientWindow(demo=True)


def pump(seconds=0.2):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        while Gtk.events_pending():
            Gtk.main_iteration_do(False)
        time.sleep(0.005)


def wait_for(predicate, timeout=4):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError(f"Timed out at page {window.page}, pending {window.pending}")
        pump(0.03)
    pump()


def key(name):
    subprocess.run(["xdotool", "key", "--clearmodifiers", name], check=True)
    pump()


def hold(name, seconds=.8):
    subprocess.run(["xdotool", "keydown", name], check=True)
    try:
        pump(seconds)
    finally:
        subprocess.run(["xdotool", "keyup", name], check=True)
        pump()


def screenshot(name):
    pump()
    width, height = window.get_size()
    assert (width, height) == (320, 170), (width, height, window.page)
    Gdk.pixbuf_get_from_window(window.get_window(), 0, 0, width, height).savev(str(output / name), "png", [], [])


def check_voice_controls():
    calls = []
    original = window.controller.voice_command
    window.controller.voice_command = lambda action, token, value=None: calls.append((action, token, value)) or True
    try:
        selected = window.live_folds.entries[window.live_folds.index]["text"]
        key("0")
        assert calls[-1] == ("speak", window.voice.serial, selected)
        assert window.footer.menu == "thread_voice"
        screenshot("native-voice-read.png")
        key("0")
        assert calls[-1][0] == "cancel" and window.footer.menu == "thread"
        key("6")
        window.editor.get_buffer().set_text("AB")
        buffer = window.editor.get_buffer()
        buffer.place_cursor(buffer.get_iter_at_offset(1))
        subprocess.run(["xdotool", "keydown", "0", "keydown", "space", "key", "d", "keyup", "space", "keyup", "0"], check=True)
        pump()
        assert window.editor_text() == "A0 dB" and not window.voice.action
        buffer.set_text("AB")
        buffer.place_cursor(buffer.get_iter_at_offset(1))
        key("space")
        assert window.editor_text() == "A B" and not window.voice.action
        key("0")
        assert window.editor_text() == "A 0B" and not window.chinese
        key("BackSpace")
        hold("0")
        zeros = window.editor_text()[2:-1]
        assert zeros and set(zeros) == {"0"} and not window.chinese
        buffer.set_text("A B")
        buffer.place_cursor(buffer.get_iter_at_offset(2))
        key("Shift_L")
        assert not window.chinese
        before = list(calls)
        subprocess.run(["xdotool", "keydown", "Control_L", "keydown", "space"], check=True)
        try:
            wait_for(lambda: window.chinese)
            pump(.85)  # Key repeat with Ctrl still down.
            assert window.chinese and calls == before
            subprocess.run(["xdotool", "keyup", "Control_L"], check=True)
            pump(.8)  # Space stays down after Ctrl is released.
        finally:
            subprocess.run(["xdotool", "keyup", "space", "Control_L"], check=True)
            pump()
        assert calls == before and not window.voice.action
        assert window.chinese and window.editor_text() == "A B"
        key("n")
        key("i")
        assert window.ime.raw == "ni"
        # A tap chooses the first candidate. A hold from the same state records.
        first = window.ime.candidates[0]
        before = window.editor_text()
        key("space")
        assert window.editor_text() == before[:2] + first + before[2:] and not window.ime.raw
        key("n")
        key("i")
        before = window.editor_text()
        count = len(calls)
        subprocess.run(["xdotool", "keydown", "space"], check=True)
        wait_for(lambda: window.voice.action == "record")
        token = window.voice.serial
        pump(.8)
        assert window.ime.raw == "ni" and window.editor_text() == before
        assert calls[count:] == [("record", token, None)]
        subprocess.run(["xdotool", "keyup", "space"], check=True)
        wait_for(lambda: window.voice.action == "recognizing")
        assert calls[count:] == [("record", token, None), ("finish", token, None)]
        window.controller.mail.put("speech", token=token, state="recording")
        pump()
        assert window.status.get_text() == t("正在识别")
        key("Escape")
        assert not window.voice.action and window.ime.raw == "ni" and window.editor_text() == before
        # Zero still selects the tenth candidate on a full page.
        with patch.object(window, "ime_candidate_page", return_value=(0, 10)):
            tenth = window.ime.candidates[9]
            key("0")
            assert window.chinese and window.editor_text() == before[:-1] + tenth + "B"
        before = window.editor_text()
        key("n")
        key("i")
        key("ctrl+space")
        assert not window.chinese and window.editor_text() == before[:-1] + "niB"
        buffer.set_text("A B")
        buffer.place_cursor(buffer.get_iter_at_offset(2))
        subprocess.run(["xdotool", "keydown", "space"], check=True)
        wait_for(lambda: window.voice.action == "record")
        token = window.voice.serial
        assert calls[-1] == ("record", token, None)
        assert window.status.get_text() == t("准备录音")
        screenshot("native-voice-open-mic.png")
        window.controller.mail.put("speech", token=token, state="recording")
        pump()
        assert window.status.get_text() == t("正在录音")
        screenshot("native-voice-record.png")
        key("ctrl+Return")
        key("Return")
        assert window.page == "compose" and window.editor_text() == "A B"
        subprocess.run(["xdotool", "keyup", "space"], check=True)
        wait_for(lambda: window.voice.action == "recognizing")
        assert calls[-1] == ("finish", token, None)
        key("ctrl+space")
        assert not window.chinese and window.voice.action == "recognizing"
        key("ctrl+Return")
        assert window.page == "compose" and not window.pending
        window.controller.mail.put("speech", token=token, state="text", text="合成听写")
        wait_for(lambda: window.editor_text() == "A 合成听写B")
        assert window.page == "compose" and not window.pending
        screenshot("native-voice-draft.png")
        subprocess.run(["xdotool", "keydown", "space"], check=True)
        wait_for(lambda: window.voice.action == "record")
        token = window.voice.serial
        key("Escape")
        subprocess.run(["xdotool", "keyup", "space"], check=True)
        window.controller.mail.put("speech", token=token, state="text", text="过期结果")
        pump()
        assert calls[-1] == ("cancel", token, None)
        assert not window.voice.action and window.editor_text() == "A 合成听写B"
        # A nearly full draft must keep the suffix after the insertion point.
        prefix = "A" * 8183
        buffer.set_text(prefix + "TAIL")
        buffer.place_cursor(buffer.get_iter_at_offset(len(prefix)))
        key("ctrl+space")
        key("n")
        key("i")
        hold("space")
        assert window.voice.action == "recognizing"
        window.controller.mail.put("speech", token=window.voice.serial, state="text", text="abcdef")
        wait_for(lambda: not window.voice.action)
        assert window.editor_text() == prefix + "niabcTAIL"
        key("Escape")
        assert window.page == "thread"
    finally:
        window.controller.voice_command = original


try:
    wait_for(lambda: window.page == "devices")
    subprocess.run(["xdotool", "search", "--name", "KimiRC", "windowfocus"], check=True, stdout=subprocess.DEVNULL)
    assert window.preferences.language == 'system' and window.title.get_text() == 'Devices'
    assert window.brand.get_text() == 'KimiRC'
    screenshot('native-home-en-dark.png')
    key('4')
    wait_for(lambda: window.page == 'account' and window.account_info is not None)
    account_labels = window.scroll.get_child().get_child().get_children()
    assert 'Account ID' in '\n'.join(label.get_text() for label in account_labels)
    assert 'Devices' not in '\n'.join(label.get_text() for label in account_labels)
    assert 'Online devices' not in '\n'.join(label.get_text() for label in account_labels)
    screenshot('native-account-en-dark.png')
    key('6')
    assert window.page == 'logout'
    key('Escape')
    assert window.page == 'account'
    key('4')
    assert window.page == 'devices'
    posted = []
    original_post = window.controller.post
    window.controller.post = lambda action, **data: posted.append((action, data)) or True
    window.account_retry = True
    window.refresh()
    assert posted[-1][0] == 'account'
    window.pending = None
    window.page = 'account'
    window.refresh()
    assert posted[-1][0] == 'account'
    window.pending = None
    window.controller.post = original_post
    window.page = 'devices'
    window.show_list('devices')
    key('7')
    assert window.page == 'settings'
    screenshot('native-settings-en-dark.png')
    key('c')  # Cardputer right alias: system -> Chinese directly in the list.
    assert window.preferences.language == 'zh' and window.title.get_text() == '设置'
    key('z')  # Cardputer left alias: Chinese -> system.
    assert window.preferences.language == 'system' and window.title.get_text() == 'Settings'
    key('Return')  # Enter opens the language choices.
    key('Right')   # system -> Chinese, then return to the settings list.
    assert window.title.get_text() == '设置'
    key('Return')  # Enter opens the language choices again.
    key('Right')   # Chinese -> English.
    assert window.title.get_text() == 'Settings'
    key('Down')
    key('Return')  # Enter opens the theme choices.
    key('Right')   # dark -> white.
    assert window.preferences.theme == 'light'
    screenshot('native-settings-en-light.png')
    key('Escape')
    assert window.page == 'devices'
    screenshot('native-home-en-light.png')
    key('7')
    key('Return')  # English -> system, still English.
    key('Right')
    assert window.preferences.language == 'system' and window.title.get_text() == 'Settings'
    key('Return')  # system -> Chinese.
    key('Right')
    screenshot('native-settings-zh-light.png')
    key('Escape')
    screenshot('native-home-zh-light.png')
    key('7')
    key('Down')
    key('Return')  # white -> dark
    key('Left')
    screenshot('native-settings-zh-dark.png')
    key('Down')
    assert window.listbox.get_selected_row().get_index() == 2
    key('Right')
    assert window.preferences.send_key == 'ctrl_enter'
    key('Left')
    assert window.preferences.send_key == 'enter'
    key('Return')  # Enter opens the send-key choices.
    key('Right')
    assert window.preferences.send_key == 'ctrl_enter'
    key('Return')  # Enter opens the choices again.
    key('Left')
    assert window.preferences.send_key == 'enter'
    key('Down')
    assert window.listbox.get_selected_row().get_index() == 3
    key('Right')
    assert window.preferences.input_method == 'pinyin'
    key('Return')
    key('Left')
    assert window.preferences.input_method == 'english'
    key('Down')
    assert window.listbox.get_selected_row().get_index() == 4
    key('Return')
    key('Right')
    assert window.preferences.display_mode == 'detailed'
    key('Escape')
    stored = Preferences()
    assert (stored.language, stored.theme, stored.send_key, stored.input_method, stored.display_mode) == ('zh', 'dark', 'enter', 'english', 'detailed')
    # Exercise every menu in both languages/palettes, using actual Pango layout.
    # A width assertion catches clipping even when the last menu appears in text.
    for language in ('en', 'zh'):
        for theme in ('dark', 'light'):
            set_language(language)
            window.preferences.language = language
            window.css.load_from_data(theme_css(theme))
            window.show_list('devices')
            pump(.03)
            labels = window.listbox.get_row_at_index(0).get_child().get_children()
            foreground = labels[0].get_style_context().get_color(labels[0].get_state_flags())
            assert (max(foreground.red, foreground.green, foreground.blue) < .3 if theme == 'light'
                    else min(foreground.red, foreground.green, foreground.blue) > .8), (theme, foreground)
            online = labels[1].get_style_context().get_color(labels[1].get_state_flags())
            assert online.green > online.red, (theme, online)
            for menu in MENUS:
                window.footer.set_menu(menu)
                pump(.03)
                layout = window.footer.get_layout()
                assert layout.get_pixel_size()[0] <= 312, (language, theme, menu, layout.get_pixel_size())
                assert layout.get_line_count() <= 2, (language, menu)
                assert not layout.is_ellipsized(), (language, menu)
                assert all(item in window.footer.get_text() for item in window.footer.items)
                assert tuple(window.get_size()) == (320, 170)
            window.show_settings(7)
            pump()
            rows = window.listbox.get_children()
            row = window.listbox.get_selected_row()
            assert row == rows[-1]
            assert [r.get_child().get_text() for r in rows[-3:]] == [t("DeepSeek 语音"), t("退出登录"), t("关于")]
            assert row.translate_coordinates(window, 0, row.get_allocated_height())[1] <= window.footer.get_allocation().y
            screenshot(f'native-settings-last-{language}-{theme}.png')
            before = window.preferences.path.read_bytes()
            key('Return')
            assert window.page == 'about'
            labels = window.body.get_children()[0].get_children()
            about = '\n'.join(label.get_text() for label in labels)
            assert len(labels) == 4
            assert VERSION in about and EMAIL in about
            assert AUTHOR_NAMES[language] in about
            assert PROJECT_URL.removeprefix('https://') in about
            assert all(label.get_layout().get_pixel_size()[0] <= 304 for label in labels)
            window.controller.mail.put('devices', items=window.devices)
            window.controller.mail.put('notice', text='synthetic background notice')
            pump()
            assert window.page == 'about' and window.status.get_text() == ''
            screenshot(f'native-about-{language}-{theme}.png')
            key('Escape')
            assert window.page == 'settings' and window.listbox.get_selected_row().get_child().get_text() == t("关于")
            assert window.preferences.path.read_bytes() == before
            key('Up')
            key('Return')
            assert window.page == 'logout'
            key('Escape')
            assert window.page == 'settings' and window.listbox.get_selected_row().get_child().get_text() == t("退出登录")
            key('Up')
            key('Return')
            assert window.page == 'deepseek' and window.footer.menu == 'voice_setup'
            window.controller.mail.put('devices', items=window.devices)
            pump()
            assert window.page == 'deepseek'
            screenshot(f'native-voice-key-{language}-{theme}.png')
            with patch.object(window.controller, 'voice_command', return_value=True) as command:
                key('Return')
                token = window.voice.serial
                command.assert_called_with('pair', token, language)
                window.controller.mail.put('speech', token=token, state='pair_ready',
                                           url='https://192.0.2.20:54321/this-is-only-a-test-code',
                                           fingerprint='0123456789ABCDEF' * 4)
                pump()
                assert window.voice.action == 'pair' and window.footer.menu == 'voice_pair'
                screenshot(f'native-voice-phone-{language}-{theme}.png')
                key('Escape')
                command.assert_called_with('cancel', token)
                assert window.footer.menu == 'voice_setup' and not window.voice.action
            key('ctrl+d')
            assert window.page == 'deepseek_remove'
            key('Escape')
            assert window.page == 'deepseek' and window.footer.menu == 'voice_setup'
            key('Escape')
            assert window.page == 'settings' and window.listbox.get_selected_row().get_child().get_text() == t("DeepSeek 语音")
    window.preferences.language = stored.language
    # Reproduce overflow with complete, long action labels: the final action
    # must move to a visible second line, never shrink or disappear.
    set_language('en')
    window.show_list('devices')
    MENUS['overflow-regression'] = [('4', '返回'), ('5', '刷新'), ('6', '新建'), ('7', '设置'), ('Enter', '确认工作目录')]
    window.footer.set_menu('overflow-regression')
    pump()
    assert window.footer.get_layout().get_line_count() == 2
    assert window.footer.get_layout().get_pixel_size()[0] <= 312
    assert window.footer.get_text().endswith('Enter Confirm working folder')
    assert tuple(window.get_size()) == (320, 170)
    del MENUS['overflow-regression']
    set_language(stored.resolved_language)
    window.css.load_from_data(theme_css(stored.theme))
    window.show_list('devices')
    screenshot("native-devices.png")
    key("Return")
    wait_for(lambda: window.page == "sessions")
    screenshot("native-sessions.png")
    key('Down')
    key('Down')
    deleting = window.sessions[2]['id']
    window.drafts[(window.device['device_id'], deleting)] = 'synthetic draft'
    key('8')
    assert window.page == 'delete' and window.delete_target['id'] == deleting
    assert 'ESC' in window.footer.get_text() and 'Enter' in window.footer.get_text()
    screenshot('native-delete-confirm.png')
    key('Escape')
    assert window.page == 'sessions' and len(window.sessions) == 3
    assert window.listbox.get_selected_row().get_index() == 2
    key('8')
    key('Return')  # Synthetic deletion only, confirmed explicitly.
    wait_for(lambda: window.page == 'sessions' and window.pending is None and len(window.sessions) == 2)
    assert all(s['id'] != deleting for s in window.sessions)
    assert (window.device['device_id'], deleting) not in window.drafts
    key('5')
    wait_for(lambda: window.pending is None)
    assert len(window.sessions) == 2
    window.more_sessions = True
    window.show_list('sessions')
    key('Down')
    key('Down')
    key('8')
    assert window.page == 'sessions' and window.delete_target is None
    window.more_sessions = False
    window.show_list('sessions')
    key("6")
    wait_for(lambda: window.page == "directories" and window.directory_catalog)
    screenshot("native-directory-home.png")
    key("Return")
    wait_for(lambda: window.directory_data and window.directory_data['path'] == '/demo/cardputer')
    screenshot("native-directories.png")
    key("Return")
    wait_for(lambda: window.directory_data['path'] == '/demo/cardputer/apps')
    key("4")
    wait_for(lambda: window.directory_data['path'] == '/demo/cardputer')
    key("5")
    wait_for(lambda: window.directory_data['show_hidden'])
    assert any(item['name'] == '.config' for item in window.directory_rows)
    key("6")
    wait_for(lambda: window.page == 'options' and window.options is not None)
    assert window.create_path == '/demo/cardputer'
    screenshot('native-session-options.png')
    key('c')  # Cardputer right alias: directly change the selected model.
    assert window.options.values['model'] == 'demo/basic'
    key('z')  # Cardputer left alias: restore the selected model.
    assert window.options.values['model'] == 'demo/kimi'
    key('Escape')  # Leave without creating; the empty-session flow below tests Enter.
    assert window.page == 'directories' and not window.controller.demo_configs
    key("7")
    assert window.page == 'new' and window.editor_text() == '/demo/cardputer'
    key("0")
    assert window.editor_text().endswith("0")
    key("ctrl+space")
    assert window.chinese and window.editor_text().endswith("0")
    key("n")
    key("i")
    assert window.ime.raw == "ni"
    key("ctrl+space")
    assert not window.chinese and window.editor_text().endswith("0ni")
    key("ctrl+a")
    subprocess.run(["xdotool", "type", "--clearmodifiers", "/demo/empty"], check=True)
    pump()
    key("Return")
    wait_for(lambda: window.page == 'directories' and window.directory_data['path'] == '/demo/empty')
    assert not window.directory_rows and not window.editor
    key("6")
    wait_for(lambda: window.page == 'options' and window.options is not None)
    # Every field is changed in place with Z/C; Enter creates directly.
    key('Down')  # Thinking strength.
    key('c')     # high -> max.
    key('Down')  # Permission.
    key('c')     # manual -> yolo.
    selected_config = dict(model='demo/kimi', thinking='max', permission_mode='yolo')
    assert window.options.values == selected_config
    assert not window.controller.demo_configs
    key("Return")  # Creates a synthetic session only, never a real account session.
    wait_for(lambda: window.page == 'thread' and window.snapshot['synced'])
    assert window.session['metadata']['cwd'] == '/demo/empty'
    assert window.controller.demo_configs[window.session['id']] == selected_config
    assert not [e for e in window.live_folds.entries if not e.get('action')]
    screenshot('native-empty-session.png')
    key('6')
    assert window.page == 'compose'
    subprocess.run(['xdotool', 'type', '--clearmodifiers', 'first message'], check=True)
    key('Return')
    wait_for(lambda: window.page == 'thread' and 'first message' in window.snapshot['text'])
    key("4")
    wait_for(lambda: window.page == 'sessions')
    key("Return")
    wait_for(lambda: window.snapshot["synced"] and window.snapshot.get('history_ready'))
    window.preferences.save_session_mode(window.device['device_id'], window.session['id'], 'compact')
    window.show_thread()
    compact_bad = [item for item in window.live_folds.entries
                   if not item.get('action') and item.get('role') not in ('user_message', 'assistant_message')]
    assert not compact_bad, compact_bad
    window.preferences.save_session_mode(window.device['device_id'], window.session['id'], 'detailed')
    window.show_thread()
    assert window.folded and not window.live_folds.expanded
    assert window.live_folds.entries[0]['id'] == MORE
    assert len(window.live_folds.entries) >= 5
    assert '5 最新' in window.footer.get_text() and '历史' not in window.footer.get_text()
    assert all(e['id'] != ('demo-turn', 'internal') for e in window.live_folds.entries)
    assert window.status.get_text() == '待确认'
    assert window.live_folds.index == len(window.live_folds.entries) - 1
    user_heading = next(window.folded.rows[item['id']]['heading'] for item in window.live_folds.entries if item.get('role') == 'user_message')
    kimi_heading = next(window.folded.rows[item['id']]['heading'] for item in window.live_folds.entries if item.get('role') == 'assistant_message')
    user_color = user_heading.get_style_context().get_color(user_heading.get_state_flags())
    kimi_color = kimi_heading.get_style_context().get_color(kimi_heading.get_state_flags())
    user_meta = next(window.folded.rows[item['id']]['meta'] for item in window.live_folds.entries if item.get('role') == 'user_message')
    meta_color = user_meta.get_style_context().get_color(user_meta.get_state_flags())
    assert user_color.green > user_color.red and kimi_color.red > kimi_color.green
    assert meta_color.red > 0.7 and meta_color.green > 0.7 and meta_color.blue > 0.7
    screenshot("native-thread.png")
    for expanded in (True, False):
        row = window.folded.rows[window.live_folds.selected]['row']
        x, y = row.translate_coordinates(window, 12, 10)
        xid = subprocess.check_output(['xdotool', 'getwindowfocus'], text=True).strip()
        subprocess.run(['xdotool', 'mousemove', '--window', xid, str(x), str(y), 'click', '1'], check=True)
        pump(.5)  # Two individual clicks, outside GTK's double-click interval.
        assert (window.live_folds.selected in window.live_folds.expanded) == expanded, (expanded, window.live_folds.selected)
    key('Up')
    selected = window.live_folds.selected
    assert window.live_folds.entries[window.live_folds.index]['title'].endswith('Shell')
    key('Return')
    assert selected in window.live_folds.expanded
    screenshot('native-tool-expanded.png')
    key('Down')
    key('Return')
    selected = window.live_folds.selected
    assert len(window.live_folds.expanded) == 2
    widgets = window.folded.rows[selected]
    assert abs(widgets['row'].get_allocation().y - window.folded.get_vadjustment().get_value()) <= 1
    assert widgets['scroll'].get_allocated_height() >= 84, widgets['scroll'].get_allocation()
    body_adjustment = widgets['scroll'].get_vadjustment()
    if body_adjustment.get_upper() - body_adjustment.get_page_size() > 1:
        old_offset = body_adjustment.get_value()
        body_adjustment.set_value(min(old_offset + 1, body_adjustment.get_upper() - body_adjustment.get_page_size()))
        pump()
        assert window.live_folds.offsets[selected] > old_offset
    screenshot('native-expanded-full-height.png')
    while window.live_folds.offsets[selected] > 0:
        key('z')
    # Cardputer's bare Z/C keys must work without Fn. Standard arrows alone
    # miss the bare-letter input route; verify both aliases and their direction.
    for forward, backward in (('c', 'z'), ('C', 'Z'), ('Right', 'Left'), ('Next', 'Prior')):
        key(forward)
        assert window.live_folds.offsets[selected] > 0, forward
        assert window.live_folds.selected == selected
        key(backward)
        assert window.live_folds.offsets[selected] == 0, backward
    key('z')
    assert window.footer.get_text() == '已到开头'
    assert window.status.get_text() == '待确认'
    key('Right')
    assert window.live_folds.offsets[selected] > 0
    offset = window.live_folds.offsets[selected]
    saved_entries = window.snapshot['entries']
    window.snapshot = {**window.snapshot, 'entries': saved_entries + [entry(('new', 'item'), 'Kimi', 'Synthetic new item')]}
    window.update_thread()
    pump()
    assert not window.follow_live
    assert window.live_folds.selected == selected and window.live_folds.offsets[selected] == offset
    assert ('new', 'item') not in window.live_folds.expanded
    key('5')
    assert window.follow_live and window.live_folds.selected == ('new', 'item')
    window.snapshot['entries'] += [entry(('new', 'item2'), 'Kimi', 'Next live item')]
    window.update_thread()
    pump()
    assert window.live_folds.selected == ('new', 'item2') and ('new', 'item2') not in window.live_folds.expanded
    key('Return')
    assert not window.follow_live and ('new', 'item2') in window.live_folds.expanded
    window.snapshot['entries'] += [entry(('new', 'item3'), 'Kimi', 'After Enter')]
    window.update_thread()
    pump()
    assert window.live_folds.selected == ('new', 'item2')
    screenshot('native-thread-expanded.png')
    window.snapshot['entries'] = saved_entries
    window.update_thread()
    pump()
    # Top row replaces the separate history page. Bare F also enters manual reading.
    while window.live_folds.selected != MORE:
        key('f')
    assert not window.follow_live
    old_count = len(window.live_folds.entries)
    screenshot('native-more.png')
    key('Return')
    wait_for(lambda: not window.snapshot['history_loading'] and len(window.live_folds.entries) > old_count)
    assert window.page == 'thread'
    assert window.live_folds.index == 1 and not window.live_folds.entries[0]['enabled']
    assert window.live_folds.entries[1]['text'] == '第 1 轮历史问题'
    key('x')
    key('Return')
    key('c')
    assert window.live_folds.offsets[window.live_folds.selected] > 0
    screenshot('native-history.png')
    key('z')
    assert window.live_folds.offsets[window.live_folds.selected] == 0
    key('5')
    assert window.follow_live and window.live_folds.selected == selected
    subprocess.run(['xdotool', 'keydown', 'Up'], check=True)
    pump(.8)
    subprocess.run(['xdotool', 'keyup', 'Up'], check=True)
    first_message = next(i for i, item in enumerate(window.live_folds.entries) if not item.get('action'))
    assert window.live_folds.index == first_message
    subprocess.run(['xdotool', 'keydown', 'Down'], check=True)
    pump(.8)
    subprocess.run(['xdotool', 'keyup', 'Down'], check=True)
    assert window.live_folds.index == len(window.live_folds.entries) - 1
    key('5')
    assert window.follow_live
    assert selected in window.live_folds.expanded
    key('Return')
    assert not window.follow_live and selected not in window.live_folds.expanded
    saved_entries = window.snapshot['entries']
    # Activity remains in the header; ordinary connection notices cannot overwrite it.
    for activity, label in [('thinking', '思考中'), ('working', '工作中'), ('waiting', '待确认'), ('stopped', '已停止')]:
        window.controller.mail.put('conversation', **{k:v for k,v in dict(window.snapshot, activity=activity).items() if k!='kind'})
        window.controller.mail.put('status', text='online')
        pump()
        assert window.status.get_text() == label
        screenshot('native-status-' + activity + '.png')
    key('5')  # Resume following before configuration/background update test.
    key('9')
    wait_for(lambda: window.page == 'options' and window.options is not None)
    before_config = dict(window.options.values)
    key('Down')
    key('c')  # Move thinking strength one step right.
    key('Down')
    key('c')  # Move permission one step right.
    edited_config = dict(window.options.values)
    assert window.options.values == edited_config
    assert window.controller.demo_configs.get(window.session['id'], before_config) == before_config
    # New content cannot close a config editor, but is followed on return.
    window.controller.mail.put('conversation', **{k: v for k, v in dict(window.snapshot,
        entries=saved_entries + [entry(('new', 'delta'), 'Kimi', 'New while configuring')]).items() if k != 'kind'})
    pump()
    assert window.page == 'options'
    key('Return')
    wait_for(lambda: window.page == 'thread' and window.pending is None)
    assert window.session['agent_config'] == edited_config
    assert window.live_folds.selected == ('new', 'delta')
    assert ('new', 'delta') not in window.live_folds.expanded
    key('9')
    wait_for(lambda: window.page == 'options' and window.options is not None)
    assert window.options.values == window.session['agent_config']
    key('Escape')
    key("6")
    assert window.page == "compose"
    subprocess.run(["xdotool", "type", "--clearmodifiers", "--delay", "30", "test456 FXzC /?:"], check=True)
    pump()
    assert window.editor_text() == "test456 FXzC /?:", window.editor_text()
    buffer = window.editor.get_buffer()
    buffer.insert_at_cursor("，。！？、；：,.;!?[]()")
    pump()
    assert window.editor_text() == "test456 FXzC /?:，。！？、；：,.;!?[]()", window.editor_text()
    key('ctrl+Return')
    assert window.page == 'compose' and window.editor_text().endswith('\n')
    key('BackSpace')
    screenshot("native-compose.png")
    key("ctrl+space")
    assert window.chinese, window.status.get_text()
    subprocess.run(["xdotool", "type", "--clearmodifiers", "--delay", "60", "nihao"], check=True)
    pump()
    assert window.ime.raw == "nihao" and window.ime.candidates[0] == "你好"
    first_start, first_end = window.ime_candidate_page()
    assert first_start == 0 and first_end - first_start > 3
    assert "▶" in window.ime_label.get_text()
    screenshot("native-pinyin.png")
    key("c")
    assert window.ime_page == 1 and "◀" in window.ime_label.get_text()
    key("z")
    assert window.ime_page == 0 and "◀" not in window.ime_label.get_text()
    key("ctrl+Return")
    assert window.page == "compose" and window.ime.raw == "nihao"
    key("space")
    assert window.editor_text().endswith("你好"), window.editor_text()
    subprocess.run(["xdotool", "type", "--clearmodifiers", "ni"], check=True)
    pump()
    key("Escape")
    assert window.page == "compose" and not window.ime.raw
    subprocess.run(["xdotool", "type", "--clearmodifiers", "ni"], check=True)
    pump()
    key('Return')  # Bare Enter commits unfinished pinyin; it must not send.
    assert window.page == 'compose' and not window.ime.raw and window.editor_text().endswith('你好ni')
    key('BackSpace')
    key('BackSpace')
    key("ctrl+space")
    assert not window.chinese
    key("BackSpace")
    key("BackSpace")
    assert window.editor_text() == "test456 FXzC /?:，。！？、；：,.;!?[]()"
    key("Escape")
    pump(1.1)  # A short ESC must not turn into a delayed long press.
    assert not window.destroyed and window.page == "thread"
    key("6")
    assert window.editor_text() == "test456 FXzC /?:，。！？、；：,.;!?[]()"
    key("Return")
    wait_for(lambda: window.page == "thread" and not window.pending)
    assert "test456 FXzC /?:" in window.snapshot["text"]
    key("7")
    assert window.page == "approval" and not window.approval_choice
    screenshot("native-approval.png")
    key("Return")
    wait_for(lambda: window.page == "thread" and not window.snapshot["interactions"])
    # Switch through the real settings UI; then verify the inverse shortcuts.
    window.settings_return = 'devices'
    window.show_settings(2)
    key('Return')
    key('Right')
    assert Preferences().send_key == 'ctrl_enter'
    window.show_thread()
    key('6')
    key('Return')  # Empty Enter adds a line in the alternative mode.
    assert window.page == 'compose' and window.editor_text() == '\n'
    key('ctrl+Return')  # Whitespace alone cannot be submitted.
    assert window.page == 'compose' and not window.pending
    subprocess.run(['xdotool', 'type', '--clearmodifiers', 'alternate send'], check=True)
    pump()
    screenshot('native-compose-ctrl-send.png')
    key('ctrl+Return')
    wait_for(lambda: window.page == 'thread' and not window.pending)
    assert '\nalternate send' in window.snapshot['text']
    check_voice_controls()
    window.show_auth(dict(code="DEMO-ONLY", url="https://auth.kimi.com/demo?code=DEMO-ONLY"))
    screenshot("native-auth-demo.png")
    subprocess.run(["xdotool", "keydown", "Escape"], check=True)
    pump(0.85)
    assert window.destroyed
    subprocess.run(["xdotool", "keyup", "Escape"], check=True)
    assert not window.controller.thread.is_alive(), "Network thread leaked"
    window = ClientWindow(demo=True)
    wait_for(lambda: window.page == 'devices')
    subprocess.run(["xdotool", "search", "--name", "KimiRC", "windowfocus"], check=True, stdout=subprocess.DEVNULL)
    assert window.title.get_text() == '设备' and window.preferences.theme == 'dark'
    assert window.preferences.send_key == 'ctrl_enter'
    window.show_login()
    key('7')
    assert window.page == 'settings' and window.settings_return == 'login'
    key('4')
    assert window.page == 'login'
    window.destroy()
    assert not any("WebKit" in line for line in Path("/proc/self/maps").read_text().splitlines())
    print("PASS: native GTK brand/navigation, activity states, automatic REST history and inline More, system events hidden, default collapse, manual reading freezes follow and 5 Latest resumes, session configuration, background updates preserve editor, empty session, deletion, paging, menus in 2 languages x 2 themes, settings, pinyin, send guard, digits, drafts, approval, ESC, shutdown, 320x170 screenshots; no WebKit loaded")
finally:
    if not window.destroyed:
        window.destroy()
    temporary.cleanup()
