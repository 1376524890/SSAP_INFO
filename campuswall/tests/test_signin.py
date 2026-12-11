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


if __name__ == "__main__":
    unittest.main()
