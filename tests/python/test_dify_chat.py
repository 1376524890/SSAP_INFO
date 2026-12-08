"""Check the platform contract and the student Chatflow's generated Code node."""
import json
import unittest
from pathlib import Path

from campus_dify_chat import ChatError, DifyChat, parse_outputs


ROOT = Path.cwd()


def fixture(name):
    path = ROOT / "tests" / "fixtures" / name
    return json.loads(path.read_text(encoding="utf-8"))


class BlockingResponseTest(unittest.TestCase):
    def test_recorded_response_cannot_use_unregistered_demo_version(self):
        payload = fixture("dify-blocking-envelope.json")
        self.assertEqual(parse_outputs(payload)["status"], "unavailable")

    def test_recorded_plain_reply_has_no_citation_contract(self):
        payload = fixture("dify-blocking-plain.json")
        self.assertEqual(parse_outputs(payload)["status"], "unavailable")

    def test_chat_requires_a_key_for_the_selected_role(self):
        client = DifyChat("http://127.0.0.1:18090/v1", {"student": "test", "teacher": ""})
        with self.assertRaises(ChatError):
            client.key("teacher")

    def test_rejects_text_envelope_with_invalid_status_and_empty_answer(self):
        for fields in ({"status": []}, {"answer": " "}, {"answer": '{"answer":"嵌套正文"}'}):
            body = {"answer": "请补充办理事项。", "status": "clarify", **fields}
            parsed = parse_outputs({"answer": json.dumps(body, ensure_ascii=False)})
            self.assertEqual(parsed["status"], "unavailable")

    def test_preserves_all_claimed_citations_or_rejects_the_whole_contract(self):
        body = {"answer": "请携带学生证。", "status": "answered", "evidence": [
            {"version_id": 42}, {"version_id": "43"}, {"version_id": "42"},
        ]}
        self.assertEqual(parse_outputs({"answer": json.dumps(body)})["version_ids"], [42, 43])
        for invalid in (True, "1_00", "0", str(2**63), {}, ""):
            body["evidence"].append({"version_id": invalid})
            parsed = parse_outputs({"answer": json.dumps(body)})
            self.assertEqual(parsed["status"], "unavailable")
            self.assertEqual(parsed["version_ids"], [])
            body["evidence"].pop()


class StudentGraphOutputTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from dify.apps.build_graphs import student_graph

        nodes = {node["id"]: node["data"] for node in student_graph()["nodes"]}
        cls.code = {}
        for node_id in ("agent_parse", "final"):
            namespace = {}
            exec(compile(nodes[node_id]["code"], node_id, "exec"), namespace)
            cls.code[node_id] = namespace["main"]

    def parse(self, raw_text):
        node_output = self.code["agent_parse"](raw_text)
        final = self.code["final"](node_output["payload"])
        return parse_outputs({"answer": final["envelope"]})

    def test_agent_json_propagates_chinese_text_and_fields(self):
        raw = json.dumps({
            "answer": "办理实习证明应提交申请表，请向教学办公室确认办理时限。",
            "status": "partial", "pending_fields": ["办理时限"],
            "evidence_refs": [{"version_id": "42", "title": "实习证明办理指引"}],
            "sub_questions": ["需要哪些材料？", "多久可以办完？"],
        }, ensure_ascii=False)
        parsed = self.parse(raw)
        self.assertEqual(parsed["status"], "partial")
        self.assertTrue(parsed["answer"].startswith("办理实习证明"))
        self.assertEqual(parsed["pending_fields"], ["办理时限"])
        self.assertEqual(parsed["version_ids"], [42])
        self.assertEqual(parsed["sub_questions"], ["需要哪些材料？", "多久可以办完？"])

    def test_empty_or_invalid_agent_output_is_unavailable(self):
        for raw in ("", "  ", "模型返回了正文", '{"status": "answered"}'):
            self.assertEqual(self.parse(raw)["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
