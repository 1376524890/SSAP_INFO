"""The chat pages' suggested questions: what the 热点选题 Agent may write, and what the platform keeps.

The welcome chips used to be fixed strings in two Vue files. They are now written by an Agent from
the newest campus-wall snapshot, down to the concrete matter (「英语期末试题出自教材还是视听说教材？」),
and the platform keeps only what the snapshot supports. These are the rules of that check, and the
loop that serves and replaces a set.
"""
import os
import unittest
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

import campus_intake
import campus_wall_pipeline as wall
import campus_wall_questions as questions
import campus_wall_semantics as semantic
from identity import connect

TOPIC, OTHER = "考试划重点争议", "校园公共空间行为"


def evidence():
    """What ``material`` builds from a row, for the validator alone."""
    return {"board": "today", "board_label": "校友圈今日榜", "snapshot": 1, "observed_on": "2026-12-22",
            "sample_count": 150, "topics": [
                {"topic": TOPIC, "count": 9, "finding": "", "analysis": "", "keywords": [],
                 "posts": [{"rank": 3, "summary": "", "excerpt": "", "heat": 1},
                           {"rank": 5, "summary": "", "excerpt": "", "heat": 1}]},
                {"topic": OTHER, "count": 7, "finding": "", "analysis": "", "keywords": [],
                 "posts": [{"rank": 21, "summary": "", "excerpt": "", "heat": 1}]},
            ]}


def item(audience, topic, rank, question):
    return {"audience": audience, "topic": topic, "rank": rank, "question": question}


class KeepOnlyWhatTheSnapshotSupports(unittest.TestCase):
    def test_a_question_cites_its_own_topic_rank_and_becomes_one_clean_line(self):
        kept = questions.validated({"questions": [
            item("student", TOPIC, 3, "举报老师划重点之后，教务处会统一说明考试范围吗"),
            item("teacher", OTHER, 21, "  图书馆沙发上有人外放视频，\n可以找谁反映？  "),
        ]}, evidence())
        self.assertEqual([entry["question"] for entry in kept], [
            "举报老师划重点之后，教务处会统一说明考试范围吗？", "图书馆沙发上有人外放视频， 可以找谁反映？"])
        self.assertEqual([entry["audience"] for entry in kept], ["student", "teacher"])
        self.assertEqual([entry["rank"] for entry in kept], [3, 21])

    def test_a_rank_of_another_topic_an_unknown_topic_or_a_wrong_type_is_dropped(self):
        self.assertEqual(questions.validated({"questions": [
            item("student", TOPIC, 21, "这个名次属于另一个议题，能问吗？"),
            item("student", TOPIC, 99, "名次不在快照里，能问吗？"),
            item("student", "不存在的议题", 3, "议题是编的，能问吗？"),
            item("student", TOPIC, "3", "名次是字符串，能问吗？"),
            item("student", TOPIC, 3.0, "名次是小数，能问吗？"),
        ]}, evidence()), [])

    def test_digits_contacts_and_the_malformed_are_dropped(self):
        self.assertEqual(questions.validated({"questions": [
            item("student", TOPIC, 3, "12月22日之前能出考试范围说明吗？"),
            item("student", TOPIC, 3, "想找划重点资料，加微信 abc_12345 可以吗？"),
            item("student", TOPIC, 3, "太短？"),
            item("student", TOPIC, 3, "这" * 41 + "？"),
            item("nobody", TOPIC, 3, "身份不在两种身份里，能问吗？"),
            item("student", TOPIC, 3, None),
            "不是对象",
        ]}, evidence()), [])

    def test_the_same_question_twice_is_kept_once(self):
        kept = questions.validated({"questions": [
            item("student", TOPIC, 3, "教务处会统一说明考试范围吗？"),
            item("teacher", TOPIC, 5, "教务处会统一说明考试范围吗"),
        ]}, evidence())
        self.assertEqual([(entry["audience"], entry["rank"]) for entry in kept], [("student", 3)])

    def test_a_proposal_without_questions_is_not_a_proposal(self):
        with self.assertRaises(ValueError):
            questions.validated({"topics": []}, evidence())
        self.assertEqual(questions.validated({"questions": []}, evidence()), [])


@unittest.skipUnless(os.getenv("DATABASE_URL"), "requires PostgreSQL")
class SuggestedQuestionSets(unittest.TestCase):
    ENV = {"DIFY_QUESTION_SUGGESTIONS_KEY": "test", "DIFY_CHAT_BASE_URL": "http://dify.invalid/v1"}

    def publish(self, db, observed, entries):
        """A complete, published snapshot of the today board, as the wall pipeline leaves one."""
        observation = wall.Observation.model_validate({
            "schema_version": 3, "run_id": uuid4(), "scope": wall.SCHOOL, "board": "today",
            "observed_at": observed, "limit": 150, "status": "complete", "entries": entries})
        wall.receive(db, observation)
        with db.cursor(row_factory=dict_row) as cursor:
            row = cursor.execute("SELECT * FROM campus_wall_observations WHERE run_id=%s", (observation.run_id,)).fetchone()
        classified = list(semantic.classify_posts(row["raw_entries"]))
        tags = [{"rank": post["rank"], "topic": TOPIC, "keywords": ["划重点"], "summary": "追问考试范围"}
                for post in classified]
        row["semantic_state"] = {"tags": semantic.tags_from({"posts": tags}, classified),
                                 "findings": {TOPIC: {"text": "帖子追问举报划重点之后的处理", "ranks": [1]}}}
        fixed = wall.facts(db, row)
        db.execute("""
            UPDATE campus_wall_observations SET semantic_state=%s, info=%s, result=%s,
              published_at=now(), attempts=0, next_attempt=now() WHERE id=%s
        """, (Jsonb(row["semantic_state"]), Jsonb({"facts": fixed, "information": {"topics": [TOPIC]}}),
              Jsonb({"summary": "追问考试范围", "details": {TOPIC: "等待教务处说明"}, "run_id": "test",
                     "evidence_refs": {TOPIC: [1]}}), row["id"]))
        return row

    def test_material_is_clean_and_the_set_follows_the_newest_snapshot(self):
        now = wall.clock() - timedelta(minutes=5)
        entry = {"external_id": "a" * 64, "content_hash": "b" * 64, "source": "campus-wall-alumni-circle",
                 "rank": 1, "content": "举报划重点的人是怎么想的，微信 abc_12345", "published_at": now,
                 "published_precision": "minute", "view_count": 10, "like_count": 1, "comment_count": 2,
                 "interaction_count": 0, "collected_at": now, "extraction_method": "page_text",
                 "confidence": 1.0, "needs_review": False, "flags": [], "page_text": {}, "verified_by": ""}
        entries = [dict(entry, rank=rank, external_id=f"{rank:064x}") for rank in range(1, semantic.MIN_EVENTS + 1)]
        with connect() as db:
            try:
                with patch.dict(os.environ, self.ENV):
                    first = self.publish(db, now, entries)
                    evidence_ = questions.material(first)
                    self.assertEqual([topic["topic"] for topic in evidence_["topics"]], [TOPIC])
                    self.assertEqual(len(evidence_["topics"][0]["posts"]), semantic.MIN_EVENTS)
                    self.assertNotIn("abc_12345", evidence_["topics"][0]["posts"][0]["excerpt"])
                    self.assertEqual(evidence_["topics"][0]["finding"], "帖子追问举报划重点之后的处理")
                    # Nothing is stored yet: the newest published snapshot is due.
                    with db.cursor(row_factory=dict_row) as cursor:
                        self.assertEqual(questions.due(cursor)["id"], first["id"])

                    def run(intake, *, api_key=None, wall=False):
                        self.assertEqual(intake["phase"], "questions")
                        self.assertEqual(intake["snapshot"], first["id"])
                        # A bad rank and a digit are refused by the platform, the rest is kept.
                        return {"questions": [
                            item("student", TOPIC, 1, "举报老师划重点之后，教务处会统一说明考试范围吗？"),
                            item("teacher", TOPIC, 2, "学生追问考试范围，学院要不要先说明？"),
                            item("student", TOPIC, 99, "名次不属于这个议题，能问吗？"),
                            item("student", TOPIC, 1, "12月22日前会有说明吗？"),
                        ]}, "run-1"

                    with patch.object(campus_intake, "run_workflow", run):
                        self.assertEqual(questions.refresh(), 1)
                    stored = questions.current(db, "student") + questions.current(db, "teacher")
                    self.assertEqual(sorted(entry["question"] for entry in stored), sorted([
                        "举报老师划重点之后，教务处会统一说明考试范围吗？", "学生追问考试范围，学院要不要先说明？"]))
                    self.assertEqual({entry["topic"] for entry in stored}, {TOPIC})
                    # Now the set is current: nothing is due until a newer snapshot is published.
                    with db.cursor(row_factory=dict_row) as cursor:
                        self.assertIsNone(questions.due(cursor))

                    def later(intake, *, api_key=None, wall=False):
                        return {"questions": [item("student", TOPIC, 3, "课堂没划重点，考试范围去哪里查？")]}, "run-2"

                    second = self.publish(db, now + timedelta(minutes=1), entries)
                    with patch.object(campus_intake, "run_workflow", later):
                        self.assertEqual(questions.refresh(), 1)
                    self.assertEqual(questions.current(db, "teacher"), [], "the newer set replaces the whole board")
                    self.assertEqual(questions.current(db, "student"), [{"question": "课堂没划重点，考试范围去哪里查？", "topic": TOPIC}])
                    self.assertTrue(db.execute("SELECT 1 FROM campus_audit WHERE action='wall-questions' AND target=%s",
                                               (f"today:{second['id']}",)).fetchone())
                    # A set older than KEEP_DAYS is no longer served.
                    db.execute("UPDATE campus_question_suggestions SET created_at=now()-interval '2 days'")
                    self.assertEqual(questions.current(db, "student"), [])
            finally:
                db.rollback()

    def test_a_failed_run_holds_the_snapshot_back_and_keeps_the_last_set(self):
        now = wall.clock() - timedelta(minutes=5)
        entry = {"external_id": "a" * 64, "content_hash": "b" * 64, "source": "campus-wall-alumni-circle",
                 "rank": 1, "content": "图书馆沙发上有人外放视频", "published_at": now, "published_precision": "minute",
                 "view_count": 1, "like_count": 0, "comment_count": 0, "interaction_count": 0, "collected_at": now,
                 "extraction_method": "page_text", "confidence": 1.0, "needs_review": False, "flags": [],
                 "page_text": {}, "verified_by": ""}
        entries = [dict(entry, rank=rank, external_id=f"{rank:064x}") for rank in range(1, semantic.MIN_EVENTS + 1)]
        with connect() as db:
            try:
                with patch.dict(os.environ, self.ENV):
                    row = self.publish(db, now, entries)
                    questions.store(db, row, [item("student", TOPIC, 1, "上一个快照的问题还留着吗？")], "run-0")
                    with db.cursor(row_factory=dict_row) as cursor:
                        self.assertIsNone(questions.due(cursor))
                    self.publish(db, now + timedelta(minutes=1), entries)

                    def failing(intake, *, api_key=None, wall=True):
                        raise campus_intake.WallWorkflowError("busy", "run-x")

                    with patch.object(campus_intake, "run_workflow", failing):
                        self.assertEqual(questions.refresh(), 0)
                    with db.cursor(row_factory=dict_row) as cursor:
                        self.assertIsNone(questions.due(cursor), "a failed snapshot waits before it is tried again")
                        cursor.execute("SELECT next_attempt>now() FROM campus_wall_observations WHERE id=%s", (row["id"],))
                        self.assertTrue(cursor.fetchone()["next_attempt"])
                    self.assertEqual(questions.current(db, "student"), [{"question": "上一个快照的问题还留着吗？", "topic": TOPIC}])
            finally:
                db.rollback()


if __name__ == "__main__":
    unittest.main()
