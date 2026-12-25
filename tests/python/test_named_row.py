"""A list that names a student without a 学号 must not overwrite what is already on record.

The formal instance, 2026-12-21, twice: a list naming a college and one student by name was staged
with the row's state ``new`` — the comparison with the existing record was skipped — and written
over a research project rated 国家级, its attributes reduced to the two the list carried. The row
has to be compared like any other; this is what that comparison must give.
"""
import os
import unittest
from datetime import date
from io import BytesIO
from uuid import uuid4

import psycopg
from fastapi import UploadFile
from openpyxl import Workbook
from psycopg.types.json import Jsonb

import campus.admin as campus_admin
import campus.admin as admin
import campus.records as records
import identity
from fixture_session import login as sign_in

DAY = date(2026, 12, 21)
ITEM = "隐私保护文献助读系统"


def roster(*rows):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    data = BytesIO()
    book.save(data)
    data.seek(0)
    return UploadFile(file=data, filename="名册.xlsx")


@unittest.skipUnless(os.getenv("DATABASE_URL") and os.getenv("SSAP_MIGRATION_URL"), "需要隔离 PostgreSQL")
class NamedRowComparedWithTheRecord(unittest.TestCase):
    def setUp(self):
        self.db = identity.connect()
        self.addCleanup(self.db.close)
        self.addCleanup(self.db.rollback)
        # The isolated database has no administrator yet; one is made the way the first start makes it,
        # by the owner of the tables, with the password the environment names.
        password = os.environ["SSAP_ADMIN_PASSWORD"]
        with psycopg.connect(os.environ["SSAP_MIGRATION_URL"], autocommit=True) as owner:
            campus_admin.initialize(owner)
            admin_id = owner.execute("SELECT id FROM accounts WHERE login='admin'").fetchone()[0]
            salt, digest = identity.credential(password)
            owner.execute("UPDATE accounts SET salt=%s,digest=%s,must_change=false WHERE id=%s", (salt, digest, admin_id))
            owner.execute("DELETE FROM sessions WHERE account_id=%s", (admin_id,))
        self.ctx = self.db, sign_in(self.db, "admin", password)
        self.department = "学院" + uuid4().hex[:10]
        self.login = "00" + uuid4().hex[:8]
        self.name = "邵" + uuid4().hex[:2] + "宁"
        file = roster(["学号", "姓名", "班级"], [self.login, self.name, "网络一班"])
        preview = admin.import_accounts(file, True, self.department, self.ctx)
        file.file.seek(0)
        admin.import_accounts(file, False, self.department, self.ctx, preview["confirmation"])
        self.person = self.db.execute("SELECT id FROM accounts WHERE login=%s", (self.login,)).fetchone()[0]

    def write(self, marks, when=DAY):
        """Stage and apply a list the way the unattended intake does."""
        staged, _ = records.stage(self.db, kind="research", filename="名单.pdf", marks=marks, data_date=when,
                                  department=self.department, created_by=self.person, operator="test", automatic=True)
        self.db.execute("SELECT ssap_apply_records(%s,%s)", (staged, Jsonb({"automatic": True, "operator": "test"})))

    def by_login(self, value, attrs, when=date(2026, 12, 18)):
        """What an earlier list wrote for this student, with its 学号 on it."""
        self.write([{"login": self.login, "name": self.name, "field": "research", "term": "2026-1", "item": ITEM,
                     "value": value, "attrs": attrs, "state": "new", "locator": "工作表第 2 行",
                     "evidence": f"{self.login} {self.name} {ITEM} {value}"}], when)

    def by_name(self, value, attrs, result=""):
        return records.stage(self.db, kind="research", filename="名单.pdf", data_date=DAY, department=self.department,
                             created_by=self.person, operator="test",
                             marks=[{"login": "", "name": self.name, "field": "research", "term": "2026-1", "item": ITEM,
                                     "value": value, "attrs": attrs, "scope": {"学院": self.department}, "state": "new",
                                     "locator": "正文第 7 行", "evidence": f"10 {ITEM} {self.name}{result}"}])

    def rows(self, staged):
        return self.db.execute("SELECT state,old_value,value,attrs FROM campus_record_rows WHERE import_id=%s",
                               (str(staged),)).fetchall()

    def record(self):
        return self.db.execute("SELECT value,attrs FROM campus_student_records WHERE person_id=%s AND field='research'",
                               (self.person,)).fetchall()

    def test_a_named_row_is_compared_and_details_only_add(self):
        self.by_login("国家级", {"级别": "国家级", "角色": "项目负责人", "依托单位": self.department})
        staged, created = self.by_name("成果", {"学院": self.department, "角色": "负责人"})
        self.assertTrue(created)
        [(state, old, value, attrs)] = self.rows(staged)
        # Compared, not ``new``: the row says what it replaces. The generic result keeps the rated level; the
        # details the list carries are added to the ones already there, not put in their place. The role
        # differs, so the row is an update — a person decides it (the unattended intake leaves an update alone).
        self.assertEqual((state, old, value), ("update", "国家级", "国家级"))
        self.assertEqual(attrs, {"级别": "国家级", "角色": "负责人", "依托单位": self.department, "学院": self.department})
        # The list is applied by a person here, naming the rows as the console does; the record keeps the
        # rated level and its details, with the ones the list carries added.
        ids = [row[0] for row in self.db.execute("SELECT id FROM campus_record_rows WHERE import_id=%s", (str(staged),)).fetchall()]
        self.db.execute("SELECT ssap_apply_records(%s,%s)", (staged, Jsonb({"operator": "test", "rows": [{"id": i} for i in ids]})))
        self.assertEqual(self.record(), [("国家级", {"级别": "国家级", "角色": "负责人", "依托单位": self.department,
                                               "学院": self.department})])

    def test_a_named_row_that_changes_the_value_is_an_update_with_the_old_value_on_it(self):
        self.by_login("国家级", {"级别": "国家级"})
        staged, _ = self.by_name("省级", {"级别": "省级", "学院": self.department}, result=" 省级")
        [(state, old, value, _)] = self.rows(staged)
        self.assertEqual((state, old, value), ("update", "国家级", "省级"))

    def test_a_named_row_for_a_student_with_no_record_is_new(self):
        staged, created = self.by_name("成果", {"学院": self.department, "角色": "成员"})
        self.assertTrue(created)
        [(state, old, _, _)] = self.rows(staged)
        self.assertEqual((state, old), ("new", None))


if __name__ == "__main__":
    unittest.main()
