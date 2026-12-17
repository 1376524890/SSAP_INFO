"""Real Excel workbooks and PostgreSQL transactions for account-linked profiles."""

import os
import unittest
from datetime import date
from io import BytesIO
from uuid import uuid4

from fastapi import HTTPException, UploadFile
from openpyxl import Workbook

import campus_admin as admin
import campus_profiles as profiles
import identity
from fixture_session import login as sign_in


def workbook(*rows):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    data = BytesIO()
    book.save(data)
    data.seek(0)
    return UploadFile(file=data, filename="档案.xlsx")


@unittest.skipUnless(os.getenv("DATABASE_URL"), "需要隔离 PostgreSQL")
class Profiles(unittest.TestCase):
    def setUp(self):
        self.db = identity.connect()
        self.addCleanup(self.db.close)
        self.addCleanup(self.db.rollback)
        self.ctx = self.db, {"login": "profile-test"}
        self.department = "学院" + uuid4().hex[:10]
        self.login = "00" + uuid4().hex[:8]
        self.headers = ["学号", "姓名", "班级", "年级", "班委职务"]
        self.row = [self.login, "李明", "网络一班", "2026", "班长"]
        self.import_people(self.headers, self.row)
        uid = self.db.execute("SELECT id FROM accounts WHERE login=%s", (self.login,)).fetchone()[0]
        self.student = {"account_id": uid, "role": "student", "department": self.department}

    def import_people(self, *rows):
        file = workbook(*rows)
        preview = admin.import_accounts(file, True, self.department, self.ctx)
        file.file.seek(0)
        admin.import_accounts(file, False, self.department, self.ctx, preview["confirmation"])
        return preview

    def test_reimport_and_catalog(self):
        sql = "SELECT digest,must_change,info FROM accounts WHERE login=%s"
        before = self.db.execute(sql, (self.login,)).fetchone()
        preview = self.import_people(self.headers, [self.login, "李明", "网络二班", None, None])
        after = self.db.execute(sql, (self.login,)).fetchone()
        self.assertEqual(before[:2], after[:2])
        self.assertEqual(preview["rows"][0]["action"], "更新")
        self.assertEqual(after[2]["committee"], "班长")
        self.assertEqual(after[2]["class_name"], "网络二班")
        self.assertEqual(after[2]["grade"], "2026")
        [(body, roles)] = self.db.execute(
            """SELECT body,audience_roles FROM campus_versions
            WHERE category='学生信息' AND department=%s""",
            (self.department,),
        ).fetchall()
        self.assertEqual(roles, ["teacher"])
        for word in self.row:
            self.assertNotIn(word, body)
        profile = profiles.context(self.db, self.student, "我可以申请吗")
        self.assertIn("2026", profile)
        for word in (self.login, "李明", "网络二班", "班长"):
            self.assertNotIn(word, profile)
        self.assertIn("班长", profiles.context(self.db, self.student, "班委申请条件"))

    def test_conflict_and_stale_preview(self):
        with self.assertRaises(HTTPException):
            self.import_people(self.headers, [self.login, "王明"])
        file = workbook(self.headers, self.row)
        preview = admin.import_accounts(file, True, self.department, self.ctx)
        file.file.seek(0)
        self.db.execute("UPDATE accounts SET info='{}' WHERE login=%s", (self.login,))
        with self.assertRaises(HTTPException):
            admin.import_accounts(file, False, self.department, self.ctx, preview["confirmation"])

    def test_private_records(self):
        file = workbook(
            list(profiles.COLUMNS.values()),
            [self.login, "2026-1", "学分", "数学", 2.5],
            [self.login, "2026-1", "学分", "英语", 1],
            [self.login, "2025-2", "学分", "体育", 2],
        )
        preview = admin.import_records(file, ctx=self.ctx)
        file.file.seek(0)
        admin.import_records(file, False, preview["confirmation"], ctx=self.ctx)

        def ask(scope, text):
            plan = profiles.query_plan(scope, text, date(2026, 12, 16))
            self.assertIsNotNone(plan)
            username = self.login if scope["role"] == "student" else "T" + self.login
            self.db.execute("UPDATE accounts SET must_change=false WHERE login=%s", (username,))
            sign_in(self.db, username, username)
            return profiles.lookup(self.db, scope, plan)

        answer = ask(self.student, "我这学期修了多少学分")
        self.assertIn("3.5", answer["answer"])
        self.assertNotIn("体育", answer["answer"])
        self.assertIn("暂无可核实", ask(self.student, "我的处分记录")["answer"])
        with self.assertRaises(HTTPException):
            ask(self.student, "查询学号12345的成绩")
        staff = admin.Account(
            role="teacher",
            name="教师",
            login="T" + self.login,
            department=self.department,
            profile_grants=[{"class_name": "网络一班", "fields": ["credits"]}],
        )
        teacher = {
            "role": "teacher",
            "account_id": admin.save_account(self.ctx, staff)["id"],
            "department": self.department,
        }
        self.assertIn("3.5", ask(teacher, "查询李明本学期学分")["answer"])
        with self.assertRaises(HTTPException):
            ask(teacher, "查询李明的处分")
        self.import_people(self.headers, ["S" + self.login, *self.row[1:]])
        self.assertEqual(ask(teacher, "查询李明的学分")["status"], "clarify")
        self.import_people(self.headers, [self.login, "李明", "网络二班"])
        with self.assertRaises(HTTPException):
            ask(teacher, "学号" + self.login + "的学分")

    def test_committee_change_and_term_selection(self):
        self.import_people(["学号", "姓名", "是否班委", "班委职务"], [self.login, "李明", "否", None])
        profile = profiles.context(self.db, self.student, "班委有哪些工作")
        self.assertNotIn("班长", profile)
        self.assertIn("否", profile)
        self.assertIsNone(profiles.query_plan(self.student, "我需要多少学分才能毕业", date(2026, 12, 16)))
        self.assertEqual(
            profiles.query_plan(self.student, "我上学期的成绩", date(2026, 12, 16))["term"], "2025-2"
        )

    def test_workbook_never_grants_access(self):
        login = "T" + self.login
        self.import_people(["工号", "姓名", "岗位", "研判权限"], [login, "教师", "辅导员", "是"])
        row = self.db.execute(
            """SELECT position,insights,info->>'staff_title',
            (SELECT count(*) FROM campus_profile_grants WHERE teacher_id=a.id)
            FROM accounts a JOIN campus_access c ON a.id=c.account_id WHERE login=%s""",
            (login,),
        ).fetchone()
        self.assertEqual(row, ("", False, "辅导员", 0))


@unittest.skipUnless(
    os.getenv("DATABASE_URL") and os.getenv("SSAP_TEST_DATA_TOKEN"), "需要运行平台和授权凭据"
)
class ProfileCallback(unittest.TestCase):
    def test_callback_is_single_use_and_returns_no_records(self):
        import httpx
        from psycopg.types.json import Jsonb

        import campus_context

        with identity.connect() as db:
            student = sign_in(db, "student01", os.environ["STUDENT_DEMO_PASSWORD"])
            handle = campus_context.issue(db, user=student, app="student_chat")
            fingerprint = campus_context.hash_of(handle)
            plan = {"fields": ["credits"], "term": "2026-1", "target": {}}
            db.execute("UPDATE request_contexts SET profile_query=%s WHERE id=%s", (Jsonb(plan), fingerprint))
        with httpx.Client(trust_env=False) as client:
            url = os.getenv("SSAP_TEST_ORIGIN", "http://localhost:8080") + "/api/dify/profile-query"
            params = {"request_context_id": handle}
            headers = {"Authorization": "Bearer " + os.environ["SSAP_TEST_DATA_TOKEN"]}
            self.assertEqual(client.get(url, params=params).status_code, 401)
            response = client.get(url, params=params, headers=headers)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(set(response.json()), {"receipt"})
            self.assertEqual(client.get(url, params=params, headers=headers).status_code, 403)
        with identity.connect() as db:
            db.execute("DELETE FROM request_contexts WHERE id=%s", (fingerprint,))


class TurnDate(unittest.TestCase):
    @unittest.skipUnless(os.getenv("DATABASE_URL"), "需要 PostgreSQL")
    def test_every_turn_carries_its_own_date(self):
        """「今天」 is the date of the latest turn; earlier turns in a long conversation keep theirs."""
        import json
        with identity.connect() as db:
            student = sign_in(db, "student01", os.environ["STUDENT_DEMO_PASSWORD"])
            first = json.loads(profiles.context(db, student, "我班最近有什么讲座"))
        self.assertRegex(first["本轮日期"], r"^\d{4}-\d{2}-\d{2} 星期[一二三四五六日] \d{2}:\d{2}$")
        self.assertEqual(first["学院或部门"], "信息学院")
        build = __import__("dify.apps.build_graphs", fromlist=["build_graphs"])
        for task in (build.STUDENT_AGENT_TASK, build.STAFF_AGENT_TASK):
            self.assertIn("本轮日期", task)
            self.assertIn("对话历史里更早的轮次各有自己当时的本轮日期", task)
