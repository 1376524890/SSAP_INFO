"""Weekly batch delivery: what goes to the platform, and when.

The platform here is a recorder: it only notes what would have been posted and can answer the
way the real endpoint does (taken, duplicate, conflict, unreachable). These tests are about the
collector's own bookkeeping; the real endpoint is exercised on the server, against the platform.
"""
import copy
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from collector.client import PlatformError
from collector.config import Config
from collector.delivery import Delivery, Week, redact, today, week_start
from collector.posts import CAMPUS_TIME, SOURCE, Post

DEPARTMENT = "测试学院"
CONTRACT_FIELDS = {"schema_version", "batch_id", "department", "start", "end", "revision", "status", "posts"}
POST_FIELDS = {"external_id", "event_day", "text"}


class Recorder:
    def __init__(self, *answers):
        self.batches = []
        self.answers = list(answers)

    def submit_batch(self, batch):
        self.batches.append(copy.deepcopy(batch))
        answer = self.answers.pop(0) if self.answers else "ok"
        if answer == "down":
            raise PlatformError(0, "平台无法访问")
        if answer == "conflict":
            raise PlatformError(409, "批次编号或周次修订号已被不同数据使用")
        return {"batch_id": batch["batch_id"], "status": batch["status"],
                "duplicate": answer == "duplicate"}, 200


def post(text="求问图书馆周末开门时间", days_ago=0, dated=True, **overrides):
    """A record whose publication moment is placed ``days_ago`` days back, at noon."""
    published = (datetime.now(CAMPUS_TIME) - timedelta(days=days_ago)).replace(hour=12, minute=0) \
        if dated else None
    fields = dict(source=SOURCE, board_type="today", rank=1, collected_at=datetime.now(CAMPUS_TIME),
                  content=text, published_text="2026-01-01 12:00")
    fields.update(overrides)
    record = Post(**fields)
    record.published_at = published
    record.flags = list(overrides.get("flags", [])) or (["empty_content"] if not text.strip() else [])
    return record.to_dict()


def run_state(status, posts):
    return {"run_id": "run-1", "status": status, "boards": {"today": {"posts": posts}}}


class RedactionTest(unittest.TestCase):
    def test_contact_details_are_removed_and_nothing_else(self):
        # Assembled here so the test holds no real-looking number as text.
        number = "138" + "0013" + "8000"
        self.assertEqual(redact("求问图书馆周末开门时间"), "求问图书馆周末开门时间")
        self.assertEqual(redact(f"电话{number}，谢谢"), "电话（联系方式已移除），谢谢")
        self.assertIn("（联系方式已移除）", redact("加微信：abc_12345 聊"))
        self.assertIn("（联系方式已移除）", redact("邮箱 someone@example.edu.cn"))
        self.assertNotIn("98765432", redact("QQ号 98765432"))


class WeekTest(unittest.TestCase):
    def test_week_starts_on_monday(self):
        self.assertEqual(week_start(datetime(2026, 12, 10)).weekday(), 0)       # Thursday
        self.assertEqual(week_start(datetime(2026, 12, 13)).weekday(), 0)       # Sunday
        self.assertEqual(week_start(datetime(2026, 12, 14)), datetime(2026, 12, 14))

    def test_only_certain_posts_of_the_week_are_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            week = Week(Path(folder), DEPARTMENT, week_start(today()))
            self.assertTrue(week.add(post()))
            self.assertFalse(week.add(post(days_ago=today().weekday() + 1)), "上周的帖子不属于本周")
            self.assertFalse(week.add(post(flags=["unreadable_time"])), "读不准的帖子不作为数据上交")
            self.assertFalse(week.add(post(dated=False)), "没有发布日期的帖子无处安放")
            self.assertFalse(week.add(post(text="   ")), "空正文不上交")
            self.assertEqual(len(week.posts), 1)


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.config = Config(directory=Path(self.folder.name), department=DEPARTMENT)

    def delivery(self, *answers):
        self.recorder = Recorder(*answers)
        return Delivery(self.config, self.recorder)

    def test_a_finished_run_delivers_the_week_as_the_contract_describes(self):
        outcome = self.delivery().record_run(run_state("succeeded", [post(), post("second")]))
        batch = self.recorder.batches[0]
        self.assertEqual(outcome["sent"], "complete")
        self.assertEqual(set(batch), CONTRACT_FIELDS)
        self.assertEqual(set(batch["posts"][0]), POST_FIELDS, "契约不带排名与互动数")
        self.assertEqual((batch["schema_version"], batch["department"], batch["revision"]), (1, DEPARTMENT, 1))
        self.assertEqual(batch["start"], week_start(today()).isoformat())
        self.assertEqual((batch["end"], batch["status"]), (today().isoformat(), "complete"))
        self.assertEqual(len(batch["posts"]), 2)

    def test_an_unchanged_week_is_not_delivered_again(self):
        delivery = self.delivery()
        delivery.record_run(run_state("succeeded", [post()]))
        outcome = delivery.record_run(run_state("succeeded", [post()]))
        self.assertEqual(outcome["sent"], "unchanged")
        self.assertEqual(len(self.recorder.batches), 1)

    def test_new_posts_of_the_week_raise_the_revision(self):
        delivery = self.delivery()
        delivery.record_run(run_state("succeeded", [post()]))
        delivery.record_run(run_state("succeeded", [post(), post("second")]))
        first, second = self.recorder.batches
        self.assertEqual((first["revision"], second["revision"]), (1, 2))
        self.assertNotEqual(first["batch_id"], second["batch_id"])
        self.assertEqual(len(second["posts"]), 2, "批次是本周的完整快照")

    def test_a_failed_run_does_not_replace_a_delivered_week(self):
        delivery = self.delivery()
        delivery.record_run(run_state("succeeded", [post()]))
        outcome = delivery.record_run(run_state("failed", []))
        self.assertEqual(outcome["sent"], "withheld")
        self.assertEqual(len(self.recorder.batches), 1)

    def test_a_failed_run_is_reported_when_the_week_has_delivered_nothing(self):
        outcome = self.delivery().record_run(run_state("failed", []))
        batch = self.recorder.batches[0]
        self.assertEqual((outcome["sent"], batch["status"], batch["posts"]), ("failed", "failed", []))

    def test_a_partial_run_is_marked_partial(self):
        outcome = self.delivery().record_run(run_state("partial", [post()]))
        self.assertEqual((outcome["sent"], self.recorder.batches[0]["status"]), ("partial", "partial"))

    def test_a_lost_local_record_steps_over_a_taken_revision(self):
        outcome = self.delivery("conflict").record_run(run_state("succeeded", [post()]))
        self.assertEqual(self.recorder.batches[0]["revision"], 1)
        self.assertEqual((outcome["sent"], outcome["revision"]), ("complete", 2))

    def test_an_unreachable_platform_leaves_the_batch_to_be_resent_as_it_was(self):
        delivery = self.delivery("down")
        with self.assertRaises(PlatformError):
            delivery.record_run(run_state("succeeded", [post()]))
        week = Week.of(delivery.directory, DEPARTMENT, today())
        self.assertIsNotNone(week.pending, "未送达的批次留待重试")
        sent = delivery.retry_pending()
        self.assertEqual(sent[0]["sent"], "complete")
        self.assertEqual(self.recorder.batches[0]["batch_id"], self.recorder.batches[1]["batch_id"],
                         "重试保持批次编号")

    def test_the_same_batch_sent_again_is_only_a_duplicate(self):
        delivery = self.delivery("ok", "duplicate")
        delivery.record_run(run_state("succeeded", [post()]))
        week = Week.of(delivery.directory, DEPARTMENT, today())
        again = delivery.flush(week, self.recorder.batches[0])
        self.assertTrue(again["duplicate"])
        self.assertEqual(week.delivered["revision"], 1)


if __name__ == "__main__":
    unittest.main()
