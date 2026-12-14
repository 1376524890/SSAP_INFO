"""The supervisor of the collector: it keeps the WeChat desktop alive and the runs on schedule.

Every tick it repairs whatever part of the desktop has died (display, window manager, VNC,
WeChat itself), retries batches the platform has not taken yet, and runs the collector when the
day's time has come or when an earlier run was interrupted and still has to be finished. The
collector runs as a child process, so a failure inside it never takes the supervisor down, and
its exit status says what to do next: resume, or wait for a person to sign WeChat in.

Only one supervisor and one collector run at a time: each holds a lock on its own file.
"""
import fcntl
import json
import logging
import os
import signal
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

from collector.config import Config
from collector.posts import CAMPUS_TIME
from recovery.schedule import BACKOFF, MAX_ATTEMPTS, WEEKDAY_LABELS, due_boards, is_due, parse_weekday
from recovery.session import Session

logger = logging.getLogger("campuswall.daemon")
EXIT_OK, EXIT_ERROR, EXIT_INTERRUPTED, EXIT_LOGIN, EXIT_REFUSED = 0, 1, 2, 3, 4
DELIVERY_RETRY = timedelta(minutes=10)
ROOT = Path(__file__).resolve().parents[1]


class Daemon:
    def __init__(self, config):
        self.config = config
        self.session = Session(config)
        self.locks = []
        self.schedule_file = config.runtime / "schedule.json"
        self.health_file = config.runtime / "health.json"
        self.last_delivery_retry = datetime.min.replace(tzinfo=CAMPUS_TIME)
        os.environ["DISPLAY"] = config.display
        self.bus = None
        self.child = None
        self.stopping = False
        self.login_alert = ("", datetime.min.replace(tzinfo=CAMPUS_TIME))
        self.login_alert = ("", datetime.min.replace(tzinfo=CAMPUS_TIME))

    # ---- single instance -------------------------------------------------------------------------
    def lock(self, name):
        handle = (self.config.runtime / name).open("w")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit(f"{name} 已被占用：守护进程已在运行") from None
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
        self.locks.append(handle)

    # ---- the accessibility bus -------------------------------------------------------------------
    def keep_listening(self):
        """Stay registered on the accessibility bus between runs.

        Chromium publishes a page only while an assistive technology is registered. A run
        registers for its own duration; holding the registration in between means the tree is
        already there when the next run starts.
        """
        try:
            from collector import atspi
            if self.bus is not None:
                self.bus.call(self.bus.desktop, "Accessible", "GetChildren", timeout_ms=2000)
                return
            self.bus = atspi.AccessibilityBus()
            self.bus.register()
            logger.info("已在辅助功能总线注册（%s）", atspi.bus_path())
        except Exception as error:
            self.bus = None
            logger.warning("辅助功能总线暂不可用：%s", error)

    # ---- records ---------------------------------------------------------------------------------
    def read(self, path):
        try:
            with path.open(encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return {}

    def write(self, path, data):
        temporary = path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=1)
        os.replace(temporary, path)

    def notify(self, title, detail=""):
        """Say that a person is needed: in the log, and to the webhook when one is configured."""
        logger.error("需要人工处理：%s %s", title, detail)
        with (self.config.logs / "alerts.log").open("a", encoding="utf-8") as handle:
            handle.write(f"{datetime.now(CAMPUS_TIME).isoformat(timespec='seconds')} {title} {detail}\n")
        if self.config.webhook:
            body = json.dumps({"text": f"云上校友圈采集：{title} {detail}".strip()}, ensure_ascii=False).encode()
            try:
                request = urllib.request.Request(self.config.webhook, data=body, method="POST",
                                                 headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(request, timeout=10):
                    pass
            except Exception as error:
                logger.warning("告警未能送达：%s", error)

    # ---- the collector as a child process --------------------------------------------------------
    def collector(self, *args, timeout=None):
        """Run the collector once as a child process and return its exit status.

        On SIGTERM (the service being stopped or restarted) the child is ended too: a run that
        was under way keeps its saved position and is finished by the next start.
        """
        environment = {**os.environ, "CAMPUSWALL_HOME": str(self.config.directory),
                       "DISPLAY": self.config.display}
        started = time.monotonic()
        self.child = subprocess.Popen([sys.executable, "-m", "collector", *args], cwd=ROOT, env=environment,
                                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, text=True)
        try:
            output, _ = self.child.communicate(timeout=timeout)
            code = self.child.returncode
        except subprocess.TimeoutExpired:
            self.child.kill()
            output, _ = self.child.communicate()
            code = EXIT_ERROR
            logger.error("采集运行超时")
        finally:
            self.child = None
        for line in (output or "").strip().splitlines()[-6:]:
            logger.info("  collector: %s", line)
        logger.info("collector %s 结束，退出码 %d，用时 %d 秒", " ".join(args), code,
                    time.monotonic() - started)
        return code

    def stop(self, signum, frame):
        """SIGTERM: end the collection that is running, if any. The desktop is not touched."""
        self.stopping = True
        if self.child is not None and self.child.poll() is None:
            self.child.terminate()

    # ---- scheduling ------------------------------------------------------------------------------
    def due(self, now, schedule):
        return is_due(now, self.config.daily_at, schedule)

    def due_boards(self, now, schedule):
        return due_boards(now, self.config.daily_at, self.config.boards, schedule,
                          weekly_day=self.config.weekly_day)

    def tick(self, now=None):
        now = now or datetime.now(CAMPUS_TIME)
        # 1. The desktop. WeChat restarted because it had died is reported, not passed over.
        actions = self.session.ensure()
        self.keep_listening()
        if "wechat_restarted" in actions or "xvfb_restarted" in actions:
            self.notify("微信桌面异常，已自动恢复", " ".join(actions))
        if actions:
            logger.warning("桌面已修复：%s", " ".join(actions))
        # 2. Batches the platform has not taken yet.
        if now - self.last_delivery_retry >= DELIVERY_RETRY:
            self.last_delivery_retry = now
            code = self.collector("flush")
            if code == EXIT_REFUSED:
                self.notify("平台拒绝了采集服务的凭据", "请核对 config/campuswall.toml 的 token 与范围")
            elif code != EXIT_OK:
                logger.warning("待发的上报仍未送达")
        # 3. A run that was interrupted is finished first; otherwise the day's run when due.
        state = self.read(self.config.runtime / "current_run.json")
        schedule = self.read(self.schedule_file)
        interrupted = bool(state) and not state.get("finished")
        if interrupted and self.due(now, schedule):
            boards = tuple(state.get("boards") or self.config.boards)
            self.perform("recovery", schedule, now, boards=boards)
        elif not interrupted:
            boards = self.due_boards(now, schedule)
            if boards:
                self.perform("scheduled", schedule, now, boards=boards)
        self.health(now, actions)

    def perform(self, trigger, schedule, now, boards=None):
        schedule["attempts"] = schedule.get("attempts", 0) + 1
        schedule["last_attempt"] = now.isoformat(timespec="seconds")
        self.write(self.schedule_file, schedule)
        args = ["run", "--trigger", trigger]
        if boards:
            args.extend(["--boards", ",".join(boards)])
        code = self.collector(*args)
        if self.stopping:
            return
        state = self.read(self.config.runtime / "current_run.json")
        if code == EXIT_OK:
            schedule.update(attempts=0, last_ok=now.isoformat(timespec="seconds"),
                            last_status=state.get("status"))
        elif code == EXIT_LOGIN:
            # Waiting for a person is not a failed attempt: the run is started again next tick
            # until WeChat is signed in, and the desktop is still tended in between.
            schedule["attempts"] = 0
            detail = state.get("error", "")
            if detail != self.login_alert[0] or now - self.login_alert[1] >= timedelta(hours=1):
                self.login_alert = (detail, now)
                self.notify("微信需要重新登录", "请通过 noVNC 打开微信窗口登录；守护进程会自动继续")
        elif code == EXIT_INTERRUPTED:
            logger.warning("采集中断，稍后续作：%s", state.get("error"))
            # Whatever made it fail may be a dead window: look at the desktop again right away.
            repaired = self.session.ensure()
            if repaired:
                logger.warning("采集中断后已修复桌面：%s", " ".join(repaired))
                self.notify("微信桌面异常，已自动恢复", " ".join(repaired))
        else:
            self.notify("采集运行失败", f"退出码 {code}，已尝试 {schedule['attempts']} 次")
        if schedule.get("attempts", 0) >= MAX_ATTEMPTS:
            self.notify("今日多次采集未成功", "已停止重试，请检查日志")
            # The run will not be finished today: end it, so that the platform hears that.
            if not self.read(self.config.runtime / "current_run.json").get("finished"):
                self.collector("abandon", "--reason", "当日重试次数用尽")
        self.write(self.schedule_file, schedule)

    def health(self, now, actions=()):
        from collector import x11
        from collector.wechat import WeChat
        try:
            from recovery.health import sign_in_state
            state, detail = sign_in_state()
        except Exception as error:
            state, detail = "unknown", str(error)
        self.write(self.health_file, {
            "updated_at": now.isoformat(timespec="seconds"), "pid": os.getpid(),
            "desktop": {name: {"ok": ok, "detail": detail} for name, ok, detail in self.session.state()},
            "wechat": {"state": state, "detail": detail}, "windows": len(x11.clients()),
            "repaired": list(actions),
            "schedule": self.read(self.schedule_file),
            "run": {key: value for key, value in self.read(self.config.runtime / "current_run.json").items()
                    if key != "boards"},
            "boards": {board: {key: value for key, value in entry.items() if key != "posts"}
                       for board, entry in self.read(self.config.runtime / "current_run.json").get("boards", {}).items()},
        })

    def run_forever(self):
        self.lock("daemon.lock")
        signal.signal(signal.SIGTERM, self.stop)
        day_index = parse_weekday(self.config.weekly_day)
        week_note = f"本周榜每周{WEEKDAY_LABELS[day_index]} {self.config.daily_at}" if day_index is not None else f"本周榜每天 {self.config.daily_at}"
        logger.info("守护进程启动，pid %d，今日榜每天 %s，%s 采集", os.getpid(), self.config.daily_at, week_note)
        while not self.stopping:
            if (self.config.runtime / "schedule.disabled").exists():
                logger.info("定时采集已停用（campuswallctl disable），仍看护桌面")
                actions = self.session.ensure()
                self.health(datetime.now(CAMPUS_TIME), actions)
            else:
                try:
                    self.tick()
                except Exception as error:  # one bad tick must not stop the supervision
                    logger.exception("本轮检查失败：%s", error)
            time.sleep(self.config.tick)


def main():
    config = Config.load()
    for handler in (logging.FileHandler(config.logs / "daemon.log", encoding="utf-8"), logging.StreamHandler()):
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logging.getLogger().addHandler(handler)
    logging.getLogger().setLevel(logging.INFO)
    Daemon(config).run_forever()


if __name__ == "__main__":
    main()
