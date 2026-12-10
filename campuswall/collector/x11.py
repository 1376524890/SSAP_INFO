"""Find the WeChat windows in the X11 window tree and act on the display.

Window ids change whenever WeChat or a mini-program restarts, and a window manager frame sits
between the root and the client, so nothing is cached: every lookup walks the current tree and
reads the real geometry. ``DISPLAY`` decides which display; the collector runs on the virtual
display of the WeChat session.
"""
import os
import re
import subprocess
import time
from dataclasses import dataclass

DISPLAY = os.environ.setdefault("DISPLAY", ":99")
# WM_CLASS is (instance, class): the main window calls itself "wechat", the mini-program host
# publishes itself as "com.tencent.wechatappex" / "WeChatAppEx".
WECHAT_CLASS = "wechat"
APPLET_CLASSES = ("com.tencent.wechatappex", "WeChatAppEx")
# The main window is never smaller than this. The sign-in window of the same class is about
# 290x395, and must not be taken for a signed-in client.
MAIN_MIN_WIDTH = 500
MAIN_MIN_HEIGHT = 450
GEOMETRY = re.compile(r"Absolute upper-left X:\s+(-?\d+).*?Absolute upper-left Y:\s+(-?\d+).*?"
                      r"Width:\s+(\d+).*?Height:\s+(\d+).*?Map State:\s+(Is\w+)", re.S)
HEX = re.compile(r"0x[0-9a-f]+")


class DisplayError(RuntimeError):
    """The display or a window on it is not in the expected state."""


def xdotool(*args, check=True):
    result = subprocess.run(["xdotool", *args], env=os.environ, capture_output=True, text=True)
    if check and result.returncode:
        raise DisplayError(f"xdotool {' '.join(args)} 失败：{result.stderr.strip()}")
    return result.stdout


def query(program, *args):
    result = subprocess.run([program, *args], env=os.environ, capture_output=True, text=True)
    if result.returncode:
        raise DisplayError(f"{program} {' '.join(args)} 失败：{result.stderr.strip()}")
    return result.stdout


@dataclass(frozen=True)
class Window:
    id: int
    x: int
    y: int
    width: int
    height: int
    pid: int
    cls: str
    title: str
    viewable: bool

    @property
    def right(self):
        return self.x + self.width

    @property
    def bottom(self):
        return self.y + self.height

    def __str__(self):
        return f"{self.title!r}({hex(self.id)}) {self.width}x{self.height}+{self.x}+{self.y} pid={self.pid}"


def clients():
    """Client windows the window manager knows about, in stacking order."""
    listing = query("xprop", "-root", "_NET_CLIENT_LIST")
    return [int(word, 16) for word in HEX.findall(listing.split(":", 1)[1])]


def window(window_id):
    info = query("xwininfo", "-id", hex(window_id))
    match = GEOMETRY.search(info)
    x, y, width, height, state = match.groups()
    properties = query("xprop", "-id", hex(window_id), "WM_CLASS", "_NET_WM_PID", "_NET_WM_NAME")
    cls = re.search(r'WM_CLASS\(STRING\) = "([^"]*)", "([^"]*)"', properties)
    pid = re.search(r"_NET_WM_PID\(CARDINAL\) = (\d+)", properties)
    title = re.search(r'_NET_WM_NAME\(UTF8_STRING\) = "(.*)"', properties)
    return Window(int(window_id), int(x), int(y), int(width), int(height), int(pid[1]) if pid else 0,
                  (cls[2] or cls[1]) if cls else "", title[1] if title else "", state == "IsViewable")


def descendants(window_id):
    """Mapped descendants of a window that actually cover an area, nearest first.

    WeChat nests its content: the client window holds the surface the page is painted on. The
    1x1 helper windows that share the tree are ignored.
    """
    tree = query("xwininfo", "-id", hex(window_id), "-tree")
    header = re.search(r"(\d+) children", tree)
    if not header or header[1] == "0":
        return []
    found = []
    for child in HEX.findall(tree.split("children:", 1)[1]):
        try:
            candidate = window(int(child, 16))
        except DisplayError:
            continue
        if candidate.viewable and candidate.width > 1 and candidate.height > 1:
            found.append(candidate)
            found.extend(descendants(candidate.id))
    return found


def content_area(window_id):
    """The rectangle the page is painted into: the client window clipped to its mapped children."""
    outer = window(window_id)
    area = outer
    for inner in descendants(window_id):
        if (inner.x >= area.x and inner.y >= area.y and inner.right <= area.right
                and inner.bottom <= area.bottom and inner.width < area.width):
            area = inner
    return area


def wechat_windows():
    """The WeChat client windows currently on the display."""
    found = []
    for window_id in clients():
        try:
            found.append(window(window_id))
        except DisplayError:
            continue
    return found


def main_window(pid):
    """The main WeChat window: owned by the WeChat process, of its class and of its size.

    The client's sign-in window carries the same class and process, so size is what tells a
    signed-in client from one waiting for a login.
    """
    candidates = [item for item in wechat_windows()
                  if item.pid == pid and item.cls == WECHAT_CLASS and item.viewable
                  and item.width >= MAIN_MIN_WIDTH and item.height >= MAIN_MIN_HEIGHT]
    return max(candidates, key=lambda item: item.width * item.height) if candidates else None


def applet_windows(pid, title):
    """Mini-program windows of the given title owned by the mini-program host process."""
    return [item for item in wechat_windows()
            if item.pid == pid and item.cls in APPLET_CLASSES and item.viewable
            and item.title == title and item.width > 200 and item.height > 200]


def host_pid():
    """Process id of the mini-program host, or 0 while none is running."""
    result = subprocess.run(["pgrep", "-f", "^/opt/wechat/RadiumWMPF/runtime/WeChatAppEx --log-level"],
                            capture_output=True, text=True)
    pids = [int(line) for line in result.stdout.split()]
    return min(pids) if pids else 0


def wechat_pid():
    result = subprocess.run(["pgrep", "-x", "wechat"], capture_output=True, text=True)
    pids = [int(line) for line in result.stdout.split()]
    return min(pids) if pids else 0


class Pointer:
    """Mouse and keyboard input on the display.

    Moves are not synchronized: ``xdotool mousemove --sync`` waits for the pointer to settle,
    and over the mini-program window that wait lasted about fifteen seconds per call.
    """

    def move(self, x, y):
        xdotool("mousemove", str(x), str(y))

    def click(self, x, y, button=1):
        self.move(x, y)
        time.sleep(0.15)
        xdotool("click", "--repeat", "1", "--delay", "80", str(button))

    def wheel(self, x, y, clicks=5, down=True):
        """Scroll the list under the pointer: button 5 is one wheel notch down, button 4 up."""
        self.move(x, y)
        time.sleep(0.1)
        xdotool("click", "--repeat", str(clicks), "--delay", "60", "5" if down else "4")

    def type(self, text, delay_ms=40):
        """Type text as keystrokes; the page's search box takes no accessible text input."""
        xdotool("type", "--clearmodifiers", "--delay", str(delay_ms), text)

    def key(self, key):
        xdotool("key", "--clearmodifiers", key)

    def activate(self, window_id):
        xdotool("windowactivate", "--sync", hex(window_id))
