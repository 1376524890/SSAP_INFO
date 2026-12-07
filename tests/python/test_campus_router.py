import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from time import monotonic
from unittest import TestCase, main
from unittest.mock import Mock, patch

import campus_router


class RouterTest(TestCase):
    def setUp(self):
        self.router = campus_router.DifyRouter("https://dify.example/v1", "test-key")
        self.addCleanup(self.router.close)

    def test_fast_paths_do_not_call_workflow(self):
        router = Mock()
        for question, document, expected in (
            ("怎么办？", "", "clarify"),
            ("还要盖章吗？", "existing-guide", "service_followup"),
            ("学院活动怎么报名", "", "activity"),
            ("实习证明怎么开", "", "knowledge"),
            ("政策原文在哪里看", "", "policy"),
        ):
            with self.subTest(question=question):
                self.assertEqual(campus_router.plan(question, document, router, lambda: "test-alias"), (expected, False))
        router.route.assert_not_called()

    def test_mixed_intent_does_not_narrow_corpus(self):
        router = Mock()
        self.assertEqual(campus_router.plan("报告会的管理规定", "", router, lambda: "test-alias"), ("knowledge", False))
        router.route.assert_not_called()

    def test_optional_and_reject_partial_config(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(campus_router.configuration())
        with patch.dict(os.environ, {"DIFY_ROUTER_BASE_URL": "http://local/v1"}, clear=True):
            with self.assertRaises(ValueError):
                campus_router.configuration()

    def test_ambiguous_can_use_workflow(self):
        router = Mock()
        router.route.return_value = "activity"
        self.assertEqual(campus_router.plan("周五那场分享在哪里", "", router, lambda: "test-alias"), ("activity", True))

    def test_live_http_contract_only_sends_question(self):
        calls = []
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                calls.append((self.path, self.headers["Authorization"],
                              json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"data":{"status":"succeeded","outputs":{"intent":" policy "}}}')

            def log_message(self, *_):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            router = campus_router.DifyRouter(f"http://127.0.0.1:{server.server_port}/v1", "local-secret")
            try:
                self.assertEqual(router.route("去哪里确认校方口径", "test-alias"), "policy")
                self.assertEqual(calls, [("/v1/workflows/run", "Bearer local-secret", {
                    "inputs": {"question": "去哪里确认校方口径"},
                    "response_mode": "blocking", "user": "test-alias",
                })])
            finally:
                router.close()
                server.shutdown()
                thread.join()

    def test_failed_or_unknown_output_falls_back(self):
        for data in ({}, {"status": "failed"}, {"status": "succeeded", "outputs": {"intent": "teacher"}},
                     {"status": "succeeded", "outputs": {"intent": ["policy"]}}):
            with patch("campus_router.post_json", return_value={"data": data}):
                self.assertEqual(self.router.route("没有明确名称", "test-alias"), "knowledge")

    def test_timeout_and_saturation_do_not_queue(self):
        release = Event()
        self.addCleanup(release.set)
        def slow(*args, **kwargs):
            release.wait(3)
            return {}
        with patch.object(campus_router, "TIMEOUT", 0.04):
            with patch("campus_router.post_json", side_effect=slow) as post:
                for _ in range(campus_router.WORKERS):
                    start = monotonic()
                    self.assertEqual(self.router.route("没有明确名称", "test-alias"), "knowledge")
                    self.assertLess(monotonic() - start, 0.35)
                self.assertEqual(self.router.route("没有明确名称", "test-alias"), "knowledge")
                self.assertEqual(post.call_count, campus_router.WORKERS)
        release.set()


if __name__ == "__main__":
    main()
