"""Request contexts and history against the platform's PostgreSQL database."""
import os
import unittest
from uuid import UUID, uuid4

from fastapi import HTTPException

import campus.context as campus_context
import campus.history as campus_history
import campus.store as campus_store
import identity
from fixture_session import login as sign_in


@unittest.skipUnless(os.getenv("DATABASE_URL"), "requires PostgreSQL")
class RequestContextTest(unittest.TestCase):
    def setUp(self):
        self.db = identity.connect()
        self.addCleanup(self.db.close)
        self.addCleanup(self.db.rollback)
        for role in ("student", "teacher"):
            username, password = uuid4().hex, uuid4().hex
            account_id = self.db.execute("""
                INSERT INTO accounts(login,role,salt,digest) VALUES (%s,%s,%s,%s) RETURNING id
            """, (username, role, *identity.credential(password))).fetchone()[0]
            self.db.execute("INSERT INTO identity_spaces(account_id,role,department,position,insights) VALUES (%s,%s,%s,%s,%s)",
                            (account_id, role, "信息学院", "辅导员" if role == "teacher" else "", role == "teacher"))
            setattr(self, role, sign_in(self.db, username, password))
        self.db.execute("SELECT set_config('ssap.claim','',true)")

    def test_issue_then_resolve_returns_bound_scope(self):
        db = self.db
        handle = campus_context.issue(db, user=self.teacher, app="teacher_chat", conversation_id="", alias="a")
        self.assertGreaterEqual(len(handle), 16)
        scope = campus_context.resolve(db, context_id=handle, app="teacher_chat", token_scopes={"信息学院"})
        self.assertTrue(scope["valid"])
        self.assertEqual((scope["role"], scope["department"], scope["position"]), ("teacher", "信息学院", "辅导员"))
        # The stored key is a hash, never the handle itself.
        self.assertIsNone(db.execute("SELECT 1 FROM request_contexts WHERE id=%s", (handle,)).fetchone())

    def test_handle_use_is_bounded(self):
        db = self.db
        handle = campus_context.issue(db, user=self.teacher, app="teacher_chat")
        for _ in range(campus_context.MAX_USES):
            self.assertTrue(campus_context.resolve(db, context_id=handle, app="teacher_chat", token_scopes=None)["valid"])
        self.assertEqual(campus_context.resolve(db, context_id=handle, app="teacher_chat", token_scopes=None)["reason"], "exhausted")

    def test_uses_counts_the_tools_that_resolved_the_handle(self):
        db = self.db
        handle = campus_context.issue(db, user=self.student, app="student_chat")
        self.assertEqual(campus_context.uses(db, handle), 0)
        for _ in range(2):
            campus_context.resolve(db, context_id=handle, app="student_chat", token_scopes=None)
        self.assertEqual(campus_context.uses(db, handle), 2)
        # An unknown or already purged handle proves nothing.
        self.assertEqual(campus_context.uses(db, "f" * 32), 0)

    def test_rejects_wrong_app_unknown_and_malformed(self):
        db = self.db
        handle = campus_context.issue(db, user=self.student, app="student_chat")
        self.assertEqual(campus_context.resolve(db, context_id=handle, app="teacher_chat", token_scopes=None)["reason"], "app_mismatch")
        self.assertEqual(campus_context.resolve(db, context_id="f" * 32, app="student_chat", token_scopes=None)["reason"], "unknown")
        self.assertEqual(campus_context.resolve(db, context_id="short", app="student_chat", token_scopes=None)["reason"], "malformed")
        self.assertEqual(campus_context.resolve(db, context_id=None, app="student_chat", token_scopes=None)["reason"], "malformed")

    def test_expired_handle_is_rejected(self):
        db = self.db
        handle = campus_context.issue(db, user=self.student, app="student_chat")
        key = campus_context.hash_of(handle)
        db.execute("UPDATE request_contexts SET expires_at=now() - interval '1 second' WHERE id=%s", (key,))
        self.assertEqual(campus_context.resolve(db, context_id=handle, app="student_chat", token_scopes=None)["reason"], "expired")

    def test_teacher_scope_is_department_bound_but_student_is_not(self):
        db = self.db
        handle = campus_context.issue(db, user=self.teacher, app="teacher_chat")
        self.assertEqual(campus_context.resolve(db, context_id=handle, app="teacher_chat", token_scopes={"机械学院"})["reason"],
                         "department_not_in_token_scope")
        self.db.execute("SELECT set_config('ssap.claim','',true)")
        handle = campus_context.issue(db, user=self.student, app="student_chat")
        self.assertTrue(campus_context.resolve(db, context_id=handle, app="student_chat", token_scopes={"机械学院"})["valid"])


    def test_changed_department_invalidates_handle(self):
        handle = campus_context.issue(self.db, user=self.teacher, app="teacher_chat")
        self.db.execute("UPDATE identity_spaces SET department='机械学院' WHERE account_id=%s",
                        (self.teacher["account_id"],))
        scope = campus_context.resolve(self.db, context_id=handle, app="teacher_chat", token_scopes=None)
        self.assertEqual(scope["reason"], "scope_changed")

    def test_teacher_history_after_transfer(self):
        scope = campus_store.profile(self.db, self.teacher)
        conversation = UUID(campus_history.append(
            self.db, self.teacher, None, "教师问题", {"answer": "教师答案"}, set(), scope["department"],
            dify_conversation_id=str(uuid4()), scope=scope))
        self.assertEqual(campus_history.read(self.db, self.teacher, conversation)["turns"][0]["question"], "教师问题")
        with self.assertRaises(HTTPException) as failure:
            campus_history.read(self.db, self.student, conversation)
        self.assertEqual(failure.exception.status_code, 404)
        self.db.execute("UPDATE identity_spaces SET department='机械学院' WHERE account_id=%s",
                        (self.teacher["account_id"],))
        updated = campus_store.profile(self.db, self.teacher)
        self.assertEqual(campus_history.dify_conversation(self.db, self.teacher, conversation, updated), "")
        self.assertEqual(campus_history.read(self.db, self.teacher, conversation)["turns"][0]["question"], "此轮对话已隐藏")
