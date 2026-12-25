"""The per-turn budget that keeps a looping Q&A Agent from spending unbounded tokens.

Recorded on 2026-12-17: two teacher questions made the Agent repeat a refused
authorized-data call 202 and 446 times (5.6 and 19.0 million tokens). The heaviest
of the 414 normal turns since 12-01 made 10 tool calls, 13 callbacks, 92K tokens
and took 113 seconds. No database and no Dify are needed here: rules and middleware
run directly, the stream and the stop endpoint come from a local fake server.
"""
import asyncio
import http.server
import json
import os
import socket
import threading
import time
import unittest
from unittest.mock import patch

import campus.context as campus_context
import campus.turn_budget as budgets
from campus.dify_chat import ChatError, DifyChat

HANDLE = "k" * 32
KEY = campus_context.hash_of(HANDLE)
RULES = {"max_callbacks": 40, "max_rejected": 12, "max_identical": 3, "max_seconds": 180}


def refuse(budget, signature, times=1):
    for _ in range(times):
        rule = budget.note(signature, True)
    return rule


class BudgetRulesTest(unittest.TestCase):
    def budget(self, **overrides):
        return budgets.Budget(KEY, {**RULES, **overrides})

    def test_the_same_refused_call_three_times_stops_the_turn(self):
        budget = self.budget()
        self.assertEqual(refuse(budget, "a", 2), "")
        self.assertEqual(refuse(budget, "a"), "identical_refused")
        self.assertEqual((budget.callbacks, budget.rejected), (3, 3))

    def test_different_refused_calls_need_the_whole_streak(self):
        budget = self.budget()
        for index in range(11):
            self.assertEqual(budget.note(f"call-{index}", True), "")
        self.assertEqual(budget.note("call-11", True), "refused_streak")

    def test_an_accepted_callback_breaks_the_streak_and_the_repetition(self):
        budget = self.budget()
        refuse(budget, "a", 2)
        self.assertEqual(budget.note("a", False), "")
        self.assertEqual((budget.streak, budget.same, budget.rejected), (0, 0, 2))
        # Two more identical refusals are the first two of a new run, not the end of the old one.
        self.assertEqual(refuse(budget, "a", 2), "")
        self.assertEqual(refuse(budget, "a"), "identical_refused")

    def test_total_callbacks_are_capped_whatever_their_outcome(self):
        budget = self.budget(max_callbacks=4)
        for _ in range(3):
            self.assertEqual(budget.note("x", False), "")
        self.assertEqual(budget.note("x", False), "callbacks")

    def test_time_limit_applies_only_while_the_turn_is_read(self):
        budget = self.budget(max_seconds=0.2)
        self.assertEqual(budget.expire(), "")
        time.sleep(0.25)
        self.assertEqual(budget.expire(), "elapsed")
        finished = self.budget(max_seconds=0.2)
        finished.close()
        time.sleep(0.25)
        self.assertEqual(finished.expire(), "")

    def test_a_turn_nobody_reads_any_more_is_stopped_even_without_a_rule(self):
        budget = self.budget()
        self.assertEqual(budget.pending_stop(), False)
        budget.task_id = "task-1"
        budget.abandon()
        self.assertEqual((budget.trip, budget.pending_stop()), ("abandoned", True))

    def test_after_the_reader_leaves_nothing_changes_the_verdict(self):
        budget = self.budget()
        budget.task_id = "task-1"
        refuse(budget, "a", 2)
        budget.close()
        self.assertEqual(refuse(budget, "a"), "")
        self.assertEqual(budget.abandon() or budget.trip, "")
        budget.abandon()
        self.assertEqual(budget.trip, "")
        self.assertEqual((budget.callbacks, budget.pending_stop()), (2, False))
        summary = budget.summary()
        self.assertEqual((summary["rule"], summary["callbacks"], summary["stopped"]), ("", 2, False))
        self.assertNotIn(HANDLE, json.dumps(summary))

    def test_only_a_stopped_run_is_left_alone(self):
        budget = self.budget()
        budget.task_id = "task-1"
        refuse(budget, "a", 3)
        self.assertTrue(budget.pending_stop())
        budget.stopped = True
        self.assertFalse(budget.pending_stop())
        without_run = self.budget()
        refuse(without_run, "a", 3)
        self.assertFalse(without_run.pending_stop())

    def test_limits_come_from_the_environment_and_fall_back_on_bad_values(self):
        with patch.dict(os.environ, {"SSAP_CHAT_MAX_CALLBACKS": "25", "SSAP_CHAT_MAX_REJECTED": "nine",
                                     "SSAP_CHAT_MAX_SECONDS": "0"}):
            self.assertEqual(budgets.limits(), {"max_callbacks": 25, "max_rejected": RULES["max_rejected"],
                                                "max_identical": 3, "max_seconds": RULES["max_seconds"]})

    def test_what_the_user_is_told(self):
        stopped = budgets.answer({"rule": "identical_refused", "callbacks": 19, "rejected": 16})
        self.assertIn("19 次", stopped)
        self.assertIn("16 次", stopped)
        self.assertIn("已自动停止", stopped)
        slow = budgets.answer({"rule": "elapsed", "seconds": 180})
        self.assertIn("180 秒", slow)
        self.assertIn("已自动停止", slow)


async def downstream(scope, receive, send, status=200, fail=False):
    body = b""
    while True:
        message = await receive()
        body += message.get("body", b"")
        if not message.get("more_body"):
            break
    if fail:
        raise RuntimeError("boom")
    await send({"type": "http.response.start", "status": status, "headers": []})
    await send({"type": "http.response.body", "body": body})


def callback(path, *, method="GET", query="", body=b"", status=200, chunks=(None,), fail=False):
    """One request through the middleware; returns what the application sent and what went out."""
    scope = {"type": "http", "path": path, "method": method, "query_string": query.encode(),
             "headers": [(b"content-type", b"application/json")]}
    pending = [body] if chunks == (None,) else list(chunks)
    seen = {}

    async def receive():
        if not pending:
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.request", "body": pending.pop(0), "more_body": bool(pending)}

    async def application(scope, receive, send):
        await downstream(scope, receive, send, status=status, fail=fail)

    async def wrapped(scope, receive, send):
        async def record(message):
            seen.setdefault("sent", []).append(message)
            await send(message)
        await application(scope, receive, record)

    sent = []

    async def send(message):
        sent.append(message)

    try:
        asyncio.run(budgets.ToolCallbackTally(wrapped)(scope, receive, send))
        error = None
    except RuntimeError as exc:
        error = exc
    return seen.get("sent"), sent, error


class CallbackTallyTest(unittest.TestCase):
    def setUp(self):
        self.stack = patch.dict(budgets._active, {}, clear=True)
        self.stack.start()
        self.addCleanup(self.stack.stop)

    def track(self, **overrides):
        budget = budgets.Budget(KEY, {**RULES, **overrides})
        budgets._active[KEY] = budget
        self.addCleanup(budgets._active.pop, KEY, None)
        return budget

    def test_a_refused_get_is_counted_and_identical_ones_repeat(self):
        budget = self.track()
        query = f"request_context_id={HANDLE}&metric=scholarship_award_count&months=2026-12"
        for _ in range(3):
            sent, _, _ = callback("/api/dify/authorized-data", query=query, status=422)
        self.assertEqual(budget.summary()["rule"], "identical_refused")
        self.assertEqual(sent[0]["status"], 422)  # the response itself is untouched

    def test_a_changed_parameter_is_another_call(self):
        budget = self.track(max_rejected=100)
        for metric in ("a", "b", "a", "b", "a", "b"):
            callback("/api/dify/authorized-data", query=f"request_context_id={HANDLE}&metric={metric}", status=422)
        self.assertEqual((budget.callbacks, budget.same, budget.trip), (6, 1, ""))
        # The order of query parameters does not make a new call.
        for _ in range(3):
            callback("/api/dify/authorized-data", query=f"metric=a&request_context_id={HANDLE}", status=422)
        self.assertEqual(budget.trip, "identical_refused")

    def test_a_post_callback_is_known_by_its_body_and_ignores_run_identifiers(self):
        budget = self.track()
        body = lambda run: json.dumps({"request_context_id": HANDLE, "tool_name": "ssap_staff_material_retrieval",
                                       "candidate_version_ids": ["21"], "sys": {"workflow_run_id": run}}).encode()
        for index, run in enumerate(("run-1", "run-2", "run-3")):
            sent, _, _ = callback("/api/dify/retrieval/authorize", method="POST", body=body(run), status=403,
                                  chunks=(body(run)[:20], body(run)[20:]))
            # The application still receives the whole body, in order.
            self.assertEqual(sent[-1]["body"], body(run))
            self.assertEqual(budget.trip, "identical_refused" if index == 2 else "")

    def test_callbacks_of_untracked_or_handle_less_requests_are_ignored(self):
        self.track()
        for path, query in (("/api/dify/authorized-data", "request_context_id=" + "z" * 32),
                            ("/api/dify/authorized-data", ""), ("/api/staff/materials", f"request_context_id={HANDLE}"),
                            ("/api/dify/ingest/tickets", "")):
            _, sent, error = callback(path, method="POST", query=query, body=b'{"request_context_id": "' + HANDLE.encode() + b'"}')
            self.assertIsNone(error)
            self.assertEqual(len(sent), 2)
        self.assertEqual(budgets.current(KEY).callbacks, 0)
        callback("/api/dify/retrieval/authorize", method="POST", body=b"not json")
        self.assertEqual(budgets.current(KEY).callbacks, 0)

    def test_an_unhandled_error_is_a_refused_callback_and_still_propagates(self):
        budget = self.track()
        error = callback("/api/dify/insights", query=f"request_context_id={HANDLE}", fail=True)[2]
        self.assertIsInstance(error, RuntimeError)
        self.assertEqual((budget.callbacks, budget.rejected), (1, 1))


class FakeDify(http.server.ThreadingHTTPServer):
    """Streams one chat turn until it is told to stop, and records the stop requests."""

    def __init__(self, *, mode="stream"):
        super().__init__(("127.0.0.1", 0), FakeDify.Handler)
        self.mode, self.stops, self.questions = mode, [], []
        self.stop_seen = threading.Event()
        self.daemon_threads = True
        threading.Thread(target=self.serve_forever, daemon=True).start()

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            server = self.server
            if self.path.endswith("/stop"):
                server.stops.append((self.path, body, self.headers.get("Authorization")))
                server.stop_seen.set()
                self.respond(200, b'{"result":"success"}')
                return
            server.questions.append((self.path, body, self.headers.get("Authorization")))
            if server.mode == "stream":
                self.stream()
            else:  # "stalled": the first event arrives, then nothing until the run is stopped
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b'data: {"event":"workflow_started","task_id":"task-1"}\n\n')
                self.wfile.flush()
                self.server.stop_seen.wait(8)

        def respond(self, status, payload):
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def stream(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                self.wfile.write(b'data: {"event":"workflow_started","task_id":"task-1","workflow_run_id":"run-1"}\n\n')
                self.wfile.flush()
                deadline = time.time() + 4
                while time.time() < deadline and not self.server.stop_seen.is_set():
                    self.wfile.write(b'data: {"event":"message","task_id":"task-1","answer":"."}\n\n')
                    self.wfile.flush()
                    time.sleep(0.02)
                self.wfile.write(b'data: {"event":"message_end","conversation_id":"c1"}\n\n')
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass


class GuardTest(unittest.TestCase):
    """``DifyChat.ask`` against the fake server: a tripped rule ends the Dify run."""

    def setUp(self):
        self.server = FakeDify()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.client = DifyChat(f"http://127.0.0.1:{self.server.server_address[1]}/v1",
                               {"student": "test-key", "teacher": "test-key"})

    def ask(self):
        """Start one turn in the background; the stream or the ChatError lands in the returned box."""
        box = {}

        def run():
            try:
                box["stream"] = self.client.ask("teacher", "问题", "alias-1", "", HANDLE, "{}")
            except ChatError as exc:
                box["error"] = exc

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return box, thread

    def wait_for_budget(self):
        deadline = time.time() + 5
        while time.time() < deadline and budgets.current(KEY) is None:
            time.sleep(0.01)
        budget = budgets.current(KEY)
        self.assertIsNotNone(budget, "the turn was never tracked")
        return budget

    def test_a_tripped_rule_stops_the_run_with_the_turns_own_task_and_user(self):
        box, thread = self.ask()
        budget = self.wait_for_budget()
        deadline = time.time() + 5
        while time.time() < deadline and not budget.task_id:
            time.sleep(0.01)
        self.assertEqual(budget.task_id, "task-1")
        refuse(budget, "same-refused-call", 3)
        thread.join(timeout=8)
        self.assertFalse(thread.is_alive(), "the reader kept waiting on a stopped run")
        started = time.time()
        while time.time() < started + 3 and len(self.server.stops) < 1:
            time.sleep(0.01)
        self.assertEqual([(path, body) for path, body, _ in self.server.stops], [("/v1/chat-messages/task-1/stop", {"user": "alias-1"})])
        stream = box["stream"]
        self.assertEqual(stream["budget"]["rule"], "identical_refused")
        self.assertEqual((stream["budget"]["stopped"], stream["budget"]["callbacks"]), (True, 3))
        self.assertEqual(stream["events"][0]["workflow_run_id"], "run-1")
        # Exactly one stop for one run, and the question went out with the handle and the alias.
        self.assertEqual(len(self.server.stops), 1)
        self.assertEqual(self.server.questions[0][1]["user"], "alias-1")
        self.assertEqual(self.server.questions[0][1]["inputs"], {"request_context_id": HANDLE, "profile": "{}"})
        self.assertIsNone(budgets.current(KEY))

    def test_a_turn_within_the_budget_is_not_touched(self):
        box, thread = self.ask()
        budget = self.wait_for_budget()
        budget.note("accepted", False)
        budget.note("accepted", False)
        thread.join(timeout=2)
        self.assertTrue(thread.is_alive(), "the stream ended before the fake server was stopped")
        self.server.stop_seen.set()
        thread.join(timeout=8)
        self.assertEqual(box["stream"]["budget"], {"rule": "", "callbacks": 2, "rejected": 0, "stopped": False,
                                                 "elapsed": box["stream"]["budget"]["elapsed"], "seconds": 180})
        self.assertEqual(self.server.stops, [])

    def test_the_time_limit_stops_a_turn_that_never_calls_a_tool(self):
        with patch.dict(budgets._active, {}, clear=True), patch.object(budgets, "limits", lambda: {**RULES, "max_seconds": 1}):
            box, thread = self.ask()
            thread.join(timeout=8)
        self.assertEqual(box["stream"]["budget"]["rule"], "elapsed")
        self.assertEqual(box["stream"]["budget"]["stopped"], True)
        self.assertEqual(len(self.server.stops), 1)

    def test_a_run_nobody_reads_any_more_is_stopped(self):
        # The reader gives up (here on its read timeout) while the run is still going: that run must
        # not keep spending tokens, so the platform stops it even though no rule tripped. The shorter
        # timeout is in place before the reader starts: it is read when the request is made.
        import campus.dify_chat as campus_dify_chat
        self.server.mode = "stalled"
        with patch.object(campus_dify_chat, "TIMEOUT", 0.5):
            box, thread = self.ask()
            thread.join(timeout=8)
        self.assertNotIn("stream", box)
        self.assertIsInstance(box.get("error"), ChatError)
        deadline = time.time() + 3
        while time.time() < deadline and not self.server.stops:
            time.sleep(0.01)
        self.assertEqual(len(self.server.stops), 1)

    def test_a_stop_dify_refuses_is_reported_as_not_stopped(self):
        import campus.dify_chat as campus_dify_chat

        def refused(*args):
            return False

        box, thread = self.ask()
        budget = self.wait_for_budget()
        with patch.object(campus_dify_chat, "STOP_RETRY_PAUSE", 0), patch.object(campus_dify_chat, "STOP_RETRIES", 2), \
                patch.object(DifyChat, "stop", refused):
            refuse(budget, "a", 3)
            thread.join(timeout=10)
        # Dify was asked twice and never confirmed: the stream ran to the fake server's own end.
        self.assertFalse(thread.is_alive())
        self.assertEqual(box["stream"]["budget"]["stopped"], False)
        self.assertEqual(box["stream"]["budget"]["rule"], "identical_refused")
        self.assertEqual(self.server.stops, [])


if __name__ == "__main__":
    unittest.main()
