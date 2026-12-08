"""Check the platform contract for the streaming Chatflow and the generated Code nodes.

Transport is streaming: the platform reads the ``最终答复`` Code node's
structured outputs from ``node_finished`` and the Chinese prose from the
``message`` events. The recorded blocking fixtures stay as a guard that the
blocking response cannot supply the contract (``data: null``).
"""
import json
import unittest
from pathlib import Path

from campus_dify_chat import ChatError, DifyChat, FINAL_NODE_TITLE, parse_stream, tool_evidence

ROOT = Path.cwd()


def agent_120(*tool_names, backend_status="succeeded"):
    """The Agent node event Dify 1.20.0 really streams: no per-call events, a summary under
    ``execution_metadata.agent_log`` (shape recorded from the deployed Chatflow on 2026-12-08)."""
    return {"status": "succeeded", "execution_metadata": {"agent_log": {
        "attempt": 0,
        "agent_tools": {"dify_tool_count": len(tool_names), "dify_tool_names": list(tool_names)},
        "agent_backend": {"status": backend_status, "stream_event_count": 18, "last_stream_event_kind": "output_tool_result"},
    }}}


def fixture(name):
    path = ROOT / "tests" / "fixtures" / name
    return json.loads(path.read_text(encoding="utf-8"))


def stream_with(outputs, prose=None, agent=None):
    prose = outputs["answer"] if prose is None else prose
    """Build the event list Dify 1.20.0 streams for the Chatflow."""
    events = [{"event": "message", "answer": prose, "message_id": "m1", "conversation_id": "c1"},
              {"event": "node_finished", "data": {"node_type": "code", "title": FINAL_NODE_TITLE, "status": "succeeded",
                                                  "outputs": outputs}}]
    if agent:
        events.append({"event": "node_finished", "data": {"node_type": "agent", "title": "学生问答 Agent", **agent}})
    events.append({"event": "message_end", "conversation_id": "c1", "metadata": {"usage": {"total_tokens": 100}}})
    return {"events": events, "prose": prose, "elapsed": 1.5, "ttft": 0.4}


def outputs(answer="请携带学生证。", status="answered", **extra):
    base = {"answer": answer, "status": status, "route": "service", "pending_fields": [], "evidence": [],
            "sub_questions": [], "metrics_used": [], "citations": [], "envelope": "{}"}
    base.update(extra)
    return base


class StreamContractTest(unittest.TestCase):
    def test_reads_structured_fields_from_the_final_code_node(self):
        parsed = parse_stream(stream_with(outputs(evidence=[{"version_id": "42", "title": "实习证明办理指引"}],
                                                pending_fields=["办理时限"], sub_questions=["需要哪些材料？"])))
        self.assertEqual(parsed["status"], "answered")
        self.assertEqual(parsed["answer"], "请携带学生证。")
        self.assertEqual(parsed["version_ids"], [42])
        self.assertEqual(parsed["pending_fields"], ["办理时限"])
        self.assertEqual(parsed["sub_questions"], ["需要哪些材料？"])
        self.assertEqual(parsed["elapsed"], 1.5)
        self.assertEqual(parsed["ttft"], 0.4)

    def test_prose_must_match_the_node_answer(self):
        # A user never sees the JSON envelope: the prose is what the Answer node rendered.
        self.assertEqual(parse_stream(stream_with(outputs(), '{"answer":"x"}'))["status"], "unavailable")
        self.assertEqual(parse_stream(stream_with(outputs(), ""))["status"], "unavailable")
        self.assertEqual(parse_stream(stream_with(outputs(answer='{"status":"answered"}'), '{"status":"answered"}'))["status"], "unavailable")

    def test_missing_final_node_or_unknown_status_is_unavailable(self):
        no_node = {"events": [{"event": "message_end"}], "prose": "正文", "elapsed": 0.1, "ttft": None}
        self.assertEqual(parse_stream(no_node)["reason"], "final_node_missing")
        for status in ("done", [], "unavailable", None):
            self.assertEqual(parse_stream(stream_with(outputs(status=status), "正文"))["status"], "unavailable")

    def test_preserves_all_claimed_citations_or_rejects_the_whole_contract(self):
        good = outputs(evidence=[{"version_id": 42}, {"version_id": "43"}, {"version_id": "42"}])
        self.assertEqual(parse_stream(stream_with(good, good["answer"]))["version_ids"], [42, 43])
        for invalid in (True, "1_00", "0", str(2**63), {}, "", "demo-v1-service-inte"):
            bad = outputs(evidence=[{"version_id": invalid}])
            self.assertEqual(parse_stream(stream_with(bad, bad["answer"]))["status"], "unavailable")

    def test_sub_questions_are_capped_at_three_and_typed(self):
        self.assertEqual(parse_stream(stream_with(outputs(sub_questions=["a"] * 4), "x"))["status"], "unavailable")
        self.assertEqual(parse_stream(stream_with(outputs(sub_questions=[1]), "x"))["status"], "unavailable")

    def test_agent_node_summary_is_recorded_for_audit(self):
        agent = {"status": "succeeded", "metadata": {"attempt": 0, "agent_backend": {"status": "succeeded"}}}
        summary = parse_stream(stream_with(outputs(), outputs()["answer"], agent))["agent_status"]
        self.assertEqual(summary["status"], "succeeded")
        self.assertEqual(summary["attempt"], 0)

    def test_agent_summary_reads_the_shape_dify_1_20_streams(self):
        agent = agent_120("ssap_student_material_retrieval")
        summary = parse_stream(stream_with(outputs(), outputs()["answer"], agent))["agent_status"]
        self.assertEqual((summary["status"], summary["attempt"], summary["backend_status"]), ("succeeded", 0, "succeeded"))
        self.assertEqual(summary["configured_tools"], ["ssap_student_material_retrieval"])
        # The stream lists the tools the Agent was given; that alone is not a recorded call.
        self.assertEqual((summary["completed_tools"], summary["tool_calls"]), ([], 0))

    def test_single_tool_is_recorded_once_the_platform_saw_it_resolve_the_handle(self):
        summary = parse_stream(stream_with(outputs(), outputs()["answer"], agent_120("ssap_student_material_retrieval")))["agent_status"]
        proof = tool_evidence(summary, 2)
        self.assertEqual(proof["completed_tools"], ["ssap_student_material_retrieval"])
        self.assertEqual((proof["tool_callbacks"], proof["tool_calls"]), (2, 2))
        self.assertEqual(tool_evidence(summary, 0)["completed_tools"], [])

    def test_several_tools_are_not_attributed_without_per_call_events(self):
        summary = parse_stream(stream_with(outputs(), outputs()["answer"],
                                           agent_120("student_material_retrieval", "anonymous_insights_query")))["agent_status"]
        proof = tool_evidence(summary, 3)
        self.assertEqual((proof["completed_tools"], proof["tool_callbacks"]), ([], 3))

    def test_streamed_tool_calls_are_kept_over_the_platform_count(self):
        events = [{"event": "agent_log", "data": {"id": "call-1", "status": "succeeded", "data": {"tool_name": "old_strategy_tool"}}},
                  {"event": "agent_log", "data": {"id": "call-2", "status": "running", "data": {"tool_name": "still_running"}}},
                  {"event": "node_finished", "data": {"node_type": "agent", "title": "学生问答 Agent", "status": "succeeded",
                                                      "execution_metadata": {"agent_log": {}}}},
                  {"event": "node_finished", "data": {"node_type": "code", "title": FINAL_NODE_TITLE, "status": "succeeded",
                                                      "outputs": outputs()}},
                  {"event": "message_end"}]
        summary = parse_stream({"events": events, "prose": outputs()["answer"], "elapsed": 0.2, "ttft": 0.1})["agent_status"]
        self.assertEqual(summary["completed_tools"], ["old_strategy_tool"])
        proof = tool_evidence(summary, 4)
        self.assertEqual((proof["completed_tools"], proof["tool_calls"], proof["tool_callbacks"]), (["old_strategy_tool"], 4, 4))
        self.assertIsNone(tool_evidence(None, 2))

    def test_chat_requires_a_key_for_the_selected_role(self):
        client = DifyChat("http://127.0.0.1:18090/v1", {"student": "test", "teacher": ""})
        with self.assertRaises(ChatError):
            client.key("teacher")


class BlockingFixtureGuardTest(unittest.TestCase):
    def test_recorded_blocking_responses_cannot_supply_the_contract(self):
        # Verified on Dify 1.20.0: blocking chat-messages returns data=null; the
        # envelope in ``answer`` is the only structured channel and is no longer
        # what the platform parses (the Answer node now renders prose only).
        for name in ("dify-blocking-envelope.json", "dify-blocking-plain.json"):
            payload = fixture(name)
            self.assertIsNone(payload.get("data"))
            self.assertIsInstance(payload.get("answer"), str)


class GraphCodeNodeTest(unittest.TestCase):
    """Execute the generated Code nodes the way the Dify sandbox would."""

    @classmethod
    def setUpClass(cls):
        from dify.apps import build_graphs as bg
        cls.bg = bg
        cls.code = {}
        for graph in (bg.student_graph(), bg.staff_graph(), bg.student_retrieval_graph(), bg.staff_retrieval_graph(),
                      bg.staff_insights_graph(), bg.ingest_review_graph(), bg.insights_report_graph(), bg.topic_analysis_graph()):
            for node in graph["nodes"]:
                if node["data"]["type"] == "code" and node["id"] not in cls.code:
                    namespace = {}
                    exec(compile(node["data"]["code"], node["id"], "exec"), namespace)
                    cls.code[node["id"]] = namespace["main"]

    def run_node(self, node_id, **kwargs):
        return self.code[node_id](**kwargs)

    def test_check_node_keeps_valid_answer_with_evidence(self):
        out = self.run_node("check", status="answered", answer="请携带学生证。", route="service", pending_fields=[],
                            sub_questions=[], evidence_refs=[{"version_id": "42", "title": "指引"}], metrics_used=[])
        self.assertEqual(out["status"], "answered")
        self.assertEqual(out["evidence"], [{"version_id": "42", "title": "指引"}])
        self.assertEqual(json.loads(out["envelope"])["answer"], "请携带学生证。")

    def test_check_node_downgrades_answered_without_platform_version(self):
        # Synthetic corpus markers (demo-v1-…) have no platform row: never show them as evidence.
        out = self.run_node("check", status="answered", answer="有依据", route="policy", pending_fields=[],
                            sub_questions=[], evidence_refs=[{"version_id": "demo-v1-service-inte", "title": "x"}], metrics_used=[])
        self.assertEqual(out["status"], "no_evidence")
        self.assertEqual(out["evidence"], [])

    def test_check_node_rejects_empty_json_or_unknown_status(self):
        for answer, status in (("", "answered"), ('{"a":1}', "answered"), ("正文", "done"), ("```json", "answered"), ("正文", "unavailable")):
            out = self.run_node("check", status=status, answer=answer, route="", pending_fields=[], sub_questions=[],
                                evidence_refs=[], metrics_used=[])
            self.assertEqual(out["status"], "unavailable", (answer, status))

    def test_check_node_requires_evidence_for_positive_statuses(self):
        for status in ("answered", "partial", "conflict"):
            out = self.run_node("check", status=status, answer="正文", route="service", pending_fields=[], sub_questions=[],
                                evidence_refs=[], metrics_used=[])
            self.assertEqual(out["status"], "no_evidence", status)

    def test_fail_node_is_always_unavailable(self):
        out = self.run_node("failed", error_message="agent backend failed")
        self.assertEqual(out["status"], "unavailable")
        self.assertEqual(json.loads(out["envelope"])["status"], "unavailable")

    def test_final_prose_node_exposes_only_prose(self):
        payload = json.dumps({"answer": "中文正文", "status": "answered", "route": "service", "pending_fields": [],
                              "evidence": [{"version_id": "42"}], "sub_questions": []}, ensure_ascii=False)
        out = self.run_node("final", payload=payload)
        self.assertEqual(out["answer"], "中文正文")
        self.assertEqual(out["status"], "answered")
        self.assertEqual(out["evidence"], [{"version_id": "42"}])

    def test_insights_verify_flags_numbers_not_in_statistics(self):
        out = self.run_node("verify", report_md="实习证明 37 件，上周 12 件。", numbers=["37", "12", "5"],
                            trends=[], hot_topics=[], to_verify=[], suggestions=[], metrics_used=[])
        self.assertTrue(out["numbers_verified"])
        out = self.run_node("verify", report_md="实习证明 99 件。", numbers=["37"], trends=[], hot_topics=[],
                            to_verify=[], suggestions=[], metrics_used=[])
        self.assertFalse(out["numbers_verified"])
        self.assertEqual(out["unverified_numbers"], ["99"])

    def test_ingest_validate_requires_extraction_and_fields(self):
        ok = self.run_node("validate", category="办事指引", title="实习证明办理指引", department="信息学院", effective_on="2026-01-01",
                           summary="这是一段足够长的摘要用于测试字段校验节点。", quality_flags=[], extraction_ok=True, is_duplicate=False)
        self.assertTrue(ok["valid"])
        bad = self.run_node("validate", category="办事指引", title="", department="", effective_on="2026/01/01",
                            summary="短", quality_flags=["含学生姓名：张三"], extraction_ok=False, is_duplicate=True)
        self.assertFalse(bad["valid"])
        self.assertTrue(any("正文未能提取" in p for p in bad["problems"]))
        self.assertTrue(any("个人信息" in p or "姓名" in p for p in bad["problems"]))
        self.assertTrue(any("重复" in p for p in bad["problems"]))
        self.assertEqual(bad["decision_hint"], "duplicate")

    def test_context_resolve_tolerates_bad_platform_response(self):
        out = self.run_node("scope", body='{"valid":true,"role":"teacher","department":"信息学院"}', status_code=200)
        self.assertEqual(out["role"], "teacher")
        self.assertTrue(out["context_valid"])
        out = self.run_node("scope", body="<html>", status_code=403)
        self.assertEqual(out["role"], "")
        self.assertEqual(out["department"], "")
        self.assertFalse(out["context_valid"])
        out = self.run_node("scope", body='{"valid":true,"role":"teacher"}', status_code=200)
        self.assertEqual(out["role"], "")
        self.assertFalse(out["context_valid"])

    def test_student_retrieval_keeps_only_versions_approved_by_platform(self):
        graph = self.bg.student_retrieval_graph()
        code = next(node["data"]["code"] for node in graph["nodes"] if node["id"] == "normalise")
        namespace = {}
        exec(compile(code, "student-retrieval", "exec"), namespace)
        # A real Code node must remove all knowledge excerpts outside its authorization scope.
        candidates = [
            {"content": "可访问资料", "metadata": {"doc_metadata": {"ssap_version_id": "21"}}},
            {"content": "其他院系资料", "metadata": {"doc_metadata": {"ssap_version_id": "22"}}},
        ]
        result = namespace["main"](candidates, "service", "", "", '["21"]')
        self.assertEqual([item["version_id"] for item in json.loads(result["items"])], ["21"])
        self.assertNotIn("其他院系资料", result["items"])
        self.assertEqual(namespace["main"](candidates, "service", "", "", "[]")["count"], 0)

    def test_student_retrieval_searches_every_student_library_whatever_category_was_guessed(self):
        # Recorded on 2026-12-08: the Agent filed "宣讲会在哪" under career, the notice lived in 活动,
        # and a single-category lane turned a two-part question into "partial".
        graph = self.bg.student_retrieval_graph()
        route = next(n for n in graph["nodes"] if n["id"] == "route")
        conditions = [c for case in route["data"]["cases"] for c in case["conditions"]]
        self.assertEqual([(c["variable_selector"], c["comparison_operator"], c["value"]) for c in conditions],
                         [(["scope", "role"], "is", "student")])
        self.assertEqual([(e["sourceHandle"], e["target"]) for e in graph["edges"]
                          if e["source"] == "route" and e["sourceHandle"] != "false"],
                         [("student", "kr_student")])
        # One retrieval node over the four libraries, not four parallel lanes: a Variable Aggregator
        # forwards only the first branch that has a value (seen live, 2026-12-08: three results lost).
        retrieval = next(n for n in graph["nodes"] if n["id"] == "kr_student")["data"]
        self.assertEqual([self.bg.DATASETS[key] for key in ("activity", "policy", "service", "career")], retrieval["dataset_ids"])
        self.assertEqual([e["source"] for e in graph["edges"] if e["target"] == "agg"], ["kr_student", "empty_to_arr"])
        # An unresolved handle reaches no library, and the teacher tool still routes one category to one lane.
        self.assertIn(("false", "empty"), {(e["sourceHandle"], e["target"]) for e in graph["edges"] if e["source"] == "route"})
        staff = self.bg.staff_retrieval_graph()
        self.assertEqual(sorted((e["sourceHandle"], e["target"]) for e in staff["edges"]
                                if e["source"] == "route" and e["sourceHandle"] != "false"),
                         [("policy", "kr_policy"), ("staff", "kr_staff")])

    def test_agent_nodes_declare_outputs_with_bounded_retry_and_fail_branch(self):
        for graph in (self.bg.student_graph(), self.bg.staff_graph()):
            agent = next(n for n in graph["nodes"] if n["data"]["type"] == "agent")
            self.assertEqual(agent["data"]["error_strategy"], "fail-branch")
            names = {o["name"] for o in agent["data"]["agent_declared_outputs"]}
            self.assertTrue({"status", "answer", "evidence_refs"} <= names)
            for o in agent["data"]["agent_declared_outputs"]:
                self.assertLessEqual(o["failure_strategy"]["retry"]["max_retries"], 10)
            handles = {e["sourceHandle"] for e in graph["edges"] if e["source"] == "agent"}
            self.assertEqual(handles, {"source", "fail-branch"})
            # Only Start → Agent → Code → Answer: no classifier, retrieval or LLM nodes remain.
            types = [n["data"]["type"] for n in graph["nodes"]]
            for removed in ("question-classifier", "knowledge-retrieval", "llm", "parameter-extractor"):
                self.assertNotIn(removed, types)
            self.assertEqual(types.count("answer"), 1)


if __name__ == "__main__":
    unittest.main()
