"""The chat pages' suggested questions: what the 热点选题 Agent may write, and what the platform keeps.

The welcome chips used to be fixed strings in two Vue files. They are now written by an Agent from
the newest campus-wall snapshot, down to the concrete matter (「英语期末试题出自教材还是视听说教材？」),
and the platform keeps only what the snapshot supports. These are the rules of that check, and the
loop that serves and replaces a set.
"""
import json
import os
import unittest
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

import campus.intake as campus_intake
import campus.wall_pipeline as wall
import campus.wall_questions as questions
import campus.wall_semantics as semantic
from identity import connect

TOPIC, OTHER, TOTHER = "考试划重点争议", "校园公共空间行为", "课程复习与备考"
# The posts the two tests publish; setUp and tearDown find the rows by them.
CONTENT = ("举报划重点的人是怎么想的，微信 abc_12345", "图书馆沙发上有人外放视频")


def evidence():
    """What ``material`` builds from a row, for the validator alone."""
    return {"board": "today", "board_label": "校友圈今日榜", "snapshot": 1, "observed_on": "2026-12-22",
            "sample_count": 150, "topics": [
                {"topic": TOPIC, "count": 9, "finding": "", "keywords": [],
                 "posts": [{"rank": 3, "summary": "", "excerpt": "", "heat": 1},
                           {"rank": 5, "summary": "", "excerpt": "", "heat": 1}]},
                {"topic": OTHER, "count": 7, "finding": "", "keywords": [],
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

    def test_one_slice_per_topic_under_the_agent_budget(self):
        topic = {"topic": TOTHER, "count": 9, "finding": "长" * 135, "keywords": ["a"],
                 "posts": [{"rank": rank, "summary": "摘要" * 50, "excerpt": "正文" * 80, "heat": 1} for rank in range(1, 9)]}
        whole = {"board": "today", "board_label": "校友圈今日榜", "snapshot": 1, "observed_on": "2026-12-22",
                 "sample_count": 150, "topics": [dict(topic, count=3), dict(topic, topic=TOPIC, count=9)]}
        pieces = questions.slices(whole)
        self.assertEqual([piece["topic"]["topic"] for piece in pieces], [TOPIC, TOTHER], "hottest first")
        for piece in pieces:
            self.assertLessEqual(len(json.dumps(piece, ensure_ascii=False)), questions.SLICE_CHARS)
        self.assertEqual(pieces[0]["topics_on_board"], [TOTHER, TOPIC])
        # A topic too big even without excerpts loses posts until it fits, and keeps at least one.
        self.assertTrue(all(piece["topic"]["posts"] for piece in pieces))
        self.assertFalse(pieces[0]["topic"]["posts"][0]["excerpt"])

    def test_a_proposal_without_questions_is_not_a_proposal(self):
        with self.assertRaises(ValueError):
            questions.validated({"topics": []}, evidence())
        self.assertEqual(questions.validated({"questions": []}, evidence()), [])


@unittest.skipUnless(os.getenv("DATABASE_URL"), "requires PostgreSQL")
class SuggestedQuestionSets(unittest.TestCase):
    ENV = {"DIFY_QUESTION_SUGGESTIONS_KEY": "test", "DIFY_CHAT_BASE_URL": "http://dify.invalid/v1"}

    def setUp(self):
        # The two tests publish on different boards, and the snapshots are committed (the loop reads
        # on its own connection), so the rows would outlive the test and become the "newest" snapshot
        # of the 全校 board for any later test that reads it. They are removed before and after.
        self.clear()
        self.addCleanup(self.clear)

    @staticmethod
    def clear():
        with connect() as db:
            db.execute("DELETE FROM campus_wall_observations WHERE scope=%s AND raw_entries IS NOT NULL "
                       "AND raw_entries->0->>'content' = ANY(%s)", (wall.SCHOOL, list(CONTENT)))
            db.commit()

    def publish(self, db, observed, entries, board="today"):
        """A complete, published snapshot of one board, as the wall pipeline leaves one."""
        observation = wall.Observation.model_validate({
            "schema_version": 3, "run_id": uuid4(), "scope": wall.SCHOOL, "board": board,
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
        # refresh() reads on its own connection: the snapshot must be committed for it to be due.
        db.commit()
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
                    self.assertEqual(questions.due(db)["id"], first["id"])

                    def run(intake, *, api_key=None, wall=False):
                        self.assertEqual(intake["phase"], "questions")
                        self.assertEqual(intake["snapshot"], first["id"])
                        # One run carries one topic, under the Agent node's budget, hottest first.
                        self.assertEqual(intake["topic"]["topic"], TOPIC)
                        self.assertEqual(intake["topics_on_board"], [TOPIC])
                        self.assertLessEqual(len(json.dumps(intake, ensure_ascii=False)), questions.SLICE_CHARS)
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
                    self.assertIsNone(questions.due(db))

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
                    db.execute("UPDATE campus_question_suggestions SET created_at=now()-(%s||' days')::interval",
                               (str(questions.KEEP_DAYS + 1),))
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
                    row = self.publish(db, now, entries, board="week")
                    questions.store(db, row, [item("student", TOPIC, 1, "上一个快照的问题还留着吗？")], "run-0")
                    db.commit()
                    self.assertIsNone(questions.due(db))
                    newer = self.publish(db, now + timedelta(minutes=1), entries, board="week")

                    def failing(intake, *, api_key=None, wall=True):
                        self.assertEqual(intake["snapshot"], newer["id"])
                        raise campus_intake.WallWorkflowError("busy", "run-x")

                    with patch.object(campus_intake, "run_workflow", failing):
                        self.assertEqual(questions.refresh(), 0)
                    self.assertIsNone(questions.due(db), "a failed snapshot waits before it is tried again")
                    self.assertTrue(db.execute("SELECT next_attempt>now() FROM campus_wall_observations WHERE id=%s",
                                               (newer["id"],)).fetchone()[0])
                    self.assertEqual(questions.current(db, "student", "week"), [{"question": "上一个快照的问题还留着吗？", "topic": TOPIC}])
            finally:
                db.rollback()


if __name__ == "__main__":
    unittest.main()
