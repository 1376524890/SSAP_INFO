"""Unit tests for the Dify Chatflow proxy. No network, no database."""
import unittest
from unittest.mock import MagicMock

from campus_dify_chat import ChatError, DifyChat, configuration, parse_outputs, verified_sources


def payload(answer="答复", **outputs):
    return {"answer": answer, "conversation_id": "c-1", "message_id": "m-1",
            "data": {"outputs": outputs} if outputs else None}


class ParseOutputsTest(unittest.TestCase):
    def test_answered_with_evidence_keeps_version_and_role(self):
        out = parse_outputs(payload(status="answered", route="SERVICE", pending_fields=[],
                                    evidence=[{"document_name": "演示｜实习证明办理指引", "content": "申请表",
                                               "doc_metadata": {"version_id": "11111111-1111-1111-1111-111111111111",
                                                                "department": "信息学院", "role": "student"}}]))
        self.assertEqual(out["status"], "answered")
        self.assertEqual(out["citations"][0]["version_id"], "11111111-1111-1111-1111-111111111111")
        self.assertEqual(out["citations"][0]["role"], "student")

    def test_unknown_status_becomes_unavailable(self):
        self.assertEqual(parse_outputs(payload(status="made_up"))["status"], "unavailable")
        self.assertEqual(parse_outputs(payload())["status"], "unavailable")

    def test_empty_answer_is_replaced(self):
        self.assertIn("暂不可用", parse_outputs(payload(answer="   "))["answer"])

    def test_pending_fields_are_bounded(self):
        out = parse_outputs(payload(status="partial", pending_fields=["a" * 500, "b"] * 10))
        self.assertEqual(len(out["pending_fields"]), 10)
        self.assertTrue(all(len(x) <= 120 for x in out["pending_fields"]))

    def test_malformed_evidence_entries_are_dropped(self):
        out = parse_outputs(payload(status="answered", evidence=[{"no_metadata": 1}, "text", None]))
        self.assertEqual(len(out["citations"]), 1)
        self.assertEqual(out["citations"][0]["version_id"], "")


class VerifiedSourcesTest(unittest.TestCase):
    def test_only_authorized_versions_are_exposed(self):
        ok, denied = "22222222-2222-2222-2222-222222222222", "33333333-3333-3333-3333-333333333333"
        cites = [{"version_id": ok, "title": "A", "department": "D", "role": "student", "content": "x"},
                 {"version_id": denied, "title": "B", "department": "D", "role": "student", "content": "y"},
                 {"version_id": "not-a-uuid", "title": "C", "department": "", "role": "", "content": "z"},
                 {"version_id": ok, "title": "A again", "department": "D", "role": "student", "content": "dup"}]
        sources = verified_sources(MagicMock(), {"role": "student"}, cites, [ok])
        self.assertEqual([s["title"] for s in sources], ["A"])
        self.assertEqual(sources[0]["citation_url"], f"/api/citations/{ok}")

    def test_no_citations_no_sources(self):
        self.assertEqual(verified_sources(MagicMock(), {}, [], []), [])


class ConfigurationTest(unittest.TestCase):
    def test_absent_config_is_off(self):
        import os
        saved = {k: os.environ.pop(k, None) for k in ("DIFY_CHAT_BASE_URL", "DIFY_STUDENT_CHAT_KEY", "DIFY_TEACHER_CHAT_KEY")}
        try:
            self.assertIsNone(configuration())
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v

    def test_partial_config_is_rejected(self):
        import os
        os.environ["DIFY_CHAT_BASE_URL"] = "http://127.0.0.1:18090/v1"
        os.environ.pop("DIFY_STUDENT_CHAT_KEY", None)
        os.environ.pop("DIFY_TEACHER_CHAT_KEY", None)
        try:
            with self.assertRaises(ValueError):
                configuration()
        finally:
            os.environ.pop("DIFY_CHAT_BASE_URL", None)

    def test_role_without_key_raises_chat_error(self):
        chat = DifyChat("http://127.0.0.1:18090/v1", {"student": "k", "teacher": ""})
        with self.assertRaises(ChatError):
            chat.key("teacher")
        self.assertEqual(chat.key("student"), "k")


if __name__ == "__main__":
    unittest.main()
