"""What the collector depends on, checked one item at a time.

Every check answers two things: whether the thing is usable, and what was seen. The daemon acts
on the first; the second goes to the log and to ``campuswall health``.
"""
import os
import subprocess
import urllib.request

from collector import atspi, x11
from collector.wechat import WeChat

def display():
    return os.environ.get("DISPLAY", ":99")


def running(pattern, exact=False):
    """Whether a process whose command line (or name) matches is running."""
    result = subprocess.run(["pgrep", "-x" if exact else "-f", pattern], capture_output=True, text=True)
    return [int(line) for line in result.stdout.split()]


def display_ready():
    result = subprocess.run(["xdpyinfo", "-display", display()], capture_output=True, text=True,
                            env=os.environ)
    return result.returncode == 0


def window_manager():
    result = subprocess.run(["xprop", "-root", "-display", display(), "_NET_SUPPORTING_WM_CHECK"],
                            capture_output=True, text=True)
    return "window id #" in result.stdout


def accessibility_bus():
    try:
        bus = atspi.AccessibilityBus()
        return True, f"{atspi.bus_path()}，已注册应用 {len(bus.applications())} 个"
    except atspi.AtSpiError as error:
        return False, str(error)


def mini_program():
    wechat = WeChat()
    pid = x11.host_pid()
    if not pid:
        return False, "小程序宿主进程未运行"
    app = wechat.host(timeout=3)
    if app is None:
        return False, "宿主进程尚未在辅助功能总线上发布页面树"
    frame = wechat.applet(timeout=1)
    if frame is None:
        return False, "小程序窗口未打开"
    from collector import page
    try:
        current = page.top(frame, timeout=5)
        return True, f"小程序已打开，当前页面「{page.title(current)}」，榜单标签 {[label for label, _, _ in page.tabs(current)]}"
    except Exception as error:
        return False, f"小程序已打开，但页面无法读取：{error}"


def platform(base_url):
    if not base_url:
        return True, "未配置平台地址"
    try:
        with urllib.request.urlopen(base_url.rstrip("/") + "/health/ready", timeout=5) as response:
            return response.status == 200, "平台就绪"
    except Exception as error:
        return False, f"平台无法访问：{error}"


_OCR = []


def sign_in_state():
    """(state, detail) of WeChat. The sign-in window publishes no page text, so it is read
    from the screen with the OCR when that is installed."""
    ocr = None
    if not _OCR:
        try:
            from vision.ocr import Ocr
            if Ocr.available():
                _OCR.append(Ocr())
        except Exception:  # without the OCR a sign-in window can only be reported as unknown
            pass
    if _OCR:
        ocr = _OCR[0]
    return WeChat(ocr=ocr).login_state()


def check_all(config):
    """Ordered list of (name, ok, detail): the display first, then what runs on it."""
    rows = []
    xvfb = running(f"Xvfb {display()}")
    rows.append(("Xvfb", bool(xvfb) and display_ready(), f"pid {xvfb}" if xvfb else "未运行"))
    openbox = running("openbox", exact=True)
    rows.append(("Openbox", bool(openbox) and window_manager(), f"pid {openbox}" if openbox else "未运行"))
    wechat = running("wechat", exact=True)
    state, detail = "stopped", "未运行"
    if wechat:
        state, detail = sign_in_state()
    rows.append(("微信", state == "ready", f"{state}：{detail}".rstrip("：")))
    ok, detail = accessibility_bus()
    rows.append(("辅助功能总线", ok, detail))
    ok, detail = mini_program()
    rows.append(("小程序", ok, detail))
    ok, detail = platform(config.base_url if config else "")
    rows.append(("智汇学工平台", ok, detail))
    return rows


def report(config=None):
    rows = check_all(config)
    width = max(len(name) for name, _, _ in rows)
    lines = [f"{name.ljust(width)}  {'正常' if ok else '异常'}  {detail}" for name, ok, detail in rows]
    lines.append(f"显示 {display()}，{len(x11.clients())} 个客户端窗口")
    return "\n".join(lines)
