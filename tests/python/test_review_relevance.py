"""Review queue: relevance ranks the queue, and an undated page needs no date to be approved."""
import os
import unittest
from uuid import uuid4

from fastapi import HTTPException

import campus_operations as operations
import campus_material_review as review
from campus_version_governance import comparison, ticket_decision
from campus_version_payload import LONG_EFFECTIVE, ticket_payload
from identity import connect


def body(title, issued="未标明", extra=""):
    return f"# {title}\n原文链接：https://example.edu/{uuid4().hex}.htm\n发文日期：{issued}\n\n{extra or title}正文。"


@unittest.skipUnless(os.getenv("DATABASE_URL"), "需要 PostgreSQL 运行审核队列测试")
class ReviewQueueRelevance(unittest.TestCase):
    def setUp(self):
        self.db = connect()
        self.department = uuid4().hex
        self.source = uuid4().hex
        self.teacher = self.db.execute("""
            INSERT INTO accounts(login, role, salt, digest) VALUES (%s,'teacher','salt','digest') RETURNING id
        """, (uuid4().hex,)).fetchone()[0]
        self.db.execute("INSERT INTO material_review_grants VALUES (%s,%s,'')", (self.teacher, self.department))
        operations.register(self.db, operations.Source(
            key=self.source, name="信息学院", kind="官方数据", owner="信息学院",
            homepage="https://example.edu/", department=self.department, cadence="按需更新"))

    def tearDown(self):
        self.db.rollback()
        self.db.execute("DELETE FROM material_review_tickets WHERE source_id=%s", (self.source,))
        self.db.execute("DELETE FROM campus_versions WHERE document LIKE %s", (self.source + "%",))
        self.db.execute("DELETE FROM campus_documents WHERE source=%s", (self.source,))
        self.db.execute("DELETE FROM campus_sources WHERE key=%s", (self.source,))
        self.db.execute("DELETE FROM material_review_grants WHERE account_id=%s", (self.teacher,))
        self.db.execute("DELETE FROM accounts WHERE id=%s", (self.teacher,))
        self.db.commit()
        self.db.close()

    def ticket(self, document, title, relevance, issued="未标明", *, category="新闻"):
        path = uuid4().hex
        text = body(title, issued).replace("example.edu/", "example.edu/" + path)
        intake = dict(source_id=self.source, document=document, version="v1", document_text=text,
                      source_url=f"https://example.edu/{path}.htm")
        evidence = comparison(intake, {"today": "2026-12-15", "source": {}, "lineage": [], "candidates": []})
        result = {"extraction_ok": True, "title": title, "category": category, "audience": "all",
                  "effective_on": "", "summary": "学" * 30, "search_summary": "检" * 80,
                  "keywords": ["关键词%d" % i for i in range(6)], "relevance": relevance}
        item = review.Submission.model_validate(ticket_payload(
            intake, ticket_decision(evidence, "2026-12-15"), result, f"{document}-run"))
        return int(review.submit(self.db, item, {self.department})["ticket_id"])

    def test_queue_lists_core_pages_first_and_exposes_relevance(self):
        related = self.ticket(self.source + "-intro", "学院简介", "related")
        uncertain = self.ticket(self.source + "-odd", "基本情况", "")
        core = self.ticket(self.source + "-notice", "关于报名的通知", "core", "2026-12-11")
        page = review.list_tickets(self.db, self.teacher, "pending", 30, None)
        ids = [int(row["id"]) for row in page["items"]]
        self.assertEqual(ids[:3], [core, uncertain, related])
        self.assertEqual([row["relevance"] for row in page["items"][:3]], ["core", "", "related"])
        # The ordering holds across pages: the cursor continues after the last row shown.
        first = review.list_tickets(self.db, self.teacher, "pending", 2, None)
        second = review.list_tickets(self.db, self.teacher, "pending", 2, first["next_cursor"])
        self.assertEqual([int(row["id"]) for row in first["items"]] + [int(row["id"]) for row in second["items"]],
                         [core, uncertain, related])

    def test_undated_page_is_approved_without_a_date_and_stored_as_long_lived(self):
        # An incomplete extraction on an undated page: the reviewer names category and audience,
        # and no longer has to invent a date.
        ticket_id = self.ticket(self.source + "-notice", "关于报名的通知", "core", category="官方入口")
        self.db.execute("UPDATE material_review_tickets SET extraction_ok=false WHERE id=%s", (ticket_id,))
        self.db.commit()
        record = review.detail(self.db, self.teacher, ticket_id, None)
        self.assertEqual(record["relevance"], "core")
        self.assertEqual(record["effective_on"], LONG_EFFECTIVE)
        with self.assertRaises(HTTPException) as raised:
            review.decide(self.db, self.teacher, ticket_id, review.Decision(
                expected_revision=1, decision="approved", category="新闻", audience="all"), None)
        self.assertEqual(raised.exception.status_code, 422)
        self.db.rollback()
        decided = review.decide(self.db, self.teacher, ticket_id, review.Decision(
            expected_revision=1, decision="approved", category="新闻", audience="all",
            confirm_incomplete=True), None)
        self.assertEqual(decided["status"], "approved")
        version_id = self.db.execute("SELECT version_id FROM material_review_tickets WHERE id=%s",
                                     (ticket_id,)).fetchone()[0]
        stored = self.db.execute("SELECT effective_on::text, state FROM campus_versions WHERE id=%s",
                                 (version_id,)).fetchone()
        self.assertEqual(stored, (LONG_EFFECTIVE, "pending"))
        row = self.db.execute("SELECT relevance FROM material_review_tickets WHERE id=%s", (ticket_id,)).fetchone()
        self.assertEqual(row[0], "core")
