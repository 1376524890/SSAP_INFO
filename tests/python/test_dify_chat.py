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

    def test_only_a_recorded_authorization_counts_as_a_completed_tool(self):
        # The platform audit, not the Agent log, proves a call: one started row per callback,
        # one succeeded row per call that actually returned authorized material.
        summary = parse_stream(stream_with(outputs(), outputs()["answer"], agent_120("ssap_student_material_retrieval")))["agent_status"]
        audit = {"started": 2, "succeeded": 2, "invocations": [
            {"tool_name": "ssap_student_material_retrieval", "status": "succeeded", "result_count": 2,
             "result_version_ids": [21, 31], "elapsed_ms": 900, "tool_workflow_run_id": "run-1"},
            {"tool_name": "ssap_student_material_retrieval", "status": "succeeded", "result_count": 1,
             "result_version_ids": [21], "elapsed_ms": 700, "tool_workflow_run_id": "run-2"}]}
        proof = tool_evidence(summary, 2, audit)
        self.assertEqual((proof["tools_started"], proof["tools_succeeded"], proof["tool_calls"]), (2, 2, 2))
        self.assertEqual(proof["completed_tools"], ["ssap_student_material_retrieval"] * 2)
        self.assertEqual([t["tool_workflow_run_id"] for t in proof["tools"]], ["run-1", "run-2"])
        # A started row that never completed is not a completed tool.
        stuck = {"started": 1, "succeeded": 0, "invocations": [{"tool_name": "ssap_student_material_retrieval", "status": "started"}]}
        self.assertEqual(tool_evidence(summary, 1, stuck)["completed_tools"], [])
        # Handle resolutions alone prove nothing about completion.
        self.assertEqual(tool_evidence(summary, 2, None)["completed_tools"], [])

    def test_several_tools_are_attributed_by_the_platform_audit_not_the_agent_log(self):
        summary = parse_stream(stream_with(outputs(), outputs()["answer"],
                                           agent_120("student_material_retrieval", "anonymous_insights_query")))["agent_status"]
        audit = {"started": 3, "succeeded": 2, "invocations": [
            {"tool_name": "ssap_student_material_retrieval", "status": "succeeded", "result_count": 1},
            {"tool_name": "ssap_anonymous_insights_query", "status": "succeeded", "result_count": 1},
            {"tool_name": "ssap_topic_analysis", "status": "started"}]}
        proof = tool_evidence(summary, 3, audit)
        self.assertEqual((proof["tools_started"], proof["tools_succeeded"]), (3, 2))
        self.assertEqual(sorted({t["tool_name"] for t in proof["tools"] if t["status"] == "succeeded"}),
                         ["ssap_anonymous_insights_query", "ssap_student_material_retrieval"])
        # Unlike the Agent log, the platform audit names each completed tool even with several bound.
        self.assertEqual(sorted(proof["completed_tools"]),
                         ["ssap_anonymous_insights_query", "ssap_student_material_retrieval"])
        # The tool that started but never completed is not among them.
        self.assertNotIn("ssap_topic_analysis", proof["completed_tools"])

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

    def test_check_node_keeps_markdown_and_pending_fields_separate(self):
        answer = ("报名须在规定时间内完成。\n\n## 报名方式\n1. 选择**院校报名**\n2. 核对信息\n\n"
                  "|事项|要求|\n|---|---|\n|资格|在校生|\n\n> 缴费时间待核实。")
        out = self.run_node("check", status="partial", answer=answer, route="activity",
                            pending_fields=["缴费时间"], sub_questions=[],
                            evidence_refs=[{"version_id": "42", "title": "报名通知"}], metrics_used=[])
        self.assertEqual(out["answer"], answer)
        self.assertEqual(json.loads(out["envelope"])["answer"], answer)
        self.assertEqual(out["pending_fields"], ["缴费时间"])
        self.assertEqual(out["evidence"], [{"version_id": "42", "title": "报名通知"}])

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

    def ingest_comparison(self, body, prior):
        original = {"source_id": "registry", "document": "transcript", "version": "v5",
                    "source_url": "https://example.edu/transcripts", "document_text": body}
        lineage = {"source": {}, "today": "2026-12-09", "lineage": [
            {"version_id": "42", "document": "transcript", "version": "v4", "body": prior,
             "effective_on": "2026-01-01", "expires_on": "", "state": "published"},
        ]}
        intake = json.dumps(original)
        return intake, self.run_node("compare", intake=intake, lineage=json.dumps(lineage))

    def test_ingest_diff_is_supplied_to_the_ticket(self):
        previous = "# 成绩单指引\n## 办理地点\n教务楼一层\n## 办理时限\n三天"
        body = previous.replace("一层", "二层")
        intake, computed = self.ingest_comparison(body, previous)
        decision = computed["decision"]
        self.assertEqual(computed["blocked"], "no")
        self.assertEqual(decision["compared_with"], "42")
        self.assertEqual(decision["relation"], "new_version")
        self.assertEqual([(item["field"], item["before"], item["after"]) for item in decision["changes"]],
                         [("办理地点", "教务楼一层", "教务楼二层")])
        self.assertNotIn(body, json.loads(computed["agent_evidence"]).values())
        outputs = {field: ([] if kind.startswith("array") else "") for field, (kind, _) in self.bg.INFO_FIELDS.items()}
        outputs.update(extraction_ok=True, summary="资料摘要", search_summary="内容过短", keywords=["成绩单"])
        packed = self.run_node("prepare", run_id="ingest-123", intake=intake, decision=decision, **outputs)
        ticket = json.loads(packed["body"])
        self.assertEqual(ticket["changes"], decision["changes"])
        self.assertEqual(ticket["compared_with"], "42")
        self.assertFalse(ticket["extraction_ok"])
        self.assertIn("检索摘要须为 60 至 240 个字符", ticket["quality_flags"])

    def test_ingest_duplicate_and_unreadable_material_bypass_agent(self):
        previous = "# 成绩单指引\n## 办理地点\n教务楼"
        for body, code in [(previous, "duplicate_material"), ("[原文附件](https://example.edu/file.pdf)", "material_rejected")]:
            _, result = self.ingest_comparison(body, previous)
            self.assertEqual(result["blocked"], "yes")
            refusal = self.run_node("reject", decision=result["decision"])
            self.assertEqual(refusal["code"], code)
            self.assertTrue(refusal["message"])

    def test_ingest_agent_limit_preserves_code_findings(self):
        previous = "# 成绩单指引\n办理地点：教务楼"
        intake, computed = self.ingest_comparison(previous.replace("教务楼", "行政楼"), previous)
        result = self.run_node("agent_failed", intake=intake, run_id="ingest-124",
                               decision=computed["decision"], error="Exceeded request_limit of 12")
        ticket = json.loads(result["body"])
        self.assertFalse(ticket["extraction_ok"])
        self.assertEqual(ticket["extraction_confidence"], "low")
        self.assertEqual(ticket["changes"][0]["after"], "行政楼")
        self.assertIn("信息 Agent 达到轮次上限，结论可能不完整", ticket["quality_flags"])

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

    def test_student_retrieval_hands_candidates_to_the_platform_and_returns_only_authorized_bodies(self):
        graph = self.bg.student_retrieval_graph()
        code = {node["id"]: node["data"]["code"] for node in graph["nodes"] if node["data"]["type"] == "code"}
        ns = {}
        for node_id, source in code.items():
            exec(compile(source, node_id, "exec"), {})  # every Code node must at least compile
        exec(compile(code["candidates"], "candidates", "exec"), ns)
        # Candidates come from the index metadata; legacy documents without a platform id are skipped.
        results = [
            {"content": "x", "metadata": {"doc_metadata": {"ssap_version_id": "21", "document_name": "实习证明办理指引"}, "score": 0.9}},
            {"content": "y", "metadata": {"doc_metadata": {"ssap_version_id": "31"}, "score": 0.8}},
            {"content": "legacy", "metadata": {"doc_metadata": {}}},
            {"content": "dup", "metadata": {"doc_metadata": {"ssap_version_id": "21"}}},
        ]
        picked = ns["main"](results)
        candidates = json.loads(picked["candidates"])
        self.assertEqual([item["version_id"] for item in candidates], ["21", "31"])
        self.assertEqual(picked["count"], 2)
        # The passage each hit matched travels with its version, several hits of one version together.
        self.assertEqual([item["texts"] for item in candidates], [["x", "dup"], ["y"]])
        # The authorise body carries the handle, the logical tool name and whatever sys.* exists.
        ns2 = {}
        exec(compile(code["authorize_body"], "authorize_body", "exec"), ns2)
        body = json.loads(ns2["main"](picked["candidates"], "ctx-123", "run-9", "app-1", "wf-1")["body"])
        self.assertEqual(body["request_context_id"], "ctx-123")
        self.assertEqual(body["tool_name"], "ssap_student_material_retrieval")
        self.assertEqual(body["candidate_version_ids"], ["21", "31"])
        self.assertEqual(body["passages"], [{"version_id": "21", "texts": ["x", "dup"]}, {"version_id": "31", "texts": ["y"]}])
        self.assertEqual(body["sys"], {"workflow_run_id": "run-9", "app_id": "app-1", "workflow_id": "wf-1"})
        # The tool output is exactly what the platform authorized; rejected ids are listed, not shown.
        ns3 = {}
        exec(compile(code["normalise"], "normalise", "exec"), ns3)
        authorized = {"authorized": [{"version_id": 31, "title": "实习证明办理指引", "category": "办事指引",
                                       "department": "信息学院", "publisher": "学生处", "audience": "在校学生",
                                       "version": "v1", "effective_on": "2026-01-01", "expires_on": None,
                                       "search_summary": "检索摘要", "body": "正文" * 2000}],
                      "rejected": [21]}
        out = json.loads(ns3["main"](json.dumps(authorized), 200)["items"])
        self.assertEqual([item["version_id"] for item in out["items"]], ["31"])
        self.assertEqual(out["items"][0]["category"], "办事指引")  # the platform's real category
        self.assertLessEqual(len(out["items"][0]["content"]), 1500)
        self.assertEqual(out["rejected"], ["21"])
        # A refused authorization returns no items and says it was denied; the Agent never sees
        # unauthorised text. Other failures are reported as an error, not as a permission decision.
        refused = json.loads(ns3["main"]("{}", 403)["items"])
        self.assertEqual((refused["items"], refused["count"], refused["access"]), ([], 0, "denied"))
        failed = json.loads(ns3["main"]("{}", 500)["items"])
        self.assertEqual((failed["items"], failed["count"], failed["access"]), ([], 0, "error"))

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
        # One retrieval node over both student libraries: a Variable Aggregator
        # forwards only the first branch that has a value (seen live, 2026-12-08: three results lost).
        retrieval = next(n for n in graph["nodes"] if n["id"] == "kr_student")["data"]
        self.assertEqual([self.bg.DATASETS[key] for key in ("affairs", "news", "general")], retrieval["dataset_ids"])
        self.assertEqual([e["source"] for e in graph["edges"] if e["target"] == "agg"], ["kr_student", "empty_to_arr"])
        # Candidates are authorized by the platform after retrieval; nothing enumerates versions up front.
        self.assertEqual([n["id"] for n in graph["nodes"] if n["data"]["type"] == "http-request"], ["resolve", "authorize", "old_authorize"])
        branch = next(n for n in graph["nodes"] if n["id"] == "fallback")
        conditions = branch["data"]["cases"][0]["conditions"]
        self.assertIn((["normalise", "count"], "=", "0"),
                      [(c["variable_selector"], c["comparison_operator"], c["value"]) for c in conditions])
        self.assertIn((["authorize", "status_code"], "=", "200"),
                      [(c["variable_selector"], c["comparison_operator"], c["value"]) for c in conditions])
        self.assertTrue(all("version_ids" not in (n["data"].get("params") or "") for n in graph["nodes"]
                            if n["data"]["type"] == "http-request"))
        # An unresolved handle reaches no library, and the teacher tool still routes one category to one lane.
        self.assertIn(("false", "empty"), {(e["sourceHandle"], e["target"]) for e in graph["edges"] if e["source"] == "route"})
        staff = self.bg.staff_retrieval_graph()
        self.assertEqual(sorted((e["sourceHandle"], e["target"]) for e in staff["edges"]
                                if e["source"] == "route" and e["sourceHandle"] != "false"),
                         sorted((key, "kr_" + key + suffix) for key in ("policy", "staff", "affairs", "general", "records", "campus")
                                for suffix in ("", "_public")))
        scope = {}
        from dify.apps import build_graphs as _bg
        exec(_bg.STAFF_MERGE_RESULTS, scope)
        merged = scope["main"](
            [{"content": "dept-doc", "metadata": {"score": 0.4, "ssap_version_id": "14"}}],
            [{"content": "wall-doc", "metadata": {"score": 0.9, "ssap_version_id": "419"}},
             {"content": "dept-doc", "metadata": {"score": 0.4, "ssap_version_id": "14"}}],
        )["result"]
        self.assertEqual([m["content"] for m in merged], ["wall-doc", "dept-doc"])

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
