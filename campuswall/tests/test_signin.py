"""Telling the sign-in screens of WeChat apart from what the screen shows.

The lines here are what the OCR read off the real sign-in windows on the host; the check itself
is only the matching, so no display is needed.
"""
import types
import unittest

from collector import wechat


class Screen:
    """What the OCR read from a sign-in window."""

    def __init__(self, *lines, qr=False):
        self.lines_ = lines
        self.qr = qr

    def has_qr(self, image):
        return self.qr

    def text(self, image):
        return "\n".join(self.lines_)


class SignInStateTest(unittest.TestCase):
    def test_prelogin_offers_the_log_in_button(self):
        screen = Screen("Weixin", "×", "小", "Log In", "Transferfilesonly", "SwitchAccount")
        self.assertEqual(wechat.WeChat(ocr=screen).classify_login(None), ("prelogin", "已保存的账号等待点击登录"))
        # With the space the OCR may keep, and in Chinese.
        self.assertEqual(wechat.WeChat(ocr=Screen("微信", "登 录", "仅传输文件")).classify_login(None)[0], "prelogin")

    def test_confirmation_on_the_phone_is_waited_for(self):
        state, _ = wechat.WeChat(ocr=Screen("Weixin", "ConfirmonPhone", "Cancel")).classify_login(None)
        self.assertEqual(state, "confirm_phone")
        state, _ = wechat.WeChat(ocr=Screen("微信", "请在手机上确认登录")).classify_login(None)
        self.assertEqual(state, "confirm_phone")

    def test_a_qr_code_needs_a_scan(self):
        state, _ = wechat.WeChat(ocr=Screen("Weixin", qr=True)).classify_login(None)
        self.assertEqual(state, "qr")

    def test_a_security_check_is_left_to_a_person(self):
        state, _ = wechat.WeChat(ocr=Screen("Weixin", "Security Verification")).classify_login(None)
        self.assertEqual(state, "verification")

    def test_a_screen_that_is_not_understood_is_not_guessed(self):
        self.assertEqual(wechat.WeChat(ocr=Screen("Weixin")).classify_login(None)[0], "unknown")
        self.assertEqual(wechat.WeChat().classify_login(None)[0], "unknown")

    def test_the_log_in_button_is_pressed_where_it_was_read(self):
        class Pointer:
            clicked = None

            def click(self, x, y):
                self.clicked = (x, y)

        class Lines(Screen):
            def lines(self, image):
                return [("Switch Account", 0.9, (7, 352, 115, 15)), ("Log In", 0.98, (122, 297, 49, 21))]

        client = wechat.WeChat(ocr=Lines("Log In"))
        client.bus = types.SimpleNamespace(pointer=Pointer())
        client.sign_in_window = type("Window", (), {"x": 574, "y": 252})()
        client.sign_in_image = object()
        self.assertTrue(client.press_login())
        self.assertEqual(client.bus.pointer.clicked, (574 + 122 + 24, 252 + 297 + 10))



class FixedChatEntryTest(unittest.TestCase):
    def test_find_chat_row_matches_exact_alias_and_ignores_right_pane(self):
        lines = [
            ("File Transfer", 0.96, (121, 369, 96, 21)),
            ("文件传输助手", 0.98, (420, 200, 120, 20)),  # right pane must be ignored
            ("校园群", 0.99, (122, 100, 60, 20)),
        ]
        self.assertEqual(wechat.find_chat_row(lines, 910, "文件传输助手"), (121 + 48, 369 + 10))
        self.assertEqual(wechat.find_chat_row(lines, 910, "File Transfer"), (121 + 48, 369 + 10))
        self.assertEqual(wechat.find_chat_row(lines, 910, "校园群"), (122 + 30, 100 + 10))
        self.assertIsNone(wechat.find_chat_row(lines, 910, "不存在会话"))

    def test_find_entry_target_picks_bottom_most_card_in_message_area_only(self):
        lines = [
            ("[Mini Program] 云上校友圈", 0.95, (123, 120, 131, 18)),  # left chat list -> ignored
            ("云上校友圈", 0.99, (400, 160, 90, 20)),                  # older card
            ("中财树洞", 0.99, (420, 380, 80, 20)),                    # newer card -> should win
            ("中财树洞", 0.99, (420, 580, 80, 20)),                    # inside composer (y+h > 666-130=536) -> ignored
        ]
        self.assertEqual(wechat.find_entry_target(lines, 910, 666, ["中财树洞", "云上校友圈"]), (460, 390))

    def test_open_applet_uses_fixed_chat_entry_and_never_generic_panel(self):
        from unittest import mock

        class Pointer:
            def __init__(self):
                self.actions = []

            def activate(self, wid):
                self.actions.append(("activate", wid))

            def click(self, x, y):
                self.actions.append(("click", x, y))

        class FakeOcr:
            def __init__(self):
                self.calls = 0

            def lines(self, image):
                self.calls += 1
                if self.calls == 1:
                    return [("File Transfer", 0.98, (120, 360, 100, 20))]
                return [("中财树洞", 0.99, (460, 340, 80, 22))]

        pointer = Pointer()
        client = wechat.WeChat(
            bus=types.SimpleNamespace(pointer=pointer),
            ocr=FakeOcr(),
            entry_chat="文件传输助手",
            expected_circle="中财树洞",
        )
        fake_frame = object()
        applet_results = [None, fake_frame]
        main_win = types.SimpleNamespace(id=100, x=260, y=120, width=910, height=666)
        with (
            mock.patch.object(client, "applet", side_effect=lambda timeout=0: applet_results.pop(0)),
            mock.patch.object(client, "open_panel", side_effect=AssertionError("must not fall back to generic panel")),
            mock.patch.object(wechat.x11, "wechat_pid", return_value=123),
            mock.patch.object(wechat.x11, "main_window", return_value=main_win),
            mock.patch.object(wechat, "grab", return_value=object()),
            mock.patch.object(wechat.time, "sleep"),
        ):
            self.assertIs(client.open_applet(), fake_frame)
        self.assertEqual(pointer.actions, [
            ("activate", 100),
            ("click", 260 + 170, 120 + 370),
            ("click", 260 + 500, 120 + 351),
        ])

    def test_verify_circle_rejects_unselected_school_and_wrong_circle(self):
        from collector import page

        class FakeFrame:
            def __init__(self, texts_):
                self._texts = texts_

            def leaf_texts(self, limit=240):
                return self._texts

        with self.assertRaises(page.PageError):
            page.verify_circle(FakeFrame(["中财树洞", "点击我的页面～切换学校，搜索学校全称"]), "中财树洞")
        with self.assertRaises(page.PageError):
            page.verify_circle(FakeFrame(["校友圈", "今日", "本周"]), "中财树洞", timeout=0)
        page.verify_circle(FakeFrame(["中财树洞", "校友圈", "今日", "本周"]), "中财树洞")

    def test_config_loads_optional_applet_entry_settings(self):
        import tempfile
        from pathlib import Path
        from collector.config import Config

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "campuswall.toml"
            path.write_text(
                '[platform]\nbase_url = "http://127.0.0.1:8080"\ntoken = "t"\nscope = "全校"\n'
                '[applet]\nentry_chat = "文件传输助手"\nentry_text = "中财树洞"\nexpected_circle = "中财树洞"\n',
                encoding="utf-8",
            )
            cfg = Config.load(path)
            self.assertEqual(cfg.entry_chat, "文件传输助手")
            self.assertEqual(cfg.entry_text, "中财树洞")
            self.assertEqual(cfg.expected_circle, "中财树洞")


if __name__ == "__main__":
    unittest.main()
