from datetime import timedelta
import os
import re
import unittest
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException

import campus_indexing
import campus_material_review as review
import campus_operations as operations
import campus_store
from campus_validity_migration import current_versions
from campus_dify import Knowledge, date_conditions
from campus_version_governance import comparison, scan, ticket_decision
from campus_version_payload import ticket_payload
from identity import connect


class GovernanceCodeTest(unittest.TestCase):
    def test_findings_and_skill_action_count(self):
        self.assertEqual(scan("仅限办理资料，办公电话：010-88888888")[0], [])
        hits, _ = scan("办公电话：010-88888888\n个人手机号：13800138000")
        self.assertEqual([(hit["line"], hit["label"]) for hit in hits], [(2, "个人手机号码")])
        self.assertNotIn("13800138000", repr(hits))
        self.assertEqual(scan("[附件](https://example.edu/doc.pdf)")[1], "正文仅含附件链接")
        skills = yaml_check_skills()
        actions = sum(len(re.findall(r"^\d+\. ", skill, re.M)) for skill in skills)
        self.assertIn(actions, range(12, 16))

    def test_cross_document_similarity_and_dates(self):
        original = "# 成绩单办事指南\n办理地点：行政楼\n申请条件：在校学生"
        data = {"document": "transcript-other", "document_text": original, "version": "v5"}
        lookup = {"today": "2026-12-09", "source": {}, "lineage": [], "candidates": [{
            "version_id": "41", "document": "transcript", "body": original, "title": "成绩单办事指南",
            "version": "v4", "state": "published", "effective_on": "2026-01-01", "expires_on": None,
        }]}
        result = comparison(data, lookup)
        self.assertEqual(result["relation"], "new_material")
        self.assertEqual(result["scores"][0]["body"], 1.0)
        self.assertTrue(any("疑似重复" in flag for flag in result["flags"]))
        self.assertEqual([condition["comparison_operator"] for condition in date_conditions(739959)], ["≤", "≥"])


def yaml_check_skills():
    import yaml

    root = Path(__file__).resolve().parents[2]
    manifest = yaml.safe_load((root / "dify/deploy/manifest.yml").read_text())
    return [(root / "dify/skills" / name / "SKILL.md").read_text() for name in manifest["agents"]["info"]["skills"]]


@unittest.skipUnless(os.getenv("DATABASE_URL"), "需要 PostgreSQL 运行资料版本及权限测试")
class GovernanceDatabaseTest(unittest.TestCase):
    def setUp(self):
        self.db = connect()
        self.addCleanup(self.db.close)
        self.source = "transcript-" + uuid4().hex
        self.document = self.source
        self.day = campus_store.today()
        self.baseline_day = self.day - timedelta(days=1)
        self.future = self.day + timedelta(days=1)
        self.scope = {"role": "student", "position": "", "department": "信息学院"}
        self.teacher = self.db.execute("""
            INSERT INTO accounts(login, role, salt, digest) VALUES (%s,'teacher','salt','digest') RETURNING id
        """, (self.source,)).fetchone()[0]
        self.db.execute("INSERT INTO material_review_grants VALUES (%s,'信息学院','')", (self.teacher,))
        operations.register(self.db, operations.Source(
            key=self.source, name="教务处", kind="官方数据", owner="教务处",
            homepage="https://example.edu/transcript", department="信息学院", cadence="按需更新"))
        self.old_body = self.body(self.baseline_day, "行政楼一层")
        operations.stage(self.db, operations.Material(
            document=self.document, source=self.source, version="v4", title="成绩单指引",
            category="办事指引", keywords=["成绩单"], publisher="教务处", audience="学生",
            department="信息学院", audience_roles=["student"], body=self.old_body,
            effective_on=self.baseline_day, original_url="https://example.edu/transcript"))
        self.old_id = self.version_id("v4")
        self.assertTrue(operations.activate_version(self.db, self.document, self.old_id))

    @staticmethod
    def body(day, location):
        return f"# 成绩单指引\n类别：办事指引\n适用对象：学生\n生效日期：{day}\n办理地点：{location}\n办理时限：三天"

    def version_id(self, version):
        return self.db.execute("SELECT id FROM campus_versions WHERE document=%s AND version=%s",
                               (self.document, version)).fetchone()[0]

    def submit(self, version, body):
        intake = dict(source_id=self.source, document=self.document, version=version,
                      source_url="https://example.edu/transcript", document_text=body)
        source = review.registered_source(self.db, self.source, {"信息学院"})
        lookup = review.lookup_versions(self.db, self.source, self.document, source)
        evidence = comparison(intake, lookup)
        item = review.Submission.model_validate(ticket_payload(
            intake, ticket_decision(evidence, lookup["today"]), {}, f"{self.source}-{version}",
            failure="整理中断，保留待审工单"))
        return review.submit(self.db, item, {"信息学院"})

    def test_cutover_only_checks_active_published_and_current_versions(self):
        knowledge = Knowledge("http://127.0.0.1/v1", "", uuid4())
        expected = (knowledge.dataset, self.old_id, self.document, "v4")
        self.assertIn(expected, current_versions(self.db, knowledge, self.day))
        self.assertNotIn(expected, current_versions(self.db, knowledge, self.baseline_day - timedelta(days=1)))
        self.db.execute("UPDATE campus_versions SET expires_on=%s WHERE id=%s", (self.baseline_day, self.old_id))
        self.assertNotIn(expected, current_versions(self.db, knowledge, self.day))
        self.assertIn(expected, current_versions(self.db, knowledge, self.baseline_day))
        self.db.execute("UPDATE campus_sources SET active=false WHERE key=%s", (self.source,))
        self.assertNotIn(expected, current_versions(self.db, knowledge, self.baseline_day))

    def test_cross_document_match_includes_older_published_material(self):
        for index in range(21):
            key = f"{self.source}-{index}"
            operations.stage(self.db, operations.Material(
                document=key, source=self.source, version="v1", title="图书馆说明",
                category="办事指引", keywords=["图书馆"], publisher="教务处", audience="学生",
                department="信息学院", audience_roles=["student"], body=f"图书馆阅览须知第 {index} 号",
                effective_on=self.baseline_day, original_url="https://example.edu/transcript"))
            version_id = self.db.execute("SELECT id FROM campus_versions WHERE document=%s", (key,)).fetchone()[0]
            self.assertTrue(operations.activate_version(self.db, key, version_id))
        source = review.registered_source(self.db, self.source, {"信息学院"})
        key = self.source + "-copy"
        result = review.lookup_versions(self.db, self.source, key, source, body=self.old_body)
        self.assertTrue(result["first_record"])
        self.assertEqual(result["matching_count"], 1)
        self.assertEqual([row["version_id"] for row in result["candidates"]], [str(self.old_id)])
        evidence = comparison(dict(document=key, version="v1", document_text=self.old_body), result)
        self.assertTrue(any("疑似重复" in flag for flag in evidence["flags"]))

    def test_scheduled_switch_duplicate_filter_and_prior_reference(self):
        with self.db.transaction():
            with self.assertRaises(HTTPException) as raised:
                self.submit("v5", self.old_body)
        self.assertEqual(raised.exception.detail["code"], "duplicate_material")
        receipt = self.submit("v5", self.body(self.future, "行政楼二层"))
        ticket_id = int(receipt["ticket_id"])
        record = review.detail(self.db, self.teacher, ticket_id, None)
        self.assertEqual(record["current_version"]["version"], "v4")
        self.assertEqual(record["version_evidence"]["compared_with"], str(self.old_id))
        place = next(change for change in record["version_evidence"]["changes"] if change["field"] == "办理地点")
        self.assertEqual(place["new_evidence"], "办理地点：行政楼二层")
        review.record_runtime(self.db, ticket_id, self.source, self.document, "v5", f"{self.source}-v5",
                              review.RunMetrics(rounds=12, llm_calls=12, limit_reached=True))
        with self.assertRaises(HTTPException):
            review.decide(self.db, self.teacher, ticket_id, review.Decision(
                expected_revision=1, decision="approved", effective_on=self.future), None)
        schedule = review.decide(self.db, self.teacher, ticket_id, review.Decision(
            expected_revision=1, decision="approved", publication_mode="scheduled",
            effective_on=self.future, category="办事指引", audience="student", confirm_incomplete=True,
            expected_current_version=str(self.old_id)), None)
        self.assertEqual(schedule["publication_status"], "scheduled")
        self.assertEqual(schedule["runtime_metrics"]["rounds"], 12)
        self.assertEqual(schedule["runtime_metrics"]["llm_calls"], 12)
        new_id = self.version_id("v5")
        self.assertEqual(campus_store.allowed_ids(self.db, self.scope, [self.old_id, new_id]), {self.old_id})
        self.assertFalse(operations.activate_version(self.db, self.document, new_id))
        knowledge = Knowledge("http://127.0.0.1/v1", "", uuid4())
        campus_indexing.queue_approved_review(self.db, knowledge, ["办事指引"])
        campus_indexing.next_job(self.db, knowledge)
        self.db.execute("""
            UPDATE campus_dify_index SET next_attempt=now()+interval '1 day'
            WHERE dataset_id=%s AND version_id<>%s
        """, (str(knowledge.dataset), new_id))
        job = campus_indexing.next_job(self.db, knowledge)
        self.assertEqual(job["version_id"], new_id)
        self.assertTrue(campus_indexing.wanted(job))
        self.assertTrue(job["scheduled"])
        self.db.execute("UPDATE campus_versions SET effective_on=%s WHERE id=%s", (self.day, new_id))
        self.assertTrue(operations.activate_version(self.db, self.document, new_id))
        self.assertEqual(campus_store.allowed_ids(self.db, self.scope, [self.old_id, new_id]), {new_id})
        history = campus_store.replacement_history(self.db, self.scope, {new_id})
        rows = campus_store.materials(self.db, self.scope, document=self.document)
        answer = campus_store.answer_validity("请到行政楼二层。", "v4 的做法还有效吗？", rows, history)
        self.assertIn(f"{self.day} 生效", answer)
        self.assertIn("版本 v5 取代", answer)
        self.db.execute("UPDATE campus_versions SET effective_on=%s, expires_on=%s WHERE id=%s",
                        (self.baseline_day, self.baseline_day, new_id))
        self.assertEqual(campus_store.authorized_candidates(self.db, self.scope, [new_id]), [])
