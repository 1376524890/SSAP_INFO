"""Request-context binding: issue, resolve, expiry, app mismatch and department scope."""
import unittest
from datetime import datetime, timedelta

import campus_context

SELECT_COLS = ("account_id", "role", "department", "position", "app", "conversation_id", "expires_at", "uses")


class FakeDB:
    """Minimal stand-in: rows keyed by hashed handle; SELECT returns the 8-tuple resolve() unpacks."""

    def __init__(self):
        self.rows = {}
        self.inserts = 0

    def execute(self, query, params=None):
        db = self
        sql = " ".join(query.split())

        class Cur:
            def fetchone(self):
                row = db.rows.get(params[0])
                if row is None:
                    return None
                if sql.startswith("SELECT uses FROM request_contexts"):
                    return (row["uses"],)
                return tuple(row[c] for c in SELECT_COLS)

            def fetchall(self):
                return []
        if sql.startswith("INSERT INTO request_contexts"):
            db.rows[params[0]] = {"account_id": params[1], "role": params[2], "department": params[3], "position": params[4],
                                  "app": params[5], "conversation_id": None, "expires_at": params[9], "uses": 0}
            db.inserts += 1
        elif sql.startswith("UPDATE request_contexts"):
            db.rows[params[0]]["uses"] += 1
        return Cur()


class RequestContextTest(unittest.TestCase):
    def setUp(self):
        campus_context._profile = lambda db, user: dict(user, department="信息学院", position="辅导员", account_id=7)

    def test_issue_then_resolve_returns_bound_scope(self):
        db = FakeDB()
        handle = campus_context.issue(db, user={"role": "teacher"}, app="teacher_chat", conversation_id="", alias="a")
        self.assertGreaterEqual(len(handle), 16)
        scope = campus_context.resolve(db, context_id=handle, app="teacher_chat", token_scopes={"信息学院"})
        self.assertTrue(scope["valid"])
        self.assertEqual((scope["role"], scope["department"], scope["position"]), ("teacher", "信息学院", "辅导员"))
        # The stored key is a hash, never the handle itself.
        self.assertNotIn(handle, db.rows)

    def test_handle_use_is_bounded(self):
        db = FakeDB()
        handle = campus_context.issue(db, user={"role": "teacher"}, app="teacher_chat")
        for _ in range(campus_context.MAX_USES):
            self.assertTrue(campus_context.resolve(db, context_id=handle, app="teacher_chat", token_scopes=None)["valid"])
        self.assertEqual(campus_context.resolve(db, context_id=handle, app="teacher_chat", token_scopes=None)["reason"], "exhausted")

    def test_uses_counts_the_tools_that_resolved_the_handle(self):
        db = FakeDB()
        handle = campus_context.issue(db, user={"role": "student"}, app="student_chat")
        self.assertEqual(campus_context.uses(db, handle), 0)
        for _ in range(2):
            campus_context.resolve(db, context_id=handle, app="student_chat", token_scopes=None)
        self.assertEqual(campus_context.uses(db, handle), 2)
        # An unknown or already purged handle proves nothing.
        self.assertEqual(campus_context.uses(db, "f" * 32), 0)

    def test_rejects_wrong_app_unknown_and_malformed(self):
        db = FakeDB()
        handle = campus_context.issue(db, user={"role": "student"}, app="student_chat")
        self.assertEqual(campus_context.resolve(db, context_id=handle, app="teacher_chat", token_scopes=None)["reason"], "app_mismatch")
        self.assertEqual(campus_context.resolve(db, context_id="f" * 32, app="student_chat", token_scopes=None)["reason"], "unknown")
        self.assertEqual(campus_context.resolve(db, context_id="short", app="student_chat", token_scopes=None)["reason"], "malformed")
        self.assertEqual(campus_context.resolve(db, context_id=None, app="student_chat", token_scopes=None)["reason"], "malformed")

    def test_expired_handle_is_rejected(self):
        db = FakeDB()
        handle = campus_context.issue(db, user={"role": "student"}, app="student_chat")
        key = next(iter(db.rows))
        db.rows[key]["expires_at"] = datetime.now(campus_context.CAMPUS_TIME) - timedelta(seconds=1)
        self.assertEqual(campus_context.resolve(db, context_id=handle, app="student_chat", token_scopes=None)["reason"], "expired")

    def test_teacher_scope_is_department_bound_but_student_is_not(self):
        db = FakeDB()
        handle = campus_context.issue(db, user={"role": "teacher"}, app="teacher_chat")
        self.assertEqual(campus_context.resolve(db, context_id=handle, app="teacher_chat", token_scopes={"机械学院"})["reason"],
                         "department_not_in_token_scope")
        handle = campus_context.issue(db, user={"role": "student"}, app="student_chat")
        self.assertTrue(campus_context.resolve(db, context_id=handle, app="student_chat", token_scopes={"机械学院"})["valid"])


if __name__ == "__main__":
    unittest.main()
