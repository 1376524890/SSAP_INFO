import os
import unittest
from datetime import timedelta
from uuid import uuid4

from fastapi import HTTPException
from psycopg.rows import dict_row

import campus_store
import campus_wall_pipeline as wall
import campus_wall_semantics as semantic
from identity import connect


@unittest.skipUnless(os.getenv("DATABASE_URL"), "requires PostgreSQL")
class WallPipelineTests(unittest.TestCase):
    def test_ranked_snapshot_and_gap_are_real_database_reads(self):
        with connect() as db:
            now = wall.clock() - timedelta(hours=2)
            key = uuid4()
            entries = [{"external_id": f"{i:064x}", "rank": i + 1, "event_day": now.date(),
                        "text": f"实习证明办理的测试记录 {i}"} for i in range(12)]
            data = {"schema_version": 2, "run_id": key, "scope": wall.SCHOOL,
                    "board": "today", "observed_at": now, "limit": 150, "status": "complete", "entries": entries}
            observation = wall.Observation.model_validate(data)
            self.assertFalse(wall.receive(db, observation)["duplicate"])
            self.assertTrue(wall.receive(db, observation)["duplicate"])
            with self.assertRaises(HTTPException) as conflict:
                wall.receive(db, observation.model_copy(update={"limit": 151}))
            self.assertEqual(conflict.exception.status_code, 409)
            failed = observation.model_copy(update={"run_id": uuid4(), "status": "failed",
                                                    "observed_at": now + timedelta(minutes=2), "entries": []})
            wall.receive(db, failed)
            current = observation.model_copy(update={"run_id": uuid4(), "observed_at": now + timedelta(minutes=3)})
            wall.receive(db, current)
            # The same run on a different board has its own rank, receipt, and comparisons.
            wall.receive(db, current.model_copy(update={"board": "week"}))
            with db.cursor(row_factory=dict_row) as cursor:
                row = cursor.execute("""
                    SELECT * FROM campus_wall_observations WHERE scope=%s AND board='today' AND run_id=%s
                """, (wall.SCHOOL, current.run_id)).fetchone()
            self.assertNotIn("text", row["entries"][0])
            self.assertEqual(row["raw_entries"][0]["content"], entries[0]["text"])
            self.assertTrue(all("topic" not in entry for entry in row["entries"]))
            row["semantic_state"] = {"tags": [
                {"rank": entry["rank"], "topic": "实习手续", "keywords": ["办理证明"], "summary": "咨询办理手续"}
                for entry in entries
            ], "taxonomy": {"实习手续": "实习证明"}}
            fixed = wall.facts(db, row)
            self.assertEqual(fixed["topics"], {"实习证明": 12})
            by_run = {p["run_id"]: p for p in fixed["points"]}
            self.assertIsNone(by_run[str(key)]["ranks"]["实习证明"])
            self.assertIsNone(by_run[str(failed.run_id)]["counts"]["实习证明"])
            self.assertEqual(by_run[str(current.run_id)]["counts"]["实习证明"], 12)
            self.assertEqual(wall.dashboard(db, wall.SCHOOL, "today", "")["latestObservation"]["run_id"], current.run_id)
            version = wall.catalog(db, row, fixed)
            db.execute("UPDATE campus_wall_observations SET catalog_id=%s WHERE id=%s", (version, row["id"]))
            self.assertEqual(campus_store.allowed_ids(db, {"role": "teacher", "department": "测试学院",
                                                           "position": "", "insights": True}, [version]), {version})
            self.assertFalse(campus_store.allowed_ids(db, {"role": "teacher", "department": "测试学院",
                                                            "position": "", "insights": False}, [version]))
            with self.assertRaises(ValueError):
                wall.validate_result({"summary": "出现了123条事件", "details": {"实习证明": "建议核对资料"}}, fixed)
            db.rollback()

    def test_full_capture_keeps_uncertain_empty_and_duplicate_ranks(self):
        now = wall.clock() - timedelta(minutes=1)
        source = "campus-wall-alumni-circle"
        entry = {"external_id": "a" * 64, "content_hash": "b" * 64, "source": source,
                 "rank": 1, "content": "图书馆延长开放" * 500, "published_at": None,
                 "published_precision": None, "view_count": 5879, "like_count": None,
                 "comment_count": None, "interaction_count": None, "collected_at": now,
                 "extraction_method": "page_text", "confidence": 0.8, "needs_review": True,
                 "flags": ["unreadable_time"], "page_text": {"views": "5879次围观"}, "verified_by": ""}
        verified = dict(entry, published_at=now, published_precision="minute", confidence=1,
                        needs_review=False, flags=[])
        entries = [
            entry,
            dict(entry, rank=2, needs_review=False),
            dict(entry, rank=3, external_id="c" * 64, flags=[]),
            dict(verified, rank=4, content="", external_id="d" * 64),
            dict(verified, rank=5),
            dict(verified, rank=6),
        ]
        entries.extend(dict(verified, rank=rank, external_id=f"{rank:064x}")
                       for rank in range(7, semantic.MIN_EVENTS + 5))
        data = {"schema_version": 3, "run_id": uuid4(), "scope": wall.SCHOOL, "board": "week",
                "observed_at": now, "limit": 150, "status": "complete",
                "entries": entries}
        observation = wall.Observation.model_validate(data)
        with connect() as db:
            wall.receive(db, observation)
            with db.cursor(row_factory=dict_row) as cursor:
                row = cursor.execute("SELECT * FROM campus_wall_observations WHERE run_id=%s",
                                     (observation.run_id,)).fetchone()
            self.assertEqual(row["raw_entries"], observation.model_dump(mode="json")["entries"])
            classified = list(semantic.classify_posts(row["raw_entries"]))
            self.assertEqual([item["rank"] for item in classified], [5, *range(7, semantic.MIN_EVENTS + 5)])
            self.assertEqual(classified[0]["content"], entry["content"])
            topic = "图书馆开放时间"
            tags = [{"rank": item["rank"], "topic": topic, "keywords": ["开放时间"], "summary": "咨询图书馆时间"}
                    for item in classified]
            row["semantic_state"] = {"tags": semantic.tags_from({"posts": tags}, classified)}
            fixed = wall.facts(db, row)
            self.assertEqual(fixed["sample_count"], len(entries))
            self.assertEqual(fixed["classified_count"], semantic.MIN_EVENTS - 1)
            self.assertEqual(fixed["topics"], {})
            with self.assertRaises(ValueError):
                semantic.tags_from({"posts": [*tags, dict(tags[0], rank=1)]}, classified)
            evidence = [dict(item, topic=topic) for item in classified]
            with self.assertRaises(ValueError):
                semantic.findings_from({"findings": [{"topic": topic, "text": "关注开放时间", "ranks": [1, 5]}]},
                                       evidence, {topic}, {})
            db.rollback()
