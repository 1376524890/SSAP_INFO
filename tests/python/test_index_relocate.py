"""A version moved to another category is dropped from its old library, not re-created there."""
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from psycopg.rows import dict_row

import campus.freshness as campus_freshness
import campus.indexing as campus_indexing
import campus.store as campus_store
import campus.operations as operations
from campus.dify import Knowledge
from campus.version_payload import LONG_EFFECTIVE
from identity import connect, credential


@unittest.skipUnless(os.getenv("DATABASE_URL"), "需要 PostgreSQL 运行索引迁移测试")
class RelocatedVersion(unittest.TestCase):
    def setUp(self):
        self.db = connect()
        self.source = "relocate-" + uuid4().hex
        self.affairs, self.general = uuid4(), uuid4()
        operations.register(self.db, operations.Source(
            key=self.source, name="信息学院", kind="官方数据", owner="信息学院",
            homepage="https://example.edu/", department="信息学院", cadence="按需更新"))
        operations.stage(self.db, operations.Material(
            document=self.source + "-intro", source=self.source, version="v1", title="学院简介",
            category="学工数据", keywords=["学院简介"], publisher="信息学院", audience="在校师生",
            department="信息学院", audience_roles=["student", "teacher"], body="学院成立于 2004 年。",
            effective_on=LONG_EFFECTIVE, original_url="https://example.edu/xyjj.htm"))
        self.version = self.db.execute(
            "SELECT id FROM campus_versions WHERE document=%s", (self.source + "-intro",)).fetchone()[0]
        self.assertTrue(operations.activate_version(self.db, self.source + "-intro", self.version))
        self.knowledge = Knowledge("http://127.0.0.1/v1", "", self.affairs, "", "", None,
                                   datasets={"学工数据": self.affairs, "通用知识": self.general})
        # The version sits in the affairs library, indexed and ready, as a whole-site collection left it.
        self.db.execute("INSERT INTO campus_dify_index(dataset_id, version_id, document_id, ready) VALUES (%s,%s,%s,true)",
                        (self.affairs, self.version, uuid4()))
        self.db.commit()

    def tearDown(self):
        self.db.rollback()
        self.db.execute("DELETE FROM campus_dify_index WHERE version_id=%s", (self.version,))
        self.db.execute("DELETE FROM campus_versions WHERE document=%s", (self.source + "-intro",))
        self.db.execute("DELETE FROM campus_documents WHERE key=%s", (self.source + "-intro",))
        self.db.execute("DELETE FROM campus_sources WHERE key=%s", (self.source,))
        self.db.commit()
        self.db.close()

    def job(self):
        with self.db.cursor(row_factory=dict_row) as cur:
            return cur.execute("""
                SELECT i.*, v.document, v.version, v.category, v.state, v.title, v.body, v.audience_roles,
                       v.department, v.position, v.keywords, v.search_summary, v.effective_on, v.expires_on,
                       true AS active, true AS valid, false AS scheduled
                FROM campus_dify_index i JOIN campus_versions v ON v.id=i.version_id WHERE i.version_id=%s
            """, (self.version,)).fetchone()

    def test_the_task_centre_shows_a_material_on_its_way_into_the_library(self):
        """审核通过 → 排队 → 建立索引 → 可检索, and the reason with the next retry when it failed; a
        teacher sees the tickets within their review scope only."""
        import campus.tasks as campus_tasks
        db = self.db
        teachers = []
        try:
            for department in ("信息学院", "商学院"):
                teachers.append(db.execute("INSERT INTO accounts(login,role,salt,digest) VALUES(%s,'teacher',%s,%s) RETURNING id",
                                           (uuid4().hex, *credential(uuid4().hex))).fetchone()[0])
                db.execute("INSERT INTO material_review_grants(account_id,department) VALUES(%s,%s)", (teachers[-1], department))
            db.execute("""INSERT INTO material_review_tickets(source_id,document,version,material,payload_hash,run_id,summary,
                          quality_flags,version_note,is_synthetic,status,reviewed_at,reviewed_by,version_id)
                          VALUES (%s,%s,'v1','{"department":"信息学院"}','digest','run','','{}','',false,'approved',now(),%s,%s)""",
                       (self.source, self.source + "-intro", teachers[0], self.version))
            administrator = {"account_id": teachers[0], "role": "admin", "department": "信息学院"}
            insider = {"account_id": teachers[0], "role": "teacher", "department": "信息学院"}
            outsider = {"account_id": teachers[1], "role": "teacher", "department": "商学院"}

            def shown(profile):
                return [row["state"] for row in campus_tasks.queue(db, profile)["items"]
                        if row["kind"] == "索引入库" and row["id"] == self.version]
            self.assertEqual(shown(administrator), ["done"])   # indexed, and approved today
            db.execute("UPDATE campus_dify_index SET ready=false, document_id=NULL WHERE version_id=%s", (self.version,))
            self.assertEqual(shown(administrator), ["queued"])
            db.execute("UPDATE campus_dify_index SET document_id=%s WHERE version_id=%s", (uuid4(), self.version))
            self.assertEqual(shown(administrator), ["running"])
            db.execute("UPDATE campus_dify_index SET last_error='Dify 限流', next_attempt=now()+interval '1 minute' WHERE version_id=%s",
                       (self.version,))
            row, = [row for row in campus_tasks.queue(db, administrator)["items"]
                    if row["kind"] == "索引入库" and row["id"] == self.version]
            self.assertEqual((row["state"], row["category"], "Dify 限流" in row["message"], "下次" in row["phase"]),
                             ("failed", "学工数据", True, True))
            self.assertEqual(shown(insider), ["failed"])
            self.assertEqual(shown(outsider), [])
        finally:
            db.rollback()

    def test_moved_version_is_removed_from_the_old_library_and_registered_in_the_new_one(self):
        self.db.execute("UPDATE campus_versions SET category='通用知识' WHERE id=%s", (self.version,))
        self.db.commit()
        with patch.object(Knowledge, "find_documents", return_value=[]) as find, \
             patch.object(Knowledge, "remove_document") as remove, \
             patch.object(Knowledge, "add_document", return_value=uuid4()) as add, \
             patch.object(Knowledge, "set_marker"), patch.object(Knowledge, "request", return_value=None):
            campus_indexing.synchronize(self.db, self.knowledge, self.job())
            # Dropped from affairs by name and by id; nothing re-created there.
            remove.assert_called_once()
            self.assertEqual(remove.call_args.kwargs.get("dataset"), self.affairs)
            add.assert_not_called()
            self.assertEqual(self.db.execute(
                "SELECT count(*) FROM campus_dify_index WHERE version_id=%s AND dataset_id=%s",
                (self.version, self.affairs)).fetchone()[0], 0)
            # The next round files the version under its new category's library.
            campus_indexing.next_job(self.db, self.knowledge)
            row = self.db.execute("SELECT dataset_id, requested_by FROM campus_dify_index WHERE version_id=%s",
                                  (self.version,)).fetchone()
            self.assertEqual(row, (self.general, None))

    def test_version_in_its_own_library_is_left_alone(self):
        with patch.object(Knowledge, "find_documents", return_value=[]) as find, \
             patch.object(Knowledge, "remove_document") as remove, \
             patch.object(Knowledge, "add_document", return_value=uuid4()) as add, \
             patch.object(Knowledge, "set_marker"), patch.object(Knowledge, "request", return_value=None):
            campus_indexing.synchronize(self.db, self.knowledge, self.job())
            remove.assert_not_called()
            self.assertEqual(self.db.execute(
                "SELECT count(*) FROM campus_dify_index WHERE version_id=%s", (self.version,)).fetchone()[0], 1)


@unittest.skipUnless(os.getenv("DATABASE_URL"), "需要 PostgreSQL 运行过期知识库测试")
class ArchivedInArchiveLibrary(unittest.TestCase):
    """An archived version is indexed in 过期资料 for a year, with publish_status=archived, and the
    in-lock re-check that follows a successful write must not fail on a missing column."""

    def setUp(self):
        self.db = connect()
        self.source = "archive-" + uuid4().hex
        self.affairs, self.archive = uuid4(), uuid4()
        operations.register(self.db, operations.Source(
            key=self.source, name="信息学院", kind="官方数据", owner="信息学院",
            homepage="https://example.edu/", department="", cadence="按需更新"))
        operations.stage(self.db, operations.Material(
            document=self.source + "-talk", source=self.source, version="v1", title="卓越讲坛第72讲",
            category="学工数据", keywords=["讲坛"], publisher="信息学院", audience="在校师生",
            department="", audience_roles=["student", "teacher"], body="讲座时间：2024年6月27日 10:00",
            effective_on=LONG_EFFECTIVE, expires_on=None))
        self.version = self.db.execute(
            "SELECT id FROM campus_versions WHERE document=%s", (self.source + "-talk",)).fetchone()[0]
        self.assertTrue(operations.activate_version(self.db, self.source + "-talk", self.version))
        from datetime import date
        # Expired long ago, but archived today: that is what the archive library's year counts from.
        self.db.execute("UPDATE campus_versions SET effective_on='2024-06-26', expires_on='2024-06-27' WHERE id=%s",
                        (self.version,))
        campus_freshness.refresh(self.db, campus_store.today())
        self.assertEqual(self.db.execute(
            "SELECT state, archived_on FROM campus_versions WHERE id=%s", (self.version,)).fetchone(),
            ("archived", campus_store.today()))
        self.knowledge = Knowledge("http://127.0.0.1/v1", "", self.affairs, "", "", None,
                                   datasets={"学工数据": self.affairs, "过期资料": self.archive})
        self.db.commit()

    def tearDown(self):
        self.db.rollback()
        self.db.execute("DELETE FROM campus_dify_index WHERE version_id=%s", (self.version,))
        self.db.execute("DELETE FROM campus_versions WHERE document=%s", (self.source + "-talk",))
        self.db.execute("DELETE FROM campus_documents WHERE key=%s", (self.source + "-talk",))
        self.db.execute("DELETE FROM campus_sources WHERE key=%s", (self.source,))
        self.db.commit()
        self.db.close()

    def job(self):
        # The same columns next_job selects, so wanted() sees dataset_id and archived_on.
        with self.db.cursor(row_factory=dict_row) as cur:
            return cur.execute("""
                SELECT i.*, v.document, v.version, v.category, v.state, v.title, v.body, v.audience_roles,
                       v.department, v.position, v.keywords, v.search_summary, v.effective_on, v.expires_on,
                       v.archived_on, true AS active, false AS valid, false AS scheduled
                FROM campus_dify_index i JOIN campus_versions v ON v.id=i.version_id
                WHERE i.version_id=%s AND i.dataset_id=%s
            """, (self.version, self.archive)).fetchone()

    def test_archived_version_is_registered_in_the_archive_library_and_indexed(self):
        campus_indexing.next_job(self.db, self.knowledge)
        rows = self.db.execute("SELECT dataset_id FROM campus_dify_index WHERE version_id=%s",
                               (self.version,)).fetchall()
        self.assertEqual(rows, [(self.archive,)], "only the archive library, not the category library")
        job = self.job()
        self.assertTrue(campus_indexing.wanted(job, self.knowledge))
        document = uuid4()
        remote = {"name": f"ssap-{job['marker']}", "indexing_status": "completed", "enabled": True,
                  "archived": False, "doc_metadata": []}
        with patch.object(Knowledge, "find_documents", return_value=[]), \
             patch.object(Knowledge, "add_document", return_value=document), \
             patch.object(Knowledge, "set_marker") as marker, \
             patch.object(Knowledge, "request", return_value=remote), \
             patch.object(campus_indexing, "version_retrievable", return_value=True) as retrievable:
            # Round one creates the Dify document; round two tags and verifies it.
            campus_indexing.synchronize(self.db, self.knowledge, job)
            campus_indexing.synchronize(self.db, self.knowledge, self.job())
        self.assertEqual(marker.call_args.kwargs["metadata"]["publish_status"], "archived")
        # Archived material is verified without the date rule, under the archived status.
        self.assertTrue(retrievable.call_args.kwargs["legacy"])
        self.assertEqual(retrievable.call_args.kwargs["scope"], {"publish_status": "archived"})
        row = self.db.execute("SELECT ready, validity_tagged, last_error FROM campus_dify_index WHERE version_id=%s",
                              (self.version,)).fetchone()
        self.assertEqual(row, (True, True, None))
        # A year after archiving the document is removed and the row forgotten.
        self.db.execute("UPDATE campus_versions SET archived_on=current_date-366 WHERE id=%s", (self.version,))
        self.db.commit()
        self.assertFalse(campus_indexing.wanted(self.job(), self.knowledge))
        with patch.object(Knowledge, "find_documents", return_value=[document]), \
             patch.object(Knowledge, "remove_document") as remove:
            campus_indexing.synchronize(self.db, self.knowledge, self.job())
        remove.assert_called_once_with(document, dataset=self.archive)
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM campus_dify_index WHERE version_id=%s", (self.version,)).fetchone()[0], 0)
