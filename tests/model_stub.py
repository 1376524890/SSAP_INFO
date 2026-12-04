"""Test-only model server. Bind only to localhost; do not deploy."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Stub(BaseHTTPRequestHandler):
    def do_POST(self):
        if (self.path != "/v1/chat/completions"
                or self.headers.get("Authorization") != "Bearer " + os.environ["MODEL_API_KEY"]):
            self.send_error(401)
            return
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if payload["model"] != os.environ["MODEL_NAME"]:
            self.send_error(400)
            return
        message = json.loads(payload["messages"][-1]["content"])
        evidence = message["evidence"]
        question = message["question"]
        if "模拟不可用" in question:
            self.send_error(503)
            return
        if "模拟越界引用" in question:
            result = {"answer": "无效引用", "citations": [99]}
        elif "模拟依据不足" in question:
            result = {"answer": "资料不足。", "citations": []}
        else:
            result = {"answer": "模拟模型已读资料：" + evidence[0]["content"][:240],
                      "citations": [evidence[0]["citation"]]}
        body = json.dumps({"choices": [{"message": {"content": json.dumps(result, ensure_ascii=False)}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 18807), Stub).serve_forever()
