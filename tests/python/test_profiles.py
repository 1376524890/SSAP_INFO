"""Real Excel workbooks and PostgreSQL transactions for account-linked profiles."""

import os
import unittest
from io import BytesIO
from uuid import uuid4

from fastapi import HTTPException, UploadFile
from openpyxl import Workbook

import campus.admin as admin
import campus.profiles as profiles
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
        profile = profiles.context(self.db, self.student, ())
        self.assertIn("2026", profile)
        for word in (self.login, "李明", "网络二班", "班长"):
            self.assertNotIn(word, profile)
        self.assertIn("班长", profiles.context(self.db, self.student, ("班委职务",)))

    def test_conflict_and_stale_preview(self):
        with self.assertRaises(HTTPException):
            self.import_people(self.headers, [self.login, "王明"])
        file = workbook(self.headers, self.row)
        preview = admin.import_accounts(file, True, self.department, self.ctx)
        file.file.seek(0)
        self.db.execute("UPDATE accounts SET info='{}' WHERE login=%s", (self.login,))
        with self.assertRaises(HTTPException):
            admin.import_accounts(file, False, self.department, self.ctx, preview["confirmation"])

    def test_an_account_made_before_its_owner_is_completed_not_duplicated(self):
        """A 学号 that already has an account without a name or a college (a demo account, one made ahead
        of the roster) is one account still: the roster fills in what it lacks."""
        login = "N" + self.login
        self.db.execute("INSERT INTO accounts(login,role,salt,digest) VALUES(%s,'student',%s,%s)",
                        (login, *identity.credential("pw-" + login)))
        before = self.db.execute("SELECT count(*) FROM accounts").fetchone()[0]
        preview = self.import_people(["学号", "姓名", "学院", "年级", "手机号"],
                                     [login, "王小明", self.department, "2025", "13800000000"])
        self.assertEqual(preview["rows"][0]["action"], "更新")
        self.assertCountEqual(preview["rows"][0]["changes"],
                              ["姓名 空 → 王小明", "学院或部门 空 → " + self.department, "年级 空 → 2025", "电话（新增或更新）"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM accounts").fetchone()[0], before)
        row = self.db.execute("""SELECT a.name,c.department,a.info->>'grade',a.info->>'phone',a.must_change
                                 FROM accounts a JOIN campus_access c ON c.account_id=a.id WHERE a.login=%s""",
                              (login,)).fetchone()
        self.assertEqual(row, ("王小明", self.department, "2025", "13800000000", False))
        # What is on record now contradicts another person or another college, as for any account.
        with self.assertRaises(HTTPException) as refused:
            self.import_people(["学号", "姓名", "学院"], [login, "王小雨", self.department])
        self.assertIn("已登记为「王小明」", refused.exception.detail)
        with self.assertRaises(HTTPException) as refused:
            self.import_people(["学号", "姓名", "学院"], [login, "王小明", self.department + "二"])
        self.assertIn("已属于", refused.exception.detail)

    def test_two_lines_of_one_student_are_one_account(self):
        """A student named on two lines of one sheet: each line fills what the other left empty; two lines
        that disagree are refused, since neither can be preferred."""
        headers = ["学号", "姓名", "年级", "手机号", "班级"]
        preview = self.import_people(headers, [self.login, "李明", "2026", "13800000000", None],
                                     [self.login, "李明", None, None, "网络一班"])
        self.assertEqual(preview["count"], 1)
        self.assertEqual(preview["rows"][0]["action"], "更新")
        info = self.db.execute("SELECT info FROM accounts WHERE login=%s", (self.login,)).fetchone()[0]
        self.assertEqual((info["grade"], info["phone"], info["class_name"]), ("2026", "13800000000", "网络一班"))
        for third in ([self.login, "李明", "2025"], [self.login, "李乙"]):
            with self.assertRaises(HTTPException) as refused:
                self.import_people(headers, [self.login, "李明", "2026"], third)
            self.assertIn("学号相同但", refused.exception.detail)

    def test_adding_a_student_who_already_has_an_account_appends_what_is_missing(self):
        """The single-account form meets a 学号 that exists: no second account, the fields it lacks are
        filled in, the ones already set stay, and the password is not touched."""
        before = self.db.execute("SELECT count(*) FROM accounts").fetchone()[0]
        digest = self.db.execute("SELECT digest FROM accounts WHERE login=%s", (self.login,)).fetchone()[0]
        form = dict(role="student", login=self.login, name="李明", department=self.department, grade="2025",
                    major="计算机科学", phone="13800000000")
        result = admin.create(admin.Account(**form), self.ctx)
        self.assertEqual((result["existing"], result["id"]), (True, self.student["account_id"]))
        self.assertEqual(sorted(result["appended"]), sorted(["专业", "电话"]))
        self.assertEqual(result["kept"], ["年级"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM accounts").fetchone()[0], before)
        info = self.db.execute("SELECT info FROM accounts WHERE login=%s", (self.login,)).fetchone()[0]
        self.assertEqual((info["grade"], info["major"], info["phone"], info["committee"]),
                         ("2026", "计算机科学", "13800000000", "班长"))
        # Nothing left to add: said so, and nothing written.
        again = admin.create(admin.Account(**form), self.ctx)
        self.assertEqual((again["appended"], again["kept"]), ([], ["年级"]))
        # 「否」 to 班委 on a form that cannot see the registered 职务 does not erase it.
        result = admin.create(admin.Account(**dict(form, grade="2026", is_committee="否")), self.ctx)
        self.assertEqual((result["appended"], result["kept"]), ([], ["是否班委（已登记班委职务「班长」）"]))
        self.assertEqual(self.db.execute("SELECT info->>'committee' FROM accounts WHERE login=%s", (self.login,)).fetchone()[0], "班长")
        self.assertEqual(self.db.execute("SELECT digest FROM accounts WHERE login=%s", (self.login,)).fetchone()[0], digest)
        for wrong, word in ((dict(form, name="王明"), "已登记为"), (dict(form, department=self.department + "二"), "已属于"),
                            (dict(form, role="teacher"), "身份是学生")):
            with self.assertRaises(HTTPException) as refused:
                admin.create(admin.Account(**wrong), self.ctx)
            self.assertEqual(refused.exception.status_code, 409)
            self.assertIn(word, refused.exception.detail)
        # A teacher who already has an account is completed the same way, without any grant.
        teacher = "T" + self.login
        first = admin.create(admin.Account(role="teacher", name="教师", login=teacher, department=self.department), self.ctx)
        self.assertFalse(first.get("existing"))
        second = admin.create(admin.Account(role="teacher", name="教师", login=teacher, department=self.department,
                                            staff_title="辅导员", insights=True, profile_grants=[]), self.ctx)
        self.assertEqual((second["appended"], second["note"]), (["岗位说明"], "权限与授权未改动，需要时请编辑该账号"))
        self.assertEqual(self.db.execute("SELECT insights FROM campus_access WHERE account_id=%s",
                                         (first["id"],)).fetchone()[0], False)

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

        def ask(scope, field, term="", **target):
            plan = profiles.query_plan(scope, {"record_mode": "personal", "fields": [field], "term": term,
                                               "target": {"kind": next(iter(target), "self"), **target}})
            self.assertIsNotNone(plan)
            username = self.login if scope["role"] == "student" else "T" + self.login
            self.db.execute("UPDATE accounts SET must_change=false WHERE login=%s", (username,))
            sign_in(self.db, username, username)
            return profiles.lookup(self.db, scope, plan)

        answer = ask(self.student, "credits", "2026-1")
        self.assertIn("3.5", answer["answer"])
        self.assertNotIn("体育", answer["answer"])
        self.assertIn("档案里已确认：学分。", answer["answer"])
        self.assertIn("没有记录（已授权，档案中未登记）：处分。", ask(self.student, "discipline")["answer"])
        with self.assertRaises(HTTPException):
            ask(self.student, "grades", login="12345")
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
        self.assertIn("3.5", ask(teacher, "credits", "2026-1", name="李明")["answer"])
        # Every record of the college's students is the teacher's to read (2026-12-18); nothing on record is said so.
        self.assertIn("处分暂无可核实的记录", ask(teacher, "discipline", name="李明")["answer"])
        self.import_people(self.headers, ["S" + self.login, *self.row[1:]])
        self.assertEqual(ask(teacher, "credits", name="李明")["status"], "clarify")
        self.import_people(self.headers, [self.login, "李明", "网络二班"])
        self.assertIn("3.5", ask(teacher, "credits", "2026-1", login=self.login)["answer"])   # another class of the same college

    def test_committee_change_and_term_selection(self):
        self.import_people(["学号", "姓名", "是否班委", "班委职务"], [self.login, "李明", "否", None])
        profile = profiles.context(self.db, self.student, ("班委职务",))
        self.assertNotIn("班长", profile)
        self.assertIn("否", profile)
        from campus.teacher_sql import terms
        from datetime import date
        self.assertEqual(terms(date(2026, 12, 16))["上一学期"], "2025-2")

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

        import campus.context as campus_context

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
            first = json.loads(profiles.context(db, student, ("班级",)))
        self.assertRegex(first["本轮日期"], r"^\d{4}-\d{2}-\d{2} 星期[一二三四五六日] \d{2}:\d{2}$")
        self.assertEqual(first["学院或部门"], "信息学院")
        build = __import__("dify.apps.build_graphs", fromlist=["build_graphs"])
        for task in (build.STUDENT_AGENT_TASK, build.STAFF_AGENT_TASK):
            self.assertIn("本轮日期", task)
            self.assertIn("对话历史里更早的轮次各有自己当时的本轮日期", task)
