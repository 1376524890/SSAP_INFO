"""Reporting runs to the platform: what a report carries, and when one goes out.

The platform here is a recorder: it notes what would have been posted and can answer the way
the real endpoint does (taken, duplicate, refused, not deployed, unreachable). These tests are
about the collector's own bookkeeping; the contract itself is in CONTRACT.md.
"""
import copy
import json
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from collector.client import PlatformError
from collector.config import Config
from collector.delivery import (Delivery, ENTRY_FIELDS, REPORT_FIELDS, build_report, entries_of, redact)
from collector.posts import CAMPUS_TIME, SOURCE, Post

SCOPE = "全校"


class Recorder:
    """Answers like the endpoint of CONTRACT.md, including "the same report again is only a
    duplicate"."""

    def __init__(self, *answers):
        self.reports = []
        self.taken = set()
        self.answers = list(answers)

    def submit(self, report):
        self.reports.append(copy.deepcopy(report))
        answer = self.answers.pop(0) if self.answers else "ok"
        if answer == "down":
            raise PlatformError(0, "平台无法访问")
        if answer == "missing":
            raise PlatformError(404, "Not Found")
        if answer.startswith("refuse"):
            raise PlatformError(int(answer.split(":")[1]), "字段校验失败")
        key = (report["run_id"], report["board"], json.dumps(report, ensure_ascii=False, sort_keys=True))
        duplicate = key in self.taken or answer == "duplicate"
        self.taken.add(key)
        return {"run_id": report["run_id"], "board": report["board"], "status": report["status"],
                "duplicate": duplicate}


def post(text="求问图书馆周末开门时间", rank=1, published=True, **overrides):
    """A record as the collector produces one, read a moment ago and published today at noon."""
    read = datetime.now(CAMPUS_TIME) - timedelta(minutes=5, seconds=rank)
    fields = dict(source=SOURCE, board_type="today", rank=rank, collected_at=read,
                  content=text, published_text="2026-01-01 12:00")
    fields.update(overrides)
    record = Post(**fields)
    record.published_at = datetime.now(CAMPUS_TIME).replace(hour=12, minute=0) if published else None
    record.flags = list(overrides.get("flags", []))
    return record.to_dict()


def run_state(status, boards, run_id=None, started=None):
    """An ended run: each board with its status and the posts it read."""
    return {"run_id": run_id or str(uuid.uuid4()), "status": status, "finished": True,
            "started_at": started or (datetime.now(CAMPUS_TIME) - timedelta(minutes=3)).isoformat(timespec="seconds"),
            "ended_at": datetime.now(CAMPUS_TIME).isoformat(timespec="seconds"),
            "boards": {board: {"status": entry[0], "posts": entry[1]} for board, entry in boards.items()}}


class RedactionTest(unittest.TestCase):
    def test_contact_details_are_removed_and_nothing_else(self):
        # Assembled here so the test holds no real-looking number as text.
        number = "138" + "0013" + "8000"
        self.assertEqual(redact("求问图书馆周末开门时间"), "求问图书馆周末开门时间")
        self.assertEqual(redact(f"电话{number}，谢谢"), "电话（联系方式已移除），谢谢")
        self.assertIn("（联系方式已移除）", redact("加微信：abc_12345 聊"))
        self.assertIn("（联系方式已移除）", redact("邮箱 someone@example.edu.cn"))
        self.assertNotIn("98765432", redact("QQ号 98765432"))


class ReportTest(unittest.TestCase):
    def test_a_report_carries_what_the_contract_lists(self):
        state = run_state("succeeded", {"today": ("complete", [post(rank=2), post(rank=1)])})
        report = build_report(state, "today", SCOPE, 150)
        self.assertEqual(tuple(report), REPORT_FIELDS)
        self.assertEqual(tuple(report["entries"][0]), ENTRY_FIELDS)
        self.assertEqual((report["schema_version"], report["run_id"], report["scope"], report["board"]), (2, state["run_id"], SCOPE, "today"))
        self.assertEqual((report["limit"], report["status"]), (150, "complete"))
        self.assertEqual([entry["rank"] for entry in report["entries"]], [1, 2], "按名次升序")
        self.assertEqual(report["observed_at"], max(post["collected_at"] for post in state["boards"]["today"]["posts"]),
                         "观测时间是最后读到的帖子的时间")
        self.assertEqual(report["entries"][0]["external_id"], state["boards"]["today"]["posts"][1]["post_key"])

    def test_an_entry_is_the_post_under_its_stable_identifier(self):
        record = post()
        state = run_state("succeeded", {"today": ("complete", [record])})
        entry = build_report(state, "today", SCOPE, 150)["entries"][0]
        self.assertEqual(entry["external_id"], record["post_key"])
        self.assertEqual(entry["event_day"], datetime.now(CAMPUS_TIME).date().isoformat())
        self.assertEqual(entry["text"], record["content"])

    def test_only_posts_read_with_certainty_are_entries(self):
        posts = [post(rank=1), post(rank=2, flags=["unreadable_time"]), post(rank=3, published=False),
                 post(rank=4, content="  "), post("第二", rank=5)]
        keys = [entry["rank"] for entry in entries_of({"posts": posts})]
        self.assertEqual(keys, [1, 5], "读不准、没有发布日期或空正文的帖子不上报")

    def test_a_board_that_ended_with_nothing_read_is_failed(self):
        state = run_state("failed", {"today": ("failed", []), "week": ("pending", [])})
        for board in ("today", "week"):
            report = build_report(state, board, SCOPE, 150)
            self.assertEqual((report["status"], report["entries"]), ("failed", []))
            self.assertEqual(report["observed_at"], state["ended_at"], "没有帖子时以运行结束时间为观测时间")

    def test_a_board_cut_short_reports_what_was_read(self):
        state = run_state("partial", {"today": ("interrupted", [post(rank=1), post(rank=2)])})
        report = build_report(state, "today", SCOPE, 150)
        self.assertEqual((report["status"], len(report["entries"])), ("partial", 2))


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.config = Config(directory=Path(self.folder.name), scope=SCOPE, boards=("today", "week"))

    def delivery(self, *answers):
        self.recorder = Recorder(*answers)
        return Delivery(self.config, self.recorder)

    def test_every_run_is_reported_for_every_board_even_when_nothing_changed(self):
        delivery = self.delivery()
        boards = {"today": ("complete", [post()]), "week": ("complete", [post("本周", rank=1)])}
        first = run_state("succeeded", boards)
        second = run_state("succeeded", boards)
        delivery.report_run(first)
        delivery.report_run(second)
        sent, error = delivery.flush()
        self.assertIsNone(error)
        self.assertEqual(len(sent), 4, "两次运行、两个榜单，各上报一次")
        self.assertEqual([report["run_id"] for report in self.recorder.reports],
                         [first["run_id"], first["run_id"], second["run_id"], second["run_id"]])
        self.assertEqual(self.recorder.reports[1]["board"], "week")

    def test_a_failed_run_is_reported_and_carries_nothing(self):
        delivery = self.delivery()
        delivery.report_run(run_state("succeeded", {"today": ("complete", [post()]), "week": ("complete", [])}))
        delivery.report_run(run_state("failed", {"today": ("pending", []), "week": ("pending", [])}))
        sent, error = delivery.flush()
        self.assertIsNone(error)
        self.assertEqual([item["status"] for item in sent], ["complete", "complete", "failed", "failed"])
        failed = [report for report in self.recorder.reports if report["status"] == "failed"]
        self.assertEqual([report["entries"] for report in failed], [[], []], "失败的上报不带条目")

    def test_a_report_is_resent_exactly_as_it_was(self):
        delivery = self.delivery("down")
        state = run_state("succeeded", {"today": ("complete", [post()]), "week": ("complete", [post("本周")])})
        delivery.report_run(state)
        sent, error = delivery.flush()
        self.assertEqual((sent, error.status), ([], 0))
        self.assertEqual(len(delivery.pending), 2)
        sent, error = delivery.flush()
        self.assertIsNone(error)
        self.assertEqual(len(sent), 2)
        self.assertEqual(self.recorder.reports[0], self.recorder.reports[1], "重发保持运行编号与全部内容")
        self.assertEqual(delivery.pending, [])

    def test_an_endpoint_that_is_not_deployed_yet_keeps_the_report(self):
        delivery = self.delivery("missing")
        delivery.report_run(run_state("succeeded", {"today": ("complete", [post()]), "week": ("complete", [])}))
        _, error = delivery.flush()
        self.assertEqual(error.status, 404)
        self.assertEqual(len(delivery.pending), 2)

    def test_a_refused_credential_keeps_the_reports_for_when_it_is_put_right(self):
        delivery = self.delivery("refuse:403")
        delivery.report_run(run_state("succeeded", {"today": ("complete", [post()]), "week": ("complete", [])}))
        _, error = delivery.flush()
        self.assertEqual(error.status, 403)
        self.assertEqual(len(delivery.pending), 2, "凭据问题修好后还能重发，不丢弃")
        sent, error = delivery.flush()
        self.assertEqual((len(sent), error), (2, None))

    def test_a_report_the_platform_refuses_is_dropped_and_the_rest_goes_on(self):
        delivery = self.delivery("refuse:422", "ok")
        delivery.report_run(run_state("succeeded", {"today": ("complete", [post()]), "week": ("complete", [])}))
        sent, error = delivery.flush()
        self.assertEqual((error.status, [item["board"] for item in sent]), (422, ["week"]))
        self.assertEqual(delivery.pending, [])

    def test_a_report_sent_twice_is_only_a_duplicate(self):
        delivery = self.delivery()
        state = run_state("succeeded", {"today": ("complete", [post()]), "week": ("complete", [])})
        delivery.report_run(state)
        delivery.flush()
        delivery.report_run(state)
        sent, error = delivery.flush()
        self.assertEqual([item["duplicate"] for item in sent], [True, True])

    def test_a_run_reported_again_replaces_its_own_waiting_reports(self):
        delivery = self.delivery("down")
        state = run_state("succeeded", {"today": ("complete", [post()]), "week": ("complete", [])})
        delivery.report_run(state)
        delivery.report_run(state)
        self.assertEqual(len(delivery.pending), 2, "同一运行只留一份")


if __name__ == "__main__":
    unittest.main()
