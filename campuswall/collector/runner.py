"""One collection run: open the mini-program, read the today and the weekly board, and hand what
was read to the platform in its weekly batch.

A run is resumable. Its state lives in ``runtime/current_run.json``: which boards are finished,
the posts read so far and how far the current board got. When WeChat dies or has to be signed in
again the run stops with that state saved, and continues from the first unread post once the
client is back.

The platform receives every captured row, with quality flags and contact details removed.
"""
import fcntl
import json
import logging
import os
import shutil
import signal
import time
import uuid
from datetime import datetime
from pathlib import Path

from collector import atspi, page, screen, x11
from collector.client import Platform, PlatformError
from collector.delivery import Delivery
from collector.posts import CAMPUS_TIME
from collector.wechat import LoginRequired, WeChat, WeChatError
from vision.ocr import Ocr

logger = logging.getLogger("campuswall.collector")
# Board states that mean: this run already has everything it will get from that board. A board
# that was interrupted is not among them: the next start reads on from its first unread post.
SETTLED = ("complete", "partial", "failed")
# Times a board may be interrupted at the same post before the run gives up on it.
GIVE_UP = 3
# Wheel notches per scroll while loading more of a board; the step only has to reach its end.
LOAD_CLICKS = 30


class Interrupted(RuntimeError):
    """The run stopped before it was finished; its state is saved for resuming."""


class Collector:
    def __init__(self, config):
        self.config = config
        self.ocr = None
        if config.verify_pixels and Ocr.available():
            try:
                # The one place the screen has to be read: the sign-in window of WeChat publishes
                # no page text. It is also what re-reads a post's fields when a check is asked for.
                self.ocr = Ocr()
            except Exception as error:  # the page text stands on its own; only the check is lost
                logger.warning("OCR 引擎不可用，登录页识别和截图核对本次不可用：%s", error)
        self.wechat = WeChat(
            ocr=self.ocr,
            memory=config.runtime / "toolbar_row.json",
            entry_chat=config.entry_chat,
            entry_text=config.entry_text,
            expected_circle=config.expected_circle,
        )
        self.platform = (Platform(config.base_url, config.token, timeout=config.request_timeout)
                         if config.token and config.base_url else None)
        self.delivery = Delivery(config, self.platform) if self.platform is not None else None
        for folder in (config.storage, config.logs, config.runtime):
            folder.mkdir(parents=True, exist_ok=True)

    # ---- run state -----------------------------------------------------------------------------
    @property
    def state_file(self):
        return self.config.runtime / "current_run.json"

    def load_state(self):
        try:
            with self.state_file.open(encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return None

    def save_state(self, state):
        temporary = self.state_file.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False)
        os.replace(temporary, self.state_file)

    def new_state(self, boards, trigger):
        now = datetime.now(CAMPUS_TIME).isoformat(timespec="seconds")
        return {"run_id": str(uuid.uuid4()), "started_at": now, "trigger": trigger, "status": "running",
                "finished": False, "error": "", "ended_at": "",
                "boards": {board: {"status": "pending", "read": 0, "rendered": 0, "limit_reached": False,
                                   "verified": 0, "mismatch": 0, "interruptions": 0, "error": "", "posts": []}
                           for board in boards}}

    def resume_state(self, boards, trigger):
        """The unfinished run of the same boards, if it is less than a day old; else None."""
        state = self.load_state()
        if not state or state.get("finished") or set(state["boards"]) != set(boards):
            return None
        started = datetime.fromisoformat(state["started_at"])
        if (datetime.now(CAMPUS_TIME) - started).days:
            return None
        state["trigger"] = trigger
        return state

    def exclusive(self):
        """Take the collector's lock: a scheduled run and a manual one never read at the same time."""
        self.config.runtime.mkdir(parents=True, exist_ok=True)
        handle = (self.config.runtime / "collector.lock").open("w")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            raise SystemExit("已有采集任务在运行，本次不启动") from None
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
        return handle

    # ---- the run --------------------------------------------------------------------------------
    def run(self, trigger="manual", boards=None, deliver=True):
        """Collect the boards, then deliver the week's batch. Returns the run record.

        Asked to stop (the service stopping or restarting), the run ends where it is: the board
        is marked interrupted with its position, and the next start reads on from there.
        """
        lock = self.exclusive()

        def stop(signum, frame):
            raise Interrupted("采集被要求停止，已保存进度")

        previous = signal.signal(signal.SIGTERM, stop)
        try:
            return self.collect(trigger, boards, deliver)
        finally:
            signal.signal(signal.SIGTERM, previous)
            lock.close()

    def collect(self, trigger, boards, deliver):
        boards = tuple(boards or self.config.boards)
        state = self.resume_state(boards, trigger)
        if state is None:
            # A run that cannot be resumed is ended and reported before a new one starts.
            self.abandon("上一次运行未能完成，已被新的采集任务取代", locked=True)
            state = self.new_state(boards, trigger)
        run_id = state["run_id"]
        resumed = any(entry["status"] != "pending" for entry in state["boards"].values())
        logger.info("运行 %s 开始（%s，%s）", run_id, trigger, "续作" if resumed else "新任务")
        self.save_state(state)
        try:
            # Connected and registered before anything else, so the page is being published
            # by the time the mini-program opens.
            self.wechat.bus
            self.wechat.wait_until_ready(self.config.login_wait, on_state=self.log_login_state)
            frame = self.ensure_target_applet()
            # On top, so the wheel and the screenshots reach the mini-program and not a window over it.
            self.wechat.raise_window(frame)
            for board in boards:
                entry = state["boards"][board]
                if entry["status"] in SETTLED:
                    continue
                entry["status"] = "running"
                self.save_state(state)
                try:
                    frame = self.ensure_target_applet()
                    self.collect_board(frame, board, entry, state)
                except (atspi.AtSpiError, page.PageError, WeChatError, x11.DisplayError,
                        RuntimeError) as error:
                    entry["error"] = f"{type(error).__name__}: {error}"[:400]
                    entry["interruptions"] = entry.get("interruptions", 0) + 1
                    # Left interrupted, so the next start reads on from the first unread post;
                    # after several interruptions at the same place the board is given up on.
                    entry["status"] = ("interrupted" if entry["interruptions"] < GIVE_UP
                                       else "partial" if entry["posts"] else "failed")
                    self.save_state(state)
                    raise Interrupted(f"「{board}」采集中断，已读 {entry['read']} 条：{error}") from error
                entry["status"] = "complete" if not entry["error"] else "partial"
                self.save_state(state)
                logger.info("「%s」完成：读取 %d 条，截图核对 %d 条，不一致 %d 条", board,
                            len(entry["posts"]), entry["verified"], entry["mismatch"])
        except LoginRequired as error:
            state["error"] = str(error)
            self.save_state(state)
            raise
        except Interrupted as error:
            state["error"] = str(error)[:400]
            self.save_state(state)
            raise
        state["finished"] = True
        state["ended_at"] = datetime.now(CAMPUS_TIME).isoformat(timespec="seconds")
        # What went wrong along the way is on each board; the run itself got to its end.
        state["error"] = ""
        state["status"] = ("succeeded" if all(entry["status"] == "complete" for entry in state["boards"].values())
                           else "partial" if any(entry["posts"] for entry in state["boards"].values())
                           else "failed")
        if deliver:
            self.deliver(state)
        self.save_state(state)
        self.archive(state)
        logger.info("运行 %s 结束：%s；%s", run_id, state["status"],
                    state.get("delivery") or "未提交平台")
        return state

    def deliver(self, state):
        """Report the run, one report per board, and send what the platform takes now.

        What it cannot take stays waiting and is sent again by the daemon; the run itself is
        not repeated for it.
        """
        state.pop("delivery", None)
        if self.delivery is None:
            return
        reports = self.delivery.report_run(state)
        try:
            sent, error = self.delivery.flush()
        except PlatformError as error:  # a report the platform refuses for good
            sent, error = [], error
        state["delivery"] = {"reported": len(reports), "sent": len(sent), "pending": len(self.delivery.pending)}
        if error is not None:
            state["delivery"]["error"] = str(error)[:300]
            logger.error("上报未全部送达（待发 %d 条）：%s", len(self.delivery.pending), error)

    def abandon(self, reason, locked=False):
        """End a run that will not be finished, so that the platform hears how it ended.

        Called when the daemon has spent its attempts, or when a new run starts and the old one
        is too old to be resumed. Boards read in part are reported as partial, the rest as failed.
        """
        state = self.load_state()
        if not state or state.get("finished"):
            return None
        lock = None if locked else self.exclusive()
        try:
            for entry in state["boards"].values():
                if entry["status"] not in ("complete", "partial", "failed"):
                    entry["status"] = "partial" if entry["posts"] else "failed"
            state.update(finished=True, ended_at=datetime.now(CAMPUS_TIME).isoformat(timespec="seconds"),
                         status="partial" if any(entry["status"] != "failed" for entry in state["boards"].values())
                         else "failed", error=reason[:400])
            self.save_state(state)
            self.deliver(state)
            self.save_state(state)
            self.archive(state)
            logger.info("运行 %s 已结束：%s（%s）", state["run_id"], state["status"], reason)
            return state
        finally:
            if lock is not None:
                lock.close()

    def log_login_state(self, state, detail):
        logger.warning("微信未就绪（%s）：%s", state, detail)

    def ensure_target_applet(self):
        """Ensure the mini-program is open on the target school circle, reopening from fixed chat if needed."""
        frame = self.wechat.open_applet()
        try:
            page.verify_circle(frame, self.config.expected_circle)
            return frame
        except page.PageError:
            if not self.config.entry_chat:
                raise
            logger.warning("当前小程序未处于目标学校圈子，关闭后从固定会话「%s」重新打开", self.config.entry_chat)
            self.wechat.close_applet()
            frame = self.wechat.open_from_chat()
            page.verify_circle(frame, self.config.expected_circle)
            return frame

    # ---- one board ------------------------------------------------------------------------------
    def collect_board(self, frame, board, entry, state):
        """Read the board from post ``entry['read'] + 1`` on, up to the configured limit."""
        limit = self.config.limit
        # What went wrong on an earlier attempt is not what happens now: a board that is resumed
        # and read to its end is complete, whatever interrupted it before.
        entry["error"] = ""
        current = page.select_board(frame, board)
        pointer = self.wechat.bus.pointer
        view = page.view_area(frame, current)
        fx, fy, fw, fh = frame.extents
        shots = self.config.storage / "runs" / state["run_id"] / board
        # Evidence of what was read: the title and the active tab at the top of the board, and
        # the list as it stood after each scroll.
        screen.capture((fx, fy, fw, fh), shots / "board_top.png")
        index, rounds, stable = entry["read"], 0, 0
        per_click = page.pixels_per_click(pointer, view, page.post_list(current))
        while index < limit and rounds < limit * 6 + 200:
            rounds += 1
            listing = page.post_list(current)
            if listing is None:
                raise page.PageError("榜单没有帖子列表")
            items = [child for child in listing.children() if child.has_class("post-item")]
            entry["rendered"] = len(items)
            if index >= len(items):
                # Everything loaded has been read: scroll to make the page add more.
                if page.at_bottom(frame, listing):
                    if stable >= 2:
                        break
                    stable += 1
                else:
                    stable = 0
                page.scroll_by(pointer, view, LOAD_CLICKS * per_click, per_click)
                time.sleep(1.2)
                screen.capture((fx, fy, fw, fh), shots / f"scroll_{rounds:03d}.png")
                continue
            stable = 0
            if index < self.config.verify_cards and self.ocr is not None:
                fresh = [self.read_checked(frame, items[index], index, board, view, per_click, shots, entry)]
            else:
                # Past the checked head everything is read from the page itself.
                fresh = page.read_cards(items[index:min(limit, len(items))], board,
                                        datetime.now(CAMPUS_TIME), first_rank=index + 1)
            entry["posts"].extend(post.to_dict() for post in fresh)
            index += len(fresh)
            entry["read"] = index
            self.save_state(state)
            if len(fresh) > 1 or index >= self.config.verify_cards:
                page.scroll_by(pointer, view, LOAD_CLICKS * per_click, per_click)
                time.sleep(0.8)
                screen.capture((fx, fy, fw, fh), shots / f"scroll_{rounds:03d}.png")
        entry["read"] = index
        entry["limit_reached"] = index >= limit
        if not entry["limit_reached"] and rounds >= limit * 6 + 200:
            entry["error"] = entry["error"] or "滚动轮次达到上限，未能读到榜单结尾"
        if index == 0 and not entry["error"]:
            raise page.PageError(f"「{board}」榜单读取 0 条帖子，疑似未进入目标学校圈子或页面未加载")
        if not entry["limit_reached"] and not entry["error"]:
            logger.info("「%s」共 %d 条，已全部读取", board, index)
        self.save_state(state)

    def read_checked(self, frame, item, index, board, view, per_click, shots, entry):
        """Read one card, then read its time and counts again from the screen (optional check)."""
        fx, fy, fw, fh = frame.extents
        visible = page.reveal(self.wechat.bus.pointer, view, item, per_click)
        post = page.read_card(item, index + 1, board, datetime.now(CAMPUS_TIME))
        if visible and self.ocr is not None:
            time.sleep(0.2)
            screen.capture((fx, fy, fw, fh), shots / f"{index + 1:03d}.png")
            self.check_pixels(post, screen.grab((fx, fy, fw, fh)), (fx, fy))
            entry["verified"] += 1
            entry["mismatch"] += "pixel_mismatch" in post.flags
        return post

    def check_pixels(self, post, image, origin):
        """Compare the page's time and count fields with what the screen shows at the same places.

        The page text is the record; the screen is only a check. A field the OCR cannot read
        again is marked, and the post remains in the report with a quality flag.
        """
        ox, oy = origin
        missed = []
        for name, (label, rect) in getattr(post, "evidence", {}).items():
            if rect is None:
                continue
            x, y, width, height = rect
            if y < oy or y + height > oy + image.height:
                continue
            readings = {self.ocr.read_box(image, (x - ox, y - oy, width, height), padding=pad).replace(" ", "")
                        for pad in (1, 0, 3)}
            if label.replace(" ", "") not in readings:
                missed.append(name)
        if not getattr(post, "evidence", {}):
            post.verified_by = "not_checked"
        elif missed:
            post.verified_by = "ocr_mismatch:" + ",".join(missed)
            post.flags.append("pixel_mismatch")
        else:
            post.verified_by = "ocr"

    # Runs kept with their screenshots; older ones are removed after each finished run.
    KEEP_RUNS = 30

    def archive(self, state):
        """Keep the finished run's record next to its screenshots, and drop old runs."""
        target = self.config.storage / "runs" / state["run_id"] / "run.json"
        with target.open("w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=1)
        runs = sorted((path for path in target.parents[1].iterdir() if path.is_dir()),
                      key=lambda path: path.stat().st_mtime, reverse=True)
        for old in runs[self.KEEP_RUNS:]:
            shutil.rmtree(old, ignore_errors=True)
