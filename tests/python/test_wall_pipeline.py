import os
import unittest
from datetime import timedelta
from uuid import uuid4

from fastapi import HTTPException
from psycopg.rows import dict_row

import campus_store
import campus_wall_pipeline as wall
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
            fixed = wall.facts(db, row)
            self.assertEqual(fixed["topics"], {"实习证明": 12})
            by_run = {p["run_id"]: p for p in fixed["points"]}
            self.assertEqual(by_run[str(key)]["ranks"]["实习证明"], 1)
            self.assertIsNone(by_run[str(failed.run_id)]["counts"]["实习证明"])
            self.assertEqual(by_run[str(current.run_id)]["counts"]["实习证明"], 12)
            self.assertEqual(wall.dashboard(db, wall.SCHOOL, "today", "")["latestObservation"]["run_id"], current.run_id)
            information = wall.validate_information({"topics": ["实习证明"], "summary": "该议题有可追溯的榜单观测。"}, fixed)
            version = wall.catalog(db, row, fixed, information)
            db.execute("UPDATE campus_wall_observations SET catalog_id=%s WHERE id=%s", (version, row["id"]))
            self.assertEqual(campus_store.allowed_ids(db, {"role": "teacher", "department": "测试学院",
                                                           "position": "", "insights": True}, [version]), {version})
            self.assertFalse(campus_store.allowed_ids(db, {"role": "teacher", "department": "测试学院",
                                                            "position": "", "insights": False}, [version]))
            with self.assertRaises(ValueError):
                wall.validate_result({"summary": "出现了123条事件", "details": {"实习证明": "建议核对资料"}}, fixed)
            db.rollback()
