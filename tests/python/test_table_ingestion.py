"""Verify real workbooks, authorized publication and database calculation."""
import os
import unittest
from decimal import Decimal
from io import BytesIO
from uuid import uuid4

from fastapi import HTTPException
from openpyxl import Workbook, load_workbook

import campus.analysis as campus_analysis
import campus.store as campus_store
import identity


SCHOLARSHIP_HEADERS = ["学号", "学院", "审核状态", "奖学金名称", "评定等级", "金额", "银行卡号"]
SCHOLARSHIP_MAPPING = {
    field: campus_analysis.FIELD_LABELS[field]
    for field in (*campus_analysis.FIELDS["scholarships"], "student_id")
}


def workbook(headers, *rows):
    book = Workbook()
    sheet = book.active
    sheet.title = "数据"
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    content = BytesIO()
    book.save(content)
    book.close()
    return content.getvalue()


class TableValidationTests(unittest.TestCase):
    def test_header_only_roster_is_rejected(self):
        data = workbook(["学号", "专业名称", "姓名"], [None, None, None])
        for validate in (
            lambda: campus_analysis.describe("名册.xlsx", data, ""),
            lambda: campus_analysis.parse("名册.xlsx", data, "roster", {"student_id": "学号"}, ""),
        ):
            with self.assertRaisesRegex(ValueError, "缺少业务记录"):
                validate()

    def test_rows_contain_only_approved_fields_and_validate_scope(self):
        data = workbook(SCHOLARSHIP_HEADERS, ["TEST-001", "信息学院", "已通过", "学业奖学金", "一等奖", 1200.50, "TEST-BANK"])
        title, headers = campus_analysis.describe("奖学金.xlsx", data, "")
        self.assertEqual(title, "数据")
        self.assertNotIn("银行卡号", headers)
        _, rows = campus_analysis.parse("奖学金.xlsx", data, "scholarships", SCHOLARSHIP_MAPPING, "", "信息学院")
        row = rows["2"]
        self.assertEqual(Decimal(row["amount"]), Decimal("1200.50"))
        self.assertEqual(row["student_id"], campus_analysis.identifier("TEST-001"))
        self.assertNotIn("TEST-BANK", str(rows))
        with self.assertRaisesRegex(ValueError, "学院"):
            campus_analysis.parse("奖学金.xlsx", data, "scholarships", SCHOLARSHIP_MAPPING, "", "其他学院")
        with self.assertRaisesRegex(ValueError, "受限字段"):
            campus_analysis.parse("奖学金.xlsx", data, "scholarships",
                                  dict(SCHOLARSHIP_MAPPING, student_id="银行卡号"), "", "信息学院")

    def test_redacted_rows_support_record_totals_but_not_people(self):
        data = workbook(SCHOLARSHIP_HEADERS,
                        [None, "信息学院", "已通过", "学业奖学金", "一等奖", 1200.50],
                        [None, "信息学院", "待辅导员审核", "学业奖学金", "二等奖", 300])
        _, rows = campus_analysis.parse("脱敏.xlsx", data, "scholarships", SCHOLARSHIP_MAPPING, "", "信息学院")
        self.assertEqual(campus_analysis.scholarship_value(rows, "scholarship_records", "", ""), (2, ""))
        self.assertEqual(campus_analysis.scholarship_value(rows, "scholarship_approved_amount", "", ""), (1200.5, ""))
        value, reason = campus_analysis.scholarship_value(rows, "scholarship_students", "", "")
        self.assertIsNone(value)
        self.assertIn("缺少可关联", reason)


@unittest.skipUnless(os.getenv("DATABASE_URL"), "requires PostgreSQL")
class TablePublicationTests(unittest.TestCase):
    def test_catalog_scope_and_precise_monthly_queries(self):
        with identity.connect() as db:
            try:
                account = db.execute("""
                    INSERT INTO accounts(login,role,salt,digest) VALUES (%s,'teacher',%s,%s) RETURNING id
                """, (str(uuid4()), *identity.credential(uuid4().hex))).fetchone()[0]
                scope = {"account_id": account, "role": "teacher", "department": str(uuid4()),
                         "position": "", "insights": True}

                def publish(kind, month, content, mapping):
                    sheet, rows = campus_analysis.parse("验收.xlsx", content, kind, mapping, "", scope["department"])
                    return campus_analysis.publish(db, scope, kind, month, "验收.xlsx", content, sheet, mapping, rows)

                def awards(month, *records):
                    rows = [[sid, scope["department"], state, award, "一等奖", amount] for sid, state, award, amount in records]
                    return publish("scholarships", month, workbook(SCHOLARSHIP_HEADERS, *rows), SCHOLARSHIP_MAPPING)

                roster = publish("roster", "2026-10", workbook(["学号", "专业名称"], ["TEST-001", "计算机科学"],
                                                              ["TEST-002", "软件工程"]),
                                 {"student_id": "学号", "major": "专业名称"})
                first = awards("2026-10", ("TEST-001", "已通过", "学业奖学金", "1200.50"),
                               ("TEST-001", "已通过", "创新奖学金", "300.20"),
                               ("TEST-002", "待辅导员审核", "学业奖学金", "500.40"))
                second = awards("2026-11", ("TEST-002", "已通过", "学业奖学金", "2000.75"))
                unknown = awards("", (None, "已通过", "学业奖学金", "200.00"))
                expected = {
                    "scholarship_records": [3, 1],
                    "scholarship_approved_amount": [1500.7, 2000.75],
                    "scholarship_students": [1, 1],
                }
                for metric, values in expected.items():
                    result = campus_analysis.calculate(db, scope, metric, ["2026-10", "2026-11"], "")
                    self.assertEqual([period["value"] for period in result["periods"]], values)
                    self.assertEqual({source["version"] for source in result["sources"]},
                                     {first["version"], second["version"]})
                filtered = campus_analysis.calculate(db, scope, "scholarship_amount", ["2026-10"], "学业奖学金", "已通过")
                self.assertEqual(filtered["periods"][0]["value"], 1200.5)
                by_major = campus_analysis.calculate(db, scope, "scholarship_amount", ["2026-10"], "", "",
                                                     "计算机科学")
                self.assertEqual(by_major["periods"][0]["value"], 1500.7)
                self.assertEqual({source["version"] for source in by_major["sources"]},
                                 {roster["version"], first["version"]})
                redacted = campus_analysis.calculate(db, scope, "scholarship_students", [""], "")
                self.assertIsNone(redacted["periods"][0]["value"])
                self.assertEqual(redacted["sources"][0]["version"], unknown["version"])
                unknown_amount = campus_analysis.calculate(db, scope, "scholarship_amount", [""], "")
                self.assertEqual(unknown_amount["periods"][0]["value"], 200)
                export = load_workbook(BytesIO(campus_analysis.excel(unknown_amount)), read_only=True)
                try:
                    self.assertEqual(export["指标数据"]["A2"].value, "期间未标注")
                    self.assertEqual(export["指标数据"]["B2"].value, 200)
                finally:
                    export.close()
                missing = campus_analysis.calculate(db, scope, "scholarship_records", ["2026-12"], "")
                self.assertIn("缺少统计期间", missing["periods"][0]["reason"])
                reference = campus_analysis.reference(db, scope, first["version"])
                self.assertEqual(reference["catalog_id"], first["catalog_id"])
                self.assertIn(str(first["version"]), reference["catalog_text"])
                self.assertNotIn("TEST-001", reference["catalog_text"])
                self.assertEqual(campus_store.allowed_ids(db, scope, [first["catalog_id"], roster["catalog_id"]]),
                                 {first["catalog_id"], roster["catalog_id"]})
                self.assertFalse(campus_store.allowed_ids(db, dict(scope, insights=False), [first["catalog_id"]]))
                with self.assertRaises(HTTPException):
                    campus_analysis.reference(db, dict(scope, department="其他学院"), first["version"])
                replacement = awards("2026-10", ("TEST-001", "已通过", "学业奖学金", "400.00"))
                campus_analysis.revoke(db, scope, replacement["version"])
                self.assertEqual(campus_store.allowed_ids(db, scope, [first["catalog_id"], replacement["catalog_id"]]),
                                 {first["catalog_id"]})
                campus_analysis.revoke(db, scope, first["version"])
                with self.assertRaises(HTTPException):
                    campus_analysis.result(db, scope, filtered["id"])
            finally:
                db.rollback()
