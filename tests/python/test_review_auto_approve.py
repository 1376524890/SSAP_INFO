"""Pages the information Agent judged worth filing are approved without a reviewer, from a point
the libraries can be returned to; and school operations are work information, not student affairs."""
import os
import unittest
from uuid import uuid4
from unittest.mock import patch

from psycopg.types.json import Jsonb

import campus_checkpoints
import campus_operations as operations
import campus_material_review as review
import campus_version_payload as payload
from campus_version_governance import comparison, ticket_decision
from campus_store import today
from identity import connect

PROCUREMENT = "中央财经大学学院南路校区管网改造工程-1-3号楼地沟暖管更换项目监理服务 自行采购需求及结果公示"


# A random address with no digits in it: a run of eleven digits inside an address is what the
# platform's 个人手机号码 rule looks for, and a hex string produces one every few hundred pages.
LETTERS = str.maketrans("0123456789", "ghjklmnpqr")


def path():
    return uuid4().hex.translate(LETTERS)


def body(title, issued="未标明", extra=""):
    return f"# {title}\n原文链接：https://example.edu/{path()}.htm\n发文日期：{issued}\n\n{extra or title}正文。"


def filed(title, **overrides):
    """What the information Agent returned for a page with this title."""
    return {"extraction_ok": True, "title": title, "category": "学工数据", "audience": "all", "effective_on": "",
            "summary": "学" * 30, "search_summary": "检" * 80, "keywords": ["关键词%d" % i for i in range(6)],
            "relevance": "core"} | overrides


def placed(title, result, *, failure=""):
    decision = ticket_decision(comparison({"document": "web-page", "document_text": body(title), "version": "web-1"},
                                          {"today": "2026-12-15", "source": {}, "lineage": [], "candidates": []}), "2026-12-15")
    return payload.ticket_payload({"document_text": body(title)}, decision, result, "run-1", failure=failure)


class WorkInformation(unittest.TestCase):
    def test_the_pages_the_owner_named_are_work_information(self):
        for title in (PROCUREMENT, "中央财经大学 校医院DR机房设计深化服务项目自行采购需求及结果公示",
                      "中央财经大学学院南路校区子衿食场废弃油脂收集运输服务项目自采项目公告",
                      "中央财经大学云盘扩容及运维服务项目结果公示表",
                      "中央财经大学引入社会餐饮企业承办食堂项目遴选结果公告",
                      "中央财经大学2026年度人才招聘拟录用人选公示（第十三批）", "关于报送学校事业编制外用工情况的通知",
                      "中央财经大学学院南路校区电梯配件维修采购项目自行采购需求及结果公示"):
            self.assertTrue(payload.work_information(title), title)

    def test_student_pages_are_not_mistaken_for_it(self):
        for title in ("关于遴选2026年大学生创新创业训练计划项目的通知",
                      "关于2026年上半年全国大学外语四、六级口语考试及笔试期间部分楼宇实行封闭管理的通告",
                      "中财MBA卓越讲坛第72讲—“科技前沿”系列", "信息学院2027届硕士研究生学位论文开题答辩公告",
                      "关于第十五届“挑战杯”中国大学生创业计划竞赛拟推荐参赛项目的公示",
                      # A job ad is employment information whoever the hiring department is.
                      "中央财经大学采购与招标管理中心行政管理岗招聘启事（非事业编制）",
                      "中央财经大学2026年度第一批博士后研究人员招收简章"):
            self.assertFalse(payload.work_information(title), title)

    def test_operations_are_teacher_material_whatever_the_agent_called_them(self):
        page = placed(PROCUREMENT, filed(PROCUREMENT))
        self.assertEqual((page["category"], page["audience"], page["relevance"]), ("工作资料", "teacher", "core"))
        self.assertIn(payload.WORK_INFORMATION, page["quality_flags"])
        self.assertNotIn("未能判断是否值得收录，请教师核对", page["quality_flags"])
        # A page the Agent could not place, and one it called unrelated, are worth teachers' queries.
        self.assertEqual(placed(PROCUREMENT, filed(PROCUREMENT, relevance="related"))["relevance"], "core")
        self.assertEqual(placed(PROCUREMENT, filed(PROCUREMENT, category="", relevance="off_topic"))["category"], "工作资料")

    def test_an_interrupted_run_leaves_the_page_unjudged(self):
        page = placed(PROCUREMENT, {}, failure="信息 Agent 整理中断，请核对并补充资料字段")
        self.assertEqual((page["category"], page["audience"], page["relevance"]), ("工作资料", "teacher", ""))
        page = placed("关于组织期末考试的通知", filed("关于组织期末考试的通知"))
        self.assertEqual((page["category"], page["audience"]), ("学工数据", "all"))
        self.assertNotIn(payload.WORK_INFORMATION, page["quality_flags"])


class Library:
    """Stands in for the Dify libraries: answers what was removed from them."""

    def __init__(self):
        self.removed = []

    def find_documents(self, name, *, dataset=None):
        return []

    def remove_document(self, document, *, dataset=None):
        self.removed.append(document)


class OneSource(unittest.TestCase):
    """A teacher who may review one department, and a registered site filed under it."""

    def setUp(self):
        self.db = connect()
        self.department = uuid4().hex
        self.source = "site" + uuid4().hex[:20]
        self.teacher = self.db.execute("""
            INSERT INTO accounts(login, role, salt, digest) VALUES (%s,'teacher','salt','digest') RETURNING id
        """, (uuid4().hex,)).fetchone()[0]
        self.db.execute("INSERT INTO material_review_grants VALUES (%s,%s,'')", (self.teacher, self.department))
        operations.register(self.db, operations.Source(
            key=self.source, name="学校主站", kind="官方数据", owner="中央财经大学",
            homepage="https://example.edu/", department=self.department, cadence="按需更新"))

    def tearDown(self):
        self.db.rollback()
        self.db.execute("""
            DELETE FROM campus_dify_index WHERE version_id IN (
                SELECT v.id FROM campus_versions v JOIN campus_documents d ON d.key=v.document WHERE d.source=%s)
        """, (self.source,))
        self.db.execute("DELETE FROM knowledge_checkpoints WHERE created_by=%s", (self.teacher,))
        self.db.execute("DELETE FROM material_review_tickets WHERE source_id=%s", (self.source,))
        self.db.execute("DELETE FROM campus_versions WHERE document LIKE %s", (self.source + "%",))
        self.db.execute("DELETE FROM campus_documents WHERE source=%s", (self.source,))
        self.db.execute("DELETE FROM campus_sources WHERE key=%s", (self.source,))
        self.db.execute("DELETE FROM material_review_grants WHERE account_id=%s", (self.teacher,))
        self.db.execute("DELETE FROM accounts WHERE id=%s", (self.teacher,))
        self.db.commit()
        self.db.close()

    def ticket(self, name, title, relevance="core", *, category="新闻", issued="未标明", expires="", synthetic=False,
               version="v1"):
        address = path()
        intake = dict(source_id=self.source, document=name, version=version, is_synthetic=synthetic,
                      document_text=body(title, issued).replace("example.edu/", "example.edu/" + address),
                      source_url=f"https://example.edu/{address}.htm")
        evidence = comparison(intake, {"today": "2026-12-15", "source": {}, "lineage": [], "candidates": []})
        result = filed(title, category=category, expires_on=expires, relevance=relevance)
        item = review.Submission.model_validate(payload.ticket_payload(
            intake, ticket_decision(evidence, "2026-12-15"), result, f"{name}-run"))
        return int(review.submit(self.db, item, {self.department})["ticket_id"])

    def published(self, document, title, extra):
        operations.stage(self.db, operations.Material(
            document=document, source=self.source, version="v1", title=title, category="新闻",
            keywords=["关键词"], publisher="学校", audience="在校师生", department=self.department,
            audience_roles=["student", "teacher"], body=body(title, extra=extra), effective_on=today(), original_url=None))
        self.assertTrue(operations.activate_version(
            self.db, document, self.db.execute("SELECT id FROM campus_versions WHERE document=%s AND version='v1'",
                                               (document,)).fetchone()[0]))

    def stored(self, ticket_id):
        return self.db.execute("""
            SELECT status, auto_approved, version_id, reviewer_note, quality_flags, revision FROM material_review_tickets
            WHERE id=%s
        """, (ticket_id,)).fetchone()


@unittest.skipUnless(os.getenv("DATABASE_URL"), "需要 PostgreSQL 运行自动通过测试")
class AutomaticApproval(OneSource):
    def test_a_page_filed_for_the_first_time_is_approved_as_its_teacher_would_have(self):
        ticket_id = self.ticket(self.source + "-notice", "关于2026年春季学期选课安排的通知")
        self.assertIs(review.approve_automatically(self.db, ticket_id, self.teacher, None), True)
        status, automatic, version_id, note, _, revision = self.stored(ticket_id)
        self.assertEqual((status, automatic, revision), ("approved", True, 2))
        self.assertEqual(note, review.AUTO_NOTE)
        self.assertEqual(self.db.execute("SELECT state FROM campus_versions WHERE id=%s", (version_id,)).fetchone()[0],
                         "pending")
        self.assertEqual(self.db.execute("""
            SELECT operator FROM campus_audit WHERE action='material-review-approved' AND target=%s
        """, (str(ticket_id),)).fetchone()[0], str(self.teacher))
        self.assertIsNone(review.approve_automatically(self.db, ticket_id, self.teacher, None))
        self.assertEqual(review.list_tickets(self.db, self.teacher, "pending", 30, None)["items"], [])

    def test_an_incomplete_extraction_is_approved_with_the_fields_as_filed(self):
        ticket_id = self.ticket(self.source + "-lecture", "中财MBA卓越讲坛第72讲", category="")
        self.db.execute("""
            UPDATE material_review_tickets SET extraction_ok=false,
                quality_flags=quality_flags||ARRAY['类别未能识别，暂按适用对象归入学工数据，请核对类别'] WHERE id=%s
        """, (ticket_id,))
        self.db.commit()
        self.assertIs(review.approve_automatically(self.db, ticket_id, self.teacher, None), True)
        stored = self.db.execute("""
            SELECT category, audience, audience_roles FROM campus_versions v
            JOIN material_review_tickets t ON t.version_id=v.id WHERE t.id=%s
        """, (ticket_id,)).fetchone()
        self.assertEqual(stored, ("学工数据", "在校师生", ["student", "teacher"]))

    def test_what_needs_a_person_stays_in_the_queue_and_says_why(self):
        untouched = []
        # No suggestion, so nothing to explain and nothing flagged.
        for relevance in ("related", "off_topic", ""):
            ticket_id = self.ticket(self.source + "-" + (relevance or "none"), "关于期中教学检查安排的通知", relevance)
            self.assertIsNone(review.approve_automatically(self.db, ticket_id, self.teacher, None))
            untouched.append(ticket_id)
        reasons = {}
        reasons["测试资料"] = self.ticket(self.source + "-sample", "示例资料", synthetic=True)
        reasons["信息 Agent 未给出摘要"] = self.ticket(self.source + "-bare", "关于办理成绩单的通知")
        self.db.execute("UPDATE material_review_tickets SET summary='' WHERE id=%s", (reasons["信息 Agent 未给出摘要"],))
        reasons["信息 Agent 运行未完整结束"] = self.ticket(self.source + "-limit", "关于办理成绩单的通知")
        self.db.execute("UPDATE material_review_tickets SET runtime_metrics='{\"limit_reached\": true}' WHERE id=%s",
                        (reasons["信息 Agent 运行未完整结束"],))
        # A revision replaces a version people approved.
        self.published(self.source + "-guide", "成绩单办理指引", "甲" * 300)
        reasons["资料已有版本，需人工确认版本关系"] = self.ticket(
            self.source + "-guide", "成绩单办理指引（修订）", version="v2")
        # A look-alike may be the same article under another column.
        self.published(self.source + "-first", "关于举办校园歌手大赛的通知", "乙" * 300)
        reasons["已有标题相同的资料，可能是其他栏目的同一稿件"] = self.ticket(
            self.source + "-again", "关于举办校园歌手大赛的通知", issued="2026-12-03")
        reasons["与其他资料的正文高度相似，可能是重复"] = self.ticket(
            self.source + "-alike", "关于办理成绩单的通知", issued="2026-12-03")
        self.db.execute("UPDATE material_review_tickets SET quality_flags=quality_flags||ARRAY[%s] WHERE id=%s",
                        (review.SUSPECTED, reasons["与其他资料的正文高度相似，可能是重复"]))
        # An expired notice cannot be approved at all.
        reasons["资料失效日期无效"] = self.ticket(self.source + "-old", "关于2025年寒假宿舍调整的通知",
                                               issued="2025-01-05", expires="2025-01-10")
        for reason, ticket_id in reasons.items():
            self.assertEqual(review.approve_automatically(self.db, ticket_id, self.teacher, None), reason)
            status, automatic, version_id, _, flags, revision = self.stored(ticket_id)
            self.assertEqual((status, automatic, version_id, revision), ("pending", False, None, 1), reason)
            self.assertIn(review.HELD + reason, flags)
        for ticket_id in untouched:
            status, automatic, version_id, _, flags, revision = self.stored(ticket_id)
            self.assertEqual((status, automatic, version_id, revision), ("pending", False, None, 1))
            self.assertFalse(any(text.startswith(review.HELD) for text in flags))

    def test_the_switch_and_a_teachers_own_submission_leave_the_ticket_alone(self):
        ticket_id = self.ticket(self.source + "-notice", "关于2026年春季学期选课安排的通知")
        before = self.stored(ticket_id)
        self.assertIsNone(review.approve_automatically(self.db, ticket_id, self.teacher, None, collected=False))
        with patch.dict(os.environ, {"SSAP_REVIEW_AUTO_APPROVE": "off"}):
            self.assertIsNone(review.approve_automatically(self.db, ticket_id, self.teacher, None))
        self.assertEqual(self.stored(ticket_id), before)
        # A trial reports and keeps nothing.
        with patch.dict(os.environ, {"SSAP_REVIEW_AUTO_APPROVE": "core"}):
            self.assertIs(review.approve_automatically(self.db, ticket_id, self.teacher, None, dry=True), True)
        self.assertEqual(self.stored(ticket_id), before)
        self.assertIs(review.approve_automatically(self.db, ticket_id, self.teacher, None), True)

    def test_suggested_tickets_come_with_whoever_filed_them(self):
        ticket_id = self.ticket(self.source + "-notice", "关于2026年春季学期选课安排的通知")
        self.ticket(self.source + "-other", "关于期末考试安排的通知", "related")
        self.assertEqual(review.suggested(self.db, self.source), [(ticket_id, None)])
        self.db.execute("INSERT INTO campus_audit(action, target, operator) VALUES ('material-submit', %s, %s)",
                        (self.source + "-notice:v1", str(self.teacher)))
        self.assertIn((ticket_id, self.teacher), review.suggested(self.db))
        self.assertEqual([item[0] for item in review.suggested(self.db, "another-source")], [])


@unittest.skipUnless(os.getenv("DATABASE_URL"), "需要 PostgreSQL 运行重新归类与回滚点测试")
class ReclassificationAndCheckpoints(OneSource):
    def filed_before_the_rule(self, name, title, relevance="core", flags=()):
        """A ticket as the platform filed it before school operations were work information."""
        ticket_id = self.ticket(name, "关于办理成绩单的通知")
        material = self.db.execute("SELECT material FROM material_review_tickets WHERE id=%s", (ticket_id,)).fetchone()[0]
        material.update(title=title, category="学工数据", audience="在校师生", audience_roles=["student", "teacher"])
        outdated = ["类别未能识别，暂按适用对象归入学工数据，请核对类别", "未能判断是否值得收录，请教师核对"]
        self.db.execute("""
            UPDATE material_review_tickets SET material=%s, relevance=%s, quality_flags=quality_flags||%s WHERE id=%s
        """, (Jsonb(material), relevance, list(flags) + outdated, ticket_id))
        return ticket_id

    def test_pending_operations_are_moved_to_teacher_material(self):
        procurement = self.filed_before_the_rule(self.source + "-buy", PROCUREMENT)
        unrelated = self.filed_before_the_rule(self.source + "-buy-2", "中央财经大学会议室设备采购项目结果公示表", "off_topic")
        interrupted = self.filed_before_the_rule(self.source + "-buy-3", "中央财经大学硒鼓采购项目结果公示表", "",
                                                 ("信息 Agent 整理中断，请核对并补充资料字段",))
        student = self.ticket(self.source + "-exam", "关于2026年全国硕士研究生招生考试期间教学楼实行封闭管理的通知")
        self.assertEqual(sorted(item["id"] for item in review.reclassify_pending(self.db)),
                         sorted((procurement, unrelated, interrupted)))
        self.assertEqual(self.db.execute("SELECT material->>'category' FROM material_review_tickets WHERE id=%s",
                                         (procurement,)).fetchone()[0], "学工数据")
        review.reclassify_pending(self.db, apply=True)
        for ticket_id, relevance in ((procurement, "core"), (unrelated, "core"), (interrupted, "")):
            status, material, stored, flags, revision = self.db.execute("""
                SELECT status, material, relevance, quality_flags, revision FROM material_review_tickets WHERE id=%s
            """, (ticket_id,)).fetchone()
            self.assertEqual((status, stored, revision), ("pending", relevance, 2))
            self.assertEqual((material["category"], material["audience_roles"]), ("工作资料", ["teacher"]))
            operations.Material.model_validate(material)
            self.assertIn(review.RECLASSIFIED, flags)
            self.assertFalse(any(text.startswith("类别未能识别") or "未能判断是否值得收录" in text for text in flags))
        # A student notice is not touched, and nothing is left to move.
        self.assertEqual(self.db.execute("SELECT material->>'category', revision FROM material_review_tickets WHERE id=%s",
                                         (student,)).fetchone(), ("新闻", 1))
        self.assertEqual(review.reclassify_pending(self.db), [])

    def indexed(self, ticket_id):
        version_id, = self.db.execute("SELECT version_id FROM material_review_tickets WHERE id=%s", (ticket_id,)).fetchone()
        document = uuid4()
        self.db.execute("INSERT INTO campus_dify_index(dataset_id, version_id, document_id, ready) VALUES (%s,%s,%s,true)",
                        (uuid4(), version_id, document))
        return version_id, document

    def test_restoring_a_checkpoint_undoes_exactly_the_automatic_approvals(self):
        library = Library()
        before = self.ticket(self.source + "-before", "关于2026年春季学期选课安排的通知")
        self.assertIs(review.approve_automatically(self.db, before, self.teacher, None), True)
        kept_version, kept_document = self.indexed(before)
        checkpoint = campus_checkpoints.create(self.db, self.teacher, "自动通过前", "https://example.edu/")
        self.db.commit()
        held = campus_checkpoints.get(self.db, checkpoint)
        self.assertIn(str(kept_version), held[4])
        first = self.ticket(self.source + "-first", "关于举办校园歌手大赛的通知")
        second = self.ticket(self.source + "-second", "关于办理成绩单的通知")
        by_hand = self.ticket(self.source + "-hand", "关于期末考试安排的通知", "related")
        for ticket_id in (first, second):
            self.assertIs(review.approve_automatically(self.db, ticket_id, self.teacher, None), True)
            self.indexed(ticket_id)
        review.decide(self.db, self.teacher, by_hand, review.Decision(
            expected_revision=1, decision="approved", reviewer_note="已核对"), None)
        self.indexed(by_hand)
        self.assertEqual(campus_checkpoints.compare(self.db, held)["added"],
                         {("学校主站", "新闻", True): 2, ("学校主站", "新闻", False): 1})

        _, outcomes = campus_checkpoints.restore(self.db, library, checkpoint, "operator")
        self.db.commit()
        self.assertEqual(sorted(outcome["id"] for outcome in outcomes if outcome["undone"]), sorted((first, second)))
        for ticket_id, name in ((first, "first"), (second, "second")):
            status, automatic, version_id, flags = self.db.execute("""
                SELECT status, auto_approved, version_id, quality_flags FROM material_review_tickets WHERE id=%s
            """, (ticket_id,)).fetchone()
            self.assertEqual((status, automatic, version_id), ("pending", False, None))
            self.assertTrue(any(text.startswith("已回滚到知识库检查点") for text in flags))
            self.assertFalse(self.db.execute("SELECT 1 FROM campus_versions WHERE document=%s",
                                             (self.source + "-" + name,)).fetchone())
            self.assertEqual(self.db.execute(
                "SELECT count(*) FROM campus_audit WHERE action='material-review-rollback' AND target=%s",
                (str(ticket_id),)).fetchone()[0], 1)
        # The libraries are back to the checkpoint: what it held is intact, the rest is gone from Dify.
        self.assertEqual(len(library.removed), 2)
        self.assertNotIn(kept_document, library.removed)
        self.assertEqual(self.db.execute("SELECT document_id FROM campus_dify_index WHERE version_id=%s",
                                         (kept_version,)).fetchone()[0], kept_document)
        self.assertEqual(self.stored(by_hand)[:3], ("approved", False, self.db.execute(
            "SELECT version_id FROM material_review_tickets WHERE id=%s", (by_hand,)).fetchone()[0]))
        difference = campus_checkpoints.compare(self.db, held)
        self.assertEqual((difference["added"], difference["removed"]), ({("学校主站", "新闻", False): 1}, {}))
        # Rolling back again finds nothing, and a ticket can be approved afresh.
        self.assertEqual(campus_checkpoints.restore(self.db, library, checkpoint, "operator")[1], [])
        self.db.commit()
        self.assertIs(review.approve_automatically(self.db, first, self.teacher, None), True)
        self.assertIsNotNone(self.stored(first)[2])


if __name__ == "__main__":
    unittest.main()
