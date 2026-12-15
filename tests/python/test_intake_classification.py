"""The category and audience of a page the information Agent could not place.

The fallback used to file such a page as 工作资料, which only teachers can search, and then force
the audience to teacher — even when the Agent had named students. The ticket keeps the readers the
Agent named and says that its category is a placeholder for the reviewer.
"""
import unittest

from campus_version_governance import comparison, ticket_decision
from campus_version_payload import ticket_payload

BODY = "# 关于本科生缓考办理的通知\n原文链接：https://example.edu/info/1069/7901.htm\n\n各有关单位、部门："


def decision(body=BODY):
    return ticket_decision(comparison({"document": "web-notice", "document_text": body, "version": "web-1"},
                                      {"today": "2026-12-15", "source": {}, "lineage": [], "candidates": []}), "2026-12-15")


class IntakeClassificationTests(unittest.TestCase):
    def test_an_unplaced_page_keeps_the_audience_the_agent_named(self):
        payload = ticket_payload({"document_text": BODY}, decision(), {"audience": "student"}, "run-1")
        self.assertEqual((payload["category"], payload["audience"]), ("学工数据", "student"))
        self.assertTrue(any("暂按适用对象归入学工数据" in flag for flag in payload["quality_flags"]))
        self.assertFalse(payload["extraction_ok"])

    def test_no_judgement_at_all_stays_with_teachers_and_says_so(self):
        payload = ticket_payload({"document_text": BODY}, decision(), {}, "run-1")
        self.assertEqual((payload["category"], payload["audience"]), ("工作资料", "teacher"))
        self.assertTrue(any("暂按适用对象归入工作资料" in flag for flag in payload["quality_flags"]))

    def test_a_named_category_is_kept_and_work_material_stays_with_teachers(self):
        notice = ticket_payload({"document_text": BODY}, decision(),
                                {"category": "政策", "audience": "student"}, "run-1")
        self.assertEqual((notice["category"], notice["audience"]), ("政策", "student"))
        self.assertFalse(any("类别未能识别" in flag for flag in notice["quality_flags"]))
        staff = ticket_payload({"document_text": BODY}, decision(),
                               {"category": "工作资料", "audience": "student"}, "run-1")
        self.assertEqual((staff["category"], staff["audience"]), ("工作资料", "teacher"))


if __name__ == "__main__":
    unittest.main()
