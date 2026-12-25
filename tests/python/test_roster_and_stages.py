"""What a list says about a student, in order: the stages of a result, the day a list is dated, and a roster.

2026-12-22, two lists of the OA crawl:
- 《拟推荐学生名单的公示》 (发文 13 November, read 22 December) was dated the day it was read and so
  taken for newer than the 《获奖名单》 of 1 December; the owner: 先拟推荐后获奖，应该能理清这个逻辑关系.
  A result has stages: an earlier-stage list does not undo the later stage on record, and a list is dated
  by the material's own 发文日期.
- 《大类专业分流结果》 (序号 所在学院 学号 姓名 年级 原大类/专业 原班级 现专业 现班级) was left to the
  information Agent to copy cell by cell and every row shifted by one student. Its columns are the
  account's own (年级, 专业, 班级): the program reads it by 学号 and the rows wait as a roster update.
"""
import os
import unittest
from datetime import date
from io import BytesIO
from uuid import uuid4

from fastapi import UploadFile
from openpyxl import Workbook
from psycopg.types.json import Jsonb

import identity
import campus.admin as admin
import campus.records as records
from test_review_auto_approve import OneSource, body, filed
import campus.material_review as review
import campus.operations as operations
import campus.version_payload as payload
from fixture_session import login as sign_in

DAY = date(2026, 12, 22)
ITEM = "小米助学金"


def roster(*rows):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    data = BytesIO()
    book.save(data)
    data.seek(0)
    return UploadFile(file=data, filename="名册.xlsx")


class StagesOfAResult(unittest.TestCase):
    def test_an_earlier_stage_never_overrides_the_later_one_on_record(self):
        self.assertEqual(records.stage_of("拟推荐"), 0)
        self.assertEqual(records.stage_of("拟获奖"), 0)
        self.assertEqual(records.stage_of("获奖"), 1)
        self.assertEqual(records.stage_of("认定"), 1)
        self.assertEqual(records.stage_of("通过"), 1)
        self.assertIsNone(records.stage_of("一等奖"))
        self.assertIsNone(records.stage_of(""))
        self.assertIsNone(records.stage_of(None))

    def test_a_roster_in_a_text_is_read_by_its_numbers(self):
        text = ("2026-2027学年第一学期2026级本科新生大类专业分流结果\n"
                "序号 所在学院 学号 姓名 年级 原大类/专业 原班级 现专业 现班级 备注\n"
                "1 财政税务学院 2026310003 朱栩瑶 2026 财政学类 财政学类26-1 财政学(财政基础理论) 财政基础理论26\n"
                "2 信息学院 2026312425 亢博钰 2026 计算机类 计算机类26-1 人工智能 人工智能26\n"
                "3 信息学院 2026312427 李宁宁 2026 计算机类 计算机类26-1 人工智能 人工智能26\n"
                "第 2 页\n"
                "序号 所在学院 学号 姓名 年级 原大类/专业 原班级 现专业 现班级 备注\n"
                "4 信息学院 2026312428 田 源 2026 计算机类 计算机类26-1 人工智能 人工智能26\n")
        found, headers = records.roster_table(text.splitlines(), "…分流结果.pdf")
        self.assertEqual(headers[2:4], ["学号", "姓名"])
        self.assertEqual([(r.login, r.name, r.department, r.grade, r.major, r.class_name) for r in found], [
            ("2026310003", "朱栩瑶", "财政税务学院", "2026", "财政学(财政基础理论)", "财政基础理论26"),
            ("2026312425", "亢博钰", "信息学院", "2026", "人工智能", "人工智能26"),
            ("2026312427", "李宁宁", "信息学院", "2026", "人工智能", "人工智能26"),
            ("2026312428", "田源", "信息学院", "2026", "人工智能", "人工智能26"),
        ])
        # A table with a record column is not a roster.
        none, headers = records.roster_table("学号 姓名 获奖名称 等级\n2026312425 亢博钰 小米奖学金 一等".splitlines(), "获奖名单")
        self.assertIsNone(none)


@unittest.skipUnless(os.getenv("DATABASE_URL") and os.getenv("SSAP_MIGRATION_URL"), "需要隔离 PostgreSQL")
class RosterAndStagesInTheDatabase(OneSource):
    def setUp(self):
        super().setUp()
        self.db.commit()   # the source and the grant stay for the ticket below; tearDown removes them
        password = os.environ["SSAP_ADMIN_PASSWORD"]
        with __import__("psycopg").connect(os.environ["SSAP_MIGRATION_URL"], autocommit=True) as owner:
            admin.initialize(owner)
            admin_id = owner.execute("SELECT id FROM accounts WHERE login='admin'").fetchone()[0]
            salt, digest = identity.credential(password)
            owner.execute("UPDATE accounts SET salt=%s,digest=%s,must_change=false WHERE id=%s", (salt, digest, admin_id))
            owner.execute("DELETE FROM sessions WHERE account_id=%s", (admin_id,))
        self.admin_id = admin_id
        # self.department stays the one OneSource registered the source under.
        self.login = "2026" + str(uuid4().int % 10**7).zfill(7)   # a 学号 the program's NUMBER recognises
        self.name = "邵" + "宁泰安和"[uuid4().int % 4] + "宁"   # a Chinese name the program's PERSON recognises
        # The student, made the way an administrator makes one (the roster import), under the same college.
        from campus.profiles import import_accounts
        from campus.admin import save_account, parse_account_workbook
        columns, meta = {}, {}
        file = roster(["学号", "姓名", "学院", "年级", "专业", "班级"],
                      [self.login, self.name, self.department, "2026", "计算机类", "计算机类26-1"])
        records_ = parse_account_workbook(file.file.read(), "", columns, meta)
        ctx = self.db, sign_in(self.db, "admin", password)
        preview = import_accounts(ctx, records_, columns, b"", "名册.xlsx", True, "", save_account)
        import_accounts(ctx, records_, columns, b"", "名册.xlsx", False, preview["confirmation"], save_account)
        self.person = self.db.execute("SELECT id FROM accounts WHERE login=%s", (self.login,)).fetchone()[0]
        self.db.commit()

    def tearDown(self):
        # The student was committed (the roster import commits): remove what this test made of it, as the
        # owner of the tables (the app role may not delete from every one of them).
        import psycopg
        self.db.rollback()
        with psycopg.connect(os.environ["SSAP_MIGRATION_URL"], autocommit=True) as owner:
            owner.execute("DELETE FROM campus_profile_changes WHERE person_id=%s", (self.person,))
            owner.execute("DELETE FROM campus_student_records WHERE person_id=%s", (self.person,))
            # evidence, changes and rows go with their list (foreign keys)
            owner.execute("DELETE FROM campus_record_evidence WHERE row_id IN (SELECT id FROM campus_record_rows WHERE import_id IN (SELECT id FROM campus_record_imports WHERE created_by=%s))", (self.admin_id,))
            owner.execute("DELETE FROM campus_record_changes WHERE import_id IN (SELECT id FROM campus_record_imports WHERE created_by=%s)", (self.admin_id,))
            owner.execute("DELETE FROM campus_record_imports WHERE created_by=%s", (self.admin_id,))
            owner.execute("DELETE FROM campus_roster_profiles WHERE person_id=%s", (self.person,))
            owner.execute("DELETE FROM ai_usage WHERE account_id=%s", (self.person,))
            owner.execute("DELETE FROM campus_access WHERE account_id=%s", (self.person,))
            owner.execute("DELETE FROM campus_profile_grants WHERE teacher_id=%s", (self.person,))
            owner.execute("DELETE FROM sessions WHERE account_id=%s", (self.person,))
            owner.execute("DELETE FROM accounts WHERE id=%s", (self.person,))
        super().tearDown()

    def list_(self, value, when, item=ITEM, evidence="正文第 3 行", automatic=False):
        staged, _ = records.stage(self.db, kind="document", filename="名单.pdf", data_date=when, department=self.department,
                                  created_by=self.admin_id, operator="test", automatic=automatic,
                                  marks=[{"login": self.login, "name": self.name, "field": "funding", "term": "2026-1", "item": item,
                                          "value": value, "attrs": {}, "state": "new", "locator": evidence,
                                          "evidence": f"{self.login} {self.name} {item} {value}"}])
        return staged

    def written(self, value, when):
        """What an earlier list put on record for this student, applied the unattended way."""
        staged = self.list_(value, when, automatic=True)
        self.db.execute("SELECT ssap_apply_records(%s,%s)", (staged, Jsonb({"automatic": True, "operator": "test"})))
        self.db.commit()

    def rows(self, staged):
        return self.db.execute("SELECT state,old_value,value,message FROM campus_record_rows WHERE import_id=%s",
                               (str(staged),)).fetchall()

    def record(self):
        return self.db.execute("SELECT value FROM campus_student_records WHERE person_id=%s AND item=%s",
                               (self.person, ITEM)).fetchall()

    def test_a_later_stage_on_record_is_not_undone_by_an_earlier_stage_list_whatever_the_day(self):
        self.written("获奖", date(2026, 12, 1))
        # Dated the day it was read, as the unattended intake used to: still the earlier stage.
        staged = self.list_("拟推荐", DAY, automatic=True)
        [(state, old, value, message)] = self.rows(staged)
        self.assertEqual((state, old, value), ("stale", "获奖", "拟推荐"))
        self.assertIn("更早的阶段", message)
        self.db.execute("SELECT ssap_apply_records(%s,%s)", (staged, Jsonb({"automatic": True, "operator": "test"})))
        self.assertEqual(self.record(), [("获奖",)])

    def test_the_earlier_stage_then_the_later_one_is_an_update(self):
        self.written("拟推荐", date(2026, 11, 13))
        staged = self.list_("获奖", date(2026, 12, 1))
        [(state, old, value, _)] = self.rows(staged)
        self.assertEqual((state, old, value), ("update", "拟推荐", "获奖"))

    def test_a_roster_material_becomes_a_roster_change_list_and_then_the_accounts(self):
        title = "2026-2027学年第一学期2026级本科新生大类专业分流结果"
        table = ("序号 所在学院 学号 姓名 年级 原大类/专业 原班级 现专业 现班级 备注\n"
                 f"1 财政税务学院 2026310003 朱栩瑶 2026 财政学类 财政学类26-1 财政学(财政基础理论) 财政基础理论26\n"
                 f"2 {self.department} {self.login} {self.name} 2026 计算机类 计算机类26-1 人工智能 人工智能26\n"
                 f"3 {self.department} 2026999999 另一个学生 2026 计算机类 计算机类26-2 人工智能 人工智能26\n")
        # A collected page whose body is the table: filed as the collector files it, then approved.
        address = f"{uuid4().hex}-page"
        text = f"# {title}\n原文链接：https://example.edu/{address}.htm\n发文日期：2026-09-21\n\n{table}"
        intake = dict(source_id=self.source, document=self.source + "-fenliu", version="web-1", is_synthetic=False,
                      document_text=text, source_url=f"https://example.edu/{address}.htm")
        from campus.version_governance import comparison
        from campus.version_governance import ticket_decision
        evidence = comparison(intake, {"today": "2026-09-21", "source": {}, "lineage": [], "candidates": []})
        result = filed(title, effective_on="2026-09-21")
        item = review.Submission.model_validate(payload.ticket_payload(
            intake, ticket_decision(evidence, "2026-09-21"), result, "fenliu-run"))
        ticket = int(review.submit(self.db, item, {self.department} | {""})["ticket_id"])
        self.ticket_id = ticket
        self.link(ticket)
        self.assertEqual(review.settle_automatically(self.db, ticket, self.teacher, None), ("approved", None))
        self.db.commit()
        import_id, created, kind = records.stage_material(self.db, ticket, DAY, account_id=self.admin_id,
                                                          operator="test", automatic=True)
        self.db.commit()
        self.assertEqual((created, kind), (True, "roster"))
        rows = self.db.execute("""SELECT id, item, value, old_value, state, login FROM campus_record_rows
                                  WHERE import_id=%s ORDER BY id""", (str(import_id),)).fetchall()
        # Only this college's student, and only what would change.
        self.assertEqual([(r[1], r[3], r[2], r[4]) for r in rows], [("专业", "计算机类", "人工智能", "update"),
                                                                   ("班级", "计算机类26-1", "人工智能26", "update")])
        self.assertEqual({r[5] for r in rows}, {self.login})
        note = self.db.execute("SELECT note FROM campus_record_imports WHERE id=%s", (str(import_id),)).fetchone()[0]
        self.assertTrue(note.startswith("来自已审核资料「" + title) and "名册表" in note, note)
        # Confirmed by an administrator's session, as the console does it.
        self.db.commit()
        self.db.execute("DELETE FROM sessions WHERE account_id=%s", (self.admin_id,))
        principal = sign_in(self.db, "admin", os.environ["SSAP_ADMIN_PASSWORD"])
        self.assertEqual(principal["account_id"], self.admin_id)
        written = records.roster_from_material(self.db, str(import_id), [r[0] for r in rows], principal)
        self.assertEqual(written, 2)
        info = self.db.execute("SELECT info FROM accounts WHERE id=%s", (self.person,)).fetchone()[0]
        self.assertEqual((info["major"], info["class_name"]), ("人工智能", "人工智能26"))
        self.assertEqual(self.db.execute("SELECT count(*) FROM campus_student_records WHERE person_id=%s", (self.person,)).fetchone()[0], 0,
                         "a roster list writes no growth record")
        self.assertEqual(self.db.execute("SELECT status FROM campus_record_imports WHERE id=%s", (str(import_id),)).fetchone()[0], "applied")
        self.assertEqual(self.db.execute("SELECT count(*) FROM campus_profile_changes WHERE person_id=%s", (self.person,)).fetchone()[0], 2,
                         "the old values are kept")
        self.db.rollback()


if __name__ == "__main__":
    unittest.main()
