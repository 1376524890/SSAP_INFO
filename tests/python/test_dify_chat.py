"""Unit tests for the Dify Chatflow proxy. No network, no database.

The response fixtures under ``tests/fixtures/dify-blocking-*.json`` were captured
from the real Dify 1.20.0 ``POST /v1/chat-messages`` (blocking) endpoint; no
field is invented here. See ``dify/reports/service-api-contract.md``.
"""
import json
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from campus_dify_chat import ChatError, DifyChat, configuration, parse_outputs, verified_sources

def _fixture_dir():
    # CI pipes this file through stdin (``python - < test_dify_chat.py``), where
    # ``__file__`` is ``<stdin>``; fall back to the repository root as cwd.
    # Module mode: tests/python/test_dify_chat.py -> parents[2] is the repo root.
    here = Path(__file__).resolve()
    base = here.parents[2] if here.is_file() else Path.cwd()
    return base / "tests" / "fixtures"


FIXTURES = _fixture_dir()
VID = "demo-v1-service-inte"


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def envelope(answer="答复", status="answered", route="service", pending=None, evidence=None):
    """Build an ``answer`` string the way the published Answer node emits it."""
    body = {"answer": answer, "status": status, "route": route,
            "pending_fields": pending or [], "evidence": evidence or []}
    return {"answer": json.dumps(body, ensure_ascii=False), "conversation_id": "c-1", "message_id": "m-1",
            "data": None, "metadata": {"retriever_resources": [], "usage": {}}}


def ev(version_id=VID, title="service-internship-certificate.md", **extra):
    return {"citation": 1, "title": title, "version_id": version_id, "department": "信息学院", "role": "student",
            "content": "所需材料…", **extra}


class RealBlockingResponseTest(unittest.TestCase):
    def test_real_envelope_sample_yields_status_route_and_version_ids(self):
        out = parse_outputs(fixture("dify-blocking-envelope.json"))
        self.assertEqual(out["status"], "answered")
        self.assertEqual(out["route"], "service")
        self.assertEqual([c["version_id"] for c in out["citations"]], [VID, VID, VID])
        self.assertEqual(out["citations"][0]["role"], "student")
        self.assertEqual(out["citations"][0]["department"], "信息学院")
        self.assertTrue(out["answer"].startswith("根据「演示｜实习证明办理指引」"))

    def test_real_plain_sample_has_no_data_outputs_and_still_answers(self):
        raw = fixture("dify-blocking-plain.json")
        self.assertIsNone(raw["data"])
        self.assertEqual(raw["metadata"]["retriever_resources"], [])
        out = parse_outputs(raw)
        self.assertEqual(out["status"], "answered")
        self.assertEqual(out["citations"], [])
        self.assertEqual(out["route"], "")

    def test_data_outputs_are_never_read(self):
        # A payload claiming status in ``data.outputs`` (the old, unverified contract) must not drive the result.
        payload = envelope(status="conflict")
        payload["data"] = {"outputs": {"status": "answered", "route": "FROM_DATA_OUTPUTS", "evidence": [ev()]}}
        out = parse_outputs(payload)
        self.assertEqual(out["status"], "conflict")
        self.assertNotEqual(out["route"], "FROM_DATA_OUTPUTS")


class EnvelopeParsingTest(unittest.TestCase):
    def test_every_declared_status_round_trips(self):
        for status in ("answered", "clarify", "partial", "conflict", "no_evidence", "unavailable"):
            self.assertEqual(parse_outputs(envelope(status=status))["status"], status)

    def test_unknown_or_missing_status_is_unavailable(self):
        self.assertEqual(parse_outputs(envelope(status="made_up"))["status"], "unavailable")
        body = json.loads(envelope()["answer"]); del body["status"]
        self.assertEqual(parse_outputs({"answer": json.dumps(body)})["status"], "unavailable")

    def test_unavailable_replaces_the_answer_with_the_platform_text(self):
        out = parse_outputs(envelope(answer="模型写的任何东西", status="unavailable", evidence=[ev()]))
        self.assertIn("暂不可用", out["answer"])
        self.assertEqual(out["citations"], [])  # verified_sources would drop them anyway; never surface them

    def test_plain_text_answer_is_answered_without_citations(self):
        out = parse_outputs({"answer": "纯文本答复", "metadata": None})
        self.assertEqual((out["status"], out["answer"], out["citations"]), ("answered", "纯文本答复", []))

    def test_empty_answer_is_unavailable(self):
        out = parse_outputs({"answer": "   "})
        self.assertEqual(out["status"], "unavailable")
        self.assertIn("暂不可用", out["answer"])

    def test_pending_fields_are_bounded(self):
        out = parse_outputs(envelope(status="partial", pending=["a" * 500, "b"] * 10))
        self.assertEqual(len(out["pending_fields"]), 10)
        self.assertTrue(all(len(x) <= 120 for x in out["pending_fields"]))

    def test_malformed_evidence_entries_are_dropped(self):
        out = parse_outputs(envelope(evidence=[{"no_version": 1}, "text", None, ev()]))
        self.assertEqual(len(out["citations"]), 1)
        self.assertEqual(out["citations"][0]["version_id"], VID)

    def test_retriever_resources_are_used_when_envelope_has_no_evidence(self):
        body = {"answer": "x", "status": "answered", "route": "policy", "pending_fields": [], "evidence": []}
        payload = {"answer": json.dumps(body), "metadata": {"retriever_resources": [
            {"content": "c", "document_name": "policy-scholarship.md", "score": 0.9,
             "doc_metadata": {"version_id": "demo-v1-policy-schol", "department": "信息学院", "role": "student"}}]}}
        out = parse_outputs(payload)
        self.assertEqual(out["citations"][0]["version_id"], "demo-v1-policy-schol")
        self.assertEqual(out["citations"][0]["title"], "policy-scholarship.md")


class VerifiedSourcesTest(unittest.TestCase):
    def test_only_authorized_versions_are_exposed_and_deduplicated(self):
        # campus_versions.id is a bigint; Dify carries it in document metadata.
        ok, denied = "42", "43"
        cites = [{"version_id": ok, "title": "A", "department": "D", "role": "student", "content": "x"},
                 {"version_id": denied, "title": "B", "department": "D", "role": "student", "content": "y"},
                 {"version_id": "not-a-number", "title": "C", "department": "", "role": "", "content": "z"},
                 {"version_id": ok, "title": "A again", "department": "D", "role": "student", "content": "dup"}]
        sources = verified_sources(MagicMock(), {"role": "student"}, cites, [42])
        self.assertEqual([s["title"] for s in sources], ["A"])
        self.assertEqual(sources[0]["version_id"], "42")
        self.assertEqual(sources[0]["citation_url"], "/api/citations/42")

    def test_synthetic_markers_and_non_positive_ids_are_dropped(self):
        cites = [{"version_id": v, "title": v, "department": "", "role": "", "content": ""} for v in ("demo-v1-service-inte", "0", "-1", "", None)]
        self.assertEqual(verified_sources(MagicMock(), {}, cites, {0, 1, 2}), [])

    def test_no_citations_no_sources(self):
        self.assertEqual(verified_sources(MagicMock(), {}, [], []), [])

    def test_real_synthetic_fixture_never_passes_authorization(self):
        # The Dify knowledge bases hold synthetic fixtures whose version_id markers
        # ("demo-v1-…") have no campus_versions row; no account may ever be shown them.
        out = parse_outputs(fixture("dify-blocking-envelope.json"))
        self.assertEqual(verified_sources(MagicMock(), {"role": "student"}, out["citations"], {1, 2, 3}), [])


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
