"""The WeChat desktop session: virtual display, window manager, VNC and the client itself.

The pieces are started exactly as ``~/apps/wechat/start.sh`` starts them, command for command.
Unlike that script this is idempotent: each check starts only what is missing. WeChat is always
started against its existing user directory, so the saved account and its login session are
kept; nothing here clears them.
"""
import logging
import os
import re
import socket
import subprocess
import time
from pathlib import Path

from recovery.health import display_ready, running, window_manager

logger = logging.getLogger("campuswall.session")

BUS_ADDRESS = re.compile(r"""DBUS_SESSION_BUS_ADDRESS=['"]?([^'"\n]+)""")


def listening(port):
    """Whether something accepts connections on the loopback port."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.5):
            return True
    except OSError:
        return False


def dbus_session():
    """A session bus address for WeChat, as ``dbus-launch`` gives one to ``start.sh``."""
    result = subprocess.run(["dbus-launch", "--sh-syntax"], capture_output=True, text=True)
    match = BUS_ADDRESS.search(result.stdout)
    return match[1] if match else ""


class Session:
    def __init__(self, config):
        self.config = config
        self.display = config.display
        self.logs = config.logs / "session"

    def _spawn(self, name, command, env=None):
        """Start one piece of the desktop, on its own.

        Each piece is started as a transient user unit, so that stopping or restarting the
        collector service leaves the desktop — and WeChat's login — alone. Where that is not
        possible the piece is started directly.
        """
        env = env or {}
        self.logs.mkdir(parents=True, exist_ok=True)
        log = self.logs / f"{name}.log"
        settings = [f"--setenv={key}={value}" for key, value in env.items()]
        result = subprocess.run(
            ["systemd-run", "--user", "--quiet", "--collect", f"--unit=campuswall-desktop-{name}",
             f"--description=云上校友圈采集桌面：{name}",
             f"--property=StandardOutput=append:{log}", "--property=StandardError=inherit",
             *settings, "--", *command],
            env={**os.environ, **env}, capture_output=True, text=True, timeout=20)
        if result.returncode == 0:
            return
        logger.warning("「%s」无法作为独立单元启动（%s），改为直接启动", name, result.stderr.strip()[:160])
        output = log.open("ab")
        subprocess.Popen(command, env={**os.environ, **env}, stdin=subprocess.DEVNULL,
                         stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
                         cwd=str(Path.home()))
        output.close()

    def _wait(self, check, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if check():
                return True
            time.sleep(0.5)
        return check()

    def wechat_environment(self):
        """What WeChat needs beyond the manager's own environment: its display, language and bus."""
        env = {"DISPLAY": self.display, "LANG": self.config.lang}
        address = dbus_session() or f"unix:path=/run/user/{os.getuid()}/bus"
        if address:
            env["DBUS_SESSION_BUS_ADDRESS"] = address
        return env

    def ensure(self):
        """Start whatever part of the desktop is missing. Returns the actions taken, in order.

        The display comes first: when it is gone, every window on it is gone too, so the window
        manager, the VNC server and WeChat are all started again behind it.
        """
        os.environ["DISPLAY"] = self.display
        actions = []
        if not self._wait(display_ready, 4):
            self._spawn("xvfb", ["Xvfb", self.display, "-screen", "0", self.config.screen,
                                 "-ac", "+extension", "RANDR"], {"LANG": self.config.lang})
            if not self._wait(display_ready, 20):
                raise RuntimeError("Xvfb 启动后显示仍不可用")
            actions.append("xvfb_restarted")
        if not running("openbox", exact=True) or not window_manager():
            self._spawn("openbox", ["openbox"], {"DISPLAY": self.display, "LANG": self.config.lang})
            self._wait(window_manager, 10)
            actions.append("openbox_restarted")
        # VNC stays available so an administrator can reach the window when a scan is needed.
        if not listening(self.config.vnc_port):
            self._spawn("x11vnc", ["x11vnc", "-display", self.display, "-localhost", "-forever",
                                   "-shared", "-nopw", "-rfbport", str(self.config.vnc_port)],
                        {"DISPLAY": self.display, "LANG": self.config.lang})
            actions.append("x11vnc_restarted")
        if not listening(self.config.novnc_port):
            self._spawn("websockify", ["websockify", f"--web={self.config.novnc_web}",
                                       f"127.0.0.1:{self.config.novnc_port}",
                                       f"127.0.0.1:{self.config.vnc_port}"])
            actions.append("websockify_restarted")
        if not running("wechat", exact=True):
            self._spawn("wechat", ["wechat"], self.wechat_environment())
            actions.append("wechat_restarted")
        return actions

    def state(self):
        """(ok, detail) for each piece of the desktop, as the health report shows them."""
        rows = [("Xvfb", running(f"Xvfb {self.display}") != [] and display_ready(), self.display),
                ("Openbox", running("openbox", exact=True) != [] and window_manager(), ""),
                ("VNC", listening(self.config.vnc_port), f"127.0.0.1:{self.config.vnc_port}"),
                ("noVNC", listening(self.config.novnc_port), f"127.0.0.1:{self.config.novnc_port}")]
        return rows
