"""Exercise the Dify tool callback with PostgreSQL and the running platform."""
import json
import os
import unittest
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import campus_analysis
import campus_context
import campus_store
import identity


@unittest.skipUnless(os.getenv("DATABASE_URL") and os.getenv("SSAP_TEST_DATA_TOKEN"), "needs running platform and test credential")
class AuthorizedDataLiveTest(unittest.TestCase):
    def test_two_periods_major_scope_and_small_sample(self):
        with identity.connect() as db:
            account = db.execute("SELECT id FROM accounts WHERE login='teacher01'").fetchone()[0]
            student = db.execute("SELECT id FROM accounts WHERE login='student01'").fetchone()[0]
            user = {"account_id": account, "role": "teacher"}
            scope = campus_store.profile(db, user, insights=True)
            handle = campus_context.issue(db, user=user, app="teacher_chat")
            wrong_role = campus_context.issue(db, user={"account_id": student, "role": "student"}, app="student_chat")
            fields = {"student_id": "学号", "major": "专业"}
            versions = []
            for period, count in (("2097-03", 6), ("2097-04", 2)):
                data = "学号,专业\n" + "\n".join(f"DEMO-{i},软件工程" for i in range(count))
                file = data.encode()
                sheet, rows = campus_analysis.parse("名册.csv", file, "roster", fields, "", scope["department"])
                versions.append(campus_analysis.publish(db, scope, "roster", period, "名册.csv", file,
                                                        sheet, fields, rows)["version"])

        def query(token=os.environ["SSAP_TEST_DATA_TOKEN"], **overrides):
            parameters = dict(request_context_id=handle, metric="students", months="2097-03,2097-04", major="软件工程")
            parameters.update(overrides)
            request = Request("http://localhost:8080/api/dify/authorized-data?" + urlencode(parameters),
                              headers={"Authorization": "Bearer " + token})
            with urlopen(request, timeout=10) as response:
                return json.load(response)

        for status, options in ((401, {"token": "invalid"}), (403, {"request_context_id": wrong_role}),
                                (422, {"department": "其他学院"}), (422, {"metric": "unsupported"})):
            with self.assertRaises(HTTPError) as error:
                query(**options)
            self.assertEqual(error.exception.code, status)
            error.exception.close()
        result = query()
        self.assertEqual(result["data_versions"], versions)
        self.assertEqual([row["value"] for row in result["periods"]], [6, None])
        self.assertIn("样本少于五条", result["periods"][1]["reason"])
        self.assertIsNone(result["comparison"])
        with identity.connect() as db:
            self.assertEqual(campus_analysis.result(db, scope, result["id"])["periods"], result["periods"])
            self.assertTrue(campus_analysis.excel(campus_analysis.result(db, scope, result["id"])).startswith(b"PK"))
            campus_analysis.revoke(db, scope, versions[0])
            self.assertEqual(db.execute("SELECT count(*) FROM dify_tool_invocations WHERE request_context_hash=%s",
                                       (campus_context.hash_of(handle),)).fetchone()[0], 1)
