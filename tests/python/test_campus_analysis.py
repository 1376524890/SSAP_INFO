import os
import unittest
from io import BytesIO
from uuid import uuid4

from fastapi import HTTPException
from openpyxl import load_workbook

import campus.analysis as campus_analysis
import campus.store as campus_store
import identity


@unittest.skipUnless(os.getenv("DATABASE_URL"), "requires PostgreSQL")
class CampusAnalysisTests(unittest.TestCase):
    def test_two_periods_sources_xlsx_missing_and_revocation(self):
        with identity.connect() as db:
            try:
                account = db.execute("""
                    INSERT INTO accounts(login,role,salt,digest) VALUES (%s,'teacher',%s,%s) RETURNING id
                """, (str(uuid4()), *identity.credential(uuid4().hex))).fetchone()[0]
                department = str(uuid4())
                db.execute("INSERT INTO identity_spaces(account_id,role,department,insights) VALUES (%s,'teacher',%s,true)",
                           (account, department))
                scope = campus_store.profile(db, {"account_id": account, "role": "teacher"}, insights=True)

                def publish(kind, month, data):
                    mapping = {"activity_id": "活动编号", "student_id": "学号"}
                    content = ("活动编号,学号\n" + data).encode()
                    sheet, rows = campus_analysis.parse("=安全.csv", content, kind, mapping, "")
                    return campus_analysis.publish(db, scope, kind, month, "=安全.csv", content, sheet, mapping, rows)

                first, second = "2026-10", "2026-11"
                for month in (first, second):
                    publish("registrations", month, "A,01\nA,02\nA,02\n")
                version = publish("attendance", first, "A,01\nA,01\nA,99\n")
                self.assertTrue(publish("attendance", first, "A,01\nA,01\nA,99\n")["duplicate"])
                incomplete = campus_analysis.calculate(db, scope, "attendance_rate", [first, second], "")
                self.assertEqual([p["value"] for p in incomplete["periods"]], [0.5, None])
                self.assertIsNone(incomplete["comparison"])
                publish("attendance", second, "A,01\nA,02\n")
                result = campus_analysis.calculate(db, scope, "attendance_rate", [first, second], "")
                self.assertEqual([p["value"] for p in result["periods"]], [0.5, 1])
                self.assertEqual(result["comparison"], 0.5)
                self.assertEqual(len(result["sources"]), 4)
                book = load_workbook(BytesIO(campus_analysis.excel(result)))
                try:
                    self.assertEqual(book["指标数据"]["B2"].value, 0.5)
                    self.assertEqual(book["指标数据"]["B3"].value, 1)
                    self.assertEqual(book["口径与来源"]["D2"].data_type, "s")
                finally:
                    book.close()
                with self.assertRaises(HTTPException):
                    campus_analysis.result(db, dict(scope, department="其他学院"), result["id"])
                db.execute("UPDATE campus_data_versions SET revoked=true WHERE id=%s", (version["version"],))
                with self.assertRaises(HTTPException):
                    campus_analysis.result(db, scope, result["id"])
            finally:
                db.rollback()
