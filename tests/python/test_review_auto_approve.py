"""Pages the information Agent judged are decided without a reviewer from one judgement the queue
shows, from a point the libraries can be returned to; school operations are work information, not
student affairs; and only student records are scoped to a college."""
import os
import unittest
from hashlib import sha256
from uuid import uuid4
from unittest.mock import patch

from psycopg.types.json import Jsonb

import campus.checkpoints as campus_checkpoints
import campus.intake as campus_intake
import campus.operations as operations
import campus.material_review as review
import campus.store as campus_store
import campus.tasks as campus_tasks
import campus.version_payload as payload
from campus.version_governance import comparison, ticket_decision
from campus.store import today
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
        self.sources = [self.source]
        self.teacher = self.db.execute("""
            INSERT INTO accounts(login, role, salt, digest) VALUES (%s,'teacher','salt','digest') RETURNING id
        """, (uuid4().hex,)).fetchone()[0]
        self.db.execute("INSERT INTO material_review_grants VALUES (%s,%s,'')", (self.teacher, self.department))
        self.register(self.source, self.department)

    def register(self, key, department):
        operations.register(self.db, operations.Source(
            key=key, name="学校主站", kind="官方数据", owner="中央财经大学",
            homepage="https://example.edu/", department=department, cadence="按需更新"))

    def tearDown(self):
        self.db = connect() if self.db.closed else self.db
        self.db.rollback()
        self.db.execute("DELETE FROM web_collection_history WHERE job IN (SELECT id FROM web_collections WHERE account_id=%s)",
                        (self.teacher,))
        self.db.execute("DELETE FROM web_pages WHERE job IN (SELECT id FROM web_collections WHERE account_id=%s)",
                        (self.teacher,))
        self.db.execute("DELETE FROM web_collections WHERE account_id=%s", (self.teacher,))
        for source in self.sources:
            self.db.execute("""
                DELETE FROM campus_dify_index WHERE version_id IN (
                    SELECT v.id FROM campus_versions v JOIN campus_documents d ON d.key=v.document WHERE d.source=%s)
            """, (source,))
            self.db.execute("DELETE FROM web_pages WHERE ticket IN (SELECT id FROM material_review_tickets WHERE source_id=%s)",
                            (source,))
            self.db.execute("""
                DELETE FROM web_revisions WHERE ticket IN (SELECT id FROM material_review_tickets WHERE source_id=%s)
                   OR document LIKE %s
            """, (source, source + "%"))
            self.db.execute("DELETE FROM material_review_tickets WHERE source_id=%s", (source,))
            self.db.execute("DELETE FROM campus_versions WHERE document LIKE %s", (source + "%",))
            self.db.execute("DELETE FROM campus_documents WHERE source=%s", (source,))
            self.db.execute("DELETE FROM material_originals WHERE source_id=%s", (source,))
            self.db.execute("DELETE FROM campus_sources WHERE key=%s", (source,))
        self.db.execute("DELETE FROM material_originals WHERE uploaded_by=%s", (self.teacher,))
        self.db.execute("DELETE FROM knowledge_checkpoints WHERE created_by=%s", (self.teacher,))
        self.db.execute("DELETE FROM material_review_grants WHERE account_id=%s", (self.teacher,))
        self.db.execute("DELETE FROM accounts WHERE id=%s", (self.teacher,))
        self.db.commit()
        self.db.close()

    def ticket(self, name, title, relevance="core", *, category="新闻", issued="未标明", expires="", synthetic=False,
               version="v1", source=None):
        source = source or self.source
        address = path()
        intake = dict(source_id=source, document=name, version=version, is_synthetic=synthetic,
                      document_text=body(title, issued).replace("example.edu/", "example.edu/" + address),
                      source_url=f"https://example.edu/{address}.htm")
        evidence = comparison(intake, {"today": "2026-12-15", "source": {}, "lineage": [], "candidates": []})
        result = filed(title, category=category, expires_on=expires, relevance=relevance)
        item = review.Submission.model_validate(payload.ticket_payload(
            intake, ticket_decision(evidence, "2026-12-15"), result, f"{name}-run"))
        return int(review.submit(self.db, item, {self.department} | {""})["ticket_id"])

    def link(self, ticket_id):
        """Make a ticket the page of a collection, as the collector leaves it."""
        document = self.db.execute("SELECT document FROM material_review_tickets WHERE id=%s", (ticket_id,)).fetchone()[0]
        self.db.execute("INSERT INTO web_revisions(document,digest,ticket) VALUES (%s,'digest',%s)", (document, ticket_id))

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


@unittest.skipUnless(os.getenv("DATABASE_URL"), "需要 PostgreSQL 运行自动处理测试")
class AutomaticDecisions(OneSource):
    def settle(self, ticket_id):
        return review.settle_automatically(self.db, ticket_id, self.teacher, None)

    def test_a_page_filed_for_the_first_time_is_approved_as_its_teacher_would_have(self):
        ticket_id = self.ticket(self.source + "-notice", "关于2026年春季学期选课安排的通知")
        self.link(ticket_id)
        self.assertEqual(self.settle(ticket_id), ("approved", None))
        status, automatic, version_id, note, _, revision = self.stored(ticket_id)
        self.assertEqual((status, automatic, revision), ("approved", True, 2))
        self.assertEqual(note, review.AUTO_NOTE)
        self.assertEqual(self.db.execute("SELECT state FROM campus_versions WHERE id=%s", (version_id,)).fetchone()[0],
                         "pending")
        self.assertEqual(self.db.execute("""
            SELECT operator FROM campus_audit WHERE action='material-review-approved' AND target=%s
        """, (str(ticket_id),)).fetchone()[0], str(self.teacher))
        self.assertIsNone(self.settle(ticket_id))
        self.assertEqual(review.list_tickets(self.db, self.teacher, "pending", 30, None)["items"], [])

    def test_an_incomplete_extraction_is_approved_with_the_fields_as_filed(self):
        ticket_id = self.ticket(self.source + "-lecture", "中财MBA卓越讲坛第72讲", category="")
        self.db.execute("""
            UPDATE material_review_tickets SET extraction_ok=false,
                quality_flags=quality_flags||ARRAY['类别未能识别，暂按适用对象归入学工数据，请核对类别'] WHERE id=%s
        """, (ticket_id,))
        self.db.commit()
        self.assertEqual(self.settle(ticket_id), ("approved", None))
        stored = self.db.execute("""
            SELECT category, audience, audience_roles FROM campus_versions v
            JOIN material_review_tickets t ON t.version_id=v.id WHERE t.id=%s
        """, (ticket_id,)).fetchone()
        self.assertEqual(stored, ("学工数据", "在校师生", ["student", "teacher"]))

    def test_what_can_never_be_filed_is_rejected_and_the_rest_left_with_its_reason(self):
        rejected = {}
        rejected["信息整理判定与学生和教师的工作都无关"] = self.ticket(self.source + "-unrelated", "与学校无关的页面", "off_topic")
        # A look-alike is the same article under another column, already filed.
        self.published(self.source + "-first", "关于举办校园歌手大赛的通知", "乙" * 300)
        rejected["已入库的资料里有标题相同的一份"] = self.ticket(self.source + "-again", "关于举办校园歌手大赛的通知",
                                                  issued="2026-12-03")
        alike = self.ticket(self.source + "-alike", "关于办理成绩单的通知", issued="2026-12-03")
        self.db.execute("UPDATE material_review_tickets SET quality_flags=quality_flags||ARRAY[%s] WHERE id=%s",
                        (review.SUSPECTED, alike))
        rejected["与已入库的资料正文几乎相同"] = alike
        left = {}
        for relevance, reason in (("related", "信息整理未能判断是否值得收录"), ("", "信息整理没有给出判定")):
            left[reason] = self.ticket(self.source + "-" + (relevance or "none"), "关于期中教学检查安排的通知", relevance)
        left["测试资料"] = self.ticket(self.source + "-sample", "示例资料", synthetic=True)
        left["信息整理没有给出摘要"] = self.ticket(self.source + "-bare", "关于期中教学安排的通知")
        self.db.execute("UPDATE material_review_tickets SET summary='' WHERE id=%s", (left["信息整理没有给出摘要"],))
        left["信息整理的运行未完整结束"] = self.ticket(self.source + "-limit", "关于期末考试安排的通知")
        self.db.execute("UPDATE material_review_tickets SET runtime_metrics='{\"limit_reached\": true}' WHERE id=%s",
                        (left["信息整理的运行未完整结束"],))
        self.published(self.source + "-guide", "成绩单办理指引", "甲" * 300)
        left["新版本会替换已审核的现行版本"] = self.ticket(self.source + "-guide", "成绩单办理指引（修订）", version="v2")
        for reason, ticket_id in rejected.items():
            self.assertEqual(self.settle(ticket_id), ("rejected", reason), reason)
            status, automatic, version_id, note, _, revision = self.stored(ticket_id)
            self.assertEqual((status, automatic, version_id, revision), ("rejected", False, None, 2), reason)
            self.assertEqual(note, review.AUTO_REJECT + reason)
        for reason, ticket_id in left.items():
            self.assertEqual(self.settle(ticket_id), (review.REVIEW, reason), reason)
            status, automatic, version_id, note, flags, revision = self.stored(ticket_id)
            self.assertEqual((status, automatic, version_id, revision), ("pending", False, None, 1), reason)
            self.assertIn(review.HELD + reason, flags)

    def test_an_automatic_rejection_can_be_reopened_and_is_then_decided_the_same_way(self):
        ticket_id = self.ticket(self.source + "-unrelated", "与学校无关的页面", "off_topic")
        self.assertEqual(self.settle(ticket_id)[0], "rejected")
        review.reopen_rejected(self.db, [ticket_id], "operator")
        status, automatic, version_id, note, _, revision = self.stored(ticket_id)
        self.assertEqual((status, automatic, version_id, note, revision), ("pending", False, None, None, 3))
        self.assertEqual(self.db.execute("""
            SELECT count(*) FROM campus_audit WHERE action='material-review-reopen' AND target=%s AND operator='operator'
        """, (str(ticket_id),)).fetchone()[0], 1)
        self.assertEqual(self.settle(ticket_id)[0], "rejected")

    def test_the_queue_shows_the_judgement_the_platform_acts_on(self):
        expired = self.ticket(self.source + "-old", "关于2025年寒假宿舍调整的通知", issued="2025-01-05", expires="2025-01-10")
        unrelated = self.ticket(self.source + "-unrelated", "与学校无关的页面", "off_topic")
        worth = self.ticket(self.source + "-notice", "关于2026年春季学期选课安排的通知")

        def suggestions():
            return {int(row["id"]): row["suggestion"] for row in review.list_tickets(self.db, self.teacher, "pending", 30, None)["items"]}
        # A teacher's own submissions are confirmed by a person, and the queue says so throughout.
        self.assertEqual(suggestions(), {
            expired: {"action": "review", "reason": "教师提交的资料，确认后入库"},
            unrelated: {"action": "review", "reason": "信息整理判定与学生和教师的工作都无关，请确认"},
            worth: {"action": "review", "reason": "教师提交的资料，确认后入库"}})
        for ticket_id in (expired, unrelated, worth):
            self.link(ticket_id)
        self.assertEqual(suggestions(), {
            expired: {"action": "approve", "reason": None},
            unrelated: {"action": "reject", "reason": "信息整理判定与学生和教师的工作都无关"},
            worth: {"action": "approve", "reason": None}})

        self.assertEqual(self.settle(expired), ("approved", None))
        version_id = self.stored(expired)[2]
        self.assertEqual(self.db.execute("""
            SELECT v.state, v.archive_terms IS NOT NULL,
                   EXISTS(SELECT 1 FROM campus_dify_index i WHERE i.version_id=v.id)
            FROM campus_versions v WHERE v.id=%s
        """, (version_id,)).fetchone(), ("archived", True, False))

    def test_the_switch_and_a_trial_leave_the_ticket_alone(self):
        ticket_id = self.ticket(self.source + "-notice", "关于2026年春季学期选课安排的通知")
        before = self.stored(ticket_id)
        with patch.dict(os.environ, {"SSAP_REVIEW_AUTO_APPROVE": "off"}):
            self.assertIsNone(self.settle(ticket_id))
        self.assertEqual(self.stored(ticket_id), before)
        self.assertEqual(review.settle_automatically(self.db, ticket_id, self.teacher, None, dry=True), ("approved", None))
        self.assertEqual(self.stored(ticket_id), before)
        self.assertEqual(self.settle(ticket_id), ("approved", None))

    def test_waiting_tickets_of_collected_pages_come_with_whoever_filed_them(self):
        ticket_id = self.ticket(self.source + "-notice", "关于2026年春季学期选课安排的通知")
        other = self.ticket(self.source + "-other", "关于期末考试安排的通知", "related")
        handed_in = self.ticket(self.source + "-mine", "关于期末考试安排的通知")
        self.link(ticket_id)
        self.link(other)
        self.assertEqual(review.waiting(self.db, self.source), [(ticket_id, None), (other, None)])
        self.db.execute("INSERT INTO campus_audit(action, target, operator) VALUES ('material-submit', %s, %s)",
                        (self.source + "-notice:v1", str(self.teacher)))
        self.assertIn((ticket_id, self.teacher), review.waiting(self.db))
        self.assertEqual(review.waiting(self.db, "another-source"), [])
        self.assertNotIn(handed_in, [item[0] for item in review.waiting(self.db)])


@unittest.skipUnless(os.getenv("DATABASE_URL"), "需要 PostgreSQL 运行重新整理与回滚点测试")
class InterruptedPagesAndCheckpoints(OneSource):
    ENV = {"DIFY_INGEST_WORKFLOW_KEY": "test", "DIFY_CHAT_BASE_URL": "http://dify.invalid/v1"}

    def workflow(self):
        """A stand-in for the information workflow: its first run is interrupted, its second files."""
        calls = []

        def run(intake):
            calls.append(intake)
            if len(calls) == 1:
                raise campus_intake.IntakeTimedOut("", {"timed_out": True})
            with connect() as db:
                source = review.registered_source(db, intake["source_id"], {"*"})
                evidence = comparison(intake, review.lookup_versions(
                    db, intake["source_id"], intake["document"], source, body=intake["document_text"]))
                result = filed(intake["document_text"].splitlines()[0].lstrip("# "))
                item = review.Submission.model_validate(payload.ticket_payload(
                    intake, ticket_decision(evidence, "2026-12-15"), result, "run-2"))
                return review.submit(db, item, {"*"})["ticket_id"], True, "run-2", review.RunMetrics()
        return run, calls

    def test_an_interrupted_run_is_read_once_more_and_the_page_then_decided(self):
        document = self.source + "-page"
        text = body("关于2026年春季学期选课安排的通知")
        run, calls = self.workflow()
        with patch.dict(os.environ, self.ENV), patch.object(campus_intake, "run_workflow", run):
            result = campus_intake.submit(self.db, self.teacher, source_id=self.source, version="web-1",
                                          version_explicit=True, document=document, origin="https://example.edu/",
                                          text=text, collected=True)
        self.assertEqual(len(calls), 2)
        self.assertEqual((result["decision"], result["approved"], result["created"]), ("approved", True, True))
        # Only the second run's ticket exists: the interrupted one was removed for the page to be read again.
        self.assertEqual(self.db.execute("SELECT id, status, relevance FROM material_review_tickets WHERE document=%s",
                                         (document,)).fetchall(), [(int(result["ticket_id"]), "approved", "core")])

    def collection(self):
        """A registered collection whose one page was filed by a run that was interrupted."""
        job = campus_tasks.create(self.db, self.teacher, campus_tasks.Directory(
            root="https://example.edu/news/", source_id=self.source), "https://example.edu")["id"]
        address = f"https://example.edu/news/{path()}.htm"
        # The collector names a page's material after its source and address.
        document = "web-" + sha256(f"{self.source}\n{address}".encode()).hexdigest()[:48]
        ticket_id = self.ticket(document, "关于2026年春季学期选课安排的通知")
        self.db.execute("UPDATE web_pages SET url=%s, title=%s, stage='信息整理', ticket=%s WHERE job=%s",
                        (address, "关于2026年春季学期选课安排的通知", ticket_id, job))
        self.db.execute("INSERT INTO web_revisions(document,digest,ticket) VALUES (%s,'digest',%s)", (document, ticket_id))
        self.db.execute("""
            UPDATE material_review_tickets SET relevance='', quality_flags=quality_flags||ARRAY[%s] WHERE id=%s
        """, ("信息 Agent 整理中断，请核对并补充资料字段", ticket_id))
        self.db.commit()
        return job, ticket_id, document

    def test_a_page_whose_run_was_interrupted_is_filed_again_and_decided(self):
        job, old, document = self.collection()
        run, calls = self.workflow()
        with patch.dict(os.environ, self.ENV), patch.object(campus_intake, "run_workflow", run):
            outcomes = campus_tasks.refile(self.db, [old])
        self.assertEqual(len(calls), 2)
        self.assertEqual([(o["id"], o["reason"]) for o in outcomes], [(old, None)])
        new = int(outcomes[0]["ticket"])
        self.assertNotEqual(new, old)
        self.assertEqual(self.db.execute("SELECT status FROM material_review_tickets WHERE id=%s", (new,)).fetchone()[0],
                         "approved")
        self.assertFalse(self.db.execute("SELECT 1 FROM material_review_tickets WHERE id=%s", (old,)).fetchone())
        self.assertEqual(self.db.execute("SELECT ticket, stage FROM web_pages WHERE job=%s", (job,)).fetchone(),
                         (new, "新增"))
        self.assertEqual(self.db.execute("SELECT ticket FROM web_revisions WHERE document=%s", (document,)).fetchone()[0], new)
        # Nothing is left to read again, and a page that was judged is never discarded.
        self.assertEqual(campus_tasks.refile(self.db, [new])[0]["reason"], "不是待审核、没有判定的采集网页")
        self.assertFalse(review.discard(self.db, new))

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
        self.assertEqual(self.settle(before), ("approved", None))
        kept_version, kept_document = self.indexed(before)
        checkpoint = campus_checkpoints.create(self.db, self.teacher, "自动通过前", "https://example.edu/")
        self.db.commit()
        held = campus_checkpoints.get(self.db, checkpoint)
        self.assertIn(str(kept_version), held[4])
        first = self.ticket(self.source + "-first", "关于举办校园歌手大赛的通知")
        second = self.ticket(self.source + "-second", "关于办理成绩单的通知")
        by_hand = self.ticket(self.source + "-hand", "关于期末考试安排的通知", "related")
        for ticket_id in (first, second):
            self.assertEqual(self.settle(ticket_id), ("approved", None))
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
        self.assertEqual(self.stored(by_hand)[0], "approved")
        difference = campus_checkpoints.compare(self.db, held)
        self.assertEqual((difference["added"], difference["removed"]), ({("学校主站", "新闻", False): 1}, {}))
        # Rolling back again finds nothing, and a ticket can be approved afresh.
        self.assertEqual(campus_checkpoints.restore(self.db, library, checkpoint, "operator")[1], [])
        self.db.commit()
        self.assertEqual(self.settle(first), ("approved", None))
        self.assertIsNotNone(self.stored(first)[2])

    def settle(self, ticket_id):
        return review.settle_automatically(self.db, ticket_id, self.teacher, None)


@unittest.skipUnless(os.getenv("DATABASE_URL"), "需要 PostgreSQL 运行可见范围测试")
class WhoMayRead(OneSource):
    OTHER = "另一个学院"

    def setUp(self):
        super().setUp()
        self.school = self.db.execute("""
            INSERT INTO accounts(login, role, salt, digest) VALUES (%s,'teacher','salt','digest') RETURNING id
        """, (uuid4().hex,)).fetchone()[0]
        self.db.execute("INSERT INTO material_review_grants VALUES (%s,'','')", (self.school,))
        self.db.execute("INSERT INTO campus_access(account_id, department, position, insights) VALUES (%s,%s,'',false)",
                        (self.school, self.OTHER))

    def tearDown(self):
        self.db.rollback()
        self.db.execute("DELETE FROM campus_access WHERE account_id=%s", (self.school,))
        self.db.execute("DELETE FROM material_review_grants WHERE account_id=%s", (self.school,))
        self.db.execute("DELETE FROM accounts WHERE id=%s", (self.school,))
        super().tearDown()

    def reader(self, role, college):
        return {"account_id": self.school, "role": role, "department": college, "position": "", "insights": False}

    def filed(self, name, title, category="新闻", reviewer=None, source=None):
        """A ticket decided by the platform, its version published as the indexing loop publishes it."""
        ticket_id = self.ticket(name, title, category=category, source=source)
        self.assertEqual(review.settle_automatically(self.db, ticket_id, reviewer or self.teacher, None)[0], "approved")
        version_id, document = self.db.execute("""
            SELECT t.version_id, t.document FROM material_review_tickets t WHERE t.id=%s
        """, (ticket_id,)).fetchone()
        self.assertTrue(operations.activate_version(self.db, document, version_id))
        return version_id

    def test_a_colleges_source_does_not_keep_material_from_the_rest_of_the_school(self):
        notice = self.filed(self.source + "-notice", "关于2026年春季学期选课安排的通知")
        # The version is for the whole school; the ticket keeps the college, because that is who reviews it.
        self.assertEqual(self.db.execute("""
            SELECT v.department, t.material->>'department' FROM campus_versions v
            JOIN material_review_tickets t ON t.version_id=v.id WHERE v.id=%s""", (notice,)).fetchone(),
                         ("", self.department))
        for role in ("student", "teacher"):
            self.assertEqual({row["id"] for row in campus_store.materials(self.db, self.reader(role, self.OTHER), version_ids=[notice])},
                             {notice})
        # Only a student's own record stays with a college.
        roster = self.filed(self.source + "-roster", "2026级本科生名册", category="学生信息")
        self.assertEqual(self.db.execute("SELECT department FROM campus_versions WHERE id=%s", (roster,)).fetchone()[0],
                         self.department)
        self.assertEqual({row["id"] for row in campus_store.materials(self.db, self.reader("teacher", self.OTHER), version_ids=[notice, roster])},
                         {notice})
        self.assertEqual({row["id"] for row in campus_store.materials(self.db, self.reader("teacher", self.department), version_ids=[notice, roster])},
                         {notice, roster})

    def test_material_filed_before_the_rule_is_opened_to_the_whole_school_except_student_records(self):
        notice = self.filed(self.source + "-notice", "关于2026年春季学期选课安排的通知")
        roster = self.filed(self.source + "-roster", "2026级本科生名册", category="学生信息")
        self.db.execute("UPDATE campus_versions SET department=%s WHERE id = ANY(%s)", (self.department, [notice, roster]))
        self.db.execute("UPDATE campus_versions SET department=%s WHERE id=%s", (self.department, self.published_id))
        dataset, document = uuid4(), uuid4()
        self.db.execute("INSERT INTO campus_dify_index(dataset_id, version_id, document_id, ready, validity_tagged) VALUES (%s,%s,%s,true,true)",
                        (dataset, notice, document))
        self.assertEqual([row[0] for row in review.school_wide(db=self.db)], [notice])
        self.assertEqual(self.db.execute("SELECT department FROM campus_versions WHERE id=%s", (notice,)).fetchone()[0],
                         self.department)
        review.school_wide(self.db, apply=True)
        self.db.commit()
        self.assertEqual([tuple(row) for row in self.db.execute(
            "SELECT id, department FROM campus_versions WHERE id = ANY(%s) ORDER BY id", ([notice, roster, self.published_id],))],
                         [(notice, ""), (roster, self.department), (self.published_id, self.department)])
        # The indexing loop is asked to tag the opened version again.
        self.assertEqual(self.db.execute("SELECT ready, validity_tagged FROM campus_dify_index WHERE version_id=%s",
                                         (notice,)).fetchone(), (False, False))
        self.assertEqual({row["id"] for row in campus_store.materials(self.db, self.reader("teacher", self.OTHER), version_ids=[notice, roster])},
                         {notice})
        self.assertEqual(review.school_wide(self.db), [])

    def test_a_record_filed_under_a_school_wide_source_takes_the_reviewers_college(self):
        source = "open" + uuid4().hex[:20]
        operations.register(self.db, operations.Source(
            key=source, name="学校", kind="官方数据", owner="学校", homepage="https://example.edu/",
            department="", cadence="按需更新"))
        self.sources.append(source)
        roster = self.filed(source + "-roster", "全校本科生名册", category="学生信息", reviewer=self.school, source=source)
        self.assertEqual(self.db.execute("SELECT department FROM campus_versions WHERE id=%s", (roster,)).fetchone()[0], self.OTHER)
        notice = self.filed(source + "-notice", "关于2026年春季学期选课安排的通知", reviewer=self.school, source=source)
        self.assertEqual(self.db.execute("SELECT department FROM campus_versions WHERE id=%s", (notice,)).fetchone()[0], "")

    @property
    def published_id(self):
        """A version nobody filed through review: a college's own material is left alone."""
        if not hasattr(self, "_published"):
            self.published(self.source + "-own", "学院自有的工作材料", "丙" * 300)
            self._published = self.db.execute("SELECT id FROM campus_versions WHERE document=%s",
                                              (self.source + "-own",)).fetchone()[0]
            self.db.execute("UPDATE campus_versions SET department=%s WHERE id=%s", (self.department, self._published))
        return self._published
