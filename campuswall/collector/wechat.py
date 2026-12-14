"""Driving the WeChat client: its windows, its sign-in state and the way into the mini-program.

The main WeChat window publishes no accessibility tree, so opening the mini-program panel is the
one click on a position. Everything after it — finding the program, opening it, moving inside it —
is done by what the page says it is. The mini-program is found by searching its name, never
through a list that belongs to the signed-in account, so a replaced account changes nothing.
"""
import json
import time

from collector import atspi, page, x11
from collector.screen import grab

APPLET = page.APPLET_TITLE
# Where the buttons of the main window's left toolbar are, counted from the window's top-left
# corner: one column, one row per button. Which button sits on which row depends on the account
# — a different account can have 视频号 and 看一看 added, moving 小程序 down two rows — so the
# rows are tried one at a time and the button is known only by the panel that it opens.
TOOLBAR_X = 31
TOOLBAR_ROWS = (419, 319, 369, 469, 269, 219, 169, 119, 519)
PANEL_ROOT = "discover_wrapper"
CLOSE_NAMES = ("Close", "关闭")
# The sign-in screens in either interface language: WeChat follows the locale it was started with.
LOGIN_BUTTONS = ("Log In", "登录")
CONFIRM_WORDS = ("Confirm", "确认")
VERIFY_WORDS = ("Verify", "验证", "Security", "安全")
# Signed in, the client shows its main window; before that only a small sign-in window.
SIGN_IN_WIDTH = 600


class WeChatError(RuntimeError):
    """WeChat is not in a state the collector can work with."""


class LoginRequired(WeChatError):
    """WeChat needs a person to sign in: a scan, a confirmation on the phone or a security check.

    ``state`` is one of ``prelogin``, ``confirm_phone``, ``qr``, ``verification``, ``unknown``.
    Nothing here tries to get past the check; collection waits for the administrator.
    """

    def __init__(self, state, detail):
        super().__init__(f"微信需要人工登录（{state}）：{detail}")
        self.state = state
        self.detail = detail


CHAT_ALIASES = (("文件传输助手", "File Transfer"),)
SEARCH_WORDS = ("Search", "搜索")


def words_in(text, words):
    """Whether a sign-in screen text contains one of the words, spaces and case aside.

    The screen is read line by line and ``Log In`` may come back as ``Log In`` or ``Login``.
    """
    folded = text.replace(" ", "").casefold()
    return any(word.replace(" ", "").casefold() in folded for word in words)


def _fold(text):
    return "".join(str(text).split()).casefold()


def _chat_variants(target):
    folded = _fold(target)
    variants = {folded}
    for group in CHAT_ALIASES:
        folded_group = {_fold(name) for name in group}
        if folded in folded_group:
            variants |= folded_group
    return variants


def find_chat_row(lines, width, target):
    """Locate ``target`` in WeChat's left chat list and return its window-relative centre."""
    variants = _chat_variants(target)
    exact, partial = None, None
    for text, _, (x, y, w, h) in lines:
        if x < 55 or x >= width * 0.36 or y < 70:
            continue
        folded = _fold(text)
        if not folded:
            continue
        centre = (x + w // 2, y + h // 2)
        if folded in variants:
            exact = exact or centre
        elif any(v in folded or (len(folded) >= 2 and folded.rstrip(".…") and v.startswith(folded.rstrip(".…")))
                 for v in variants):
            partial = partial or centre
    return exact or partial


def find_search_box(lines, width):
    """Locate WeChat's top-left search box and return its window-relative centre."""
    for text, _, (x, y, w, h) in lines:
        if x < width * 0.36 and y < 85 and words_in(text, SEARCH_WORDS):
            return (x + w // 2, y + h // 2)
    return None


def find_entry_target(lines, width, height, targets):
    """Locate the bottom-most matching mini-program card or link inside the right chat pane."""
    wanted = [_fold(t) for t in targets if t and _fold(t)]
    if not wanted:
        return None
    matches = []
    for text, _, (x, y, w, h) in lines:
        # Restrict strictly to the message area: exclude left chat list, top header, and composer/Send.
        if x < width * 0.34 or y < 60 or y + h > height - 130:
            continue
        folded = _fold(text)
        if any(item in folded for item in wanted):
            matches.append((y, x + w // 2, y + h // 2))
    if not matches:
        return None
    matches.sort(key=lambda item: item[0])
    _, cx, cy = matches[-1]
    return (cx, cy)


class WeChat:
    def __init__(self, bus=None, ocr=None, memory=None, *, entry_chat="", entry_text="", expected_circle=""):
        self._bus = bus
        self.ocr = ocr
        # Where the toolbar row that worked is kept between runs.
        self.memory = memory
        self.entry_chat = entry_chat
        self.entry_text = entry_text
        self.expected_circle = expected_circle

    @property
    def bus(self):
        """The accessibility bus, connected the first time it is needed.

        Telling the sign-in screens apart reads the screen and needs no bus; driving the
        mini-program does. On connecting, the client registers as the assistive technology,
        whose presence is what makes Chromium publish the page at all.
        """
        if self._bus is None:
            self._bus = atspi.AccessibilityBus()
            self._bus.register()
        return self._bus

    @bus.setter
    def bus(self, value):
        self._bus = value

    # ---- windows ---------------------------------------------------------------------------------
    def host(self, timeout=0):
        pid = x11.host_pid()
        return self.bus.find_application(pid, timeout=timeout) if pid else None

    def applet(self, timeout=0):
        """The mini-program window, once the host publishes it."""
        return self._frame(APPLET, timeout)

    def panel(self, timeout=0):
        """The mini-program panel of the main window, which is itself a small browser page."""
        return self._frame(None, timeout, panel=True)

    def _frame(self, title, timeout, panel=False):
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            app = self.host(timeout=max(0.0, remaining) if timeout else 0)
            if app is not None:
                for frame in self.bus.frames(app):
                    if frame.extents is None or frame.extents[2] < 200:
                        continue
                    if panel:
                        if frame.name != APPLET and frame.find_class("discover_wrapper", limit=500):
                            return frame
                    elif frame.name == title:
                        return frame
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.5)

    def raise_window(self, frame):
        """Bring a window to the front, so wheel scrolling and screenshots reach it."""
        pid = x11.host_pid()
        for window in x11.wechat_windows():
            if window.pid == pid and window.title == frame.name and window.viewable:
                self.bus.pointer.activate(window.id)
                return window
        return None

    def frame_paths(self):
        app = self.host(timeout=2)
        return {frame.path for frame in self.bus.frames(app)} if app is not None else set()

    def is_panel(self, frame):
        """Whether a window of the host is the mini-program panel."""
        return frame.name != APPLET and frame.find_class(PANEL_ROOT, limit=500) is not None

    def dismiss(self, paths):
        """Close windows that a toolbar click opened by mistake, such as 视频号 or 朋友圈."""
        app = self.host(timeout=2)
        for frame in self.bus.frames(app) if app is not None else []:
            if frame.path not in paths or frame.name == APPLET or self.is_panel(frame):
                continue
            for name in CLOSE_NAMES:
                button = frame.find_text(name, max_depth=8, limit=140)
                if button is not None and button.actions:
                    button.invoke(0)
                    break
        # A click on the avatar or the menu opens a popover of the main window instead.
        self.bus.pointer.key("Escape")

    def close_applet(self, timeout=8):
        """Close the mini-program window through its own Close button."""
        frame = self.applet(timeout=2)
        if frame is None:
            return
        for name in CLOSE_NAMES:
            button = frame.find_text(name, max_depth=8, limit=140)
            if button is not None and button.actions:
                button.invoke(0)
                break
        deadline = time.monotonic() + timeout
        while self.applet(timeout=0) is not None and time.monotonic() < deadline:
            time.sleep(0.4)

    # ---- the way in ------------------------------------------------------------------------------
    def entry_targets(self):
        if self.entry_text:
            return [self.entry_text]
        return [item for item in (self.expected_circle, APPLET, "#小程序") if item]

    def open_from_chat(self, timeout=60):
        """Open the target school's mini-program card or link from a fixed WeChat conversation."""
        if not self.entry_chat:
            raise WeChatError("未配置固定入口会话（applet.entry_chat）")
        if self.ocr is None:
            raise WeChatError("从固定会话打开小程序需要启用 OCR（collect.verify_pixels = true）")
        main = x11.main_window(x11.wechat_pid())
        if main is None:
            raise LoginRequired(*self.login_state())
        self.bus.pointer.activate(main.id)
        time.sleep(0.5)
        lines = self.ocr.lines(grab((main.x, main.y, main.width, main.height)))
        chat = find_chat_row(lines, main.width, self.entry_chat)
        if chat is not None:
            self.bus.pointer.click(main.x + chat[0], main.y + chat[1])
            time.sleep(0.8)
        else:
            search = find_search_box(lines, main.width)
            if search is None:
                raise WeChatError(f"微信主窗口未找到会话「{self.entry_chat}」或搜索框")
            self.bus.pointer.click(main.x + search[0], main.y + search[1])
            time.sleep(0.4)
            self.bus.pointer.key("ctrl+a")
            self.bus.pointer.type(self.entry_chat, delay_ms=60)
            time.sleep(1.0)
            self.bus.pointer.key("Return")
            time.sleep(0.8)
        chat_lines = self.ocr.lines(grab((main.x, main.y, main.width, main.height)))
        targets = self.entry_targets()
        card = find_entry_target(chat_lines, main.width, main.height, targets)
        if card is None and chat is not None:
            # First click on a newly raised Qt window under Openbox may only focus the window.
            self.bus.pointer.click(main.x + chat[0], main.y + chat[1])
            time.sleep(0.9)
            chat_lines = self.ocr.lines(grab((main.x, main.y, main.width, main.height)))
            card = find_entry_target(chat_lines, main.width, main.height, targets)
        if card is None:
            raise WeChatError(f"会话「{self.entry_chat}」消息区未找到匹配「{' / '.join(targets)}」的小程序卡片或链接")
        self.bus.pointer.click(main.x + card[0], main.y + card[1])
        frame = self.applet(timeout=min(35, timeout))
        if frame is None:
            raise WeChatError(f"点击会话「{self.entry_chat}」中的入口后未能打开小程序「{APPLET}」")
        return frame

    def open_applet(self, timeout=90):
        """Open the mini-program window, or bring up the one that is already open."""
        frame = self.applet(timeout=3)
        if frame is not None:
            return frame
        if self.entry_chat:
            return self.open_from_chat(timeout=timeout)
        panel = self.open_panel()
        self.launch(panel)
        frame = self.applet(timeout=30)
        if frame is None:
            # The panel may have shown a results page rather than opening the program.
            for node in panel.texts_named(APPLET):
                if node.extents and node.extents[2] > 0:
                    node.activate()
                    break
            frame = self.applet(timeout=30)
        if frame is None:
            raise WeChatError("未能打开小程序「云上校友圈」")
        return frame

    def open_panel(self):
        """Open the mini-program panel from the main window's toolbar.

        The toolbar is the one place without page text to go by, so its rows are tried until the
        panel opens; the row that worked is tried first from then on. A click that opens another
        window only costs that window, which is closed again at once.
        """
        panel = self.panel(timeout=2)
        if panel is not None:
            self.raise_window(panel)
            return panel
        main = x11.main_window(x11.wechat_pid())
        if main is None:
            raise LoginRequired(*self.login_state())
        self.bus.pointer.activate(main.id)
        time.sleep(0.5)
        known = self.known_row()
        rows = [known] + [row for row in TOOLBAR_ROWS if row != known] if known else list(TOOLBAR_ROWS)
        for row in rows:
            before = self.frame_paths()
            self.bus.pointer.click(main.x + TOOLBAR_X, main.y + row)
            panel = self.panel(timeout=3)
            if panel is not None:
                self.remember_row(row)
                return panel
            self.dismiss(before)
        raise WeChatError("逐行点击主窗口工具栏后没有打开小程序面板")

    def known_row(self):
        """The toolbar row that opened the panel last time, if it was written down."""
        if self.memory is None:
            return None
        try:
            with self.memory.open(encoding="utf-8") as handle:
                return int(json.load(handle)["row"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def remember_row(self, row):
        if self.memory is None:
            return
        self.memory.parent.mkdir(parents=True, exist_ok=True)
        self.memory.write_text(json.dumps({"row": row}), encoding="utf-8")

    def search_entry(self, panel, timeout=0):
        """The panel's search box, which only exists while the search control is open."""
        deadline = time.monotonic() + timeout
        while True:
            for node in panel.walk(max_nodes=1500):
                if node.role == "entry" and node.attributes.get("tag") == "input" and node.extents \
                        and node.extents[2] > 80:
                    return node
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.4)

    def launch(self, panel):
        """Find the mini-program by its name in the panel's search box and open it."""
        entry = self.search_entry(panel, timeout=3)
        if entry is None:
            control = panel.find_class("search_small", limit=600)
            if control is None:
                raise WeChatError("小程序面板没有搜索入口")
            control.activate()
            entry = self.search_entry(panel, timeout=8)
            if entry is None:
                raise WeChatError("小程序面板的搜索框没有出现")
        self.bus.pointer.click(*atspi.centre(entry.extents))
        time.sleep(0.4)
        self.bus.pointer.key("ctrl+a")
        self.bus.pointer.type(APPLET, delay_ms=60)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            tips = panel.find_class("tips", limit=600)
            if tips is not None:
                exact = [tip for tip in tips.children()
                         if tip.has_class("tip") and "".join(page.texts(tip)) == APPLET]
                if exact:
                    # A program used before opens straight away; the general suggestion searches
                    # for the name, which works for an account that has never used it.
                    exact.sort(key=lambda tip: not tip.has_class("tip_wxa"))
                    return exact[0].activate()
            time.sleep(0.5)
        raise WeChatError(f"搜索「{APPLET}」后没有出现对应的小程序")

    # ---- sign-in state ---------------------------------------------------------------------------
    def classify_login(self, image):
        """(state, detail) for a sign-in window, read from its screenshot."""
        text = ""
        if self.ocr is not None:
            try:
                if self.ocr.has_qr(image):
                    return "qr", "显示登录二维码，需要管理员扫码"
                text = self.ocr.text(image)
            except Exception:  # an OCR failure must not hide that WeChat is waiting for a person
                text = ""
        if words_in(text, CONFIRM_WORDS):
            return "confirm_phone", "等待在手机上确认登录"
        if words_in(text, VERIFY_WORDS):
            return "verification", "微信要求安全验证，需要管理员处理"
        if words_in(text, LOGIN_BUTTONS):
            return "prelogin", "已保存的账号等待点击登录"
        return "unknown", "微信未登录，且未能识别当前登录页面"

    def login_state(self):
        """(state, detail): ready, stopped, starting, or one of the sign-in states.

        WeChat is signed in exactly when its main window is open. Any other window of the
        client is a sign-in screen, and which one is read from the screen.
        """
        pid = x11.wechat_pid()
        if not pid:
            return "stopped", "微信进程未运行"
        if x11.main_window(pid) is not None:
            return "ready", ""
        windows = [item for item in x11.wechat_windows()
                   if item.pid == pid and item.viewable and item.width > 150 and item.height > 150]
        if not windows:
            return "starting", "微信窗口尚未出现"
        window = max(windows, key=lambda item: item.width * item.height)
        self.sign_in_window = window
        self.sign_in_image = grab((window.x, window.y, window.width, window.height))
        if window.width >= SIGN_IN_WIDTH and window.height >= 400:
            # Not the main window and not a sign-in screen: a dialog or an unexpected page.
            return "unknown", f"微信显示未识别的窗口（{window.width}×{window.height}）"
        return self.classify_login(self.sign_in_image)

    def press_login(self):
        """Press the client's own Log In button on the pre-login screen.

        This is the button a person would press; no credential is typed and no check bypassed.
        Returns True when a button was pressed.
        """
        image = getattr(self, "sign_in_image", None)
        window = getattr(self, "sign_in_window", None)
        if image is None or window is None or self.ocr is None:
            return False
        for text, _, (x, y, width, height) in self.ocr.lines(image):
            if words_in(text, LOGIN_BUTTONS):
                self.bus.pointer.click(window.x + x + width // 2, window.y + y + height // 2)
                return True
        return False

    def wait_until_ready(self, timeout, on_state=None, retry_login=20):
        """Wait for the main window, pressing Log In when the saved account offers it.

        Returns once WeChat is signed in; raises LoginRequired when it still needs a person.
        ``retry_login`` seconds pass before the Log In button is pressed again.
        """
        deadline = time.monotonic() + timeout
        pressed = float("-inf")
        while True:
            state, detail = self.login_state()
            if state == "ready":
                return "ready"
            if on_state is not None:
                on_state(state, detail)
            if state == "prelogin" and time.monotonic() - pressed >= retry_login:
                if self.press_login():
                    pressed = time.monotonic()
            if state in ("confirm_phone", "qr", "verification", "unknown"):
                # Only a person can finish these; nothing to press.
                pass
            if time.monotonic() >= deadline:
                raise LoginRequired(state, detail)
            time.sleep(3)
