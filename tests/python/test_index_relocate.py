"""A version moved to another category is dropped from its old library, not re-created there."""
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from psycopg.rows import dict_row

import campus_indexing
import campus_operations as operations
from campus_dify import Knowledge
from campus_version_payload import LONG_EFFECTIVE
from identity import connect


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
