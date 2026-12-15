"""Account workbook recognition and preview never create records implicitly."""
import os
import unittest
from io import BytesIO
from uuid import uuid4

from fastapi import HTTPException, UploadFile
from openpyxl import Workbook

import campus_admin
import identity


def workbook(login):
    book = Workbook()
    sheet = book.active
    sheet.append(["合成名单"])
    sheet.append(["学生姓名", "学生学号"])
    sheet.append(["演示学生", login])
    raw = BytesIO()
    book.save(raw)
    return raw.getvalue()


class AccountWorkbook(unittest.TestCase):
    def test_aliases_default_department_and_text_account(self):
        [item] = campus_admin.parse_account_workbook(workbook("00001234"), "信息学院")
        self.assertEqual((item.name, item.login, item.department, item.role),
                         ("演示学生", "00001234", "信息学院", "student"))
        with self.assertRaises(HTTPException):
            campus_admin.parse_account_workbook(workbook("00001234"), "")

    def test_formatted_numeric_values_preserve_zeroes(self):
        book = Workbook()
        book.active.append(["教师姓名", "教工号"])
        book.active.append(["演示教师", 12])
        book.active["B2"].number_format = "00000"
        raw = BytesIO()
        book.save(raw)
        [item] = campus_admin.parse_account_workbook(raw.getvalue(), "信息学院")
        self.assertEqual((item.login, item.role), ("00012", "teacher"))

    @unittest.skipUnless(os.getenv("DATABASE_URL"), "需要隔离 PostgreSQL")
    def test_preview_then_import_updates_created_time_once(self):
        with identity.connect() as db, db.transaction(force_rollback=True):
            login = "demo-" + uuid4().hex[:10]
            raw = workbook(login)
            ctx = db, {"login": "admin-test"}
            make_file = lambda: UploadFile(file=BytesIO(raw))
            p = campus_admin.import_accounts(make_file(), True, "信息学院", ctx)
            self.assertEqual(p["rows"][0]["login"], login)
            self.assertIsNone(db.execute("SELECT id FROM accounts WHERE login=%s", (login,)).fetchone())
            self.assertEqual(campus_admin.import_accounts(make_file(), False, "信息学院", ctx), {"count": 1})
            [row] = campus_admin.accounts(login, 0, "student", "信息学院", "pending", "created_at", "desc", ctx)
            self.assertIsNotNone(row["created_at"])
            with self.assertRaises(HTTPException):
                campus_admin.import_accounts(make_file(), False, "信息学院", ctx)
