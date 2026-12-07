from datetime import date
from unittest import TestCase, main

from campus_student_answer import clarify, complete_clarification, outcome, structured_answer


def policy(id=1, material="申请表", time="2 个工作日", scope="general", audience="信息学院实习学生",
           complete=True, doc=None, tags=True):
    body = ""
    if tags:
        body += f"## 事项标识\ninternship\n## 适用条件键\n{scope}\n"
        if complete:
            body += "## 材料清单性质\n完整\n"
    if material:
        body += "## 所需材料\n- " + material + "\n"
    if time:
        body += "## 办理时限\n" + time + "\n"
    return {"id": id, "document": doc or f"demo-{id}", "title": f"实习指引 {id}", "category": "办事指引",
            "keywords": ["实习证明"], "department": "信息学院", "position": "", "audience_roles": ["student"],
            "publisher": f"教务部门 {id}", "audience": audience, "version": f"v{id}",
            "effective_on": date(2026, 1, id), "original_url": "https://example.invalid/original",
            "official_url": "https://example.invalid/apply", "source": "测试", "body": body}


class StudentOutcomeTest(TestCase):
    def test_clarification_and_safe_completion(self):
        self.assertEqual(clarify()["status"], "clarify")
        self.assertEqual(complete_clarification("要交什么？", "实习证明"), "实习证明：要交什么？")
        self.assertEqual(complete_clarification("要交什么？", "助学金怎么申请？"), "助学金怎么申请？")
        self.assertEqual(complete_clarification(None, "实习证明"), "实习证明")
        self.assertEqual(complete_clarification("要交什么？", "实习证明", 3), "实习证明")

    def test_full_and_partial(self):
        q = "实习证明要交什么、多久办完"
        full = structured_answer(q, [policy()])
        self.assertEqual(full["status"], "answered")
        self.assertIn("申请表", full["answer"])
        self.assertTrue(full["sources"][0]["citation_url"])
        partial = structured_answer(q, [policy(time=None)])
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["pending_fields"], ["办理时限"])
        self.assertIn("现行指引未说明", partial["answer"])

    def test_conflict_requires_same_reviewed_scope_and_both_sources(self):
        result = structured_answer("实习证明多久办完", [policy(), policy(2, time="7 个工作日")])
        self.assertEqual(result["status"], "conflict")
        self.assertEqual(result["conflicts"][0]["field"], "办理时限")
        self.assertEqual(len(result["conflicts"][0]["options"]), 2)
        self.assertEqual({s["citation_url"] for s in result["sources"]}, {"/api/citations/1", "/api/citations/2"})
        self.assertTrue(all(s["official_entry_url"] is None for s in result["sources"]))

    def test_unique_time_slot_and_material_rules(self):
        q = "实习证明要交什么"
        self.assertEqual(structured_answer(q, [policy(), policy(2, material="申请表和确认单")])["status"], "conflict")
        self.assertNotEqual(structured_answer(q, [policy(), policy(2, material="额外材料", complete=False)])["status"], "conflict")
        self.assertNotEqual(structured_answer(q, [policy(), policy(2, material="额外材料", doc="demo-1")])["status"], "conflict")
        self.assertNotEqual(structured_answer("实习证明多久办完", [policy(), policy(2, time="预审一天\n提交后七天")])["status"], "conflict")
        self.assertEqual(structured_answer("实习证明多久办完", [policy(), policy(2, time="2个工作日。")])["status"], "answered")

    def test_distinct_scopes_not_conflict(self):
        policy_b = policy(2, time="7 个工作日", scope="overseas", audience="境外实习学生")
        result = structured_answer("实习证明多久办完", [policy(), policy_b])
        self.assertEqual(result["status"], "answered")
        self.assertIn("境外实习学生", result["answer"])

    def test_no_answer_for_missing_field_and_no_false_positives(self):
        self.assertEqual(structured_answer("实习证明多久办完", [policy(time=None)])["status"], "no_evidence")
        self.assertIsNone(structured_answer("奖学金要交什么", [policy()]))
        self.assertIsNone(structured_answer("实习证明多久办完", [policy(tags=False)]))

    def test_only_generation_failure_can_keep_current_evidence(self):
        failed = {"mode": "unavailable", "answer": "不可用", "sources": []}
        self.assertEqual(outcome(failed, [policy()], retrieval_failed=True)["sources"], [])
        self.assertEqual(outcome(failed, [], retrieval_failed=True)["status"], "unavailable")
        self.assertEqual(outcome(failed, [policy()])["status"], "partial")
        self.assertEqual(outcome(failed, [policy()])["sources"][0]["citation_url"], "/api/citations/1")
        self.assertEqual(outcome({"mode": "unanswered"}, [])["status"], "no_evidence")


if __name__ == "__main__":
    main()
