import os
import unittest
from datetime import timedelta
from uuid import uuid4

from fastapi import HTTPException

import campus.store as campus_store
import campus.wall as campus_wall
import identity


@unittest.skipUnless(os.getenv("DATABASE_URL"), "requires PostgreSQL")
class CampusWallTests(unittest.TestCase):
    def test_snapshot_delivery_idempotency_and_scope(self):
        with identity.connect() as db:
            try:
                department = "校园墙验收学院"
                account_id = db.execute("""
                    INSERT INTO accounts(login,role,salt,digest) VALUES (%s,'teacher',%s,%s) RETURNING id
                """, (str(uuid4()), *identity.credential(uuid4().hex))).fetchone()[0]
                db.execute("INSERT INTO identity_spaces(account_id,role,department) VALUES (%s,'teacher',%s)",
                           (account_id, department))
                second_department = "验收用独立学院"
                today = campus_store.today()
                start = today - timedelta(days=today.weekday())
                posts = [{"external_id": str(i), "event_day": today, "text": f"实习证明事项{i}"}
                         for i in range(campus_wall.MIN_EVENTS)]
                posts.append(dict(posts[0], external_id="duplicate"))
                kwargs = dict(schema_version=1, department=department, start=start, end=today)
                complete = campus_wall.Batch(**kwargs, batch_id=uuid4(), revision=1,
                                             status="complete", posts=posts)
                self.assertEqual(campus_wall.overview(db, department)["periods"][-1]["status"], "missing")
                self.assertFalse(campus_wall.receive(db, complete)["duplicate"])
                self.assertTrue(campus_wall.receive(db, complete)["duplicate"])
                current = campus_wall.overview(db, department)["periods"][-1]
                self.assertEqual(current["topics"], [{"name": "实习证明", "count": campus_wall.MIN_EVENTS}])
                self.assertEqual(campus_wall.overview(db, second_department)["periods"][-1]["status"], "missing")
                conflicting = complete.model_copy(update={"batch_id": uuid4()})
                with self.assertRaises(HTTPException) as failure:
                    campus_wall.receive(db, conflicting)
                self.assertEqual(failure.exception.status_code, 409)
                for revision, status, expected in [(2, "partial", "partial"), (3, "complete", "empty")]:
                    campus_wall.receive(db, campus_wall.Batch(**kwargs, batch_id=uuid4(), revision=revision,
                                                               status=status, posts=[]))
                    self.assertEqual(campus_wall.overview(db, department)["periods"][-1]["status"], expected)
            finally:
                db.rollback()
