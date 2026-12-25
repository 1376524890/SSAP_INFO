"""Account workbook recognition and preview never create records implicitly."""
import os
import unittest
from datetime import datetime
from io import BytesIO
from uuid import uuid4

from fastapi import HTTPException, UploadFile
from openpyxl import Workbook

import campus.admin as campus_admin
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

    def test_student_roster_maps_fields_and_preserves_codes(self):
        from campus.profiles import ROSTER_FIELDS
        book = Workbook()
        headers = ["姓名", "学号", "专业名称", "电子邮箱", "手机号码", *ROSTER_FIELDS.values()]
        table = {header: "合成资料" for header in ROSTER_FIELDS.values()}
        table.update({"出生日期": datetime(2008, 1, 12), "入学日期": "2026年9月1日",
                      "预计毕业日期": "2030-06", "专业代码": "001", "班号": "0002", "QQ号码": "000123"})
        book.active.append(headers)
        book.active.append(["合成学生", "00001234", "计算机", "demo@example.invalid", "00000001",
                            *(table[header] for header in ROSTER_FIELDS.values())])
        raw, columns = BytesIO(), {}
        book.save(raw)
        [item] = campus_admin.parse_account_workbook(raw.getvalue(), "信息学院", columns)
        self.assertEqual((item.major, item.email, item.phone), ("计算机", "demo@example.invalid", "00000001"))
        self.assertEqual(set(item.roster), set(ROSTER_FIELDS))
        for key, value in {"birth_date": "2008-01-12", "enrollment_date": "2026-09-01",
                           "expected_graduation_date": "2030-06", "major_code": "001",
                           "class_code": "0002", "qq": "000123"}.items():
            self.assertEqual(item.roster[key], value)
        self.assertEqual(columns["培养方式"], "training_mode")

    def test_row_and_column_limits(self):
        from campus.profiles import IMPORT_MAX_ROWS
        from unittest.mock import patch
        book = Workbook(write_only=True)
        sheet = book.create_sheet()
        sheet.append(["学号", "姓名", *[f"预留{i}" for i in range(125)], "专业名称"])
        for n in range(IMPORT_MAX_ROWS):
            sheet.append([f"fake-{n:05}", "演示学生", *([None] * 125), "计算机"])
        raw = BytesIO()
        book.save(raw)
        data = raw.getvalue()
        rows = campus_admin.parse_account_workbook(data, "信息学院")
        self.assertEqual((len(rows), rows[-1].major), (IMPORT_MAX_ROWS, "计算机"))
        self.assertGreaterEqual(IMPORT_MAX_ROWS, 5000)
        with patch.object(campus_admin.campus_profiles, "IMPORT_MAX_ROWS", 1000):
            with self.assertRaisesRegex(HTTPException, "1000"):
                campus_admin.parse_account_workbook(data, "信息学院")
        with patch.object(campus_admin, "ACCOUNT_COLUMNS", 127):
            with self.assertRaisesRegex(HTTPException, "127"):
                campus_admin.parse_account_workbook(data, "信息学院")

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
