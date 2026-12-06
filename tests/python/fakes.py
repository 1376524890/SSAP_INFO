"""Scripted stand-ins for the Dify Knowledge API and an OpenAI-compatible chat endpoint, used by the Python tests.

They speak the subset of the HTTP interface the platform uses and record every request, so a test can assert what
was sent to Dify (which markers) and to the model (which evidence). They are fakes: a pass here is not a pass of
the real services.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4


class Fake:
    """A scripted HTTP service on a loopback port, with its state and a log of requests."""

    def __init__(self, handler, **state):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.server.daemon_threads = True
        self.requests = []
        for name, value in state.items():
            setattr(self, name, value)
        self.server.fake = self
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read(self):
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"null")

    def log_message(self, *args):
        pass


class FakeDify(Handler):
    """State lives on the server object, so one instance serves all tests of a module."""

    dataset = "11111111-1111-1111-1111-111111111111"

    def do_GET(self):
        path = self.path.split("?")[0]
        query = dict(part.split("=", 1) for part in self.path.split("?")[-1].split("&") if "=" in part) if "?" in self.path else {}
        state = self.server.fake
        state.requests.append(("GET", path, query))
        if path == f"/v1/datasets/{self.dataset}":
            self._send(200, {"embedding_model_provider": "fake/embedding", "embedding_model": "fake-embedding"})
        elif path == f"/v1/datasets/{self.dataset}/metadata":
            self._send(200, {"doc_metadata": [{"id": "field", "name": name, "type": "string"} for name in state.fields], "builtin_fields": []})
        elif path == f"/v1/datasets/{self.dataset}/documents":
            names = [doc for doc in state.documents.values() if query.get("keyword", "") in doc["name"]]
            page, limit = int(query.get("page", 1)), int(query.get("limit", 50))
            window = names[(page - 1) * limit: page * limit]
            self._send(200, {"data": [{"id": doc["id"], "name": doc["name"]} for doc in window], "has_more": page * limit < len(names)})
        elif path.startswith(f"/v1/datasets/{self.dataset}/documents/"):
            document = state.documents.get(path.rsplit("/", 1)[-1])
            if document is None:
                self._send(404, {"code": "document_not_found", "message": "Document not found."})
            else:
                self._send(200, {"id": document["id"], "name": document["name"], "indexing_status": "completed", "enabled": True, "archived": False})
        else:
            self._send(404, {"code": "not_found", "message": "not found"})

    def do_POST(self):
        path = self.path.split("?")[0]
        state = self.server.fake
        body = self._read()
        state.requests.append(("POST", path, body))
        if path == f"/v1/datasets/{self.dataset}/metadata":
            state.fields.append(body["name"])
            self._send(200, {"id": "field-" + body["name"], "name": body["name"], "type": body["type"]})
        elif path == f"/v1/datasets/{self.dataset}/document/create-by-text":
            identifier = str(uuid4())
            state.documents[identifier] = {"id": identifier, "name": body["name"], "text": body["text"], "metadata": {},
                                           "segments": self.segments(body["text"], body["process_rule"])}
            self._send(200, {"document": {"id": identifier, "name": body["name"]}, "batch": "batch"})
        elif path == f"/v1/datasets/{self.dataset}/documents/metadata":
            for operation in body["operation_data"]:
                state.documents[operation["document_id"]]["metadata"].update({item["name"]: item["value"] for item in operation["metadata_list"]})
            self._send(200, {"result": "success"})
        elif path == f"/v1/datasets/{self.dataset}/retrieve":
            self._retrieve(body)
        else:
            self._send(404, {"code": "not_found", "message": "not found"})

    def do_DELETE(self):
        path = self.path.split("?")[0]
        state = self.server.fake
        state.requests.append(("DELETE", path, None))
        if path.startswith(f"/v1/datasets/{self.dataset}/documents/"):
            state.documents.pop(path.rsplit("/", 1)[-1], None)
            self._send(204, {})
        else:
            self._send(404, {"code": "not_found", "message": "not found"})

    def _retrieve(self, body):
        state = self.server.fake
        if state.failure:
            self._send(500, {"code": "internal_server_error", "message": "scripted failure"})
            return
        model = body["retrieval_model"]
        requested = {condition["value"] for condition in model.get("metadata_filtering_conditions", {}).get("conditions", [])}
        records = []
        for document in state.documents.values():
            if document["metadata"].get("ssap_version") not in requested:
                continue
            score = state.scorer(body["query"], document, model) if state.scorer else 0.5
            if score is None:
                continue
            records.extend(self._records(document, score, body["query"]))
        records = sorted(records, key=lambda record: record["score"], reverse=True)[:model.get("top_k", 4)]
        if state.transform:  # a test may add records Dify should never have returned
            records = state.transform(records)
        self._send(200, {"query": {"content": body["query"]}, "records": records})

    @staticmethod
    def segments(text, rule):
        """A copy of Dify's chunking as far as the platform depends on it.

        Automatic mode splits on blank lines and packs the pieces up to 500 characters; a piece longer than that
        is cut into lines first, and the pieces before it (typically the title) are packed without it. So a long
        document gets a segment that holds only its title, and segments of text without it.
        """
        def pack(parts):
            units = []
            for part in parts:
                if units and len(units[-1]) + len(part) + 2 <= 500:
                    units[-1] += "\n\n" + part
                else:
                    units.append(part)
            return units

        if rule.get("mode") == "custom":
            separator = rule["rules"]["segmentation"]["separator"].replace("\\n", "\n")
            return [unit for unit in text.split(separator) if unit.strip()]
        pieces = [piece for piece in text.replace("\r", "").split("\n\n") if piece.strip()]
        final, good = [], []
        for piece in pieces:
            if len(piece) <= 500:
                good.append(piece)
                continue
            final.extend(pack(good))
            good = []
            lines, current = [], ""
            for line in piece.split("\n"):
                while len(line) > 500:
                    if current:
                        lines.append(current)
                        current = ""
                    lines.append(line[:500])
                    line = line[500:]
                if current and len(current) + len(line) + 1 > 500:
                    lines.append(current)
                    current = ""
                current += ("\n" if current else "") + line
            lines.append(current)
            final.extend(pack(lines))
        final.extend(pack(good))
        return final or [text]

    def _records(self, document, score, query):
        state = self.server.fake
        units = []
        for position, unit in enumerate(document["segments"], 1):
            # A test may score each segment on its own (a real rerank model does); otherwise the document's score is used.
            value = state.segment_scorer(query, document, unit) if state.segment_scorer else score
            if value is not None:
                units.append({"segment": {"id": f"{document['id']}-{position}", "position": position, "document_id": document["id"],
                                          "content": unit, "sign_content": None, "keywords": [],
                                          "document": {"id": document["id"], "name": document["name"],
                                                       "doc_metadata": dict(document["metadata"])}},
                              "score": round(value, 6), "tsne_position": None})
        return units


class FakeModel(Handler):
    def do_POST(self):
        state = self.server.fake
        body = self._read()
        state.requests.append(body)
        if state.failure:
            self._send(503, {"error": {"message": "scripted failure"}})
            return
        reply = state.reply(body) if callable(state.reply) else state.reply
        content = json.dumps(reply, ensure_ascii=False) if not isinstance(reply, str) else reply
        self._send(200, {"choices": [{"message": {"role": "assistant", "content": content}}]})


def fake_dify():
    """A scripted Dify Knowledge API: `.documents` by id, `.requests`, `.scorer`, `.failure`, `.transform`."""
    return Fake(FakeDify, documents={}, requests=[], fields=["ssap_version"], scorer=None, segment_scorer=None,
               failure=False, transform=None)


def fake_model(reply):
    """A scripted chat endpoint that answers with `reply` (a dict with answer/citations, or a callable)."""
    return Fake(FakeModel, requests=[], reply=reply, failure=False)


def score_by_title(query_scores, default=0.01):
    """Scorer: the scores scripted for a query, matched by the title a document's text starts with."""
    def scorer(query, document, model):
        for title, score in query_scores.get(query, {}).items():
            if document["text"].startswith(title):
                return score
        return default
    return scorer
