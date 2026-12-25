"""The reading half of the student record intake: no database, no Agent.

Every case is a shape the formal instance met on 2026-12-17 (the 837-row award list with merged cells,
the two PDF name lists read as text) or a rule the owner set: a 学号 that matches nobody is listed
apart, a row without a result is not guessed, a term keeps the records' form.
"""
from datetime import date
from io import BytesIO
import os
import unittest
import unittest.mock

from fastapi import HTTPException
from openpyxl import Workbook

import campus.records as records

DAY = date(2026, 12, 17)


def book(rows, merges=()):
    sheet = Workbook().active
    sheet.title = "获奖名单"
    for row in rows:
        sheet.append(row)
    for span in merges:
        sheet.merge_cells(span)
    stream = BytesIO()
    sheet.parent.save(stream)
    return stream.getvalue()


def rows_of(raw, when=DAY, **options):
    return records.parse_workbook(raw, "资料.xlsx", when, **options)[1]


class ReadingSheets(unittest.TestCase):
    def refusal(self, raw, **options):
        with self.assertRaises(HTTPException) as refused:
            records.parse_workbook(raw, "x.xlsx", DAY, **options)
        return refused.exception.detail

    def test_merged_cells_are_filled_from_their_first_cell(self):
        raw = book([["学号", "姓名", "牵头部门", "奖项名称", "项目类别"],
                    ["2023000001", "张甲", "学生处", "涌金留学奖励基金", "奖学金"],
                    ["2023000002", "李乙", None, "学术科研与创新优秀奖学金", "奖学金"],
                    ["2099999999", "路人丁", None, "国家奖学金", "奖学金"]], merges=("C2:C4",))
        kind, rows, sheet, mapping = records.parse_workbook(raw, "附件1.xlsx", DAY)
        self.assertIsNone(mapping)   # known words: no Agent was needed
        self.assertEqual((kind, sheet), ("awards", "获奖名单"))
        self.assertEqual([(row["login"], row["item"], row["value"]) for row in rows],
                         [("2023000001", "涌金留学奖励基金", "获奖"), ("2023000002", "学术科研与创新优秀奖学金", "获奖"),
                          ("2099999999", "国家奖学金", "获奖")])
        # The third row has an empty cell of its own; the merged cell's first cell stands in for it.
        self.assertEqual([row["attrs"]["牵头部门"] for row in rows], ["学生处"] * 3)
        self.assertIn("牵头部门 学生处", rows[2]["evidence"])
        self.assertEqual((rows[0]["term"], rows[0]["locator"]), ("2026-1", "工作表第 2 行"))

    def test_each_kind_is_recognised_by_its_header(self):
        login, name = "2023000001", "张甲"
        cases = [
            ("grades", ["学号", "姓名", "课程名称", "成绩", "学分"], [login, name, "高数", "78", "3"], "高数", "78"),
            ("credits", ["学号", "姓名", "课程", "学分"], [login, name, "高数", "3"], "高数", "3"),
            ("hardship", ["学号", "姓名", "学年", "困难等级", "认定类别"], [login, name, "2026-1", "特别困难", "建档立卡"], "困难认定", "特别困难"),
            ("funding", ["学号", "姓名", "项目名称", "金额", "审核结果"], [login, name, "国家助学金", "3300", "已通过"], "国家助学金", "已通过"),
            ("disbursement", ["学号", "姓名", "发放项目", "实发金额", "发放日期"], [login, name, "国家助学金", "1650", "2026年10月20日"], "国家助学金 2026-10", "1650"),
            ("competitions", ["学号", "姓名", "竞赛名称", "获奖等级"], [login, name, "数学建模", "一等奖"], "数学建模", "一等奖"),
            ("practice", ["学号", "姓名", "实习单位", "岗位", "开始时间"], [login, name, "某公司", "实习生", "2026-07-01"], "某公司", "参加"),
            ("student_work", ["学号", "姓名", "职务", "组织"], [login, name, "班长", name + "班"], "班长", "任职"),
            ("research", ["学号", "姓名", "论文题目", "发表期刊"], [login, name, "一类课题研究", "某学报"], "一类课题研究", "成果"),
            ("discipline", ["学号", "姓名", "处分名称", "处分日期"], [login, name, "警告", "2026年10月20日"], "警告", "处分"),
        ]
        for kind, header, row, item, value in cases:
            rows = rows_of(book([header, row]))
            self.assertEqual((rows[0]["field"], rows[0]["item"]), (kind, item), kind)
            self.assertEqual(rows[0]["value"], value, kind)
        hardship = rows_of(book([["学号", "姓名", "学年", "困难等级"], [login, name, "2026-1", "特别困难"]]))[0]
        self.assertEqual((hardship["field"], hardship["term"]), ("hardship", "2026-1"))
        paid = rows_of(book([["学号", "姓名", "发放项目", "实发金额", "发放日期"],
                             [login, name, "国家助学金", "1650", "2026年10月20日"]]))[0]
        self.assertEqual((paid["term"], paid["attrs"]), ("2026-1", {"发放日期": "2026年10月20日"}))
        # An empty item cell below a named one carries the award of the row above (a merged cell).
        carried = rows_of(book([["学号", "姓名", "奖项名称"], [login, name, "国家奖学金"], [login, name, None]]))[1]
        self.assertEqual((carried["state"], carried["item"]), ("new", "国家奖学金"))
        self.assertIn("上一行合并的单元格", carried["evidence"])

    def test_contact_details_become_one_record_per_channel(self):
        rows = rows_of(book([["学号", "姓名", "手机", "邮箱"], ["2023000001", "张甲", "13800000001", "a@b.c"]]))
        self.assertEqual([(row["field"], row["item"], row["value"]) for row in rows],
                         [("contact", "phone", "13800000001"), ("contact", "email", "a@b.c")])

    def test_what_is_not_recognised_is_said_and_nothing_is_guessed(self):
        # A header that names two kinds equally asks for the kind; given it, the sheet is read.
        header = ["学号", "姓名", "项目名称", "经费"]
        raw = book([header, ["2023000001", "张甲", "课题A", "5000"]])
        # Neither kind's own word is in that header, so it is refused until the kind is named.
        with self.assertRaises(HTTPException) as refused:
            records.parse_workbook(raw, "x.xlsx", DAY)
        self.assertIn("没有可识别", refused.exception.detail)
        self.assertEqual(records.parse_workbook(raw, "x.xlsx", DAY, kind="research")[0], "research")
        # A list published without 学号 is read all the same and matched by 姓名 when it is staged.
        kind, rows, _, _ = records.parse_workbook(book([["姓名", "课程", "成绩", "学院"], ["张甲", "高数", "78", "信息学院"]]), "x.xlsx", DAY)
        self.assertEqual((kind, rows[0]["login"], rows[0]["name"], rows[0]["scope"]), ("grades", "", "张甲", {"学院": "信息学院"}))
        # Without 学号 or 姓名 there is nothing to match a student by.
        with self.assertRaises(HTTPException) as refused:
            records.parse_workbook(book([["课程", "成绩"], ["高数", "78"]]), "x.xlsx", DAY)
        self.assertIn("学号", refused.exception.detail)
        # A masked name stands for one character each; an unmasked name only matches itself.
        self.assertEqual(records.name_pattern("张*三"), "^张.三$")
        self.assertEqual(records.name_pattern("欧阳＊＊"), "^欧阳..$")
        self.assertEqual(records.name_pattern("李乙"), "^李乙$")
        self.assertEqual(records.name_pattern("*"), "")
        # A row without a result stays invalid; the mark is not made up.
        rows = rows_of(book([["学号", "姓名", "课程名称", "成绩"], ["2023000001", "张甲", "高数", None]]))
        self.assertEqual((rows[0]["state"], rows[0]["value"]), ("invalid", ""))
        # A 学号 that is not a 学号 (a name typed in that column) is listed as unrecognised, not matched.
        rows = rows_of(book([["学号", "姓名", "奖项名称"], ["张甲", "张甲", "国家奖学金"]]))
        self.assertEqual((rows[0]["state"], rows[0]["field"]), ("invalid", "awards"))
        self.assertIn("学号", rows[0]["message"])

    def test_a_named_sheet_and_kind(self):
        book_ = Workbook()
        book_.active.title = "说明"
        book_.active.append(["这份表说明了一些事情"])
        grades = book_.create_sheet("成绩")
        for row in (["学号", "姓名", "课程名称", "成绩"], ["2023000001", "张甲", "高数", "90"]):
            grades.append(row)
        stream = BytesIO()
        book_.save(stream)
        kind, rows, title, _ = records.parse_workbook(stream.getvalue(), "x.xlsx", DAY, sheet="成绩")
        self.assertEqual((kind, title, rows[0]["value"]), ("grades", "成绩", "90"))
        with self.assertRaises(HTTPException):
            records.parse_workbook(stream.getvalue(), "x.xlsx", DAY, kind="awards")


class ReadingDocuments(unittest.TestCase):
    SINGLE = """第 1 页
2025-2026学年本科生单项奖学金获奖学生名单
序号 学号 姓名 学院 专业 获奖名称 是否发放奖学金
2187 2024312189 马司洋 文化与传媒学院 视觉传达设计 学业优秀奖学金 不发放奖学金
第 106 页
第 6 页
序号 学号 姓名 学院 专业 获奖名称 是否发放奖学金
2296 2023312349 马艺萌 信息学院 信息安全 学术科研与创新优秀奖学金 不发放奖学金
附件：下载此 PDF 文件"""
    LEVEL = """2025-2026学年本科生全面发展奖学金获奖学生名单
序号 学号 姓名 学院 专业 获奖名称 奖学金等级
1338 2023312349 马艺萌 信息学院 信息安全 全面发展奖学金 一等奖学金
1339 2023312350 林源卿 信息学院 信息安全 全面发展奖学金 二等奖学金"""

    def test_a_name_list_in_text_becomes_one_award_per_line(self):
        kind, rows = records.table_rows(self.SINGLE, DAY)
        self.assertEqual(kind, "awards")
        self.assertEqual([(row["login"], row["name"], row["item"], row["term"]) for row in rows],
                         [("2024312189", "马司洋", "学业优秀奖学金", "2025-1"), ("2023312349", "马艺萌", "学术科研与创新优秀奖学金", "2025-1")])
        self.assertEqual(rows[1]["attrs"], {"学院": "信息学院", "专业": "信息安全", "是否发放奖学金": "不发放奖学金"})
        self.assertEqual(rows[1]["evidence"], "序号 2296 | 学号 2023312349 | 姓名 马艺萌 | 学院 信息学院 | 专业 信息安全 | 获奖名称 学术科研与创新优秀奖学金 | 是否发放奖学金 不发放奖学金")

    def test_the_level_column_is_the_result_and_a_misaligned_line_is_kept_as_invalid(self):
        body = self.LEVEL + "\n1400 2023312399 周同学 信息学院 信息安全 全面发展奖学金"
        kind, rows = records.table_rows(body, DAY)
        self.assertEqual([(row["item"], row["value"]) for row in rows[:2]],
                         [("全面发展奖学金", "一等奖学金"), ("全面发展奖学金", "二等奖学金")])
        self.assertEqual((rows[2]["login"], rows[2]["state"]), ("2023312399", "invalid"))
        self.assertIn("列与表头对不上", rows[2]["message"])

    def test_text_without_a_student_table_is_not_read(self):
        for body in ("各学院：\n请于12月20日前提交材料。", "姓名 课程 成绩\n张甲 高数 90\n李乙 高数 88", ""):
            self.assertEqual(records.table_rows(body, DAY), (None, []))


class OtherShapesOfTheSameTable(unittest.TestCase):
    """「换一种数据就失效」: the same table as another office saves it."""

    def stage(self, filename, raw, when=DAY, **options):
        return records.parse_workbook(raw, filename, when, **options)

    def test_csv_saved_as_gbk_with_semicolons(self):
        raw = "学号;姓名;奖项名称;获奖等级\r\n2023000001;张甲;国家奖学金;一等\r\n2023000002;李乙;国家奖学金;二等\r\n".encode("gbk")
        kind, rows, _, _ = self.stage("获奖.csv", raw)
        self.assertEqual((kind, [(row["login"], row["value"]) for row in rows]),
                         ("awards", [("2023000001", "一等"), ("2023000002", "二等")]))
        # A header that names the level makes it the result; the level is still kept as an attribute.
        self.assertEqual([row["attrs"]["等级"] for row in rows], ["一等", "二等"])
        tabs = "学号\t姓名\t课程名称\t成绩\n2023000001\t张甲\t高数\t90\n".encode("utf-8-sig")
        self.assertEqual(self.stage("x.csv", tabs)[1][0]["value"], "90")

    def test_repeated_headers_and_totals_are_not_student_records(self):
        rows = rows_of(book([["学号", "姓名", "奖项名称"], ["2023000001", "张甲", "国家奖学金"],
                            ["学号", "姓名", "奖项名称"], ["合计", "", "2 人"], ["２０２３０００００２", "李　乙", "国家奖学金"]]))
        self.assertEqual([(row["state"], row.get("message", "")) for row in rows][0], ("new", ""))
        self.assertEqual(len(rows), 3)   # the repeated header is skipped; the totals row is listed
        self.assertIn("合计", rows[1]["message"])
        self.assertEqual((rows[2]["login"], rows[2]["state"]), ("2023000002", "new"))   # full-width digits, a space in the name

    def test_numbers_that_spreadsheets_show_otherwise(self):
        sheet = Workbook().active
        for row in (["学号", "姓名", "发放项目", "实发金额", "发放日期"], ["2.0233E+09", "张甲", "国家助学金", 1650, 46296.0],
                    [2023000002, "李乙", "国家助学金", 800.5, "2026年10月20日"]):
            sheet.append(row)
        stream = BytesIO()
        sheet.parent.save(stream)
        rows = rows_of(stream.getvalue())
        self.assertEqual([row["login"] for row in rows], ["2023300000", "2023000002"])
        self.assertEqual([row["value"] for row in rows], ["1650", "800.5"])
        self.assertEqual([row["attrs"]["发放日期"] for row in rows], ["2026-10-01", "2026年10月20日"])

    def test_when_known_words_fail_the_information_agent_names_kind_and_columns(self):
        # A wording nobody listed before; only the header names reach the Agent, never a row.
        header = ["学生编号", "学生姓名", "奖励名目", "评定情况"]
        asked = []

        def agent(headers):
            asked.append(list(headers))
            return "awards", {"login": "学生编号", "name": "学生姓名", "item": "奖励名目", "value": "评定情况"}
        kind, rows, _, mapping = records.parse_workbook(book([header, ["2023000001", "张甲", "国家奖学金", "一等"]]),
                                                       "x.xlsx", DAY, agent=agent)
        self.assertEqual(asked, [header])
        self.assertEqual((kind, rows[0]["item"], rows[0]["value"]), ("awards", "国家奖学金", "一等"))
        self.assertEqual(mapping, {"login": "学生编号", "name": "学生姓名", "item": "奖励名目", "value": "评定情况"})
        # A kind that cannot be filed is refused; a header the Agent names that is not on the sheet is
        # dropped, and the known words still find the 学号 column.
        bad = book([header, ["2023000001", "张甲", "国家奖学金", "一等"]])
        with self.assertRaises(HTTPException) as refused:
            records.parse_workbook(bad, "x.xlsx", DAY, agent=lambda headers: ("unknown", {"login": "学生编号"}))
        self.assertIn("没能识别", refused.exception.detail)
        with self.assertRaises(HTTPException) as refused:
            records.parse_workbook(bad, "x.xlsx", DAY)
        self.assertIn("没有可识别", refused.exception.detail)
        kind, rows, _, mapping = records.parse_workbook(
            bad, "x.xlsx", DAY, agent=lambda headers: ("awards", {"login": "不存在的表头", "item": "奖励名目"}))
        self.assertEqual((kind, rows[0]["item"], mapping), ("awards", "国家奖学金", {"item": "奖励名目"}))

    def test_words_learned_from_the_agent_are_used_next_time(self):
        header = ["学号", "姓名", "奖励名目"]
        extra = {"awards": {"item": ["奖励名目"], "attrs": {}}}
        kind, rows, _, mapping = records.parse_workbook(book([header, ["2023000001", "张甲", "国家奖学金"]]), "x.xlsx", DAY,
                                                       extra=extra)
        self.assertEqual((kind, rows[0]["item"], mapping), ("awards", "国家奖学金", None))

    def test_a_file_that_is_not_a_table_says_so(self):
        for name in ("名单.xls", "名单.pdf", "名单"):
            with self.assertRaises(HTTPException) as refused:
                records.parse_workbook(b"not a spreadsheet", name, DAY)
            # An Excel 97-2003 workbook has been read since 2026-12-19; bytes that are no workbook are said so.
            self.assertIn("无法读取旧版 Excel" if name.endswith("xls") else "只支持", refused.exception.detail)
        with self.assertRaises(HTTPException):
            records.parse_workbook(b"", "x.xlsx", DAY)

    def test_every_sheet_that_reads_becomes_its_own_list(self):
        """One workbook may hold a sheet of awards and a sheet of grades behind a cover sheet: each sheet
        that reads is a list of its own, and the one that does not is named with the reason."""
        volume = Workbook()
        volume.active.title = "个人信息"
        for row in (["姓名", "性别", "民族"], ["张甲", "男", "汉族"]):
            volume.active.append(row)
        for title, rows in (("获奖名单", [["学号", "姓名", "奖项名称"], ["2023000001", "张甲", "国家奖学金"]]),
                            ("成绩", [["学号", "姓名", "课程名称", "成绩"], ["2023000001", "张甲", "高数", "90"]])):
            sheet = volume.create_sheet(title)
            for row in rows:
                sheet.append(row)
        stream = BytesIO()
        volume.save(stream)
        raw = stream.getvalue()
        unread = []
        self.assertEqual([(kind, title) for kind, _, title, _, _u in records.read_sheets(raw, "个人信息.xlsx", DAY, unread=unread)],
                         [("awards", "获奖名单"), ("grades", "成绩")])
        self.assertEqual(len(unread), 1)
        self.assertIn("「个人信息」", unread[0])
        self.assertIn("记录列", unread[0])
        # Asked for one kind or one sheet, the others are left alone; nothing that reads is a 422 that names every sheet.
        self.assertEqual(records.parse_workbook(raw, "个人信息.xlsx", DAY)[2], "获奖名单")
        self.assertEqual(records.parse_workbook(raw, "个人信息.xlsx", DAY, sheet="成绩")[0], "grades")
        self.assertEqual(records.parse_workbook(raw, "个人信息.xlsx", DAY, kind="grades")[0], "grades")
        with self.assertRaises(HTTPException) as refused:
            records.parse_workbook(raw, "个人信息.xlsx", DAY, kind="awards", sheet="成绩")
        self.assertIn("与指定的获奖不符", refused.exception.detail)

    def test_more_synonyms_can_be_configured(self):
        header = ["学号", "姓名", "奖励项目", "授予层次"]
        with unittest.mock.patch.dict(os.environ, {"SSAP_RECORD_HEADERS": '{"awards": {"item": ["奖励项目"], "attrs": {"级别": ["授予层次"]}}}'}):
            import importlib
            fresh = importlib.reload(records)
            try:
                kind, rows, _, _ = fresh.parse_workbook(book([header, ["2023000001", "张甲", "国家奖学金", "国家级"]]), "x.xlsx", DAY)
            finally:
                importlib.reload(records)
        self.assertEqual((kind, rows[0]["item"], rows[0]["attrs"]), ("awards", "国家奖学金", {"级别": "国家级"}))


class Terms(unittest.TestCase):
    def test_terms_keep_the_form_the_records_use(self):
        for value, want in [("2025-2026学年", "2025-1"), ("2025-2026-2", "2025-2"), ("2025-2026学年第二学期", "2025-2"),
                            ("2025-1", "2025-1"), ("2025年9月", "2025-1"), ("2026年3月", "2025-2"), ("2026春", "2025-2"),
                            ("2025秋", "2025-1"), ("第二学期", "2026-2"), ("2026年", "2026-1"), ("", "2026-1"), ("本学年", "2026-1")]:
            self.assertEqual(records.term_of(value, "2026-1"), want, value)


class PipeTables(unittest.TestCase):
    def test_a_pipe_table_is_read_like_a_sheet(self):
        lines = ["| 学号 | 姓名 | 获奖名称 | 获奖等级 |", "| 2023000001 | 张甲 | 国家奖学金 | 一等奖 |"]
        kind, rows, mapping = records.spread_table(lines, DAY)
        self.assertIsNone(mapping)
        self.assertEqual((kind, rows[0]["login"], rows[0]["item"], rows[0]["value"], rows[0]["term"]),
                         ("awards", "2023000001", "国家奖学金", "一等奖", "2026-1"))
        self.assertEqual(rows[0]["attrs"], {"等级": "一等奖"})
        self.assertEqual(rows[0]["locator"], "正文第 2 行")


class QuestionRouting(unittest.TestCase):
    def test_explicit_record_permissions(self):
        import campus.profiles as profiles
        student, teacher = {"role": "student"}, {"role": "teacher"}
        self.assertIsNone(profiles.query_plan(student, {"record_mode": "none", "fields": ["competitions"]}))
        for mode in ("personal", "list", "full", "portrait", "chart"):
            with self.assertRaises(HTTPException) as denied:
                profiles.query_plan(student, {"record_mode": mode, "target": {"kind": "name", "name": "张三"},
                                              "fields": ["grades"]})
            self.assertEqual(denied.exception.status_code, 403)
        self.assertEqual(profiles.query_plan(teacher, {"record_mode": "list", "target": {"kind": "none"},
                                                       "fields": ["awards"]})["kind"], "list")
        with self.assertRaises(HTTPException):
            profiles.query_plan(student, {"record_mode": "personal", "target": {"kind": "self"}, "fields": []})

    @unittest.skipUnless(os.getenv("DIFY_QUESTION_ROUTER_KEY") and os.getenv("DIFY_CHAT_BASE_URL"), "需要真实 Dify 分流服务")
    def test_live_question_routing(self):
        import campus.profiles as profiles
        for text in ("最近有什么可以报名的比赛吗", "我可以参加哪些竞赛", "最近有哪些实习招聘",
                     "学生活动申请教室", "我需要多少学分才能毕业", "成长档案怎么写", "张三如何申请奖学金"):
            route = profiles.semantic_plan(text, "student")
            self.assertTrue(route["library"], text)
            self.assertFalse(route["clarification"] or route["college_query"] or route["statistics"], text)
            self.assertIsNone(profiles.query_plan({"role": "student"}, route), text)
        for text, role, field in (("我参加过哪些比赛", "student", "competitions"),
                                  ("我有没有获得奖学金", "student", "awards"),
                                  ("马艺萌有没有获得奖学金", "teacher", "awards"),
                                  ("学号 2023312349 的获奖记录", "teacher", "awards")):
            route = profiles.semantic_plan(text, role)
            self.assertIn(field, profiles.query_plan({"role": role}, route)["fields"], text)
        for text in ("本学院有哪些同学得了奖学金", "本学院有哪些同学获得全面发展奖学金"):
            route = profiles.semantic_plan(text, "teacher")
            self.assertTrue(route["college_query"] or route["record_mode"] == "list", text)
        for text in ("对比 2026-05 和 2026-06 的奖学金金额", "已通过的奖学金金额有多少？", "2026-05 的名册学生人数"):
            route = profiles.semantic_plan(text, "teacher")
            self.assertTrue(route["statistics"] or route["college_query"], text)
            self.assertEqual(route["record_mode"], "none")
        with self.assertRaises(HTTPException):
            profiles.query_plan({"role": "student"}, profiles.semantic_plan("张三有没有获得奖学金", "student"))


if __name__ == "__main__":
    unittest.main()
